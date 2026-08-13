# DEDALE 可部署只读 Provider 数据集

该目录保存 `dedale-apt-2.5g` 的固定版本描述、下载对象校验值、分区契约和
Provider 运行边界。2.51 GiB 原始 ZIP 与生成的 gzip-JSONL 分区位于 Git 忽略的
`.demo/datasets/dedale-apt-2.5g`，不会进入提交历史。

## 准备数据

Windows：

```powershell
.\scripts\setup-demo-dataset.ps1 -Scenario dedale-apt-2.5g
```

跨平台 Python 入口：

```text
uv sync --frozen
uv run python scripts/prepare_dedale_dataset.py --action all
```

准备流程会执行断点续传、固定大小/MD5 校验、SHA-256 留档、ZIP 流式解析，并生成
按 `source/date/host` 组织的 gzip-JSONL 分区。建议至少预留 12 GiB 可用空间。

## Provider 边界

- 告警目录从 `suricata_alerts` 的真实非标签记录构造结构化告警。
- 告警不包含预期调查路径、SSH/SCP 答案、预期或排除的 observation ref。
- 查询入口只接受共享 `FrozenProviderQueryPlan`，并复核 baseline、告警、descriptor、
  scope digest、capability、Schema、只读证明、时间窗、实体、数据源、字段和预算。
- Provider 继续直接读取本地 gzip-JSONL 分区，不读取 curated evidence rounds 或结论。
- 物理来源 `system_logs_labels` 在运行结果中只显示为
  `system_endpoint_events`；标签字段、类别成员名和物理行号均不会返回。
- 运行时投影不携带 observations、预置图、evidence rounds 或 conclusion。评分材料只能由
  独立的 post-run 入口加载。

默认单次查询硬上限为 1 次调用、500,000 扫描行、256 MiB 压缩字节、32 cost units
和 100 条结果。冻结计划可以进一步收紧这些边界，不能放宽。

## 验证范围

七文件 profile 可验证真实分区读取、字段查询、Receipt、证据绑定与无答案泄漏边界。
其中 endpoint 文件来自 DEDALE 发布的筛选事件包，因此该 profile 不等同于完整
Winlogbeat/Auditbeat 原始语料上的无偏召回率评测。
