```mermaid
mindmap
  root((通用第三方告警溯源 · IMPL v0.4))
    ✅ 共享 Pydantic 合同
      ✅ ProviderAlertDescriptor 与 ProviderBaselineVersion
      ✅ InvestigationIntent 与 IntentCompilationResult
      ✅ FrozenProviderQueryPlan
      ✅ EvaluationRun CaseEvent EvaluationValidity
    ✅ 安全约束
      ✅ extra forbid 与版本化摘要
      ✅ Provider 参数保留键递归拒绝
      ✅ CaseEvent 只含脱敏规范引用
    ✅ 评测有效性
      ✅ 真实模型调用为必要条件
      ✅ offline 与 replay 不具备能力指标资格
      ✅ 隐藏真值泄漏立即 INVALID
    ✅ Schema 与验证
      ✅ 八份新 snapshots
      ✅ 合同测试与禁止字段检查
      ✅ Ruff BasedPyright Schema check
    ⏸ 后续实现
      ⏸ Provider catalog query 业务逻辑
      ⏸ Agent runtime 接线
      ⏸ 数据库表与迁移
```
