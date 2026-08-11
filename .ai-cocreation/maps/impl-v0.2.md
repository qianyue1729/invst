```mermaid
mindmap
  root((通用第三方告警溯源 · IMPL v0.2))
    ✅ 运行时骨架
      ✅ 一个 case 一个 LangGraph thread
      ✅ 确定性节点调用同一个 Deep Agent 的四个 Skill
      ✅ Checkpoint 只保存控制状态和业务引用
    ✅ Prompt Pack
      ✅ Core Policy、Skill Contract、Runtime Envelope 三层组合
      ✅ 所有 Skill 使用结构化输出和有限修正
      ✅ 原始数据以可逆 JSON 不可信数据块注入
    ✅ Skill Pack
      ✅ capability-adaptation 仅元数据接入
      ✅ frontier-planning 输出 Intent 或结论请求
      ✅ evidence-review 规范化，case-conclusion 选取验证链
    ✅ Tool Pack
      ✅ Agent 只获得按 Skill 裁剪的 Context Tools
      ✅ 编排、执行和治理接口不注入模型
      ✅ 所有写接口具有幂等键、审计主体和错误类型
    ✅ 数据与事务
      ✅ QueryAction 预留预算与创建同事务
      ✅ 原始对象、Attempt 和 Receipt 不可变
      ✅ 树图版本和 Outbox 以 commit_id 原子提交
    ✅ 安全与可靠性
      ✅ 只读外部调用、信封加密、受审计解密
      ✅ 租约 Worker、至少一次尝试、首次有效成功规范化
      ✅ SYSTEM_CONSISTENCY 错误回滚并停止案件
    ✅ 交付与验证
      ✅ 先做单平台完整纵切再扩展候选接入
      ✅ 契约、故障注入、对抗提示和端到端验收
      ✅ 文档明确已接受的模型规范化风险
    ◆ 部署配置
      ◆ 精确模型、预算、重试、超时和留存值在环境配置锁定
```
