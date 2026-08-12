# DEDALE 可部署端到端调查数据集

这个目录是 `dedale-apt-2.5g` 的可部署描述符。Git 仓库保存固定版本、下载地址标识、文件大小、
MD5、转换契约和验收说明；2.51 GiB 原始 ZIP 与约 6.85 GiB 生成分区保存在 Git 忽略的
`.demo/datasets/dedale-apt-2.5g`，不会进入提交历史。

## 准备数据

Windows 一键准备：

```powershell
.\scripts\setup-demo-dataset.ps1 -Scenario dedale-apt-2.5g
```

跨平台 Python 入口：

```text
uv sync --frozen
uv run python scripts/prepare_dedale_dataset.py --action all
```

准备过程会执行：断点续传 → 固定文件大小/MD5 校验 → SHA-256 留档 → ZIP 流式解析 →
`source/date/host` gzip-JSONL 分区 → manifest 校验。若有可信镜像，可设置
`INVST_DEDALE_MIRROR_ROOT`；镜像对象仍必须匹配固定大小和 MD5。

建议至少预留 12 GiB 可用磁盘空间，以容纳原始文件、生成分区和转换期间的临时空间。

## 启动端到端调查

```powershell
$env:INVST_DEDALE_SCAN_BYTES = "67108864"
.\scripts\start-demo.ps1 -Mode offline -Scenario dedale-apt-2.5g
```

局域网测试：

```powershell
.\scripts\start-demo.ps1 -Mode offline -Scenario dedale-apt-2.5g `
  -ListenAddress 0.0.0.0 -BackendListenAddress 127.0.0.1
```

浏览器访问 `http://<运行机器局域网IP>:3000`。当前验收场景应产生 3 个真实字段查询 Receipt，
并从物理分区记录形成：

```text
CLIENT1.breach.local -> ssh.exe -> 172.16.0.2 -> INTERNALSERVER -> scp
```

Provider 会按照时间、主机、IP、进程、用户名、事件类型和文本条件查询。在线结果不返回
`fact:dedale:*` 预设证据，标签字段和类别文件名会在模型可见前剥离。

## 评测边界

七文件档中的 endpoint 事件来自 DEDALE 标签筛选事件包。它可以验证真实文件读取、字段查询、
QueryAction、Receipt、证据绑定和结论验证，但不能替代完整 Winlogbeat/Auditbeat 原始语料上的
无偏召回率评测。
