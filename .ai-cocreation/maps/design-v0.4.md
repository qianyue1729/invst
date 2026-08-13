```mermaid
mindmap
  root((通用第三方告警溯源 · DESIGN v0.4))
    ✅ Provider 基线
      ✅ Catalog 提供不可变结构化告警与授权范围
      ✅ Query 只接受当前 Intent 编译出的冻结计划
      ✅ 运行时基线不含隐藏评分材料
    ✅ 自主调查闭环
      ✅ 当前树图驱动模型提出 InvestigationIntent
      ✅ 新 Receipt 驱动下一次模型决策
      ✅ 确定性系统拥有执行 准入 提交与终态
    ✅ Provider-backed 禁止项
      ✅ 无预置 evidence round 或 curated frontier
      ✅ 无预置查询或预编译 QueryPlan
      ✅ 无预期 observation_ref 或隐藏路径
      ✅ 无 offline fallback 或旧报告替代
    ✅ 独立评测
      ✅ 每次启动新 EvaluationRun Case 与 thread
      ✅ Case 结果和 EvaluationValidity 正交
      ✅ 隐藏真值只在运行后评分面
    ✅ 真实展示
      ✅ CaseEvent 仅含规范引用和版本
      ✅ 树图与报告读取精确 commit 快照
      ✅ 断线显示等待或错误 不合成进度
```
