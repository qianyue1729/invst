---
title: 通用第三方告警溯源实现合同
artifact: IMPL
version: "0.3"
status: approved-for-tasking
date: 2026-08-10
spec: SPEC.md v0.3
design: DESIGN.md v0.3
decision_baseline: D-001..D-058 + I-001..I-007 effective revisions
supersedes: specs/mvp-single-source-loop/IMPL-GUIDE.md
---

# IMPL：通用第三方告警溯源

本文把 [SPEC.md](SPEC.md) v0.3 与 [DESIGN.md](DESIGN.md) v0.3 转成可直接拆任务的实现合同。规范性子包：

- [IMPL-instructions.md](IMPL-instructions.md)：Core Policy、Alert Tracing SOP、phase contracts 与运行时装配；
- [IMPL-skills.md](IMPL-skills.md)：四个 phase Skill 的输入、输出、权限、路由与评测；
- [IMPL-tools.md](IMPL-tools.md)：Supervisor、state-aware Gateway 与四个后端 Plane 合同；
- [IMPL-persistence.md](IMPL-persistence.md)：AgentDispatch/Activation/Wakeup、规范业务对象、事务、投影、加密与留存；
- [TASKS.md](TASKS.md)：按纵向切片交付的实现任务。

本文和子包共同取代旧 `mvp-single-source-loop/IMPL-GUIDE*.md`；旧文件只作为历史材料，不是当前实现依据。

## Implementation Baseline / 实现基线

### 固定技术基线

| 领域 | 首版基线 | 锁定方式 |
|---|---|---|
| 语言 | Python 3.13 | `.python-version` + CI |
| 包管理 | `uv` | `pyproject.toml` + `uv.lock` |
| Agent harness | [`deepagents==0.7.5`](https://pypi.org/project/deepagents/0.7.5/) | 直接依赖精确版本 |
| Graph runtime | [`langgraph==1.2.9`](https://pypi.org/project/langgraph/1.2.9/) | 直接依赖精确版本 |
| Checkpointer | [`langgraph-checkpoint-postgres==3.1.2`](https://pypi.org/project/langgraph-checkpoint-postgres/3.1.2/) | 直接依赖精确版本 |
| 结构化合同 | Pydantic v2 | 锁文件精确版本，公共 Schema 版本化 |
| 规范数据库 | [PostgreSQL 18.x](https://www.postgresql.org/docs/18/) | 部署镜像 digest 固定 |
| 图投影 | [Neo4j 5.26 LTS](https://neo4j.com/docs/reference/docs-archive/) 或兼容受支持 LTS | 部署镜像 digest 固定 |
| 原始对象 | S3-compatible、版本化、拒绝覆盖 | provider adapter + IAM/Policy 测试 |
| 密钥 | External KMS/HSM | `KmsEnvelopeProvider` 接口 |
| 观测 | OpenTelemetry API/SDK | trace/metric/log exporter 可替换 |
| 测试 | pytest + property/contract/integration tests | CI Gate |

上述 Python 包版本在 2026-08-10 根据官方 PyPI 稳定发布锁定；任何升级作为独立依赖任务，必须跑 Tool 可达性、结构化输出、Checkpoint 恢复和 Prompt 回归测试。

Deep Agents 官方异步 SubAgent 使用独立 thread/run，并在同部署时支持 ASGI transport；默认中间件同时提供 start/check/update/cancel/list。本项目只在 `adapters.deepagents` 内使用其 Agent Protocol/SDK 能力，由 Supervisor Facade 缩窄为设计允许的四个接口。`langgraph-checkpoint-postgres` 使用 `AsyncPostgresSaver`，初始化调用 `setup()`，并启用严格 msgpack 模块白名单。

### 仓库现状

当前仓库只有规格与说明，没有依赖清单、源码或迁移。实现必须从清晰包边界开始，不能把旧 MVP 文档当作已存在代码。首个任务先建立项目骨架、锁文件、Schema 生成和本地依赖编排。

### 人与 AI 的职责

| 事项 | AI/实现 Agent 可做 | 人必须确认 |
|---|---|---|
| 代码、迁移、测试、模拟 MCP | 生成和验证 | 合并/发布策略 |
| Prompt 草案与 eval fixtures | 实现既定合同 | 模型与成本上线阈值 |
| 默认预算建议 | 提供安全有限值 | 生产配额与第三方成本 |
| KMS、对象存储、连接配置 | 实现 provider 接口 | 真实凭据、IAM、密钥与留存 |
| 案件/资产审核 UI | 实现双决定流程 | 审核角色授权 |
| 首个真实平台接入 | 实现候选模式 | 授权连接和资产晋升 |

## Implementation Decisions / 实现决策

### IMP-D-001：业务模块化单体 + 进程内 Worker

首版部署一个 Python 服务进程，可运行 API/LangGraph orchestrator、数据库动作轮询 Worker、Neo4j projector 和 retention worker；模块边界独立，生产可按同一镜像不同进程角色拆开。所有跨角色协调通过 PostgreSQL 持久对象，不通过进程内队列保存事实。

### IMP-D-002：一个有状态 Deep Agent + 状态感知中间件

AlertTracing 使用一个 Deep Agent compiled graph，而不是四个 Agent 或四个案件流程节点。`StateConstraintMiddleware` 在每次模型调用前从 Gateway 获取规范 phase/version/allowed_actions；`PhaseContractMiddleware` 组合 Core Policy、Alert Tracing SOP、当前 phase contract 与 Runtime Envelope；`ActivationBudgetMiddleware` 限制步骤、Token、Tool 和墙钟；`AuditMiddleware` 记录模型与 Tool 轨迹。预注册 Gateway Tool 在每次模型调用时按合法动作动态过滤，Tool 执行前再做服务端状态校验。

Deep Agents 默认 general-purpose subagent、filesystem、shell、interpreter、skills discovery、memory store 和 generic MCP 必须显式关闭；启动时枚举实际 Tool 并 fail closed。四个语义 Skill 是 phase contracts，不使用模型自行发现文件 Skill。

### IMP-D-003：异步 Supervisor Facade + 有界 AgentActivation

Main Agent 不直接挂载 Deep Agents 默认 `AsyncSubAgentMiddleware`，因为其 Tool 面还包含设计禁止的 update/cancel。`SupervisorFacade` 在同部署 ASGI Agent Protocol 上只暴露 start/check/list/report，并把 `task_id`、`case_id`、`subagent_thread_id` 映射写入 PostgreSQL。

每次 AgentActivation 是一个有步骤、Token、Tool 和墙钟预算的 Deep Agent run。Agent Protocol 注册的是带 `AsyncPostgresSaver` 的薄 activation wrapper；wrapper 的 `activate` node 内运行不带 checkpointer 的 Deep Agent model/tool loop，只在激活边界保存 runtime 控制引用和净化摘要。查询等待结束当前 run，由 Wakeup 创建同 thread 新 run；人工等待进入 wrapper 的最小 `human_wait` Interrupt node，payload 只有 review/session 引用，审批事件用 `Command(resume=...)` 恢复后再创建下一激活。激活中崩溃会整次重跑，但业务正确性只依赖 PostgreSQL 规范状态和稳定幂等效果。

### IMP-D-004：合同优先的结构化边界

所有 Agent 输出、Tool 请求/响应、持久 JSONB 和配置由 Pydantic/JSON Schema 定义，并在 `contracts/` 中拥有独立 `contract_version`。跨模块只传合同对象或 ID，不传自由字典。Schema 变更遵守向后兼容测试；证据层级或权限语义变化必须重开 DESIGN。

### IMP-D-005：PostgreSQL 单事务事实提交 + Outbox

树版本、图版本、事实、关系、case commit、round 状态和 Neo4j Outbox 在单 PostgreSQL 事务提交。Neo4j、外部告警升级、对象删除均用 Outbox/状态机处理，不尝试 PostgreSQL 两阶段提交；PostgreSQL 是唯一可恢复事实源。

### IMP-D-006：数据库租约 Worker 与至少一次 Attempt

Worker 不持有数据库事务跨越网络调用。它先租约领取、创建 Attempt，再调用只读 MCP，保存原始对象和 Receipt，最后结算。租约过期可创建新 Attempt；Action 的 `canonical_receipt_id` 用 CAS 选择首个有效成功。

### IMP-D-007：模型规范化直接准入，但绑定验证确定性

不实现规则引擎、Python sandbox 或语义候选中间层。`evidence-review` 输出绑定字段摘要；Host 验证真实字段可达、摘要、范围、时间、类型和关系白名单，通过即写 ObservedFact。模型与 Prompt 版本随事实记录，明确它不能保证确定性重放。

### IMP-D-008：Intent 编译是独立 MCP

`intent-to-query` 只由编排节点调用。输入固定 Intent、资产、Schema、连接和预算快照，输出冻结 QueryPlan 或收敛反馈。模型只能根据反馈产生更窄 Intent，不能直接调用编译器或查询 Tool。

### IMP-D-009：调查成功与外部动作分离

案件保存 `lifecycle_status/sop_phase/investigation_result` 与 `external_action_status` 两组正交事实。批准资产模式下 proof 可自动创建 `ESCALATE_ALERT` effect；候选模式需要 CaseEscalationDecision。接口中不存在 `CLOSE_ALERT`。

### IMP-D-010：单租户显式建模

所有业务对象带 `deployment_id`，但首版启动校验只允许一个 active logical tenant。不实现虚假的跨租户共享。KMS KEK、预算和批准资产均部署范围；对象再按数据源实例和 case 隔离。

### IMP-D-011：Host 注入版本与幂等元数据

模型只填写语义 Tool payload。Gateway wrapper 从当前激活注入 actor、case、activation、canonical phase、`expected_state_version`、deadline 和 Tool call ID，并计算稳定业务幂等键。每个 Gateway 响应都返回新 `state_version`、phase、`allowed_actions`、typed result 和 `activation_directive=CONTINUE|YIELD|TERMINAL|SUPERSEDED`。模型没有通用 `set_phase` Tool。

### IMP-D-012：自治策略作为案件固定资产

`AutonomyPolicyVersion` 与模型、Prompt bundle、phase contracts 和激活上限一起版本化；案件启动时固定。扩大模型动作范围必须创建新版本并跑语义、安全、恢复与成本评测，旧活动案件不热切换。事实资格、只读、审批和终态证明不属于该策略可配置项。

### IMP-D-013：原始片段使用非持久模型注入

`gateway.read_raw_evidence_fragment` 不把正文放入 ToolMessage。ToolMessage 只返回临时 handle 和摘要；进程内有界缓存把正文通过 LangGraph `UntrackedValue`/model request override 注入下一次 evidence-review 模型调用。该正文不进入 Checkpoint、trace、audit payload 或 AgentWorkingSummary；崩溃后重新走授权读取。这样无需牺牲 SubAgent thread 持久化，也不会把不可信原始内容带入后续 phase。

## Components and Ownership / 组件与所有权

```mermaid
flowchart TB
  MAIN[Main Deep Agent]
  SUP[Supervisor Facade]
  AGENT[AlertTracing Deep Agent]
  GW[State-aware Gateway]
  API[Case & Governance API]
  COMP[intent-to-query MCP client]
  WORKER[Query Worker]
  ADMIT[Evidence Admission]
  VERIFY[Conclusion Verifier]
  PG[(PostgreSQL)]
  OBJ[(Object Store)]
  KMS[KMS/HSM]
  PROJ[Neo4j Projector]
  N4J[(Neo4j)]
  EXT[Third-party read-only MCP]
  ALERT[Alert escalation adapter]

  MAIN --> SUP
  SUP --> AGENT
  AGENT --> GW
  GW --> COMP
  GW --> ADMIT
  GW --> VERIFY
  GW --> PG
  API --> PG
  WORKER --> PG
  WORKER --> EXT
  WORKER --> OBJ
  OBJ --> KMS
  PG --> PROJ
  PROJ --> N4J
  GW --> ALERT
```

| 模块 | 代码所有权 | 主要依赖 |
|---|---|---|
| `app.supervisor` | Main Agent 的 start/check/list/report Facade 与 Agent Protocol 适配 | deepagents adapter, dispatch service |
| `app.alert_tracing_agent` | Deep Agent graph、中间件、有界激活和 Tool 可达性自检 | prompts, gateway tools, checkpointer |
| `app.activation_scheduler` | Dispatch、Wakeup、单写租约和同 thread 恢复 | PostgreSQL, agent runtime |
| `domain.case` | Case/SOP/Round 状态机、allowed-action policy、硬停止和终态规则 | 无基础设施依赖 |
| `domain.evidence` | 三层证据、绑定、change set、proof 规则 | contracts |
| `domain.query` | Intent、计划、Action/Attempt 状态和收敛比较 | contracts |
| `application.gateway` | 规范状态读取、动态能力投影、版本/权限/幂等校验与响应信封 | domain, orchestration services |
| `application.orchestration` | 编译、预算、准入、提交、验链、终态 use case | repositories, ports |
| `worker.query` | 租约、MCP 调用、原始保存、Attempt 结算 | query repo, MCP, object/KMS |
| `worker.projection` | Outbox -> Neo4j | Postgres, Neo4j |
| `worker.retention` | Hold/留存/删除状态机 | Postgres, object/KMS |
| `adapters.postgres` | 规范 repositories 与事务 | psycopg |
| `adapters.neo4j` | 投影与 exact-commit read | neo4j driver |
| `adapters.object_store` | conditional immutable object API | provider SDK |
| `adapters.kms` | envelope key API | provider SDK |
| `adapters.mcp` | compiler 与第三方只读 MCP client | MCP transport |
| `adapters.alerting` | 仅升级动作 | external provider |
| `api` | Case、review、governance、health | application services |

## Control Flow and Contracts / 控制流与合同

### Agent-owned 激活循环

```text
Main Agent start_alert_tracing
-> SupervisorFacade idempotent dispatch
-> ActivationScheduler acquires case write lease
-> build ActivationContext from PostgreSQL canonical state
-> Deep Agent model/tool loop
   -> middleware injects phase contract + allowed Gateway Tools
   -> Agent chooses semantic action
   -> Gateway validates and atomically applies/dispatches
   -> response refreshes phase/version/allowed_actions
   -> repeat while directive=CONTINUE and activation budget remains
-> YIELD on external/human wait, TERMINAL, SUPERSEDED or activation budget
-> persist runtime refs/checkpoint
-> WakeupEvent starts next activation on the same subagent_thread_id
```

每个 Gateway 写动作实现：

```python
effect_key = stable_effect_key(case_id, sop_action, canonical_input_refs)
existing = repository.find_effect(effect_key)
if existing:
    return existing.refs
assert expected_state_version == case.state_version
result = service.execute_one_transaction(..., effect_key=effect_key)
return result.refs
```

### QueryAction 生命周期

1. ORC-01 编译 Intent；
2. ORC-03 预算预留与 Action 创建同事务；
3. EXE-01 租约领取并创建 Attempt；
4. EXE-02 真实只读调用；
5. EXE-03 原始密文与 Receipt；
6. EXE-04 预算结算与 canonical Receipt CAS；
7. ORC-04 屏障全部终态；
8. evidence-review 只处理新的 canonical Receipt；
9. ORC-05 生成 change set；
10. ORC-06 原子提交。

### 单次 AgentActivation 生命周期

```text
claim activation lease + record input state_version
load pinned autonomy/prompt/model bundle
build ActivationContext and non-authoritative working summary
before each model call: refresh canonical phase + dynamic Gateway Tool projection
for each tool call: inject activation/version/idempotency metadata + validate server-side
record model/tool usage and budget debit
apply activation directive
persist only control refs + sanitized working summary
release lease and wait for durable wakeup when required
```

具体合同不在本文件重复，以三个实现包为唯一来源：

- Prompt：[IMPL-instructions.md](IMPL-instructions.md)
- Skill：[IMPL-skills.md](IMPL-skills.md)
- Tool：[IMPL-tools.md](IMPL-tools.md)

## Data and Persistence / 数据与持久化

完整字段、状态、索引与事务见 [IMPL-persistence.md](IMPL-persistence.md)。实现必须遵守以下顶层不变量：

1. `case_commit` 线性递增，同一 commit 同时标识 tree 与 graph 版本。
2. PostgreSQL 是规范图；Neo4j 只在能构造请求 commit 的精确视图时使用，否则回退 PostgreSQL。
3. QueryAction 计划不可变；每次真实调用新建 QueryAttempt 和 Receipt。
4. 每个 ObservedFact 至少一个可验证 raw binding；每条正式关系至少一个 ObservedFact support。
5. 原始对象以 Attempt 为粒度不可变、信封加密；对象地址和密钥列通过数据库角色隔离。
6. 批准资产不可变；候选工作副本是唯一覆盖例外，CAS 只保留摘要变更审计。
7. AgentDispatch 稳定映射 task/case/subagent thread；同一案件同时最多一个 AgentActivation 写租约。
8. SOP phase、state_version 与 allowed-action 机械条件属于 PostgreSQL；Checkpoint 仅保存控制引用和可丢弃摘要。
9. WakeupEvent 至少一次消费但按 event/state version 去重；重复恢复不得产生重复业务效果。
10. 预算 ledger 不可变，account 是账本汇总；动作创建时原子预留。

### 数据库角色

| Role | 权限 |
|---|---|
| `invst_api` | case/review 受控 stored procedure 或 repository 权限；无 raw locator/key 列 |
| `invst_supervisor` | AgentDispatch、规范任务状态和正式报告只读/启动入口；无内部证据 |
| `invst_gateway` | 规范状态机与编排 use case；无对象/KMS 凭据 |
| `invst_query_worker` | Action/Attempt/Receipt、raw metadata 专用；无审批 |
| `invst_raw_reader` | 仅 RawEvidenceService 使用；可读 locator/wrapped DEK；全审计 |
| `invst_projector` | 只读规范 graph/outbox，更新投影状态 |
| `invst_retention` | retention/hold/tombstone 和 raw delete 状态 |
| `langgraph_checkpoint` | 仅 `langgraph` schema |

## Security and Reliability / 安全与可靠性

### 权限控制

- Main Agent 只持有 Supervisor Facade Tool；AlertTracing SubAgent 只持有当前 phase 的 Gateway Tool 投影。模型进程不持有第三方 MCP、数据库、对象存储、KMS 或告警系统凭据。
- Worker 连接只允许 capability registry 标记并在调用时再次证明的只读 Tool。
- Governance API 使用组织身份认证、RBAC 和 deployment scope；资产审批权、案件审批权、原始读取权、撤销权和 Hold 权分别授权。
- Tool allowlist 在每次 model call 动态生成，并在 Tool 执行前再次按 canonical state 精确比较；不做前缀匹配或仅靠 Prompt 授权。

### Prompt 注入边界

原始内容用 JSON string escaping 封装并标记 `UNTRUSTED_EXTERNAL_DATA`。这不是唯一防线：模型不可达外部执行/写/审批 Tool；所有输出经结构与来源校验；终态经 Verifier 与权限 Gate。

### 可靠性

- 外部只读查询：至少一次；Attempt immutable；全部真实消耗计费。
- PostgreSQL 事务：短事务，不跨网络；SERIALIZABLE 或显式行锁保护 commit 与预算。
- 对象+数据库：确定对象键、conditional put、raw ingest journal 和恢复 sweeper。
- Neo4j：Outbox 幂等投影；失败不阻塞规范事实；读侧 fallback。
- Checkpoint：业务 effect key 解决提交成功/Checkpoint 失败窗口。
- Agent activation：单写租约、乐观版本和 Wakeup 去重覆盖重复事件与并发恢复；租约不跨模型调用外的长期等待。
- Checkpoint 反序列化启用严格 msgpack 或显式模块 allowlist；禁止 pickle fallback 和任意对象状态。
- 外部升级：稳定 idempotency key；provider 结果未知时转人工，不盲重试。

### 错误分类

代码中使用 sealed enum：`ATTEMPT_LOCAL`、`ACTION_LOCAL`、`CAPABILITY_SCOPED`、`CASE_SCOPED`、`SYSTEM_CONSISTENCY`。禁止用异常类名或自由文本直接决定路由。所有边界异常先映射为 `DomainFailure`。

## Configuration and Dependencies / 配置与依赖

### 配置原则

- 使用一个版本化 `Settings.v1`，启动时全量校验；没有“无限”或负数语义。
- Secret 只通过 secret manager/environment reference 注入，不写配置文件、日志或 Checkpoint。
- 生产配置必须显式给出模型 ID、预算、留存、KMS/object provider 和外部升级 adapter；开发默认值不能静默进入生产。

### 首版有限默认值

| 配置 | 开发默认 | 说明 |
|---|---:|---|
| `case.max_rounds` | 8 | 硬停止 |
| `case.max_query_actions` | 40 | 全案总数 |
| `round.max_actions` | 5 | 同轮并发上限 |
| `intent.max_refinements` | 3 | 必须单调收敛 |
| `conclusion.max_repairs` | 2 | 只重选既有事实 |
| `query.max_attempts` | 3 | 每次真实调用计费 |
| `query.timeout_seconds` | 30 | provider 可更小，不可无限 |
| `worker.lease_seconds` | 60 | heartbeat 只能延长当前 token |
| `context.graph.max_hops` | 3 | Host 取请求与上限最小值 |
| `context.raw.max_records_per_call` | 20 | 记录预算 |
| `context.raw.max_bytes_per_call` | 262144 | 256 KiB |
| `projection.neo4j_probe_ms` | 1000 | 超时即 fallback |
| `model.schema_repair_attempts` | 1 | 加上首次调用共两次 |
| `agent.activation.max_model_steps` | 12 | 单次激活上限，不是全案上限 |
| `agent.activation.max_tool_calls` | 16 | Gateway Tool 总数上限 |
| `agent.activation.timeout_seconds` | 120 | 到期安全让出，不跨外部等待 |
| `agent.activation.lease_seconds` | 180 | 激活 heartbeat 续租；丢失即 SUPERSEDED |
| `agent.wakeup.max_attempts` | 5 | 事件恢复重试，按 event_id 去重 |

Token、行数、字节、成本、总时长和留存天数没有可跨部署通用的安全数值，生产必须配置。配置 Schema 要求它们为正且具有平台能力允许的上界。

### 直接依赖策略

`pyproject.toml` 只放直接需要的包；数据库、Neo4j、对象/KMS、MCP、OpenTelemetry 与测试依赖分别进入 optional groups。T-001 运行 resolver 后提交 `uv.lock`，CI 使用 frozen lock。不得引入 Celery、Kafka、规则引擎、代码沙箱或第二个 Agent 框架。

## Observability / 可观测

### Trace

根关联键为 case；独立 trace 覆盖 Supervisor task、AgentActivation、model call、Gateway Tool、Intent compile、Action、Attempt、object/KMS、round commit、projection、Verifier、review 和 external outcome。`task_id/subagent_thread_id/activation_id/case_id` 与持久 trace context 关联跨 run、Wakeup 和异步 Worker。

### Metrics

- `case_terminal_total{status,asset_mode}`
- `case_duration_seconds{asset_mode}`
- `round_actions{state}` / `round_barrier_seconds`
- `intent_compile_total{result,code}` / `intent_refinement_count`
- `query_attempt_total{result,scope}` / `query_cost_units_total`
- `budget_reservation_fail_total{resource}`
- `agent_activation_total{phase,result,yield_reason}` / `agent_activation_duration_seconds`
- `sop_decision_total{phase,action,result}` / `agent_tool_call_total{tool,result}`
- `agent_wakeup_total{source,result}` / `agent_lease_conflict_total`
- `phase_model_tokens_total{phase}` / `working_summary_rebuild_total`
- `evidence_candidate_total{result,fact_type}`
- `conclusion_path_total{verdict}` / `conclusion_repair_count`
- `neo4j_projection_lag_commits` / `graph_fallback_total`
- `review_wait_seconds` / `stale_review_total`
- `raw_read_total{result,purpose}` / `kms_error_total`

维度不得包含 raw value、对象 locator、完整 entity value 或无界 provider error。

### Audit

业务审计追加到 `invst_audit`，安全审计发送到外部只追加日志后端。审计 failure 不得被静默忽略：对原始读取、审批、资产撤销、终态和删除，审计不可写即拒绝业务操作。

## Testing and Verification / 测试与验证

### 测试层级

1. **Contract**：所有 Pydantic/JSON Schema、Supervisor/Gateway Tool 投影、错误 enum 和 backwards compatibility。
2. **Domain unit**：分层状态机、allowed-actions、单调收敛、预算算术、证据绑定、路径 proof、effect key。
3. **Repository integration**：真实 PostgreSQL 事务、锁、SKIP LOCKED、唯一约束、重放。
4. **Adapter integration**：模拟 MCP、S3/KMS、Neo4j、告警升级；不依赖真实凭据。
5. **Prompt eval**：`SK-E01..SK-E10`，固定原始 fixtures 和 adversarial data。
6. **Fault injection**：网络超时、结果未知、对象已存/DB 未写、commit 前崩溃、commit 后 checkpoint 前崩溃、重复 Wakeup、并发激活、租约丢失、Neo4j 丢失、KMS 不可用。
7. **E2E**：AC-01..AC-15。

### 必过 Gate

| Gate | 条件 |
|---|---|
| G-01 Tool reachability | Main Agent 仅四个 Supervisor Tool；SubAgent 每次 model call 的 Gateway Tool 与 phase/allowed_actions 精确一致，无 update/cancel/task/filesystem/shell/generic MCP |
| G-02 Read-only | 写能力、只读不可证明能力和越权参数均不能创建 Action |
| G-03 Provenance | 每个 admitted fact 字段摘要与 raw record 一致；伪造/越界拒绝 |
| G-04 At-least-once | 重复 Attempt 只产生一个 canonical Receipt 和一份规范事实 |
| G-05 Atomic commit | 故障注入不出现半个树图/Outbox/预算状态 |
| G-06 Exact graph | 投影滞后返回 Postgres 同 commit，不混读最新投影 |
| G-07 Recovery | 业务成功/checkpoint 失败、重复 Wakeup、并发激活和租约丢失均不重复效果 |
| G-08 Governance | 候选模式无批准不升级；摘要变化 STALE_REVIEW；两决定独立 |
| G-09 Raw protection | 无权限、KMS 失败、Hold、删除前置均 fail closed |
| G-10 No close | API、Tool、状态机和 adapter 中不存在自动关闭路径 |
| G-11 Supervisor boundary | start 返回稳定 task；check/list/report 读取规范状态；update/cancel/approval/raw/internal Tool 均不可达 |
| G-12 Autonomy policy | 案件固定版本；策略升级只扩大语义动作且旧案件不热切换，安全不变量不可配置 |

模型质量不以“看起来合理”验收；需记录固定 eval 集上结构成功率、绑定接受率、越界率、Token 和延迟。阈值由首个模型评测后由人确认，未达阈值不进入生产自动模式。

## Project Map / 项目结构

```text
invst/
├─ pyproject.toml
├─ uv.lock
├─ .python-version
├─ src/invst/
│  ├─ api/
│  ├─ app/
│  │  ├─ supervisor/
│  │  ├─ alert_tracing_agent/
│  │  └─ activation_scheduler/
│  ├─ domain/
│  │  ├─ case/
│  │  ├─ query/
│  │  ├─ evidence/
│  │  ├─ asset/
│  │  └─ governance/
│  ├─ application/
│  │  ├─ gateway/
│  │  ├─ orchestration/
│  │  └─ ports/
│  ├─ contracts/
│  │  ├─ skills/
│  │  ├─ tools/
│  │  ├─ persistence/
│  │  └─ settings.py
│  ├─ prompts/
│  │  ├─ core_policy.py
│  │  ├─ alert_tracing_sop.py
│  │  └─ phase_contracts/
│  ├─ adapters/
│  │  ├─ deepagents/
│  │  ├─ postgres/
│  │  ├─ neo4j/
│  │  ├─ object_store/
│  │  ├─ kms/
│  │  ├─ mcp/
│  │  └─ alerting/
│  └─ workers/
│     ├─ wakeup/
│     ├─ query/
│     ├─ projection/
│     └─ retention/
├─ migrations/
├─ tests/
│  ├─ contract/
│  ├─ unit/
│  ├─ integration/
│  ├─ prompt_eval/
│  ├─ fault/
│  └─ e2e/
├─ fixtures/
│  ├─ mcp/
│  ├─ raw/
│  └─ cases/
└─ specs/
```

Domain 不导入 Deep Agents、LangGraph、数据库或 provider SDK。`contracts` 可被各层共享但不包含业务逻辑。Prompt 文本不得散落在 graph node。

## Rollout and Migration / 落地与迁移

1. **Dev-only Agent tracer bullet**：Main Agent Supervisor Facade、一个 AlertTracing SubAgent、单批准资产、模拟 MCP、Postgres 规范状态/图和 fake alert adapter；跑通 start → activation → query wait → wakeup → review → conclusion → report，不自动对外发送。
2. **Execution hardening**：动态 Gateway Tool、分层状态、激活租约、重复 Wakeup、预算、Action/Attempt、对象/KMS fake、故障注入和 Checkpoint 恢复。
3. **Candidate onboarding**：capability-adaptation、compiler MCP、候选覆盖和人工 Interrupt。
4. **Projection/data lifecycle**：Neo4j exact commit、retention、Hold、delete tombstone。
5. **Shadow**：真实只读连接，只生成报告，不外部升级；比较分析师结论和成本。
6. **Candidate guarded**：候选模式始终人工升级；资产晋升由授权人决定。
7. **Approved auto escalation**：只有通过全部 Gate 的批准资产版本打开自动升级 feature flag。

回滚：关闭新案件创建或自动升级 feature flag；不销毁活动案件规范状态。资产错误使用 GOV-02 前向撤销。应用版本回滚必须兼容已写合同/迁移；不允许数据库 destructive rollback。

## Traceability / 追溯

| 实现决策/包 | 上游 | 验收/Gate |
|---|---|---|
| IMP-D-001、IMP-D-006 | FR-07、FR-08、NFR-06 | AC-04、AC-08、G-04/G-05 |
| IMP-D-002、instructions/skills | FR-03、FR-05、FR-10..FR-16、FR-21、NFR-01 | AC-02、AC-05..AC-07、AC-15、G-01/G-03 |
| IMP-D-003、Supervisor/activation | FR-02、FR-20、FR-21、NFR-03、NFR-06 | AC-10、AC-14、AC-15、G-07/G-11 |
| IMP-D-004 | NFR-03、NFR-04、NFR-10 | AC-06、AC-10、G-03 |
| IMP-D-005、persistence | FR-09、NFR-03、NFR-04 | AC-08、AC-09、G-05/G-06 |
| IMP-D-007 | FR-10、FR-11、NFR-10 | AC-06、AC-07、G-03 |
| IMP-D-008、ORC-01 | FR-05、FR-06、NFR-05 | AC-03、G-02 |
| IMP-D-009 | FR-14、FR-17、FR-19 | AC-01、AC-02、G-08/G-10 |
| IMP-D-010 | NFR-07、NFR-09 | AC-12、G-09 |
| IMP-D-011、Gateway Tool envelope | FR-21、NFR-01、NFR-06 | AC-15、G-01/G-07 |
| IMP-D-012、AutonomyPolicy | NFR-12、ADR-17 | AC-15、G-12 |
| IMP-D-013、ephemeral raw injection | NFR-01、NFR-07、ADR-02/ADR-13 | AC-07、AC-12、AC-15、G-01/G-09 |
| governance tools | FR-17、FR-18 | AC-02、AC-11、AC-12 |
| verifier | FR-13..FR-16 | AC-01、AC-05、AC-13 |

## Open Implementation Questions / 实现未决

没有阻塞 tasking 的实现问题。下列是部署替换点，不能由代码静默猜测：

| 项目 | 处理 |
|---|---|
| 生产模型 provider/model ID | 必填配置；T-007 评测后由人批准 |
| intent-to-query MCP 的首个实际 server | 先实现 fake/contract server，再接授权平台 |
| S3/KMS/Secret provider | 通过 port 选择；部署前 IAM 和破坏性删除演练 |
| 生产预算、并发、重试和留存 | 由压测、第三方配额和安全政策确认 |
| 告警升级 provider | fake adapter 起步；真实 adapter 需支持稳定幂等或 UNKNOWN 转人工 |
| Deep Agents 异步 API 变化 | 只修改 `adapters.deepagents`；Supervisor Tool contract 与 AgentDispatch schema 不随框架升级变化 |

## Convergence Map / 收敛图

```mermaid
mindmap
  root((通用第三方告警溯源 · IMPL v0.3))
    ✅ 运行时骨架
      ✅ Supervisor Facade 异步启动独立 SubAgent thread
      ✅ 同一 Deep Agent 以有界 Activation 持有 SOP loop
      ✅ Wakeup 事件恢复，Checkpoint 只存控制引用与摘要
    ✅ Prompt Pack
      ✅ Core、SOP、phase contract、Runtime Envelope 四层组合
      ✅ phase 随规范状态动态加载并允许激活内连续决策
      ✅ 原始数据以可逆 JSON 不可信数据块注入
    ✅ Skill Pack
      ✅ 四个语义 Skill 是同一 SubAgent 的 phase contracts
      ✅ capability/planning/review/conclusion 各自最小权限
      ✅ AutonomyPolicy 固定每案可选动作和激活预算
    ✅ Tool Pack
      ✅ Main Agent 只有 start/check/list/report
      ✅ Gateway 按 phase 动态投影读与语义动作 Tool
      ✅ Host 注入版本/幂等，后端 Plane 不注入模型
    ✅ 数据与事务
      ✅ Dispatch、Activation、Wakeup、SOPDecision 持久审计
      ✅ QueryAction 预留预算与创建同事务
      ✅ 原始对象、Attempt 和 Receipt 不可变
      ✅ 树图版本和 Outbox 以 commit_id 原子提交
    ✅ 安全与可靠性
      ✅ 只读外部调用、信封加密、受审计解密
      ✅ Agent 单写租约、版本冲突与重复 Wakeup 去重
      ✅ 查询租约 Worker、至少一次尝试、首次有效成功规范化
      ✅ SYSTEM_CONSISTENCY 错误回滚并停止案件
    ✅ 交付与验证
      ✅ 先做单平台完整纵切再扩展候选接入
      ✅ 契约、故障注入、对抗提示和端到端验收
      ✅ 文档明确已接受的模型规范化风险
    ◆ 部署配置
      ◆ 精确模型、预算、重试、超时和留存值在环境配置锁定
```

## Implementation Gate / 实现门

- 上游 SPEC/DESIGN 已批准且未被隐式改变。
- Supervisor、Agent Activation、Prompt、phase Skill、Gateway Tool、持久化、配置、测试 Gate 和纵向落地顺序均可直接拆任务。
- 部署替换点有明确人类确认责任，不阻塞代码骨架与模拟纵切。
- 状态：`approved-for-tasking`。
