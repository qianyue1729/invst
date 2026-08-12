```mermaid
mindmap
  root((通用第三方告警溯源 · DESIGN v0.4))
    ✅ Provider 基线
      ✅ Catalog 提供版本化结构化告警
      ✅ Query 只接受冻结且范围化的 QueryPlan
      ✅ 固定数据不固定轮次 路径或答案
    ✅ 职责与权力
      ✅ 前端只经 Workbench Facade 访问后端
      ✅ 模型只提交平台无关 Intent 和候选语义
      ✅ 只有 QueryWorker 调用 Provider query
      ✅ 确定性系统拥有编译 准入 提交与终态
    ✅ 独立模型评测
      ✅ 每次启动新 EvaluationRun Case 和 SubAgent thread
      ✅ 运行固定模型 Prompt 策略 Provider 与预算版本
      ✅ 真实模型失败关闭且不降级 offline
    ✅ 模型驱动闭环
      ✅ 当前树图驱动模型选择前沿与 Intent
      ✅ Provider 查询形成新 Receipt
      ✅ Receipt 审阅和原子 commit 驱动下一 Activation
      ✅ ConclusionVerifier 允许后才形成结论
    ✅ 真实动态工作台
      ✅ 规范 CaseEvent 展示 Activation Round Query Receipt
      ✅ 树图和报告按精确 commit 快照读取
      ✅ 断线按游标恢复且合成事件数为零
    ✅ 无泄漏评分
      ✅ 隐藏真值只在 Post-run Evaluation Plane
      ✅ 模型 Gateway compiler 与 Provider query 不可读取真值
      ✅ offline 回归与 provider 能力指标完全分开
    ⏸ 实现开放项
      ⏸ Catalog Query 与事件传输协议在 IMPL 锁定
      ⏸ 采样参数 重复次数 心跳与分页为可替换默认
```
