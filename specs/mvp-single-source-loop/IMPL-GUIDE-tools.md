---
status: draft
version: "0.1"
date: 2026-08-04
---

> 本文件是 [`IMPL-GUIDE.md`](IMPL-GUIDE.md) 的分册。变更请同步更新索引文件的 Changelog。
> 选型理由见 [`DESIGN.md`](DESIGN.md)。需求见 [`SPEC.md`](SPEC.md)。术语见 [`../SPEC.md` §术语表](../SPEC.md#-术语表)。

# 🛠️ Tool 调用协议

六组 Tool 接口在同一服务进程内以内部接口形式提供，不暴露为独立网络服务。语义单元通过编排器间接触达，不持有 Tool 句柄。

## Tool 组 1: `integration-context-tool`

> 能力: DESIGN.md → Agent 能力表 → 「读取接入档案」

### `load_profile`

- **用途**: 从配置文件加载租户接入档案并判定各能力可用性
- **输入**:

```json
{ "tenant_id": "t_default", "profile_path": "config/profiles/sim-edr.yaml" }
```

- **输出**:

```json
{
  "tenant_id": "t_default",
  "status": "active",
  "capabilities": [
    {
      "mcp_name": "sim-edr-mcp",
      "tool_name": "query_process_events",
      "schema_version": "1.2.0",
      "availability": "available",
      "reason": null
    },
    {
      "mcp_name": "sim-edr-mcp",
      "tool_name": "query_registry_events",
      "schema_version": "0.9.0",
      "availability": "unavailable",
      "reason": "MISSING_REQUIRED_PARAM: time_range"
    }
  ],
  "constraints": { "timezone": "Asia/Shanghai", "retention_days": 30, "rate_limit_qps": 5 }
}
```

- **错误处理**: 配置文件结构不合规或 Schema 版本字段缺失时，档案 `status` 置为 `draft`，服务拒绝以该档案启动任何调查
- **安全约束**: 输出中不得包含任何凭据明文；`credential_refs` 只返回引用标识

### `get_capability` / `check_availability`

按 `mcp_name` 与 `tool_name` 返回单项能力描述与可用性。`check_availability` 供 `mcp-gateway-tool` 的执行前预检调用。

## Tool 组 2: `investigation-tree-tool`

> 能力: DESIGN.md → Agent 能力表 → 「读取调查状态」

### `read_snapshot`

- **用途**: 组装交给前沿规划单元的调查状态视图
- **输入**:

```json
{ "case_id": "case_01HZ...", "round_no": 2 }
```

- **输出**:

```json
{
  "case_id": "case_01HZ...",
  "tree_version": 2,
  "success_policy": {
    "policy_id": "sp_initial_access_download",
    "required_evidence": ["download_origin", "file_write", "process_execution"],
    "satisfied": ["file_write", "process_execution"],
    "unsatisfied": ["download_origin"]
  },
  "branches": [
    {
      "branch_id": "br_01",
      "evidence_gap": "gap_download_origin",
      "hypothesis": "文件通过浏览器下载",
      "status": "ACTIVE",
      "relaxation_level": 0,
      "evidence_refs": ["ev_01HZ..."],
      "decision_reason": null
    },
    {
      "branch_id": "br_02",
      "evidence_gap": "gap_parent_process",
      "hypothesis": null,
      "status": "EXHAUSTED",
      "relaxation_level": 1,
      "evidence_refs": [],
      "decision_reason": "两级放宽后仍无结果"
    }
  ],
  "budget_remaining": { "case_queries": 34, "case_rows": 18400, "case_tokens": 412000, "round_queries": 6 }
}
```

- **错误处理**: 案件不存在返回错误；已进入终态的案件拒绝读取快照用于新轮次
- **安全约束**: 已进入终态的分支必须携带明确终态标记，避免模型重新提出（FR-10 验收标准 2）

### `update_branch` / `termination_check`

`update_branch` 变更分支状态与调整级别，只能由确定性代码调用。`termination_check` 扫描全部分支状态与成功策略满足情况，返回案件应进入的终态。

**`termination_check` 输出:**

```json
{
  "case_state": "INCONCLUSIVE",
  "reason": "ALL_BRANCHES_TERMINAL",
  "policy_satisfied": false,
  "unsatisfied_evidence": ["download_origin"],
  "terminal_branch_counts": { "RESOLVED": 2, "PRUNED": 1, "EXHAUSTED": 3, "BLOCKED": 0 }
}
```

## Tool 组 3: `evidence-graph-tool`

> 能力: DESIGN.md → Agent 能力表 → 「读取局部证据」「提交入图建议」

### `read_subgraph`

- **用途**: 以锚点与活动前沿为中心渐进读取证据子图
- **输入**:

```json
{
  "case_id": "case_01HZ...",
  "center_nodes": ["node_proc_01", "node_file_01"],
  "max_hops": 1,
  "budget": { "max_nodes": 80, "max_edges": 200, "max_fields_per_node": 20 }
}
```

- **输出**:

```json
{
  "graph_version": 2,
  "observed": {
    "nodes": [
      { "node_id": "node_file_01", "node_type": "file", "attrs": { "path": "C:\\Users\\u1\\Downloads\\invoice.pdf.exe", "sha256": "ab12..." }, "evidence_refs": ["ev_01HZ..."] }
    ],
    "edges": [
      { "edge_id": "e_01", "from_node": "node_file_01", "to_node": "node_proc_01", "edge_type": "executed_as", "observed_at": "2026-08-01T02:14:33Z", "evidence_refs": ["ev_01HZ..."] }
    ]
  },
  "sourced_claims": [
    { "claim_id": "cl_01", "claim": "疑似钓鱼附件投递", "source_ref": "alert.triage[0]", "verified": false }
  ],
  "truncated": { "nodes": true, "edges": false, "fields": false, "omitted_node_count": 12 }
}
```

- **错误处理**: 超出预算时截断并在 `truncated` 中标记；`truncated` 字段缺失视为实现缺陷，会导致模型误判视野完整（DESIGN.md ADR-15 后果）
- **安全约束**: 观察层与声明层在输出中物理分离，`sourced_claims` 不得混入 `observed`

### `admit_candidates`

- **用途**: 对候选证据执行准入规则链与增益判定
- **输入**:

```json
{
  "case_id": "case_01HZ...",
  "round_no": 2,
  "candidates": [
    {
      "candidate_id": "cand_01",
      "kind": "node",
      "node_type": "url",
      "attrs": { "url": "http://example.invalid/inv.exe" },
      "source_receipt_id": "rcpt_01HZ...",
      "source_row_index": 3,
      "observed_at": "2026-08-01T02:12:10Z",
      "derivation": "direct_field"
    },
    {
      "candidate_id": "cand_02",
      "kind": "edge",
      "edge_type": "renamed_from",
      "from_node": "node_file_00",
      "to_node": "node_file_01",
      "source_receipt_id": null,
      "derivation": "semantic_inference"
    }
  ]
}
```

- **输出**:

```json
{
  "admitted": [
    { "candidate_id": "cand_01", "evidence_id": "ev_01HZ...", "gain_reason": "FILLS_GAP:gap_download_origin" }
  ],
  "rejected": [
    { "candidate_id": "cand_02", "rule": "SOURCE_AUTHENTICITY", "reason": "缺少来源回执引用，语义推断关系无直接观察支撑" }
  ]
}
```

- **错误处理**: 规则链短路，首个失败即拒绝并只记录该项为拒绝原因（DESIGN.md SADR-09）
- **安全约束**: 整个判定路径中不得出现任何 LLM 调用；`derivation` 为 `semantic_inference` 且无 `source_receipt_id` 的候选一律拒绝

**准入规则链顺序（固定，不得调整）:**

| 序号 | 规则 | 拒绝码 | 检查内容 |
|------|------|--------|---------|
| 1 | 来源真实性 | `SOURCE_AUTHENTICITY` | `source_receipt_id` 非空且该回执存在；或来源为原始告警字段引用 |
| 2 | 结构合法性 | `SCHEMA_INVALID` | 节点或边的类型属于已定义类型，必填属性齐全 |
| 3 | 租户范围 | `TENANT_SCOPE` | 来源回执所属租户与案件租户一致 |
| 4 | 时间有效性 | `TIME_INVALID` | `observed_at` 可解析、在留存期内、不晚于采集时间 |
| 5 | 证据引用可达性 | `REF_UNREACHABLE` | 边的两端节点在本案件证据图中存在或在同批候选中 |
| 6 | 重复项检测 | `DUPLICATE` | 与既有节点或边在身份键上重复，重复则合并而非新建 |

**增益判定（规则链之后，独立环节）:** 至少满足一项，否则以 `NO_GAIN` 拒绝。

| 增益码 | 条件 |
|--------|------|
| `FILLS_GAP:<gap_id>` | 填补当前某个未解决证据缺口 |
| `SUPPORTS_HYPO:<branch_id>` / `REFUTES_HYPO:<branch_id>` | 支持或反驳某分支的假设 |
| `REPRIORITIZES:<branch_id>` | 改变某调查前沿的优先级 |
| `SUPPORTS_TERMINATION` | 支撑成功或未决终止判断 |

外部声明不进入本接口，走独立的 `record_claim` 路径，只校验来源与结构，不做增益判定。

## Tool 组 4: `query-guard-tool`

> 能力: DESIGN.md → Agent 能力表 → 「提交意图」的下游承接

### `compile_and_validate`

- **用途**: 把结构化调查意图编译为查询计划并执行六项确定性校验
- **输入**:

```json
{
  "case_id": "case_01HZ...",
  "round_no": 2,
  "intent": {
    "intent_id": "int_01",
    "branch_id": "br_01",
    "target_entity": { "entity_type": "file", "identifier": "sha256:ab12..." },
    "relation_to_verify": "download_origin",
    "expected_activity": "network_download",
    "template_family": "network_events",
    "rationale_text": "文件由浏览器下载，应存在对应的网络连接事件"
  },
  "relaxation_level": 0
}
```

- **输出（校验通过）:**

```json
{
  "valid": true,
  "plan": {
    "plan_id": "plan_01",
    "template_id": "tpl_network_by_file_hash",
    "mcp_name": "sim-edr-mcp",
    "tool_name": "query_network_events",
    "params": { "file_hash": "ab12...", "start": "2026-08-01T01:44:33Z", "end": "2026-08-01T02:14:33Z", "tenant_id": "t_default" },
    "field_set": ["timestamp", "remote_url", "process_id", "file_hash"],
    "row_limit": 1000,
    "relaxation_level": 0
  }
}
```

- **输出（校验不通过）:**

```json
{
  "valid": false,
  "failures": [
    { "check": "TIME_WINDOW", "detail": "起始时间早于留存期边界 2026-07-05T00:00:00Z" }
  ],
  "action_terminal_state": "BLOCKED"
}
```

- **错误处理**: 无匹配模板时返回 `TEMPLATE_NOT_FOUND` 且 `action_terminal_state` 为 `EXHAUSTED`；绝不回退到自由查询
- **安全约束**: `intent` 中若出现任何形似查询语句的字段（自由文本 SQL、DSL 片段、工具名直指），一律以 `FREEFORM_QUERY_REJECTED` 拒绝；`rationale_text` 只用于审计，不参与编译

**六项校验（全部通过才下发）:**

| 检查码                | 内容                   |
| ------------------ | -------------------- |
| `TEMPLATE_ALLOWED` | 模板存在于白名单且属于当前档案的可用能力 |
| `PARAM_VALID`      | 全部必填参数已绑定且类型合法       |
| `PERMISSION`       | 档案登记的权限范围覆盖该工具       |
| `TIME_WINDOW`      | 时间窗有明确起止且完全落在留存期内    |
| `ROW_LIMIT`        | 结果上限不超过单查询配额         |
| `BUDGET`           | 案件级与轮次级预算均足以承担本次调用   |

### `relax`

- **用途**: 对某分支执行阶梯放宽，返回下一级的意图变体
- **输入**: `{ "branch_id": "br_01", "current_level": 0 }`
- **输出**: `{ "next_level": 1, "exhausted": false, "mutations": ["strip_extension", "normalize_case", "normalize_path_separator"] }`
- **错误处理**: `current_level` 已达配置的最大级别时返回 `exhausted: true`，调用方将分支置为 `EXHAUSTED`
- **安全约束**: 放宽只能按配置中的有序定义逐级前进，接口不接受跳级参数

**阶梯定义（本切片实现前两级，后续级别在配置中预留但不启用）:**

| 级别 | 名称 | 变换 | 本切片 |
|------|------|------|--------|
| 0 | 精确实体窄时间窗 | 原始标识符 + 默认时间窗 | ✅ 实现 |
| 1 | 同一实体的有限属性变体 | 去扩展名、大小写归一、路径分隔符归一 | ✅ 实现 |
| 2 | 替代标识符 | 父路径、文件哈希、进程 ID | ⏸ 配置预留，不启用 |
| 3 | 同一因果目的下的替代模板 | 切换到同 `template_family` 的其他模板 | ⏸ 配置预留，不启用 |

### 白名单查询模板（样例）

⚠️ 本切片的模板面向样例告警类型 `suspicious_process_execution` 设计，试点平台确定后需整体替换（父 SPEC A-09、切片 SA-02）。

| 模板 ID | 模板族 | 目标实体 | 用途 | 必填参数 |
|---------|--------|---------|------|---------|
| `tpl_process_by_hash` | `process_events` | file | 按文件哈希查进程执行事件 | `file_hash`, `start`, `end`, `tenant_id` |
| `tpl_process_parent_chain` | `process_events` | process | 查指定进程的父进程链 | `process_id`, `start`, `end`, `tenant_id` |
| `tpl_file_write_by_path` | `file_events` | file | 按路径查文件写入事件 | `file_path`, `start`, `end`, `tenant_id` |
| `tpl_network_by_file_hash` | `network_events` | file | 按文件哈希查关联的网络下载事件 | `file_hash`, `start`, `end`, `tenant_id` |

## Tool 组 5: `mcp-gateway-tool`

> 能力: DESIGN.md → Agent 能力表 → 语义层不直接持有，仅由编排层调用

### `precheck_and_execute`

- **用途**: 执行前复检、发起调用、规范化返回、生成回执
- **输入**: `{ "case_id": "...", "round_no": 2, "action_id": "act_01", "plan": { ...见 compile_and_validate 输出... } }`
- **输出:**

```json
{
  "action_terminal_state": "COMPLETED",
  "receipt_id": "rcpt_01HZ...",
  "batch": {
    "row_count": 7,
    "time_range": { "start": "2026-08-01T01:44:33Z", "end": "2026-08-01T02:14:33Z" },
    "observations": [
      {
        "obs_index": 0,
        "observed_at": "2026-08-01T02:12:10Z",
        "original_timezone": "Asia/Shanghai",
        "entity_refs": { "file_hash": "ab12...", "process_id": "4128" },
        "activity_type": "network_download",
        "untrusted_fields": { "remote_url": "http://example.invalid/inv.exe", "command_line": "..." },
        "unmapped_fields": ["vendor_specific_score"]
      }
    ]
  }
}
```

- **错误处理**:

| 返回形态 | `action_terminal_state` | 后续动作 |
|----------|------------------------|---------|
| 正常返回 | `COMPLETED` | 进入证据复核 |
| 零行返回 | `EMPTY` | 触发阶梯放宽或分支耗尽 |
| 权限拒绝 | `BLOCKED` | 案件进入阻塞停止态 |
| Schema 版本不一致 | `BLOCKED` | 案件进入阻塞停止态，不按旧结构解析 |
| 工具不存在 | `BLOCKED` | 同上 |
| 其他错误 | `FAILED` | 本切片不重试，直接置为失败终态（重试属后续切片） |

- **安全约束**: `untrusted_fields` 中的内容必须原样保留且在送入模型前经结构化包裹处理；本接口不做任何恶意性判定；权限与 Schema 错误绝不被归入 `EMPTY`

**执行前预检项（每次调用均执行，不因接入阶段已校验而跳过）:**

| 预检码 | 内容 |
|--------|------|
| `TOOL_EXISTS` | 目标工具在当前 MCP 中仍然存在 |
| `SCHEMA_MATCH` | 当前 Schema 版本与档案登记版本一致 |
| `PERMISSION_LIVE` | 权限此刻仍然有效 |
| `RATE_LIMIT` | 未触发档案登记的速率上限 |

### `record_receipt`

回执写入接口，只追加不修改。每次调用尝试均产生一条，含被拒绝与失败的调用。

## Tool 组 6: `round-commit-tool`

> 能力: DESIGN.md → 系统架构 → 受控执行层

### `gate_check`

- **用途**: 轮次闸门判定
- **输入**: `{ "case_id": "...", "round_no": 2 }`
- **输出**: `{ "passed": true, "pending_actions": [], "tree_version": 3, "graph_version": 3, "commit_id": "cmt_01HZ..." }`
- **错误处理**: 存在未进入终态的动作时 `passed` 为 `false` 并列出 `pending_actions`；已回滚轮次的动作被排除在判定之外
- **安全约束**: 闸门只依据查询动作记录判定，不依据分支状态推断（DESIGN.md SADR-08）

### `commit_round` / `rollback_round`

- **用途**: 树图在同一事务内原子提交；任一失败则整轮回滚
- **输入**: `{ "case_id": "...", "round_no": 2, "tree_delta": {...}, "graph_delta": {...}, "expected_tree_version": 2, "expected_graph_version": 2 }`
- **输出**: `{ "committed": true, "commit_id": "cmt_01HZ...", "tree_version": 3, "graph_version": 3, "invariants_verified": true }`
- **错误处理**: `expected_*_version` 与实际不符时以 `VERSION_CONFLICT` 失败（乐观锁，IR-02）；提交后三条不变量校验不通过时回滚并以 `INVARIANT_VIOLATION` 失败
- **安全约束**: 回滚只影响调查树与证据图，不影响查询动作记录与查询回执

**提交后校验的三条不变量:**

| 不变量码 | 内容 |
|----------|------|
| `REF_INTEGRITY` | 调查树中的每个事实引用在同案件证据图观察层中存在 |
| `SOURCE_REACHABLE` | 证据图中每项证据可追溯到一条回执或原始告警 |
| `VERSION_SYNC` | 树版本与图版本共享同一提交标识 |
