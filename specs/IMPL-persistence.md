---
title: 数据与持久化对象实现合同
artifact: IMPL-PACK
version: "0.4"
status: approved-for-tasking
date: 2026-08-13
parent: IMPL.md
---

# IMPL Persistence：规范状态、投影、原始对象与审计

本文定义首版物理对象边界。命名可在迁移中做机械调整，但主键、唯一约束、不可变性、事务和来源关系不得改变。v0.4 新增对象先由共享 Pydantic/JSON Schema 合同冻结；本次合同前置提交不新增迁移、Repository 或数据库业务逻辑。

## 1. 存储角色

| 存储 | 角色 | 故障后权威性 |
|---|---|---|
| PostgreSQL | 案件规范状态、树图版本、动作/尝试/回执索引、预算、资产、审批、Outbox、审计 | 唯一规范事实源 |
| Neo4j | 证据图多跳遍历和可视化投影 | 可完全重建，不拥有事实 |
| S3-compatible immutable object store | QueryAttempt 原始响应密文 | 原始内容权威载体，元数据/摘要在 PostgreSQL |
| External KMS/HSM | 部署范围 KEK、包裹/解包单对象 DEK | 密钥权威；不可用时失败关闭 |
| LangGraph Postgres checkpointer | Main/SubAgent thread 的 runtime 控制引用与可丢弃摘要 | 运行控制缓存，不是案件事实源 |

首版一套部署只服务一个逻辑租户。所有表使用 `deployment_id` 而非伪装完整多租户能力；未来多租户必须重开安全设计。

## 2. PostgreSQL Schema 分区

- `invst_core`：案件、轮次、树图和结论；
- `invst_agent`：Dispatch、Activation、Wakeup、SOPDecision 与自治策略；
- `invst_query`：Intent、编译、动作、尝试、回执和预算；
- `invst_asset`：能力快照、候选工作副本、批准资产和撤销；
- `invst_governance`：审核、决定、原始访问、Hold、删除墓碑；
- `invst_projection`：Neo4j Outbox 和 watermark；
- `invst_audit`：不可变关键审计；
- `invst_evaluation`：Provider baseline/alert 摘要、EvaluationRun、Validity 与 CaseEvent；
- `langgraph`：官方 Postgres checkpointer 自有表，应用代码不直接修改。

所有时间使用 `timestamptz`，所有业务 ID 使用 UUIDv7 或同等可排序 UUID，内容摘要使用 `sha256` 小写十六进制并有长度约束，枚举使用文本 + CHECK（避免 PostgreSQL enum 迁移锁定）。

## 3. 部署、连接与能力对象

### 3.1 `invst_core.deployment`

| 字段 | 约束 |
|---|---|
| `deployment_id` | PK |
| `logical_tenant_key` | UNIQUE；首版只有一个 active |
| `status` | `ACTIVE|SUSPENDED` |
| `kek_ref` | 仅 KMS alias/reference，不是密钥 |
| `created_at` | immutable |

### 3.2 `invst_asset.data_source_instance`

| 字段 | 约束 |
|---|---|
| `data_source_instance_id` | PK |
| `deployment_id` | FK deployment |
| `mcp_identity`, `mcp_version` | 非空 |
| `connection_profile_ref` | Secret manager opaque ref；Agent 永不读取 |
| `permission_fingerprint` | 非空 |
| `retention_bounds` | JSONB，有 Schema |
| `rate_limit_profile` | JSONB，有 Schema |
| `status` | `ACTIVE|DEGRADED|DISABLED` |

连接凭据不进入 PostgreSQL；只保存外部 secret reference。

### 3.3 `invst_asset.capability_snapshot`

| 字段 | 约束 |
|---|---|
| `capability_snapshot_id` | PK |
| `data_source_instance_id` | FK |
| `mcp_identity`, `mcp_version` | 非空 |
| `schema_fingerprint` | UNIQUE per instance |
| `permission_fingerprint` | 非空 |
| `tool_index_json` | JSONB，限制大小 |
| `captured_at`, `expires_at` | 非空 |
| `status` | `CURRENT|SUPERSEDED|INVALID` |

`capability_tool_schema` 以 `(snapshot_id, capability_ref)` 为 PK，保存规范 JSON Schema、描述、只读声明、Schema 子指纹与大小。快照不可原地改 Schema；漂移创建新快照。

### 3.4 Provider 与评测对象（v0.4 后续迁移合同）

- `invst_evaluation.provider_baseline_version`：以 `provider_baseline_ref` 唯一，保存 Provider/dataset/catalog/query contract 版本、catalog/capability/scope/content digest、只读状态和 provenance refs；运行时行不得含隐藏评分材料 locator。
- `invst_evaluation.provider_alert_descriptor`：以 `(provider_baseline_ref, alert_ref, alert_version)` 唯一，保存 descriptor digest、ExternalClaim、授权时间窗、初始实体、数据源/capability/field scope 与 coverage limits；不可变。
- `invst_evaluation.evaluation_run`：每次显式启动新建，`evaluation_run_id`、`task_id`、`case_id` 均唯一；固定模型、Prompt、策略、资产、能力、预算、采样和 configuration digest；同告警可拥有多个不同 case/run。
- `invst_evaluation.evaluation_validity`：与 run 一对一，保存 `PENDING|VALID|INVALID`、有效模型调用数、fallback/泄漏/配置一致性和指标资格；终态后不可覆盖，只能以新 revision 更正审计错误。
- `invst_evaluation.case_event`：`(case_id, sequence)` 与 `event_id` 唯一，保存 event kind、run/case、state/commit/phase/lifecycle、subject/related refs、状态码和 event digest；不含 arbitrary payload、raw content、messages 或 reasoning。

隐藏评分材料属于 Evaluation Plane 的独立部署配置与评分制品存储，不与上述运行表建立模型/Gateway/Provider 可遍历的 FK 或 locator 字段。

## 4. 资产对象

### 4.1 `invst_asset.candidate_working_copy`

这是唯一允许覆盖内容且不保留旧内容的业务对象。

| 字段 | 约束 |
|---|---|
| `candidate_id` | PK；每 deployment/data source 只允许一个 active |
| `deployment_id`, `data_source_instance_id` | FK；UNIQUE(active) |
| `capability_snapshot_id` | 当前候选依据 |
| `adapter_json`, `strategy_json`, `combination_json` | JSONB，分别过 Schema |
| `content_digest` | 非空；三个文档规范序列化摘要 |
| `updated_at`, `updated_by_invocation_id` | 覆盖更新 |
| `status` | `ACTIVE|PROMOTED|DISCARDED` |

更新语句必须带 `WHERE content_digest = expected_base_digest`。旧 JSON 不写审计正文；审计只记录旧摘要、新摘要、主体和时间。

### 4.2 `invst_asset.approved_asset_bundle_version`

| 字段 | 约束 |
|---|---|
| `asset_bundle_version_id` | PK |
| `deployment_id` | FK |
| `source_candidate_id`, `approved_candidate_digest` | 非空 |
| `adapter_json`, `strategy_json`, `combination_json` | 冻结 JSONB |
| `capability_compatibility_json` | 审批时能力依据 |
| `version` | deployment 内递增或语义版本；UNIQUE |
| `approved_by_decision_id` | FK immutable approval |
| `approved_at` | 非空 |
| `status` | `APPROVED|REVOKED` |

批准版本内容不得 UPDATE；撤销单独写 `asset_revocation`，并仅把索引状态投影为 REVOKED。

## 5. Agent 调度、激活与自治策略

### 5.1 `invst_agent.autonomy_policy_version`

| 字段 | 约束 |
|---|---|
| `autonomy_policy_version_id` | PK |
| `deployment_id`, `version` | UNIQUE；不可变 |
| `allowed_actions_by_phase` | JSONB + Schema；只能引用已注册语义动作 |
| `phase_contract_versions` | JSONB；四个 contract 精确版本 |
| `model_profile_ref`, `prompt_bundle_ref` | 非空 |
| `max_model_steps`, `max_tool_calls`, `max_tokens`, `max_wall_time_ms` | 全部正数、有限 |
| `human_gate_policy` | JSONB + Schema；不得关闭 DESIGN 强制 Gate |
| `content_digest` | UNIQUE |
| `status` | `ACTIVE|RETIRED`；退休不影响活动案件 |
| `created_at`, `approved_by` | 非空 |

该对象只能配置语义动作与激活资源，不能配置 ObservedFact 资格、第三方写能力、原始读取范围、审批绕过或 ConclusionVerifier 规则。

### 5.2 `invst_agent.agent_dispatch`

| 字段 | 约束 |
|---|---|
| `dispatch_id` | PK |
| `deployment_id`, `case_id` | FK；case 一对一 active dispatch |
| `task_id` | UNIQUE；Supervisor 对外稳定 ID |
| `main_thread_id` | 发起 Main Agent thread 引用，不作为授权依据 |
| `subagent_thread_id` | UNIQUE；AlertTracing runtime cursor |
| `subagent_graph_id` | 固定部署 graph/assistant ID |
| `start_effect_key` | UNIQUE；防重复启动 |
| `runtime_status` | `QUEUED|RUNNING|WAITING|TERMINAL|FAILED` |
| `created_at`, `last_wakeup_at`, `terminal_at` | 时间 |

`runtime_status` 只是调度投影；Main Agent 展示案件结果前必须联查 `case_record`，不得把 run 成功等同于案件成功。

### 5.3 `invst_agent.agent_activation`

| 字段 | 约束 |
|---|---|
| `activation_id` | PK |
| `dispatch_id`, `case_id`, `subagent_thread_id` | FK |
| `trigger_event_id` | FK WakeupEvent；手工首次可为空 |
| `input_state_version`, `output_state_version` | 输入非空；输出终态时非空 |
| `input_phase`, `output_phase` | 非空/条件非空 |
| `state` | `CREATED|LEASED|RUNNING|YIELDED|COMPLETED|FAILED|SUPERSEDED` |
| `lease_owner`, `lease_token`, `lease_expires_at` | RUNNING 时非空；token 不复用 |
| `budget_json`, `usage_json` | versioned Schema；有限非负 |
| `yield_reason` | `WAITING_EXTERNAL|WAITING_HUMAN|ACTIVATION_BUDGET|MODEL_STOPPED|STALE_STATE|LEASE_LOST|null` |
| `checkpoint_ref`, `working_summary_digest` | runtime 引用；不含正文 |
| `error_scope`, `error_code` | 条件字段 |
| `started_at`, `ended_at` | 时间 |

同一 case 只能存在一个 `state IN (LEASED,RUNNING)` 的 partial unique 约束。租约丢失后旧激活只能转 `SUPERSEDED`，不能恢复原 token。

### 5.4 `invst_agent.wakeup_event`

| 字段 | 约束 |
|---|---|
| `event_id` | PK |
| `case_id`, `dispatch_id` | FK |
| `kind` | `CASE_STARTED|ROUND_BARRIER|APPROVAL|RETRY|ACTIVATION_BUDGET|RECOVERY` |
| `source_ref`, `source_state_version` | 非空 |
| `dedupe_key` | UNIQUE，包含 case/kind/source/version |
| `state` | `PENDING|LEASED|CONSUMED|DEAD` |
| `attempts`, `max_attempts`, `lease_token`, `lease_expires_at` | 有界租约字段 |
| `created_at`, `consumed_at` | 时间 |

事件至少一次消费；同一 dedupe key 重复投递返回已有事件。消费只负责尝试创建激活，不直接推进案件业务状态。

### 5.5 `invst_agent.sop_decision`

| 字段 | 约束 |
|---|---|
| `sop_decision_id` | PK |
| `case_id`, `activation_id`, `tool_call_id` | FK/非空 |
| `input_state_version`, `input_phase` | 非空 |
| `semantic_action` | 必须存在于固定 AutonomyPolicy 与当时 allowed_actions |
| `payload_ref`, `payload_digest`, `rationale` | 正文分域保存；摘要非空 |
| `result` | `ACCEPTED|REJECTED|SUPERSEDED` |
| `output_state_version`, `effect_key`, `effect_refs` | ACCEPTED 时条件非空；effect_key UNIQUE |
| `error_scope`, `error_code` | REJECTED/SUPERSEDED 时条件字段 |
| `created_at` | immutable |

SOPDecision 是模型选择与确定性结果的不可变审计，不是独立状态机；删除它不能改变 Case 当前状态，但会损失解释与评测证据，因此单独保留。

## 6. 案件、轮次与版本提交

### 6.1 `invst_core.case_record`

| 字段 | 约束 |
|---|---|
| `case_id` | PK；与 runtime thread ID 分离 |
| `deployment_id` | FK |
| `evaluation_run_id` | provider-backed 时 UNIQUE/FK；每次显式运行不同 |
| `provider_baseline_ref`, `alert_external_ref`, `alert_descriptor_digest` | provider-backed 时非空；同告警允许多个 Case，不设告警级唯一约束 |
| `alert_source_instance_id` | 从 descriptor 的授权数据源解析；非空 |
| `asset_mode` | `APPROVED|CANDIDATE` |
| `asset_bundle_version_id` | APPROVED 时非空且终态前不可改 |
| `candidate_id` | CANDIDATE 时非空；只固定对象身份，不固定内容 |
| `initial_capability_snapshot_id` | 非空 |
| `autonomy_policy_version_id` | 非空；案件终态前不可改 |
| `allowed_time_start/end` | 非空 |
| `lifecycle_status` | `CREATED|RUNNING|WAITING_EXTERNAL|WAITING_HUMAN|TERMINAL` |
| `sop_phase` | `BOOTSTRAP|ADAPTING|PLANNING|QUERYING|REVIEWING|CONCLUDING|VERIFYING|TERMINAL` |
| `investigation_result` | 终态前 NULL；终态为 `SUCCEEDED|INCONCLUSIVE|BLOCKED` |
| `state_version` | bigint，从 0 单调 +1；所有 Gateway 写 CAS |
| `waiting_reason`, `waiting_ref` | WAITING 时条件必填 |
| `external_action_status` | `NOT_REQUIRED|PENDING|ESCALATED|REJECTED|UNKNOWN|FAILED` |
| `current_commit_id`, `current_commit_seq` | 当前规范版本；启动提交为 0 |
| `block_scope`, `terminal_reason_code` | 条件必填 |
| `created_at`, `terminal_at` | 时间 |

`investigation_result=SUCCEEDED` 不自动等于 `external_action_status=ESCALATED`。Case 不保存“模型认为的 phase”；只保存 Gateway 已应用的规范 phase。

### 6.2 `invst_core.case_commit`

| 字段 | 约束 |
|---|---|
| `commit_id` | PK |
| `case_id`, `commit_seq` | UNIQUE；每 case 严格 +1 |
| `parent_commit_id` | seq>0 必填且同 case |
| `round_id` | UNIQUE；bootstrap 可为空 |
| `tree_version`, `graph_version` | 与 commit_seq 同步递增，UNIQUE per case |
| `change_set_digest`, `action_set_digest` | 非空 |
| `effect_key` | UNIQUE |
| `committed_at` | immutable |

### 6.3 `invst_core.investigation_tree_version`

| 字段 | 约束 |
|---|---|
| `case_id`, `tree_version` | PK |
| `commit_id`, `commit_seq` | UNIQUE/FK |
| `tree_document` | 完整、规范化 JSONB 快照；有版本 Schema 与大小上限 |
| `document_digest` | 非空 |

首版使用完整树快照，换取简单的精确版本读取。树节点包含 gap/branch/hypothesis/excluded/failure 引用，不复制原始正文。

### 6.4 `invst_core.evidence_graph_version`

只保存版本元数据：`(case_id, graph_version)` PK、commit、父版本、节点/边/事实计数和 digest。

规范图内容使用 append-only revision：

- `evidence_entity`：稳定 `entity_id`、case、entity_type、canonical_key_digest、首次提交；
- `evidence_entity_revision`：`(entity_id, revision)`、commit_seq、display/attributes JSON、`active`；
- `evidence_relation`：稳定 `relation_id`、case、from/to、relation_type、首次提交；
- `evidence_relation_revision`：`(relation_id, revision)`、commit_seq、`active`、attributes；
- `relation_fact_support`：`(relation_id, observed_fact_id)` 唯一，记录支持来源；
- `observed_fact`：事实类型、event_time、normalized payload、admitted commit、Receipt、候选/批准来源、模型与 Prompt 调用引用；
- `observed_fact_binding`：`(fact_id, binding_index)`，字段名、Receipt、record selector、field path、raw value digest；
- `external_claim`：claim payload、来源绑定、首次提交；
- `hypothesis`：statement、support refs、suggested gap、首次提交；
- `human_evidence`：人工明确确认形成的独立事实记录，必须引用授权决定和来源。

精确 commit 读取选择 `commit_seq <= target_seq` 的每个 entity/relation 最新 revision，并要求 `active=true`；ObservedFact/Claim/Hypothesis 按首次提交过滤。所有变更还写不可变 `graph_change_event`，便于审计与重建。

### 6.5 `invst_core.round_record`

| 字段 | 约束 |
|---|---|
| `round_id` | PK |
| `case_id`, `round_no` | UNIQUE |
| `input_commit_id` | 非空 |
| `state` | `PLANNING|COMPILING|ACTIONS_PENDING|EVIDENCE_REVIEW|READY_TO_COMMIT|COMMITTED|ABORTED|BLOCKED` |
| `action_set_digest` | 动作集合冻结后非空 |
| `output_commit_id` | COMMITTED 时非空 |
| `error_scope`, `error_code` | 条件字段 |
| `started_at`, `ended_at` | 时间 |

## 7. Intent、Query 和原始回执

### 7.1 `invst_query.investigation_intent`

保存共享 `InvestigationIntent`、gap、父 Intent、收敛序号、模型调用引用、规范摘要与状态。Intent 不可变；修正创建新行。

唯一约束：`(case_id, round_id, client_ref, model_invocation_id)`。状态：`PROPOSED|COMPILED|REFINE_REQUIRED|UNCOMPILABLE|BUDGET_EXHAUSTED`。

### 7.2 `invst_query.intent_compile_record`

| 字段 | 约束 |
|---|---|
| `compile_id` | PK |
| `intent_id`, `attempt_index` | UNIQUE |
| `asset_version_or_candidate_digest` | 非空 |
| `capability_snapshot_id`, `budget_view_digest` | 非空 |
| `result_kind` | `COMPILED|REFINE` |
| `compilation_result_json` | 共享 `IntentCompilationResult`；COMPILED/REFINE 严格 one-of |
| `result_digest`, `effect_key` | UNIQUE |
| `created_at` | immutable |

### 7.3 `invst_query.query_action`

| 字段 | 约束 |
|---|---|
| `action_id` | PK |
| `case_id`, `round_id`, `intent_id`, `compile_id` | FK |
| `logical_idempotency_key` | UNIQUE |
| `frozen_provider_query_plan_json`, `plan_digest`, `schema_fingerprint` | 共享 `FrozenProviderQueryPlan`；冻结 |
| `reservation_id` | UNIQUE/FK |
| `state` | `RESERVED|READY|LEASED|SUCCEEDED|EMPTY|FAILED|BLOCKED|CANCELLED` |
| `canonical_receipt_id` | 首个有效成功；只允许 NULL -> value |
| `lease_owner`, `lease_token`, `lease_expires_at` | 租约字段 |
| `attempt_count`, `max_attempts` | CHECK |
| `error_scope`, `error_code` | 条件字段 |

`frozen_provider_query_plan_json`、plan digest、intent、compile 和预算预留创建后不得改。provider-backed plan 必须绑定 baseline/alert descriptor/authorized scope digest；递归禁止项校验未通过时不得写本表。

### 7.4 `invst_query.query_attempt`

| 字段 | 约束 |
|---|---|
| `attempt_id` | PK |
| `action_id`, `attempt_no` | UNIQUE |
| `lease_token` | 非空 |
| `state` | `CREATED|CALLING|RECEIPT_STORED|SUCCEEDED|FAILED|UNKNOWN|DUPLICATE_SUCCESS` |
| `provider_request_id` | 可空 |
| `call_started_at`, `call_finished_at` | 时间 |
| `actual_calls/rows/bytes/cost_units` | >=0 |
| `receipt_id` | 成功/空结果时非空 |
| `error_scope`, `error_code`, `provider_error_digest` | 不保存敏感正文 |

Attempt 状态单向，完成后内容不可覆盖。

### 7.5 `invst_query.raw_ingest_journal`

在调用前为 Attempt 创建，保存确定性内部对象键摘要、预期 deployment/case、状态 `PLANNED|OBJECT_STORED|RECEIPT_LINKED|CLEANUP_PENDING`。对象键本身只在执行服务可读列或加密列中，不进入通用查询接口。

### 7.6 `invst_query.raw_object_metadata`

| 字段 | 约束 |
|---|---|
| `raw_object_id` | PK；与 attempt 一对一 |
| `deployment_id`, `data_source_instance_id`, `case_id`, `attempt_id` | FK/隔离 |
| `internal_object_locator` | 执行/原始读取服务专用；列权限隔离 |
| `ciphertext_sha256`, `plaintext_sha256` | 非空 |
| `size_bytes`, `media_type`, `compression` | 非空 |
| `wrapped_dek`, `kek_ref`, `encryption_algorithm`, `nonce_metadata` | KMS/加密元数据 |
| `status` | `STORED|DELETE_PENDING|DELETED` |
| `stored_at`, `deleted_at` | 时间 |

### 7.7 `invst_query.receipt`

| 字段 | 约束 |
|---|---|
| `receipt_id` | PK |
| `attempt_id`, `raw_object_id` | UNIQUE/FK |
| `content_sha256` | 对应明文摘要 |
| `schema_fingerprint` | 非空 |
| `collection_scope_json` | 实体、时间、字段和限制 |
| `record_count`, `byte_count` | >=0 |
| `record_index_ref` | 内部索引引用 |
| `validation_status` | `VALID|INVALID` |
| `created_at` | immutable |

`receipt_record_index` 保存 opaque selector、字节范围/流位置、记录摘要和可安全枚举的字段路径摘要；不复制完整记录。

## 8. 预算账本

### 8.1 表

- `budget_account`：`scope_type=DEPLOYMENT|CASE|ROUND`、scope_id、resource=`CALLS|ROWS|BYTES|COST_UNITS|TOKENS|WALL_TIME_MS|ACTIONS`、limit、reserved、consumed、version；
- `budget_reservation`：action、resource 预留、状态 `ACTIVE|SETTLED|RELEASED|EXPIRED`；
- `budget_ledger_entry`：不可变 `RESERVE|CONSUME|RELEASE|ADJUST_BY_ADMIN`，有 actor、effect_key 和余额前后摘要；
- 模型调用消耗以 case/round Token ledger entry 记录，不与 QueryAttempt 混合。

### 8.2 不变量

```text
0 <= consumed
0 <= reserved
consumed + reserved <= configured limit
```

创建 Action 时按固定锁顺序 `DEPLOYMENT -> CASE -> ROUND` 锁账户，防止死锁。实际消耗可超过单个预估但不能无界：Worker 在调用前保证 hard maximum 仍有覆盖；provider 报告超额时全部计费并触发预算告警，后续不再创建动作。

## 9. 证据审阅、结论、审核与外部结果

### 9.1 `invst_core.evidence_review_batch`

保存 `review_batch_id`、case/round、固定 Receipt 集合及摘要、输入 commit、负责 activation、状态 `READY|IN_REVIEW|SUBMITTED|COMMITTED|FAILED`、模型调用引用、EvidenceReviewOutput 引用/摘要、输出 commit 和错误。`(round_id, receipt_set_digest)` 唯一；原始正文不进入该表。只有一个 batch 可为同轮 active，提交后不可覆盖。

### 9.2 `invst_core.conclusion_candidate` / `ConclusionAttempt`

保存 case-conclusion 输出、commit、策略版本、模型调用、负责 activation、候选摘要、修正序号和状态 `SUBMITTED|VERIFIED|REPAIRABLE|REPLAN|TERMINAL`；每次修正创建新行，不覆盖旧候选。

### 9.3 `invst_core.conclusion_proof`

保存逐 path 结果、失败码、规范来源查询摘要、策略版本、Verifier 版本和总资格；不可变。`SUCCESS_QUALIFIED` 至少一个 path proof VALID。

### 9.4 `invst_governance.review_session`

保存 case、proof、candidate id/digest、展示对象引用、review digest、状态 `OPEN|SUBMITTED|STALE|CANCELLED`。Checkpoint 只保存 review_session_id；审批到达后创建 WakeupEvent。

### 9.5 两个决定表

- `case_escalation_decision`：`APPROVE|REJECT|RETURN_FOR_EDIT`、case、proof、review digest、actor、reason、created_at、effect_key；
- `asset_promotion_decision`：`APPROVE|REJECT|RETURN_FOR_EDIT`、candidate digest、capability snapshot、actor、reason、created_at、effect_key。

两表不可变；可以在同一事务写入，但不存在“整体批准”单字段。

### 9.6 `invst_core.case_outcome_effect`

将规范调查终态与外部告警升级副作用分离：effect 类型仅 `ESCALATE_ALERT`，没有 CLOSE。字段含稳定 external idempotency key、状态 `PENDING|SENT|CONFIRMED|UNKNOWN|FAILED|REJECTED`、provider ref、attempt audit。未知结果不盲重试。

## 10. LangGraph Checkpoint State

Main Agent 使用自身 thread；AlertTracing activation wrapper 使用 `thread_id=subagent_thread_id`。内部 Deep Agent model/tool loop不配置 checkpointer，只在一个 activation node 内运行；因此 Checkpoint 只出现在激活输入/输出边界。

SubAgent wrapper state 只允许：

```json
{
  "case_id": "uuid",
  "evaluation_run_id": "uuid-or-null",
  "dispatch_id": "uuid",
  "subagent_thread_id": "uuid",
  "last_activation_id": "uuid-or-null",
  "last_wakeup_event_id": "uuid-or-null",
  "canonical_state_ref": {"state_version": 17, "phase": "PLANNING", "commit_id": "uuid"},
  "asset_version_ref": "string",
  "autonomy_policy_version_ref": "string",
  "waiting_ref": "opaque-id-or-null",
  "interrupt_ref": "review-session-id-or-null",
  "last_error": {"scope": "string", "code": "string", "ref": "string"},
  "working_summary": {
    "objective": "bounded string",
    "selected_frontier_refs": ["uuid"],
    "pending_semantic_action": "string-or-null",
    "canonical_refs": ["opaque-id"]
  }
}
```

Main Agent Checkpoint 只允许当前用户可见的 `task_id` 集合和最近 Supervisor Tool 引用；任务真实映射仍在 AgentDispatch。

禁止字段：内部 Deep Agent `messages`、model reasoning、完整 Tool 返回、完整 tree/graph、原始正文、Receipt 正文、审批内容、终态证明正文、对象 locator、密钥信息。`working_summary` 受 Schema、大小、引用存在性和敏感模式检查；过期或丢失时从 PostgreSQL 重建。

Evidence-review 原始片段通过进程内临时缓存和 `UntrackedValue`/model-request override 注入内部无 checkpointer loop；checkpointed wrapper 和 trace payload 只看到 handle/digest。激活结束、超时或崩溃后 handle 无效。

仅 `WAITING_HUMAN` 使用 wrapper 的 `human_wait` Interrupt；payload 只含 case/review/session/state version 引用。审批 Wakeup 使用 `Command(resume=decision_refs)` 恢复同一 thread，wrapper 随后从 PostgreSQL 重读状态并调度新 AgentActivation。查询等待不使用 Interrupt，也不占用 run。

`AsyncPostgresSaver` 使用独立数据库角色与 `langgraph` schema，首次部署调用 `setup()`；设置 `LANGGRAPH_STRICT_MSGPACK=true` 或显式 `allowed_msgpack_modules`，禁止 pickle fallback。Checkpoint history 按部署留存策略删除，不承担案件回放。

Activation node 重跑模式：

```text
load canonical case state and acquire activation lease
run an uncheckpointed bounded Deep Agent loop
for every Gateway write: compare state_version + lookup effect_key
if effect exists: return current canonical refs
else: execute one bounded transaction
sanitize working summary and checkpoint only wrapper refs
```

## 11. Neo4j 投影

### 11.1 投影模型

- `(:Entity {deployment_id, case_id, entity_id, type, canonical_key_digest, valid_from_seq, valid_to_seq})`
- `(:ObservedFact {case_id, fact_id, fact_type, event_time, receipt_id, admitted_commit_seq})`
- `(:ReceiptRef {case_id, receipt_id, content_sha256})`
- `(Entity)-[:OBSERVED_RELATION {relation_id, relation_type, valid_from_seq, valid_to_seq, support_fact_ids, first_commit_id}]->(Entity)`
- `(ObservedFact)-[:SUPPORTS]->(Entity|ObservedRelation representation)`
- `(ObservedFact)-[:SOURCED_FROM]->(ReceiptRef)`

所有唯一键包含 `case_id`，不得跨案件合并相同 IP、账号或主机。跨案件分析不在首版范围。

### 11.2 Outbox

`invst_projection.graph_projection_outbox`：outbox_id、case、commit_id/seq、payload ref/digest、state `PENDING|LEASED|PROJECTED|FAILED`、attempts、lease、error code。与 `case_commit` 同事务插入。

`projection_watermark`：case、最高连续 projected commit_seq、更新时间。只有 `watermark >= requested_seq` 且有效区间查询能构造请求版本时，Context Tool 才读取 Neo4j；否则回退 PostgreSQL。

投影写使用主键 MERGE 和 commit seq compare，重复 Outbox 不产生重复边。投影服务不回写规范事实。

## 12. 原始对象加密、留存与删除

### 12.1 对象路径与加密

内部对象定位形如 `deployment/case/attempt/raw` 的不可猜测派生值，但不暴露给 Agent。每个对象：

1. 生成随机 DEK；
2. 使用经安全团队批准的 AEAD 算法流式加密；
3. 以 deployment/case/attempt 和 Schema 摘要作为附加认证数据；
4. KMS 用 deployment KEK 封装 DEK；
5. PostgreSQL 保存 wrapped DEK 和 KEK ref，不保存明文密钥；
6. 明文只在执行或读取服务受限内存中存在。

密钥轮换通过重新封装 DEK，不重写证据明文；轮换操作审计。

### 12.2 留存对象

- `retention_policy`：deployment + data_class (`RAW|NORMALIZED|EVIDENCE|AUDIT`) 的天数、删除前置条件、版本；
- `retention_hold`：scope、对象、actor、reason、start/end、active；
- `raw_access_audit`：actor、purpose、case/receipt/selector/fields 摘要、result、时间；
- `raw_object_tombstone`：raw_object_id、plaintext/ciphertext digest、deleted_at、policy version、approval/effect ref，不含可恢复密钥。

原始对象至少保留到案件终态、相关人工审核完成、相关候选资产完成晋升或明确放弃，且无活动引用/Hold。具体天数只在部署配置中确定。

## 13. 关键事务

| TX | 原子内容 | 跨系统处理 |
|---|---|---|
| TX-01 Dispatch + Case bootstrap | provider-backed 时锁定 descriptor/baseline digest；新建 EvaluationRun、AgentDispatch、Case、固定资产/自治策略、初始树图、commit 0、初始 Claim、CASE_STARTED Wakeup、审计 | Supervisor/Checkpoint 失败靠 start_effect_key 恢复；重新评测使用新 key/run/case |
| TX-A1 Activation claim | Wakeup 租约、case 单写租约、AgentActivation、Dispatch runtime status | run 启动失败释放/过期后重领 |
| TX-A2 SOP action | state_version CAS、SOPDecision、领域动作、case phase/version、审计、必要 Wakeup/Outbox | 外部网络调用不得放入本事务 |
| TX-A3 Activation finish | Activation 终态、租约释放、Dispatch 投影、净化摘要 digest | wrapper Checkpoint 失败不回滚业务状态 |
| TX-02 Candidate CAS | 当前摘要校验、候选覆盖、新摘要审计 | 无旧内容保存 |
| TX-03 Action create | 预算锁/预留、Action、ledger、round action set | 无外部调用 |
| TX-04 Claim attempt | Action 租约、Attempt、raw ingest journal | 后续外部调用至少一次 |
| TX-05 Receipt link | Raw metadata、Receipt、record index、Attempt link | 对象先 conditional put；journal 恢复孤儿 |
| TX-06 Attempt settle | 实际预算、释放、Attempt、Action canonical CAS | provider 调用已发生，不回滚成本 |
| TX-07 Round commit | 树图版本、facts/relations、case commit、round/case、Outbox、审计 | Neo4j 异步 |
| TX-08 Review submit | review digest、两个决定、可选批准资产冻结 | 外部升级另建 outcome effect |
| TX-09 Terminal enact | 案件调查终态、outcome effect、报告引用 | 外部升级 worker 幂等执行 |
| TX-10 Delete | 删除资格锁、DELETE_PENDING、完成墓碑状态 | 对象/KMS 非原子，状态机补偿 |

## 14. 索引与并发

至少创建：

- `agent_dispatch(task_id)`、`agent_dispatch(subagent_thread_id)` unique；
- `evaluation_run(task_id)`、`evaluation_run(case_id)` unique；`evaluation_run(provider_baseline_ref, alert_ref, created_at)` 非唯一检索；
- `provider_alert_descriptor(provider_baseline_ref, alert_ref, alert_version)` unique；
- `case_event(case_id, sequence)`、`case_event(event_id)` unique；
- `agent_activation(case_id) WHERE state IN ('LEASED','RUNNING')` partial unique；
- `agent_activation(case_id, started_at)`；
- `wakeup_event(dedupe_key)` unique 与 `(state, lease_expires_at)` partial index；
- `sop_decision(effect_key)` unique、`sop_decision(case_id, input_state_version)`；
- `query_action(state, lease_expires_at)` partial index；
- `query_attempt(action_id, attempt_no)` unique；
- `query_attempt(state, call_started_at)`；
- `round_record(case_id, round_no)` unique；
- `case_commit(case_id, commit_seq)` unique；
- `observed_fact(case_id, event_time, fact_type)`；
- `observed_fact_binding(receipt_id, record_selector)`；
- `evidence_relation(case_id, from_entity_id, to_entity_id, relation_type)`；
- `budget_account(scope_type, scope_id, resource)` unique；
- `graph_projection_outbox(state, lease_expires_at)` partial；
- `review_session(status, created_at)`；
- `raw_object_metadata(status, stored_at)`；
- 所有 `effect_key` unique。

每个 case 的 Gateway 写入以 `state_version` CAS 串行化，规范 commit 仍严格串行；不同 case 可并行。Agent activation 与查询动作分别使用独立租约和 SKIP LOCKED，不持有数据库事务穿越模型或 MCP 网络调用。

## 15. 不变量校验作业

周期性只读检查：

1. Case current commit 指向存在且版本一致的 tree/graph；
2. 每个成功 Action 只有一个 canonical Receipt；
3. 每个 ObservedFact 的所有 bindings 可达有效 Receipt/record index；
4. Relation support 至少一个 ObservedFact，不能指向 Claim/Hypothesis；
5. Budget ledger 汇总等于 account reserved/consumed；
6. Outbox commit 均存在，watermark 不越过缺口；
7. 已删除原始对象不存在 active binding/hold；
8. Approved asset 内容摘要与批准决定摘要一致；
9. 候选审核 session digest 与提交决定一致；
10. Checkpoint 引用的 case/round/action/review 对象存在。
11. 每个 active AgentActivation 都有未过期唯一 case 写租约，输入版本不大于当前 case state version；
12. Wakeup dedupe key 唯一，CONSUMED 事件最多关联一个非 SUPERSEDED 激活；
13. 每个 ACCEPTED SOPDecision 的 output state version 与对应业务 effect 存在且连续；
14. AgentWorkingSummary 不含 raw handle 正文、对象 locator、密钥、凭据或不存在的规范引用；
15. Case 固定的 AutonomyPolicy 与 Prompt/phase contract 版本存在且未在活动案件中被替换。
16. Provider-backed Case 的 baseline/alert/descriptor digest 与其 EvaluationRun、bootstrap Claim 和授权范围一致。
17. FrozenProviderQueryPlan 的 intent/baseline/alert/scope digest 与 QueryAction 所属 Case 一致，且 JSON 不含 v0.4 禁止键。
18. `EvaluationValidity=VALID` 时存在至少一个有效 provider-backed model invocation，且没有 fallback、配置漂移或隐藏真值泄漏事件。
19. CaseEvent sequence 连续、引用对象属于同一 run/case，event JSON 不含 raw payload、messages 或 reasoning。

检查发现 1、3、4、5、8、11、13、15、16 或 17 时创建 `SYSTEM_CONSISTENCY` 事件并停止受影响案件自动推进；不得自动改写规范事实。第 14 项失败时清空工作摘要并记录安全事件，因为摘要不是规范事实。第 18 或 19 项失败时把 EvaluationRun 标为无效并停止能力指标/增量 UI 投影，不反向改写 Case 事实。
