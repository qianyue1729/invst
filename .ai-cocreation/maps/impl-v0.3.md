```mermaid
mindmap
  root((通用第三方告警溯源 · IMPL v0.3))
    ✅ 运行时骨架
      ✅ Supervisor Facade 异步启动独立 SubAgent thread
      ✅ 同一 Deep Agent 以有界 Activation 持有 SOP loop
      ✅ Wakeup 事件恢复，Checkpoint 只存控制引用与摘要
    ✅ Prompt Pack
      ✅ Core、SOP、phase contract、Runtime Envelope 四层组合
      ✅ phase 随规范状态动态加载并允许激活内连续决策
      ✅ 原始数据以可逆 JSON 不可信数据块注入
    ✅ Skill Pack
      ✅ 四个语义 Skill 是同一 SubAgent 的 phase contracts
      ✅ capability/planning/review/conclusion 各自最小权限
      ✅ AutonomyPolicy 固定每案可选动作和激活预算
    ✅ Tool Pack
      ✅ Main Agent 只有 start/check/list/report
      ✅ Gateway 按 phase 动态投影读与语义动作 Tool
      ✅ Host 注入版本/幂等，后端 Plane 不注入模型
    ✅ 数据与事务
      ✅ Dispatch、Activation、Wakeup、SOPDecision 持久审计
      ✅ QueryAction 预留预算与创建同事务
      ✅ 原始对象、Attempt 和 Receipt 不可变
      ✅ 树图版本和 Outbox 以 commit_id 原子提交
    ✅ 安全与可靠性
      ✅ 只读外部调用、信封加密、受审计解密
      ✅ Agent 单写租约、版本冲突与重复 Wakeup 去重
      ✅ 查询租约 Worker、至少一次尝试、首次有效成功规范化
      ✅ SYSTEM_CONSISTENCY 错误回滚并停止案件
    ✅ 交付与验证
      ✅ 先做单平台完整纵切再扩展候选接入
      ✅ 契约、故障注入、对抗提示和端到端验收
      ✅ 文档明确已接受的模型规范化风险
    ◆ 部署配置
      ◆ 精确模型、预算、重试、超时和留存值在环境配置锁定
```
