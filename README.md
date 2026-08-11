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
`PENDING`，在授权流程签署前 `release_eligible` 始终为 `false`。

## Deep Agents 本地演示

```powershell
.\scripts\start-demo.ps1
```

默认 `auto` 模式从根目录 `.env` 选择模型 provider；可用 `-Mode offline` 强制无外部调用。
打开 `http://127.0.0.1:3000` 后，使用 Deployment URL
`http://127.0.0.1:2024` 和 Assistant ID `alert_tracing`。真实模型配置、安全边界及分步启动
方式见 [docs/deep-agents-demo.md](docs/deep-agents-demo.md)。

一键启动会准备 PostgreSQL、下载并校验固定 commit 的 Apache-2.0 Splunk Attack Data 场景。
调查至少经过两个独立 QueryAction/Receipt/Wakeup 轮次后才进入结论；原始日志与本地 raw
objects 只保存在 Git 忽略的 `.demo/`。
