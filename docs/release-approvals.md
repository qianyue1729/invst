# 人类发布 Gate 签署

自动测试通过不等于允许生产发布。`verify_gates` 会对当前 `src/`、`migrations/`、`specs/`、
`pyproject.toml` 和 `uv.lock` 生成稳定的 `approval_subject_digest`；六项人类 Gate 必须由外部保管的
Ed25519 私钥整体签署。私钥、签名审批文件和生产公钥路径均不得提交到仓库。

```powershell
openssl genpkey -algorithm Ed25519 -out C:\secure\invst-release-private.pem
openssl pkey -in C:\secure\invst-release-private.pem -pubout `
  -out C:\secure\invst-release-public.pem

uv run python -m invst.release.verify_gates --all

uv run python -m invst.release.approvals `
  --gate-report artifacts/release-evidence/latest/gate-report.json `
  --private-key C:\secure\invst-release-private.pem `
  --output C:\secure\invst-release-approval.json `
  --signer-id release-owner@example.com

uv run python -m invst.release.verify_gates --all --require-human-approvals `
  --approval-bundle C:\secure\invst-release-approval.json `
  --approver-public-key C:\secure\invst-release-public.pem
```

也可用 `INVST_RELEASE_APPROVAL_BUNDLE` 与 `INVST_RELEASE_APPROVER_PUBLIC_KEY` 指定后两项路径。
代码、迁移、实现合同、自动 Gate 状态或人类 Gate 列表发生变化后，旧签名会因 subject digest 不匹配
而 fail closed，必须重新审阅并签署。
