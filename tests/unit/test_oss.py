"""P1.5 OSS 单测：上传与日报产物读取（monkeypatch oss2，覆盖成功/失败/凭据缺失，无真实网络）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from inspection_agent.config import OssConfig
from inspection_agent.oss import OSSError, read_report, upload_digest, upload_report

CFG = OssConfig(enabled=True)


@pytest.fixture()
def oss_env(monkeypatch):
    monkeypatch.setenv("OSS_ENDPOINT", "http://fake-endpoint")
    monkeypatch.setenv("OSS_BUCKET", "fake-bucket")
    monkeypatch.setenv("OSS_ACCESS_KEY_ID", "fake-ak")
    monkeypatch.setenv("OSS_ACCESS_KEY_SECRET", "fake-sk")


def test_upload_missing_env_raises(monkeypatch):
    for name in ("OSS_ENDPOINT", "OSS_BUCKET", "OSS_ACCESS_KEY_ID", "OSS_ACCESS_KEY_SECRET"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(OSSError, match="环境变量未设置"):
        upload_report(CFG, Path("report.html"), "2026-09-05")


def test_missing_env_message_hides_configured_names_and_values(monkeypatch, tmp_path):
    """*_env 误填密钥值时，异常只报字段角色，不回显配置值。"""
    cfg = OssConfig(
        enabled=True,
        endpoint_env="OSS_ENDPOINT",
        bucket_env="OSS_BUCKET",
        access_key_id_env="LEAKY_AK_NAME",
        access_key_secret_env="REAL_SECRET_SK_VALUE",  # 误把密钥值填进 *_env
    )
    monkeypatch.setenv("OSS_ENDPOINT", "http://fake-endpoint")
    monkeypatch.setenv("OSS_BUCKET", "fake-bucket")
    monkeypatch.setenv("LEAKY_AK_NAME", "SECRET_AK_VALUE")
    monkeypatch.delenv("REAL_SECRET_SK_VALUE", raising=False)
    with pytest.raises(OSSError) as exc_info:
        upload_report(cfg, tmp_path / "report.html", "2026-09-05")
    message = str(exc_info.value)
    assert "环境变量未设置" in message
    assert "access_key_secret" in message
    assert "LEAKY_AK_NAME" not in message
    assert "REAL_SECRET_SK_VALUE" not in message
    assert "SECRET_AK_VALUE" not in message


def test_upload_report_uploads_anomalies_json(monkeypatch, tmp_path, oss_env):
    uploaded: list[str] = []

    class FakeBucket:
        def __init__(self, auth, endpoint, bucket_name) -> None:
            pass

        def put_object_from_file(self, key, path, **kwargs) -> None:
            uploaded.append(key)

        def sign_url(self, method, key, expires, **kwargs) -> str:
            return f"http://fake-oss/{key}?sig=1"

    monkeypatch.setattr("oss2.Bucket", FakeBucket)
    html_path = tmp_path / "report.html"
    html_path.write_text("<html/>", encoding="utf-8")
    anomalies_path = tmp_path / "anomalies.json"
    anomalies_path.write_text("{}", encoding="utf-8")
    upload_report(CFG, html_path, "2026-09-05", anomalies_path=anomalies_path)
    assert "inspection-report/2026-09-05/report.html" in uploaded
    assert "inspection-report/2026-09-05/anomalies.json" in uploaded


def test_upload_html_sets_inline_preview_metadata(monkeypatch, tmp_path, oss_env):
    seen: dict = {}

    class FakeBucket:
        def __init__(self, auth, endpoint, bucket_name) -> None:
            pass

        def put_object_from_file(self, key, path, **kwargs) -> None:
            seen["put"] = kwargs

        def sign_url(self, method, key, expires, **kwargs) -> str:
            seen["sign"] = kwargs
            return f"http://fake-oss/{key}?sig=1"

    monkeypatch.setattr("oss2.Bucket", FakeBucket)
    html_path = tmp_path / "report.html"
    html_path.write_text("<html/>", encoding="utf-8")
    upload_report(CFG, html_path, "2026-09-05")
    assert seen["put"]["headers"]["Content-Disposition"] == "inline"
    assert seen["put"]["headers"]["Content-Type"].startswith("text/html")
    assert seen["sign"]["params"]["response-content-disposition"] == "inline"
    # OSS GET 签名禁止 response-content-type（0017-00000902）
    assert "response-content-type" not in (seen["sign"]["params"] or {})


def test_upload_digest_uses_digest_key(monkeypatch, tmp_path, oss_env):
    seen: dict[str, str] = {}

    class FakeBucket:
        def __init__(self, auth, endpoint, bucket_name) -> None:
            pass

        def put_object_from_file(self, key, path, **kwargs) -> None:
            seen["key"] = key

        def sign_url(self, method, key, expires, **kwargs) -> str:
            return f"http://fake-oss/{key}?sig=1"

    monkeypatch.setattr("oss2.Bucket", FakeBucket)
    html_path = tmp_path / "week.html"
    html_path.write_text("<html/>", encoding="utf-8")
    url = upload_digest(CFG, html_path, "week", "2026-11-28")
    assert seen["key"] == "inspection-report/digests/week-2026-11-28.html"
    assert "digests/week-2026-11-28.html" in url


def test_upload_success_returns_signed_url(monkeypatch, tmp_path, oss_env):
    uploaded: dict = {}

    class FakeBucket:
        def __init__(self, auth, endpoint, bucket_name) -> None:
            pass

        def put_object_from_file(self, key, path, **kwargs) -> None:
            uploaded["key"] = key
            uploaded["path"] = path

        def sign_url(self, method, key, expires, **kwargs) -> str:
            uploaded["method"] = method
            uploaded["expires"] = expires
            return f"http://fake-oss/{key}?sig=1"

    monkeypatch.setattr("oss2.Bucket", FakeBucket)
    html_path = tmp_path / "report.html"
    html_path.write_text("<html/>", encoding="utf-8")

    url = upload_report(CFG, html_path, "2026-09-05")
    assert url == "http://fake-oss/inspection-report/2026-09-05/report.html?sig=1"
    assert uploaded["key"] == "inspection-report/2026-09-05/report.html"
    assert uploaded["expires"] == CFG.url_expires_sec


def test_upload_signs_with_public_endpoint(monkeypatch, tmp_path, oss_env):
    """上传走内网 endpoint，签名 URL 走 public_endpoint_env（公网）。"""
    monkeypatch.setenv("OSS_PUBLIC_ENDPOINT", "https://oss-public.example.com")
    seen: dict = {}

    class FakeBucket:
        def __init__(self, auth, endpoint, bucket_name) -> None:
            self.endpoint = endpoint

        def put_object_from_file(self, key, path, **kwargs) -> None:
            seen["upload"] = self.endpoint

        def sign_url(self, method, key, expires, **kwargs) -> str:
            seen["sign"] = self.endpoint
            return f"{self.endpoint}/{key}?sig=1"

    monkeypatch.setattr("oss2.Bucket", FakeBucket)
    html_path = tmp_path / "report.html"
    html_path.write_text("<html/>", encoding="utf-8")

    url = upload_report(CFG, html_path, "2026-09-05")
    assert seen["upload"] == "http://fake-endpoint"
    assert seen["sign"] == "https://oss-public.example.com"
    assert url.startswith("https://oss-public.example.com/inspection-report/2026-09-05/report.html")


def test_upload_public_endpoint_falls_back_to_upload_endpoint(monkeypatch, tmp_path, oss_env):
    monkeypatch.delenv("OSS_PUBLIC_ENDPOINT", raising=False)
    seen: dict = {}

    class FakeBucket:
        def __init__(self, auth, endpoint, bucket_name) -> None:
            self.endpoint = endpoint

        def put_object_from_file(self, key, path, **kwargs) -> None:
            pass

        def sign_url(self, method, key, expires, **kwargs) -> str:
            seen["sign"] = self.endpoint
            return f"{self.endpoint}/{key}?sig=1"

    monkeypatch.setattr("oss2.Bucket", FakeBucket)
    html_path = tmp_path / "report.html"
    html_path.write_text("<html/>", encoding="utf-8")

    upload_report(CFG, html_path, "2026-09-05")
    assert seen["sign"] == "http://fake-endpoint"


def test_upload_failure_raises_oserror(monkeypatch, tmp_path, oss_env):
    class BrokenBucket:
        def __init__(self, *args) -> None:
            pass

        def put_object_from_file(self, key, path, **kwargs) -> None:
            raise ConnectionError("refused")

    monkeypatch.setattr("oss2.Bucket", BrokenBucket)
    with pytest.raises(OSSError, match="OSS 上传失败"):
        upload_report(CFG, tmp_path / "report.html", "2026-09-05")


# ---------------------------------------------------------------- 日报产物读取（latest_report 数据通道）


def _fake_oss_read(monkeypatch, objects: dict[str, bytes]):
    """key → bytes 的假 Bucket + 假 ObjectIterator（key 列表来自 objects）。"""

    class FakeGetResult:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def read(self) -> bytes:
            return self._data

    class FakeBucket:
        def __init__(self, *args) -> None:
            pass

        def get_object(self, key: str):
            return FakeGetResult(objects[key])

    class FakeObj:
        def __init__(self, key: str) -> None:
            self.key = key

    monkeypatch.setattr("oss2.Bucket", FakeBucket)
    monkeypatch.setattr(
        "oss2.ObjectIterator",
        lambda bucket, prefix=None: [
            FakeObj(key) for key in sorted(objects) if key.startswith(prefix or "")
        ],
    )


def test_read_report_latest_picks_max_date(monkeypatch, oss_env):
    payload = {"report_date": "2026-09-05", "anomalies": []}
    _fake_oss_read(
        monkeypatch,
        {
            "inspection-report/2026-09-04/anomalies.json": json.dumps({"report_date": "2026-09-04"}).encode(),
            "inspection-report/2026-09-05/anomalies.json": json.dumps(payload).encode(),
        },
    )
    assert read_report(CFG) == payload


def test_read_report_specific_date(monkeypatch, oss_env):
    _fake_oss_read(
        monkeypatch,
        {"inspection-report/2026-09-04/anomalies.json": json.dumps({"report_date": "2026-09-04"}).encode()},
    )
    assert read_report(CFG, "2026-09-04")["report_date"] == "2026-09-04"


def test_read_report_invalid_date_raises(monkeypatch, oss_env):
    with pytest.raises(OSSError, match="YYYY-MM-DD"):
        read_report(CFG, "2026/09/04")


def test_read_report_empty_bucket_raises(monkeypatch, oss_env):
    _fake_oss_read(monkeypatch, {})
    with pytest.raises(OSSError, match="没有任何日报产物"):
        read_report(CFG)


def test_read_report_disabled_raises(monkeypatch):
    with pytest.raises(OSSError, match="OSS 存储未启用"):
        read_report(OssConfig(enabled=False))
