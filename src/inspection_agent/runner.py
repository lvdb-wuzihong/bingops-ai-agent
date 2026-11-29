"""一次日报 = 一次 agent 运行（SKILL：运行单元）。

流程（双轨制，docs/project-charter.md §2）：LangGraph 图编排（graph/report_graph.py）——
  加载配置 → 步骤①-⑤ 采集（sources REST 直连）→ 步骤⑥ 规则 → P2 线索
  → 契约 JSON → 步骤⑦ 渲染（P1 叙事可降级）→ HTML → OSS → 步骤⑧ 飞书短摘要
  （出站统一走平台 send_feishu_message，经 bingops-mcp 写工具）。
退出码：0 成功；1 运行/推送失败；2 配置错误（供 cron 告警）。
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import ConfigError, load_config
from .graph.report_graph import build_report_graph
from .oss import OSSError, read_report, upload_digest
from .pipeline.collect import CollectError
from .report.digest import build_digest, render_digest_html
from .report.feishu import resolve_report_target
from .sources import SourceError

logger = logging.getLogger(__name__)


async def run_report(
    config_path: Path,
    report_date: date | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> int:
    """执行一次日报；now 参数仅供测试注入。"""
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        logger.error("配置加载失败: %s", exc)
        return 2

    tz = ZoneInfo(config.timezone)
    now = now.astimezone(tz) if now is not None else datetime.now(tz)
    report_date = report_date or (now.date() - timedelta(days=1))

    report_target = None if dry_run else resolve_report_target(config)
    graph = build_report_graph(
        config,
        now=now,
        report_date=report_date,
        dry_run=dry_run,
        report_target=report_target,
    )
    try:
        result = await graph.ainvoke({})
    except (CollectError, SourceError) as exc:
        logger.error("日报生成失败: %s", exc)
        return 1

    artifacts = result["artifacts"]
    paths = f"{artifacts['anomalies']} / {artifacts['report']} / {artifacts['html']}"

    if dry_run:
        print(result["summary_text"])
        print(f"\n[dry-run] 已生成 {paths}（未上传 OSS/未推送飞书）")
        return 0

    if report_target is None:
        # 不回显 chat_id_env 的值：字段只填变量名，误填目标 ID 时不泄露
        print(
            "[warn] 未配置飞书日报目标环境变量（config.feishu.chat_id_env），"
            f"报告仅落盘：{artifacts['report']}"
        )
        return 0

    if result.get("notify_error"):
        return 1

    suffix = "+OSS 链接" if result.get("oss_url") else ""
    print(f"日报已推送飞书（短摘要{suffix}）；产物：{paths}")
    return 0


def run_digest(
    config_path: Path,
    period: str,
    end_date: date | None = None,
    now: datetime | None = None,
) -> int:
    """聚合每日 anomalies.json，生成本地周报/月报 HTML；不重新取数。"""
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        logger.error("配置加载失败: %s", exc)
        return 2
    if period not in {"week", "month"}:
        logger.error("period 只能是 week 或 month")
        return 2
    tz = ZoneInfo(config.timezone)
    now = now.astimezone(tz) if now is not None else datetime.now(tz)
    end_date = end_date or (now.date() - timedelta(days=1))
    out_dir = Path(config.output.out_dir)

    def load_day(day: date) -> dict | None:
        local_path = out_dir / day.isoformat() / "anomalies.json"
        if local_path.exists():
            try:
                payload = json.loads(local_path.read_text(encoding="utf-8"))
                return payload if isinstance(payload, dict) else None
            except (OSError, ValueError) as exc:
                logger.debug("本地日报读取失败 %s: %s", local_path, exc)
        if config.oss.enabled:
            try:
                return read_report(config.oss, day.isoformat())
            except OSSError as exc:
                logger.debug("OSS 日报读取失败 %s: %s", day, exc)
        return None

    digest = build_digest(
        out_dir, period, end_date, generated_at=now, report_loader=load_day
    )
    digest_dir = out_dir / "digests"
    digest_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{period}-{end_date.isoformat()}"
    html_path = digest_dir / f"{stem}.html"
    json_path = digest_dir / f"{stem}.json"
    html_path.write_text(render_digest_html(digest), encoding="utf-8")
    json_path.write_text(
        json.dumps(digest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    digest_url: str | None = None
    if config.oss.enabled:
        try:
            digest_url = upload_digest(config.oss, html_path, period, end_date)
        except OSSError as exc:
            logger.warning("周报/月报上传 OSS 失败（本地文件已生成）: %s", exc)
    coverage = digest.get("coverage") or {}
    loaded = coverage.get("loaded_days", 0)
    expected = coverage.get("expected_days", 0)
    print(
        f"{digest.get('period_label')}已生成：{html_path} / {json_path} "
        f"（覆盖 {loaded}/{expected} 天）"
    )
    if digest_url:
        print(f"OSS 链接：{digest_url}")
    if coverage.get("missing_dates"):
        print(f"[warn] 缺失日报：{', '.join(coverage['missing_dates'])}")
    return 0
