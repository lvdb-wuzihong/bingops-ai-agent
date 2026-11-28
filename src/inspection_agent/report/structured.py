"""契约 JSON 组装（结构 = .qoder/skills/inspection-agent-dev/reference.md §1）。

P1 起，本 JSON 是 LLM 成稿的唯一输入：健康应用只送一行摘要，仅异常应用送明细；
LLM 不得产出/修改其中任何数字与证据链接。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..config import AppConfig
from ..pipeline.collect import AppData, ReportData


def _no_data_reason(app: AppData) -> str | None:
    """应用级数据缺失判定：拉取失败 / 无指标快照 / 全部快照无数据。"""
    if app.missing_reason:
        return app.missing_reason
    if not app.metrics:
        return "无指标数据（资源未映射或检查项无模板）"
    if all(metric.stats is None for metric in app.metrics):
        errors = [metric.query_error for metric in app.metrics if metric.query_error]
        if errors:
            return f"指标查询失败：{errors[0]}"
        return "指标无数据"
    return None


def _resource_metrics(data: ReportData) -> list[dict[str, Any]]:
    """资源级指标明细（HTML 资源明细表用；不进入 P1 payload 以控制 token）。"""
    items: list[dict[str, Any]] = []
    for app in data.apps:
        for metric in app.metrics:
            stats = metric.stats
            if stats is None:
                status = "query_error" if metric.query_error else "no_data"
            else:
                status = "ok"
            items.append(
                {
                    "app_name": app.app_name,
                    "resource_name": metric.resource_name,
                    "category": metric.category,
                    "metric": metric.metric,
                    "avg": stats.avg if stats else None,
                    "max": stats.max if stats else None,
                    "p95": stats.p95 if stats else None,
                    "series_count": stats.series_count if stats else 0,
                    "data_status": status,
                    "query_error": metric.query_error or "",
                }
            )
    return items


def build_structured(
    data: ReportData,
    config: AppConfig,
    anomalies: list[dict],
    risks: list[dict],
    generated_at: datetime,
) -> dict[str, Any]:
    changes = [dict(c) for app in data.apps for c in app.changes]
    changes.extend(dict(c) for c in data.ungrouped_changes)

    # 应用一行摘要（P1 叙事 payload 来源：健康应用只传一行，SKILL 红线 6）
    anomaly_count: dict[str, int] = {}
    for a in anomalies:
        name = str(a.get("app_name"))
        anomaly_count[name] = anomaly_count.get(name, 0) + 1

    apps_summary: list[dict[str, Any]] = []
    missing_reasons: dict[str, str] = {}
    for app in data.apps:
        reason = _no_data_reason(app)
        count = anomaly_count.get(app.app_name, 0)
        if reason:
            missing_reasons[app.app_name] = reason
        if count:
            status = "异常"
        elif reason:
            status = "数据缺失"
        else:
            status = "健康"
        apps_summary.append(
            {"app_name": app.app_name, "status": status, "anomalies": count}
        )

    unmapped = sorted(
        {
            (app.app_name, str(name).strip())
            for app in data.apps
            for name in app.unmapped_resources
            if str(name).strip()
        }
    )

    return {
        "report_date": data.report_date,
        "generated_at": generated_at.isoformat(timespec="seconds"),
        "apps_inspected": len(data.apps),
        "apps_missing_data": list(missing_reasons),
        "apps_missing_data_count": len(missing_reasons),
        "anomalies_count": len(anomalies),
        "risks_count": len(risks),
        "changes_count": len(changes),
        "apps_summary": apps_summary,
        "resource_metrics": _resource_metrics(data),
        "anomalies": anomalies,
        "risks": risks,
        "changes": changes,
        "governance": {
            "missing_reasons": missing_reasons,
            "unmapped_resources": [
                {"app_name": app_name, "resource": resource}
                for app_name, resource in unmapped
            ],
            "changes_domain_error": data.changes_domain_error,
            "truncated_teams": list(data.truncated_teams),
        },
        "teams": list(data.teams),
    }
