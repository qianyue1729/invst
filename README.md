# invst

通用第三方安全告警溯源服务。当前实现遵循 `specs/` 中已批准的
SPEC、DESIGN、IMPL 与 TASKS 合同。

开发环境：

```powershell
uv sync --frozen
uv run pytest tests
uv run ruff check src tests
uv run basedpyright
uv run python -m invst.contracts.export --check
uv run python -m invst.tools.assert_no_close_capability
uv run python -m invst.release.verify_gates --all
uv run python -m invst.release.build_evidence_bundle
```

`compose.yaml` 只提供本地 PostgreSQL、Neo4j 与 S3-compatible 测试依赖；
它不包含生产凭据或生产安全配置。

自动 Gate 通过不等于生产批准。`artifacts/release-evidence/latest` 会把模型阈值、
生产预算、真实只读连接、KMS/IAM、角色、留存与自动升级 allowlist 明确保留为人工
`PENDING`；只有与当前 release material 摘要完全匹配的 Ed25519 人类审批签名通过后，
`release_eligible` 才可能为 `true`。签署流程见
[docs/release-approvals.md](docs/release-approvals.md)。

## Deep Agents 本地演示

```powershell
.\scripts\start-demo.ps1
```

默认 `auto` 模式从根目录 `.env` 选择模型 provider；可用 `-Mode offline` 强制无外部调用。
打开 `http://127.0.0.1:3000` 后，使用 Deployment URL
`http://127.0.0.1:2024` 和 Assistant ID `alert_tracing`。真实模型配置、安全边界及分步启动
方式见 [docs/deep-agents-demo.md](docs/deep-agents-demo.md)。

一键启动会准备 PostgreSQL，并下载、校验所选场景的固定 commit。默认 Range-6 场景是多主机、
多子网的只读 AI 攻击基准投影。调查不固定轮数：模型自行提出 Intent、读取 Receipt 原始片段、
提交绑定证据并从规范图选链；只有连通证据满足确定性策略时才能进入结论。原始内容与本地 raw
objects 只保存在 Git 忽略的 `.demo/`。

UI 使用仓库内 `demo-ui-overrides/` 对固定版本 Deep Agents UI 应用可校验覆盖层。它只显示
PostgreSQL 中当前 EvaluationRun 的规范 CaseEvent 与精确 Snapshot，包括调查树、证据图、
QueryAction/Attempt、Receipt、结论验证、正式报告和 EvaluationValidity；刷新后会恢复本机最近
启动的运行，不播放前端预制步骤。

## DEDALE 真实查询端到端调查

下面的场景会下载并校验 DEDALE 七文件数据集，将其转换为 `source/date/host`
gzip-JSONL 分区，然后通过真实字段查询生成 Receipt 和证据图。数据集和运行对象均保存在
Git 忽略的 `.demo/`，不会提交到仓库。

```powershell
.\scripts\setup-demo-dataset.ps1 -Scenario dedale-apt-2.5g
$env:INVST_DEDALE_SCAN_BYTES = "67108864"
.\scripts\start-demo.ps1 -Mode deepseek -Scenario dedale-apt-2.5g
```

上述命令是端到端自主调查：真实模型现场产生 Intent，经确定性编译后扫描 DEDALE gzip 分区，
再以 Receipt 绑定规范证据并生成报告。`-Mode offline` 仅用于凭据无关的协议回归，不计入
provider-backed 能力评测。若本机 5432 已被其他 PostgreSQL 占用，可增加
`-PostgresDsn 'postgresql://invst:invst-dev-only@127.0.0.1:55432/invst'` 使用隔离端口。

本地 DEDALE provider 模式默认设置 `INVST_DEMO_DISABLE_TOKEN_BUDGET=true`：Token 使用仍完整
审计，但不会作为终止条件。调查会根据未解决 gap 继续产生新 Intent；只有调查树不再含
`OPEN/PLANNED` gap 且规范图满足连通证据门，才允许请求结论。查询次数、只读范围、单次扫描量、
模型步数和 Activation 墙钟时间仍保留为防失控边界。

Provider 支持时间、主机、IP、进程、用户名、事件类型及文本条件，并在本地验证场景中从
物理分区记录得到：

```text
CLIENT1.breach.local -> ssh.exe -> 172.16.0.2 -> INTERNALSERVER -> scp
```

在线链路不返回预设 `fact:dedale:*` 证据；标签字段与类别文件名会在模型可见前剥离，预设投影
只供终止后的隐藏评分。七文件档中的 endpoint 事件来自 DEDALE 标签筛选包，因此该场景证明
查询、Receipt、证据和结论闭环，不代表完整 Winlogbeat/Auditbeat 语料上的无偏召回率。详细
说明见 [docs/deep-agents-demo.md](docs/deep-agents-demo.md)。
