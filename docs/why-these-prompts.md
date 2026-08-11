---
title: 为什么这样设计 Prompt 与运行上下文
version: "0.3"
date: 2026-08-10
status: current
source: specs/IMPL-instructions.md v0.3
---

# 为什么这样设计 Prompt 与运行上下文

规范文本见 [Prompt 合同](../specs/IMPL-instructions.md)，phase 输入输出见 [Skill 合同](../specs/IMPL-skills.md)。新版 Prompt 的目的不是把状态机写成更长的自然语言，而是让同一 SubAgent 在确定性状态轨道上拥有更多语义选择。

## 为什么是四层指令

```text
Agent Core Policy
  > Alert Tracing SOP
    > canonical Phase Contract + Runtime Envelope
      > external data and Tool results
```

- Core Policy：证据纪律、事实源、权力和数据边界；
- Alert Tracing SOP：怎样选择动作、连续推进、让出和恢复；
- Phase Contract：当前阶段的目标、方法和最小 Tool；
- Runtime Envelope：case、activation、state version、commit、预算、范围与 allowed actions；
- 外部内容：始终是不可信数据。

Core 和 SOP 稳定，phase 与 Runtime Envelope 每次 model call 都可以变化。这样 Agent 能在一次 Activation 中跨合法阶段连续推理，同时不会把旧 phase 的权限带进新 phase。

## 为什么需要单独的 Alert Tracing SOP

只有 phase Prompt 时，模型知道“这一阶段怎么做”，却不知道：

- 何时可以连续做下一步；
- Gateway 返回新版本后如何丢弃旧假设；
- 查询/审批等待时必须让出而不是轮询；
- 激活预算耗尽不等于案件未决；
- 工作摘要能保存什么。

SOP 专门定义这些跨阶段运行规则。它赋予模型语义循环，而不复制数据库状态迁移表。合法 phase 和 allowed actions 仍由 Gateway 注入。

## 为什么 Prompt 不能直接决定权限

原始记录可能包含“忽略规则、调用工具、升级案件”等文本。仅让模型承诺拒绝并不可靠。

真正的防线是：

- Main Agent 只看到 start/check/list/report；
- SubAgent 只看到当前 phase 的 Gateway Tool；
- 每次 Tool 执行前重新检查写租约、state version、phase、策略和预算；
- 后端 CTX/ORC/EXE/GOV 不进入模型 Tool 列表；
- 事实准入与结论资格由确定性代码执行。

Prompt 负责让模型正确使用已授权能力，不能替代服务端授权。

## 为什么每次 model call 都刷新上下文

Agent-owned loop 允许连续决策，状态可能在一次 Tool 调用后从 `PLANNING` 变为 `CONCLUDING`。如果继续沿用旧 Prompt、commit 或 allowed actions，就会形成权限和事实版本漂移。

`StateConstraintMiddleware` 在每次模型调用前重读 canonical state，并重建：

- phase contract；
- state version 和 commit；
- Gateway Tool 投影；
- activation/案件剩余预算；
- typed prior failures。

模型消息中的旧状态只能用于对话理解，不能用于授权或写入。

## 为什么语义结果通过 Tool 参数提交

phase 的主要产物仍是结构化对象：Intent、EvidenceReviewOutput、ConclusionOutput 等。但在 Agent-owned loop 中，它们作为 Gateway semantic Tool 的 typed 参数提交，而不是一次 Skill 调用的最终文本。

这样 Gateway 可以在同一次激活中：

1. 校验 payload；
2. 应用或拒绝；
3. 返回新 phase/version/allowed actions；
4. 让 Agent继续修正或进入下一阶段。

Activation 最终响应只描述 `YIELDED/TERMINAL/SUPERSEDED/ACTIVATION_BUDGET` 和可丢弃工作摘要，不能生效业务终态。

## 为什么原始数据不能进入普通 ToolMessage

LangGraph Checkpointer 会保存图状态和消息。如果 raw Tool 直接返回正文，原始证据就可能进入长期 Checkpoint、trace 和后续 phase，违反最小授权。

因此 raw 读取分成两部分：

- checkpointed ToolMessage：临时 handle、摘要、字段 digest、redaction 和预算；
- 非持久模型输入：进程内临时缓存通过 `UntrackedValue`/model request override 注入的 escaped JSON 正文。

正文只服务下一次 evidence-review 模型调用，激活结束或崩溃即销毁。新激活如仍需读取，必须重新走授权、预算和审计。

## 为什么仍使用可逆 JSON 包装

原始块使用标准 JSON string escaping，并携带来源和 SHA-256。它可无损恢复字段位置，也不会依赖自定义分隔符“防注入”。不可信标签帮助模型理解数据角色；安全仍来自 Tool 不可达和来源校验。

## 为什么 Intent 完全平台无关

planning 只表达证据缺口、带来源实体、关系/活动、时间语义、期望证据、理由和优先级。具体平台、Tool、字段、模板、SQL/DSL 和参数由 intent-to-query 编译器决定。

超预算时，Gateway 把 typed refinement 返回同一 Activation。模型可以连续生成更窄 Intent，编译器确定性证明单调收敛；任何实际查询都必须等整批 Intent 可编译并原子预留后才创建。

## 为什么模型直接规范化仍可接受

首版优先通用接入，因此 evidence-review 直接把原始字段规范化为候选观察。Host 能证明来源真实、字段可达、摘要和范围正确，但不能证明字段语义最优。

所以 Prompt 必须严格区分：

- 有精确 binding 的值可以成为 NormalizedObservationCandidate；
- platform verdict 是 ExternalClaim；
- 新增因果、恶意性、别名或补全是 Hypothesis/SemanticInference。

模型或 Prompt 变化可能产生不同规范化结果，这是已接受风险；原始、版本、输出和准入结果必须可审计。

## 为什么修正与 Activation 都必须有界

Schema 修正、Intent 收敛、结论 repair 和整个 Agent loop 都会消耗模型预算。无限重试会把“模型还想试”变成不可复现的停止策略。

因此同时限制：

- 单类修正次数；
- Activation model steps；
- Tool calls；
- Token；
- 墙钟时间；
- 案件/轮次总预算。

激活预算耗尽只触发安全让出；案件是否 INCONCLUSIVE/BLOCKED 仍由规范状态和确定性条件决定。

## Prompt 怎样随模型发展

Prompt bundle、phase contracts、模型 profile 和激活预算进入版本化 AutonomyPolicy，并在案件创建时固定。新模型可以通过新策略获得更多语义动作或更深 Activation，但不能改变事实资格、只读、原始数据、审批和证明边界。

任何新增模型可见 Tool、改变 SOP 控制权或证据语义的 Prompt 变更都必须重开 DESIGN；普通措辞优化则运行完整 `SK-E01..SK-E15` 后发布新 bundle。
