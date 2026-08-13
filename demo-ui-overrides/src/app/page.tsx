"use client";

import React, {
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  Activity,
  AlertTriangle,
  Boxes,
  CheckCircle2,
  ChevronRight,
  CircleDot,
  Database,
  FileCheck2,
  GitBranch,
  Loader2,
  Play,
  ReceiptText,
  RefreshCw,
  Search,
  Settings,
  ShieldCheck,
} from "lucide-react";

import { ConfigDialog } from "@/app/components/ConfigDialog";
import { Button } from "@/components/ui/button";
import { getConfig, saveConfig, StandaloneConfig } from "@/lib/config";
import { ClientProvider, useClient } from "@/providers/ClientProvider";

type JsonObject = Record<string, any>;
const ACTIVE_RUN_KEY = "invst-workbench-active-run.v1";

interface ProviderBaseline {
  provider_baseline_ref: string;
  dataset_id: string;
  dataset_version: string;
  status: string;
  read_only: boolean;
}

interface AlertDescriptor {
  alert_ref: string;
  descriptor_digest: string;
  status: string;
  severity: string;
  external_claim: {
    title: string;
    summary: string;
    occurred_at: string;
  };
  allowed_time_range: { start: string; end: string };
  initial_entities: Array<{ entity_type: string; canonical_value: string }>;
  allowed_data_source_refs: string[];
  known_coverage_limits: string[];
}

interface RuntimeProfile {
  mode: string;
  model: string;
  provider_backed: boolean;
  evaluation_enabled: boolean;
  token_budget_enforced: boolean;
  missing_configuration: string[];
  message: string;
}

interface CaseEvent {
  event_id: string;
  evaluation_run_id: string;
  case_id: string;
  sequence: number;
  kind: string;
  occurred_at: string;
  state_version: number;
  commit_id?: string;
  phase?: string;
  lifecycle_status?: string;
  subject_ref: string;
  related_refs: string[];
  status_code?: string;
}

interface WorkbenchSnapshot {
  evaluation_run_id: string;
  case_id: string;
  evaluation_state: string;
  event_cursor: number;
  canonical?: {
    state_version: number;
    commit_id: string;
    phase: string;
    lifecycle_status: string;
  };
  tree?: JsonObject;
  graph?: JsonObject;
  queries?: JsonObject[];
  receipts?: JsonObject[];
  report?: JsonObject;
}

const eventLabels: Record<string, string> = {
  CASE_CREATED: "结构化告警已建案",
  ACTIVATION: "Deep Agent Activation",
  SOP_DECISION: "模型语义决定已校验",
  ROUND: "调查轮次状态变化",
  QUERY_ACTION: "只读 QueryAction",
  QUERY_ATTEMPT: "Provider QueryAttempt",
  RECEIPT: "Receipt 已固化",
  WAKEUP: "持久 Wakeup",
  EVIDENCE_REVIEW: "Receipt 证据审阅",
  TREE_GRAPH_COMMIT: "调查树与证据图已提交",
  CONCLUSION_ATTEMPT: "ConclusionVerifier 验链",
  REPORT: "正式报告已生成",
  WAITING: "等待外部事件",
  ERROR: "调查受控失败",
};

function apiUrl(base: string, path: string) {
  return `${base.replace(/\/$/, "")}${path}`;
}

function short(value: unknown, size = 8) {
  const text = String(value ?? "");
  return text.length > size * 2
    ? `${text.slice(0, size)}…${text.slice(-4)}`
    : text;
}

function phaseTone(phase?: string) {
  if (phase === "TERMINAL") return "bg-emerald-100 text-emerald-800";
  if (phase === "REVIEWING" || phase === "CONCLUDING") {
    return "bg-violet-100 text-violet-800";
  }
  if (phase === "QUERYING") return "bg-sky-100 text-sky-800";
  return "bg-amber-100 text-amber-800";
}

function Metric({ label, value }: { label: string; value: number | string }) {
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-3">
      <div className="break-all text-xl font-bold text-slate-900">{value}</div>
      <div className="text-[11px] text-slate-500">{label}</div>
    </div>
  );
}

function Empty({ text }: { text: string }) {
  return (
    <div className="min-h-48 flex items-center justify-center rounded-xl border border-dashed border-slate-300 bg-slate-50 p-8 text-center text-sm text-slate-500">
      {text}
    </div>
  );
}

function InvestigationTree({ tree }: { tree?: JsonObject }) {
  const branches = (tree?.branches ?? []) as JsonObject[];
  const gaps = (tree?.gaps ?? []) as JsonObject[];
  if (!tree) return <Empty text="案件启动后，规范调查树会在这里出现。" />;
  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-slate-200 bg-slate-950 p-4 text-white">
        <div className="text-xs uppercase tracking-[0.18em] text-teal-300">
          调查目标
        </div>
        <div className="mt-2 text-sm leading-6">
          {String(tree.objective ?? "")}
        </div>
      </div>
      <div className="grid gap-3 md:grid-cols-2">
        {branches.map((branch, index) => (
          <div
            key={String(branch.branch_ref ?? index)}
            className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm"
          >
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-2 font-semibold text-slate-900">
                <GitBranch className="h-4 w-4 text-teal-700" />
                {String(branch.label ?? "调查分支")}
              </div>
              <span className="rounded-full bg-slate-100 px-2 py-1 text-[10px] font-bold text-slate-600">
                {String(branch.status ?? "UNKNOWN")}
              </span>
            </div>
            <p className="mt-2 text-xs leading-5 text-slate-600">
              {String(branch.reason ?? "")}
            </p>
          </div>
        ))}
      </div>
      {gaps.length > 0 && (
        <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
          <div className="mb-3 text-xs font-bold uppercase tracking-wider text-slate-500">
            证据缺口
          </div>
          {gaps.map((gap, index) => (
            <div
              key={String(gap.gap_ref ?? index)}
              className="mb-2 flex items-start gap-3 rounded-lg bg-white p-3 text-sm"
            >
              <CircleDot className="mt-0.5 h-4 w-4 text-amber-500" />
              <div>
                <div>{String(gap.description ?? "")}</div>
                <div className="mt-1 text-[10px] font-bold text-slate-400">
                  {String(gap.status ?? "")}
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function EvidenceGraph({ graph }: { graph?: JsonObject }) {
  const entities = (graph?.entities ?? []) as JsonObject[];
  const relations = (graph?.relations ?? []) as JsonObject[];
  const facts = (graph?.facts ?? []) as JsonObject[];
  const entityById = new Map(
    entities.map((item) => [String(item.entity_id), item])
  );
  if (!graph || entities.length === 0) {
    return (
      <Empty text="Receipt 经字段绑定校验后，证据实体与关系才会进入规范图。" />
    );
  }
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-3 gap-3">
        <Metric label="实体" value={entities.length} />
        <Metric label="关系" value={relations.length} />
        <Metric label="ObservedFact" value={facts.length} />
      </div>
      <div className="space-y-3 rounded-xl border border-slate-200 bg-slate-50 p-4">
        {relations.map((relation, index) => {
          const from = entityById.get(String(relation.from_entity_id));
          const to = entityById.get(String(relation.to_entity_id));
          return (
            <div
              key={String(relation.relation_id ?? index)}
              className="grid items-center gap-2 md:grid-cols-[1fr_auto_1fr]"
            >
              <Entity item={from} />
              <div className="flex items-center justify-center gap-1 text-[10px] font-bold text-teal-700">
                <span>{String(relation.relation_type ?? "RELATED")}</span>
                <ChevronRight className="h-4 w-4" />
              </div>
              <Entity item={to} />
            </div>
          );
        })}
      </div>
    </div>
  );
}

function Entity({ item }: { item?: JsonObject }) {
  return (
    <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 shadow-sm">
      <div className="text-[10px] font-bold uppercase tracking-wide text-slate-400">
        {String(item?.entity_type ?? "ENTITY")}
      </div>
      <div className="mt-1 break-all text-xs font-semibold text-slate-800">
        {String(item?.display_value ?? "未知实体")}
      </div>
    </div>
  );
}

function Workbench({
  config,
  onSettings,
}: {
  config: StandaloneConfig;
  onSettings: () => void;
}) {
  const client = useClient();
  const [baseline, setBaseline] = useState<ProviderBaseline>();
  const [alerts, setAlerts] = useState<AlertDescriptor[]>([]);
  const [selectedRef, setSelectedRef] = useState<string>();
  const [runtime, setRuntime] = useState<RuntimeProfile>();
  const [evaluation, setEvaluation] = useState<JsonObject>();
  const [evaluationRunId, setEvaluationRunId] = useState<string>();
  const [caseId, setCaseId] = useState<string>();
  const [threadId, setThreadId] = useState<string>();
  const [events, setEvents] = useState<CaseEvent[]>([]);
  const [snapshot, setSnapshot] = useState<WorkbenchSnapshot>();
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [recovered, setRecovered] = useState(false);
  const [error, setError] = useState<string>();
  const [tab, setTab] = useState<"overview" | "tree" | "graph" | "queries">(
    "overview"
  );
  const cursorRef = useRef(0);
  const syncingRef = useRef(false);

  const selected = useMemo(
    () => alerts.find((item) => item.alert_ref === selectedRef) ?? alerts[0],
    [alerts, selectedRef]
  );

  const loadCatalog = useCallback(async () => {
    setLoading(true);
    setError(undefined);
    try {
      const [catalogResponse, runtimeResponse] = await Promise.all([
        fetch(apiUrl(config.deploymentUrl, "/workbench/alerts")),
        fetch(apiUrl(config.deploymentUrl, "/workbench/runtime")),
      ]);
      if (!catalogResponse.ok)
        throw new Error(`告警目录不可用 (${catalogResponse.status})`);
      if (!runtimeResponse.ok)
        throw new Error(`运行配置不可用 (${runtimeResponse.status})`);
      const catalog = await catalogResponse.json();
      const profile = await runtimeResponse.json();
      setBaseline(catalog.provider_baseline);
      setAlerts(catalog.alerts ?? []);
      setSelectedRef((current) => current ?? catalog.alerts?.[0]?.alert_ref);
      setRuntime(profile);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setLoading(false);
    }
  }, [config.deploymentUrl]);

  useEffect(() => {
    void loadCatalog();
  }, [loadCatalog]);

  const syncCanonical = useCallback(
    async (activeCaseId: string, activeEvaluationRunId: string) => {
      if (syncingRef.current) return;
      syncingRef.current = true;
      try {
        const eventResponse = await fetch(
          apiUrl(
            config.deploymentUrl,
            `/workbench/cases/${activeCaseId}/events?after=${cursorRef.current}`
          )
        );
        if (eventResponse.status === 409) {
          const snapshotResponse = await fetch(
            apiUrl(
              config.deploymentUrl,
              `/workbench/cases/${activeCaseId}/snapshot`
            )
          );
          if (!snapshotResponse.ok) throw new Error("规范快照暂不可用");
          const recoveredSnapshot = await snapshotResponse.json();
          setSnapshot(recoveredSnapshot);
          cursorRef.current = Number(recoveredSnapshot.event_cursor ?? 0);
          setRecovered(true);
        } else {
          if (!eventResponse.ok)
            throw new Error(`事件读取失败 (${eventResponse.status})`);
          const page = await eventResponse.json();
          const incoming = (page.events ?? []) as CaseEvent[];
          if (incoming.length > 0) {
            setEvents((current) => {
              const bySequence = new Map(
                current.map((item) => [item.sequence, item])
              );
              incoming.forEach((item) => bySequence.set(item.sequence, item));
              return [...bySequence.values()].sort(
                (left, right) => left.sequence - right.sequence
              );
            });
          }
          cursorRef.current = Number(page.next_cursor ?? cursorRef.current);
        }
        const [snapshotResponse, evaluationResponse] = await Promise.all([
          fetch(
            apiUrl(
              config.deploymentUrl,
              `/workbench/cases/${activeCaseId}/snapshot`
            )
          ),
          fetch(
            apiUrl(
              config.deploymentUrl,
              `/workbench/evaluations/${activeEvaluationRunId}`
            )
          ),
        ]);
        if (snapshotResponse.ok) setSnapshot(await snapshotResponse.json());
        if (evaluationResponse.ok)
          setEvaluation(await evaluationResponse.json());
      } finally {
        syncingRef.current = false;
      }
    },
    [config.deploymentUrl]
  );

  useEffect(() => {
    if (!caseId || !evaluationRunId) return;
    void syncCanonical(caseId, evaluationRunId).catch((cause) =>
      setError(cause instanceof Error ? cause.message : String(cause))
    );
    const timer = window.setInterval(() => {
      void syncCanonical(caseId, evaluationRunId).catch((cause) =>
        setError(cause instanceof Error ? cause.message : String(cause))
      );
    }, 1000);
    return () => window.clearInterval(timer);
  }, [caseId, evaluationRunId, syncCanonical]);

  useEffect(() => {
    let cancelled = false;
    const recover = async () => {
      const raw = window.localStorage.getItem(ACTIVE_RUN_KEY);
      if (!raw) return;
      const saved = JSON.parse(raw) as {
        thread_id?: string;
        case_id?: string;
        evaluation_run_id?: string;
      };
      if (!saved.thread_id) return;
      let recoveredCaseId = saved.case_id;
      let recoveredEvaluationRunId = saved.evaluation_run_id;
      if (!recoveredCaseId || !recoveredEvaluationRunId) {
        const state = await client.threads.getState<JsonObject>(
          saved.thread_id
        );
        const values = state.values ?? {};
        recoveredCaseId = values.case_id ? String(values.case_id) : undefined;
        recoveredEvaluationRunId = values.evaluation_run_id
          ? String(values.evaluation_run_id)
          : undefined;
      }
      if (cancelled || !recoveredCaseId || !recoveredEvaluationRunId) return;
      setThreadId(saved.thread_id);
      setCaseId(recoveredCaseId);
      setEvaluationRunId(recoveredEvaluationRunId);
      setRecovered(true);
      window.localStorage.setItem(
        ACTIVE_RUN_KEY,
        JSON.stringify({
          thread_id: saved.thread_id,
          case_id: recoveredCaseId,
          evaluation_run_id: recoveredEvaluationRunId,
        })
      );
      await syncCanonical(recoveredCaseId, recoveredEvaluationRunId);
    };
    void recover().catch((cause) => {
      if (!cancelled)
        setError(cause instanceof Error ? cause.message : String(cause));
    });
    return () => {
      cancelled = true;
    };
  }, [client, syncCanonical]);

  const startInvestigation = useCallback(async () => {
    if (!selected || !baseline || !runtime?.evaluation_enabled) return;
    setRunning(true);
    setRecovered(false);
    setError(undefined);
    setEvents([]);
    setSnapshot(undefined);
    setEvaluation(undefined);
    setEvaluationRunId(undefined);
    setCaseId(undefined);
    cursorRef.current = 0;
    setTab("overview");
    let activeCaseId: string | undefined;
    let activeEvaluationRunId: string | undefined;
    let streamError: string | undefined;
    try {
      const thread = await client.threads.create({
        graphId: config.assistantId,
        metadata: {
          alert_ref: selected.alert_ref,
          provider_baseline_ref: baseline.provider_baseline_ref,
          evaluation_profile: "provider",
        },
      });
      setThreadId(thread.thread_id);
      window.localStorage.setItem(
        ACTIVE_RUN_KEY,
        JSON.stringify({ thread_id: thread.thread_id })
      );
      let statePollActive = false;
      const captureCanonicalRefs = async () => {
        if (statePollActive) return;
        statePollActive = true;
        try {
          const state = await client.threads.getState<JsonObject>(
            thread.thread_id
          );
          const values = state.values ?? {};
          activeCaseId =
            activeCaseId ??
            (values.case_id ? String(values.case_id) : undefined);
          activeEvaluationRunId =
            activeEvaluationRunId ??
            (values.evaluation_run_id
              ? String(values.evaluation_run_id)
              : undefined);
          if (activeCaseId && activeEvaluationRunId) {
            setCaseId(activeCaseId);
            setEvaluationRunId(activeEvaluationRunId);
            window.localStorage.setItem(
              ACTIVE_RUN_KEY,
              JSON.stringify({
                thread_id: thread.thread_id,
                case_id: activeCaseId,
                evaluation_run_id: activeEvaluationRunId,
              })
            );
            await syncCanonical(activeCaseId, activeEvaluationRunId);
          }
        } finally {
          statePollActive = false;
        }
      };
      const stateTimer = window.setInterval(() => {
        void captureCanonicalRefs().catch(() => undefined);
      }, 1000);
      const stream = client.runs.stream(thread.thread_id, config.assistantId, {
        input: {
          messages: [],
          alert_ref: selected.alert_ref,
          evaluation_profile: "provider",
          provider_baseline_id: baseline.provider_baseline_ref,
        },
        streamMode: "updates",
        streamResumable: true,
        onDisconnect: "continue",
      });
      try {
        for await (const chunk of stream) {
          const data = chunk.data as JsonObject;
          if (chunk.event === "error") {
            streamError = String(
              data?.message ?? data?.error ?? "LangGraph 调查运行失败"
            );
            continue;
          }
          if (!data || typeof data !== "object") continue;
          for (const rawOutput of Object.values(data)) {
            if (!rawOutput || typeof rawOutput !== "object") continue;
            const output = rawOutput as JsonObject;
            if (output.case_id) {
              activeCaseId = String(output.case_id);
              setCaseId(activeCaseId);
            }
            if (output.evaluation_run_id) {
              activeEvaluationRunId = String(output.evaluation_run_id);
              setEvaluationRunId(activeEvaluationRunId);
            }
            if (activeCaseId && activeEvaluationRunId) {
              await syncCanonical(activeCaseId, activeEvaluationRunId);
            }
          }
        }
      } finally {
        window.clearInterval(stateTimer);
      }
      await captureCanonicalRefs();
      if (!activeCaseId || !activeEvaluationRunId) {
        throw new Error("调查运行没有返回规范 EvaluationRun/Case 引用");
      }
      setCaseId(activeCaseId);
      setEvaluationRunId(activeEvaluationRunId);
      await syncCanonical(activeCaseId, activeEvaluationRunId);
      if (streamError) throw new Error(streamError);
    } catch (cause) {
      if (activeCaseId && activeEvaluationRunId) {
        await syncCanonical(activeCaseId, activeEvaluationRunId).catch(
          () => undefined
        );
      }
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setRunning(false);
    }
  }, [baseline, client, config.assistantId, runtime, selected, syncCanonical]);

  const tree = snapshot?.tree;
  const graph = snapshot?.graph;
  const queries = snapshot?.queries ?? [];
  const receipts = snapshot?.receipts ?? [];
  const validity = evaluation?.validity as JsonObject | undefined;

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-slate-100 text-slate-900">
      <header className="flex h-16 shrink-0 items-center justify-between border-b border-slate-800 bg-slate-950 px-5 text-white">
        <div className="flex items-center gap-3">
          <ShieldCheck className="h-6 w-6 text-teal-400" />
          <div>
            <div className="font-semibold">自主告警调查工作台</div>
            <div className="text-[10px] tracking-wider text-slate-400">
              DEEP AGENT · CANONICAL CASE EVENTS · REAL PROVIDER I/O
            </div>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <div
            className={`rounded-full px-3 py-1 text-xs font-semibold ${
              runtime?.provider_backed
                ? "bg-emerald-400/15 text-emerald-300"
                : "bg-red-400/15 text-red-300"
            }`}
          >
            {runtime?.provider_backed
              ? `${runtime.mode} · ${runtime.model}`
              : "真实模型未就绪"}
          </div>
          {runtime?.provider_backed && !runtime.token_budget_enforced ? (
            <div className="rounded-full bg-sky-400/15 px-3 py-1 text-xs font-semibold text-sky-300">
              Token 总预算关闭
            </div>
          ) : null}
          <Button
            variant="ghost"
            size="sm"
            className="text-slate-300 hover:bg-slate-800 hover:text-white"
            onClick={onSettings}
          >
            <Settings className="mr-2 h-4 w-4" />
            连接设置
          </Button>
        </div>
      </header>

      <div className="grid min-h-0 flex-1 grid-cols-[300px_minmax(0,1fr)_360px]">
        <aside className="overflow-y-auto border-r border-slate-200 bg-white p-4">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <div className="text-xs font-bold uppercase tracking-widest text-slate-400">
                Provider 告警目录
              </div>
              <div className="mt-1 text-sm font-semibold">待调查告警</div>
            </div>
            <button
              onClick={() => void loadCatalog()}
              className="rounded-lg p-2 text-slate-500 hover:bg-slate-100"
            >
              <RefreshCw
                className={`h-4 w-4 ${loading ? "animate-spin" : ""}`}
              />
            </button>
          </div>
          {alerts.map((alert) => (
            <button
              key={alert.alert_ref}
              onClick={() => setSelectedRef(alert.alert_ref)}
              className={`mb-3 w-full rounded-xl border p-4 text-left transition ${
                selected?.alert_ref === alert.alert_ref
                  ? "border-teal-600 bg-teal-50 shadow-sm"
                  : "border-slate-200 hover:border-slate-300"
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="rounded bg-red-100 px-2 py-1 text-[10px] font-bold text-red-700">
                  {alert.severity}
                </span>
                <span className="text-[10px] font-semibold text-slate-400">
                  {alert.status}
                </span>
              </div>
              <div className="mt-3 text-sm font-semibold leading-5">
                {alert.external_claim.title}
              </div>
              <div className="mt-3 flex items-center gap-1 text-[11px] text-slate-500">
                <Database className="h-3 w-3" />
                {baseline?.dataset_id}
              </div>
            </button>
          ))}
        </aside>

        <main className="min-w-0 overflow-y-auto p-6">
          {error && (
            <div className="mb-4 flex gap-3 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-800">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              {error}
            </div>
          )}
          {recovered && (
            <div className="mb-4 rounded-xl border border-sky-200 bg-sky-50 p-4 text-sm text-sky-900">
              事件游标出现缺口，页面已从 PostgreSQL
              精确规范快照恢复；未合成缺失步骤。
            </div>
          )}
          {!runtime?.evaluation_enabled && runtime && (
            <div className="mb-4 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
              <div className="font-semibold">真实能力评测已锁定</div>
              <div className="mt-1">
                {runtime.message} {runtime.missing_configuration.join("、")}
              </div>
            </div>
          )}
          {selected ? (
            <>
              <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
                <div className="flex items-start justify-between gap-6">
                  <div>
                    <div className="mb-2 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-teal-700">
                      <AlertTriangle className="h-4 w-4" />
                      结构化外部告警
                    </div>
                    <h1 className="text-xl font-bold">
                      {selected.external_claim.title}
                    </h1>
                    <p className="mt-3 text-sm leading-6 text-slate-600">
                      {selected.external_claim.summary}
                    </p>
                  </div>
                  <Button
                    onClick={() => void startInvestigation()}
                    disabled={running || !runtime?.evaluation_enabled}
                    className="shrink-0 bg-teal-700 hover:bg-teal-800"
                  >
                    {running ? (
                      <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    ) : (
                      <Play className="mr-2 h-4 w-4" />
                    )}
                    {running ? "自主调查中" : "启动真实调查"}
                  </Button>
                </div>
                <div className="mt-5 grid gap-3 border-t border-slate-100 pt-5 md:grid-cols-3">
                  <div className="text-xs">
                    <b>Provider</b>
                    <br />
                    {baseline?.dataset_id}@
                    {short(baseline?.dataset_version, 12)}
                  </div>
                  <div className="text-xs">
                    <b>授权时间窗</b>
                    <br />
                    {selected.allowed_time_range.start}
                    <br />
                    {selected.allowed_time_range.end}
                  </div>
                  <div className="text-xs">
                    <b>Evaluation / Case</b>
                    <br />
                    {short(evaluationRunId, 10)} / {short(caseId, 10)}
                  </div>
                </div>
              </section>

              <div className="mt-5 flex items-center gap-1 rounded-xl border border-slate-200 bg-white p-1">
                {(
                  [
                    ["overview", "总览", Activity],
                    ["tree", "调查树", GitBranch],
                    ["graph", "证据图", Boxes],
                    ["queries", "查询与 Receipt", ReceiptText],
                  ] as const
                ).map(([key, label, Icon]) => (
                  <button
                    key={key}
                    onClick={() => setTab(key)}
                    className={`flex items-center gap-2 rounded-lg px-4 py-2 text-xs font-semibold ${
                      tab === key
                        ? "bg-slate-900 text-white"
                        : "text-slate-500 hover:bg-slate-100"
                    }`}
                  >
                    <Icon className="h-4 w-4" />
                    {label}
                  </button>
                ))}
              </div>

              <section className="mt-4">
                {tab === "overview" && (
                  <div className="space-y-4">
                    <div className="grid gap-3 md:grid-cols-4">
                      <Metric
                        label="真实模型调用"
                        value={Number(
                          validity?.valid_model_invocation_count ?? 0
                        )}
                      />
                      <Metric label="Provider 查询" value={queries.length} />
                      <Metric label="Receipts" value={receipts.length} />
                      <Metric
                        label="规范关系"
                        value={Number(graph?.relations?.length ?? 0)}
                      />
                    </div>
                    {snapshot ? (
                      <div className="rounded-xl border border-slate-200 bg-white p-5">
                        <div className="flex items-center justify-between">
                          <div className="text-sm font-semibold">
                            当前规范状态
                          </div>
                          <span
                            className={`rounded-full px-3 py-1 text-[10px] font-bold ${phaseTone(
                              snapshot.canonical?.phase
                            )}`}
                          >
                            {snapshot.canonical?.phase ??
                              snapshot.evaluation_state}
                          </span>
                        </div>
                        <div className="mt-4 grid gap-3 md:grid-cols-3">
                          <div className="rounded-lg bg-slate-50 p-3 text-xs">
                            状态版本{" "}
                            <b>v{snapshot.canonical?.state_version ?? 0}</b>
                          </div>
                          <div className="rounded-lg bg-slate-50 p-3 text-xs">
                            Commit <b>{short(snapshot.canonical?.commit_id)}</b>
                          </div>
                          <div className="rounded-lg bg-slate-50 p-3 text-xs">
                            EvaluationValidity{" "}
                            <b>{String(validity?.status ?? "PENDING")}</b>
                          </div>
                        </div>
                        <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                          工程闭环、案件终态和隐藏证据召回是三项独立指标。运行中
                          API 不暴露隐藏真值；precision/recall/F1
                          仅在终态后的独立评测证据中展示。
                        </div>
                        {snapshot.report && (
                          <pre className="mt-4 max-h-96 overflow-auto whitespace-pre-wrap rounded-lg bg-slate-950 p-4 text-xs leading-6 text-slate-200">
                            {JSON.stringify(snapshot.report, null, 2)}
                          </pre>
                        )}
                      </div>
                    ) : (
                      <Empty text="启动后仅显示该次 EvaluationRun 真实产生的规范状态。" />
                    )}
                  </div>
                )}
                {tab === "tree" && <InvestigationTree tree={tree} />}
                {tab === "graph" && <EvidenceGraph graph={graph} />}
                {tab === "queries" && (
                  <div className="space-y-4">
                    {queries.map((query, index) => (
                      <div
                        key={String(query.action_id ?? index)}
                        className="rounded-xl border border-slate-200 bg-white p-4"
                      >
                        <div className="flex items-center justify-between">
                          <div className="font-semibold">
                            Round {String(query.round_no)} · QueryAction
                          </div>
                          <span className="rounded-full bg-sky-100 px-2 py-1 text-[10px] font-bold text-sky-700">
                            {String(query.state)}
                          </span>
                        </div>
                        <div className="mt-3 text-xs text-slate-600">
                          Intent:{" "}
                          {String(query.client_ref ?? query.intent_id ?? "")}
                        </div>
                        <pre className="mt-3 max-h-48 overflow-auto rounded-lg bg-slate-950 p-3 text-[10px] text-slate-200">
                          {JSON.stringify(
                            query.query_plan_json?.collection_scope ??
                              query.query_plan_json,
                            null,
                            2
                          )}
                        </pre>
                        {(query.attempts ?? []).map((attempt: JsonObject) => (
                          <div
                            key={String(attempt.attempt_id)}
                            className="mt-3 grid gap-2 rounded-lg bg-slate-50 p-3 text-xs md:grid-cols-4"
                          >
                            <div>Attempt {String(attempt.attempt_no)}</div>
                            <div>{String(attempt.state)}</div>
                            <div>{String(attempt.actual_rows)} rows</div>
                            <div>{String(attempt.actual_bytes)} bytes</div>
                          </div>
                        ))}
                      </div>
                    ))}
                    {receipts.map((receipt, index) => (
                      <div
                        key={String(receipt.receipt_id ?? index)}
                        className="rounded-xl border border-emerald-200 bg-emerald-50 p-4"
                      >
                        <div className="flex items-center gap-2 font-semibold">
                          <FileCheck2 className="h-4 w-4 text-emerald-600" />
                          Round {String(receipt.round_no)} Receipt ·{" "}
                          {String(receipt.validation_status)}
                        </div>
                        <div className="mt-2 text-xs text-slate-600">
                          {String(receipt.record_count)} records ·{" "}
                          {String(receipt.byte_count)} response bytes ·{" "}
                          {short(receipt.receipt_id, 12)}
                        </div>
                      </div>
                    ))}
                    {queries.length === 0 && receipts.length === 0 && (
                      <Empty text="模型 Intent 经确定性编译并真实查询后，QueryAction、Attempt 与 Receipt 会显示在这里。" />
                    )}
                  </div>
                )}
              </section>
            </>
          ) : (
            <Empty text="Provider 当前没有可用告警。" />
          )}
        </main>

        <aside className="overflow-y-auto border-l border-slate-200 bg-white p-5">
          <div className="mb-5">
            <div className="text-xs font-bold uppercase tracking-widest text-slate-400">
              规范 CaseEvent
            </div>
            <div className="mt-1 text-sm font-semibold">
              模型与确定性系统交替推进
            </div>
          </div>
          {events.map((event, index) => (
            <div key={event.event_id} className="relative flex gap-3 pb-5">
              <div className="relative z-10 mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-slate-900 text-white">
                {event.kind === "REPORT" ? (
                  <CheckCircle2 className="h-4 w-4 text-emerald-300" />
                ) : event.kind === "RECEIPT" ? (
                  <ReceiptText className="h-4 w-4 text-sky-300" />
                ) : (
                  <Search className="h-4 w-4 text-teal-300" />
                )}
              </div>
              {index < events.length - 1 && (
                <div className="absolute left-[13px] top-7 h-full w-px bg-slate-200" />
              )}
              <div className="min-w-0 pt-1">
                <div className="text-xs font-semibold text-slate-800">
                  {event.sequence}. {eventLabels[event.kind] ?? event.kind}
                </div>
                <div className="mt-1 break-all text-[10px] leading-4 text-slate-500">
                  {event.phase ?? ""} · v{event.state_version} ·{" "}
                  {short(event.subject_ref, 18)}
                  {event.status_code ? ` · ${event.status_code}` : ""}
                </div>
              </div>
            </div>
          ))}
          {events.length === 0 && (
            <Empty text="这里不播放预制步骤；启动后才显示 PostgreSQL 规范事件。" />
          )}
          {threadId && (
            <div className="mt-4 text-[10px] text-slate-400">
              LangGraph thread: {short(threadId, 12)}
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}

function PageContent() {
  const [config, setConfig] = useState<StandaloneConfig | null>(null);
  const [configOpen, setConfigOpen] = useState(false);
  useEffect(() => {
    const saved = getConfig();
    if (saved) setConfig(saved);
    else setConfigOpen(true);
  }, []);
  const save = useCallback((value: StandaloneConfig) => {
    saveConfig(value);
    setConfig(value);
  }, []);
  if (!config) {
    return (
      <>
        <ConfigDialog
          open={configOpen}
          onOpenChange={setConfigOpen}
          onSave={save}
        />
        <div className="flex h-screen items-center justify-center bg-slate-950 text-slate-300">
          请先配置 LangGraph 后端连接
        </div>
      </>
    );
  }
  return (
    <ClientProvider
      deploymentUrl={config.deploymentUrl}
      apiKey={
        config.langsmithApiKey ||
        process.env.NEXT_PUBLIC_LANGSMITH_API_KEY ||
        ""
      }
    >
      <ConfigDialog
        open={configOpen}
        onOpenChange={setConfigOpen}
        onSave={save}
        initialConfig={config}
      />
      <Workbench config={config} onSettings={() => setConfigOpen(true)} />
    </ClientProvider>
  );
}

export default function Home() {
  return (
    <Suspense
      fallback={
        <div className="flex h-screen items-center justify-center">
          加载工作台…
        </div>
      }
    >
      <PageContent />
    </Suspense>
  );
}
