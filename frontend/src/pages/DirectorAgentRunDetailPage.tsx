import { useEffect, useState } from "react";
import { Link, useParams } from "react-router";
import { ArrowLeft, Check, RotateCcw, X } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { TextField } from "@/components/ui/FormFields";
import { PageTitle } from "@/components/ui/PageTitle";
import {
  Panel,
  Stats,
  Status,
  cacheRate,
  errorText,
  fmt,
  modes,
  modules,
  pct,
  runTitle,
  showJson,
} from "@/components/director/Workbench";
import {
  applyDirectorProposal,
  getDirectorRunDetail,
  ProposalConflictError,
  rejectDirectorProposal,
  resumeDirectorRun,
} from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import type { ConflictInfo, DirectorStep, Proposal, RunDetail, Violation } from "@/types/director";

function Violations({ items }: { items: Violation[] }) {
  return items.map((v, i) => (
    <div className="dir-violation" key={i}>
      <strong>
        {v.guard_name} · {v.code}
      </strong>
      <code>{v.json_path}</code>
      <div>期望 {showJson(v.expected)}</div>
      <div>实际 {showJson(v.actual)}</div>
      <p>{v.fix_hint}</p>
    </div>
  ));
}

function Timeline({ steps }: { steps: DirectorStep[] }) {
  // repair.1 对应原稿核验，repair.2 对应首轮复检，按同一产物的账本键关联前后证据。
  const reports = new Map(steps.map((s) => [s.step_key, s.guardrail_report]));
  return (
    <Panel title="执行轨迹" action={<Badge variant="outline">{steps.length} 个检查点</Badge>}>
      {!steps.length && <p className="dir-empty">任务已入队，等待 Worker 写入首个检查点。</p>}
      <ol className="dir-track">
        {[...steps]
          .sort((a, b) => a.step_index - b.step_index)
          .map((step) => {
            const m = step.context_metrics,
              g = step.guardrail_report;
            const previous = g.round
              ? reports.get(
                  step.step_key.replace(
                    /\.repair\.\d+$/,
                    g.round === 1 ? ".verify" : ".repair." + (g.round - 1),
                  ),
                )
              : undefined;
            return (
              <li key={step.step_key}>
                <div className="dir-track-head">
                  <code>{step.step_key}</code>
                  <Status value={step.status} />
                </div>
                <p className="dir-muted">
                  {step.step_type} · {step.model_tier}
                  {step.model && " / " + step.model} · {fmt(step.latency_ms)} ms
                </p>
                <div className="dir-chips">
                  <span>输入 {fmt(step.prompt_tokens)}</span>
                  <span>输出 {fmt(step.completion_tokens)}</span>
                  <span>缓存 {fmt(step.cached_tokens)}</span>
                  {m.compression_ratio !== undefined && <span>压缩 {pct(m.compression_ratio)}</span>}
                </div>
                {!!m.rag_chunk_codes?.length && (
                  <div className="dir-chips">
                    {m.rag_chunk_codes.map((c) => (
                      <Badge key={c} variant="outline">
                        [{c}]
                      </Badge>
                    ))}
                  </div>
                )}
                {!!step.tool_interactions.length && (
                  <details>
                    <summary>工具记录 · {step.tool_interactions.length}</summary>
                    {step.tool_interactions.map((call, i) => (
                      <div key={i}>
                        <strong>
                          {call.tool === "propose_artifact_patch" ? "暂存写入" : "只读探针"} · {call.tool}
                        </strong>
                        <pre className="dir-json">{JSON.stringify(call.arguments ?? {}, null, 2)}</pre>
                      </div>
                    ))}
                  </details>
                )}
                {g.passed !== undefined && (
                  <details open={!g.passed || g.round !== undefined}>
                    <summary>
                      {g.passed ? "核验通过" : "发现违规"}
                      {g.round !== undefined &&
                        ` · 第 ${g.round} 轮修复 · 违规 ${g.violations_before} → ${g.violations_after}`}
                    </summary>
                    {!!previous?.violations?.length && (
                      <details>
                        <summary>修复前的违规详情</summary>
                        <Violations items={previous.violations} />
                      </details>
                    )}
                    {g.violations?.length ? <Violations items={g.violations} /> : <p>本次核验无剩余违规。</p>}
                  </details>
                )}
              </li>
            );
          })}
      </ol>
    </Panel>
  );
}

function ProposalCard({ proposal: p, refresh }: { proposal: Proposal; refresh: () => void }) {
  const [reason, setReason] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [conflict, setConflict] = useState<ConflictInfo | null>(null);
  const [decided, setDecided] = useState(false);
  async function decide(accept: boolean) {
    if (busy || decided) return;
    setBusy(true);
    setError("");
    try {
      if (accept) await applyDirectorProposal(p.id);
      else await rejectDirectorProposal(p.id, reason.trim());
      setDecided(true);
      refresh();
    } catch (e) {
      // 服务端已把这条提案标记为冲突；保留 409 携带的人工最新值，同时刷新其它提案。
      if (e instanceof ProposalConflictError) {
        setConflict(e.conflict);
        setDecided(true);
        refresh();
      } else {
        setError(errorText(e));
        refresh();
      }
    } finally {
      setBusy(false);
    }
  }
  return (
    <article className="dir-proposal">
      <div className="dir-row">
        <small>
          {modules[p.target_type] ?? p.target_type} · {p.operation === "append" ? "追加" : "替换"} ·{" "}
          {{ low: "低", medium: "中", high: "高" }[p.risk_level]}风险
        </small>
        <Status value={p.status} />
      </div>
      <h3>{p.target_title}</h3>
      <div className="dir-chips">
        <code>{p.json_path}</code>
        <small>基线 {p.base_version_hash.slice(0, 8)}</small>
      </div>
      <div className="dir-diff">
        <div>
          <strong>修改前</strong>
          <pre>{showJson(p.before_value)}</pre>
        </div>
        <div>
          <strong>{p.operation === "append" ? "追加内容" : "修改后"}</strong>
          <pre>{showJson(p.after_value)}</pre>
        </div>
      </div>
      <p>{p.rationale}</p>
      <div className="dir-chips">
        {p.citations.map((c, i) => (
          <Badge variant="outline" key={i} title={typeof c === "string" ? c : (c.excerpt ?? undefined)}>
            {typeof c === "string" ? c : "[" + c.chunk_code + "]"}
          </Badge>
        ))}
      </div>
      {p.status === "PENDING" && !decided && (
        <div className="dir-decision">
          <TextField label="驳回原因（可选）" required={false} value={reason} onChange={setReason} />
          <div className="dir-chips">
            <Button disabled={busy} onClick={() => void decide(true)}>
              <Check />
              采纳并合并
            </Button>
            <Button disabled={busy} variant="outline" onClick={() => void decide(false)}>
              <X />
              驳回
            </Button>
          </div>
        </div>
      )}
      {p.decision_reason && <p>驳回原因 · {p.decision_reason}</p>}
      {conflict && (
        <div className="dir-error" role="alert">
          <strong>{conflict.message}</strong>
          <p>
            人工最新值 · <code>{conflict.json_path}</code>
          </p>
          <pre>{showJson(conflict.current_value)}</pre>
          <small>
            预期 {conflict.expected_hash.slice(0, 8)} · 当前{" "}
            {conflict.current_hash?.slice(0, 8) ?? "目标已移除"}
          </small>
        </div>
      )}
      {error && (
        <p className="dir-error" role="alert">
          {error}
        </p>
      )}
    </article>
  );
}

function RunView({ id }: { id: string }) {
  const [data, setData] = useState<RunDetail | null>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [revision, setRevision] = useState(0);
  const refresh = () => setRevision((n) => n + 1);
  useEffect(() => {
    // 串行轮询避免慢请求互相覆盖；卸载、审批刷新和切换运行都会取消在途请求。
    const controller = new AbortController();
    let timer: number | undefined;
    let active = false;
    const poll = async () => {
      try {
        const value = await getDirectorRunDetail(id, controller.signal);
        if (controller.signal.aborted) return;
        setData(value);
        setError("");
        active = ["PLANNING", "EXECUTING", "VERIFYING"].includes(value.status);
      } catch (e) {
        if (controller.signal.aborted) return;
        setError(errorText(e));
      }
      if (active && !controller.signal.aborted) timer = window.setTimeout(() => void poll(), 3000);
    };
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [id, revision]);
  async function resume() {
    setBusy(true);
    try {
      await resumeDirectorRun(id);
      refresh();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const registry = data?.entity_registry;
  // 续跑期间主表可能仍保留上次失败的汇总，优先采用最新步骤账本。
  const usage = data?.steps.length
    ? data.steps.reduce(
        (v, s) => ({
          prompt_tokens: v.prompt_tokens + s.prompt_tokens,
          completion_tokens: v.completion_tokens + s.completion_tokens,
          cached_tokens: v.cached_tokens + s.cached_tokens,
        }),
        { prompt_tokens: 0, completion_tokens: 0, cached_tokens: 0 },
      )
    : (data?.usage_summary ?? {});
  return (
    <main className="page-frame dir-page">
      <PageTitle
        eyebrow="总编导运行"
        title={data ? runTitle(data) : "运行详情"}
        description={data ? modes[data.mode] + " · " + formatDateTime(data.created_at) : "正在读取运行记录"}
        action={
          <Button asChild variant="outline">
            <Link to="/director-agent">
              <ArrowLeft />
              返回工作台
            </Link>
          </Button>
        }
      />
      {error && (
        <p className="dir-error" role="alert">
          {error}{" "}
          <Button variant="outline" size="sm" onClick={refresh}>
            重新读取
          </Button>
        </p>
      )}
      {data && (
        <>
          <Panel title="运行总览" action={<Status value={data.status} />}>
            <code>Trace {data.trace_id}</code>
            <Stats
              items={[
                ["输入 Token", fmt(usage.prompt_tokens ?? 0)],
                ["输出 Token", fmt(usage.completion_tokens ?? 0)],
                ["KV Cache 命中率", pct(cacheRate(usage))],
                [
                  "局部修复",
                  (data.steps.length
                    ? data.steps.filter((s) => s.step_type === "CRITIQUE_REPAIR").length
                    : (data.guardrail_summary.repair_rounds ?? 0)) + " 轮",
                ],
              ]}
            />
            {data.error_message && (
              <p className="dir-error" role="alert">
                {data.error_message}
              </p>
            )}
            {data.status === "FAILED" && (
              <Button disabled={busy} onClick={() => void resume()}>
                <RotateCcw />
                断点续跑
              </Button>
            )}
            <details>
              <summary>冻结的剧目契约</summary>
              {registry?.acts ? (
                <>
                  <p>
                    {registry.age_group} · {registry.actor_count} 人 · {registry.duration_minutes} 分钟 ·{" "}
                    {registry.stage_space || "场地未指定"}
                  </p>
                  <p>
                    角色 ·{" "}
                    {registry.characters?.map((c) => c.name + "（" + c.role_type + "）").join("、") ||
                      "尚未登记"}
                  </p>
                  <p>{registry.acts.map((a) => a.name + " " + a.duration_minutes + " 分钟").join(" / ")}</p>
                  {registry.forbidden_content && <p>禁忌项 · {registry.forbidden_content}</p>}
                </>
              ) : (
                <p>剧目契约尚未生成。</p>
              )}
            </details>
          </Panel>
          <div className="dir-columns dir-review">
            <Timeline steps={data.steps} />
            <Panel
              title="跨模块提案"
              action={
                <Badge variant="outline">
                  {data.proposals.filter((p) => p.status === "PENDING").length} 条待审批
                </Badge>
              }
            >
              {data.proposals.length ? (
                data.proposals.map((p) => <ProposalCard key={p.id} proposal={p} refresh={refresh} />)
              ) : (
                <p className="dir-empty">本次运行暂无待审阅提案。</p>
              )}
            </Panel>
          </div>
        </>
      )}
    </main>
  );
}
export function DirectorAgentRunDetailPage() {
  const { runId = "" } = useParams();
  return <RunView key={runId} id={runId} />;
}
