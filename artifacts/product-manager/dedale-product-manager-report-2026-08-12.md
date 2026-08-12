# DEDALE 多主机告警调查压测结果

## 交付结论

DEDALE 七文件场景已完成下载、校验、分区、字段级只读 Provider 接入、场景切换、后端状态机实跑和局域网前端验证。

- 原始压缩数据：2,694,422,441 字节（约 2.51 GiB）
- 校验：7/7 文件大小与官方 MD5 通过；同时记录本地 SHA-256
- 转换结果：36,787,535 行，57,021 个 `source/date/host` gzip-JSONL 分区
- 分区体积：7,350,947,875 字节
- 转换耗时：2,518.217 秒
- 许可证：CC BY 4.0
- 数据集版本：DEDALE V2，DOI `10.57745/Y5JLDG`

## 数据覆盖

| Source | 行数 |
|---|---:|
| CICFlowMeter orange servers | 16,422,978 |
| Zeek orange DMZ | 11,468,552 |
| Syslog | 5,017,693 |
| Suricata alerts | 1,465,627 |
| User behaviour | 1,240,485 |
| CICFlowMeter orange DMZ | 1,142,442 |
| System malicious labels | 29,758 |

隐藏评测投影包含多主机攻击分支，但当前在线调查链路不再返回预设投影。当前端到端证明路径来自三次真实 gzip-JSONL 字段查询：

```text
CLIENT1.breach.local -> ssh.exe -> 172.16.0.2 -> INTERNALSERVER -> scp
```

第一轮同时按时间、主机、IP、进程、用户名和事件类型过滤 endpoint 事件；第二轮从 Zeek NTLM 记录解析 IP/主机映射；第三轮从服务器审计事件检索 `scp`。三轮实际分别扫描 355、14、5,163 行，每轮只返回一条唯一命中。每条关系均绑定真实 QueryAction/Receipt，报告仍保留“时间相关不等于完整因果证明”的限制。

## 独立 256 MiB 压力基线（历史全源扫描档）

| 前沿 | 文件数 | 行数 | 压缩字节 | 解压字节 | 耗时 | 吞吐 |
|---|---:|---:|---:|---:|---:|---:|
| CLIENT2 ingress | 5,543 | 4,100,889 | 267,278,915 | 3,786,900,888 | 50.59 s | 5.04 MiB/s |
| CLIENT1 SSH | 7,163 | 1,571,676 | 268,435,036 | 1,723,598,522 | 58.44 s | 4.38 MiB/s |
| Internal sshd | 193 | 3,737,745 | 267,440,940 | 4,295,580,940 | 10.40 s | 24.51 MiB/s |
| Internal samba-tool | 95 | 876,533 | 267,880,334 | 2,575,881,167 | 6.86 s | 37.23 MiB/s |
| Internal scp branch | 193 | 3,737,745 | 267,440,940 | 4,295,580,940 | 8.27 s | 30.85 MiB/s |

合计扫描 14,024,588 行、1,338,476,165 压缩字节和 16,677,542,457 解压字节，总耗时 134.975 秒。前两轮吞吐较低，主要压力来自高基数 host 分区产生的大量小文件，能有效覆盖目录遍历与小文件读取瓶颈。

## 前后端实跑

- 真实字段查询端到端：3 个查询轮次、3 个 Receipt、4 次 Activation，约 15–20 秒
- 最终路径：`CLIENT1.breach.local -> ssh.exe -> 172.16.0.2 -> INTERNALSERVER -> scp`
- 查询结果均以 `dedale-raw:<sha256>` 标识，运行结果中不存在 `fact:dedale:*` 预设证据
- 模型可见记录中不包含 `label`、`attack_step`、`tactic`、`technique` 或恶意类别文件名
- PostgreSQL/QueryAction/Receipt/证据图/结论验证：`SUCCEEDED`
- 独立 Provider 压力基线仍可用于全源 I/O 性能对比
- 实体 F1：1.00
- 证据 F1：1.00
- 隐藏真值暴露：否

局域网地址及使用说明见 [LAN_ACCESS.md](./LAN_ACCESS.md)。

## 结果文件

- `dedale-real-query-e2e-2026-08-12.json`：真实字段查询端到端运行及防泄漏校验
- `dedale-pressure-baseline-64mib.json`：轻量交互基线
- `dedale-pressure-baseline-256mib.json`：正式压力基线
- `dedale-full-investigation.json`：完整状态机结果
- `dedale-lan-http-run.json`：LangGraph HTTP 流式运行明细
- `dedale-final-lan-smoke.json`：回归测试后局域网最终健康检查

## 边界

- 当前局域网服务使用 64 MiB/查询上限，实际读取量还受 source/date/host 分区裁剪和行级条件限制。
- `INVST_DEDALE_SCAN_BYTES=0` 仅取消字节上限，不会关闭分区裁剪或字段过滤。
- endpoint 证据来自 DEDALE 官方标签筛选事件包；标签值不会进入模型，但本次结果不能代表全量 Winlogbeat/Auditbeat 上的无偏召回率。
- 七文件档未包含约 10–26GB/文件的 Auditbeat、Winlogbeat、Packetbeat 原始大包。
- 当前 UI 无登录鉴权，仅允许可信局域网短期使用。
