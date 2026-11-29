"""配置加载：YAML → 强类型 AppConfig（样例见 config/inspection.example.yaml；
运行时配置由部署侧提供，K8s 以 ConfigMap 挂载到容器内路径后经 --config 指定）。

结构定义 = .qoder/skills/inspection-agent-dev/reference.md §2；
完整格式校验由 .qoder/skills/inspection-agent-dev/scripts/validate_config.py 在开发期把关，
本模块只做加载期最小校验（缺必填即报错，未知阈值键降级为告警）。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

_STEP_UNITS = {"s": 1, "m": 60, "h": 3600}
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


class ConfigError(ValueError):
    """配置缺失或非法。"""


def parse_duration_seconds(text: str) -> int:
    """解析 '5m'/'30s'/'1h' 为秒数。"""
    text = str(text).strip()
    if len(text) < 2 or text[-1].lower() not in _STEP_UNITS:
        raise ConfigError(f"时长格式非法: {text!r}（应为 <数字><s|m|h>，如 5m）")
    unit = _STEP_UNITS[text[-1].lower()]
    try:
        value = float(text[:-1])
    except ValueError as exc:
        raise ConfigError(f"时长格式非法: {text!r}") from exc
    if value <= 0:
        raise ConfigError(f"时长必须 > 0: {text!r}")
    return int(value * unit)


@dataclass(frozen=True)
class McpServerConfig:
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    options: dict[str, object] = field(default_factory=dict)  # source 自定义键（如 query_range_tool）


@dataclass(frozen=True)
class Thresholds:
    """异常判定阈值（SKILL 异常判定规则表；全部来自 YAML，代码禁止硬编码）。"""

    cpu_high_pct: float = 80.0
    cpu_high_duration_min: float = 30.0
    disk_warn_pct: float = 85.0
    disk_crit_pct: float = 95.0
    mem_high_pct: float = 90.0
    mem_high_duration_min: float = 30.0
    error_rate_5xx: float = 0.01
    min_request_rate: float = 0.2
    latency_p99_warn_sec: float = 0.5
    latency_p99_crit_sec: float = 1.0
    pod_restart_min_count: int = 3


@dataclass(frozen=True)
class QueryConfig:
    per_app_timeout_sec: float = 30.0
    report_deadline_sec: float = 300.0
    list_limit_default: int = 20
    list_limit_max: int = 100
    app_concurrency: int = 8


@dataclass(frozen=True)
class OutputConfig:
    out_dir: str = "out"
    archive_ticket_enabled: bool = False   # 可选 general 工单归档（写操作，默认关闭，SKILL 红线 2）


@dataclass(frozen=True)
class LLMConfig:
    """OpenAI 兼容 API 配置（P1 叙事层；密钥从环境变量读取，不入码）。"""

    enabled: bool = False
    base_url: str = ""          # 形如 https://api.example.com/v1（POST {base_url}/chat/completions）
    api_key_env: str = "LLM_API_KEY"
    model: str = ""
    temperature: float = 0.2    # 低温度保数字稳定
    timeout_sec: float = 60.0
    max_tokens: int = 2000
    token_budget: int = 4000    # 送入 LLM 的 payload 上限（字符近似）


@dataclass(frozen=True)
class BotSkillsConfig:
    """bot 运行时技能（方法论 prompt 段 + 工具子集收窄；白名单仍为上界，只能收窄）。"""

    enabled: bool = False
    dir: str = "skills"              # 技能目录（相对工作目录；容器内 /app/skills 随镜像打包）
    prompt_budget_chars: int = 2400  # 方法论注入 system prompt 的总预算（token 控制，红线 6）
    per_skill_max_chars: int = 1200  # 单技能 SKILL.md 截断上限


@dataclass(frozen=True)
class BotConfig:
    """飞书聊天助手配置（P2-charter：接收平台转发 + 出站走平台 send_feishu_message）。"""

    enabled: bool = False
    port: int = 8080                     # POST /feishu/events + /healthz 监听端口（需 Service）
    max_history_per_chat: int = 20
    max_tool_iterations: int = 8
    tool_result_max_chars: int = 2000
    tool_allowlist: dict[str, list[str]] | None = None  # None = 默认白名单；只能收窄
    skills: BotSkillsConfig = field(default_factory=BotSkillsConfig)


@dataclass(frozen=True)
class TrendConfig:
    """趋势对比配置（P1.5；口径 = 昨日 vs 前 days 日均值，见 reference.md §9）。"""

    enabled: bool = True
    days: int = 7
    step: str = "1h"                      # 趋势查询步长（8 天 × 1h = 192 点/系列）
    step_seconds: int = 3600
    change_pct_threshold: float = 20.0    # |变化率| 阈值
    min_delta: float = 5.0                # 绝对差护栏（百分点），防小基数抖动


@dataclass(frozen=True)
class OssConfig:
    """阿里云 OSS 配置（P1.5；凭据从环境变量读取，不入码）。"""

    enabled: bool = False
    endpoint_env: str = "OSS_ENDPOINT"
    public_endpoint_env: str = "OSS_PUBLIC_ENDPOINT"  # 签名 URL 用公网 endpoint；未设置回退 endpoint_env
    bucket_env: str = "OSS_BUCKET"
    access_key_id_env: str = "OSS_ACCESS_KEY_ID"
    access_key_secret_env: str = "OSS_ACCESS_KEY_SECRET"
    object_prefix: str = "inspection-report/"
    url_expires_sec: int = 604800         # 签名 URL 有效期（默认 7 天）


@dataclass(frozen=True)
class CluesConfig:
    """根因线索配置（P2；四类线索：变更/告警/拓扑/git compare）。"""

    enabled: bool = True
    topology_depth: int = 2               # get_topology 展开深度（≤3 防爆炸，设计文档 §4.3-B）
    git_compare: bool = True              # GitLab tag compare 线索（需 mcp_servers.gitlab + repo_url）
    per_anomaly_timeout_sec: float = 10.0


_NAMESPACE_KEYS = frozenset({"namespace", "namespace_name", "k8s_namespace", "ns"})
_CLUSTER_KEYS = frozenset({"cluster", "cluster_name", "k8s_cluster"})


def _find_resource_value(node: Any, keys: frozenset[str], depth: int = 0) -> str:
    """在 CMDB 资源 JSON 中递归找 namespace/cluster（兼容 fields 嵌套/labels/attributes）。"""
    if depth > 4:
        return ""
    if isinstance(node, dict):
        for key, value in node.items():
            if str(key).strip().lower() in keys and not isinstance(value, (dict, list)):
                text = str(value).strip()
                if text:
                    return text
        for value in node.values():
            found = _find_resource_value(value, keys, depth + 1)
            if found:
                return found
    elif isinstance(node, list):
        for value in node[:50]:
            found = _find_resource_value(value, keys, depth + 1)
            if found:
                return found
    return ""


def _provider_namespace(resource: dict[str, Any]) -> str:
    """从 CMDB provider_id（cluster/namespace/name）解析 namespace。"""
    provider = str(resource.get("provider_id") or resource.get("providerId") or "").strip()
    parts = [part.strip() for part in provider.split("/") if part.strip()]
    return parts[-2] if len(parts) >= 3 else ""


@dataclass(frozen=True)
class ScopeConfig:
    """巡检资源范围过滤（生产巡检用；未配置=全量）。"""

    include_namespaces: tuple[str, ...] = ()
    include_name_regex: str = ""
    exclude_name_regex: str = ""
    namespace_map: dict[str, str] = field(default_factory=dict)
    cluster_map: dict[str, str] = field(default_factory=dict)

    def resource_namespace(self, resource: dict[str, Any]) -> str:
        """CMDB 优先：fields/嵌套字段 → 临时 namespace_map。"""
        fields = resource.get("fields") or {}
        value = (
            _find_resource_value(fields, _NAMESPACE_KEYS)
            or _find_resource_value(resource, _NAMESPACE_KEYS)
            or _provider_namespace(resource)
            or self.namespace_map.get(str(resource.get("name") or ""))
        )
        return str(value or "").strip()

    def resource_cluster(self, resource: dict[str, Any]) -> str:
        """CMDB 优先：fields/嵌套字段 → 临时 cluster_map。"""
        fields = resource.get("fields") or {}
        value = (
            _find_resource_value(fields, _CLUSTER_KEYS)
            or _find_resource_value(resource, _CLUSTER_KEYS)
            or self.cluster_map.get(str(resource.get("name") or ""))
        )
        return str(value or "").strip()

    def matches(self, resource: dict[str, Any]) -> bool:
        namespace = self.resource_namespace(resource)
        if self.include_namespaces and namespace not in self.include_namespaces:
            return False
        name = str(resource.get("name") or "")
        if self.include_name_regex and not re.search(self.include_name_regex, name):
            return False
        if self.exclude_name_regex and re.search(self.exclude_name_regex, name):
            return False
        return True


@dataclass(frozen=True)
class PlatformConfig:
    """bingops 平台 REST（pipeline 取数路径，双轨制；凭据从环境变量读取）。"""

    base_url: str = ""
    agent_token_env: str = "BINGOPS_AGENT_TOKEN"          # 直接 token 模式（联调期）
    username_env: str = "BINGOPS_AGENT_USERNAME"          # 自动登录模式（生产）
    password_env: str = "BINGOPS_AGENT_PASSWORD"
    timeout_sec: float = 30.0


@dataclass(frozen=True)
class ExternalEndpointConfig:
    """外部系统直连端点（pipeline 取数路径）。"""

    base_url: str = ""
    token_env: str = ""                 # 空 = 无鉴权
    token_header: str = "Authorization" # Authorization → Bearer 前缀；其他 header 名用裸 token
    timeout_sec: float = 30.0
    evidence_ui: str = "graph"          # 监控图表 UI：graph=Prometheus /graph；vmui=VictoriaMetrics /vmui/
    evidence_base_url: str = ""         # 证据链接 base（如 vmselect 的 /select/<id>）；空=沿用 base_url


@dataclass(frozen=True)
class FeishuOutboundConfig:
    """飞书出站（P2-charter：统一走平台 send_feishu_message，编排层零飞书凭据）。"""

    target_type: str = "chat"        # bot 回复目标类型（恒为来源会话，建议不改）
    report_target_type: str = ""    # 日报目标类型：chat=按会话 ID；user=按人 open_id；空=沿用 target_type
    chat_id_env: str = "FEISHU_REPORT_CHAT_ID"   # 日报推送目标（report_target_type 决定其语义）


@dataclass(frozen=True)
class AppConfig:
    teams: list[str]
    checks: dict[str, list[str]]
    thresholds: Thresholds
    prom_queries: dict[str, dict[str, str]]
    category_by_model: dict[str, str]
    label_map: dict[str, str]
    window_hours: int
    step: str
    step_seconds: int
    timezone: str
    mcp_servers: dict[str, McpServerConfig]
    query: QueryConfig
    output: OutputConfig
    platform: PlatformConfig
    external: dict[str, ExternalEndpointConfig]
    feishu: FeishuOutboundConfig
    # 多监控源（单 agent 巡检多业务）：实例表 + team 路由；单实例旧写法自动包装为 {"default": ...}
    prometheus_instances: dict[str, ExternalEndpointConfig] = field(default_factory=dict)
    default_prometheus: str = "default"
    prometheus_routes: dict[str, str] = field(default_factory=dict)
    prometheus_app_routes: dict[str, str] = field(default_factory=dict)
    app_sli_skip: dict[str, tuple[str, ...]] = field(default_factory=dict)
    llm: LLMConfig = field(default_factory=LLMConfig)
    bot: BotConfig = field(default_factory=BotConfig)
    trend: TrendConfig = field(default_factory=TrendConfig)
    oss: OssConfig = field(default_factory=OssConfig)
    clues: CluesConfig = field(default_factory=CluesConfig)
    scope: ScopeConfig = field(default_factory=ScopeConfig)


def load_config(path: Path) -> AppConfig:
    """加载并最小校验配置。缺必填抛 ConfigError；未知阈值键记警告并忽略。"""
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"配置文件读取失败 {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML 解析失败 {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("配置顶层必须为映射")

    teams = data.get("teams")
    if not isinstance(teams, list) or not teams or not all(isinstance(t, str) and t.strip() for t in teams):
        raise ConfigError("teams 必须为非空字符串列表（巡检对象来源）")

    checks = data.get("checks")
    if not isinstance(checks, dict) or not checks:
        raise ConfigError("checks 必须为非空映射（资源类别 → 检查项矩阵）")

    thresholds = _thresholds(data.get("thresholds"))
    if not isinstance(data.get("thresholds"), dict):
        raise ConfigError("缺少 thresholds 段（阈值必须放 YAML，禁止硬编码在代码里）")

    mcp_servers = _mcp_servers(data.get("mcp_servers"))

    step = str((data.get("window") or {}).get("step", "5m"))
    window_hours = int((data.get("window") or {}).get("hours", 24))
    if window_hours < 1:
        raise ConfigError("window.hours 应 ≥1")

    prometheus = data.get("prometheus") or {}
    query_raw = data.get("query") or {}
    output_raw = data.get("output") or {}
    schedule = data.get("schedule") or {}
    platform_raw = data.get("platform") or {}
    external_raw = data.get("external") or {}
    feishu_raw = data.get("feishu") or {}
    llm_raw = data.get("llm") or {}
    bot_raw = data.get("bot") or {}
    trend_raw = data.get("trend") or {}
    oss_raw = data.get("oss") or {}
    clues_raw = data.get("clues") or {}
    scope_raw = data.get("scope") or {}

    trend_step = str(trend_raw.get("step", "1h"))

    # *_env 字段只应填变量名；误填密钥值时不回显值，仅提示字段配置可疑
    _warn_env_fields(
        "oss",
        oss_raw,
        ("endpoint_env", "bucket_env", "access_key_id_env", "access_key_secret_env"),
    )
    _warn_env_fields("platform", platform_raw, ("agent_token_env", "username_env", "password_env"))
    _warn_env_fields("llm", llm_raw, ("api_key_env",))

    # ---- 多监控源解析：external.prometheus 支持单对象（旧写法）与命名实例表两种形态 ----
    external_items: dict[str, ExternalEndpointConfig] = {}
    prometheus_instances: dict[str, ExternalEndpointConfig] = {}
    for name, spec in external_raw.items():
        if not isinstance(spec, dict):
            continue
        if str(name) == "prometheus":
            if "base_url" in spec or "token_env" in spec or "timeout_sec" in spec:
                # 旧单实例写法：自动包装为名为 default 的实例
                prometheus_instances["default"] = _section(ExternalEndpointConfig, spec)
                continue
            for inst_name, inst_spec in spec.items():
                if not isinstance(inst_spec, dict):
                    raise ConfigError(
                        f"external.prometheus.{inst_name} 必须为映射（监控实例配置：base_url/timeout_sec）"
                    )
                inst = _section(ExternalEndpointConfig, inst_spec)
                if not inst.base_url.strip():
                    raise ConfigError(f"external.prometheus.{inst_name}.base_url 必填（监控实例）")
                prometheus_instances[str(inst_name)] = inst
            continue
        external_items[str(name)] = _section(ExternalEndpointConfig, spec)

    if "prometheus" in external_raw and not prometheus_instances:
        raise ConfigError("external.prometheus 段为空：至少需要定义一个监控实例")
    if prometheus_instances and "default" not in prometheus_instances:
        # 无名为 default 的实例时，未路由团队兑底 = 声明顺序第一个实例
        default_prometheus = next(iter(prometheus_instances))
    else:
        default_prometheus = "default"

    routes_raw = data.get("prometheus_routes") or {}
    if not isinstance(routes_raw, dict):
        raise ConfigError("prometheus_routes 必须为映射（team → 监控实例名）")
    prometheus_routes: dict[str, str] = {}
    for team, inst in routes_raw.items():
        inst_name = str(inst)
        if inst_name not in prometheus_instances:
            raise ConfigError(
                f"prometheus_routes['{team}'] 指向的实例 '{inst_name}' 不存在于 external.prometheus"
            )
        prometheus_routes[str(team)] = inst_name

    app_routes_raw = data.get("prometheus_app_routes") or {}
    if not isinstance(app_routes_raw, dict):
        raise ConfigError("prometheus_app_routes 必须为映射（app_name/app_code → 监控实例名）")
    prometheus_app_routes: dict[str, str] = {}
    for app_key, inst in app_routes_raw.items():
        inst_name = str(inst)
        if inst_name not in prometheus_instances:
            raise ConfigError(
                f"prometheus_app_routes['{app_key}'] 指向的实例 '{inst_name}' 不存在于 external.prometheus"
            )
        prometheus_app_routes[str(app_key)] = inst_name

    app_sli_skip_raw = data.get("app_sli_skip") or {}
    if not isinstance(app_sli_skip_raw, dict):
        raise ConfigError("app_sli_skip 必须为映射（app_name/app_code → 检查项列表）")
    app_sli_skip: dict[str, tuple[str, ...]] = {}
    for app_key, skip_checks in app_sli_skip_raw.items():
        if not isinstance(skip_checks, list):
            raise ConfigError(f"app_sli_skip['{app_key}'] 必须为检查项列表")
        app_sli_skip[str(app_key)] = tuple(
            str(check).strip() for check in skip_checks if str(check).strip()
        )

    return AppConfig(
        teams=[t.strip() for t in teams],
        checks={str(k): [str(c) for c in v] for k, v in checks.items() if isinstance(v, list)},
        thresholds=thresholds,
        prom_queries={k: dict(v) for k, v in (data.get("prom_queries") or {}).items() if isinstance(v, dict)},
        category_by_model={
            str(k).strip().lower(): str(v).strip()
            for k, v in (data.get("category_by_model") or {}).items()
        },
        label_map={str(k): str(v) for k, v in (prometheus.get("label_map") or {}).items()},
        window_hours=window_hours,
        step=step,
        step_seconds=parse_duration_seconds(step),
        timezone=str(schedule.get("timezone", "Asia/Shanghai")),
        mcp_servers=mcp_servers,
        query=QueryConfig(
            per_app_timeout_sec=float(query_raw.get("per_app_timeout_sec", 30)),
            report_deadline_sec=float(query_raw.get("report_deadline_sec", 300)),
            list_limit_default=int(query_raw.get("list_limit_default", 20)),
            list_limit_max=int(query_raw.get("list_limit_max", 100)),
            app_concurrency=int(query_raw.get("app_concurrency", 8)),
        ),
        output=OutputConfig(
            out_dir=str(output_raw.get("out_dir", "out")),
            archive_ticket_enabled=bool(output_raw.get("archive_ticket_enabled", False)),
        ),
        platform=PlatformConfig(
            base_url=str(platform_raw.get("base_url", "") or ""),
            agent_token_env=str(platform_raw.get("agent_token_env", "BINGOPS_AGENT_TOKEN")),
            username_env=str(platform_raw.get("username_env", "BINGOPS_AGENT_USERNAME")),
            password_env=str(platform_raw.get("password_env", "BINGOPS_AGENT_PASSWORD")),
            timeout_sec=float(platform_raw.get("timeout_sec", 30)),
        ),
        external=external_items,
        prometheus_instances=prometheus_instances,
        default_prometheus=default_prometheus,
        prometheus_routes=prometheus_routes,
        prometheus_app_routes=prometheus_app_routes,
        app_sli_skip=app_sli_skip,
        feishu=FeishuOutboundConfig(
            target_type=str(feishu_raw.get("target_type", "chat")),
            report_target_type=str(feishu_raw.get("report_target_type", "") or ""),
            chat_id_env=str(feishu_raw.get("chat_id_env", "FEISHU_REPORT_CHAT_ID")),
        ),
        llm=_section(LLMConfig, llm_raw),
        trend=TrendConfig(
            enabled=bool(trend_raw.get("enabled", True)),
            days=int(trend_raw.get("days", 7)),
            step=trend_step,
            step_seconds=parse_duration_seconds(trend_step),
            change_pct_threshold=float(trend_raw.get("change_pct_threshold", 20)),
            min_delta=float(trend_raw.get("min_delta", 5)),
        ),
        oss=_section(OssConfig, oss_raw),
        clues=CluesConfig(
            enabled=bool(clues_raw.get("enabled", True)),
            # 深度收敛到 1-3（设计文档 §4.3-B：防拓扑爆炸）
            topology_depth=max(1, min(3, int(clues_raw.get("topology_depth", 2)))),
            git_compare=bool(clues_raw.get("git_compare", True)),
            per_anomaly_timeout_sec=float(clues_raw.get("per_anomaly_timeout_sec", 10)),
        ),
        scope=_scope_config(scope_raw),
        bot=BotConfig(
            enabled=bool(bot_raw.get("enabled", False)),
            port=int(bot_raw.get("port", 8080)),
            max_history_per_chat=int(bot_raw.get("max_history_per_chat", 20)),
            max_tool_iterations=int(bot_raw.get("max_tool_iterations", 8)),
            tool_result_max_chars=int(bot_raw.get("tool_result_max_chars", 2000)),
            tool_allowlist=(
                {str(k): [str(t) for t in v] for k, v in bot_raw["tool_allowlist"].items()}
                if isinstance(bot_raw.get("tool_allowlist"), dict)
                else None
            ),
            skills=(
                _section(BotSkillsConfig, bot_raw["skills"])
                if isinstance(bot_raw.get("skills"), dict)
                else BotSkillsConfig()
            ),
        ),
    )


def _section(defaults: type, raw: dict) -> Any:
    """按 dataclass 字段收敛未知键（加载期容错，格式把关仍由 skill 校验脚本）。"""
    known = {f: raw[f] for f in defaults.__dataclass_fields__ if f in raw}
    return defaults(**known)


def _scope_config(raw: object) -> ScopeConfig:
    if not isinstance(raw, dict):
        raw = {}
    namespaces_raw = raw.get("include_namespaces") or []
    if not isinstance(namespaces_raw, list):
        raise ConfigError("scope.include_namespaces 必须为字符串列表")
    namespaces = tuple(str(n).strip() for n in namespaces_raw if str(n).strip())
    include_name = str(raw.get("include_name_regex") or "").strip()
    exclude_name = str(raw.get("exclude_name_regex") or "").strip()
    for key, pattern in (
        ("include_name_regex", include_name),
        ("exclude_name_regex", exclude_name),
    ):
        if pattern:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ConfigError(f"scope.{key} 正则非法: {exc}") from exc
    return ScopeConfig(
        include_namespaces=namespaces,
        include_name_regex=include_name,
        exclude_name_regex=exclude_name,
        namespace_map=_str_map(raw.get("namespace_map"), "scope.namespace_map"),
        cluster_map=_str_map(raw.get("cluster_map"), "scope.cluster_map"),
    )


def _str_map(raw: object, label: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{label} 必须为映射（资源名 → 值）")
    result: dict[str, str] = {}
    for key, value in raw.items():
        name = str(key).strip()
        text = str(value).strip()
        if name and text:
            result[name] = text
    return result


def _warn_env_fields(section: str, raw: dict, fields: tuple[str, ...]) -> None:
    """环境变量名字段体检：只提示字段，不回显配置值（*_env 误填密钥时不泄露）。"""
    for field_name in fields:
        value = str(raw.get(field_name) or "")
        if value and not _ENV_NAME_RE.fullmatch(value):
            logger.warning(
                "%s.%s 不是规范的环境变量名（字段只填变量名，密钥值放环境变量）；请检查配置",
                section,
                field_name,
            )


_THRESHOLD_FIELDS = {f for f in Thresholds.__dataclass_fields__}


def _thresholds(raw: object) -> Thresholds:
    if not isinstance(raw, dict):
        return Thresholds()
    unknown = set(raw) - _THRESHOLD_FIELDS
    if unknown:
        logger.warning("thresholds 含未知键（已忽略，若为新增规则请同步文档与 SKILL）: %s", sorted(unknown))
    values = {k: raw[k] for k in _THRESHOLD_FIELDS if k in raw}
    try:
        return Thresholds(**values)  # type: ignore[arg-type]
    except TypeError as exc:
        raise ConfigError(f"thresholds 字段类型非法: {exc}") from exc


def _mcp_servers(raw: object) -> dict[str, McpServerConfig]:
    """MCP 连接配置：双轨制后仅 bot（LLM 工具）与出站通道使用；不再强制特定 server。"""
    if not isinstance(raw, dict):
        return {}
    servers: dict[str, McpServerConfig] = {}
    for name, spec in raw.items():
        if not isinstance(spec, dict) or not str(spec.get("url", "")).strip():
            raise ConfigError(f"mcp_servers.{name} 缺少 url")
        known = {"url", "headers"}
        servers[str(name)] = McpServerConfig(
            url=str(spec["url"]),
            headers={str(k): str(v) for k, v in (spec.get("headers") or {}).items()},
            options={k: v for k, v in spec.items() if k not in known},
        )
    return servers
