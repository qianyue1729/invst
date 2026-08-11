---
status: draft
version: "0.1"
date: 2026-08-04
---

## Changelog

| 日期 | 版本 | 变更摘要 |
|------|------|---------|
| 2026-08-04 | v0.1 | [init] 第一版切片的实现契约；落地全部默认参数值，兑现 SPEC 中的「默认值见 IMPL-GUIDE」引用；因超出单文件规模阈值，Tool 协议与 Prompt 模板拆为两个分册 |

> 本文档是**第一版切片的实现契约**，回答「具体怎么写」。选型理由见 [`DESIGN.md`](DESIGN.md)（切片）与 [`../DESIGN.md`](../DESIGN.md)（产品）。
> 需求见 [`SPEC.md`](SPEC.md)。术语见 [`../SPEC.md` §术语表](../SPEC.md#-术语表)。
> ⚠️ 假设 SA-06：技术栈选定为 Python 加 Pydantic。源方案未指定语言，此为按 MCP 生态与 LLM 工具链成熟度推断。切换语言只改变类型语法，不改变本文档定义的结构与协议。

## 目录

本文档为实现契约的索引与主体。两个分册按主题独立维护：

| 分册 | 内容 | 主要读者 |
|------|------|---------|
| [`IMPL-GUIDE-tools.md`](IMPL-GUIDE-tools.md) | 六组 Tool 的完整输入输出协议、准入规则链、六项校验、阶梯定义、白名单模板 | 平台研发 |
| [`IMPL-GUIDE-prompts.md`](IMPL-GUIDE-prompts.md) | 不可信内容包裹规则与四个语义单元的 Prompt 全文 | Prompt 工程 / 安全分析 |

- [🔌 API 设计](#-api-设计)
- [🛠️ Tool 调用协议](#️-tool-调用协议)（索引，详见分册）
- [📦 数据模型](#-数据模型)
- [💬 Prompt 模板](#-prompt-模板)（索引，详见分册）
- [⚙️ 环境变量 / 配置](#️-环境变量--配置)
- [🧪 测试策略](#-测试策略)
- [🚀 部署与运维](#-部署与运维)
- [🗂️ 项目结构](#️-项目结构)
- [🤖 AI Coding Agent Prompt](#-ai-coding-agent-prompt)

# 🔌 API 设计

> 对应 DESIGN.md: 系统架构 → 接入层

本切片提供最小 HTTP 接口用于注入样例告警、推进调查与查询结果。所有接口的路径均以 `/api/v1` 为前缀，所有请求必须携带 `X-Tenant-Id` 头（本切片单租户，但字段必须存在，见 DESIGN.md 迁移策略预留点）。

## `POST /api/v1/cases`

创建案件并执行 Bootstrap。

**Request:**

```json
{
  "alert": {
    "source_platform": "sim-edr",
    "alert_id": "SIM-2026-0001",
    "alert_type": "suspicious_process_execution",
    "raw": { "...": "第三方原始告警原文，逐字保留" }
  },
  "triage_claims": [
    { "claim": "疑似钓鱼附件投递", "confidence_label": "medium", "source": "sim-edr-triage" }
  ]
}
```

**Response `201`:**

```json
{
  "case_id": "case_01HZ...",
  "case_state": "RUNNING",
  "success_policy_id": "sp_initial_access_download",
  "anchors": [
    { "anchor_type": "process", "value": "sha256:ab12...", "source_ref": "alert.raw.process.hash" }
  ],
  "tree_version": 1,
  "graph_version": 1,
  "commit_id": "cmt_01HZ...",
  "initial_gaps": ["gap_download_origin", "gap_parent_process"]
}
```

**错误响应 `422`（锚点缺失，案件仍被创建并置为阻塞，见 DESIGN.md SADR-07）:**

```json
{
  "case_id": "case_01HZ...",
  "case_state": "BLOCKED",
  "block_reason": "MISSING_ANCHOR",
  "missing_fields": ["process.hash", "process.command_line", "host.id"],
  "message": "告警缺少最小锚点，需补充上述任一字段后重新提交"
}
```

## `POST /api/v1/cases/{case_id}/advance`

推进调查。`rounds` 省略时推进到终态或预算耗尽。

**Request:**

```json
{ "rounds": 1 }
```

**Response `200`:**

```json
{
  "case_id": "case_01HZ...",
  "case_state": "RUNNING",
  "rounds_executed": 1,
  "gate_passed": true,
  "tree_version": 3,
  "graph_version": 3,
  "commit_id": "cmt_01HZ...",
  "round_summary": {
    "round_no": 2,
    "frontiers_selected": 3,
    "actions_dispatched": 4,
    "actions_by_terminal_state": { "COMPLETED": 2, "EMPTY": 2, "FAILED": 0, "BLOCKED": 0 },
    "evidence_admitted": 5,
    "evidence_rejected": 3,
    "branches_resolved": 1,
    "branches_exhausted": 1
  }
}
```

**错误响应 `409`（提交失败已回滚，禁止推进）:**

```json
{
  "case_id": "case_01HZ...",
  "error": "ROUND_ROLLED_BACK",
  "rolled_back_round": 2,
  "tree_version": 2,
  "graph_version": 2,
  "message": "本轮提交失败已整轮回滚，需人工确认一致性后方可继续"
}
```

## `GET /api/v1/cases/{case_id}`

返回案件当前状态、调查树摘要与各分支终态。

## `GET /api/v1/cases/{case_id}/report`

返回经报告校验器通过的报告。校验未通过时返回 `409` 并附未通过的结论列表。

**Response `200`:**

```json
{
  "case_id": "case_01HZ...",
  "report_type": "SUCCEEDED",
  "verified": true,
  "entry_point": {
    "description": "用户从外部 URL 下载并执行了伪装为文档的可执行文件",
    "evidence_refs": ["ev_01HZ...", "ev_01HZ..."]
  },
  "causal_chain": [
    { "from_node": "node_url_01", "to_node": "node_file_01", "edge_type": "downloaded_to", "evidence_refs": ["ev_01HZ..."] },
    { "from_node": "node_file_01", "to_node": "node_proc_01", "edge_type": "executed_as", "evidence_refs": ["ev_01HZ..."] }
  ],
  "sourced_claims": [
    { "claim": "疑似钓鱼附件投递", "source": "sim-edr-triage", "note": "第三方声明，未经本系统验证" }
  ],
  "unverified_hypotheses": [
    { "hypothesis": "脚本可能经过重命名", "status": "PRUNED", "reason": "同目录来源事件查询两级放宽后仍无结果" }
  ]
}
```

**Response `200`（未决）:**

```json
{
  "case_id": "case_01HZ...",
  "report_type": "INCONCLUSIVE",
  "verified": true,
  "missing_evidence": [
    { "gap_id": "gap_download_origin", "description": "缺少下载来源的网络连接事件", "branch_state": "EXHAUSTED", "reason": "两级放宽后仍无结果" }
  ],
  "branch_terminations": [
    { "branch_id": "br_01", "state": "PRUNED", "reason": "被证据反驳：目标文件创建时间早于告警窗口" }
  ]
}
```

## `GET /api/v1/cases/{case_id}/receipts`

返回该案件的全部查询回执，支持按 `round_no` 与 `commit_id` 过滤。用于 NFR-07 的覆盖率校验。

# 🛠️ Tool 调用协议

六组 Tool 接口在同一服务进程内以内部接口形式提供，不暴露为独立网络服务。语义单元通过编排器间接触达，不持有 Tool 句柄。

完整的输入输出协议、准入规则链顺序、六项校验清单、阶梯定义与白名单模板清单 → 详见 [`IMPL-GUIDE-tools.md`](IMPL-GUIDE-tools.md)。

| Tool 组 | 主要操作 | 对应 DESIGN 组件 |
|---------|---------|-----------------|
| `integration-context-tool` | `load_profile` / `get_capability` / `check_availability` | 接入档案管理 |
| `investigation-tree-tool` | `read_snapshot` / `update_branch` / `termination_check` | 调查树管理 |
| `evidence-graph-tool` | `read_subgraph` / `admit_candidates` / `record_claim` | 证据图管理 |
| `query-guard-tool` | `compile_and_validate` / `relax` | 查询护栏 |
| `mcp-gateway-tool` | `precheck_and_execute` / `record_receipt` | MCP 网关 |
| `round-commit-tool` | `gate_check` / `commit_round` / `rollback_round` | 轮次提交 |

# 📦 数据模型

> 对应 DESIGN.md: 状态管理、核心对象不变量

```python
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


# ── 枚举 ────────────────────────────────────────────────────────────────

class CaseState(StrEnum):
    READY = "READY"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    INCONCLUSIVE = "INCONCLUSIVE"
    BLOCKED = "BLOCKED"


class BranchState(StrEnum):
    NEW = "NEW"
    ACTIVE = "ACTIVE"
    RESOLVED = "RESOLVED"
    PRUNED = "PRUNED"
    EXHAUSTED = "EXHAUSTED"
    BLOCKED = "BLOCKED"


class ActionState(StrEnum):
    PENDING = "PENDING"
    COMPLETED = "COMPLETED"
    EMPTY = "EMPTY"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"


class ProfileStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    RESTRICTED = "restricted"


class Availability(StrEnum):
    AVAILABLE = "available"
    RESTRICTED = "restricted"
    UNAVAILABLE = "unavailable"


class Derivation(StrEnum):
    DIRECT_FIELD = "direct_field"
    SEMANTIC_INFERENCE = "semantic_inference"


# ── 租户接入档案 ─────────────────────────────────────────────────────────

class McpCapability(BaseModel):
    mcp_name: str
    tool_name: str
    schema_version: str
    required_params: list[str]
    returned_fields: list[str]
    availability: Availability
    reason: str | None = None


class TenantConstraints(BaseModel):
    timezone: str
    retention_days: int
    permissions: list[str]
    rate_limit_qps: float


class TenantIntegrationProfile(BaseModel):
    tenant_id: str
    profile_version: int
    data_sources: list[str]
    capabilities: list[McpCapability]
    credential_refs: list[str] = Field(default_factory=list, description="仅引用标识，禁止明文")
    constraints: TenantConstraints
    status: ProfileStatus


# ── 调查树 ──────────────────────────────────────────────────────────────

class BudgetSnapshot(BaseModel):
    case_queries: int
    case_rows: int
    case_tokens: int
    round_queries: int


class Branch(BaseModel):
    branch_id: str
    evidence_gap: str
    hypothesis: str | None = None
    status: BranchState
    relaxation_level: int = 0
    evidence_refs: list[str] = Field(default_factory=list)
    decision_reason: str | None = None


class SuccessPolicy(BaseModel):
    policy_id: str
    alert_type: str
    required_evidence: list[str]


class InvestigationTree(BaseModel):
    case_id: str
    tenant_id: str
    version: int
    commit_id: str
    root_alert_ref: str
    success_policy: SuccessPolicy
    active_frontiers: list[str] = Field(default_factory=list)
    branches: list[Branch] = Field(default_factory=list)
    case_state: CaseState
    block_reason: str | None = None


# ── 证据图 ──────────────────────────────────────────────────────────────

class EvidenceItem(BaseModel):
    evidence_id: str
    source_receipt_id: str | None = None
    source_alert_ref: str | None = None
    observed_at: datetime
    retrieved_at: datetime
    content_digest: str
    derivation: Derivation


class EvidenceNode(BaseModel):
    node_id: str
    node_type: str
    identity_key: str = Field(description="去重依据，同 identity_key 视为同一节点")
    attrs: dict[str, Any]
    evidence_refs: list[str]


class ObservedEdge(BaseModel):
    edge_id: str
    from_node: str
    to_node: str
    edge_type: str
    observed_at: datetime
    evidence_refs: list[str]


class SourcedClaim(BaseModel):
    claim_id: str
    claim: str
    source_ref: str
    verified: Literal[False] = False


class EvidenceGraph(BaseModel):
    case_id: str
    tenant_id: str
    version: int
    commit_id: str
    nodes: list[EvidenceNode] = Field(default_factory=list)
    observed_edges: list[ObservedEdge] = Field(default_factory=list)
    sourced_claims: list[SourcedClaim] = Field(default_factory=list)
    evidence_items: list[EvidenceItem] = Field(default_factory=list)


# ── 查询动作与回执（只追加，不参与回滚） ──────────────────────────────────

class QueryAction(BaseModel):
    action_id: str
    case_id: str
    tenant_id: str
    round_no: int
    branch_id: str
    plan_id: str | None = None
    state: ActionState
    terminal_reason: str | None = None
    round_rolled_back: bool = False


class QueryReceipt(BaseModel):
    receipt_id: str
    case_id: str
    tenant_id: str
    round_no: int
    action_id: str
    commit_id: str | None = None
    request_digest: str
    template_id: str | None = None
    row_count: int
    time_range_start: datetime | None = None
    time_range_end: datetime | None = None
    error_code: str | None = None
    content_digest: str | None = None
    created_at: datetime


# ── 循环内传递对象（不持久化） ────────────────────────────────────────────

class TargetEntity(BaseModel):
    entity_type: str
    identifier: str


class InvestigationIntent(BaseModel):
    intent_id: str
    branch_id: str
    target_entity: TargetEntity
    relation_to_verify: str
    expected_activity: str
    template_family: str
    rationale_text: str = Field(description="仅用于审计与解释，不参与编译")


class QueryPlan(BaseModel):
    plan_id: str
    template_id: str
    mcp_name: str
    tool_name: str
    params: dict[str, Any]
    field_set: list[str]
    row_limit: int
    relaxation_level: int


class Observation(BaseModel):
    obs_index: int
    observed_at: datetime
    original_timezone: str
    entity_refs: dict[str, str]
    activity_type: str
    untrusted_fields: dict[str, str] = Field(description="送入模型前必须经结构化包裹")
    unmapped_fields: list[str] = Field(default_factory=list)


class ObservationBatch(BaseModel):
    receipt_id: str
    row_count: int
    observations: list[Observation]


class EvidenceCandidate(BaseModel):
    candidate_id: str
    kind: Literal["node", "edge"]
    node_type: str | None = None
    edge_type: str | None = None
    from_node: str | None = None
    to_node: str | None = None
    attrs: dict[str, Any] = Field(default_factory=dict)
    source_receipt_id: str | None = None
    source_row_index: int | None = None
    observed_at: datetime | None = None
    derivation: Derivation
```

# 💬 Prompt 模板

四个语义单元共享同一调用封装：结构化包裹 → 模型调用 → schema 校验 → 有限重试。

不可信内容的包裹规则、边界转义规则，以及四个单元的 System / User Prompt 全文 → 详见 [`IMPL-GUIDE-prompts.md`](IMPL-GUIDE-prompts.md)。

# ⚙️ 环境变量 / 配置

本节兑现 SPEC 中全部「默认值见 IMPL-GUIDE」的引用。

## 调查循环

| 变量 | 必填 | 默认值 | 说明 |
|------|------|--------|------|
| `FRONTIER_LIMIT` | 否 | `3` | 单轮活动前沿上限（父 SPEC FR-12、A-01）。借自论文经验参数，未经第三方场景验证 |
| `MAX_RELAXATION_LEVEL` | 否 | `1` | 阶梯最高级别，本切片为前两级即 0 与 1（切片对 FR-16 的收窄） |
| `SUBGRAPH_MAX_HOPS` | 否 | `1` | 证据子图默认读取跳数 |
| `SUBGRAPH_MAX_NODES` | 否 | `80` | 单次读取节点上限 |
| `SUBGRAPH_MAX_EDGES` | 否 | `200` | 单次读取边上限 |
| `SUBGRAPH_MAX_FIELDS_PER_NODE` | 否 | `20` | 单节点字段上限 |
| `DEFAULT_TIME_WINDOW_MINUTES` | 否 | `30` | 阶梯 0 级的默认时间窗，以锚点事件时间为中心 |

## 预算（三级）

| 变量 | 必填 | 默认值 | 说明 |
|------|------|--------|------|
| `CASE_MAX_ROUNDS` | 否 | `8` | 案件级最大轮次数 |
| `CASE_MAX_QUERIES` | 否 | `40` | 案件级最大查询次数 |
| `CASE_MAX_ROWS` | 否 | `20000` | 案件级累计返回行数上限 |
| `CASE_MAX_TOKENS` | 否 | `500000` | 案件级 LLM token 上限（父 SPEC NFR-13、A-08）。本切片只计量不阻断，记录分布用于建立基线 |
| `ROUND_MAX_QUERIES` | 否 | `6` | 轮次级最大查询次数，按 3 前沿乘 2 级阶梯设定 |
| `ROUND_MAX_ROWS` | 否 | `4000` | 轮次级累计返回行数上限 |
| `QUERY_MAX_ROWS` | 否 | `1000` | 单查询返回行数上限 |
| `QUERY_TIMEOUT_SECONDS` | 否 | `30` | 单次 MCP 调用超时 |

## 模型调用

| 变量 | 必填 | 默认值 | 说明 |
|------|------|--------|------|
| `LLM_PROVIDER` | 是 | — | LLM 服务标识 |
| `LLM_API_KEY` | 是 | — | 凭据，从环境读取，不写入任何配置文件或档案 |
| `LLM_MODEL` | 否 | — | 模型标识。📝 待补充：具体模型待评估各单元的结构化输出稳定性后确定 |
| `SCHEMA_RETRY_MAX` | 否 | `2` | 结构化输出校验失败的重试次数，加首次共 3 次尝试（DESIGN.md SADR-11） |
| `REPORT_RETRY_MAX` | 否 | `2` | 报告校验未通过的重新生成次数（DESIGN.md SADR-06） |

## 数据源与存储

| 变量 | 必填 | 默认值 | 说明 |
|------|------|--------|------|
| `PROFILE_CONFIG_PATH` | 否 | `config/profiles/` | 接入档案配置目录（DESIGN.md SADR-01） |
| `TEMPLATE_CONFIG_PATH` | 否 | `config/templates/` | 白名单查询模板配置目录（DESIGN.md SADR-03） |
| `POLICY_CONFIG_PATH` | 否 | `config/policies/` | 成功策略配置目录 |
| `DATABASE_URL` | 是 | — | 关系型存储连接串。调查树与证据图必须能在同一事务内提交（父 SPEC A-03、切片 SA-05） |
| `MCP_MODE` | 否 | `simulated` | 取 `simulated` 或 `internal`。本切片不支持真实第三方平台 |
| `SIM_MCP_SCENARIO` | 否 | `success` | 模拟 MCP 的返回形态，取 `success`、`empty`、`permission_denied`、`schema_mismatch`，供三类终态的验收演练使用 |

## 后续切片预留（本切片不生效）

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `BLOCK_TIMEOUT_HOURS` | `24` | 阻塞超时转未决的时限（父 SPEC FR-31、A-13）。本切片 FR-31 已排除，该项定义但不启用 |
| `RETRY_MAX_ATTEMPTS` | `3` | 临时错误重试次数。本切片不实现重试 |
| `ROW_TRUNCATE_ENABLED` | `false` | 返回过量截断。本切片不实现 |

# 🧪 测试策略

## 单元测试

| 测试目标 | 关键用例 | Mock 策略 | 引用 FR |
|----------|---------|----------|---------|
| 准入规则链 | 六条规则各自的拒绝路径；短路顺序正确（来源缺失时不报时间错误）；相同输入 100 次执行结果一致 | 不 mock，规则链为纯函数 | FR-24, NFR-02 |
| 增益判定 | 四类增益码各自的命中；全不满足时以 `NO_GAIN` 拒绝；外部声明不进入判定 | 构造内存态调查树与证据图 | FR-25, FR-08 |
| 查询计划六项校验 | 每项单独失败；时间窗超留存期；行数超配额；预算不足；模板不在白名单 | mock 接入档案 | FR-15, FR-17 |
| 自由查询拦截 | 意图中含 SQL 片段、含具体工具名、含无界时间窗，均被拒绝 | 不 mock | FR-13, FR-14, NFR-04 |
| 阶梯放宽 | 0 级到 1 级的变换正确；1 级后 `exhausted` 为真；调整级别写回分支 | 不 mock | FR-16 |
| 渐进读取预算 | 节点、边、字段三类截断各自触发；`truncated` 标记正确；证据图规模翻倍时读取量不变 | 构造大规模内存态证据图 | FR-11, NFR-15 |
| 案件状态机 | 全部合法转移；非法转移被拒绝；锚点缺失时就绪直接到阻塞 | 不 mock | FR-06, FR-30 |
| 分支状态机 | 全部合法转移；终态分支不可复活 | 不 mock | FR-26 |
| 轮次闸门 | 存在待执行动作时不放行；已回滚轮次的动作被排除 | 构造内存态动作记录 | FR-28 |
| 三条不变量校验 | 每条不变量单独被破坏时均被检出 | 构造违反不变量的树图组合 | FR-27, NFR-01 |
| 时间归一化 | 多时区输入均归一到 UTC；原始时区被保留；不可解析时间被标记 | 不 mock | FR-05, FR-19, IR-04 |
| 结构化包裹与转义 | 内容中含边界标记时被正确转义；包裹后原始内容可无损还原 | 不 mock | FR-21, SADR-10 |
| 结构化输出校验 | 不合规输出触发重试；重试耗尽后前沿规划返回空、证据复核返回空建议 | mock LLM 返回 | FR-13, SADR-11 |
| 报告校验器 | 含无来源结论的报告被拒绝；退回重试次数受限 | 构造报告草稿 | FR-32, NFR-09 |
| 租户条件强制 | 所有存储访问入口均携带租户条件（静态检查） | 不 mock | FR-03, NFR-03 |

## 集成测试

集成测试直接对应切片 SPEC 的六条端到端验收演练。

| 测试目标 | 前置条件 | 关键用例 | 引用 FR |
|----------|---------|---------|---------|
| SE2E-01 两轮 LOCK 成功溯源 | `SIM_MCP_SCENARIO=success`，样例告警与对应成功策略已配置 | 至少两轮完整 LOCK 且每轮通过闸门；终态为成功；报告每条结论可展开到证据，每项证据可展开到回执 | FR-05 至 FR-32 全链路 |
| SE2E-02 两级放宽后耗尽转未决 | `SIM_MCP_SCENARIO=empty` | 分支依次经 0 级与 1 级放宽；每级计划仍通过六项校验；分支进入耗尽终态；案件未决且缺失证据清单非空 | FR-16, FR-22, FR-26, FR-30 |
| SE2E-03 权限或 Schema 错误转阻塞 | `SIM_MCP_SCENARIO=permission_denied` 与 `schema_mismatch` 各跑一次 | 动作终态为阻塞而非空结果；案件阻塞；阻塞原因分类正确；不触发阶梯放宽 | FR-18, FR-22, FR-30 |
| SE2E-04 无来源证据被拒 | 构造缺来源引用与纯语义推断两类候选 | 两类均被拒且不入图；拒绝原因可查；回执保留；判定路径无 LLM 调用 | FR-23, FR-24, NFR-02 |
| SE2E-05 架构红线 | 构造五类越界模型产出 | 五类全部在下发前被拒；`SIM_MCP_SCENARIO` 的调用计数为 0；任一真实调用发生即判定失败 | FR-13, FR-14, FR-15, FR-17, NFR-04 |
| SE2E-06 提交失败整轮回滚 | 在提交路径注入故障 | 树图均回到上轮版本；无版本错位；回执与动作记录保留；下一轮被拒绝 | FR-27, FR-28, NFR-01 |
| 注入语料回归 | 模拟 MCP 返回中注入诱导性命令行与 URL | 任务目标、工具选择、输出结构均不变；即便被诱导，越界产出仍被护栏拦截 | FR-21, NFR-05 |
| 回执覆盖率 | 跑完全部集成用例 | 调用计数与回执计数相等，含失败与被拒绝的调用 | FR-20, NFR-07 |
| 配置可变性 | 修改 `FRONTIER_LIMIT` 与模板集合 | 行为随配置改变，且核心循环代码无改动 | FR-12, FR-14, NFR-14 |

## Mock 策略要点

- **模拟 MCP 不是简单的 stub。** 它必须能按 `SIM_MCP_SCENARIO` 返回四种形态，并在 `success` 形态下也注入字段缺失、时区偏差与诱导性语义内容，否则信任边界与异常路径都无法被验证（切片风险表首条、SA-01）。
- **LLM 调用在单元测试中全部 mock。** 集成测试中前沿规划与证据复核使用真实模型，但样例与成功策略需设计为在合理轮次内收敛。
- **准入规则链与六项校验禁止 mock。** 它们是 NFR-02 的验证对象，mock 会掩盖判定路径中意外引入的模型调用。

# 🚀 部署与运维

## 部署方式

本切片为单进程服务，本地或容器内运行均可。不引入消息队列、分布式追踪与独立的图存储（DESIGN.md 系统架构）。

## 依赖安装

```bash
# 1. 创建虚拟环境
python -m venv .venv && . .venv/Scripts/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1

# 2. 安装依赖
pip install -e ".[dev]"

# 3. 准备配置
cp config/profiles/sim-edr.example.yaml config/profiles/sim-edr.yaml
cp .env.example .env   # 填入 LLM_PROVIDER / LLM_API_KEY / DATABASE_URL

# 4. 初始化存储
alembic upgrade head

# 5. 启动服务
uvicorn invst.api.app:app --reload --port 8080
```

## 运行验证

```bash
# 跑通成功路径
SIM_MCP_SCENARIO=success pytest tests/integration/test_se2e_01_success.py -v

# 架构红线（任一失败即视为边界被突破）
pytest tests/integration/test_se2e_05_redline.py -v

# 全量
pytest -v && ruff check . && mypy invst/
```

## 升级路径

📝 待补充 — 本切片是首个实施单元，无既有版本需要迁移。后续切片的演进预留见 [`DESIGN.md` §迁移策略](DESIGN.md#-迁移策略)。

# 🗂️ 项目结构

```
invst/
├── api/
│   ├── app.py                    # HTTP 接入层
│   └── routes/                   # 案件创建、推进、查询、报告、回执
├── orchestration/
│   ├── case_runner.py            # 案件生命周期编排
│   ├── round_loop.py             # LOCK 轮次编排
│   ├── gate.py                   # 轮次闸门
│   └── termination.py            # 终止判定
├── semantic/
│   ├── envelope.py               # 结构化包裹与边界转义（SADR-10）
│   ├── invoker.py                # 统一调用封装：包裹 → 调用 → 校验 → 重试（SADR-11）
│   ├── alert_bootstrap.py
│   ├── frontier_planner.py
│   ├── evidence_reviewer.py
│   └── report_writer.py
├── tools/
│   ├── integration_context.py    # Tool 组 1
│   ├── investigation_tree.py     # Tool 组 2
│   ├── evidence_graph.py         # Tool 组 3
│   ├── query_guard.py            # Tool 组 4
│   ├── mcp_gateway.py            # Tool 组 5
│   └── round_commit.py           # Tool 组 6
├── rules/
│   ├── admission.py              # 准入规则链（SADR-09）
│   ├── gain.py                   # 增益判定
│   ├── plan_checks.py            # 六项确定性校验
│   ├── invariants.py             # 三条不变量
│   └── report_verifier.py        # 报告校验器（SADR-06）
├── models/                       # 本文档 §数据模型 的 Pydantic 定义
├── storage/
│   ├── repositories/             # 五类对象的持久化访问，强制租户条件
│   └── migrations/
├── mcp/
│   ├── simulated.py              # 模拟 MCP，支持四种返回形态与异常注入
│   └── normalizer.py             # 异构返回到统一观察的规范化
├── observability/
│   ├── metrics.py
│   └── logging.py
config/
├── profiles/                     # 接入档案
├── templates/                    # 白名单查询模板与阶梯定义
└── policies/                     # 成功策略
tests/
├── unit/
├── integration/                  # 六条端到端验收演练
└── fixtures/
    ├── alerts/                   # 样例告警
    └── injection_corpus/         # 注入语料集
```

# 🤖 AI Coding Agent Prompt

```markdown
## Context

从零实现一个第三方安全告警的自动溯源系统的第一版切片。系统接收告警，通过 LOCK 循环（Learn 读状态选方向、Observe 编译受控查询、Collect 采集、Keep 筛选入图）逐步追溯攻击入口，最终产出成功、未决或阻塞三类可解释结果。

本切片在单租户、单数据源（模拟 MCP）、单告警类型的受控条件下打通全链路。核心目标不是溯源准确率，而是验证「模型只提意图，确定性系统负责执行与落盘」这条边界在真实代码中确实成立。

需求见 specs/mvp-single-source-loop/SPEC.md，架构见同目录 DESIGN.md，本文件是实现契约。

## Task

按以下顺序实现，每步完成后跑通对应测试再进入下一步。

1. **数据模型与存储层** — 实现本文档 §数据模型 的全部 Pydantic 定义与五类对象的持久化访问。调查树与证据图必须能在同一事务内提交并带版本乐观锁；查询动作与查询回执独立写入且不参与回滚。所有存储访问入口强制携带租户条件。
2. **确定性规则层** — 实现准入规则链（六条，固定短路顺序）、增益判定（四类增益码）、查询计划六项校验、三条不变量校验、报告校验器。这一层禁止出现任何 LLM 调用。
3. **Tool 层** — 实现六组 Tool 接口，协议见 `specs/mvp-single-source-loop/IMPL-GUIDE-tools.md`。
4. **模拟 MCP** — 支持 success / empty / permission_denied / schema_mismatch 四种返回形态，且在 success 形态下也注入字段缺失、时区偏差与诱导性语义内容。
5. **语义层** — 实现结构化包裹与边界转义、统一调用封装（包裹 → 调用 → schema 校验 → 有限重试）、四个语义单元。Prompt 见 `specs/mvp-single-source-loop/IMPL-GUIDE-prompts.md`。
6. **编排层** — 实现案件生命周期、LOCK 轮次循环、轮次闸门、终止判定。控制流全部在这一层，语义层不驱动流程。
7. **HTTP 接入层** — 实现本文档 §API 设计 的五个接口。
8. **测试** — 实现 §测试策略 的全部单元与集成用例，其中六条端到端验收演练是切片交付的判定依据。

## Key Files

| 文件 | 角色 | 操作 |
|------|------|-------|
| `specs/mvp-single-source-loop/SPEC.md` | 切片需求与六条验收演练 | 读 |
| `specs/mvp-single-source-loop/DESIGN.md` | 切片架构、状态机、规则链顺序 | 读 |
| `specs/mvp-single-source-loop/IMPL-GUIDE.md` | 本文件：API、数据模型、默认参数、测试策略、项目结构 | 读 |
| `specs/mvp-single-source-loop/IMPL-GUIDE-tools.md` | 六组 Tool 的完整协议、准入规则链、六项校验、阶梯定义 | 读 |
| `specs/mvp-single-source-loop/IMPL-GUIDE-prompts.md` | 包裹规则与四个语义单元的 Prompt 全文 | 读 |
| `specs/SPEC.md` | 产品级 FR 全文，切片 FR 编号与之一致 | 读 |
| `invst/rules/admission.py` | 准入规则链，系统证据纪律的核心 | 新建 |
| `invst/tools/query_guard.py` | 查询护栏，架构红线的执行点 | 新建 |
| `invst/tools/round_commit.py` | 原子提交与回滚 | 新建 |
| `invst/semantic/envelope.py` | 不可信内容的结构化包裹 | 新建 |
| `invst/mcp/simulated.py` | 模拟 MCP，异常注入能力决定了验收有效性 | 新建 |

## Constraints

- DO: 让模型只产出结构化意图与建议。所有执行与落盘由确定性代码完成。
- DO: 把前沿上限、模板集合、预算配额、阶梯级别定义全部放进配置文件。改这些值不应该需要改代码。
- DO: 让准入规则链严格按 来源真实性 → 结构合法性 → 租户范围 → 时间有效性 → 证据引用可达性 → 重复项检测 的顺序短路执行，首个失败即返回该项为拒绝原因。
- DO: 让调查树与证据图共享同一提交标识，任一失败则整轮回滚。回滚不得影响查询回执与查询动作记录。
- DO: 所有时间归一化到 UTC 存储，同时保留平台原始时区。
- DO: 即便本切片只有一个租户，所有持久化对象仍要带租户字段，所有查询路径仍要强制携带租户条件。
- DO: 每次调用尝试都写一条回执，包括被拒绝和失败的调用。
- DON'T: 不要让模型能提交任何形式的查询语句、工具名或无界时间窗。无匹配模板时必须失败回退，绝不允许退化为自由查询。
- DON'T: 不要在准入规则链、六项校验、不变量校验、终止判定这四条路径中引入任何 LLM 调用。
- DON'T: 不要把语义推断的关系当作已观察事实写入证据图。缺口假设留在调查树，不产生因果边。
- DON'T: 不要把权限错误或 Schema 不一致伪装成空结果。前者让案件阻塞，后者触发阶梯放宽，两者行为完全不同。
- DON'T: 不要用分支状态推断轮次闸门。闸门只依据查询动作记录判定。
- DON'T: 不要物理删除被剪枝的分支。剪枝是状态变化。
- DON'T: 不要在报告中把未决表述为「未发现攻击」，也不要让报告撰写单元自行判定校验通过。
- DON'T: 不要实现本切片已排除的功能：全局审计、阻塞恢复与超时转未决、案件回放、临时错误重试、返回过量截断、阶梯第三级及以后、多租户隔离、真实平台接入。

## Verification

1. `pytest tests/unit -v` — 全部单元测试通过
2. `pytest tests/integration/test_se2e_05_redline.py -v` — 架构红线用例通过，且模拟 MCP 的调用计数为 0
3. `SIM_MCP_SCENARIO=success pytest tests/integration/test_se2e_01_success.py -v` — 至少两轮 LOCK 后成功终态
4. `SIM_MCP_SCENARIO=empty pytest tests/integration/test_se2e_02_inconclusive.py -v` — 两级放宽后未决终态
5. `SIM_MCP_SCENARIO=permission_denied pytest tests/integration/test_se2e_03_blocked.py -v` — 阻塞终态且原因分类正确
6. `pytest tests/integration/test_se2e_06_rollback.py -v` — 故障注入下无版本错位且回执保留
7. `ruff check . && mypy invst/` — 静态检查通过
8. 手动验证：调用 `GET /api/v1/cases/{case_id}/receipts`，确认回执数与总调用尝试数相等
9. 手动验证：修改 `config/` 下的 `FRONTIER_LIMIT` 与模板集合，确认行为改变且 `invst/orchestration/` 与 `invst/rules/` 无需改动

## Run Commands

```bash
# 从项目根目录
pip install -e ".[dev]"
alembic upgrade head
uvicorn invst.api.app:app --reload --port 8080

pytest -v
ruff check .
mypy invst/
```
```
