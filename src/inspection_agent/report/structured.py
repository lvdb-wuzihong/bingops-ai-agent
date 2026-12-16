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


def _resource_metrics(data: ReportData, config: AppConfig | None) -> list[dict[str, Any]]:
    """资源级指标明细（HTML 资源明细表用；不进入 P1 payload 以控制 token）。"""
    items: list[dict[str, Any]] = []
    scope = config.scope if config is not None else None
    for app in data.apps:
        for metric in app.metrics:
            stats = metric.stats
            if stats is None:
                status = "query_error" if metric.query_error else "no_data"
            else:
                status = "ok"
            resource = next(
                (
                    r
                    for r in app.resources
                    if str(r.get("name") or "") == metric.resource_name
                ),
                None,
            )
            items.append(
                {
                    "app_name": app.app_name,
                    "resource_name": metric.resource_name,
                    "category": metric.category,
                    "metric": metric.metric,
                    "kind": "instant" if metric.instant else "range",
                    "value": metric.value if metric.instant else None,
                    "namespace": scope.resource_namespace(resource) if resource and scope else "",
                    "cluster": scope.resource_cluster(resource) if resource and scope else "",
                    "avg": stats.avg if stats else None,
                    "max": stats.max if stats else None,
                    "p95": stats.p95 if stats else None,
                    "series_count": stats.series_count if stats else 0,
                    "data_status": status,
                    "query_error": metric.query_error or "",
                }
            )
    return items


def _app_sli(data: ReportData) -> list[dict[str, Any]]:
    """应用级全天汇总（instant）：请求总数/5xx/4xx/全天比例/全天 P99/平均耗时，只展示。"""
    items: list[dict[str, Any]] = []
    for app in data.apps:
        for metric in app.metrics:
            if not metric.instant:
                continue
            stats = metric.stats
            if stats is None:
                status = "query_error" if metric.query_error else "no_data"
            else:
                status = "ok"
            items.append(
                {
                    "app_name": app.app_name,
                    "metric": metric.metric,
                    "value": metric.value if stats is not None else None,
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

    unmapped: set[tuple[str, str, str]] = set()
    for app in data.apps:
        details = app.unmapped_details or [
            {"name": name, "model_code": ""} for name in app.unmapped_resources
        ]
        for detail in details:
            name = str(detail.get("name") or "").strip()
            model = str(detail.get("model_code") or "").strip()
            if name:
                unmapped.add((app.app_name, name, model))

    unmapped_items: list[dict[str, str]] = []
    for app_name, resource, model in sorted(unmapped):
        item = {"app_name": app_name, "resource": resource}
        if model:
            item["model_code"] = model  # 同名资源可能 workload/service 都存在，带模型避免误读
        unmapped_items.append(item)

    resource_metrics = _resource_metrics(data, config)
    unscoped: list[dict[str, Any]] = []
    seen_unscoped: set[tuple[str, str]] = set()
    for item in resource_metrics:
        if item.get("category") not in {"k8s_workload", "pod"}:
            continue
        missing = [
            label
            for label in ("namespace", "cluster")
            if not str(item.get(label) or "").strip()
        ]
        if not missing:
            continue
        key = (str(item.get("app_name") or ""), str(item.get("resource_name") or ""))
        if key in seen_unscoped:
            continue
        seen_unscoped.add(key)
        unscoped.append(
            {"app_name": key[0], "resource": key[1], "missing": missing}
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
        "app_sli": _app_sli(data),
        "resource_metrics": resource_metrics,
        "anomalies": anomalies,
        "risks": risks,
        "changes": changes,
        "governance": {
            "missing_reasons": missing_reasons,
            "unmapped_resources": unmapped_items,
            "unscoped_resources": unscoped,
            "changes_domain_error": data.changes_domain_error,
            "truncated_teams": list(data.truncated_teams),
        },
        "teams": list(data.teams),
    }
