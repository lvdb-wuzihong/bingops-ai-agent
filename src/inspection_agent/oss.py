"""阿里云 OSS 读写（oss2）：完整 HTML 报告上传 + 日报结构化产物读取。

红线（SKILL 7）：endpoint/bucket/AK/SK 全部从环境变量读取（配置仅存环境变量名），
密钥不入库不入码；任何失败抛 OSSError，由调用方降级（上传失败消息照发；读取失败回错误提示）。
"""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any

from .config import OssConfig

logger = logging.getLogger(__name__)

_HTML_HEADERS = {
    "Content-Type": "text/html; charset=utf-8",
    "Content-Disposition": "inline",
}
_JSON_HEADERS = {"Content-Type": "application/json; charset=utf-8"}
# OSS 禁止 GET 签名 URL 指定 response-content-type（错误码 0017-00000902），
# Content-Type 由上传时的对象元数据保证；签名仅覆盖展示方式。
_INLINE_SIGN_PARAMS = {
    "response-content-disposition": "inline",
}


class OSSError(RuntimeError):
    """OSS 配置缺失或上传/读取失败。"""


def _resolve_credentials(config: OssConfig) -> tuple[str, str, str, str]:
    """从环境变量读取 endpoint/bucket/AK/SK；缺失即抛 OSSError。"""
    import os

    endpoint = os.environ.get(config.endpoint_env) or ""
    bucket_name = os.environ.get(config.bucket_env) or ""
    access_key_id = os.environ.get(config.access_key_id_env) or ""
    access_key_secret = os.environ.get(config.access_key_secret_env) or ""
    # 错误信息只输出字段角色，不回显 config.*_env 的值：
    # 用户可能误把真实 AK/SK 填进 *_env（该字段本应只填变量名），回显会泄露密钥。
    missing = [
        role
        for role, value in (
            ("endpoint", endpoint),
            ("bucket", bucket_name),
            ("access_key_id", access_key_id),
            ("access_key_secret", access_key_secret),
        )
        if not value
    ]
    if missing:
        raise OSSError(
            "OSS 环境变量未设置（缺少："
            + "、".join(missing)
            + "）；config 的 *_env 字段只填变量名，密钥值请放环境变量"
        )
    return endpoint, bucket_name, access_key_id, access_key_secret


def upload_report(
    config: OssConfig,
    html_path: Path,
    report_date: date | str,
    anomalies_path: Path | None = None,
) -> str:
    """上传 HTML（及可选 anomalies.json）并返回签名 URL；失败抛 OSSError。

    上传走 endpoint_env（内网），签名 URL 走 public_endpoint_env（公网）；
    公网 endpoint 未设置时回退内网，保持旧行为。签名在本地计算，不需要公网可达。
    anomalies.json 是 digest 的跨天输入，没有本地 PVC 时也必须上 OSS。
    """
    import os

    import oss2  # 延迟导入：oss.enabled=false 的部署无需安装/加载

    endpoint, bucket_name, access_key_id, access_key_secret = _resolve_credentials(config)
    day = report_date.isoformat() if isinstance(report_date, date) else str(report_date)
    key = f"{config.object_prefix}{day}/report.html"
    try:
        auth = oss2.Auth(access_key_id, access_key_secret)
        bucket = oss2.Bucket(auth, endpoint, bucket_name)
        bucket.put_object_from_file(key, str(html_path), headers=_HTML_HEADERS)
        if anomalies_path is not None:
            bucket.put_object_from_file(
                f"{config.object_prefix}{day}/anomalies.json",
                str(anomalies_path),
                headers=_JSON_HEADERS,
            )
        sign_endpoint = os.environ.get(config.public_endpoint_env) or endpoint
        sign_bucket = oss2.Bucket(auth, sign_endpoint, bucket_name)
        url = sign_bucket.sign_url(
            "GET", key, config.url_expires_sec, params=_INLINE_SIGN_PARAMS
        )
    except Exception as exc:
        raise OSSError(f"OSS 上传失败（key={key}）: {exc}") from exc
    logger.info("完整报告已上传 OSS: %s（签名 endpoint=%s）", key, sign_endpoint)
    return url


def upload_digest(
    config: OssConfig, html_path: Path, period: str, end_date: date | str
) -> str:
    """上传周报/月报 HTML，返回签名 URL；无 PVC 部署靠该链接查看。"""
    import os

    import oss2

    endpoint, bucket_name, access_key_id, access_key_secret = _resolve_credentials(config)
    day = end_date.isoformat() if isinstance(end_date, date) else str(end_date)
    key = f"{config.object_prefix}digests/{period}-{day}.html"
    try:
        auth = oss2.Auth(access_key_id, access_key_secret)
        bucket = oss2.Bucket(auth, endpoint, bucket_name)
        bucket.put_object_from_file(key, str(html_path), headers=_HTML_HEADERS)
        sign_endpoint = os.environ.get(config.public_endpoint_env) or endpoint
        sign_bucket = oss2.Bucket(auth, sign_endpoint, bucket_name)
        url = sign_bucket.sign_url(
            "GET", key, config.url_expires_sec, params=_INLINE_SIGN_PARAMS
        )
    except Exception as exc:
        raise OSSError(f"OSS digest 上传失败（key={key}）: {exc}") from exc
    logger.info("周报/月报已上传 OSS: %s（签名 endpoint=%s）", key, sign_endpoint)
    return url


def read_report(config: OssConfig, report_date: str | None = None) -> dict[str, Any]:
    """读取日报结构化产物 anomalies.json（默认最新一期）；失败抛 OSSError。

    bot latest_report 本地工具的数据通道（只读）；产物 JSON 的数字全部来自规则引擎。
    """
    import oss2  # 延迟导入：oss.enabled=false 的部署无需安装/加载

    if not config.enabled:
        raise OSSError("OSS 存储未启用（oss.enabled=false），日报产物读取不可用")
    endpoint, bucket_name, access_key_id, access_key_secret = _resolve_credentials(config)
    bucket = oss2.Bucket(oss2.Auth(access_key_id, access_key_secret), endpoint, bucket_name)
    day = _resolve_report_day(bucket, config.object_prefix, report_date)
    key = f"{config.object_prefix}{day}/anomalies.json"
    try:
        payload = json.loads(bucket.get_object(key).read().decode("utf-8"))
    except OSSError:
        raise
    except Exception as exc:
        raise OSSError(f"日报读取失败（key={key}）: {exc}") from exc
    if not isinstance(payload, dict):
        raise OSSError(f"日报产物格式非法（非 JSON 对象）: {key}")
    logger.info("日报产物已读取: %s", key)
    return payload


def _resolve_report_day(bucket: Any, prefix: str, report_date: str | None) -> str:
    """指定日期直接返回（ISO 校验）；未指定时列举产物取字典序最大日期。"""
    if report_date is not None:
        text = str(report_date).strip()
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError as exc:
            raise OSSError(f"报告日期格式需为 YYYY-MM-DD: {text!r}") from exc
    import oss2

    latest = ""
    for obj in oss2.ObjectIterator(bucket, prefix=prefix):
        key = str(getattr(obj, "key", ""))
        if key.startswith(prefix) and key.endswith("/anomalies.json"):
            day = key[len(prefix) : -len("/anomalies.json")]
            if day > latest:
                latest = day
    if not latest:
        raise OSSError(f"OSS 上没有任何日报产物（prefix={prefix}）")
    return latest
