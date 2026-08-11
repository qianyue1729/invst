```mermaid
mindmap
  root((通用第三方告警溯源 · DESIGN v0.2))
    ✅ Agent 架构
      ✅ LangGraph 确定性编排加一个逻辑 Deep Agent
      ✅ 四个无状态 Skill 分别负责接入、规划、证据与结论
      ✅ 调查树和证据图是唯一案件事实源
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
      ✅ PostgreSQL 保存规范树图、版本与审计
      ✅ Neo4j 是按 commit_id 读取的可重建投影
      ✅ 对象存储保存 KMS 信封加密的不可变原始响应
    ✅ 权限与治理
      ✅ Context、Orchestration、Execution、Governance 四个 Tool Plane
      ✅ Agent 无 Shell、文件写入、通用 MCP 和治理权
      ✅ 一次 Interrupt 提交两个独立人工决定
    ✅ 资产生命周期
      ✅ 候选工作副本可原地覆盖且不保留候选历史
      ✅ 批准后冻结版本并供后续案件全局加载
      ✅ 撤销只阻止新案件，活动案件保持版本固定
    ⏸ 实现期替换点
      ⏸ 精确包版本、模型、配额与留存值由 IMPL 锁定
```
