---
title: 为什么这样设计 Tool、Gateway 与持久化
version: "0.3"
date: 2026-08-10
status: current
source: specs/IMPL-tools.md v0.3
---

# 为什么这样设计 Tool、Gateway 与持久化

最新合同见 [DESIGN](../specs/DESIGN.md)、[Tool 合同](../specs/IMPL-tools.md) 与 [持久化合同](../specs/IMPL-persistence.md)。新版不是让 SubAgent 直接调用原来的 Orchestration Tool，而是在模型与后端之间增加一个状态感知 Gateway。

## 权力分层

```text
Main Agent
  -> Supervisor Plane

AlertTracing SubAgent
  -> State-aware Gateway
       -> Context Plane
       -> Orchestration Plane
       -> Execution Plane / Workers
       -> Governance-linked deterministic services
```

Execution 和 Governance 不由模型直接调用。Tool 按调用权和副作用分层，而不是按页面功能堆成一个菜单。

## 为什么 Main Agent 只有四个 Tool

Main Agent 可以：

- `start_alert_tracing`
- `check_alert_tracing`
- `list_alert_tracing`
- `get_alert_tracing_report`

Deep Agents 官方异步 SubAgent 默认还提供 update/cancel，但这会允许通用主 Agent 干预案件内部状态。首版通过 Supervisor Facade 隔离框架 API，不直接挂载默认 Tool 面。

Main Agent 返回稳定 `task_id`，状态展示每次从 canonical Case 读取；对话历史中的任务状态视为过期。它不能读取 raw、审批、取消案件或透传内部 Gateway Tool。

## 为什么 SubAgent 只看到 Gateway

SubAgent 需要的不只是只读上下文，它还需要提交 Intent、证据候选和结论候选来推动 SOP。如果只给 Context Tool，SOP 仍会落回外层图；如果直接给 ORC Tool，模型就能拼装底层副作用。

Gateway 提供语义级动作：

- 提交适配候选；
- 提交调查 Intent；
- 请求结论；
- 提交证据审阅；
- 提交结论候选。

一个语义 Tool 内部可以组合编译、预算、事务、准入、提交或验链，但模型不能选择这些内部步骤。

## 为什么 Tool 要动态投影

所有 Gateway Tool 可以在代码注册表中存在，但每次 model call 只暴露当前 phase 与 `allowed_actions` 的交集：

- ADAPTING：能力元数据 + 适配提交；
- PLANNING：树图读取 + Intent/结论请求；
- REVIEWING：限定 raw/语义 + 证据提交；
- CONCLUDING：树图读取 + 结论提交；
- QUERYING/VERIFYING：不运行模型。

Tool 执行前再次读取 PostgreSQL，检查 Agent 写租约、state version、phase、自治策略、权限和预算。动态 Tool 描述帮助模型，服务端复核才是安全边界。

## 为什么版本与幂等字段由 Host 注入

模型只填写语义 payload。`case_id`、`activation_id`、`expected_state_version`、actor、deadline 和 Tool call ID 由 wrapper 注入，业务幂等键由 Gateway 根据规范输入计算。

这样可以防止：

- 模型伪造其他案件或版本；
- Prompt 注入诱导扩大 scope；
- 重试时模型随意换幂等键；
- 两个并发激活同时推进同一 Case。

每个 Gateway 响应返回新的 phase/version/allowed actions 和 `CONTINUE|YIELD|TERMINAL|SUPERSEDED`。Agent 不需要猜测 Tool 是否产生了效果。

## 为什么仍保留 Context/Orchestration/Execution/Governance 后端

Gateway 是门面，不是把所有逻辑写进一个类：

- Context：精确 commit、限域读图、能力元数据和受审计 raw；
- Orchestration：Intent 编译、预算、动作、准入、提交、Verifier 和终态；
- Execution：QueryAction 租约、第三方只读调用、Receipt 和结算；
- Governance：人工决定、资产、Hold、raw 授权和删除。

后端合同仍可分别测试和替换，但不会成为模型的可组合权限。

## 为什么 intent-to-query 是独立 MCP

模型表达“还缺什么证据”，编译器决定“当前资产和平台怎样安全查询”。编译器固定处理 Tool、Schema、参数、只读证明、时间、权限和预算，返回 QueryPlan 或 typed refinement。

超预算时不创建 QueryAction；Agent 在同一 Activation 中给出更窄 Intent，编译器证明时间、实体、字段和结果规模没有变宽。确定性编译是可复现查询与原子预算的基础。

## 为什么 QueryAction、QueryAttempt、Receipt 分开

网络调用可能已发生但 Worker 在确认前崩溃：

- QueryAction 是逻辑查询和冻结计划；
- QueryAttempt 是每次真实调用；
- Receipt 是某次调用保存的不可变回执。

重试创建新 Attempt，所有真实调用计费。首个有效成功通过 CAS 成为规范 Receipt，后来成功只审计不重复入图。这依赖首版所有第三方能力严格只读。

## 为什么需要 AgentDispatch、Activation 和 Wakeup

Main task、案件和 SubAgent thread 不是同一个 ID，需要 `AgentDispatch` 稳定映射。每次物理运行由 `AgentActivation` 记录输入版本、租约、预算、让出原因和输出版本。

查询屏障、审批或恢复通过持久 `WakeupEvent` 至少一次投递，并按 case/kind/source/version 去重。同一案件同时只有一个写激活；重复候选会因租约或 state version 进入 `SUPERSEDED`。

这让“逻辑长期存在”不依赖一个永不退出的进程。

## 为什么 PostgreSQL 是规范状态和规范图

调查树、证据图、Case/SOP 状态、动作、预算和审计必须在一个事务边界内协调。如果树只在 PostgreSQL、图只在 Neo4j，会出现无法原子解释的双真相源。

PostgreSQL 因此保存规范树图与版本；每轮提交共享 `commit_id` 并写 Outbox。Neo4j 是可重建投影，只能返回请求 commit 的精确视图；投影缺失时回退 PostgreSQL，不能混读最新版本。

## 为什么原始响应在对象存储

每个 QueryAttempt 的原始响应作为不可变加密对象保存，Receipt 记录摘要、Schema、采集范围和记录索引。规范字段可以追溯到 Receipt、record selector、field path 和 digest，也能在资产升级后重新规范化而不再次查询。

每对象独立 DEK、部署范围 KEK 在外部 KMS/HSM。审批权不自动授予 raw 读取权；KMS 不可用时失败关闭。

## 为什么 raw 不能直接成为 Agent ToolMessage

普通 Agent ToolMessage 可能进入 Checkpoint 和 trace。RawEvidenceService 内部可返回正文，但 Gateway 对模型只持久临时 handle/digest，并通过进程内缓存与非持久 model request 临时注入正文。

激活结束、超时或崩溃后 handle 销毁；新激活重新授权读取。这样既保留非结构化语义分析，又不把敏感原始内容变成长期 Agent 记忆。

## 为什么 Checkpoint 只在 Activation 边界

AlertTracing 的持久 graph 是一个薄 activation wrapper。内部 Deep Agent loop 不逐步 Checkpoint；完成/让出后只保存控制引用与净化工作摘要。只有人工审核使用一个只携带 review 引用的边界 Interrupt；查询等待直接结束 run，由事件启动下一次 Activation。

激活中崩溃会重算模型步骤，但 Gateway 的 state version 与 effect key 保证业务不重复。相比逐 model/tool step 持久消息，这更符合“PostgreSQL 是唯一案件事实源”。

## 为什么预算在动作创建时预留、为什么轮次有屏障

并发动作如果执行前才检查预算，可能一起超额；所以整批可编译 Intent 在创建 Action 时原子预留。实际调用结算，未用额度释放，已发生调用不退款。

一轮多个 Action 全部终态后才进入 REVIEWING，并创建唯一 WakeupEvent。这样网络完成顺序不会决定事实版本，也不会让 Agent 在等待期间轮询。

## 为什么错误按范围分类

- ATTEMPT_LOCAL：真实调用尝试重试；
- ACTION_LOCAL：当前动作或语义 payload 失败；
- CAPABILITY_SCOPED：某能力相关分支阻塞；
- CASE_SCOPED：案件无法安全推进；
- SYSTEM_CONSISTENCY：规范状态或来源损坏，停止自动推进。

并发还使用 `STALE_STATE/LEASE_LOST/SUPERSEDED`，要求当前激活让出，不把版本冲突误当作案件失败。

## 现在明确不建设什么

首版不增加第二个调查 Agent、外部消息队列、代码沙箱、模型生成 Normalizer、复杂规则引擎、Neo4j 事实所有权、跨租户资产市场、自动关闭告警或第三方写操作。只有真实测量证明现有边界不足时，才通过上游重开引入。
