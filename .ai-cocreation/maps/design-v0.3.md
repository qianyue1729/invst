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
