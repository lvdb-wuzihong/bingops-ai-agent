# ruff: noqa: E501
"""周报/月报聚合：读取每日 anomalies.json，按周期对比并渲染独立 HTML。

设计约束：
- 只读结构化 JSON，不解析 HTML；数字全部由聚合函数计算，AI 不参与。
- 周报 = 近 7 天 vs 前 7 天；月报 = 近 30 天 vs 前 30 天。
- 缺失日期显式记录，不用 0 冒充。
"""

from __future__ import annotations

import html as _html
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

_DIGEST_METRICS = ("error_rate", "request_rate", "latency_p99")
_METRIC_LABELS = {
    "error_rate": "5xx 错误率",
    "request_rate": "请求速率",
    "latency_p99": "P99 时延",
}


@dataclass(frozen=True)
class DigestWindow:
    label: str
    start: date
    end: date
    dates: tuple[date, ...]
    reports: dict[str, dict[str, Any]]
    missing: tuple[str, ...]


def _load_reports(
    out_dir: Path,
    start: date,
    end: date,
    loader: Callable[[date], dict[str, Any] | None] | None = None,
) -> tuple[dict[str, dict], list[str]]:
    reports: dict[str, dict] = {}
    missing: list[str] = []
    cursor = start
    while cursor <= end:
        key = cursor.isoformat()
        if loader is not None:
            try:
                data = loader(cursor)
            except Exception:  # noqa: BLE001 单日读取失败按缺失处理
                data = None
            if isinstance(data, dict):
                reports[key] = data
            else:
                missing.append(key)
            cursor += timedelta(days=1)
            continue
        path = out_dir / key / "anomalies.json"
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                missing.append(key)
            else:
                if isinstance(data, dict):
                    reports[key] = data
                else:
                    missing.append(key)
        else:
            missing.append(key)
        cursor += timedelta(days=1)
    return reports, missing


def _window(
    label: str,
    start: date,
    end: date,
    out_dir: Path,
    loader: Callable[[date], dict[str, Any] | None] | None = None,
) -> DigestWindow:
    reports, missing = _load_reports(out_dir, start, end, loader)
    dates = tuple(end - timedelta(days=offset) for offset in range((end - start).days, -1, -1))
    return DigestWindow(
        label=label,
        start=start,
        end=end,
        dates=dates,
        reports=reports,
        missing=tuple(missing),
    )


def _daily_metric_values(
    reports: dict[str, dict[str, Any]], app_name: str, metric: str, field: str
) -> list[float]:
    values: list[float] = []
    for report in reports.values():
        for item in report.get("resource_metrics") or []:
            if (
                str(item.get("app_name") or "") == app_name
                and str(item.get("metric") or "") == metric
            ):
                value = item.get(field)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    values.append(float(value))
    return values


def _period_metric(
    reports: dict[str, dict[str, Any]], app_name: str, metric: str
) -> float | None:
    """错误率/时延取周期内峰值；请求速率取周期均值。"""
    peak = _daily_metric_values(reports, app_name, metric, "max")
    if metric == "request_rate":
        avg = _daily_metric_values(reports, app_name, metric, "avg")
        return sum(avg) / len(avg) if avg else None
    return max(peak) if peak else None


def _change_pct(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None or previous == 0:
        return None
    return (current - previous) / previous * 100.0


def _app_metric_summary(
    report: dict[str, dict[str, Any]], app_name: str
) -> dict[str, float | None]:
    return {metric: _period_metric(report, app_name, metric) for metric in _DIGEST_METRICS}


def _anomaly_rows(reports: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for key, report in reports.items():
        for anomaly in report.get("anomalies") or []:
            if isinstance(anomaly, dict):
                row = dict(anomaly)
                row["_date"] = key
                rows.append(row)
    return rows


def _apps_in(reports: dict[str, dict[str, Any]]) -> set[str]:
    apps: set[str] = set()
    for report in reports.values():
        for app in report.get("apps_summary") or []:
            name = str(app.get("app_name") or "").strip()
            if name:
                apps.add(name)
        for anomaly in report.get("anomalies") or []:
            name = str(anomaly.get("app_name") or "").strip()
            if name:
                apps.add(name)
    return apps


def _missing_apps_by_date(report: dict[str, Any]) -> set[str]:
    return {str(name) for name in (report.get("apps_missing_data") or []) if str(name)}


def _count_anomalies(rows: list[dict[str, Any]], app_name: str) -> int:
    return sum(1 for row in rows if str(row.get("app_name") or "") == app_name)


def _severity_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"critical": 0, "warning": 0, "info": 0}
    for row in rows:
        severity = str(row.get("severity") or "")
        counts[severity] = counts.get(severity, 0) + 1
    return counts


def _rule_counts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        rule = str(row.get("rule") or "unknown")
        entry = grouped.setdefault(rule, {"rule": rule, "count": 0, "apps": set()})
        entry["count"] += 1
        app_name = str(row.get("app_name") or "")
        if app_name:
            entry["apps"].add(app_name)
    result = [
        {"rule": entry["rule"], "count": entry["count"], "apps": sorted(entry["apps"])}
        for entry in grouped.values()
    ]
    return sorted(result, key=lambda item: (-item["count"], item["rule"]))


def _daily_summary(window: DigestWindow) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for day in window.dates:
        key = day.isoformat()
        report = window.reports.get(key)
        if report is None:
            rows.append(
                {
                    "date": key,
                    "loaded": False,
                    "anomalies": None,
                    "critical": None,
                    "warning": None,
                    "missing_apps": None,
                }
            )
            continue
        anomalies = report.get("anomalies") or []
        counts = _severity_counts([a for a in anomalies if isinstance(a, dict)])
        rows.append(
            {
                "date": key,
                "loaded": True,
                "anomalies": len(anomalies),
                "critical": counts["critical"],
                "warning": counts["warning"] + counts["info"],
                "missing_apps": len(report.get("apps_missing_data") or []),
            }
        )
    return rows


def build_digest(
    out_dir: Path,
    period: str,
    end_date: date,
    generated_at: datetime | None = None,
    report_loader: Callable[[date], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    if period not in {"week", "month"}:
        raise ValueError("period 只能是 week 或 month")
    days = 7 if period == "week" else 30
    current_start = end_date - timedelta(days=days - 1)
    previous_end = current_start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=days - 1)
    current = _window("本期", current_start, end_date, out_dir, report_loader)
    previous = _window("上期", previous_start, previous_end, out_dir, report_loader)
    current_rows = _anomaly_rows(current.reports)
    previous_rows = _anomaly_rows(previous.reports)

    apps = sorted(_apps_in(current.reports) | _apps_in(previous.reports))
    app_rows: list[dict[str, Any]] = []
    for app_name in apps:
        current_app_rows = [row for row in current_rows if str(row.get("app_name")) == app_name]
        previous_app_rows = [row for row in previous_rows if str(row.get("app_name")) == app_name]
        current_missing_days = sum(
            1 for report in current.reports.values() if app_name in _missing_apps_by_date(report)
        )
        previous_missing_days = sum(
            1 for report in previous.reports.values() if app_name in _missing_apps_by_date(report)
        )
        current_metrics = _app_metric_summary(current.reports, app_name)
        previous_metrics = _app_metric_summary(previous.reports, app_name)
        metric_rows = []
        for metric in _DIGEST_METRICS:
            metric_rows.append(
                {
                    "metric": metric,
                    "label": _METRIC_LABELS[metric],
                    "current": current_metrics[metric],
                    "previous": previous_metrics[metric],
                    "change_pct": _change_pct(current_metrics[metric], previous_metrics[metric]),
                }
            )
        app_rows.append(
            {
                "app_name": app_name,
                "current_anomalies": len(current_app_rows),
                "previous_anomalies": len(previous_app_rows),
                "anomaly_change_pct": _change_pct(
                    float(len(current_app_rows)), float(len(previous_app_rows))
                ),
                "current_anomaly_days": len(
                    {row.get("_date") for row in current_app_rows if row.get("_date")}
                ),
                "current_missing_days": current_missing_days,
                "previous_missing_days": previous_missing_days,
                "metrics": metric_rows,
            }
        )

    current_counts = _severity_counts(current_rows)
    previous_counts = _severity_counts(previous_rows)
    current_missing_days = len(
        {key for key, report in current.reports.items() if report.get("apps_missing_data")}
    )
    current_change_failed = sum(
        1
        for report in current.reports.values()
        for change in report.get("changes") or []
        if str(change.get("status") or "").lower() in {"failed", "error", "failure", "fail"}
    )
    previous_change_failed = sum(
        1
        for report in previous.reports.values()
        for change in report.get("changes") or []
        if str(change.get("status") or "").lower() in {"failed", "error", "failure", "fail"}
    )

    return {
        "period": "weekly" if period == "week" else "monthly",
        "period_label": "周报" if period == "week" else "月报",
        "range": {"start": current_start.isoformat(), "end": end_date.isoformat()},
        "previous_range": {
            "start": previous_start.isoformat(),
            "end": previous_end.isoformat(),
        },
        "generated_at": (generated_at or datetime.now()).isoformat(timespec="seconds"),
        "coverage": {
            "expected_days": days,
            "loaded_days": len(current.reports),
            "missing_dates": list(current.missing),
            "previous_loaded_days": len(previous.reports),
            "previous_missing_dates": list(previous.missing),
        },
        "kpi": {
            "anomalies_current": len(current_rows),
            "anomalies_previous": len(previous_rows),
            "anomalies_change_pct": _change_pct(
                float(len(current_rows)), float(len(previous_rows))
            ),
            "critical_current": current_counts["critical"],
            "critical_previous": previous_counts["critical"],
            "warning_current": current_counts["warning"] + current_counts["info"],
            "warning_previous": previous_counts["warning"] + previous_counts["info"],
            "missing_days_current": current_missing_days,
            "changes_failed_current": current_change_failed,
            "changes_failed_previous": previous_change_failed,
            "apps_current": len([app for app in apps if app in _apps_in(current.reports)]),
        },
        "apps": app_rows,
        "rules": _rule_counts(current_rows),
        "daily": _daily_summary(current),
        "previous_daily": _daily_summary(previous),
    }


def render_digest_html(digest: dict[str, Any]) -> str:
    def esc(value: Any) -> str:
        return _html.escape("" if value is None else str(value))

    def num(value: Any, digits: int = 2) -> str:
        if value is None:
            return "-"
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return f"{value:.{digits}f}".rstrip("0").rstrip(".")
        return esc(value)

    def pct(value: Any) -> str:
        if value is None:
            return "-"
        sign = "+" if float(value) > 0 else ""
        return f"{sign}{float(value):.1f}%"

    def metric_value(metric: str, value: Any) -> str:
        if value is None:
            return "-"
        if metric == "error_rate":
            return f"{float(value) * 100:.2f}%"
        if metric == "latency_p99":
            return f"{float(value):.3f}s"
        return f"{float(value):.2f}/s"

    def tone_for_delta(value: Any) -> str:
        if value is None:
            return ""
        return "warn" if float(value) > 0 else "ok"

    period = digest.get("period_label") or "周报"
    range_info = digest.get("range") or {}
    previous_range = digest.get("previous_range") or {}
    kpi = digest.get("kpi") or {}
    coverage = digest.get("coverage") or {}
    anomaly_delta = kpi.get("anomalies_change_pct")
    cards = [
        ("本期异常", num(kpi.get("anomalies_current"), 0), f"上期 {num(kpi.get('anomalies_previous'), 0)} · {pct(anomaly_delta)}", tone_for_delta(anomaly_delta)),
        ("严重", num(kpi.get("critical_current"), 0), f"上期 {num(kpi.get('critical_previous'), 0)}", "crit" if kpi.get("critical_current") else "ok"),
        ("数据缺失天数", num(kpi.get("missing_days_current"), 0), f"共 {num(coverage.get('expected_days'), 0)} 天", "warn" if kpi.get("missing_days_current") else "ok"),
        ("变更失败", num(kpi.get("changes_failed_current"), 0), f"上期 {num(kpi.get('changes_failed_previous'), 0)}", "warn" if kpi.get("changes_failed_current") else ""),
        ("覆盖天数", f"{num(coverage.get('loaded_days'), 0)}/{num(coverage.get('expected_days'), 0)}", f"上期 {num(coverage.get('previous_loaded_days'), 0)} 天", "warn" if coverage.get("missing_dates") else "ok"),
    ]
    cards_html = "".join(
        f"<div class='kpi {tone}'><div class='label'>{esc(label)}</div>"
        f"<div class='value'>{value}</div><div class='hint'>{hint}</div></div>"
        for label, value, hint, tone in cards
    )

    app_rows = []
    for app in digest.get("apps") or []:
        metric_cells = []
        for metric in app.get("metrics") or []:
            current = metric_value(metric["metric"], metric.get("current"))
            previous = metric_value(metric["metric"], metric.get("previous"))
            change = metric.get("change_pct")
            metric_cells.append(
                f"<div class='metric'><span class='muted'>{esc(metric['label'])}</span> "
                f"{current} <span class='muted'>/ 上期 {previous} {pct(change)}</span></div>"
            )
        app_rows.append(
            "<tr>"
            f"<td>{esc(app.get('app_name'))}</td>"
            f"<td class='num'>{num(app.get('current_anomalies'), 0)}</td>"
            f"<td class='num'>{num(app.get('previous_anomalies'), 0)}</td>"
            f"<td class='num'>{pct(app.get('anomaly_change_pct'))}</td>"
            f"<td class='num'>{num(app.get('current_anomaly_days'), 0)}</td>"
            f"<td class='num'>{num(app.get('current_missing_days'), 0)}</td>"
            f"<td>{''.join(metric_cells) or '-'}</td>"
            "</tr>"
        )

    rule_rows = "".join(
        f"<tr><td>{esc(rule.get('rule'))}</td><td class='num'>{num(rule.get('count'), 0)}</td>"
        f"<td>{esc('、'.join(rule.get('apps') or []))}</td></tr>"
        for rule in (digest.get("rules") or [])[:15]
    )
    daily_rows = []
    for row in digest.get("daily") or []:
        if row.get("loaded"):
            daily_rows.append(
                f"<tr><td>{esc(row.get('date'))}</td><td class='num'>{num(row.get('anomalies'), 0)}</td>"
                f"<td class='num'>{num(row.get('critical'), 0)}</td>"
                f"<td class='num'>{num(row.get('warning'), 0)}</td>"
                f"<td class='num'>{num(row.get('missing_apps'), 0)}</td></tr>"
            )
        else:
            daily_rows.append(
                f"<tr><td>{esc(row.get('date'))}</td><td colspan='4' class='muted'>报告缺失</td></tr>"
            )
    missing_dates = "、".join(esc(day) for day in coverage.get("missing_dates") or []) or "无"

    return f"""<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(period)} {esc(range_info.get('start'))} ~ {esc(range_info.get('end'))}</title>
<style>
:root{{--bg:#f4f6fb;--card:#fff;--line:#e3e8f0;--text:#1f2937;--muted:#6b7280;--crit:#dc2626;--warn:#d97706;--ok:#059669;--info:#2563eb}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:14px/1.65 -apple-system,'Segoe UI','Microsoft YaHei','PingFang SC',sans-serif}}
.wrap{{max-width:1280px;margin:0 auto;padding:28px 20px 64px}}h1{{font-size:24px;margin:0 0 4px}}h2{{font-size:17px;margin:30px 0 12px;padding-left:10px;border-left:4px solid var(--info)}}
.sub{{color:var(--muted);margin:0 0 20px;font-size:13px}}.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:16px}}
.kpi{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}}.kpi .label{{color:var(--muted);font-size:12px}}.kpi .value{{font-size:21px;font-weight:600;margin:4px 0}}.kpi .hint{{color:var(--muted);font-size:12px}}
.kpi.crit{{border-left:4px solid var(--crit)}}.kpi.warn{{border-left:4px solid var(--warn)}}.kpi.ok{{border-left:4px solid var(--ok)}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px;margin-bottom:16px;box-shadow:0 1px 2px rgba(16,24,40,.04)}}
table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top;overflow-wrap:anywhere}}th{{background:#f2f5fa;font-weight:600;white-space:nowrap}}
td.num,th.num{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}.muted{{color:var(--muted);font-size:11.5px}}.metric{{margin:2px 0}}.scroll{{overflow-x:auto}}
</style></head><body><div class="wrap">
<h1>【巡检{esc(period)}】{esc(range_info.get('start'))} ~ {esc(range_info.get('end'))}</h1>
<p class="sub">对比上期 {esc(previous_range.get('start'))} ~ {esc(previous_range.get('end'))} · 生成于 {esc(digest.get('generated_at'))} · 数据源：每日 anomalies.json</p>
<div class="cards">{cards_html}</div>
<h2>周期对比</h2><div class="card"><table><thead><tr><th>指标</th><th class="num">本期</th><th class="num">上期</th><th class="num">变化</th></tr></thead><tbody>
<tr><td>异常项</td><td class="num">{num(kpi.get('anomalies_current'), 0)}</td><td class="num">{num(kpi.get('anomalies_previous'), 0)}</td><td class="num">{pct(anomaly_delta)}</td></tr>
<tr><td>严重</td><td class="num">{num(kpi.get('critical_current'), 0)}</td><td class="num">{num(kpi.get('critical_previous'), 0)}</td><td class="num">{pct(_change_pct(kpi.get('critical_current'), kpi.get('critical_previous')))}</td></tr>
<tr><td>关注</td><td class="num">{num(kpi.get('warning_current'), 0)}</td><td class="num">{num(kpi.get('warning_previous'), 0)}</td><td class="num">{pct(_change_pct(kpi.get('warning_current'), kpi.get('warning_previous')))}</td></tr>
<tr><td>变更失败</td><td class="num">{num(kpi.get('changes_failed_current'), 0)}</td><td class="num">{num(kpi.get('changes_failed_previous'), 0)}</td><td class="num">{pct(_change_pct(kpi.get('changes_failed_current'), kpi.get('changes_failed_previous')))}</td></tr>
</tbody></table></div>
<h2>应用对比</h2><div class="card"><div class="scroll"><table><thead><tr><th>应用</th><th class="num">本期异常</th><th class="num">上期异常</th><th class="num">变化</th><th class="num">异常天数</th><th class="num">缺失天数</th><th>SLI（本期 / 上期）</th></tr></thead><tbody>{''.join(app_rows) or '<tr><td colspan="7" class="muted">无数据</td></tr>'}</tbody></table></div></div>
<h2>高频异常 Top</h2><div class="card"><div class="scroll"><table><thead><tr><th>规则</th><th class="num">次数</th><th>涉及应用</th></tr></thead><tbody>{rule_rows or '<tr><td colspan="3" class="muted">无异常</td></tr>'}</tbody></table></div></div>
<h2>每日异常分布</h2><div class="card"><div class="scroll"><table><thead><tr><th>日期</th><th class="num">异常</th><th class="num">严重</th><th class="num">关注</th><th class="num">缺失应用</th></tr></thead><tbody>{''.join(daily_rows)}</tbody></table></div></div>
<h2>数据完整性</h2><div class="card"><p>本期日报覆盖 {num(coverage.get('loaded_days'), 0)}/{num(coverage.get('expected_days'), 0)} 天；缺失：{missing_dates}</p></div>
<p class="muted">本报告由固定聚合逻辑生成，数字来自每日结构化 JSON，未由 AI 计算或改写。</p>
</div></body></html>"""
