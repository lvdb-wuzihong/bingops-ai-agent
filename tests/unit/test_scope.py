"""资源范围过滤与证据 UI base 归一化。"""

from __future__ import annotations

from inspection_agent.config import ScopeConfig
from inspection_agent.sources.prometheus import PrometheusSource


def test_scope_excludes_test_sit():
    scope = ScopeConfig(exclude_name_regex="-(test|sit)(-|$)")
    assert scope.matches({"name": "app-gateway"})
    assert scope.matches({"name": "juice-job-prod"})
    assert not scope.matches({"name": "app-gateway-sit"})
    assert not scope.matches({"name": "app-povison-soa-test"})


def test_scope_include_namespaces():
    scope = ScopeConfig(include_namespaces=("prod",))
    assert scope.matches({"name": "a", "fields": {"namespace": "prod"}})
    assert not scope.matches({"name": "a", "fields": {"namespace": "sit"}})
    assert not scope.matches({"name": "a", "fields": {}})


def test_scope_namespace_and_cluster_map():
    scope = ScopeConfig(
        namespace_map={"juice-job-prod": "povison-plus-prod"},
        cluster_map={"juice-job-prod": "gz-ack"},
    )
    resource = {"name": "juice-job-prod", "fields": {}}
    assert scope.resource_namespace(resource) == "povison-plus-prod"
    assert scope.resource_cluster(resource) == "gz-ack"
    assert scope.matches(resource)


def test_scope_finds_nested_cmdb_fields():
    scope = ScopeConfig()
    resource = {
        "name": "juice-job-prod",
        "fields": {"k8s": {"namespace": "prod-ns"}},
        "labels": {"cluster": "gz-ack"},
    }
    assert scope.resource_namespace(resource) == "prod-ns"
    assert scope.resource_cluster(resource) == "gz-ack"


def test_scope_parses_provider_id_namespace():
    scope = ScopeConfig()
    resource = {
        "name": "juice-job-prod",
        "provider_id": "ack-prod-cluster/production/juice-job-prod",
        "fields": {},
    }
    assert scope.resource_namespace(resource) == "production"


def test_evidence_base_strips_vmui_suffix():
    source = PrometheusSource(
        "https://vmselect.example.com/select/0/prometheus",
        evidence_base_url="https://vmselect.example.com/select/0/vmui/",
    )
    assert source.evidence_base_url == "https://vmselect.example.com/select/0"
