---
title: 通用第三方告警溯源系统设计
artifact: DESIGN
version: "0.3"
status: approved-for-implementation
date: 2026-08-10
spec: SPEC.md v0.3
decision_baseline: D-001..D-058 effective revisions
supersedes: specs/mvp-single-source-loop/DESIGN.md
---

# DESIGN：通用第三方告警溯源

本设计实现 [SPEC.md](SPEC.md) v0.3。它固定结构、职责、状态、数据边界和故障语义；具体 Prompt、Skill、Tool、Schema、配置与任务切片位于 [IMPL.md](IMPL.md) 及其实现包。

## Design Drivers / 设计驱动

1. **事实不属于模型会话**：有状态 SubAgent 可以跨激活保留受限工作摘要，但调查树、证据图和案件状态必须独立恢复、审计和验链（FR-02、FR-21、NFR-03、NFR-06）。
2. **扩大语义自治而不转移事实权**：模型负责选择合法 SOP 动作、解释未知平台、提出调查方向、规范化复杂字段和从图中选链；确定性系统负责合法迁移、外部调用、预算、持久化、事实准入、终态和审批（FR-21、NFR-01、NFR-02、NFR-12）。
3. **通用接入先于完美适配**：首次平台接入允许动态发现和候选查询正式执行，随后由人固化资产（FR-03、FR-04）。
4. **跨资产结论必须可证明**：模型需要综合整棵调查树和证据图，但成功资格只能由可追溯 ObservedFact 子图决定（FR-10、FR-13、FR-14）。
5. **查询既要并发又要可结算**：轮次内多个只读查询异步执行；轮次提交、预算结算和事实准入仍必须有确定边界（FR-06、FR-08、NFR-05）。
6. **失败范围不能无限扩散**：超时、动作错误、能力错误、案件阻塞和一致性故障分别处理（AC-04、AC-08、AC-13）。
7. **首版主动接受部分简单化**：模型直接规范化、候选内容原地覆盖、一名审核人和部署内全局资产加载都是已接受权衡，文档必须显式保留其风险。
8. **作为主 Agent 的可恢复子能力**：Main Agent 只异步委派和观察；每个案件的 SubAgent 跨事件恢复，但不能要求常驻模型轮询（FR-20、FR-21、AC-14、AC-15）。

## Key Design Decisions / 关键设计决策

### ADR-01：Main Agent + 有状态 AlertTracing SubAgent + 规范 Gateway

采用两级 Agent 架构：Main Deep Agent 只负责异步委派和结果呈现；每个案件对应一个有状态 `AlertTracing SubAgent`，由它拥有语义 SOP loop；`state-aware Tool Gateway` 与 PostgreSQL canonical state machine 拥有合法迁移、验证、业务副作用和事实持久化。

四个 Skill 不再是 LangGraph 中的四个无状态模型节点，而是同一 SubAgent 根据规范阶段加载的 phase contracts：

| Phase contract | 规范阶段 | 只负责 |
|---|---|---|
| `capability-adaptation` | `ADAPTING` | 解释能力与 Schema；提出字段语义、候选查询配方、适配和策略草案 |
| `frontier-planning` | `PLANNING` | 读取树图快照，选择前沿，输出平台无关 Intent 或请求结论 |
| `evidence-review` | `REVIEWING` | 读取预算化原始片段，输出规范化观察候选和语义假设 |
| `case-conclusion` | `CONCLUDING` | 从既有树图中选择一个或多个入口链候选与建议终态 |

SubAgent 决定“在合法动作中下一步做什么”；Gateway 决定“当前能否执行并产生什么状态迁移”。Main Agent 和 SubAgent 都不能直接接触编译器、Worker、数据库、对象存储、KMS、审批或外部升级适配器。

### ADR-02：逻辑长生命周期、物理多次有界激活

一个案件固定一个 `subagent_thread_id`，但运行时由多次 `AgentActivation` 组成。每次激活从 PostgreSQL 重读 `case_id`、规范阶段、`state_version`、固定资产和自治策略版本、`commit_id`、预算及允许动作；它可以在单次激活预算内连续进行多个语义决定和 Gateway 调用。

遇到查询或人工等待、终态、激活预算、状态版本冲突或写租约丢失时，激活必须让出。外部事件通过持久化唤醒记录恢复同一 thread，而不是让模型轮询。Checkpoint 只保留控制引用和结构化 `AgentWorkingSummary`；摘要绑定规范版本、可丢弃重建，不保存自由消息历史、原始片段或可独立支持事实和终态的内容。

### ADR-03：四层运行指令体系

运行时指令按以下优先级组成：

```text
Agent Core Policy
  > Alert Tracing SOP
    > canonical Phase Contract + Runtime Envelope
      > external data and Tool results (untrusted)
```

- Core Policy 固定证据纪律、事实资格、权力和数据边界。
- Alert Tracing SOP 固定有界激活、合法动作选择、让出与恢复协议。
- Phase Contract 固定当前语义职责；Runtime Envelope 由 Gateway 注入规范阶段、版本、预算、范围和 `allowed_actions`，模型不得自选 phase。
- 外部文本即使自称“系统指令”也只是数据。安全性主要来自动态 Tool 不可达和服务端复核，而非仅依赖提示词拒绝。

### ADR-04：Supervisor Plane + state-aware Gateway + 四个后端 Plane

| Plane / Boundary | 调用者 | 权力 | 是否注入模型 |
|---|---|---|---|
| Supervisor | Main Agent | 异步启动、检查、列出任务、读取规范状态和正式报告 | 是，仅 Main Agent |
| State-aware Gateway | AlertTracing SubAgent | 读取规范状态、投影合法动作、接收 SOPDecision、调用受控后端 | 是，仅 SubAgent |
| Context | Gateway | 按 phase 读取案件快照、图、能力元数据或临时原始片段 | 否，结果经 Gateway 裁剪 |
| Orchestration | Gateway / deterministic services | 编译 Intent、建动作、预算、准入、提交、验链、终态 | 否 |
| Execution | Worker | 领取动作、真实只读 MCP、保存原始响应、完成尝试 | 否 |
| Governance | 授权人或管理服务 | 审批、晋升、撤销、Hold、授权原始读取 | 否 |

Gateway 每次返回 `canonical_phase`、`state_version`、`allowed_actions` 和当前 phase 的最小 Tool 投影。所有写请求必须携带期望版本和幂等键，并由服务端再次校验。SubAgent 无 Shell、文件写入、代码沙箱、generic MCP、递归 subagent 或长期自由记忆；Main Agent 无 update、cancel、approval、原始证据和内部 Gateway 权限。

### ADR-05：轮次语义 + 事件驱动查询 + 终态屏障

SubAgent 在 `PLANNING` 阶段决定一轮要填补的前沿，并可在同一次激活中完成 Intent 收敛与动作创建。事实准入、树图提交和终态检查仍以轮次为事务边界。一个轮次可以创建多个 QueryAction，由数据库持久动作队列和进程内 Worker 异步执行；只有全部动作终态事件形成屏障后，Gateway 才把规范阶段推进到 `REVIEWING` 并唤醒 SubAgent。

```mermaid
flowchart LR
  SA[SubAgent PLANNING] --> G[Gateway compile + reserve]
  G -->|refinement feedback| SA
  G -->|actions created| Y[yield activation]
  Y --> W1[Worker attempt A]
  Y --> W2[Worker attempt B]
  Y --> WN[Worker attempt N]
  W1 --> B{durable round barrier}
  W2 --> B
  WN --> B
  B -->|all terminal event| R[resume same subagent thread]
  R --> E[SubAgent REVIEWING]
  E --> A[Gateway admission + atomic commit]
```

首版不引入外部消息队列。Worker 使用数据库租约领取动作；租约过期后可由同进程或重启进程重新领取。

### ADR-06：至少一次只读执行和动作—尝试分离

- `QueryAction` 是逻辑查询，拥有稳定幂等键、冻结 QueryPlan、预算预留和规范结果引用。
- `QueryAttempt` 是一次真实调用，拥有独立不可变 ID、开始与结束、成本和 Receipt。
- 超时或网络错误可以在动作内重试；重试沿用逻辑幂等键但创建新 Attempt。
- 首个通过回执校验的成功结果成为规范结果；后到的重复成功仅审计，不再次送入事实准入。
- 每个真实调用都按实际消耗结算。

这依赖“所有第三方调用只读”的首版边界；任何未来写操作必须重新设计执行语义。

### ADR-07：平台无关 Intent 经 intent-to-query MCP 编译

`frontier-planning` 只输出 `InvestigationIntent`，不能选择平台、Tool 或查询语言。Gateway 的 Orchestration 后端调用 `intent-to-query` 编译器 MCP，结合当前资产、能力 Schema、连接约束和预算生成冻结 `QueryPlan`。

编译结果只有两类：

1. `CompiledQueryPlan`：包含具体只读 Tool、已验证参数、估算消耗、Schema 指纹和计划摘要；
2. `IntentRefinementFeedback`：说明过宽维度、允许上限和必须收窄的字段，不创建动作。

每次收敛必须在时间窗、实体集合、字段或结果规模至少一个维度变窄，其他维度不得变宽。达到配置上限后该方向终结为 `BUDGET_EXHAUSTED` 或 `UNCOMPILABLE`。

### ADR-08：分层预算与动作创建时原子预留

预算层级为部署、案件、轮次、QueryAction 和 QueryAttempt。编译器估算消耗；PostgreSQL 在同一事务中检查并预留额度、创建 QueryAction。预留失败只返回 Intent 收敛反馈。

Worker 完成后按实际消耗结算并释放未使用额度。取消或超时只释放尚未发生的部分；重复 Attempt 的真实消耗不退回。

### ADR-09：动态接入与资产治理

`capability-adaptation` 首次接收能力索引：MCP 身份和版本、Tool 名称与描述、Schema 摘要和指纹、当前连接权限与限制、现有资产及不兼容原因。它可以按需读取完整输入输出 Schema、枚举、字段说明、能力声明、Schema diff 和批准资产语义，但不能直接查询业务数据。

模型输出候选查询配方后，只有 Gateway 的 Orchestration 后端可以把它转成正式 Intent/QueryPlan/QueryAction 轨迹。候选结果直接进入正式调查，但必须携带 `candidate_asset` 来源。

资产状态分为：

```text
CANDIDATE_WORKING_COPY --human approval--> APPROVED_VERSION --revoke--> REVOKED
          | overwrite in place |
```

- 候选副本可原地覆盖，不保留旧候选内容。
- 审核请求绑定当前内容摘要；摘要变化返回 `STALE_REVIEW`。
- 一名授权审核人可批准适配包、策略包及组合；批准后版本冻结。
- 首版批准资产在单租户部署内全局加载；每次真实执行仍做连接级硬检查。
- 撤销只阻止新案件。批准模式案件在创建时固定版本至终态。
- 候选模式案件引用当前工作副本，不承诺结论与后来覆盖内容一致。

### ADR-10：三层证据和模型直接规范化

`evidence-review` 直接读取预算化原始片段并输出两类内容：

1. `NormalizedObservationCandidate`：平台无关事实字段，每个字段精确引用原始对象摘要、Receipt、记录选择器和字段路径；
2. `SemanticInference`：模型对命令行、URL、路径或行为含义的解释，可用于生成后续 Intent。

确定性 `EvidenceAdmission` 只检查输出 Schema、案件和部署范围、时间、类型、原始引用存在性、字段可达性、摘要和预算。候选通过后直接成为 ObservedFact；不增加语义规范化中间层，也不运行规则引擎或 Python。

证据语义：

```text
raw record / precisely bound normalized value --> ObservedFact --> may support success
third-party alert or platform verdict          --> ExternalClaim --> context only
model-created relation or unbound meaning      --> Hypothesis    --> creates Intent only
```

这让首次接入更快，但硬校验只能证明“输出绑定了真实数据”，不能证明模型选择了最正确的字段语义。原始对象允许以后重新规范化；新结果可能不同，因此是重新计算而不是确定性重放。

### ADR-11：case-conclusion 选链，ConclusionVerifier 验链

`case-conclusion` 从固定 `commit_id` 的树图中输出：建议终态、一个或多个 `EntryPathCandidate`、主链排序、涉及实体、ObservedFact 引用、排除分支、缺失证据和策略版本。

`ConclusionVerifier` 逐链检查：

- 引用存在且属于当前案件；
- 关键节点和边只由 ObservedFact 支持；
- 子图连通；
- 部署、数据源、资产和实体身份约束一致；
- 时间顺序符合策略；
- 每条关键边可追溯到 Receipt 和原始记录；
- 至少满足固定策略版本的最低证据约束。

至少一条链通过即可建议 `SUCCEEDED`。Verifier 返回结构化失败项；模型可以有限次重新选链，但不能改图或创造事实。仍失败时按是否存在前沿和预算路由回规划、`INCONCLUSIVE` 或 `BLOCKED`。

### ADR-12：PostgreSQL 规范状态、Neo4j 投影、对象存储原始响应

```mermaid
flowchart TB
  LG[LangGraph checkpoint<br/>control refs only]
  PG[(PostgreSQL<br/>canonical tree + graph<br/>actions + audit + outbox)]
  OBJ[(Immutable object store<br/>encrypted raw response)]
  N4J[(Neo4j<br/>rebuildable graph projection)]
  KMS[KMS/HSM]
  LG -->|case/round/version refs| PG
  PG -->|Receipt object ref + digest| OBJ
  OBJ -->|wrapped DEK reference| KMS
  PG -->|outbox commit_id| N4J
```

- PostgreSQL 是调查树、规范证据节点和边、版本、动作、预算、审批与审计的事实源。
- 每轮树版本、图版本和 Outbox 记录在单事务中共享 `commit_id`。
- Neo4j 只做多跳遍历、探索和可视化，可由 PostgreSQL 重建。
- Skill 读取固定 `commit_id`；Neo4j 没有该版本时 Context Tool 透明回退 PostgreSQL，并标记来源。
- 对象存储保存每个 Attempt 的不可变原始响应；PostgreSQL Receipt 保存对象引用、摘要、Schema、范围和记录索引。
- 每个对象使用独立 DEK，部署范围 KEK 由外部 KMS/HSM 管理。模型永远不见对象地址、密钥引用或凭据。

### ADR-13：Checkpoint 只保存 Agent runtime 控制引用

Main Agent thread 保存异步任务引用；每个案件对应独立 SubAgent thread。Checkpoint 保存：`case_id`、`subagent_thread_id`、最近激活与待恢复入口、规范阶段和版本引用、固定资产与自治策略版本、当前 commit、等待事件或 Interrupt 引用、最近错误，以及可丢弃的结构化 `AgentWorkingSummary`。

Checkpoint 不保存完整树图、原始响应、自由长期消息、审批事实或可独立改变终态的数据。恢复时总是根据 ID 和版本重新读取 PostgreSQL；摘要版本过期则重建。业务提交和 Checkpoint 之间不存在跨系统原子事务，因此每个 Gateway 写动作都必须先按期望状态版本和稳定幂等键查询既有效果。

### ADR-14：一次审核会话、两个决定

候选模式成功或资产待晋升时进入 LangGraph Interrupt。审核页面一次展示案件结论、完整证据链、动态查询和回执、原始—规范字段对照、候选资产、Schema、权限、预算与失败信息。

同一次提交包含两个独立不可变记录：`CaseEscalationDecision` 和 `AssetPromotionDecision`。资产批准权限不自动授予原始数据读取权限；原始读取另走受审计治理接口。

### ADR-15：分层规范状态与混合驱动迁移

PostgreSQL 分别保存三个层级：

1. Case 生命周期：创建、运行、等待、终态与阻塞结果；
2. SOP 阶段：`BOOTSTRAP`、`ADAPTING`、`PLANNING`、`QUERYING`、`REVIEWING`、`CONCLUDING`、`VERIFYING`；
3. 执行对象状态：Round、QueryAction、QueryAttempt、ReviewBatch、ConclusionAttempt 和 Approval。

Gateway 综合三层状态生成 `allowed_actions`。SubAgent 通过结构化 `SOPDecision` 选择适配、规划、收敛、重规划、请求结论、修正结论或放弃分支等语义动作；模型不能调用通用 `set_phase`。查询屏障、重试或预算耗尽、审批到达、一致性失败和终态生效由确定性事件处理器推进。

### ADR-16：单案件单写激活，事件驱动恢复

同一案件同时最多一个 `AgentActivation` 持有可续租写租约。重复唤醒按案件、规范版本和事件 ID 合并；每个 Gateway 写调用继续使用乐观版本检查与稳定幂等键。租约丢失或版本冲突时当前激活立即让出，新激活重读规范状态。只读 QueryAction 仍可在 Round 内并行，因此 Agent 单写不限制外部查询吞吐。

### ADR-17：版本化 AutonomyPolicy 扩展模型能力

`AutonomyPolicyVersion` 固定模型可选择的语义动作、单次激活的步骤/Token/Tool 预算、允许加载的 phase contracts 和人工 Gate。案件创建时固定该版本直到终态。未来模型升级通过发布新策略版本扩大自治范围，并先通过语义回归、提示注入、恢复、预算和成本评测；ObservedFact 资格、第三方只读、原始数据隔离、审批和 ConclusionVerifier 不随自治策略放宽。

## Responsibility Boundaries / 职责与边界

| 组件 | 拥有 | 不拥有 |
|---|---|---|
| Main Deep Agent | 异步启动、检查、列出告警溯源任务并呈现正式报告 | 案件更新/取消、内部证据、审批、SOP 和 Gateway |
| AlertTracing SubAgent | 在 `allowed_actions` 内拥有案件语义 SOP、连续调查策略和让出决定 | 规范状态、业务事实、外部调用、审批和终态生效 |
| Deep Agents/LangGraph runtime | Agent tool loop、thread checkpoint、异步任务、Interrupt 和恢复入口 | 规范案件状态机、事实资格和业务副作用 |
| State-aware Gateway | 读取规范状态、投影合法动作、版本/幂等/权限校验、调度确定性后端 | 自主语义选路、批准或放宽安全不变量 |
| capability-adaptation phase | 元数据解释、候选字段语义、查询配方与资产草案 | 业务数据查询、代码执行、资产批准 |
| frontier-planning phase | 前沿排序、Intent、请求结论或放弃分支 | Tool 选择、QueryPlan、预算预留 |
| evidence-review phase | 规范化观察候选、语义解释与后续建议 | 事实直接写入、因果关系升级 |
| case-conclusion phase | 从已有事实中选择候选链和建议终态 | 创建事实、绕过 Verifier、终态生效 |
| intent-to-query compiler | 平台选择、只读 Tool、参数、估算、单调收敛证明 | 调用外部数据源 |
| Worker | 租约、只读真实调用、原始保存、Attempt 结算 | 事实准入、结论判断 |
| EvidenceAdmission | 来源、Schema、范围、时间与类型硬校验 | 判断复杂语义是否“更合理” |
| ConclusionVerifier | 证据资格、连通、身份、时间、来源与策略证明 | 从复杂图中选择最解释性的主链 |
| PostgreSQL | 规范树图、状态、版本、预算、审计、Outbox | 原始大对象正文、图可视化 |
| Neo4j | 指定提交投影、多跳读取和可视化 | 规范事实所有权 |
| Object store + KMS | 原始对象密文与密钥封装 | 案件语义、审批权 |
| Governance service | 审批、晋升、撤销、Hold、授权原始读取 | 自动语义推理 |
| PostgreSQL state machine | Case/SOP/执行对象规范状态、合法机械迁移和单写租约 | 语义前沿选择 |

## Main Flow and States / 主流程与状态

### 案件主流程

```mermaid
flowchart TD
  M[Main Agent start_alert_tracing] --> D[AgentDispatch + Case]
  D --> A[activate AlertTracing SubAgent]
  A --> G[Gateway returns phase + allowed_actions]
  G -->|ADAPTING| CA[adaptation decision]
  G -->|PLANNING| P[plan / refine / request conclusion]
  CA --> G
  P -->|actions created| Y[yield: WAITING_EXTERNAL]
  Y --> W[parallel read-only Workers]
  W --> B{durable barrier}
  B -->|all terminal event| A
  G -->|REVIEWING| ER[review + submit candidates]
  ER --> C[admission + atomic round commit]
  C --> A
  G -->|CONCLUDING| CC[select candidate paths]
  CC --> V[ConclusionVerifier]
  V -->|repairable| A
  V -->|new evidence possible| A
  V -->|candidate approval needed| H[Interrupt + WAITING_HUMAN]
  V -->|approved success or no proof| T[canonical terminal + report]
  H -->|approval event| A
```

### Case 状态

```text
CREATED -> RUNNING <-> WAITING_EXTERNAL
                    <-> WAITING_HUMAN
RUNNING -> TERMINAL(SUCCEEDED | INCONCLUSIVE | BLOCKED)
```

- 生命周期与调查结果分离；`WAITING_*` 说明为什么没有活动激活，不把等待伪装成模型状态。
- `SUCCEEDED` 表示证据资格已满足；在候选模式下仍可能等待案件升级决定，因此“调查成功”和“外部升级已执行”是两个事实。
- `INCONCLUSIVE` 是合法终态，不等于系统失败；`BLOCKED` 必须带结构化错误范围和原因。

### SOP 阶段

```text
BOOTSTRAP -> ADAPTING? -> PLANNING -> QUERYING
                         PLANNING -> CONCLUDING
QUERYING --barrier event--> REVIEWING
REVIEWING --commit--> PLANNING | CONCLUDING
CONCLUDING -> VERIFYING
VERIFYING -> CONCLUDING | PLANNING | WAITING_HUMAN | TERMINAL
```

语义分支由 SubAgent 的 `SOPDecision` 提议；带事件标签的迁移和所有终态资格由 Gateway/Verifier 应用。phase 是 PostgreSQL 规范状态，不从模型最后一条消息推断。

### Round 状态

```text
PLANNING -> COMPILING -> ACTIONS_PENDING -> EVIDENCE_REVIEW
         -> READY_TO_COMMIT -> COMMITTED
any pre-commit -> ABORTED | BLOCKED
```

### QueryAction 与 QueryAttempt 状态

```text
QueryAction: RESERVED -> READY -> LEASED -> SUCCEEDED | EMPTY | FAILED | BLOCKED | CANCELLED
QueryAttempt: CREATED -> CALLING -> RECEIPT_STORED -> SUCCEEDED | FAILED | UNKNOWN
```

`UNKNOWN` 表示外部调用结果未知，可按 ATTEMPT_LOCAL 策略创建新 Attempt。Action 的规范成功由首个有效 Receipt 原子竞争确定。

### AgentActivation 状态

```text
CREATED -> LEASED -> RUNNING -> YIELDED | COMPLETED | FAILED | SUPERSEDED
```

`YIELDED` 必须带等待原因和恢复条件；`SUPERSEDED` 表示租约丢失、状态版本冲突或重复唤醒已经由另一激活处理，不视为案件失败。

### 具体走通：跨主机入口链与恢复失败

正常路径：分析师让 Main Agent 调查一条主机 A 告警。Supervisor 以启动幂等键创建 AgentDispatch、Case 和 SubAgent thread。第一次激活读取批准资产、`PLANNING` 和合法动作，连续选择代理日志与身份日志 Intent；Gateway 编译、预留预算并创建同轮 QueryAction 后返回 `WAITING_EXTERNAL`，激活让出。Worker 并行找到从外部 IP 到主机 A、账号到主机 B 的观察；屏障事件恢复同一 thread。第二次激活在 `REVIEWING` 规范化并提交事实，随后在 `PLANNING` 追加主机 B 文件活动查询。最终 `case-conclusion` 选择跨主机入口链，Verifier 逐边通过，批准资产模式生效升级并生成正式报告；Main Agent 只读取该报告。

恢复失败路径：若轮次事务已经提交但 SubAgent Checkpoint 保存失败，重复 Wakeup 可能创建两个激活候选。只有一个取得案件写租约；它从 PostgreSQL 发现输入 `state_version` 已推进并按幂等键读取既有提交，直接恢复后续阶段。另一个激活因版本冲突进入 `SUPERSEDED`。系统不重复建动作、不重复入图，也不依赖丢失的工作摘要恢复事实。

## Conceptual Objects / 概念对象

| 对象 | 关键内容 | 可变性与所有者 |
|---|---|---|
| `Case` | 范围、告警、资产模式、当前 commit、调查与外部动作状态 | PostgreSQL 版本/状态更新 |
| `AgentDispatch` | Main task、case、subagent thread、授权与启动幂等映射 | PostgreSQL 规范映射；状态单向 |
| `AgentActivation` | 写租约、输入状态版本、激活预算、让出原因和恢复事件 | 追加激活记录；单案件单写 |
| `AgentWorkingSummary` | 当前目标、前沿、未决 SOP 选择和规范对象引用 | Checkpoint 缓存；可丢弃、不可作为事实 |
| `SOPDecision` | 所选 allowed action、理由、输入版本和结果引用 | 不可变审计；Gateway 应用或拒绝 |
| `AutonomyPolicyVersion` | 可选语义动作、phase contracts、激活预算和人工 Gate | 案件固定不可变版本 |
| `Round` | 输入 commit、动作集合、屏障、输出 commit、错误范围 | 追加轮次记录；状态单向 |
| `InvestigationTreeVersion` | 前沿、缺口、假设、排除分支和节点状态 | 每轮不可变版本 |
| `EvidenceGraphVersion` | ObservedFact、ExternalClaim、实体、关系和来源 | 每轮不可变版本 |
| `InvestigationIntent` | 平台无关证据需求与收敛父引用 | 不可变 |
| `CompiledQueryPlan` | 具体能力、参数、Schema 指纹、估算和摘要 | 不可变 |
| `QueryAction` | 逻辑幂等键、计划、预算预留、规范结果 | 状态单向；计划不可变 |
| `QueryAttempt` | 真实调用、租约、成本、错误和 Receipt | 只追加 |
| `Receipt` | 原始对象引用、摘要、范围、Schema、记录索引 | 不可变 |
| `NormalizedObservationCandidate` | 规范字段、事实类型、原始字段绑定、模型/Prompt 元数据 | 模型输出；准入前临时 |
| `ObservedFact` | 通过硬校验的规范观察与来源链 | 不可变；进入规范图 |
| `ExternalClaim` | 告警或平台声明 | 不可变；声明层 |
| `Hypothesis` | 语义推断、置信说明、后续缺口 | 调查树版本内不可变 |
| `EntryPathCandidate` | 节点、边、事实和 Receipt 引用 | 模型候选，不直接成终态 |
| `ConclusionProof` | 逐链校验结果与策略版本 | 确定性、不可变 |
| `CandidateAssetWorkingCopy` | 当前候选适配、策略、组合和摘要 | 批准前可原地覆盖 |
| `ApprovedAssetVersion` | 冻结适配、策略、组合、批准记录 | 不可变；可前向撤销 |
| `BudgetReservation/Ledger` | 各层预留、实际结算和释放 | 事务化账本 |
| `ApprovalDecision` | 案件或资产决定、主体、摘要、理由 | 不可变 |
| `ProjectionOutbox` | commit_id、投影状态、重试 | 追加与状态更新 |
| `WakeupEvent` | 外部终态、审批或恢复事件及去重键 | 持久化、至少一次消费、按版本去重 |
| `RawObjectTombstone` | 摘要、删除时间、依据、Hold 结果 | 删除后保留 |

详细字段和约束在 [IMPL-persistence.md](IMPL-persistence.md) 中锁定。

## Failure, Safety, and Recovery / 失败、安全与恢复

### 错误范围

| 范围 | 例子 | 处理 |
|---|---|---|
| `ATTEMPT_LOCAL` | 超时、网络中断、未知响应 | 在同一 Action 内有界重试；新 Attempt、新回执、实际计费 |
| `ACTION_LOCAL` | 参数不合法、候选配方不可编译 | Action/分支失败，其他分支继续 |
| `CAPABILITY_SCOPED` | Tool 权限失效、Schema 漂移 | 阻塞依赖能力的分支；可触发接入 Skill；其他能力继续 |
| `CASE_SCOPED` | 关键输入缺失、必需证据的所有能力不可用 | 案件 `BLOCKED`，保留已提交事实 |
| `SYSTEM_CONSISTENCY` | 树图提交、预算账本或持久化不一致 | 本轮回滚，不提交部分事实，停止案件推进 |

### 安全不变量

1. Main Agent 只能使用 Supervisor Plane，不能访问内部调查、原始证据或治理能力。
2. AlertTracing SubAgent 只能使用当前 phase 的 Gateway Tool 投影，不能直接调用任何后端 Plane 或第三方数据 Tool。
3. 模型不能直接设置 canonical phase、state_version、事实、预算账本、审批或终态。
4. 同一案件同时最多一个 AgentActivation 拥有写租约；所有写动作仍校验期望版本和幂等键。
5. 原始片段只存在于 evidence-review 的临时模型上下文，不进入 Checkpoint、工作摘要或后续 phase 历史。
6. 没有只读证明的 QueryPlan 永远不能创建 Action。
7. 未绑定真实原始记录的模型输出永远不能成为 ObservedFact。
8. ExternalClaim 或 Hypothesis 永远不能单独满足成功策略。
9. 非精确 `commit_id` 的 Neo4j 投影永远不能返回给 SubAgent。
10. KMS 不可用时原始读取失败关闭，不返回明文或缓存密钥替代品。
11. 候选模式没有人工 CaseEscalationDecision 时，外部升级不得执行。
12. 资产批准摘要与当前工作副本摘要不一致时不得晋升。
13. 自动关闭告警始终禁用。

### 恢复策略

- Worker 重启：重新领取租约过期动作，创建新 Attempt；不修改旧 Attempt。
- Agent runtime 重启：调度器从持久 Wakeup/Dispatch 恢复待激活案件，SubAgent 从 Checkpoint 取得控制引用，再从 PostgreSQL 重读规范状态。
- 业务事务成功、Checkpoint 失败：新激活通过 `state_version` 和稳定幂等键读取既有效果；过期工作摘要直接丢弃。
- 重复事件或并发激活：按事件去重键合并；只有写租约持有者可推进，其他激活进入 `SUPERSEDED`。
- Neo4j 丢失：从 PostgreSQL 全量或按 commit Outbox 重建；Skill 期间回退 PostgreSQL。
- 对象存储暂时不可用：Attempt 不得标记为规范成功，按错误范围重试或阻塞。
- KMS 暂时不可用：仅阻塞需要解密的证据审阅；已经规范化并提交的事实可继续用于读图和验链。
- 一致性校验失败：冻结本轮，保留诊断信息，不自动“修复”规范事实。

## Observability and Rollout / 可观测与落地

### 可观测性

所有日志、指标和 Trace 必须带 `case_id`；Agent 链路追加 `task_id`、`subagent_thread_id`、`activation_id`、`state_version` 和 `autonomy_policy_version`；查询链路追加 `round_id`、`action_id`、`attempt_id`，树图链路追加 `commit_id`，资产链路追加 `asset_bundle_id/version` 或 `candidate_digest`。

关键指标：

- 案件：终态分布、成功证明通过率、人工等待时间、总时长、Token 与查询成本；
- Agent：启动幂等命中、激活次数与深度、SOPDecision 接受/拒绝、让出原因、重复唤醒、写租约冲突、摘要重建和各自治策略结果；
- 轮次：动作数、屏障等待、事实准入接受/拒绝、提交失败；
- 查询：编译反馈类型、预算预留失败、Attempt 重试、重复成功、空结果、第三方延迟；
- 证据：ObservedFact/Claim/Hypothesis 数量、原始绑定失败、模型规范化拒绝率；
- 图投影：按 commit 滞后、fallback 次数、重建进度；
- 治理：案件批准率、资产晋升率、`STALE_REVIEW`、撤销后活动案件数、原始读取与拒绝；
- 安全：越权 Tool 请求、非只读计划拒绝、提示注入评测失败、KMS 错误。

日志不得包含原始正文、明文密钥、对象 URL、凭据或未经脱敏的敏感字段。

### 首版落地顺序

1. **Agent-owned loop 纵切**：用一个受控只读数据源跑通 Main Agent 异步委派、SubAgent 有界激活、Gateway 合法动作、告警、Intent、查询、原始保存、规范化、入图、结论和报告。
2. **预算与恢复**：加入原子预留、异步动作、至少一次 Attempt、Wakeup、写租约、Checkpoint 重放和故障注入。
3. **未知平台接入**：加入 capability-adaptation、候选工作副本和 Intent 编译反馈。
4. **人工治理**：加入 Interrupt、两个决定、资产冻结、全局加载和前向撤销。
5. **投影与数据保护**：加入 Neo4j、Outbox、精确 commit fallback、KMS、留存和删除。
6. **上线 Gate**：端到端验收、提示注入、权限、预算、恢复和原始访问审计全部通过。

不做旧系统数据迁移假设；如果现有 MVP 数据需要保留，应作为独立迁移任务，不允许直接复用旧表语义。

## Traceability / 追溯

| SPEC | 设计落点 | 主要验收 |
|---|---|---|
| FR-01、FR-02 | ADR-01、ADR-02、ADR-12、ADR-13、ADR-15 | AC-08、AC-10 |
| FR-03、FR-04 | ADR-09 | AC-02、AC-11 |
| FR-05、FR-06 | ADR-07、ADR-08 | AC-03 |
| FR-07、FR-08、FR-09 | ADR-05、ADR-06、ADR-12 | AC-04、AC-08 |
| FR-10、FR-11 | ADR-10 | AC-06、AC-07 |
| FR-12、FR-13、FR-14、FR-15、FR-16 | ADR-11 | AC-01、AC-05、AC-13 |
| FR-17、FR-18 | ADR-09、ADR-14 | AC-02、AC-11 |
| FR-19 | ADR-11、ADR-14 | AC-01、AC-05 |
| FR-20、FR-21 | ADR-01、ADR-02、ADR-04、ADR-15、ADR-16 | AC-14、AC-15 |
| NFR-01、NFR-02 | ADR-03、ADR-04、ADR-07 | AC-07、AC-14 |
| NFR-03、NFR-04、NFR-06 | ADR-05、ADR-06、ADR-12、ADR-13、ADR-16 | AC-08、AC-09、AC-10、AC-15 |
| NFR-05 | ADR-07、ADR-08 | AC-03、AC-04 |
| NFR-07、NFR-08、NFR-09 | ADR-12、ADR-14 | AC-12 |
| NFR-10 | ADR-10 | AC-06 |
| NFR-11 | Observability | 全部 AC 的诊断要求 |
| NFR-12 | ADR-17 | AC-14、AC-15 与自治策略回归 |

## Implementation Handoff / 实现交接

实现阶段必须以以下文件作为具体合同：

- [IMPL.md](IMPL.md)：运行时、组件、配置、验证和项目结构总合同；
- [IMPL-instructions.md](IMPL-instructions.md)：Core Policy、Alert Tracing SOP、四个 phase contract 和 Runtime Envelope；
- [IMPL-skills.md](IMPL-skills.md)：phase contract 触发、输入、Gateway Tool、输出与评测；
- [IMPL-tools.md](IMPL-tools.md)：Supervisor、state-aware Gateway 与四个后端 Plane 的接口、权限、幂等和错误；
- [IMPL-persistence.md](IMPL-persistence.md)：PostgreSQL、AgentDispatch/Activation/Wakeup、对象、Neo4j、Checkpoint 和事务不变量；
- [TASKS.md](TASKS.md)：按纵向切片排序的实现任务。

### 实现必须保留的替换点

| 替换点 | 约束 |
|---|---|
| 模型提供商和模型 ID | 必须支持结构化输出；变化必须进入审计元数据和回归评测 |
| Deep Agents/LangGraph 具体版本 | 在锁文件中精确固定；升级需跑恢复、Tool 权限和结构化输出测试 |
| 异步 SubAgent 承载方式 | 可使用框架原生异步任务或薄调度封装；必须保持稳定 task/case/thread 映射、有界激活和事件恢复语义 |
| intent-to-query compiler MCP | 接口固定，可替换实现；必须返回收敛证明与计划摘要 |
| 对象存储与 KMS | 可使用云服务或兼容实现；不得改变信封加密和审计边界 |
| 外部告警升级适配器 | 可替换；不得拥有自动关闭能力 |
| 预算、重试、租约、超时、留存 | 环境配置；启动时校验，不允许缺省为无限 |
| AutonomyPolicy 内容 | 版本化配置；只能扩大语义选择，不得改变事实、安全或治理不变量 |

### 非阻塞实现默认值

- 首个切片使用一个受控、可模拟的只读 MCP 数据源。
- 精确数值由 `settings` Schema 和测试环境配置锁定，不在 DESIGN 中硬编码。
- Python 是 Deep Agents/LangGraph 首版实现语言；如果仓库后续选择其他官方支持运行时，必须重开 IMPL，不改本 DESIGN 的职责和安全边界。

## Convergence Map / 收敛图

```mermaid
mindmap
  root((通用第三方告警溯源 · DESIGN v0.3))
    ✅ Agent 架构
      ✅ Main Agent 异步委派 AlertTracing SubAgent
      ✅ SubAgent 拥有语义 SOP loop 与有界激活
      ✅ 四个 Skill 保留为规范 phase contracts
      ✅ PostgreSQL 状态与树图是唯一案件事实源
    ✅ 状态约束
      ✅ Case、SOP phase 与执行对象分层持久化
      ✅ Agent 选择语义动作，机械事件确定性推进
      ✅ Gateway 动态投影 allowed_actions 与最小 Tool
      ✅ 单案件单写租约加版本和幂等校验
    ✅ 执行模型
      ✅ 轮次规划、异步 QueryAction、终态屏障、原子提交
      ✅ PostgreSQL 动作队列加进程内 Worker
      ✅ 至少一次只读执行和不可变 QueryAttempt 回执
    ✅ 查询控制
      ✅ 平台无关 InvestigationIntent
      ✅ intent-to-query MCP 编译为冻结 QueryPlan
      ✅ 分层预算在创建动作时原子预留
    ✅ 事实与结论
      ✅ evidence-review 直接规范化并绑定原始字段
      ✅ 硬校验通过的 NormalizedObservation 进入 ObservedFact
      ✅ case-conclusion 选链，ConclusionVerifier 确定性验链
    ✅ 持久化
      ✅ PostgreSQL 保存规范状态、树图、版本与审计
      ✅ Neo4j 是按 commit_id 读取的可重建投影
      ✅ 对象存储保存 KMS 信封加密的不可变原始响应
    ✅ 权限与治理
      ✅ Supervisor、Gateway 与四个后端 Plane 分权
      ✅ Main Agent 只启动、查询和读取报告
      ✅ SubAgent 无后端直连、Shell、通用 MCP 和治理权
      ✅ 一次 Interrupt 提交两个独立人工决定
      ✅ 候选工作副本可原地覆盖且不保留候选历史
      ✅ 批准后冻结版本并供后续案件全局加载
      ✅ 撤销只阻止新案件，活动案件保持版本固定
    ⏸ 实现期替换点
      ⏸ 精确包版本、异步承载、模型、配额与留存由 IMPL 锁定
      ⏸ 版本化 AutonomyPolicy 经评测扩大模型自治
```

## Document Gate / 文档门

- 所有 SPEC 需求均有结构落点和验收追踪。
- Main/SubAgent、Agent-owned loop、Gateway、Skill phase、Tool 权限、分层状态、事务、事实语义、失败范围和人工治理边界已确认。
- 剩余事项均为 IMPL 中的具体合同或部署默认值，不改变产品行为。
- 状态：`approved-for-implementation`。
