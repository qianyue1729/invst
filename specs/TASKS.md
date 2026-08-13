---
title: 完全端到端自主调查实现任务
artifact: TASKS
version: "0.4"
status: approved-for-build
date: 2026-08-13
spec: SPEC.md v0.4
design: DESIGN.md v0.4
impl: IMPL.md v0.4
---

# TASKS：完全端到端自主调查

本任务集只维护 v0.4 当前与后续纵向切片。v0.3 的 T-001..T-013 已完成工程骨架、Agent/Gateway、预算、持久化、数据保护、演示和未知证据评测，保留在 Git 历史与既有测试中；它们不是 provider-backed 完全自主调查已经完成的证明。

共同红线：provider-backed 模式不得预置 evidence round/curated frontier、预置查询或 QueryPlan、预期/排除 observation_ref、隐藏路径/真值或 offline fallback。offline regression 和 historical replay 必须物理/配置隔离并永不进入能力指标。

## T-014: 冻结 v0.4 自主调查合同

- Status: `done`（2026-08-13）
- Type: AFK；文档收敛使用已完成 HITL Gate
- Upstream: FR-05、FR-06、FR-22..FR-25、NFR-13、NFR-14、AC-16..AC-19、ADR-18..ADR-20、IMP-D-014..IMP-D-016
- Blocked by: none；用户已确认 DESIGN/IMPL/TASKS 候选收敛图
- Scope: 更新 DESIGN 与全部 IMPL 分册到 v0.4；定义八个共享 closed-world Pydantic 合同、递归 provider 禁止键、独立 Schema snapshots 与合同测试；更新协作 Gate。
- Out of scope: Provider catalog/query 业务实现、Agent runtime 接线、数据库迁移/Repository、Workbench UI 和业务 E2E。
- Expected files: `specs/DESIGN.md`、`specs/IMPL*.md`、本文件、`src/invst/contracts/autonomy.py`、合同 export/tests、八份 snapshots 与 `.ai-cocreation` Gate/地图。该切片跨越约 20 个文件是因为一个文档 Gate 和八个公开 Schema 必须原子对账；不包含业务层文件。
- Evidence: 96 项合同测试通过；Schema snapshot check、Ruff、BasedPyright 通过；DESIGN/IMPL/TASKS 三个确定性文档 validator 均为 VALID。
- Acceptance:
  - [x] DESIGN、IMPL、TASKS v0.4 的状态和收敛图与用户确认结果一致。
  - [x] `ProviderAlertDescriptor`、`ProviderBaselineVersion`、`InvestigationIntent`、`IntentCompilationResult`、`FrozenProviderQueryPlan`、`EvaluationRun`、`CaseEvent`、`EvaluationValidity` 可 round-trip、拒绝未知字段并从公共 contracts 包导入。
  - [x] FrozenProviderQueryPlan 与 ExternalClaim 扩展属性递归拒绝预置轮次/查询/observation ref/隐藏路径/fallback。
  - [x] VALID 评测必须有真实 provider-backed 模型调用，且无 fallback、真值泄漏和配置漂移。
  - [x] CaseEvent Schema 不含 raw payload、messages、reasoning 或 arbitrary payload。
  - [x] 没有 Provider、Agent runtime 或数据库业务逻辑变更。
- Verify:
  - [x] `uv run pytest tests/contract`
  - [x] `uv run python -m invst.contracts.export --check`
  - [x] `uv run ruff check src tests`
  - [x] `uv run basedpyright`
  - [x] `<co-create-projects-skill-root>/scripts/validate_design_docs.py --stage design --spec specs/SPEC.md --design specs/DESIGN.md`
  - [x] `<co-create-implementation-skill-root>/scripts/validate_impl_docs.py --stage tasks --spec specs/SPEC.md --design specs/DESIGN.md --impl specs/IMPL.md --tasks specs/TASKS.md`
- Rollback: 独立回退本切片 commit；八份新 snapshots、共享合同和 v0.4 文档一起撤销，不修改任何业务数据或迁移。

## T-015: Provider 目录到范围化独立启动

- Status: `done`（2026-08-13）
- Type: AFK；真实 Provider 配置为 HITL release gate
- Upstream: FR-22、FR-25、AC-16、AC-17、AC-19、IMP-D-014..IMP-D-016
- Blocked by: T-014
- Scope: 用共享 Provider baseline/alert 合同实现 catalog、显式 start/re-evaluate、独立 EvaluationRun/Case，并从 descriptor 构造全部范围。
- Out of scope: 模型查询闭环、隐藏真值评分和生产自动升级。
- Expected files: Workbench application/API、Provider catalog port/adapter、启动 use case 和相应 contract/integration tests。
- Acceptance:
  - [x] 同告警重复启动产生不同 run/case；相同请求幂等键只去重一次启动。
  - [x] 前端/模型不能提交时间窗、初始实体、数据源或 capability 覆盖字段。
  - [x] baseline/descriptor 版本或摘要漂移以 CATALOG_STALE 拒绝，不加载默认场景。
  - [x] catalog 与启动路径中没有红线字段或隐藏评分引用。
- Verify:
  - [x] `uv run pytest tests/contract tests/integration -k "provider_catalog or evaluation_start"`
  - [x] `uv run python -m invst.contracts.export --check`
- Rollback: 关闭 provider-backed start feature flag；保留 v0.4 合同，不复用已创建 Case 作为新运行。

## T-016: Intent 驱动的自主 Provider 查询闭环

- Status: `done`（2026-08-13）
- Type: AFK；模型/成本阈值为 HITL release gate
- Upstream: FR-05、FR-06、FR-07、FR-08、FR-23、NFR-01、NFR-02、NFR-05、NFR-13、AC-03、AC-04、AC-16、AC-17
- Blocked by: T-015
- Scope: 将模型现场 InvestigationIntent 编译为 FrozenProviderQueryPlan，由 QueryWorker 查询 Provider；新 Receipt/commit 驱动下一 Activation；删除 provider-backed 运行对预置路径的依赖。
- Out of scope: 删除隔离的 offline regression fixtures、数据库大改和 UI 视觉设计。
- Expected files: compiler、Provider query port/adapter、QueryWorker 接线、planning/runtime context 与故障/E2E tests。
- Acceptance:
  - [x] 每个 QueryAction 可追溯到本次模型 Intent 和 v0.4 编译结果。
  - [x] provider-backed runtime 不读取 `dataset_round/evidence_rounds`、预置 field query、预期/排除 observation_ref 或 hidden path。
  - [x] Intent 无匹配可得到真实 EMPTY/收敛结果，不切换固定答案。
  - [x] 模型错误或调用数为零使 EvaluationValidity INVALID，不运行 OfflineDemoChatModel。
- Verify:
  - [x] `uv run pytest tests/unit tests/integration tests/fault -k "intent or provider or query or fallback"`
  - [x] `uv run pytest tests/e2e -k "provider_backed_autonomous"`
- Rollback: 停止新 Provider QueryAction；完成已发生 Attempt 的 Receipt/预算结算；不得回切 curated runtime。

## T-017: CaseEvent 驱动的真实调查工作台

- Status: `done`（2026-08-13）
- Type: AFK
- Upstream: FR-24、NFR-14、AC-18、IMP-D-014、IMP-D-016
- Blocked by: T-015；可与 T-016 后半并行
- Scope: 规范 CaseEvent outbox/read model、游标续传、精确 commit 快照和工作台状态展示。
- Out of scope: 展示模型 reasoning、原始正文、合成动画或聊天式案件创建。
- Expected files: event producer/outbox、Workbench event/snapshot API、UI adapter 与 gap/reconnect tests。
- Acceptance:
  - [x] 每个展示步骤关联当前 run/case 的规范引用和版本。
  - [x] 断线、缺口和投影滞后显示真实状态并从精确快照校正。
  - [x] CaseEvent/前端 state 不含 raw payload、messages 或 reasoning。
  - [x] 合成事件计数恒为 0。
- Verify:
  - [x] `uv run pytest tests/contract tests/integration tests/e2e -k "case_event or workbench or event_stream"`
- Rollback: 停止事件流并回退为只读规范状态页；不伪造过程或删除已生成事件。

## T-018: Provider-backed 有效性与无泄漏 E2E Gate

- Status: `done`（2026-08-13；生产发布人工签核保持 PENDING）
- Type: HITL
- Upstream: NFR-13、NFR-14、AC-16..AC-19、G-13..G-15
- Blocked by: T-016、T-017
- Scope: 独立隐藏评分面、EvaluationValidity 终结、零调用/fallback/泄漏/配置漂移故障注入、同告警重复运行和完整 provider-backed E2E。
- Out of scope: 把公开数据集成绩外推为生产效果、自动批准发布或混合 offline/replay 指标。
- Expected files: evaluation service/adapter、release gate、fault/E2E suite 与审计报表。
- Acceptance:
  - [x] 隐藏评分材料对 Provider runtime、模型、Gateway、compiler 和 Worker 不可达。
  - [x] 两次同告警运行独立评分，并分别保留模型/Prompt/策略/预算摘要。
  - [x] 任一有效性红线触发 INVALID 且不进入能力指标。
  - [x] 人工确认模型质量、成本、Provider 配置和发布阈值后才允许 provider-backed release；当前实现正确保持该签核为 PENDING。
- Verify:
  - [x] `uv run pytest tests/contract tests/unit tests/integration tests/prompt_eval tests/fault tests/e2e`
  - [x] `uv run python -m invst.release.verify_gates --all`
- Rollback: 关闭评测发布资格；保留 Case 事实与无效运行审计，不用 offline 结果填补指标。

## Task Acceptance Summary / 任务验收总览

| Task | 最小可见结果 | 依赖 |
|---|---|---|
| T-014 | v0.4 文档、八个共享合同、snapshots 与静态 Gate | 已确认上游 |
| T-015 | Provider 告警目录到独立范围化 Case | T-014 |
| T-016 | 模型 Intent 到动态 Provider Receipt 的自主闭环 | T-015 |
| T-017 | 当前运行规范 CaseEvent 与精确快照工作台 | T-015；可并行 |
| T-018 | 无泄漏 provider-backed E2E 与有效性发布门 | T-016、T-017 |

## Convergence Map / 收敛图

```mermaid
mindmap
  root((完全端到端自主调查 · TASKS v0.4))
    ✅ 历史基线
      ✅ T-001..T-013 压缩为既有能力摘要
    ✅ T-014 合同前置
      ✅ 更新 DESIGN 与全部 IMPL 文档
      ✅ 定义八个共享 Pydantic 合同
      ✅ 更新 snapshots 与静态验证
      ✅ 不实现 Provider runtime 或数据库逻辑
    ✅ T-015 Provider 入口
      ✅ Catalog 与结构化范围化启动
    ✅ T-016 自主查询闭环
      ✅ Intent 编译 冻结计划 动态 Provider 查询
      ✅ 移除 provider-backed 预置路径
    ✅ T-017 运行与展示
      ✅ 独立 EvaluationRun 与规范 CaseEvent
    ✅ T-018 有效性 Gate
      ✅ 无泄漏评分 故障注入 Provider-backed E2E
```

## Task Gate / 任务门

- T-014..T-018 已完成实现与自动验收；provider-backed 生产发布仍必须取得独立人工签核。
- 任务按 Provider 入口 → 自主查询 → 真实展示 → 有效性 Gate 的纵向依赖完成，每片仍可独立验证和回滚。
- 用户于 2026-08-13 确认本收敛图；状态：`approved-for-build`。
