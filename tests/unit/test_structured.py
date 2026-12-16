"""契约 JSON 组装：数据缺失判定、未映射去重、治理待办聚合。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from inspection_agent.pipeline.collect import AppData, MetricSnapshot, ReportData
from inspection_agent.report.render import governance_todos
from inspection_agent.report.structured import build_structured
from inspection_agent.sources.prometheus import WindowStats


def make_report(apps: list[AppData]) -> ReportData:
    now = datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc)
    return ReportData(
        report_date="2026-11-25",
        timezone="UTC",
        window_start=now - timedelta(hours=24),
        window_end=now,
        teams=["t"],
        apps=apps,
        ungrouped_changes=[],
        changes_domain_error=None,
        truncated_teams=[],
    )


def make_snapshot(
    *, stats: WindowStats | None, error: str | None = None,
    instant: bool = False, value: float | None = None,
) -> MetricSnapshot:
    return MetricSnapshot(
        resource_id=1,
        resource_name="r",
        category="pod",
        metric="cpu",
        expr="x",
        step_seconds=300,
        stats=stats,
        series=[],
        query_error=error,
        instant=instant,
        value=value,
    )


def test_all_metric_errors_mark_app_data_missing():
    app = AppData(
        app_id=1,
        app_name="A",
        app_code="a",
        team="t",
        metrics=[make_snapshot(stats=None, error="Name or service not known")],
    )
    struct = build_structured(
        make_report([app]), None, [], [], datetime.now(timezone.utc)  # type: ignore[arg-type]
    )
    assert struct["apps_summary"][0]["status"] == "数据缺失"
    assert struct["apps_missing_data"] == ["A"]
    assert "Name or service not known" in struct["governance"]["missing_reasons"]["A"]


def test_no_metrics_mark_app_data_missing():
    app = AppData(app_id=1, app_name="A", app_code="a", team="t")
    struct = build_structured(
        make_report([app]), None, [], [], datetime.now(timezone.utc)  # type: ignore[arg-type]
    )
    assert struct["apps_summary"][0]["status"] == "数据缺失"
    assert "无指标数据" in struct["governance"]["missing_reasons"]["A"]


def test_instant_metrics_go_to_app_sli():
    app = AppData(
        app_id=1,
        app_name="A",
        app_code="a",
        team="t",
        metrics=[
            make_snapshot(
                stats=WindowStats(avg=100, max=100, p95=100, series_count=1),
                instant=True,
                value=100.0,
            )
        ],
    )
    struct = build_structured(
        make_report([app]), None, [], [], datetime.now(timezone.utc)  # type: ignore[arg-type]
    )
    assert struct["app_sli"] == [
        {
            "app_name": "A",
            "metric": "cpu",
            "value": 100.0,
            "data_status": "ok",
            "query_error": "",
        }
    ]
    assert struct["resource_metrics"][0]["kind"] == "instant"
    assert struct["resource_metrics"][0]["value"] == 100.0


def test_resource_metrics_include_stats_and_status():
    app = AppData(
        app_id=1,
        app_name="A",
        app_code="a",
        team="t",
        metrics=[
            make_snapshot(stats=WindowStats(avg=1.5, max=2.5, p95=2.0, series_count=3)),
            make_snapshot(stats=None, error="timeout"),
        ],
    )
    struct = build_structured(
        make_report([app]), None, [], [], datetime.now(timezone.utc)  # type: ignore[arg-type]
    )
    items = struct["resource_metrics"]
    assert len(items) == 2
    assert items[0]["resource_name"] == "r"
    assert items[0]["avg"] == 1.5 and items[0]["max"] == 2.5
    assert items[0]["data_status"] == "ok"
    assert items[1]["data_status"] == "query_error"
    assert "timeout" in items[1]["query_error"]


def test_unmapped_resources_deduped():
    app = AppData(
        app_id=1,
        app_name="A",
        app_code="a",
        team="t",
        metrics=[make_snapshot(stats=WindowStats(avg=1, max=1, p95=1, series_count=1))],
        unmapped_resources=["r1", "r1", "r2"],
    )
    struct = build_structured(
        make_report([app]), None, [], [], datetime.now(timezone.utc)  # type: ignore[arg-type]
    )
    assert struct["governance"]["unmapped_resources"] == [
        {"app_name": "A", "resource": "r1"},
        {"app_name": "A", "resource": "r2"},
    ]


def test_k8s_resource_without_namespace_cluster_is_governed():
    app = AppData(
        app_id=1,
        app_name="A",
        app_code="a",
        team="t",
        resources=[{"name": "r", "fields": {}}],
        metrics=[make_snapshot(stats=WindowStats(avg=1, max=1, p95=1, series_count=1))],
    )
    struct = build_structured(
        make_report([app]), None, [], [], datetime.now(timezone.utc)  # type: ignore[arg-type]
    )
    assert struct["governance"]["unscoped_resources"] == [
        {"app_name": "A", "resource": "r", "missing": ["namespace", "cluster"]}
    ]
    todos = governance_todos(struct, struct["governance"])
    assert any("CMDB 资源缺少" in todo for todo in todos)


def test_unmapped_resources_keep_model_code():
    app = AppData(
        app_id=1,
        app_name="A",
        app_code="a",
        team="t",
        metrics=[make_snapshot(stats=WindowStats(avg=1, max=1, p95=1, series_count=1))],
        unmapped_resources=["juice-job-prod"],
        unmapped_details=[{"name": "juice-job-prod", "model_code": "k8s_service"}],
    )
    struct = build_structured(
        make_report([app]), None, [], [], datetime.now(timezone.utc)  # type: ignore[arg-type]
    )
    assert struct["governance"]["unmapped_resources"] == [
        {"app_name": "A", "resource": "juice-job-prod", "model_code": "k8s_service"}
    ]
    todos = governance_todos(struct, struct["governance"])
    assert "k8s_service" in todos[0]


def test_governance_todos_group_unmapped_by_app():
    struct = {
        "apps_missing_data": [],
        "changes": [],
        "governance": {
            "unmapped_resources": [
                {"app_name": "A", "resource": "r1"},
                {"app_name": "A", "resource": "r1"},
                {"app_name": "A", "resource": "r2"},
                {"app_name": "B", "resource": "r3"},
            ]
        },
    }
    todos = governance_todos(struct, struct["governance"])
    assert len(todos) == 2
    assert "A（2 个" in todos[0]
    assert "B（1 个" in todos[1]
