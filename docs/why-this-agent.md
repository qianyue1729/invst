---
title: 为什么是状态约束的 AlertTracing SubAgent
version: "0.3"
date: 2026-08-10
status: current
source: specs/DESIGN.md v0.3
---

# 为什么是状态约束的 AlertTracing SubAgent

最新结构合同见 [DESIGN](../specs/DESIGN.md) 与 [IMPL](../specs/IMPL.md)。本文解释为什么选择：

```text
Main Deep Agent
  -> AlertTracing SubAgent
       -> Agent-owned SOP loop
       -> state-aware Tool Gateway
       -> PostgreSQL canonical state machine
```

## 结论

告警溯源应该是主 Agent 可异步委派的专业子 Agent，而不是主 Agent 里的一组零散 Tool，也不是由 LangGraph 逐节点驱动的四次模型调用。

AlertTracing SubAgent 获得语义控制权：它可以在合法动作中决定适配、规划、收敛、补证、请求结论和修正结论。它不获得事实权和副作用权：规范状态、预算、查询、事实准入、审批和终态仍由 Gateway 与 PostgreSQL 控制。

一句话概括：**模型负责导航，Gateway 负责轨道，PostgreSQL 记录案件实际到达的位置。**

## 为什么要成为 Main Agent 的子 Agent

告警溯源通常持续多个查询轮次，还会等待第三方平台、人工审核或投影恢复。如果由 Main Agent 亲自执行：

- 主对话会被大量证据和中间调用污染；
- 主 Agent 必须长期占用一次调用或主动轮询；
- 原始数据更容易扩散到主 Agent 的通用上下文；
- 其他产品能力会与案件内部权限耦合。

独立 SubAgent thread 可以隔离专业 Prompt、Tool 和上下文。Main Agent 只拥有四项产品能力：启动、检查、列出任务和读取正式报告。它不能 update/cancel、审批、读取原始证据或调用内部 Gateway。

## 为什么 SOP 由 Agent 拥有

旧方案由 LangGraph 固定阶段顺序，模型只完成局部节点。这种方式容易审计，但会把未来模型不断增强的规划、自我修正和长程推理能力锁在很窄的调用里。

新方案让 SubAgent 在 `allowed_actions` 内选择下一步，例如：

- 当前是否需要能力适配；
- 哪个证据缺口信息价值最高；
- 编译反馈后怎样缩窄 Intent；
- 当前证据适合继续调查还是请求结论；
- 验链失败后应重选路径还是回到规划。

机械事件仍不交给模型：查询屏障、重试耗尽、预算结算、审批到达、一致性失败和终态生效由确定性系统处理。这样扩大的是语义自治，不是数据库或外部系统权限。

## 为什么不是完全自由的 Agent loop

完全自由的 Agent 同时决定方向、执行、记账、事实和终态，会形成无法独立验证的自证闭环。原始文本中的提示注入、Schema 误读或重复调用都可能直接变成业务效果。

状态约束通过三个机制切断这个闭环：

1. PostgreSQL 分层保存 Case 生命周期、SOP phase 和执行对象状态；
2. Gateway 根据规范状态动态投影 `allowed_actions` 和最小 Tool；
3. 每个写动作都做 state version、写租约、权限、预算和幂等校验。

模型没有通用 `set_phase`、数据库、外部 MCP、KMS、审批或终态 Tool。Prompt 解释边界，真正的权限来自 Tool 不可达和服务端复核。

## 为什么逻辑长期存在、物理有界激活

一个案件固定一个 SubAgent 身份和 thread，但不是一个常驻模型进程：

```text
Activation 1: 规划 -> 创建查询 -> YIELD
Activation 2: 查询完成 -> 证据审阅 -> 再规划 -> YIELD
Activation 3: 综合树图 -> 结论 -> TERMINAL
```

每次 Activation 有步骤、Token、Tool 和墙钟预算。遇到外部等待、人工等待、预算、版本冲突或租约丢失时结束；持久 WakeupEvent 恢复同一 thread。

这比常驻轮询节省资源并更容易恢复，也比每动作一次无状态模型调用保留更多连续推理空间。未来模型更强时，可以提高单次激活的自治深度，而不改变事实边界。

## 为什么 Checkpoint 不是 Agent 记忆数据库

持久 thread 只保存控制引用与可丢弃的 `AgentWorkingSummary`。完整树图、原始数据、审批和终态事实仍在 PostgreSQL/对象存储。

内部 Deep Agent model/tool loop 不逐步 Checkpoint；只在 Activation 边界保存净化摘要。激活中崩溃会重跑，但 Gateway 的版本和幂等键会吸收重复。摘要丢失时从规范状态重建，不影响案件正确性。

`evidence-review` 读取的原始正文更严格：ToolMessage 只持久一个临时句柄和摘要，正文通过非持久运行时值临时注入模型，激活结束即销毁。

## 为什么仍然只有一个调查推理 Agent

四个语义阶段共享同一案件目标、同一证据纪律和同一规范树图。把它们拆成四个自治 Agent 会增加消息归属、状态同步、冲突合并、预算分配和终止权问题，却不会增加独立事实域。

因此它们保留为同一 SubAgent 的四个 phase contracts：

- `capability-adaptation`
- `frontier-planning`
- `evidence-review`
- `case-conclusion`

查询并发由 QueryAction/Worker 实现，证明独立性由 ConclusionVerifier 实现；都不需要再造 Agent。

## LangGraph 现在负责什么

LangGraph/Deep Agents 负责 Agent runtime，而不拥有案件 SOP：

- Main Agent 与 SubAgent 的 thread/run；
- Tool-calling loop；
- Activation wrapper Checkpoint；
- 异步任务与恢复入口；
- 只携带审核引用的人工 Interrupt；查询等待则结束 run 并由事件恢复。

PostgreSQL/Gateway 负责业务状态和合法迁移。这样不会出现“LangGraph 图认为在 REVIEWING，但数据库认为在 QUERYING”的双重控制面。

## 怎样适应未来模型发展

模型能力扩展通过版本化 `AutonomyPolicyVersion` 完成。它固定每案可选语义动作、phase contracts、模型/Prompt 和激活预算。新模型通过回归、安全、恢复和成本评测后，可以获得更多语义选择；活动案件不热切换。

以下边界不随模型能力放宽：

- 第三方调用只读；
- ObservedFact 必须有真实来源绑定；
- 原始证据最小授权；
- 候选模式人工审批；
- ConclusionVerifier 的证明资格；
- 外部副作用幂等和审计。

## 何时才应再拆 Agent

只有出现独立事实域、独立授权主体、独立生命周期或经评测的并行语义收益时才重开，例如：能力适配成为跨案件资产工程服务，或不同证据域依法不能由同一 Agent 读取。否则新增 Agent 只是新增协议和失败面。
