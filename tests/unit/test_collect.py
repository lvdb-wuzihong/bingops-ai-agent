"""采集 selector 单测：K8s pod 用名称/前缀，主机用 IP；防止 Pod IP 与 RE2 非法转义。"""

from __future__ import annotations

from inspection_agent.config import ScopeConfig
from inspection_agent.pipeline.collect import (
    _build_cluster,
    _build_namespace,
    _build_selector,
    _render_template,
)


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


def test_namespace_from_resource_fields():
    assert _build_namespace({"fields": {"namespace": "prod-ns"}}) == "prod-ns"


def test_namespace_defaults_to_match_all():
    assert _build_namespace({"fields": {}}) == ".*"
