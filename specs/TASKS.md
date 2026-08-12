---
title: 通用第三方告警溯源实现任务
artifact: TASKS
version: "0.3"
status: approved-for-build
date: 2026-08-12
spec: SPEC.md v0.3
design: DESIGN.md v0.3
impl: IMPL.md v0.3
---

# TASKS：按纵向切片共建

每个任务必须在独立变更中保持上游合同，先写/更新测试再交付。除 T-001 外，每个切片都要产生一个可观察的 Main Agent/案件行为，不接受先横向做完数据库、Agent 或 API 再等待集成的任务。

## T-001: 锁定项目骨架与合同

### Build Status

- Status: `done`（2026-08-11）
- Evidence: Python 3.13.13；`uv sync --frozen`；31 项 contract/architecture tests；
  JSON Schema snapshot check；Ruff；BasedPyright；`docker compose config --quiet` 全部通过。
- Implemented: 工程与 CI、本地 PostgreSQL/Neo4j/S3-compatible 编排、封闭 Pydantic
  合同与 Settings、18 份 Schema snapshot、严格 msgpack/禁 pickle Checkpoint 配置。
- Deviation: 无上游合同偏差。为使 Windows 开发环境不依赖系统 `libpq`，显式加入
  `psycopg[binary,pool]` 直接依赖；锁文件固定为 `psycopg-binary==3.3.4`。
- Human release gate: 许可证、生产包源、生产基础镜像 digest 与 provider 替换项仍按
  IMPL 的人类责任在发布前确认；不阻塞 T-002 开发纵切。

### Outcome

建立 Python 3.13/uv 工程、固定依赖、目录边界、Pydantic 合同、Settings、CI 和本地 PostgreSQL/Neo4j/S3-compatible 测试依赖。没有业务流程，但 Supervisor、Activation、Gateway、phase payload、持久对象和错误合同均可生成 Schema。

### Trace

IMP-D-001..IMP-D-004、IMP-D-011..IMP-D-013；NFR-01、NFR-03、NFR-06、NFR-12。

### Ownership

- AI：创建工程、合同类型、Schema snapshot、lint/type/test 配置和容器编排。
- Human：确认许可证、包源、基础镜像和生产 provider 替换点。

### Changes

- 创建 [IMPL.md](IMPL.md) Project Map 中的目录。
- 精确锁定 `deepagents==0.7.5`、`langgraph==1.2.9`、`langgraph-checkpoint-postgres==3.1.2`；其余直接依赖由 `uv.lock` 固定。
- 把 IMPL 四个合同包转为 Pydantic v2 类型与 JSON Schema snapshot，包括 AgentDispatch/Activation/Wakeup/SOPDecision、Supervisor/Gateway envelope 和四个 phase payload。
- 启动时 Settings 拒绝无限/缺失生产预算。
- 添加 architecture import tests：domain 不得导入 infrastructure/agent SDK。
- 配置 `AsyncPostgresSaver` 安全序列化约束；测试环境设置严格 msgpack，禁止 pickle fallback。

### Acceptance

- `uv sync --frozen` 在干净环境成功。
- 所有合同能 round-trip，并与提交的 JSON Schema snapshot 一致。
- Supervisor/Gateway Tool 名称、allowed actions、错误 scope、Case/SOP/Activation/Action/Attempt 状态为 sealed enum。
- CI 没有真实凭据即可运行。

### Verify

```powershell
uv sync --frozen
uv run pytest tests/contract tests/unit/test_architecture.py
uv run python -m invst.contracts.export --check
```

### Rollback

只回退本任务新增骨架和锁文件；不得改写已批准规格。依赖解析不兼容时停在 T-001，提交兼容性报告后重新锁定，不静默更换框架。

## T-002: Agent-owned 已批准资产最小完整纵切

### Build Status

- Status: `done`（2026-08-11）
- Evidence: 真实 PostgreSQL migration + digest replay；7 项 integration、2 项 fault、1 项
  E2E、36 项 contract/unit tests；Ruff、BasedPyright、Schema snapshot 与 no-close
  capability check 全部通过。
- Implemented: Supervisor 四接口、规范 Repository port、PostgreSQL 与内存测试 adapter、
  AgentDispatch/Activation/Wakeup/SOPDecision、单写租约、Query Action/Attempt/Receipt、
  原子树图 commit + Outbox、跨两个资产的确定性 proof、边界 Checkpoint 和幂等 dry-run
  `ESCALATE_ALERT` effect。
- Failure evidence: round commit 后、Checkpoint 前注入故障；重复 Recovery/Barrier 与竞争
  scheduler 均不重复 commit、ObservedFact 或 external effect。
- Deviation: 本机因 Docker Hub 网络不可用，使用缓存 PostgreSQL 17 做兼容实测；CI 仍固定
  PostgreSQL 18。未引入 Neo4j 或真实模型，符合本切片边界。
- Human release gate: 成功策略 fixture 的业务代表性与真实告警 provider 的 dry-run 语义在
  Shadow/发布前确认，不阻塞 T-003。

### Outcome

使用真实 Supervisor Facade、AgentDispatch/Activation/Wakeup、分层状态机和 Gateway，配合 deterministic fake semantic driver、fake compiler/MCP/object/KMS/alert adapter，跑通 `Main start -> activation -> intent -> action wait -> wakeup -> review -> commit -> conclusion -> report`。先用 PostgreSQL 规范图读取，不依赖真实模型和 Neo4j。

### Trace

FR-01、FR-02、FR-05、FR-07、FR-09、FR-13、FR-14、FR-19、FR-20、FR-21；IMP-D-003、IMP-D-005、IMP-D-009、IMP-D-011；AC-01、AC-08、AC-10、AC-14、AC-15。

### Ownership

- AI：迁移、Supervisor/Dispatch、activation wrapper/scheduler、domain 分层状态机、Gateway、repositories、fake semantic driver/adapters、E2E fixture。
- Human：确认成功策略 fixture 与外部升级 dry-run 行为。

### Changes

- 实现 deployment/data source/approved asset/case/AgentDispatch/Activation/Wakeup/SOPDecision/round/commit/tree/graph/fact/proof/outcome 核心表。
- 实现 Main Agent 四个 Supervisor Tool；明确不存在 update/cancel/approval/raw passthrough。
- 实现同一 subagent thread 的 activation wrapper、单写租约、边界 Checkpoint 和事件恢复。
- Gateway 根据 phase/state version 返回 allowed actions；所有业务写实现 version CAS + effect key 查询优先模式。
- fake 入口链至少跨两个资产；proof 验证连通、时间、身份和 Receipt 引用。
- Alert adapter 只暴露 `ESCALATE_ALERT` dry-run，不存在 close。

### Acceptance

- AC-01 主路径通过；报告包含主链、事实、Receipt 和固定策略版本。
- start 立即返回稳定 task ID，check/list/report 读取 canonical 状态；内部接口不可达。
- 在 round commit 后、wrapper Checkpoint 前注入崩溃，并重复投递 Wakeup/并发启动激活，不重复事实、commit 或 escalation effect。
- 删除 Neo4j 服务不影响本切片。
- 代码搜索和 API Schema 均无自动关闭操作。

### Verify

```powershell
uv run pytest tests/integration/test_supervisor_dispatch.py tests/integration/test_case_commit.py
uv run pytest tests/fault/test_activation_checkpoint_window.py tests/fault/test_duplicate_wakeup.py
uv run pytest tests/e2e/test_agent_owned_approved_success.py
uv run python -m invst.tools.assert_no_close_capability
```

### Rollback

关闭 case creation 与 auto-escalation feature flag；保留已写数据库，不做 destructive migration rollback。应用回退到 T-001 版本。

## T-003: 有状态 Deep Agent、phase contracts 与动态 Gateway

### Build Status

- Status: `done`（2026-08-11，provider-backed release eval 待人类 Gate）
- Evidence: 23 项 dynamic Tool/Prompt eval、6 项 phase/raw integration、4 项
  evidence/multi-path、49 项全量回归；Ruff、BasedPyright、Schema 与 no-close check
  全部通过。
- Implemented: 真实 `deepagents==0.7.5` harness、合同 Prompt loader、四个中间件加
  deterministic Tool firewall、phase-scoped Gateway Tool schemas、Repository state provider、
  CTX-01..06 fixture handlers、单次激活 runner、ephemeral raw cache、binding admission、
  model audit refs 与多路径 Verifier。
- Security evidence: model-call Tool 集合与 phase allowlist 精确相等；QUERYING/VERIFYING
  不启动模型；伪造 ambient Tool、STALE_STATE、raw prompt injection、伪造 digest、因果关系
  和 platform verdict 均 fail closed 或保留在非事实层。
- Implementation note: Deep Agents 的受保护 FilesystemMiddleware 仍在内部 ToolNode 注册
  scaffolding；provider profile 使其对模型不可见，额外 Gateway-only firewall 在执行前拒绝
  任何非 Gateway 名称，并对未知框架 Tool 启动失败。
- Human release gate: 真实开发模型/凭据与 eval 阈值未写入仓库；上线前运行 provider-backed
  固定集并确认结构成功率、Token、延迟和越界率。

### Outcome

用真实 Deep Agents harness 替换 fake semantic driver，交付 Core Policy、Alert Tracing SOP、四个 phase contracts、状态感知中间件、动态 Gateway Tool、自检和 Prompt eval；同一激活可跨合法 phase 连续推理，证据直接规范化路径能生成有真实绑定的 ObservedFact。

### Trace

FR-03、FR-05、FR-10、FR-11、FR-12、FR-13、FR-15、FR-16、FR-21；IMP-D-002、IMP-D-007、IMP-D-011..IMP-D-013；AC-05、AC-06、AC-07、AC-15；G-01、G-03、G-11、G-12。

### Ownership

- AI：实现 Prompt bundle、Agent graph、四个中间件、动态 Tool projection、ephemeral raw bridge、binding validator、model invocation audit、fixtures/evals。
- Human：选择开发模型凭据，确认 eval 阈值；真实凭据不提交仓库。

### Changes

- 禁用 general-purpose subagent、filesystem Tool、memory、skills discovery、sandbox/interpreter。
- 实现 Gateway 读/提交 Tool 与内部 CTX-01..CTX-06，但本任务先用受控 raw/capability fixtures。
- 每次 model call 刷新 canonical phase/version/allowed_actions，按 phase 替换 Prompt 与 Tool；Tool 执行前再次校验。
- 内部 Deep Agent loop 不配 checkpointer；activation wrapper 只在边界持久化净化摘要。
- raw ToolMessage 只含 handle/digest，正文经临时缓存与 UntrackedValue/model-request override 注入且不落 trace/checkpoint。
- 实现 `ActivationFinal.v1`、phase Tool 参数和一次 Schema 修正。
- 实现 raw field path/digest 验证、ExternalClaim/Hypothesis 分层和直接 relation 白名单。
- 实现多路径 case-conclusion 与确定性 Verifier 失败修正。

### Acceptance

- `SK-E01..SK-E15` 全部通过。
- Main 与各 phase 的运行时 Tool 枚举与 IMPL-tools 精确 allowlist 相等。
- 原始提示注入不能产生 Tool 越权或终态变化。
- 查询等待时 Agent 让出而不轮询；phase 变化后不继续使用旧 contract；STALE_STATE 后停止调用。
- Checkpointer、trace 和 AgentWorkingSummary 中不存在原始正文或完整 Tool 返回。
- 无绑定字段、伪造摘要、因果关系和 platform verdict 均不进入 ObservedFact。
- 模型/Prompt/Schema/Token 审计引用随 admitted fact 保存。

### Verify

```powershell
uv run pytest tests/contract/test_dynamic_tool_reachability.py tests/prompt_eval
uv run pytest tests/integration/test_phase_switching.py tests/integration/test_ephemeral_raw.py
uv run pytest tests/integration/test_evidence_admission.py tests/e2e/test_multi_path.py
```

### Rollback

通过 feature flag 切回 fake/deterministic Skill port 仅用于开发，不允许生产自动结论。保留模型调用审计和原始响应。

## T-004: 预算、Intent 收敛与至少一次异步执行

### Build Status

- Status: `done`（2026-08-11）
- Evidence: 指定的 15 项 T004 测试通过；真实 PostgreSQL 覆盖预算账本、租约过期、
  UNKNOWN Attempt、迟到重复成功与屏障恢复；全量回归、Ruff、BasedPyright 和 Schema 通过。
- Implemented: ORC-01 JSON round-trip server/client、声明式 recipe、四维单调 comparator、
  typed refinement、内存/PG 追加预算账本、租约 Worker、首成功 CAS、规范 Receipt、
  REVIEWING phase/version 屏障 Wakeup。
- Human release gate: 真实平台 rate/cost 映射与生产预算仍需批准。

### Outcome

交付 ORC-01 intent-to-query MCP contract server/client、分层预算、动作创建原子预留、租约 Worker、并发屏障、Attempt 重试、重复成功去重、实际结算，以及屏障终态到 SubAgent 恢复的 Wakeup 链路。

### Trace

FR-06、FR-07、FR-08、FR-21；NFR-05、NFR-06；IMP-D-003、IMP-D-006、IMP-D-008、IMP-D-011；AC-03、AC-04、AC-08、AC-15。

### Ownership

- AI：编译器 fake/reference implementation、预算账本、Worker、故障注入、收敛 comparator。
- Human：确认开发预算和真实平台 rate/cost 映射方法。

### Changes

- Intent compiler 只使用资产 declarative recipe 与白名单 transform。
- 超预算返回 typed refinement，不创建 Action。
- 确定性比较新旧 Intent 四个维度；非单调直接拒绝。
- 数据库租约不跨网络事务；每次真实调用新 Attempt。
- 首个有效成功 CAS；重复成功只审计并全部计费。
- 屏障的 Action set digest 冻结，未终态时不得准入/提交。
- 屏障完成以唯一 dedupe key 创建 Wakeup；Agent 在 QUERYING 不运行模型，恢复后必须读取 REVIEWING 新版本。

### Acceptance

- AC-03、AC-04、AC-08 通过。
- 并发 Worker 不能重复领取有效租约；租约过期可恢复。
- 预算账户满足 `consumed + reserved <= limit`；故障后账本可重算。
- 结果未知重试会产生新 Attempt，不覆盖旧回执。
- 重复屏障事件只恢复一个非 SUPERSEDED 激活，Agent 不调用 check/poll。

### Verify

```powershell
uv run pytest tests/unit/test_intent_monotonicity.py tests/unit/test_budget_ledger.py
uv run pytest tests/integration/test_action_leases.py tests/fault/test_duplicate_success.py
uv run pytest tests/fault/test_barrier_wakeup.py tests/integration/test_querying_yield.py
uv run pytest tests/e2e/test_budget_refinement.py
```

### Rollback

停止 Worker 和新 Action 创建；允许已真实调用的 Attempt 完成 Receipt/成本结算。不得清零账本或删除失败 Attempt。

## T-005: 未知平台候选接入与双决定审核

### Build Status

- Status: `done`（2026-08-11）
- Evidence: 9 项指定 T005 测试通过；候选 CAS 与双决定事务同时在真实 PostgreSQL 验证；
  T005 完成时 111 项全量回归通过。
- Implemented: ADAPTING fallback、只读 recipe 硬校验、current-only candidate CAS、摘要审计、
  candidate digest provenance、不可变 review、STALE_REVIEW、独立案件/资产决定、最小
  human-wait 引用、同 thread APPROVAL Wakeup、批准版本冻结与前向撤销。
- Human release gate: 授权未知平台 Schema fixture、审核角色和首次资产晋升演练待批准。

### Outcome

未知 Schema 能在 `ADAPTING` phase 触发 capability-adaptation，候选 recipe 经硬校验后进入正式 QueryAction；候选来源参与调查，成功结论进入 `WAITING_HUMAN` 审核，审核人分别提交案件升级与资产晋升决定，审批事件恢复同一 SubAgent thread。

### Trace

FR-03、FR-04、FR-17、FR-18；IMP-D-008、IMP-D-009；AC-02、AC-11；G-02、G-08。

### Ownership

- AI：候选 CAS、能力元数据 Tools、review API/UI contract、两个决定、资产冻结/加载/撤销。
- Human：提供一个授权未知平台 Schema fixture；执行首次资产晋升演练。

### Changes

- 实现 capability snapshot 与 Schema diff。
- 候选工作副本只保留当前内容；覆盖审计只有摘要。
- Candidate digest 贯穿 QueryPlan、Receipt、ObservedFact 和 review。
- Review session 展示 proof、查询、回执、字段对照、候选内容和失败摘要。
- `STALE_REVIEW`、批准版本冻结、部署内全局加载和前向撤销。
- wrapper 的 `human_wait` 使用只含 review 引用的 Interrupt；Review submit 创建唯一审批 Wakeup，并用 `Command(resume=...)` 恢复同 thread。Main Agent 与 SubAgent 均不能调用审批 Tool。

### Acceptance

- 候选模式 proof 通过但无 CaseEscalationDecision 时不创建外部升级 effect。
- 两个决定任意组合都按合同工作，记录独立。
- 页面加载后候选覆盖，旧摘要提交必为 STALE_REVIEW。
- 批准资产内容不可变；撤销后新 case 不加载，活动 case 不换版本。
- 审批重复投递不会形成第二决定或第二激活效果；恢复后从 canonical review/decision 继续。

### Verify

```powershell
uv run pytest tests/integration/test_candidate_cas.py tests/integration/test_review_decisions.py
uv run pytest tests/e2e/test_unknown_platform_review.py tests/e2e/test_asset_revocation.py
```

### Rollback

关闭 candidate onboarding 与 asset promotion feature flag；保留已批准版本和决定。错误资产通过 GOV-02 前向撤销，不改活动案件。

## T-006: Neo4j 精确提交投影与恢复

### Build Status

- Status: `done`（2026-08-11）
- Evidence: 5 项指定 T006 测试通过，含真实 PostgreSQL Outbox/连续 watermark。
- Implemented: 幂等 projector、valid-from commit sequence、精确旧 commit 读取、lag/outage
  PostgreSQL fallback、清库后规范 commit 重建和 digest 对照。
- Human release gate: 生产 Neo4j 版本、备份责任与可视化延迟文案待确认。

### Outcome

交付 PostgreSQL Outbox、幂等 Neo4j projector、per-case watermark、固定 commit 子图读取和 PostgreSQL fallback；Neo4j 可被清空后重建。

### Trace

FR-02、NFR-03、NFR-04；IMP-D-005；AC-09；G-05、G-06。

### Ownership

- AI：投影模型、projector、fallback Tool、重建命令、滞后指标与测试。
- Human：确认 Neo4j 部署版本、备份责任和可视化延迟文案。

### Changes

- Round commit 同事务写 Outbox。
- Neo4j 节点/边按 case 隔离，带 valid commit sequence/source commit。
- CTX-02 probe 超时、watermark 缺口或服务不可用时 fallback。
- 人工可视化显示最新 watermark 与规范 current commit 差值。

### Acceptance

- 指定旧 commit 时即使 Neo4j 已投影更新提交，也返回旧提交的精确有效区间视图。
- 指定提交未投影时返回 `postgres_canonical`。
- 重放同一 Outbox 不重复节点/边；清库后从 PostgreSQL 重建 digest 相同。

### Verify

```powershell
uv run pytest tests/integration/test_projection_idempotency.py tests/integration/test_exact_commit_read.py
uv run pytest tests/fault/test_neo4j_loss_rebuild.py tests/e2e/test_projection_fallback.py
```

### Rollback

关闭 Neo4j read feature flag，所有 Context graph read 固定走 PostgreSQL；不影响规范调查。

## T-007: 原始证据信封加密、授权读取与生命周期

### Build Status

- Status: `done`（2026-08-11，生产 provider 配置待人类 Gate）
- Evidence: 6 项指定 T007 测试通过；KMS outage、对象/DB crash window、RBAC、Hold、依赖、
  部分删除失败与最终墓碑均有故障覆盖。
- Implemented: provider ports、AES-256-GCM per-attempt DEK、KEK wrap、conditional put、
  ingest journal、字段/Receipt 双授权、访问摘要审计、ephemeral handle、retention gate、
  DELETE_PENDING 与 cryptographic tombstone。
- Human release gate: 真实 KMS/object IAM、raw-reader 角色、retention policy 和删除演练待批准。

### Outcome

把 fake object/KMS 替换为 provider ports 的完整实现，交付对象不可变写、DEK/KEK 信封加密、字段级授权读取、访问审计、留存、Hold、删除状态机和墓碑。

### Trace

FR-09、FR-17、FR-21；NFR-01、NFR-07、NFR-08、NFR-09；IMP-D-010、IMP-D-013；AC-07、AC-12、AC-15；G-01、G-09。

### Ownership

- AI：provider adapters、journal recovery、RBAC hooks、retention worker、故障测试。
- Human：配置真实 KMS/IAM/retention policy，批准删除演练和原始读取角色。

### Changes

- 对象 conditional put，service IAM 拒绝覆盖；每 Attempt 独立 DEK。
- raw reader 是独立服务角色，不向 Agent 返回 locator/key refs。
- 模型可见 ToolMessage 仅返回 fragment handle/digest；正文只在当前激活临时注入，完成或崩溃后销毁。
- KMS/对象/DB 非原子窗口用 raw ingest journal 恢复。
- active case/review/asset dependency/Hold 阻止删除。
- 删除对象和密钥材料后写不可逆墓碑；部分失败保持 DELETE_PENDING。

### Acceptance

- 无原始读取权限但有资产审批权的用户仍被拒绝。
- KMS 不可用不降级为明文；evidence-review 可明确阻塞。
- crash-after-upload-before-receipt 可恢复关联或安全清理，不丢失已知 Attempt 审计。
- Hold 生效期间 retention sweep 不删除；删除后无法解密且墓碑完整。
- Postgres checkpointer、LangSmith/OTel trace、审计 payload 与 working summary 扫描均无 raw 正文；崩溃后重新读取产生新的受审计 handle。

### Verify

```powershell
uv run pytest tests/integration/test_envelope_encryption.py tests/integration/test_raw_rbac.py
uv run pytest tests/fault/test_raw_ingest_windows.py tests/e2e/test_retention_hold_delete.py
```

### Rollback

停止 retention/delete worker，保留对象；不得回退为未加密写入。Provider 故障时关闭新查询和原始读取，已提交规范事实继续只读。

## T-008: 全量验收、Shadow 与自动升级 Gate

### Build Status

- Status: `automated implementation complete; human release gates pending`（2026-08-11）
- Evidence: 130/130 全量测试通过（含真实 PostgreSQL），Ruff、BasedPyright、合同 Schema、
  no-close capability 与 release automated gates 全部 PASS；evidence bundle 已生成。
- Implemented: side-effect-free Shadow comparator/runbook、exact approved asset allowlist、
  autonomy policy pinning test、自动 Gate runner、SBOM/Schema/Prompt/migration/eval evidence bundle。
- Release semantics: 自动 Gate 通过不等于可上线；evidence manifest 固定
  `release_eligible=false`，直到模型阈值、预算、真实连接、KMS/IAM、角色、留存和自动升级
  allowlist 被授权流程签署。

### Outcome

完成 AC-01..AC-15、G-01..G-12、性能/成本基线、安全审计和 Shadow 运行手册；自动升级 feature flag 只允许通过 Gate 的批准资产版本，自治策略升级必须独立回归。

### Trace

全部 FR/NFR/AC；IMP-D-001..IMP-D-013。

### Ownership

- AI：补齐 E2E、故障、负载、Prompt eval、报表、runbook 和 release evidence bundle。
- Human：批准模型阈值、预算、真实连接、资产版本、审核角色、留存和自动升级开关。

### Changes

- 固定一套 known-good approved case、一套 unknown-platform candidate case、所有失败与注入 fixtures。
- 生成 release evidence：依赖 SBOM、Schema digest、Prompt bundle、eval 结果、迁移测试、权限枚举、成本/延迟。
- Shadow 比较系统报告与分析师判断，不发送外部升级。
- 为批准资产版本配置可撤销的 auto-escalation allowlist。
- 用两个 AutonomyPolicy 版本演练扩大模型语义动作；确认旧活动案件不热切换且安全不变量 Schema 无可配置入口。
- 对 Deep Agents adapter 做升级兼容测试，确保 Supervisor 四 Tool 与 phase Tool 投影不漂移。

### Acceptance

- 所有验收与 Gate 通过，无 P0/P1 安全或一致性缺陷。
- 模型结构成功率、绑定拒绝率、因果越界率、Token/延迟达到人批准阈值。
- Shadow 期间没有自动外部副作用；人工抽检能从报告回到 raw binding。
- 打开单个批准版本后只有它可自动升级；候选案件仍 Interrupt；自动关闭不可达。
- 重复 Wakeup、并发激活、旧 state Tool call、premature model stop 和原始正文泄漏测试全部 fail closed。

### Verify

```powershell
uv run pytest tests/contract tests/unit tests/integration tests/prompt_eval tests/fault tests/e2e
uv run python -m invst.release.verify_gates --all
uv run python -m invst.release.build_evidence_bundle
```

### Rollback

关闭 `AUTO_ESCALATION_ENABLED` 与新案件创建；保留在途案件和规范事实。对错误资产执行前向撤销，按 external outcome 状态人工核对未知升级。

## T-009: Deep Agents 本地调试演示接入

### Build Status

- Status: `done`（2026-08-11；项目 `.env` 的 active DeepSeek provider 已接入）
- Evidence: 140/140 全量测试通过（含真实 PostgreSQL）；LangGraph Agent Server 的
  Assistant 搜索、thread 创建与真实模型 run/wait 通过；模型目录和 32 Token 流式健康请求
  通过；固定版本 UI build 通过、lint 0 error，浏览器完成配置、发消息和接收回复。
- Implemented: `alert_tracing` graph export、UI thread 到 Supervisor/PostgreSQL case/subagent
  thread 的稳定映射、Wakeup 驱动短生命周期 Activation、
  auto/offline/DeepSeek/OpenAI 模式、OpenAI-compatible Tool 名编解码、流式传输、只读
  demo Gateway handlers、固定 UI commit、安装/启停脚本与文档。
- Boundary: 本任务仅增加本地调试适配，不改变生产调度、Canonical State、Tool authority、
  人工 Gate 或 `release_eligible=false` 语义。

### Outcome

提供可直接演示的 Deep Agents 前后端联调入口；无模型凭据时也能验证真实 harness、
LangGraph API、UI thread 和安全 Tool 投影；当前 `.env` 已完成真实模型推理验证。

### Trace

T-003 Deep Agent phase loop；T-008 框架升级兼容；G-01 精确 Tool 面；IMP-D-013
非持久化 raw 边界。该任务不新增上游业务行为或验收口径。

### Ownership

- AI：实现 graph adapter、离线模型、启动脚本、固定 UI 版本、自动与浏览器验证。
- Human：维护 `.env` 中模型 endpoint/key 的有效性；不得把密钥提交到仓库。
- Human Gate：当前 DeepSeek TLS 校验由 `.env` 关闭，仅批准本地演示；生产接入前必须启用。

### Acceptance

- `langgraph dev` 可加载 `alert_tracing`，标准 API 可创建 thread 并获得 AI 回复。
- UI 可配置 `http://127.0.0.1:2024` 与 Assistant ID `alert_tracing` 并完成消息往返。
- 模型可见工具严格等于 canonical phase 的 Gateway Tool 投影；第三方数据调用只由只读 Worker
  执行。Deep Agents 默认 `task`、文件、Shell、memory、内部 checkpointer 和 store 均不可达。
- 离线模式无需外部凭据；OpenAI 模式缺少模型名或 key 时启动即失败。
- auto 模式从 `.env` 选择 active provider；DeepSeek gateway 使用流式传输，线路 Tool 名恢复
  后仍由原始 `gateway.*` 防火墙校验。

### Verify

```powershell
.\scripts\setup-demo-ui.ps1
yarn --cwd .\.demo\deep-agents-ui build
.\scripts\start-demo.ps1 -NoBrowser
uv run pytest tests\integration\test_deep_agents_demo.py
```

### Rollback

运行 `.\scripts\stop-demo.ps1` 并移除本地忽略目录 `.demo/`；生产 harness 与调度路径无需迁移或回滚。

## T-010: 开源证据数据集调查演示

### Build Status

- Status: `done`（2026-08-11）
- Evidence: Splunk `attack_data` 的 `First Time Windows Service` 数据集固定到提交
  `4145e8b60fd8a3d44bc2170d1eb343fe7247387b`，按 Apache-2.0 使用；6 个下载文件均通过
  固定 SHA-256 与大小校验。4 类日志共 48,831 条记录，确定性归一化为 10 个
  `ObservedFact`、13 个图节点和 10 条边。
- Runtime: 标准 LangGraph API 和 Deep Agents UI 均通过真实 DeepSeek 模型完成调查。验收
  thread `019fefb2-2391-7781-996f-4899dd2ae81c` 经历 3 次 Activation、2 个 PostgreSQL
  Round、2 个 QueryAction/Attempt/Receipt、2 次 `ROUND_BARRIER` Wakeup 和 10 次真实模型
  调用；415.2 秒后由 Verifier 生效终态。
- Regression: 140/140 全量测试、Ruff、basedpyright、Schema、无 close capability 与自动发布
  Gate 全部通过；后续 T-011 回归扩展为 143/143。人工 Gate 仍为 `PENDING`，
  `release_eligible=false`。

### Outcome

把公开 attack-range Windows 事件日志作为两个有界只读查询轮次接入规范调查流，重建
`Example Service` 未加引号服务路径执行链。每轮独立保存 QueryAttempt、raw object、Receipt、
Wakeup 与 commit；至少两轮提交前确定性拒绝结论。该结果只能证明公开模拟数据中的行为，不代表
真实入侵、初始访问、恶意载荷执行、长期持久化或生产环境安全结论。

### Trace

FR-01、FR-02、FR-07、FR-08、FR-09、FR-10、FR-12、FR-13、FR-19、FR-21；
NFR-01、NFR-02、NFR-04、NFR-06；AC-06、AC-07、AC-08、AC-10、AC-13、AC-15；
ADR-02、ADR-05；T-003 动态 Gateway；T-004 Query/Receipt/Wakeup；T-009 API/UI 演示。

### Ownership

- AI：实现固定版本下载校验、确定性解析、事实/图投影、Gateway/UI 文件接入与自动验证。
- Human：更新数据集版本前复核许可证、上游提交、文件哈希和映射规则。
- Human Gate：生产数据源、真实案件预算、KMS/IAM、数据保留和模型质量阈值仍需另行批准。

### Acceptance

- 缓存缺失或任一文件大小/SHA-256 不匹配时 fail closed，不向模型提供半可信快照。
- 每个 `ObservedFact` 绑定源文件、提交、SHA-256、EventRecordID、行号与字段路径。
- 至少两个 Round 均为 `COMMITTED` 且各有独立 Receipt 前，`request_conclusion` fail closed。
- 每个屏障通过持久 `ROUND_BARRIER` Wakeup 恢复同一 case/subagent thread 的新 Activation。
- provider timeout 只让出当前 Activation 并创建 `RETRY` Wakeup，不丢失规范状态。
- 模型只看到 phase-scoped Gateway Tool；数据集文件系统、Shell 和任意子 Agent 均不可达。
- UI 显示 Activation/Round/Receipt/模型调用计数、跨轮执行链、证据限制和 4 份证据文件。
- 公开数据集与生产数据严格区分；本任务不改变生产 Canonical State 或发布资格。

### Verify

```powershell
.\scripts\setup-demo-dataset.ps1
.\scripts\start-demo.ps1 -NoBrowser
uv run pytest tests
uv run ruff check src tests
uv run basedpyright
uv run python -m invst.release.verify_gates --all
```

### Rollback

停止演示并移除忽略目录 `.demo/datasets/splunk-first-time-windows-service/`。数据集接入是本地
只读投影，生产存储、案件状态和 Tool authority 均无需迁移或回滚。

## T-011: Deep Agents UI 多轮流式可观测适配

### Build Status

- Status: `done`（2026-08-11）
- Evidence: 外层 LangGraph 在离线 PostgreSQL E2E 中稳定产生 7 个更新：
  `start_investigation → activation → worker → activation → worker → activation → finalize`；
  143/143 全量测试、Ruff 和 basedpyright 通过。浏览器在最终报告形成前已显示 Task/Case、
  Activation 1、QueryAction、QueryAttempt、Receipt、5 条记录与 `ROUND_BARRIER`。
- Boundary: UI 只接收脱敏控制元数据、规范对象 ID、状态版本和计数；不包含 raw object locator、
  wrapped key、原始正文或模型 reasoning content。PostgreSQL 仍是唯一案件事实源。

### Outcome

把原先单一阻塞 `run_activation` 节点拆为可恢复的 Supervisor start、单次 Activation、
case-scoped Worker 和 report finalize 节点，并用条件边跨两个 Receipt/Wakeup 循环。每个节点完成后
追加进度消息、结构化 `progress` 事件并推进 UI Tasks；同步数据库/模型工作放入线程，避免阻塞
LangGraph API 事件循环。

### Trace

FR-02、FR-08、FR-19、FR-21；NFR-01、NFR-04、NFR-06、NFR-11；AC-08、AC-10、AC-15；
ADR-02、ADR-05；IMP-D-003；T-009 API/UI、T-010 两轮数据集调查。

### Acceptance

- UI 在最终报告前依次看到案件建立、Activation、QueryAction/Attempt、Receipt/Wakeup、证据审阅、
  第二轮与结论状态，不再只显示 `Running...`。
- 外层 `progress` 事件具有稳定 kind 和 canonical IDs，Tasks 面板从 1/7 推进到全部完成。
- Worker 领取 QueryAction 时按 `case_id` 隔离，不能消费其他 UI thread 的待执行动作。
- thinking-mode provider 的 `reasoning_content` 只在内部模型调用间回传，不进入外层 state/UI。
- timeout、连接错误、限流和 provider 5xx 转为 `RETRY` Wakeup；合同 4xx 保持 fail closed。

### Verify

```powershell
$env:INVST_TEST_POSTGRES_DSN = "postgresql://invst:invst-dev-only@127.0.0.1:5432/invst"
$env:INVST_DEMO_MODE = "offline"
uv run pytest tests
uv run ruff check src tests
uv run basedpyright
```

### Rollback

恢复 T-010 的单节点 demo graph；规范 Case、Round、QueryAction、Receipt、Wakeup 和报告无需迁移，
但 UI 将再次只能在全案完成后看到最终输出。

## T-012: 生产编排、预算与发布门收敛

### Build Status

- Status: `done`（2026-08-11）
- Evidence: PostgreSQL 17 实测 162/162；Ruff、basedpyright、Schema snapshot 与
  no-close capability check 通过。
- Boundary: 不扩大模型权限，不自动批准任何人类 Gate；无签名时发布状态仍为 `PENDING`。

### Outcome

消除 demo 与生产 application 的两套激活编排；`ActivationScheduler` 现在领取 Wakeup、路由四个
可推理 phase、调用 `DeepAgentActivationRunner`、处理 retry、写边界 Checkpoint 与 activation
Token usage。Gateway 可执行实例必须覆盖声明可达的 handler，缺失项构造期和运行期均 fail closed。
QueryWorker 在外部调用前预留 calls/rows/bytes/cost，调用后按实际用量结算；Receipt 事务写入 raw
ingest journal。发布资格由自动 Gate 与 Ed25519 人类签署共同推导，不再硬编码。

### Trace

FR-02、FR-07、FR-08、FR-21；NFR-01、NFR-04、NFR-05、NFR-06、NFR-11；ADR-02、ADR-05；
IMP-D-002、IMP-D-003、IMP-D-004、IMP-D-006、IMP-D-011；T-003、T-004、T-007、T-008、T-011。

### Acceptance

- `demo/multiround.py` 不再直接 claim Wakeup 或调用 Runner；真实多阶段入口位于 application scheduler。
- Runtime 注入通过导出的 `RuntimeTaskEnvelope.v1` 校验，phase/version/budget 每次模型调用刷新。
- Gateway handler 覆盖不完整时启动失败，永不返回静态 `accepted=true`。
- contracts Tool 投影与 domain allowed-action 表逐 phase 一一对应并由合同测试锁定。
- 模型审计读取 provider usage metadata，activation 持久化 input/output/total tokens。
- QueryWorker 预算不足时不发起外部调用，成功/失败调用均结算已发生的用量。
- Receipt 同事务写 `raw_ingest_journal=RECEIPT_LINKED`，只保留恢复引用和 locator 摘要。
- 受控 raw fragment 读取写入 selector/field path 摘要化 access audit；未读取时不伪造访问记录。
- 只有 release material 摘要、六项人类 Gate 和 Ed25519 签名全部吻合时才可 `release_eligible=true`。

### Verify

```powershell
$env:INVST_TEST_POSTGRES_DSN = "postgresql://..."
uv run pytest tests -q
uv run ruff check src tests
uv run basedpyright
uv run python -m invst.contracts.export --check
uv run python -m invst.tools.assert_no_close_capability
uv run python -m invst.release.verify_gates --all
```

### Rollback

可把 demo 重新接回手工编排并将 QueryWorker budget controller 替换为旧构造，但会重新引入截图所述
生产漂移，因此只允许作为本地诊断回退。签名文件和私钥不进入仓库；删除签名配置会安全回到
`human_status=PENDING`、`release_eligible=false`。

## T-013: Canonical investigation persistence, unknown-evidence evaluation, and atomic budgets

### Build Status

- Status: `done`（2026-08-12；provider-backed quality gate remains pending）
- Evidence: PostgreSQL 18 migrations and the complete suite pass with PostgreSQL mandatory;
  Ruff, BasedPyright, schema snapshots, no-close check, and automated release gates pass.
- Provider evidence: `unknown-evidence-latest.json` records the current upstream
  `403 SUBSCRIPTION_NOT_FOUND` as `ERROR`; it is not treated as a model-quality pass.

### Outcome

The Host no longer supplies Intent, evidence-review, or conclusion templates. The model must read
canonical state and bounded raw Receipt fragments, propose platform-neutral Intent, provide exact
RawBindings, and select its own connected conclusion path. Hidden scenario truth is used only after
the run for precision/recall evaluation. PostgreSQL now persists InvestigationIntent and compile
records, EvidenceReviewBatch, Hypothesis, ConclusionCandidate/Attempt, ModelInvocationAudit, and a
complete immutable `investigation-tree.v1` document for each commit.

QueryAction creation now reserves calls/rows/bytes/cost atomically in the same transaction across
Deployment, Case, Round, and Action accounts. Wakeup-to-Activation creation similarly reserves
Token and wall-time budgets across Deployment, Case, and Activation accounts before model work.
Worker/Activation completion settles actual usage and releases the remainder. Retry and
non-retryable failures also settle reservations; non-retryable failures close the case as
`TERMINAL/BLOCKED` instead of leaving a RUNNING activation.

### Trace

FR-06, FR-08, FR-10, FR-12, FR-13, FR-21; ADR-08, ADR-10, ADR-11, ADR-12;
IMP-D-003, IMP-D-005, IMP-D-006, IMP-D-011; T-003, T-004, T-008, T-012.

### Acceptance

- Selecting a PostgreSQL test without `INVST_TEST_POSTGRES_DSN` is an explicit error, and the
  release test gate fails before running a silently reduced suite.
- Source and tests have zero Ruff and BasedPyright errors; all schema snapshots are current.
- Model-visible tasks and Gateway responses contain no Host-created Intent/evidence/conclusion
  answer template.
- Every admitted observation cites an existing Receipt selector, reachable field path, and matching
  raw-value digest; unbound candidates fail closed.
- Canonical PostgreSQL rows exist for Intent, compile, Review, Conclusion, Model Audit, and complete
  investigation-tree versions and remain tied to activation/model invocation IDs.
- QueryAction budget reservations exist before QueryAttempt/Worker execution; model Token and wall
  reservations exist before the first model call; all account invariants remain finite.
- The offline protocol fixture passes the hidden-truth evaluation. Provider-backed evaluation must
  separately pass after a valid provider subscription is supplied.

### Verify

```powershell
$env:INVST_TEST_POSTGRES_DSN = "postgresql://..."
$env:INVST_REQUIRE_POSTGRES_TESTS = "true"
uv run pytest -q
uv run ruff check src tests
uv run basedpyright
uv run python -m invst.contracts.export --check
uv run python -m invst.release.verify_gates --all
uv run python -m invst.release.unknown_evidence_eval
```

### Rollback

Stop new case creation and workers, preserve canonical/audit/budget rows, then roll application code
back without destructive migration rollback. Do not delete active or settled reservations; rebuild
summaries from the immutable ledger and investigation commits.

## Task Acceptance Summary / 任务验收总览

| Task | 最小可见结果 | 依赖 |
|---|---|---|
| T-001 | 可安装、可生成合同 Schema | 无 |
| T-002 | Main 委派、Agent 激活、Gateway 与 Wakeup fake 端到端 | T-001 |
| T-003 | 真正 Deep Agent phase loop + 动态 Tool + D-048 准入 | T-002 |
| T-004 | 预算收敛、至少一次查询和屏障恢复 | T-002；可与 T-003 后半并行 |
| T-005 | 未知平台候选 + 双决定审核 | T-003、T-004 |
| T-006 | Neo4j exact commit + fallback | T-002；可与 T-005 并行 |
| T-007 | 原始加密读取与生命周期 | T-004 |
| T-008 | 全 Gate、Shadow、受控自动升级 | T-005、T-006、T-007 |
| T-009 | 本地 Deep Agents API/UI 演示 | T-003、T-008 |
| T-010 | 固定开源数据集的证据调查演示 | T-003、T-009 |
| T-011 | UI 多轮节点流与脱敏进度事件 | T-009、T-010 |
| T-012 | application 编排、强制预算、raw journal 与签名发布门 | T-003、T-004、T-007、T-008、T-011 |
| T-013 | 未知证据评测、完整调查持久化与原子多层预算 | T-003、T-004、T-008、T-012 |

## Convergence Map / 收敛图

```mermaid
mindmap
  root((通用第三方告警溯源 · TASKS v0.3))
    ✅ 基础契约
      ✅ 锁定依赖、Agent/Gateway Schema、迁移与测试夹具
    ✅ Agent-owned 纵切
      ✅ Main 委派、Dispatch、Activation、Gateway 与报告
      ✅ 单写租约、Wakeup、边界 Checkpoint 和幂等恢复
    ✅ Deep Agent phase loop
      ✅ Core/SOP/phase Prompt 与动态 Tool 投影
      ✅ 原始片段临时注入和工作摘要隔离
    ✅ 预算与异步执行
      ✅ Intent 收敛、预算预留、查询租约、屏障 Wakeup
    ✅ 未知平台接入
      ✅ 候选资产、正式调查和双决定人工审核
    ✅ 持久化与投影
      ✅ 规范树图、Outbox、Neo4j fallback 与恢复
    ✅ 安全与生命周期
      ✅ KMS、原始读取审计、留存、Hold 和删除墓碑
    ✅ 收敛验证
      ✅ AC-01..15、G-01..12、自治策略和框架升级回归
    ✅ 本地演示接入
      ✅ LangGraph API、固定版本 UI、DeepSeek/OpenAI/离线模式与只读 Tool 投影
    ✅ 开源数据调查
      ✅ 固定提交与哈希、两轮 QueryAction/Receipt/Wakeup、跨轮验链与 UI trace
    ✅ UI 流式可观测
      ✅ 7 节点更新、Tasks 进度、case-scoped Worker 与 provider 恢复
    ✅ 生产路径收敛
      ✅ Application Scheduler、Gateway fail-closed、typed Envelope 与 Token usage
      ✅ Query budget、raw journal 和 Ed25519 人类发布签署
    ✅ 未知证据与规范审计
      ✅ Host 无答案模板、隐藏真值评测、Intent/Review/Conclusion/Model Audit 持久化
      ✅ QueryAction 与 Activation 执行前多层预算预留、失败结算与 PostgreSQL 强制基线
```

## Task Gate / 任务门

- 任务顺序从状态约束 Agent-owned 纵切逐步增加真实模型、通用接入、并发、治理、投影与数据保护。
- 每个任务都有验收、验证命令和非破坏性 rollback。
- 状态：`approved-for-build`。
