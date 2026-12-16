"""完整 HTML 报告渲染：仪表盘版式锚点、缺失态、None 泄漏与转义回归。"""

from __future__ import annotations

from inspection_agent.report.html import render_html


def make_struct() -> dict:
    return {
        "report_date": "2026-09-02",
        "generated_at": "2026-09-03T10:00:00+08:00",
        "apps_inspected": 3,
        "apps_missing_data": ["故障应用"],
        "apps_summary": [
            {"app_name": "订单中心", "status": "异常", "anomalies": 1},
            {"app_name": "支付网关", "status": "异常", "anomalies": 1},
            {"app_name": "故障应用", "status": "数据缺失", "anomalies": 0},
        ],
        "anomalies": [
            {
                "rule": "disk_usage",
                "severity": "critical",
                "app_id": 2,
                "app_name": "支付网关",
                "resource_id": 103,
                "resource_name": "ecs-pay-01",
                "metric": "disk",
                "observed": 96.0,
                "threshold": 95.0,
                "duration_minutes": None,
                "evidence_url": "http://prom.example.com/graph?g0.expr=disk",
                "clues": [
                    {
                        "type": "change",
                        "text": "昨日 v2.0.0 发布（工单 T-78，结果 success）后出现",
                        "evidence_url": "T-78",
                    }
                ],
            },
            {
                "rule": "cpu_high",
                "severity": "warning",
                "app_id": 1,
                "app_name": "订单中心",
                "resource_id": 101,
                "resource_name": "ecs-order-03",
                "metric": "cpu",
                "observed": 85.0,
                "threshold": 80.0,
                "duration_minutes": 1440.0,
                "evidence_url": "http://prom.example.com/graph?g0.expr=cpu",
                "summary": "持续高水位",
            },
        ],
        "risks": [
            {
                "type": "trend",
                "app_name": "订单中心",
                "resource_name": "ecs-order-03",
                "metric": "disk",
                "observed": 93.8,
                "base_value": 75.7,
                "change_pct": 23.9,
                "direction": "up",
                "window_days": 7,
                "trend": "近 7 日均值 75.7 → 昨日 93.8，上升 23.9%",
                "evidence_url": "http://prom.example.com/graph?g0.expr=disk&range=192h",
            }
        ],
        "changes": [
            {
                "app_name": "订单中心",
                "tag": "v1.2.3",
                "env": "prod",
                "status": "failed",
                "triggered_by": "3",
                "ticket_no": "T-77",
            },
            {
                "app_name": "支付网关",
                "tag": "v2.0.0",
                "env": "prod",
                "status": "success",
                "triggered_by": "3",
                "ticket_no": "T-78",
            },
        ],
        "governance": {"missing_reasons": {"故障应用": "平台 /api/v1/cmdb/apps/999 HTTP 500"}},
        "teams": ["平台组"],
        "report_mode": "template",
    }


def test_render_dashboard_sections_and_kpis():
    html = render_html(make_struct())
    for anchor in ("巡检结论", "应用状态", "异常项", "趋势关注", "昨日变更回顾", "待办建议"):
        assert anchor in html
    assert "<div class='cards'>" in html
    assert "kpi crit" in html and "badge warn" in html
    assert "数据缺失" in html and "故障应用" in html
    assert "clue-type" in html
    assert "badge crit'>failed" in html and "badge ok'>success" in html
    # 异常表沿用列宽下限类，长证据链接不挤压应用/资源/指标列
    assert "class='anomalies'" in html
    # 证据链接与说明均渲染
    assert "http://prom.example.com/graph?g0.expr=disk" in html
    assert "持续高水位" in html


def test_narrative_is_escaped_in_conclusion():
    html = render_html(make_struct(), "一、总览：<script>alert(1)</script>")
    assert "narrative" in html
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_narrative_urls_are_collapsed_to_link():
    html = render_html(make_struct(), "证据: http://prom.example.com/graph?g0.expr=disk")
    assert ">证据链接</a>" in html
    assert "http://prom.example.com/graph?g0.expr=disk" in html  # href 保留


def test_evidence_cell_collapses_promql_and_labels_metric():
    html = render_html(make_struct())
    assert "查看 PromQL" in html
    assert "<details class='expr'>" in html
    assert "磁盘使用率" in html and "CPU 使用率" in html


def test_app_sli_daily_summary_section():
    struct = make_struct()
    struct["app_sli"] = [
        {"app_name": "支付网关", "metric": "request_total", "value": 123456, "data_status": "ok"},
        {"app_name": "支付网关", "metric": "error_5xx_total", "value": 15, "data_status": "ok"},
        {"app_name": "支付网关", "metric": "error_4xx_total", "value": 30, "data_status": "ok"},
        {"app_name": "支付网关", "metric": "error_rate_daily", "value": 0.0123, "data_status": "ok"},
        {"app_name": "支付网关", "metric": "latency_p99_daily", "value": 0.75, "data_status": "ok"},
        {"app_name": "支付网关", "metric": "latency_avg_daily", "value": 0.12, "data_status": "ok"},
    ]
    html = render_html(struct)
    assert "应用 SLI 全天汇总" in html
    assert "123,456" in html
    assert "1.23%" in html
    assert "0.750s" in html
    assert "None" not in html


def test_resource_detail_section_renders_metrics():
    struct = make_struct()
    struct["resource_metrics"] = [
        {
            "app_name": "支付网关",
            "resource_name": "ecs-pay-01",
            "category": "host",
            "metric": "cpu",
            "avg": 10.5,
            "max": 85.0,
            "p95": 70.0,
            "series_count": 1,
            "data_status": "ok",
            "query_error": "",
        },
        {
            "app_name": "支付网关",
            "resource_name": "ecs-pay-01",
            "category": "host",
            "metric": "memory",
            "avg": None,
            "max": None,
            "p95": None,
            "series_count": 0,
            "data_status": "no_data",
            "query_error": "",
        },
    ]
    html = render_html(struct)
    assert "资源明细（已配置检查项）" in html
    assert "CPU 使用率" in html and "85%" in html
    assert "内存使用率" in html and "无数据" in html


def test_missing_optional_fields_no_none_leak():
    struct = {
        "report_date": "2026-09-05",
        "anomalies": [
            {
                "severity": "warning",
                "app_name": "A",
                "resource_name": "r",
                "metric": "cpu",
                "observed": 1.0,
                "evidence_url": "http://e",
            }
        ],
        "changes": [{}],
        "risks": [{"type": "trend", "metric": "disk", "observed": 1.0, "direction": "down"}],
    }
    html = render_html(struct)
    assert "None" not in html
    assert "title='None'" not in html


def test_untrusted_text_is_escaped():
    struct = make_struct()
    struct["anomalies"][0]["app_name"] = "<img src=x onerror=alert(1)>"
    struct["anomalies"][0]["evidence_url"] = "javascript:alert(1)"
    html = render_html(struct)
    assert "<img src=x" not in html
    assert "&lt;img src=x" in html


def test_minimal_struct_renders_empty_states():
    html = render_html({"report_date": "2026-09-05", "anomalies": []})
    assert "本次巡检未发现阈值命中异常" in html
    assert "无显著趋势变动" in html
    assert "无治理待办" in html
