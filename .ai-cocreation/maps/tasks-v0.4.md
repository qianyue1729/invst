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
