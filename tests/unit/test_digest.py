"""周报/月报聚合：日 JSON 读取、周期对比、HTML 渲染。"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

from inspection_agent.report.digest import build_digest, render_digest_html


def _daily(
    *,
    app: str = "app-a",
    anomalies: int = 1,
    error_rate: float = 0.02,
    request_rate: float = 100.0,
    latency_p99: float = 1.2,
    change_failed: bool = False,
) -> dict:
    anomaly_rows = [
        {
            "rule": "memory_high",
            "severity": "warning",
            "app_name": app,
            "resource_name": f"{app}-prod",
            "metric": "memory",
            "observed": 95.0,
            "threshold": 90.0,
            "evidence_url": "http://prom.example.com/graph?g0.expr=memory",
        }
        for _ in range(anomalies)
    ]
    return {
        "report_date": "2026-11-27",
        "apps_summary": [{"app_name": app, "status": "异常", "anomalies": anomalies}],
        "apps_missing_data": [],
        "anomalies": anomaly_rows,
        "risks": [],
        "changes": [
            {
                "app_name": app,
                "status": "failed" if change_failed else "success",
                "tag": "v1",
                "ticket_no": "T-1",
            }
        ],
        "resource_metrics": [
            {
                "app_name": app,
                "resource_name": app,
                "category": "app",
                "metric": "error_rate",
                "avg": error_rate / 2,
                "max": error_rate,
                "p95": error_rate,
                "data_status": "ok",
            },
            {
                "app_name": app,
                "resource_name": app,
                "category": "app",
                "metric": "request_rate",
                "avg": request_rate,
                "max": request_rate,
                "p95": request_rate,
                "data_status": "ok",
            },
            {
                "app_name": app,
                "resource_name": app,
                "category": "app",
                "metric": "latency_p99",
                "avg": latency_p99 / 2,
                "max": latency_p99,
                "p95": latency_p99,
                "data_status": "ok",
            },
        ],
        "governance": {"unmapped_resources": [], "unscoped_resources": []},
    }


def _write(tmp_path: Path, day: str, data: dict) -> None:
    target = tmp_path / day
    target.mkdir(parents=True)
    (target / "anomalies.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )


def test_build_digest_compares_week(tmp_path):
    _write(tmp_path, "2026-11-27", _daily(anomalies=2, error_rate=0.02))
    _write(tmp_path, "2026-11-28", _daily(anomalies=0, error_rate=0.01))
    _write(tmp_path, "2026-11-21", _daily(anomalies=1, error_rate=0.01, change_failed=True))
    digest = build_digest(
        tmp_path, "week", date(2026, 11, 28), generated_at=datetime(2026, 11, 29, tzinfo=timezone.utc)
    )
    assert digest["period"] == "weekly"
    assert digest["kpi"]["anomalies_current"] == 2
    assert digest["kpi"]["anomalies_previous"] == 1
    assert digest["kpi"]["changes_failed_current"] == 0
    assert digest["coverage"]["loaded_days"] == 2
    assert digest["coverage"]["expected_days"] == 7
    assert "2026-11-22" in digest["coverage"]["missing_dates"]
    app = digest["apps"][0]
    assert app["app_name"] == "app-a"
    assert app["current_anomalies"] == 2 and app["previous_anomalies"] == 1
    error = next(m for m in app["metrics"] if m["metric"] == "error_rate")
    assert error["current"] == 0.02 and error["previous"] == 0.01
    assert error["change_pct"] == 100.0
    assert digest["rules"][0]["rule"] == "memory_high"


def test_render_digest_html_has_comparison_and_no_none(tmp_path):
    _write(tmp_path, "2026-11-28", _daily())
    _write(tmp_path, "2026-11-21", _daily(error_rate=0.01))
    digest = build_digest(tmp_path, "week", date(2026, 11, 28))
    html = render_digest_html(digest)
    assert "巡检周报" in html
    assert "应用对比" in html
    assert "5xx 错误率" in html
    assert "2.00%" in html
    assert "None" not in html


def test_month_period_uses_30_days(tmp_path):
    _write(tmp_path, "2026-11-28", _daily())
    digest = build_digest(tmp_path, "month", date(2026, 11, 28))
    assert digest["period"] == "monthly"
    assert digest["coverage"]["expected_days"] == 30
    assert digest["range"]["start"] == "2026-10-30"
    assert digest["previous_range"]["end"] == "2026-10-29"


def test_report_loader_supports_oss_backed_daily_data(tmp_path):
    reports = {date(2026, 11, 28): _daily()}

    def loader(day: date) -> dict | None:
        return reports.get(day)

    digest = build_digest(
        tmp_path, "week", date(2026, 11, 28), report_loader=loader
    )
    assert digest["coverage"]["loaded_days"] == 1
    assert digest["kpi"]["anomalies_current"] == 1
