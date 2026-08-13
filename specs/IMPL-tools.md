---
title: Tool 与接口实现合同
artifact: IMPL-PACK
version: "0.4"
status: approved-for-tasking
date: 2026-08-13
parent: IMPL.md
---

# IMPL Tools：Supervisor、State-aware Gateway 与四个后端 Plane

本文定义 Tool 与内部接口的权限、输入输出、幂等、超时、失败和审计。Main Agent 只看到 Supervisor Tool；AlertTracing SubAgent 只看到当前 canonical phase 的 Gateway Tool 投影；Workbench、Provider、Context、Orchestration、Execution、Evaluation 和 Governance 后端接口永不直接注入模型。八个共享自主调查 payload 只引用 [IMPL.md](IMPL.md) 的 `contracts.autonomy`，不在本分册复制字段定义。

provider-backed profile 的所有接口在反序列化阶段递归拒绝预置 evidence round/curated frontier、预置或预编译查询、预期/排除 observation_ref、隐藏路径/真值和 offline fallback。拒绝码为 `PROVIDER_CONTRACT_VIOLATION`，不得通过删除字段后继续运行。

## 1. 通用接口信封

### 1.1 请求元数据

所有非纯函数接口都接收 Host 注入的元数据，模型不可覆盖：

```json
{
  "request_id": "uuid",
  "trace_id": "string",
  "actor": {"type": "MAIN_AGENT|ALERT_TRACING_AGENT|GATEWAY|WORKER|HUMAN|ADMIN", "id": "string"},
  "task_id": "uuid-or-null",
  "subagent_thread_id": "uuid-or-null",
  "activation_id": "uuid-or-null",
  "case_id": "uuid-or-null",
  "round_id": "uuid-or-null",
  "commit_id": "uuid-or-null",
  "canonical_phase": "string-or-null",
  "expected_state_version": 0,
  "autonomy_policy_version": "string-or-null",
  "effect_key": "stable-string-or-null",
  "tool_call_id": "string-or-null",
  "deadline": "RFC3339"
}
```

上述字段由 Tool wrapper 或服务身份注入，均不出现在模型参数 Schema。Gateway 根据语义 payload、case、phase 和规范输入引用计算稳定业务 `effect_key`，不信任模型生成幂等键。

### 1.2 统一错误

```json
{
  "error": {
    "scope": "ATTEMPT_LOCAL|ACTION_LOCAL|CAPABILITY_SCOPED|CASE_SCOPED|SYSTEM_CONSISTENCY",
    "code": "STABLE_ENUM",
    "message": "safe bounded message",
    "retryable": false,
    "refs": ["opaque-id"],
    "details": {}
  }
}
```

错误正文不得包含凭据、对象地址、原始正文或未脱敏字段。调用者只按 `scope`、`code` 和 `retryable` 路由，不解析 `message`。

### 1.3 审计与指标

每次调用记录：接口名与版本、actor、scope、输入摘要、输出摘要、开始/结束、结果、错误码、重试、返回记录数/字节数、预算消耗和关联 ID。Gateway Tool 额外记录 activation、phase、输入/输出 state version、allowed action 和 SOPDecision；Governance Tool 记录授权依据。

### 1.4 Gateway 统一响应

```json
{
  "result": {},
  "canonical": {
    "case_id": "uuid",
    "state_version": 18,
    "phase": "QUERYING",
    "commit_id": "uuid",
    "allowed_actions": []
  },
  "activation_directive": "CONTINUE|YIELD|TERMINAL|SUPERSEDED",
  "yield_reason": "WAITING_EXTERNAL|null",
  "effect_refs": ["opaque-id"],
  "error": null
}
```

每次 mutating Tool 成功都返回推进后的规范版本。`STALE_STATE`、`LEASE_LOST` 或重复事件已由其他激活处理时返回 `SUPERSEDED`；模型不得基于旧响应继续调用 Tool。

## 2. Supervisor Plane：Main Agent 可见 Tool

Supervisor Facade 内部使用同部署 ASGI Agent Protocol/SDK，但不直接安装默认 AsyncSubAgentMiddleware，从而不暴露 `update_async_task` 和 `cancel_async_task`。

### SUP-01 `start_alert_tracing.v1`

**模型参数**：`provider_baseline_ref`、`alert_ref`、`alert_descriptor_digest` 和用户理由；deployment、actor 与授权范围由 Host 注入。模型/前端不能提交数据源实例、时间窗、初始实体或能力范围。

**行为**：Host 重新读取精确 `ProviderAlertDescriptor`，验证 baseline/status/digest 后从其构造 Case scope，并创建新的 EvaluationRun、Case、AgentDispatch、SubAgent thread 与初始 Wakeup。同一次显式启动由请求幂等键去重；“重新评测”必须使用新键并得到新 EvaluationRun/case。立即返回 `evaluation_run_id`、`task_id`、`case_id` 和 `QUEUED|RUNNING`，不得同步等待调查。

**失败**：缺输入 `ACTION_LOCAL/INVALID_ALERT_INPUT`；未授权 `CASE_SCOPED/DISPATCH_DENIED`；持久化不一致 `SYSTEM_CONSISTENCY/DISPATCH_FAILED`。

### SUP-02 `check_alert_tracing.v1`

**模型参数**：`task_id`。返回最新 canonical lifecycle、phase、等待原因、进度摘要、预算摘要和正式报告是否可用。历史消息中的状态一律视为过期；每次展示前必须调用本 Tool。只读、默认 2s。

### SUP-03 `list_alert_tracing.v1`

**模型参数**：可选状态/时间过滤和有界 cursor。返回当前用户可见的 task/case/status 摘要；禁止原始证据、内部 Tool 轨迹或无限分页。

### SUP-04 `get_alert_tracing_report.v1`

**模型参数**：`task_id`。只有规范报告已冻结时返回正式报告对象；运行中返回 `ACTION_LOCAL/REPORT_NOT_READY`，阻塞或未决终态仍返回相应正式报告。Main Agent 不得借此读取原始记录或内部 evidence-review 片段。

Supervisor Tool 集中不存在 update、cancel、approval、raw read 或内部 Gateway passthrough；对应 Tool 名称出现在模型请求中即启动/运行时自检失败。

## 2A. Workbench Facade 与 Provider Plane：非模型接口

### WB-01 `workbench.list_provider_alerts.v1`

按固定 `provider_baseline_ref` 与有界 cursor 返回 `ProviderAlertDescriptor[]`。descriptor 来自 Provider catalog 且逐个通过共享 Schema；响应不包含 query、round、frontier、observation_ref、路径、结论或隐藏评分引用。前端不直连 Provider。

### WB-02 `workbench.start_evaluation.v1`

输入只含 baseline/alert/descriptor digest 与显式新运行幂等键，行为与 SUP-01 使用同一个 application use case；不得接收自由文本范围字段。provider-backed 模型配置缺失或 profile 允许 offline 时 fail closed，不创建“有效”运行。

### WB-03 `workbench.list_case_events.v1`

输入 EvaluationRun/case 与最后 `sequence` cursor；输出共享 `CaseEvent[]` 和 next cursor。只返回当前运行的脱敏规范引用，禁止 raw payload、Tool 全文、messages、reasoning 或合成事件。

### WB-04 `workbench.get_case_snapshot.v1`

按事件中的精确 `state_version/commit_id` 返回工作台读模型；版本暂不可用时返回 `EVENT_STREAM_GAP`，不得改读 latest 或生成完成状态。

### PVD-01 `provider.read_catalog.v1`

只由 Workbench 后端调用，返回固定 `ProviderBaselineVersion` 与 `ProviderAlertDescriptor`。运行时 baseline 不包含或引用隐藏评分材料。

### PVD-02 `provider.execute_frozen_query.v1`

只由 QueryWorker 调用；唯一业务输入是共享 `FrozenProviderQueryPlan` 与 Host 身份元数据。Provider 逐项复核 baseline、descriptor digest、授权范围摘要、capability、只读证明和 plan digest，不接受模型/前端补充参数。返回实际记录与 opaque selector；selector 来自本次查询结果，不得预置在计划中。

## 3. State-aware Gateway：AlertTracing SubAgent 可见 Tool

### 3.1 动态能力投影

所有 Gateway Tool 在注册表中预先定义，但 `StateConstraintMiddleware` 仅把当前 phase 与 `allowed_actions` 同时允许的名称传给模型。`wrap_tool_call` 在执行前重新读取 PostgreSQL，校验写租约、state version、phase、自治策略、预算和权限。读 Tool 同样固定 case/commit/scope，不允许模型传这些字段。

### 3.2 只读 Gateway Tool

| Tool | 后端 | 可见 phase |
|---|---|---|
| `gateway.get_case_snapshot.v1` | CTX-01 | PLANNING、CONCLUDING |
| `gateway.read_evidence_subgraph.v1` | CTX-02 | PLANNING、CONCLUDING |
| `gateway.read_raw_evidence_fragment.v1` | CTX-03 | REVIEWING |
| `gateway.get_capability_schema.v1` | CTX-04 | ADAPTING |
| `gateway.compare_capability_schema.v1` | CTX-05 | ADAPTING |
| `gateway.get_asset_semantics.v1` | CTX-06 | ADAPTING、REVIEWING |

模型参数和返回数据形态沿用对应 CTX 合同，但额外包裹统一 Gateway 响应。`gateway.read_raw_evidence_fragment` 是例外：checkpointed ToolMessage 只含一次性 `fragment_handle`、receipt/selector、内容与字段摘要、redaction 和预算，不含 `content_json_string`。正文保存在当前进程的有界临时缓存，通过 `UntrackedValue`/model-request override 作为 `UNTRUSTED_EXTERNAL_DATA` 注入下一次 model call；handle 在使用、激活结束或超时后销毁，崩溃后必须重新授权读取。正文永不进入 Checkpoint、trace、audit payload 或 AgentWorkingSummary。

### GW-01 `gateway.submit_adaptation_candidate.v1`

**模型参数**：`CapabilityAdaptationOutput.v1`。仅在 `ADAPTING` 且动作允许时调用。Gateway 执行 schema/read-only 校验和 ORC-02 CAS；成功推进 `PLANNING/CONTINUE`。元数据仍可补充时返回 typed failures 与 `ADAPTING/CONTINUE`；所有必需能力不可用时确定性阻塞并返回 `TERMINAL` 或 `YIELD`。

### GW-02 `gateway.submit_investigation_intents.v1`

**模型参数**：`FrontierPlanningOutput.v1`，且 decision 必须为 `PROPOSE_INTENTS`。Gateway 对整批 Intent 调用 ORC-01 并校验单调收敛；任一需收窄时不创建本批 QueryAction，返回 feedback、`PLANNING/CONTINUE`。全部可编译时，在事务中为整批预留预算并创建 Action，冻结 action set，推进 `QUERYING`，返回 `YIELD/WAITING_EXTERNAL`。

### GW-03 `gateway.request_conclusion.v1`

**模型参数**：`FrontierPlanningOutput.v1` 的 conclusion request。Gateway 检查硬停止、当前前沿和策略允许后推进 `CONCLUDING`；同一激活预算足够时返回 `CONTINUE`，否则 `YIELD/ACTIVATION_BUDGET`。模型不能直接选择终态。

### GW-04 `gateway.submit_evidence_review.v1`

**模型参数**：`EvidenceReviewOutput.v1`。仅处理当前 ReviewBatch 的规范 Receipt。Gateway 执行 ORC-05、逐候选准入与 ORC-06 原子提交；原始内容不得进入调用审计正文。成功返回新 commit，并根据硬条件推进 `PLANNING` 或 `CONCLUDING`；可继续则 `CONTINUE`，外部等待或激活预算到期则 `YIELD`。

### GW-05 `gateway.submit_conclusion_candidate.v1`

**模型参数**：`CaseConclusionOutput.v1`。Gateway 保存 ConclusionAttempt 并调用 ORC-07。`REPAIRABLE` 返回同 phase typed failures/`CONTINUE`；需要新证据推进 `PLANNING`；候选模式准备审核并 `YIELD/WAITING_HUMAN`，activation wrapper 进入只含 review 引用的 Interrupt；有效批准模式或无证据终态由 ORC-09 生效并返回 `TERMINAL`。模型不能修改图来修复结论。

## 4. Context Plane：仅 Gateway 调用的只读后端

### 4.1 通用安全包装器

Context Tool 的 Python 函数签名中可以出现模型参数，但 `case_id`、`commit_id`、部署范围、允许 Receipt、时间窗、最大记录数、最大字节数和截止时间必须从不可变 `ToolRuntimeContext` 注入，不能由模型参数传入。

返回内容满足：

- 只包含固定版本的业务数据；
- 有 `data_source = postgres_canonical|neo4j_projection|raw_evidence_service|capability_registry`；
- 有 `content_sha256`、`record_count`、`truncated` 和 `next_request_hint`；
- 外部正文放入 `untrusted_data_blocks`，不拼进 Tool 描述或系统 Prompt；
- 到预算上限时显式返回 `BUDGET_LIMIT`，不静默扩大分页。

### CTX-01 `context.get_case_snapshot.v1`

**用途**：为 `frontier-planning` 或 `case-conclusion` 扩展当前案件的树图摘要。

**模型参数**：

```json
{
  "selectors": [{"kind": "BRANCH|GAP|FACT|CLAIM|FAILURE|POLICY", "ref": "uuid"}],
  "include": ["SUMMARY", "NEIGHBORS", "PROVENANCE_SUMMARY"],
  "max_items": 50
}
```

**返回**：对象摘要、类型、状态、版本引用和可选邻接摘要；不返回原始正文。

**权限**：仅 Gateway 在 `PLANNING`、`CONCLUDING` 代表当前激活调用；选择器必须已出现在基础快照或其一跳规范邻接。

**一致性**：严格读取注入 `commit_id`。PostgreSQL 可重复读；无副作用，无幂等键。

**超时/失败**：默认 2s；可在同一 Skill Tool 预算内重试一次。引用不存在为 `ACTION_LOCAL/REFERENCE_NOT_FOUND`；版本损坏为 `SYSTEM_CONSISTENCY/CANONICAL_VERSION_MISMATCH`。

### CTX-02 `context.read_evidence_subgraph.v1`

**用途**：读取固定提交的有界规范证据子图。

**模型参数**：

```json
{
  "seed_entity_refs": ["uuid"],
  "relation_types": ["COMMUNICATED_WITH"],
  "max_hops": 3,
  "max_nodes": 100,
  "max_edges": 200
}
```

**返回**：实体、规范关系、支持 ObservedFact/Receipt 引用、投影来源、实际节点边数。

**权限**：仅 Gateway 在 `PLANNING`、`CONCLUDING` 调用；Host 取模型值与部署配置上限的最小值。

**一致性算法**：

1. 查询 Neo4j 投影元数据是否存在精确 `commit_id`；
2. 存在则在事务内限定 `commit_id` 返回 `neo4j_projection`；
3. 缺失、投影滞后或 Neo4j 不可用时从 PostgreSQL 规范节点/边读取同一提交，返回 `postgres_canonical`；
4. 永不退化为 Neo4j 最新版本。

**超时/失败**：Neo4j 尝试默认 1s，总 Tool 3s；fallback 不计模型 Tool 重试。两侧规范读取都失败为 `SYSTEM_CONSISTENCY/GRAPH_READ_UNAVAILABLE`。

### CTX-03 `context.read_raw_evidence_fragment.v1`

**用途**：为 `evidence-review` 解密并返回当前案件、当前允许 Receipt 下的特定记录或字段。

**模型参数**：

```json
{
  "receipt_id": "uuid",
  "record_selectors": ["opaque-record-id"],
  "field_paths": ["$.host.id", "$.timestamp"],
  "purpose": "NORMALIZE_EVENT|RESOLVE_FIELD_AMBIGUITY"
}
```

**返回**：

```json
{
  "data_source": "raw_evidence_service",
  "receipt_id": "uuid",
  "schema_fingerprint": "sha256",
  "records": [
    {
      "record_selector": "opaque-record-id",
      "content_json_string": "escaped JSON",
      "content_sha256": "sha256",
      "field_digests": {"$.host.id": "sha256"},
      "redactions": ["field-path"]
    }
  ],
  "truncated": false,
  "budget_debit": {"records": 1, "bytes": 512}
}
```

**权限**：仅 Gateway 在 `REVIEWING` 调用。Receipt 必须在 activation allowlist；记录选择器必须来自 Receipt 索引或初始片段；字段路径必须通过安全 JSON path 子集验证。禁止通配递归、脚本表达式和跨对象跳转。

**安全**：服务内部访问对象引用和 KMS；Tool 输出不含对象 URL、DEK/KEK 引用或凭据。应用字段级授权和脱敏。每次读取不可变审计。

该返回合同只存在于 Gateway 与 RawEvidenceService 内部；`records[*].content_json_string` 禁止序列化进模型 ToolMessage、LangGraph state、trace attribute 或通用审计 payload。Gateway 按 3.2 的临时 handle 协议交给模型。

**预算/超时**：默认每次不超过 20 条、256 KiB，最终值取环境与调用预算最小值；KMS+对象读取默认 5s。KMS/对象暂时失败为 `ATTEMPT_LOCAL`；授权失败为 `CASE_SCOPED/RAW_ACCESS_DENIED`；摘要不符为 `SYSTEM_CONSISTENCY/RAW_DIGEST_MISMATCH`。

### CTX-04 `context.get_capability_schema.v1`

**用途**：读取固定 capability snapshot 中一个 Tool 的完整输入/输出 Schema、枚举、说明和只读声明。

**模型参数**：`{"capability_ref":"stable-ref","sections":["INPUT","OUTPUT","ENUMS","DECLARATIONS"]}`。

**返回**：版本、Schema 指纹、规范 JSON Schema、说明来源、权限声明与留存/速率约束；无业务数据。

**权限**：仅 Gateway 在 `ADAPTING` 调用；capability 必须在初始索引。

**超时/失败**：2s；不存在为 `CAPABILITY_SCOPED/CAPABILITY_NOT_FOUND`，Schema 无法解析为 `CAPABILITY_SCOPED/SCHEMA_INVALID`。

### CTX-05 `context.compare_capability_schema.v1`

**用途**：比较当前与批准资产记录的 Schema 指纹，返回结构差异。

**模型参数**：`{"capability_ref":"stable-ref","approved_schema_fingerprint":"sha256"}`。

**返回**：新增/删除/改名不可判断的 path、类型/必填/枚举变化、兼容级别 `COMPATIBLE|POTENTIALLY_INCOMPATIBLE|INCOMPATIBLE`。只做结构 diff，不宣称语义兼容。

**权限/超时**：仅 Gateway 在 `ADAPTING` 调用，2s，无副作用。

### CTX-06 `context.get_approved_asset_semantics.v1`

**用途**：读取批准资产版本或当前候选摘要的字段语义、事实类型和策略摘要。

**模型参数**：`{"asset_ref":"injected-or-visible-ref","sections":["FIELD_SEMANTICS","EVIDENCE_TYPES","POLICY_SUMMARY"]}`。

**权限**：仅 Gateway 在 `ADAPTING`、`REVIEWING` 调用。Host 强制资产引用必须与 activation `asset_context` 一致；候选模式只返回当前摘要，不提供旧候选内容。

**失败**：摘要改变为 `ACTION_LOCAL/CANDIDATE_DIGEST_CHANGED`；批准版本缺失为 `SYSTEM_CONSISTENCY/ASSET_VERSION_MISSING`。

## 5. Orchestration Plane：仅 Gateway/确定性服务调用

### ORC-01 `orchestration.compile_intent.v1`（intent-to-query MCP）

这是用户确认的具体 Intent 转 Query 接口。它由 Gateway 的 Orchestration 服务调用，不注入模型。

**输入**：

```json
{
  "case_id": "uuid",
  "round_id": "uuid",
  "intent": {},
  "parent_intent_and_feedback": {"intent_ref": "uuid-or-null", "feedback_ref": "uuid-or-null"},
  "asset_ref": {"mode": "APPROVED|CANDIDATE", "version_or_digest": "string"},
  "capability_snapshot_ref": "uuid",
  "connection_constraint_ref": "uuid",
  "budget_view_ref": "uuid"
}
```

**输出：共享 `IntentCompilationResult.v1`**

`kind=COMPILED` 时必须携带 `FrozenProviderQueryPlan`，其 `intent_ref`、baseline、alert descriptor digest、authorized scope digest、asset、capability、Schema、只读证明、arguments、collection scope、result contract、估算、compiler version 和 plan digest 全部冻结。`kind=REFINE` 时只携带现有 `IntentRefinementFeedback`。两者严格 one-of，并绑定同一个 intent_ref。

**行为**：给定相同 Intent、Provider baseline/alert/scope digest、资产内容、Schema、连接约束与预算快照，编译结果和 `plan_digest` 必须确定。编译器使用 Provider capability Schema、声明式资产语义和白名单 transform，不运行模型或代码；它不得读取 evidence round、curated frontier、预期 observation_ref、隐藏路径或评分材料，也不得接受预置 QueryPlan。

**单调收敛**：有父反馈时，编译器先比较规范化 Intent；任何维度变宽返回 `NON_MONOTONIC_REFINEMENT`，不创建计划。

**幂等/超时**：`effect_key=sha256(intent+asset+schema+constraints+budget_view)`；重复请求返回同一编译记录。默认 5s。不可用为 `CAPABILITY_SCOPED/COMPILER_UNAVAILABLE`。

### ORC-02 `orchestration.put_candidate_working_copy.v1`

**用途**：保存 capability-adaptation 输出。

**输入**：数据源实例、`expected_base_digest`、候选内容、能力指纹。

**行为**：以 compare-and-swap 原地覆盖单个工作副本；不保存旧内容。成功返回新 `candidate_digest` 和更新时间。

**幂等**：相同内容摘要重复调用返回已存在结果。基础摘要不匹配为 `ACTION_LOCAL/CANDIDATE_CONFLICT`，调用方重新读取；不得自动 merge。

### ORC-03 `orchestration.reserve_and_create_action.v1`

**用途**：在同一 PostgreSQL 事务中预留预算并创建 QueryAction。

**输入**：case/round/intent/plan 引用、估算消耗、`logical_idempotency_key`。

**事务不变量**：锁定相关预算账户；校验案件、轮次、资产、Schema 和计划仍有效；插入 reservation 和 Action。任一失败全部回滚。

**返回**：`action_id`、reservation、状态 `READY`，或编译式预算反馈。重复幂等键返回同一 Action，不重复预留。

**失败**：预算不足为 `ACTION_LOCAL/BUDGET_RESERVATION_FAILED` 并带可转成 refinement 的 bounds；规范状态错配为 `SYSTEM_CONSISTENCY`。

### ORC-04 `orchestration.get_round_barrier.v1`

**用途**：读取一轮所有 Action 的当前终态和规范 Receipt 引用。

**输入**：round_id、expected action ID set digest。

**返回**：`READY|WAITING|BROKEN`、各状态计数、非终态 ID、规范 Receipt、失败范围。Action 集合摘要变化为 `SYSTEM_CONSISTENCY/BARRIER_SET_CHANGED`。

### ORC-05 `orchestration.admit_evidence.v1`

**用途**：校验 EvidenceReviewOutput 并生成尚未提交的 `RoundChangeSet`。

**输入**：case/round/commit、Receipt 集合、Skill output、Schema/Prompt/model 审计引用。

**行为**：逐字段验证真实原始绑定、范围、时间、类型、摘要和重复事实键。通过的候选生成 ObservedFact/ExternalClaim/Hypothesis change；拒绝项返回 typed rejection。不得写规范树图。

**幂等**：`effect_key=sha256(round+receipt-set+skill-output)`；返回同一 ChangeSet。原始引用损坏为 `SYSTEM_CONSISTENCY`。

### ORC-06 `orchestration.commit_round.v1`

**用途**：原子提交树版本、图版本、事实、关系、轮次状态和 Neo4j Outbox。

**输入**：round_id、input_commit_id、change_set_id、action set digest、effect_key。

**行为**：Serializable 或等价显式锁事务；验证输入版本仍为 case current；插入新树图版本和共享 `commit_id`；更新 case/round；写 Outbox；提交。

**幂等**：effect_key 唯一。重复调用返回既有 output commit。任何部分失败全部回滚并返回 `SYSTEM_CONSISTENCY/ROUND_COMMIT_FAILED`。

### ORC-07 `orchestration.verify_conclusion.v1`

**用途**：逐条验证 CaseConclusionOutput。

**输入**：case_id、commit_id、固定策略版本、candidate output。

**返回**：每条 path 的 `VALID|INVALID`、失败码、证明摘要、满足的最低条件；总结果 `SUCCESS_QUALIFIED|REPAIRABLE|INCONCLUSIVE|CANONICAL_BROKEN`。

**行为**：只读 PostgreSQL 规范图和来源索引，不调用模型，不信任候选携带的 Receipt 列表。相同输入确定性返回。

### ORC-08 `orchestration.prepare_review.v1`

**用途**：构建候选模式 Interrupt 引用，不把完整原始正文放入 Checkpoint。

**输入**：case/conclusion proof/candidate digest/查询摘要/字段对照/失败摘要。

**返回**：不可变 `review_session_id`、展示对象引用和 `review_digest`。无外部副作用；effect_key 唯一。

### ORC-09 `orchestration.enact_case_outcome.v1`

**用途**：在证明和授权满足后生效案件结果与外部升级。

**输入**：case、proof、asset mode、可选 CaseEscalationDecision、外部 alert reference、effect_key。

**硬检查**：

- `SUCCEEDED` 必须有有效 proof；
- 批准资产模式可自动升级；候选模式必须有批准的 CaseEscalationDecision；
- `close_alert` 不在接口 Schema 中；
- 终态写入与外部升级 effect 分离记录，便于外部结果未知时恢复。

**幂等**：外部升级使用稳定 external idempotency key；若外部接口不支持幂等，状态进入 `OUTCOME_SUCCEEDED/ESCALATION_UNKNOWN` 并转人工，不盲重试。

## 6. Execution Plane：Worker 专用

### EXE-01 `execution.claim_action.v1`

用 `SELECT ... FOR UPDATE SKIP LOCKED` 或等价方式领取 `READY`/租约过期 Action，写 `lease_owner`、`lease_token`、`lease_expires_at` 并创建 QueryAttempt。返回共享 `FrozenProviderQueryPlan`。重复 claim 不修改其他有效租约。

默认数据库操作 2s；无可领取项返回空而非错误。

### EXE-02 `execution.execute_readonly_query.v1`

Worker 根据 FrozenProviderQueryPlan 的 Provider baseline/capability ref 调用 PVD-02 或第三方只读 MCP adapter。调用前再次验证 descriptor/scope digest、连接权限、Schema 指纹、只读声明、时间和 retention；不允许 Worker 改参数或切换到 offline provider。

返回原始字节流、响应元数据、实际调用/行数/字节/成本和 provider request ID。超时必须标记结果是否 `KNOWN_NOT_CALLED|CALL_RESULT_UNKNOWN|KNOWN_RESPONSE`。

### EXE-03 `execution.store_attempt_receipt.v1`

**用途**：先加密保存原始响应，再在 PostgreSQL 创建不可变 Receipt 和记录索引。

**步骤**：生成 DEK -> 流式加密与摘要 -> 对象存储 conditional put -> KMS 封装 DEK -> 插入 RawObjectMetadata/Receipt -> Attempt 指向 Receipt。对象键由服务内部生成。

**幂等**：以 `attempt_id` 和原始内容摘要唯一。数据库写失败但对象已存在时，恢复流程以 pending object journal 重新关联或清理；不得创建两个规范 Receipt。

### EXE-04 `execution.finalize_attempt.v1`

结算实际预算、释放未用预留、写 Attempt 终态，并以原子 compare-and-set 竞争 Action 的 `canonical_receipt_id`。首个有效成功获胜；后来成功标记 `DUPLICATE_SUCCESS`。失败按错误 scope 决定新 Attempt、Action 终态或能力阻塞。

### EXE-05 `execution.project_graph_commit.v1`

领取 ProjectionOutbox，按 `commit_id` 幂等 MERGE 到 Neo4j，完成后写 projection watermark。投影读侧只有 watermark 精确包含 commit 才可使用。失败不影响 PostgreSQL 规范事实；有界退避重试并暴露滞后。

## 6A. Evaluation Plane：运行后专用

### EVL-01 `evaluation.finalize_validity.v1`

输入固定 EvaluationRun 配置摘要、模型调用审计计数、fallback 审计、隐藏真值泄漏扫描和 trace 完整性结果，输出共享 `EvaluationValidity`。该接口不读取或修改 Case 事实；`VALID` 的硬条件由共享合同执行，不能由评分器放宽。

### EVL-02 `evaluation.score_terminal_run.v1`

仅在 Case 终态或 EvaluationRun 明确失败后，由独立服务读取冻结报告、轨迹和部署侧隐藏评分材料，输出评分制品引用。隐藏材料的 locator、答案、预期路径和 observation refs 不进入 ProviderBaselineVersion、CaseEvent 或任何运行时 Tool 返回。

## 7. Governance Plane：授权人/管理员专用

### GOV-01 `governance.submit_review_decisions.v1`

**输入**：review_session_id、review_digest、当前 candidate_digest、可选 `CaseEscalationDecision`、可选 `AssetPromotionDecision`、审核人身份与理由。

**行为**：校验 RBAC、部署范围、review/candidate digest；在一个事务中插入两个语义独立的不可变决定。Asset approve 同时冻结当前工作副本为 ApprovedAssetVersion；不删除工作副本审计引用，但旧候选内容本就不存在。

**错误**：摘要变化为 `ACTION_LOCAL/STALE_REVIEW`；缺权限为 `CASE_SCOPED/APPROVAL_DENIED`。重复相同 effect_key 返回已有决定。

### GOV-02 `governance.revoke_asset_version.v1`

授权管理员把批准版本标记为 `REVOKED`，记录理由、生效时间和受影响活动案件。新案件加载器立即排除；活动案件不换版本、不自动取消升级。

### GOV-03 `governance.read_raw_evidence.v1`

人工受审计读取。输入案件、Receipt、记录、字段、purpose 和授权票据；输出与 CTX-03 相同的脱敏数据形态，但 RBAC 独立于资产批准权限。下载或大批量导出不在首版接口。

### GOV-04 `governance.set_retention_hold.v1`

为案件、Receipt 或原始对象设置/解除 Hold，记录授权主体、理由和期限。解除不立即删除，只允许下一次 retention sweep 重新评估。

### GOV-05 `governance.delete_expired_raw_object.v1`

系统管理员/retention worker 接口。仅当无活动引用、无待审核、无相关资产晋升依赖且无 Hold 时执行：删除对象、销毁封装 DEK 材料，插入摘要墓碑。操作以 raw_object_id 幂等；部分失败保持 `DELETE_PENDING` 并重试，不伪造墓碑完成。

## 8. Tool 可达性测试

启动时和每次 model call 都枚举实际发送给模型的 Tool 名称，并与规范状态计算的集合精确比较：

| 模型/phase | 精确允许列表 |
|---|---|
| Main Agent | `start_alert_tracing`, `check_alert_tracing`, `list_alert_tracing`, `get_alert_tracing_report` |
| AlertTracing `ADAPTING` | `gateway.get_capability_schema`, `gateway.compare_capability_schema`, `gateway.get_asset_semantics`, `gateway.submit_adaptation_candidate` |
| AlertTracing `PLANNING` | `gateway.get_case_snapshot`, `gateway.read_evidence_subgraph`, `gateway.submit_investigation_intents`, `gateway.request_conclusion` |
| AlertTracing `QUERYING` | 空；不应启动模型，activation 必须 YIELD |
| AlertTracing `REVIEWING` | `gateway.read_raw_evidence_fragment`, `gateway.get_asset_semantics`, `gateway.submit_evidence_review` |
| AlertTracing `CONCLUDING` | `gateway.get_case_snapshot`, `gateway.read_evidence_subgraph`, `gateway.submit_conclusion_candidate` |
| AlertTracing `VERIFYING` | 空；Verifier 机械执行，只有 repair 结果回到 CONCLUDING |

测试必须失败于以下任何情况：Main Agent 出现 update/cancel/approval/raw/Gateway Tool；SubAgent 出现 Supervisor、`task`、filesystem、shell、execute、interpreter、memory、generic MCP、CTX、ORC、EXE 或 GOV Tool；Tool 描述泄露对象地址或内部凭据；模型参数中出现可自选 `case_id`、`activation_id`、`expected_state_version`、`commit_id`、deployment scope 或幂等键。

provider-backed 合同测试还必须失败于：Workbench/Supervisor 允许自由时间窗、实体或数据源范围；catalog/baseline/plan/query 参数出现预置轮次、查询模板、预期/排除 observation_ref、隐藏路径或 offline fallback；ProviderBaselineVersion 含评分材料引用；CaseEvent 含 raw payload/messages/reasoning；无真实模型调用的运行被标为能力指标有效。
