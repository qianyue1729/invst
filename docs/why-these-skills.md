---
title: 为什么仍然是这四个 phase Skill
version: "0.3"
date: 2026-08-10
status: current
source: specs/IMPL-skills.md v0.3
---

# 为什么仍然是这四个 phase Skill

具体合同见 [Skill 合同](../specs/IMPL-skills.md) 与 [Prompt 合同](../specs/IMPL-instructions.md)。方案 C 没有把四个 Skill 变成四个 Agent，而是把它们变成同一 AlertTracing SubAgent 的四个 phase contracts。

```text
ADAPTING   -> capability-adaptation
PLANNING   -> frontier-planning
REVIEWING  -> evidence-review
CONCLUDING -> case-conclusion
```

`QUERYING` 和 `VERIFYING` 不运行模型：前者等待只读 Worker，后者运行确定性 Verifier。

## 为什么 phase contract 仍然叫 Skill

每个 Skill 都有独立的语义目标、输入可信度、最小 Tool、结构化 payload、失败路由和评测集。它不是独立进程或独立记忆，而是同一 Agent 在特定规范阶段必须遵守的能力合同。

Gateway 推进 phase 后，下一次 model call 动态加载新 contract 和 Tool。同一 Activation 因此可以从 `PLANNING` 请求结论并继续进入 `CONCLUDING`，但不能在旧 planning Prompt 下调用结论 Tool。

## 1. `capability-adaptation`

首次接入最大的不确定性是平台能力与 Schema，而不是案件事实。该 Skill 读取 Tool 元数据、只读声明、Schema diff 和资产语义，提出：

- 能力解释；
- 字段语义候选；
- 声明式 query recipe；
- 适配与策略草案。

它不能读取业务数据或执行查询。若并入 planning，平台 Tool/字段容易泄漏进平台无关 Intent；若并入 evidence-review，又会把接入元数据和原始数据权限混在一起。

## 2. `frontier-planning`

该 Skill 负责开放世界的调查导航：选择哪个缺口值得补证、如何根据预算反馈缩窄 Intent、何时请求结论或放弃分支。

它只表达“需要什么证据”，不表达“用哪个 Tool 怎么查”。具体 Tool、字段、参数和预算由 intent-to-query 编译器与 Gateway 决定。预算耗尽、查询屏障和案件级阻塞不是模型选择。

## 3. `evidence-review`

第三方原始记录包含嵌套字段、命令行、URL、路径和平台枚举，需要模型做语义规范化。只有该 Skill 能在当前 ReviewBatch 和 Receipt 范围内读取原始片段。

风险通过三层限制：

1. 原始正文临时注入，不进入 Checkpoint、工作摘要或后续 phase；
2. 每个规范字段绑定 Receipt/record/path/digest；
3. Gateway 确定性校验后才准入 ObservedFact。

平台 verdict 进入 ExternalClaim，模型新增因果和恶意性判断进入 Hypothesis。该 Skill 可以提出候选，但不能写图。

## 4. `case-conclusion`

规划关注下一步，结论关注当前完整树图中哪条跨资产链最能解释案件。该 Skill 输出多个 EntryPathCandidate、主链排序、排除分支和缺口，只能引用固定 commit 已存在的实体、关系、ObservedFact 和 Receipt。

成功资格由 ConclusionVerifier 决定。Verifier 返回 typed failures 后，该 Skill 可以有限次重选已有事实，但不能创造边或修改证据图。

## 为什么 Intent 编译不是 Skill

Intent 到 Query 涉及 Tool、Schema、权限、参数、时间窗和成本。给定固定输入，它应该确定性返回 QueryPlan 或收敛反馈，因此实现为 Gateway 调用的 compiler MCP，而不是模型 Skill。

## 为什么事实准入、Verifier、审批不是 Skill

这些步骤分别改变事实资格、终态资格和治理责任，必须在相同输入下稳定并由明确主体授权：

- EvidenceAdmission：校验真实字段绑定和范围；
- ConclusionVerifier：校验连通、时间、身份、Receipt 和最低策略；
- Governance：记录授权人的不可变决定。

另一个模型意见不能替代这些 Gate。

## 为什么不增加 query/wait/report Skill

- 查询执行属于 Worker，不需要语义推理；
- 等待由 WakeupEvent 恢复，Agent 不应轮询；
- 正式报告由已验证结论、proof、查询和审批对象确定性渲染，不能重新解释事实。

## phase 最小权限

| Phase Skill | 可读 | 可提交 |
|---|---|---|
| capability-adaptation | capability/schema/asset semantics | adaptation candidate |
| frontier-planning | case snapshot/evidence subgraph | intents 或 conclusion request |
| evidence-review | 限定 raw fragment/asset semantics | evidence review candidate |
| case-conclusion | case snapshot/evidence subgraph | conclusion candidate |

“可提交”只表示能调用语义 Gateway Tool。模型始终不能直接调用 CTX/ORC/EXE/GOV 后端、第三方 MCP、数据库或通用状态迁移。

## 什么时候才增加或拆分 Skill

只有出现新的、可独立评测的语义职责或不同数据授权边界时才重开。例如不同证据域依法必须隔离，或自然语言报告形成独立用户结果。仅仅因为 Prompt 变长或模型变强，不构成增加 Agent/Skill 的理由；优先调整 phase contract 与 AutonomyPolicy。
