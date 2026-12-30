"""采集 selector 单测：K8s pod 用名称/前缀，主机用 IP；防止 Pod IP 与 RE2 非法转义。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from inspection_agent.config import ScopeConfig, load_config
from inspection_agent.pipeline.collect import (
    AppData,
    _app_inner,
    _attribute_changes,
    _build_cluster,
    _build_namespace,
    _build_selector,
    _extract_target_ids,
    _match_by_target_resources,
    _query_app_instant,
    _render_template,
)
from inspection_agent.sources import Sources
from inspection_agent.sources.prometheus import MetricSeries, normalize_vector


def test_pod_selector_uses_pod_name_not_ip():
    resource = {"model_code": "k8s_pod", "name": "app-order-0", "fields": {"ip": "10.0.0.9"}}
    selector = _build_selector(resource, "pod")
    assert selector == "^app-order-0$"
    assert "10.0.0.9" not in selector
    assert "\\-" not in selector


def test_workload_selector_uses_name_prefix():
    resource = {"model_code": "k8s_workload", "name": "app-order", "fields": {"ip": "10.0.0.9"}}
    selector = _build_selector(resource, "pod")
    assert selector == "^app-order.*$"
    assert "10.0.0.9" not in selector


def test_workload_selector_does_not_escape_hyphen_for_re2():
    """RE2 不接受 \\-；带连字符的资源名必须原样保留。"""
    resource = {
        "model_code": "k8s_workload",
        "name": "app-povison-soa-test",
        "fields": {},
    }
    selector = _build_selector(resource, "pod")
    assert selector == "^app-povison-soa-test.*$"
    assert "\\-" not in selector


def test_pod_selector_prefers_fields_pod():
    resource = {
        "model_code": "k8s_workload",
        "name": "app-order",
        "fields": {"pod": "app-order-7c9-x1"},
    }
    assert _build_selector(resource, "pod") == "^app-order-7c9-x1$"


def test_host_selector_still_prefers_ip():
    resource = {"model_code": "aliyun_ecs", "name": "ecs-1", "fields": {"ip": "10.0.0.3"}}
    assert _build_selector(resource, "host") == "^10\\.0\\.0\\.3$"


def test_rds_selector_falls_back_to_instance_id():
    resource = {
        "model_code": "aliyun_rds",
        "name": "povison-main",
        "fields": {"instance_id": "rm-xxx"},
    }
    assert _build_selector(resource, "rds") == "^rm-xxx$"


def test_workload_category_selector_is_exact_deployment():
    """k8s_workload 走 deployment owner_name 精确匹配，不再用 Pod 前缀。"""
    resource = {
        "model_code": "k8s_workload",
        "name": "app-gateway",
        "fields": {"ip": "10.0.0.9", "namespace": "prod"},
    }
    assert _build_selector(resource, "k8s_workload") == "^app-gateway$"


def test_render_template_replaces_namespace():
    expr = _render_template(
        'pod=~"{selector}", namespace=~"{namespace}"',
        "^app-order$",
        24,
        namespace="prod",
    )
    assert expr == 'pod=~"^app-order$", namespace=~"prod"'


def test_render_template_replaces_cluster():
    expr = _render_template(
        'namespace=~"{namespace}", cluster=~"{cluster}"',
        "^app-order$",
        24,
        namespace="prod",
        cluster="gz-ack",
    )
    assert expr == 'namespace=~"prod", cluster=~"gz-ack"'


def test_namespace_cluster_from_scope_map():
    scope = ScopeConfig(
        namespace_map={"juice-job-prod": "povison-plus-prod"},
        cluster_map={"juice-job-prod": "gz-ack"},
    )
    resource = {"name": "juice-job-prod", "fields": {}}
    assert _build_namespace(resource, scope) == "povison-plus-prod"
    assert _build_cluster(resource, scope) == "gz-ack"


def test_normalize_vector_instant():
    data = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {"metric": {"service_name": "juice-job"}, "value": [1760000000, "123.5"]}
            ],
        },
    }
    series = normalize_vector(data)
    assert len(series) == 1
    assert series[0].labels == {"service_name": "juice-job"}
    assert series[0].values == [123.5]


async def test_query_app_instant_uses_instant_query_and_renders_window():
    config = load_config(Path("config/inspection.example.yaml"))
    seen: dict = {}

    class FakeProm:
        base_url = "http://prom.example.com"
        evidence_path = "/graph"
        evidence_base_url = ""

        async def query(self, expr: str, at: datetime):
            seen["expr"] = expr
            seen["at"] = at
            return [MetricSeries(labels={}, times=[at.timestamp()], values=[42.0])]

    app = AppData(app_id=1, app_name="juice-job", app_code="juice-job", team="t")
    snapshot = await _query_app_instant(
        FakeProm(),  # type: ignore[arg-type]
        config,
        app,
        "request_total",
        config.prom_queries["app"]["daily"]["request_total"],
        datetime(2026, 11, 28, tzinfo=timezone.utc),
    )
    assert snapshot.instant is True and snapshot.value == 42.0
    assert 'service_name=~"^juice-job$"' in seen["expr"]
    assert "[24h]" in seen["expr"]


def test_namespace_from_resource_fields():
    assert _build_namespace({"fields": {"namespace": "prod-ns"}}) == "prod-ns"


def test_namespace_defaults_to_match_all():
    assert _build_namespace({"fields": {}}) == ".*"


def test_extract_target_ids_accepts_platform_object_shape():
    """平台 job.target_resources 为 [{resource_id,name,ip,...}]，不能直接当 ID 集合用。"""
    raw = [
        {"resource_id": 101, "name": "ecs-1", "ip": "10.0.0.3", "model_code": "aliyun_ecs"},
        {"id": "202", "name": "rds-1"},
    ]
    assert _extract_target_ids(raw) == [101, "202"]
    assert _extract_target_ids([101]) == [101]
    assert _extract_target_ids(None) == []


def test_match_by_target_resources_with_object_targets():
    apps = [
        AppData(
            app_id=1,
            app_name="订单服务",
            app_code="order",
            team="t1",
            resources=[{"id": 101, "name": "ecs-1"}],
        )
    ]
    targets = [{"resource_id": 101, "name": "ecs-1", "ip": "10.0.0.3"}]
    assert _match_by_target_resources(targets, apps) is apps[0]
    assert _match_by_target_resources([{"resource_id": 999}], apps) is None
    assert _match_by_target_resources([], apps) is None


def test_attribute_changes_handles_platform_target_objects():
    apps = [
        AppData(
            app_id=1,
            app_name="订单服务",
            app_code="order",
            team="t1",
            resources=[{"id": 101, "name": "ecs-1"}],
        )
    ]
    job = {
        "id": 11,
        "code_ref": "v1.2.3",
        "status": "success",
        "ticket_id": None,
        "target_resources": [{"resource_id": 101, "name": "ecs-1"}],
        "created_at": "2026-01-01T01:00:00Z",
    }
    ungrouped = _attribute_changes([job], [], apps)
    assert ungrouped == []
    assert len(apps[0].changes) == 1
    assert apps[0].changes[0]["target_ids"] == [101]


async def test_ignore_category_skips_query_and_unmapped_todo():
    """category_by_model 显式 ignore：不查询指标，也不进未映射（待归集）清单。"""
    config = load_config(Path("config/inspection.example.yaml"))
    assert config.category_by_model["k8s_service"] == "ignore"

    class FakeBingops:
        async def get_app_overview(self, app_id):
            return {
                "resources": [
                    {"id": 1, "name": "carrier-api-prod", "model_code": "k8s_service", "fields": {}},
                    {"id": 2, "name": "mystery-res", "model_code": "unknown_model", "fields": {}},
                ]
            }

        async def get_resource_detail(self, resource_id):
            return {}

    class FakeProm:
        base_url = "http://prom"
        evidence_path = "/graph"
        evidence_base_url = ""

        async def query_range(self, expr, start, end, step_seconds):
            raise AssertionError("ignore 资源不应触发指标查询")

    sources = Sources(
        bingops=FakeBingops(),
        prometheus={"default": FakeProm()},
        default_prometheus="default",
        prometheus_routes={},
        gitlab=None,
    )
    app = AppData(app_id=1, app_name="carrier-api", app_code="", team="平台组")
    await _app_inner(
        app,
        config,
        sources,
        datetime(2026, 12, 29, tzinfo=timezone.utc),
        datetime(2026, 12, 30, tzinfo=timezone.utc),
    )
    assert app.metrics == []
    assert app.unmapped_resources == ["mystery-res"]
    assert [d["model_code"] for d in app.unmapped_details] == ["unknown_model"]
