# Deep Agents 本地演示

该入口把 Invst 的受控 `AlertTracingHarness`、Supervisor、PostgreSQL 规范案件、Query Worker
与 Wakeup 驱动的 Activation 暴露为标准 LangGraph graph，供 `deep-agents-ui` 调试。它不授予
模型文件系统、Shell、通用子代理或自由记忆权限，也不改变 `release_eligible=false`。

## 一键启动

环境要求：Python 3.13、`uv`、Node.js、Yarn 1.x。

```powershell
.\scripts\start-demo.ps1
```

脚本会启动/校验本地 PostgreSQL、应用不可变迁移、检出并固定 UI 到 commit
`f6a4f34565b42688be06498031fc9351c152614e`，然后启动：

- LangGraph API：`http://127.0.0.1:2024`
- Deep Agents UI：`http://127.0.0.1:3000`
- Assistant ID：`alert_tracing`

首次进入 UI 时，在设置对话框填入上述 Deployment URL 和 Assistant ID。文件面板显示
provenance、证据摘要、证据图与 `/investigation/multiround-trace.json`；模型仍没有 Deep
Agents 文件系统工具。

停止演示：

```powershell
.\scripts\stop-demo.ps1
```

## 真实模型模式

默认 `auto` 模式会由 LangGraph 从项目根目录 `.env` 读取 `LLM_PROVIDER`。当前支持
`deepseek`、`openai` 和 `offline`；密钥只进入后端进程，不返回 UI，也不写入日志或证据。

`deepseek` 支持官方接口或 OpenAI-compatible gateway，使用 `DEEPSEEK_BASE_URL`、
`DEEPSEEK_API_KEY`、`DEEPSEEK_MODEL`、Token/超时/重试和 TLS 配置。若只需无外部调用的
协议演示，可强制离线启动。DeepSeek 模式使用流式传输，并用
`INVST_DEMO_MAX_OUTPUT_TOKENS`（默认 4096）限制单次演示输出；不会修改 `.env` 中的
provider 全局上限。

当前 provider 若配置 `DEEPSEEK_VERIFY_TLS=false`，仅允许本地联调；生产或共享环境必须启用
TLS 证书校验并通过连接安全 Gate。

```powershell
.\scripts\start-demo.ps1 -Mode offline
```

如需直接使用 OpenAI，在当前终端设置密钥并指定账户可用的模型：

```powershell
$env:OPENAI_API_KEY = "..."
.\scripts\start-demo.ps1 -Mode openai -Model "your-model-name"
```

`DATA_SOURCE=scenario` 时仅使用 demo 场景数据；即使 `.env` 中存在 CLS、Wazuh 或威胁情报
凭据，也不会自动连接这些真实数据源。启用真实数据源必须另行实现并通过对应权限 Gate。

## 开源调查数据集

本地场景使用 Splunk `attack_data` 的 **First Time Windows Service** 数据集，固定到
commit `4145e8b60fd8a3d44bc2170d1eb343fe7247387b`，许可证为 Apache-2.0。数据包含
PowerShell、Windows Security、Sysmon 和 System 四类日志；下载约 58 MB。

```powershell
.\scripts\setup-demo-dataset.ps1
```

脚本仅从固定 GitHub commit 下载文件，逐个验证文件大小和 SHA-256。原始日志保存在被 Git
忽略的 `.demo/datasets/`。Host 把两个有界数据切片编译为独立 QueryAction，Worker 为每轮创建
QueryAttempt、不可变本地 raw object、PostgreSQL Receipt 与 `ROUND_BARRIER` Wakeup；模型只
能使用当前 canonical phase 动态投影的 Gateway Tool。

演示问题可直接输入：

```text
调查当前开源数据集中的 Example Service 告警，重建执行链，区分 ObservedFact、
ExternalClaim 和推断，并说明现有证据不能证明什么。
```

该数据来自 attack range。系统可以证明服务创建与 unquoted service path execution 链，
但必须把真实入侵来源保持为未决，不能把模拟数据描述为生产事件。

### 多轮语义

一次用户消息是异步调查委派，不等于一个调查轮次。当前演示至少执行：

```text
Activation 1 / PLANNING -> QueryAction 1 -> Receipt 1 -> YIELD
ROUND_BARRIER 1 -> Activation 2 / REVIEWING -> commit 1 -> PLANNING
                 -> QueryAction 2 -> Receipt 2 -> YIELD
ROUND_BARRIER 2 -> Activation 3 / REVIEWING -> commit 2 -> PLANNING
                 -> REQUEST_CONCLUSION -> CONCLUDING -> verifier -> TERMINAL
```

确定性 Gateway 在 `committed_rounds < 2` 时拒绝提前请求结论。模型 provider 超时时，当前
Activation 以 `MODEL_STOPPED` 让出并写入 `RETRY` Wakeup；规范 case、Round 和 Receipt 不回滚。

也可分别运行 `.\scripts\start-demo-backend.ps1` 与
`.\scripts\start-demo-ui.ps1`，便于查看实时日志。可选的 OpenAI-compatible base URL
使用 `INVST_DEMO_OPENAI_BASE_URL` 设置。

## 演示边界

- UI thread 会通过 Supervisor 稳定映射到 PostgreSQL 中的 task、case 与 subagent thread。
- 每个外部查询屏障恢复新的短生命周期 Activation；同一 Activation 可在 Gateway 返回
  `CONTINUE` 后跨 `REVIEWING -> PLANNING -> CONCLUDING` 继续。
- 模型 Tool 面按 phase 精确投影；外部数据调用仍只有 Worker 持有且只读。模型无法直接调用
  数据源、写数据库、设置 phase 或生效终态。
- demo 数据是固定提交的公开攻击模拟数据，不连接生产证据或生产数据源凭据。
- `deep-agents-ui` 已被上游归档，因此这里只用于本地调试，并固定到已验证 commit。
