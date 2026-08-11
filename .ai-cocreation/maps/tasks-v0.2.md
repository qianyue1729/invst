```mermaid
mindmap
  root((通用第三方告警溯源 · TASKS v0.2))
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
```
