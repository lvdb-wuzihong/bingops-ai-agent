"""完整 HTML 报告渲染（内联 CSS 单文件，上传 OSS 供运维查看）。

版式参考 docs/gke-inspect-povison-plus-web-20261125.html 的仪表盘风格
（KPI 卡片 / 徽标 / 条形占比 / 滚动表格），内容仍按现有五段契约渲染：
标题・总览・巡检结论・应用状态・异常表・趋势表・变更表・治理待办。

红线（SKILL 3/5）：数字/证据一律取自结构化 JSON；缺失数据显式标注（"数据缺失"/"-"），
不做推断、不编造；LLM 点评（narrative）已经过 P1 verify，嵌入前做 html.escape。
行内容先转义为局部变量再拼接，f-string 表达式只含简单变量名（避免嵌套引号）。
"""

from __future__ import annotations

import html as _html
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from .render import fmt, governance_todos, overview_line, report_title

_CSS = """
:root{
  --bg:#f4f6fb;--card:#fff;--line:#e3e8f0;--text:#1f2937;--muted:#6b7280;
  --crit:#dc2626;--warn:#d97706;--ok:#059669;--info:#2563eb;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
  font:14px/1.65 -apple-system,'Segoe UI','Microsoft YaHei','PingFang SC',sans-serif}
.wrap{max-width:1280px;margin:0 auto;padding:28px 20px 64px}
h1{font-size:24px;margin:0 0 4px}
h2{font-size:17px;margin:34px 0 12px;padding-left:10px;border-left:4px solid var(--info)}
.sub{color:var(--muted);margin:0 0 20px;font-size:13px}
.sub b{color:var(--text);font-weight:600}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px;
  box-shadow:0 1px 2px rgba(16,24,40,.04);margin-bottom:16px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;
  margin-bottom:16px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.kpi .label{color:var(--muted);font-size:12px;margin-bottom:6px}
.kpi .value{font-size:20px;font-weight:600;line-height:1.25}
.kpi .hint{color:var(--muted);font-size:12px;margin-top:4px}
.kpi.crit{border-left:4px solid var(--crit)}
.kpi.warn{border-left:4px solid var(--warn)}
.kpi.ok{border-left:4px solid var(--ok)}
.kpi.info{border-left:4px solid var(--info)}
.kpi.off{border-left:4px solid #9ca3af}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top;
  overflow-wrap:anywhere}
th{background:#f2f5fa;font-weight:600;color:#374151;white-space:nowrap;position:sticky;top:0}
tbody tr:hover{background:#fafcff}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.scroll{overflow-x:auto}
.mono{font-family:Consolas,'SF Mono',Menlo,monospace;font-size:12.5px}
.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;font-weight:600;
  white-space:nowrap}
.badge.crit{background:#fee2e2;color:#991b1b}
.badge.warn{background:#fef3c7;color:#92400e}
.badge.info{background:#dbeafe;color:#1e40af}
.badge.ok{background:#dcfce7;color:#166534}
.badge.off{background:#eef1f6;color:#6b7280}
.badge.up{background:#fee2e2;color:#991b1b}
.badge.down{background:#dcfce7;color:#166534}
.bar{display:inline-block;width:88px;height:8px;background:#eef1f6;border-radius:999px;
  overflow:hidden;vertical-align:middle;margin-right:8px}
.bar .fill{display:block;height:100%;border-radius:999px}
.fill.crit,.fill.up{background:var(--crit)}
.fill.warn{background:var(--warn)}
.fill.info{background:var(--info)}
.fill.ok,.fill.down{background:var(--ok)}
ul.findings{list-style:none;padding:0;margin:0}
ul.findings li{padding:10px 14px;border-radius:8px;margin-bottom:8px;border:1px solid var(--line);
  background:#fbfcfe}
ul.findings li.crit{border-left:4px solid var(--crit)}
ul.findings li.warn{border-left:4px solid var(--warn)}
ul.findings li.info{border-left:4px solid var(--info)}
ul.findings li.ok{border-left:4px solid var(--ok)}
ul.findings .t{font-weight:600}
ul.findings .d{color:#4b5563;font-size:13px}
.narrative{white-space:pre-wrap;background:#fafafa;border:1px solid var(--line);border-radius:8px;
  padding:12px;font-size:13px;word-break:break-all}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chip{display:inline-flex;align-items:center;gap:8px;border:1px solid var(--line);
  border-radius:999px;padding:4px 10px;background:#fbfcfe;font-size:13px}
a{color:var(--info);word-break:break-all}
.muted{color:var(--muted);font-size:11.5px;word-break:break-all}
.clue{margin:2px 0;font-size:12px}
.clue-type{display:inline-block;background:#eef3fb;border:1px solid #c5d9f1;border-radius:3px;
  padding:0 6px;margin-right:4px;color:var(--info)}
details.expr{margin-top:4px}
details.expr summary{cursor:pointer;color:var(--info);font-size:12px}
details.expr pre{white-space:pre-wrap;word-break:break-all;background:#f8fafc;
  border:1px solid var(--line);border-radius:6px;padding:8px;font-size:11px;
  max-width:360px;margin:4px 0 0}
.resource-scroll{max-height:520px;overflow:auto}
.resources td:first-child,.resources td:nth-child(2){min-width:110px}
.anomalies th:nth-child(2),.anomalies td:nth-child(2){min-width:76px}
.anomalies th:nth-child(3),.anomalies td:nth-child(3){min-width:100px}
.anomalies th:nth-child(4),.anomalies td:nth-child(4){min-width:90px}
.anomalies th:nth-child(8),.anomalies td:nth-child(8){max-width:380px}
footer{margin-top:36px;color:var(--muted);font-size:12.5px;line-height:1.8}
@media (max-width:960px){.wrap{padding:20px 14px 48px}h1{font-size:20px}}
"""

_SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}
_SEVERITY_TONE = {"critical": "crit", "warning": "warn", "info": "info"}
_FAILED_STATUS = {"failed", "error", "failure", "fail"}
_OK_STATUS = {"success", "succeeded", "ok", "done", "passed"}
_STATUS_TONE = {"健康": "ok", "异常": "warn", "数据缺失": "off"}
_MODE_LABEL = {"llm": "P1 LLM 叙事", "template": "P0 模板拼装"}
_PERCENT_METRICS = {"cpu", "memory", "disk"}  # 百分比口径，可直接映射为条形宽度
_UNSAFE_SCHEMES = ("javascript:", "data:", "vbscript:")  # 证据链接触发脚本时降级为文本
_METRIC_LABELS = {
    "cpu": "CPU 使用率",
    "memory": "内存使用率",
    "disk": "磁盘使用率",
    "disk_used_percent": "磁盘使用率",
    "memory_used_percent": "内存使用率",
    "restarts": "Pod 重启次数",
    "error_rate": "5xx 错误率",
    "request_rate": "请求速率",
    "latency_p99": "P99 时延",
    "request_total": "请求总数",
    "error_5xx_total": "5xx 报错数",
    "error_4xx_total": "4xx 报错数",
    "error_rate_daily": "5xx 比例（全天）",
    "latency_p99_daily": "P99 时延（全天）",
    "latency_avg_daily": "平均时延",
    "job_failed": "变更执行失败",
}
_URL_RE = re.compile(r"https?://[^\s<>]+")


def _esc(value: Any) -> str:
    return _html.escape("" if value is None else str(value))


def _evidence_link(url: Any) -> str:
    """证据链接（不改写 URL）：不安全 scheme 退化为纯文本，仍保留原文可读。"""
    text = "" if url is None else str(url)
    if not text:
        return ""
    if text.strip().lower().startswith(_UNSAFE_SCHEMES):
        return _esc(text)
    return f"<a href='{_esc(text)}'>证据</a>"


def _extract_promql(url: str) -> str:
    """从证据 URL 提取 PromQL（g0.expr 或 query 参数），用于折叠展示。"""
    try:
        params = parse_qs(urlparse(url).query)
    except ValueError:
        return ""
    for key in ("g0.expr", "query"):
        values = params.get(key)
        if values and values[0].strip():
            return values[0].strip()
    return ""


def _evidence_cell(url: Any) -> str:
    """证据单元格：链接 + 折叠的 PromQL，不在表格里铺长 URL。"""
    link = _evidence_link(url)
    if not link:
        return "-"
    text = "" if url is None else str(url)
    query = _extract_promql(text)
    if not query:
        return link
    return (
        f"{link}<details class='expr'><summary>查看 PromQL</summary>"
        f"<pre>{_esc(query)}</pre></details>"
    )


def _metric_label(metric: str) -> str:
    return _METRIC_LABELS.get(metric, metric)


def _metric_unit(metric: str) -> str:
    if metric in _PERCENT_METRICS or metric.endswith("_percent"):
        return "%"
    if metric in {"latency_p99", "latency_p99_daily", "latency_avg_daily"}:
        return "s"
    if metric == "request_rate":
        return " req/s"
    return ""


def _value_unit(value: Any, unit: str) -> str:
    return "-" if value is None else f"{_fmt(value)}{unit}"


def _display_metric(metric: str, value: Any) -> str:
    """值展示：error_rate 内部是 0-1 比例，展示时转百分比；其余按单位。"""
    if value is None:
        return "-"
    if metric in {"error_rate", "error_rate_daily"}:
        return f"{float(value) * 100:.2f}%"
    return _value_unit(value, _metric_unit(metric))


def _resource_status(item: dict) -> str:
    status = str(item.get("data_status") or "")
    error = str(item.get("query_error") or "")
    if status == "ok":
        return "<span class='badge ok'>有数据</span>"
    if status == "query_error":
        title = f" title='{_esc(error)}'" if error else ""
        return f"<span class='badge crit'{title}>查询失败</span>"
    return "<span class='badge off'>无数据</span>"


def _resource_row(item: dict) -> str:
    app_name = _esc(item.get("app_name") or "")
    resource = _esc(item.get("resource_name") or "")
    category = _esc(item.get("category") or "")
    namespace = _esc(item.get("namespace") or "")
    cluster = _esc(item.get("cluster") or "")
    if category == "app":
        scope_html = "app"
    else:
        scope_text = " / ".join(part for part in (namespace, cluster) if part)
        scope_html = (
            f"{category} · {scope_text}" if scope_text else f"{category} · namespace/cluster 未配置"
        )
    metric_raw = str(item.get("metric") or "")
    metric = _esc(_metric_label(metric_raw))
    avg = _display_metric(metric_raw, item.get("avg"))
    peak = _display_metric(metric_raw, item.get("max"))
    p95 = _display_metric(metric_raw, item.get("p95"))
    return (
        f"<tr><td>{app_name}</td><td>{resource}<div class='muted'>{scope_html}</div></td>"
        f"<td>{metric}</td><td class='num'>{avg}</td><td class='num'>{peak}</td>"
        f"<td class='num'>{p95}</td><td>{_resource_status(item)}</td></tr>"
    )


def _resource_section(items: list[dict]) -> str:
    rows = "".join(_resource_row(item) for item in items)
    return (
        "<div class='card'><p class='muted'>CPU / 内存 / 磁盘为相对 limit 的百分比，"
        ">100% 表示超过 limit；重启次数为窗口内增量。均值/最大/P95 为全天 5m 采样点的统计，"
        "5xx/P99 的最大值表示最差 5m，不是全天汇总；无数据/查询失败会显式标注。</p>"
        "<div class='scroll resource-scroll'><table class='resources'><thead><tr>"
        "<th>应用</th><th>资源</th><th>指标</th><th class='num'>均值</th>"
        "<th class='num'>最大</th><th class='num'>P95</th><th>状态</th>"
        "</tr></thead><tbody>" + rows + "</tbody></table></div></div>"
    )


_APP_SLI_COLUMNS = (
    ("request_total", "请求总数"),
    ("error_5xx_total", "5xx 报错数"),
    ("error_4xx_total", "4xx 报错数"),
    ("error_rate_daily", "5xx 比例（全天）"),
    ("latency_p99_daily", "P99 时延（全天）"),
    ("latency_avg_daily", "平均耗时"),
)


def _app_sli_value(metric: str, value: Any) -> str:
    if value is None:
        return "-"
    if metric in {"request_total", "error_5xx_total", "error_4xx_total"}:
        return f"{float(value):,.0f}"
    if metric == "error_rate_daily":
        return f"{float(value) * 100:.2f}%"
    return f"{float(value):.3f}s"


def _app_sli_section(items: list[dict]) -> str:
    grouped: dict[str, dict[str, dict]] = {}
    for item in items:
        app_name = str(item.get("app_name") or "")
        metric = str(item.get("metric") or "")
        if app_name and metric:
            grouped.setdefault(app_name, {})[metric] = item
    rows = []
    for app_name in sorted(grouped):
        metrics = grouped[app_name]
        cells = "".join(
            f"<td class='num'>{_app_sli_value(metric, (metrics.get(metric) or {}).get('value'))}</td>"
            for metric, _label in _APP_SLI_COLUMNS
        )
        statuses = [str(entry.get("data_status") or "") for entry in metrics.values()]
        if "query_error" in statuses:
            status = "<span class='badge crit'>查询失败</span>"
        elif "no_data" in statuses and all(s == "no_data" for s in statuses):
            status = "<span class='badge off'>无数据</span>"
        elif "no_data" in statuses:
            status = "<span class='badge off'>部分无数据</span>"
        else:
            status = "<span class='badge ok'>有数据</span>"
        rows.append(f"<tr><td>{_esc(app_name)}</td>{cells}<td>{status}</td></tr>")
    header = "".join(f"<th class='num'>{label}</th>" for _metric, label in _APP_SLI_COLUMNS)
    return (
        "<div class='card'><p class='muted'>全天口径来自 window_end 的 instant 查询"
        "（increase[24h] / 全天 histogram_quantile）；与资源明细的 5m 峰值口径不同。</p>"
        "<div class='scroll'><table><thead><tr><th>应用</th>" + header
        + "<th>状态</th></tr></thead><tbody>" + "".join(rows)
        + "</tbody></table></div></div>"
    )


def _narrative_html(text: str) -> str:
    """叙事展示：保留原文，长证据 URL 折叠成「证据链接」（href 不变）。"""
    escaped = _esc(text)
    return _URL_RE.sub(lambda match: f"<a href='{match.group(0)}'>证据链接</a>", escaped)


def _fmt(value: Any) -> str:
    """展示值：None 显示 '-'（避免字面 None 泄漏），其余沿用 render.fmt。"""
    return "-" if value is None else fmt(value)


def _as_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _clamp_width(value: float) -> int:
    return int(min(max(value, 0.0), 100.0))


def _usage_bar(anomaly: dict) -> str:
    """占比条（纯视觉编码，不新增数字文本）；非百分比指标不画。"""
    observed = _as_float(anomaly.get("observed"))
    metric = str(anomaly.get("metric") or "")
    if observed is None:
        return ""
    if metric in _PERCENT_METRICS:
        width = observed
    elif metric == "error_rate":
        width = observed * 100.0
    else:
        return ""
    tone = _SEVERITY_TONE.get(str(anomaly.get("severity")), "info")
    return (
        f"<span class='bar'><span class='fill {tone}' "
        f"style='width:{_clamp_width(width)}%'></span></span>"
    )


def _clues_block(anomaly: dict) -> str:
    """异常行线索块（P2）：每条线索一行（类型标签 + 事实文本 + 证据链接）。"""
    clues = anomaly.get("clues") or []
    if not clues:
        return "<div class='muted'>无线索</div>"
    parts = []
    for clue in clues:
        ctype = _esc(clue.get("type") or "")
        text = _esc(clue.get("text") or "")
        link = _evidence_link(clue.get("evidence_url"))
        parts.append(
            f"<div class='clue'><span class='clue-type'>{ctype}</span> {text} {link}</div>"
        )
    return "".join(parts)


def _finding_item(anomaly: dict) -> str:
    """巡检结论里的一条 finding（GKE 模板 ul.findings 版式）。"""
    severity = str(anomaly.get("severity") or "")
    tone = _SEVERITY_TONE.get(severity, "info")
    metric_raw = str(anomaly.get("metric") or "")
    title = (
        f"<span class='badge {tone}'>{_esc(severity)}</span> "
        f"{_esc(anomaly.get('app_name'))} / {_esc(anomaly.get('resource_name'))} · "
        f"{_esc(_metric_label(metric_raw))} 观测 "
        f"{_display_metric(metric_raw, anomaly.get('observed'))}"
    )
    details = [f"阈值 {_display_metric(metric_raw, anomaly.get('threshold'))}"]
    if anomaly.get("duration_minutes") is not None:
        details.append(f"持续 {_fmt(anomaly.get('duration_minutes'))} 分钟")
    if anomaly.get("summary"):
        details.append(_esc(anomaly.get("summary")))
    evidence_link = _evidence_link(anomaly.get("evidence_url"))
    if evidence_link:
        details.append(evidence_link)
    detail_text = " · ".join(details)
    return (
        f"<li class='{tone}'><div class='t'>{title}</div>"
        f"<div class='d'>{detail_text}</div></li>"
    )


def _anomaly_row(anomaly: dict) -> str:
    severity = str(anomaly.get("severity") or "")
    tone = _SEVERITY_TONE.get(severity, "info")
    app_name = _esc(anomaly.get("app_name"))
    resource = _esc(anomaly.get("resource_name"))
    metric_raw = str(anomaly.get("metric") or "")
    metric_label = _esc(_metric_label(metric_raw))
    metric_extra = (
        f"<div class='muted'>{_esc(metric_raw)}</div>"
        if metric_raw and _metric_label(metric_raw) != metric_raw
        else ""
    )
    observed = _display_metric(metric_raw, anomaly.get("observed"))
    threshold = _display_metric(metric_raw, anomaly.get("threshold"))
    if anomaly.get("duration_minutes") is not None:
        duration = _fmt(anomaly.get("duration_minutes")) + " 分钟"
    else:
        duration = "-"
    evidence_raw = "" if anomaly.get("evidence_url") is None else str(anomaly.get("evidence_url"))
    summary = _esc(anomaly.get("summary") or "")
    extra = f"<div>{summary}</div>" if summary else ""
    clues = _clues_block(anomaly)
    return (
        f"<tr><td><span class='badge {tone}'>{_esc(severity)}</span></td>"
        f"<td>{app_name}</td><td>{resource}</td><td>{metric_label}{metric_extra}</td>"
        f"<td class='num'>{_usage_bar(anomaly)}{observed}</td>"
        f"<td class='num'>{threshold}</td><td>{duration}</td>"
        f"<td>{_evidence_cell(evidence_raw)}{extra}</td>"
        f"<td>{clues}</td></tr>"
    )


def _trend_row(risk: dict) -> str:
    app_name = _esc(risk.get("app_name"))
    resource = _esc(risk.get("resource_name"))
    metric_raw = str(risk.get("metric") or "")
    metric = _esc(_metric_label(metric_raw))
    observed = _display_metric(metric_raw, risk.get("observed"))
    base = _display_metric(metric_raw, risk.get("base_value"))
    direction = str(risk.get("direction") or "up")
    arrow = "&#9650;" if direction == "up" else "&#9660;"
    tone = "up" if direction == "up" else "down"
    change_value = _as_float(risk.get("change_pct"))
    change = _esc(_fmt(risk.get("change_pct")))
    bar = ""
    if change_value is not None:
        bar = (
            f" <span class='bar'><span class='fill {tone}' "
            f"style='width:{_clamp_width(abs(change_value))}%'></span></span>"
        )
    text = _esc(risk.get("trend") or "")
    evidence_link = _evidence_cell(risk.get("evidence_url"))
    return (
        f"<tr><td>{app_name}</td><td>{resource}</td><td>{metric}</td>"
        f"<td class='num'>{observed}</td><td class='num'>{base}</td>"
        f"<td><span class='badge {tone}'>{arrow} {change}%</span>{bar}</td>"
        f"<td>{text}</td><td>{evidence_link}</td></tr>"
    )


def _status_badge(status: str) -> str:
    normalized = status.strip().lower()
    if normalized in _FAILED_STATUS:
        tone = "crit"
    elif normalized in _OK_STATUS:
        tone = "ok"
    else:
        tone = "off"
    return f"<span class='badge {tone}'>{_esc(status or '-')}</span>"


def _change_row(change: dict) -> str:
    app_name = _esc(change.get("app_name") or "未归集")
    tag = _esc(change.get("tag") or "-")
    env = _esc(change.get("env") or "-")
    status = _status_badge(str(change.get("status") or ""))
    triggered_by = _esc(change.get("triggered_by") or "-")
    ticket_no = _esc(change.get("ticket_no") or "-")
    return (
        f"<tr><td>{app_name}</td><td>{tag}</td><td>{env}</td>"
        f"<td>{status}</td><td>{triggered_by}</td><td>{ticket_no}</td></tr>"
    )


def _app_chip(app: dict, reasons: dict) -> str:
    name = str(app.get("app_name") or "")
    status = str(app.get("status") or "")
    tone = _STATUS_TONE.get(status, "off")
    count_value = _as_float(app.get("anomalies"))
    count = ""
    if count_value is not None and count_value > 0:
        count = f"<span class='muted'>{_fmt(app.get('anomalies'))} 项</span>"
    reason = reasons.get(name)
    title = f" title='{_esc(reason)}'" if reason else ""
    return (
        f"<span class='chip'{title}>{_esc(name)}"
        f"<span class='badge {tone}'>{_esc(status or '-')}</span>{count}</span>"
    )


def _kpi(label: str, value: str, hint: str, tone: str = "") -> str:
    css_class = f"kpi {tone}".strip()
    return (
        f"<div class='{css_class}'><div class='label'>{label}</div>"
        f"<div class='value'>{value}</div><div class='hint'>{hint}</div></div>"
    )


def _kpi_cards(struct: dict) -> str:
    anomalies = struct.get("anomalies") or []
    counts = {"critical": 0, "warning": 0, "info": 0}
    for anomaly in anomalies:
        severity = str(anomaly.get("severity") or "")
        counts[severity] = counts.get(severity, 0) + 1
    total = len(anomalies)
    missing = len(struct.get("apps_missing_data") or [])
    changes = struct.get("changes") or []
    failed = sum(
        1 for change in changes if str(change.get("status") or "").lower() in _FAILED_STATUS
    )
    trends = [risk for risk in struct.get("risks") or [] if risk.get("type") == "trend"]
    clue_count = sum(len(anomaly.get("clues") or []) for anomaly in anomalies)
    teams = [team for team in (struct.get("teams") or []) if team]

    anomaly_tone = "crit" if counts["critical"] else ("warn" if total else "ok")
    if total:
        anomaly_hint = f"严重 {counts['critical']} / 关注 {counts['warning'] + counts['info']}"
    else:
        anomaly_hint = "无异常"
    if failed:
        change_hint = f"失败 {failed} 次"
    elif changes:
        change_hint = "无失败记录"
    else:
        change_hint = "无变更"
    cards = [
        _kpi(
            "巡检应用",
            _fmt(struct.get("apps_inspected") or 0),
            f"{len(teams)} 个团队" if teams else "全量范围",
        ),
        _kpi("异常项", _fmt(total), anomaly_hint, anomaly_tone),
        _kpi(
            "数据缺失",
            _fmt(missing),
            "指标无数据或未完整巡检" if missing else "采集完整",
            "warn" if missing else "ok",
        ),
        _kpi(
            "昨日变更",
            _fmt(len(changes)),
            change_hint,
            "warn" if failed else "",
        ),
        _kpi(
            "趋势关注",
            _fmt(len(trends)),
            "较基线均值超阈值" if trends else "无显著变化",
            "warn" if trends else "ok",
        ),
        _kpi(
            "根因线索",
            _fmt(clue_count),
            "变更 / 拓扑 / git" if clue_count else "暂无线索",
            "info" if clue_count else "",
        ),
    ]
    return "<div class='cards'>" + "".join(cards) + "</div>"


def _meta_line(struct: dict) -> str:
    teams = [str(team) for team in (struct.get("teams") or []) if team]
    team_text = "、".join(_esc(team) for team in teams) if teams else "全量"
    date_text = _esc(struct.get("report_date") or "-")
    apps_text = _fmt(struct.get("apps_inspected") or 0)
    generated = _esc(struct.get("generated_at") or "-")
    return (
        f"<p class='sub'>团队 <b>{team_text}</b> · 报告日期 <b>{date_text}</b>"
        f" · 巡检应用 <b>{apps_text}</b> 个 · 生成于 {generated}</p>"
    )


def _conclusion(struct: dict, narrative: str | None) -> str:
    """巡检结论：P1 叙事优先，否则用规则产出的 findings 列表（GKE 版式）。"""
    if narrative and narrative.strip():
        return (
            f"<div class='card'><div class='narrative'>"
            f"{_narrative_html(narrative.strip())}</div></div>"
        )
    anomalies = sorted(
        struct.get("anomalies") or [],
        key=lambda anomaly: _SEVERITY_ORDER.get(str(anomaly.get("severity")), 9),
    )
    if not anomalies:
        missing = len(struct.get("apps_missing_data") or [])
        if missing:
            detail = f"存在 {_fmt(missing)} 个数据缺失应用，见待办建议；报告未做推断。"
        else:
            detail = "各项检查项均在阈值内。"
        return (
            "<div class='card'><ul class='findings'><li class='ok'>"
            "<div class='t'>本次巡检未发现阈值命中异常</div>"
            f"<div class='d'>{detail}</div></li></ul></div>"
        )
    items = "".join(_finding_item(anomaly) for anomaly in anomalies)
    return f"<div class='card'><ul class='findings'>{items}</ul></div>"


def render_html(struct: dict, narrative: str | None = None) -> str:
    parts: list[str] = [
        "<!DOCTYPE html><html lang='zh'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{_esc(struct.get('report_date'))} 巡检日报</title>",
        f"<style>{_CSS}</style></head><body><div class='wrap'>",
        f"<h1>{_esc(report_title(struct))}</h1>",
        _meta_line(struct),
        _kpi_cards(struct),
        f"<div class='card'>{_esc(overview_line(struct))}</div>",
        "<h2>巡检结论</h2>",
        _conclusion(struct, narrative),
    ]

    apps_summary = struct.get("apps_summary") or []
    if apps_summary:
        reasons = (struct.get("governance") or {}).get("missing_reasons") or {}
        chips = "".join(_app_chip(app, reasons) for app in apps_summary)
        parts.append("<h2>应用状态</h2>")
        parts.append(f"<div class='card'><div class='chips'>{chips}</div></div>")

    resource_metrics = struct.get("resource_metrics") or []
    app_sli = struct.get("app_sli") or []
    if app_sli:
        parts.append("<h2>应用 SLI 全天汇总</h2>")
        parts.append(_app_sli_section(app_sli))
    range_metrics = [item for item in resource_metrics if item.get("kind") != "instant"]
    if range_metrics:
        parts.append("<h2>资源明细（已配置检查项）</h2>")
        parts.append(_resource_section(range_metrics))

    anomalies = sorted(
        struct.get("anomalies") or [],
        key=lambda anomaly: _SEVERITY_ORDER.get(str(anomaly.get("severity")), 9),
    )
    parts.append("<h2>异常项</h2>")
    if anomalies:
        rows = "".join(_anomaly_row(anomaly) for anomaly in anomalies)
        parts.append(
            "<div class='card'><div class='scroll'><table class='anomalies'><thead><tr>"
            "<th>级别</th><th>应用</th><th>资源</th><th>指标</th>"
            "<th class='num'>观测</th><th class='num'>阈值</th><th>持续</th>"
            "<th>证据</th><th>线索</th></tr></thead><tbody>"
            + rows
            + "</tbody></table></div></div>"
        )
    else:
        parts.append("<div class='card'><p class='muted'>无</p></div>")

    trends = [risk for risk in struct.get("risks") or [] if risk.get("type") == "trend"]
    parts.append("<h2>趋势关注（昨日 vs 近 7 日均值）</h2>")
    if trends:
        rows = "".join(_trend_row(risk) for risk in trends)
        parts.append(
            "<div class='card'><div class='scroll'><table><thead><tr>"
            "<th>应用</th><th>资源</th><th>指标</th><th class='num'>昨日</th>"
            "<th class='num'>近 7 日均值</th><th>变化</th><th>说明</th><th>证据</th>"
            "</tr></thead><tbody>" + rows + "</tbody></table></div></div>"
        )
    else:
        parts.append("<div class='card'><p class='muted'>无显著趋势变动</p></div>")

    changes = struct.get("changes") or []
    parts.append("<h2>昨日变更回顾</h2>")
    if changes:
        rows = "".join(_change_row(change) for change in changes)
        parts.append(
            "<div class='card'><div class='scroll'><table><thead><tr>"
            "<th>应用</th><th>tag</th><th>环境</th><th>结果</th>"
            "<th>执行人</th><th>工单</th></tr></thead><tbody>"
            + rows
            + "</tbody></table></div></div>"
        )
    else:
        parts.append("<div class='card'><p class='muted'>无</p></div>")

    parts.append("<h2>待办建议</h2>")
    todos = governance_todos(struct, struct.get("governance") or {})
    if todos:
        items = "".join(
            f"<li class='info'><div class='d'>{_esc(todo)}</div></li>" for todo in todos
        )
        parts.append(f"<div class='card'><ul class='findings'>{items}</ul></div>")
    else:
        parts.append(
            "<div class='card'><ul class='findings'><li class='ok'>"
            "<div class='d'>无治理待办</div></li></ul></div>"
        )

    generated = _esc(struct.get("generated_at") or "-")
    if narrative and narrative.strip():
        mode = _MODE_LABEL["llm"]
    else:
        mode = _MODE_LABEL.get(str(struct.get("report_mode") or ""), "-")
    parts.append(
        f"<footer>生成时间：{generated} · 报告模式：{mode}<br>"
        "数字与证据由规则引擎计算；标注“数据缺失”的应用表示监控源未返回完整数据，"
        "报告未做推断。</footer>"
    )
    parts.append("</div></body></html>")
    return "".join(parts)
