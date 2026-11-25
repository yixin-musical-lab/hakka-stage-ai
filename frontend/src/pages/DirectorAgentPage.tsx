import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { Tabs } from "radix-ui";
import { Activity, ArrowRight, BookOpen, Clapperboard, ClipboardList, RotateCcw, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { FieldGroup } from "@/components/ui/field";
import { NumberField, TextareaField, TextField } from "@/components/ui/FormFields";
import { PageTitle } from "@/components/ui/PageTitle";
import {
  Choice,
  LoadState,
  Panel,
  Status,
  ages,
  cacheRate,
  corpora,
  errorText,
  fmt,
  modes,
  pct,
  runTitle,
  states,
  useResource,
} from "@/components/director/Workbench";
import {
  createDirectorRun,
  fetchMusicalScripts,
  listDirectorRuns,
  resumeDirectorRun,
  searchKnowledge,
  seedKnowledge,
} from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import type { Age, Corpus, KnowledgeHit, Mode, RunRequest, RunStatus } from "@/types/director";

function LaunchPanel() {
  const navigate = useNavigate();
  const scripts = useResource(fetchMusicalScripts);
  const [mode, setMode] = useState<Mode>("project_bootstrap");
  const [goal, setGoal] = useState({
    theme: "",
    duration_minutes: 10,
    actor_count: 12,
    age_group: "8-10岁",
    stage_space: "6m×8m 普通教室",
    source_song: "月光光",
    rehearsal_days: 3,
    session_minutes: 40,
  });
  const [scriptId, setScriptId] = useState(""),
    [notes, setNotes] = useState(""),
    [scene, setScene] = useState("");
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  // 诊断需要已有正文。从选定剧本配对提交 project_id 与 script_id，防止跨剧目取错稿件。
  const available = (scripts.data ?? []).filter((s) => ["generated", "reviewed"].includes(s.status));
  const current = available.find((s) => s.id === scriptId);
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    let body: RunRequest;
    if (mode === "project_bootstrap") {
      if (!goal.theme.trim() || !goal.source_song.trim() || !goal.stage_space.trim()) {
        setError("请填写主题、场地与参考曲目。");
        return;
      }
      body = { mode, goal_input: { ...goal, theme: goal.theme.trim() } };
    } else {
      if (!current || !notes.trim()) {
        setError("请选择剧本并填写现场观察。");
        return;
      }
      body = {
        mode,
        project_id: current.project_id,
        goal_input: {
          script_id: current.id,
          observation_notes: notes.trim(),
          related_scene: scene.trim(),
        },
      };
    }
    setBusy(true);
    setError("");
    try {
      const run = await createDirectorRun(body);
      navigate("/director-agent/runs/" + run.id);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Tabs.Root
      value={mode}
      onValueChange={(v) => {
        setMode(v as Mode);
        setError("");
      }}
      className="dir-launch"
    >
      <div className="dir-launch-nav">
        <h2>发起编导任务</h2>
        <Tabs.List aria-label="编导模式">
          <Tabs.Trigger value="project_bootstrap">
            <Clapperboard />
            剧目受控联创
          </Tabs.Trigger>
          <Tabs.Trigger value="rehearsal_diagnose_patch">
            <ClipboardList />
            跨模块排练诊断
          </Tabs.Trigger>
        </Tabs.List>
        <p>
          {mode === "project_bootstrap"
            ? "从剧目主题开始，依次生成剧本、唱段、歌舞融合方案与角色训练计划。"
            : "根据教师的现场观察生成复盘，跨模块修订将进入提案审阅。"}
        </p>
      </div>
      <form onSubmit={submit} className="dir-launch-form">
        <Tabs.Content value="project_bootstrap">
          <FieldGroup className="dir-fields">
            <TextField label="剧目主题" value={goal.theme} onChange={(v) => setGoal({ ...goal, theme: v })} />
            <TextField
              label="参考曲目"
              value={goal.source_song}
              onChange={(v) => setGoal({ ...goal, source_song: v })}
            />
            <NumberField
              label="总时长（分钟）"
              value={goal.duration_minutes}
              onChange={(v) => setGoal({ ...goal, duration_minutes: v })}
            />
            <NumberField
              label="演员人数"
              value={goal.actor_count}
              onChange={(v) => setGoal({ ...goal, actor_count: v })}
            />
            <Choice
              label="演员年龄段"
              value={goal.age_group}
              options={{
                "6-8岁": "6–8 岁",
                "8-10岁": "8–10 岁",
                "10-12岁": "10–12 岁",
              }}
              onChange={(v) => setGoal({ ...goal, age_group: v })}
            />
            <TextField
              label="排练场地"
              value={goal.stage_space}
              onChange={(v) => setGoal({ ...goal, stage_space: v })}
            />
            <NumberField
              label="排练天数"
              value={goal.rehearsal_days}
              onChange={(v) => setGoal({ ...goal, rehearsal_days: v })}
            />
            <NumberField
              label="单次训练（分钟）"
              value={goal.session_minutes}
              onChange={(v) => setGoal({ ...goal, session_minutes: v })}
            />
          </FieldGroup>
        </Tabs.Content>
        <Tabs.Content value="rehearsal_diagnose_patch">
          <FieldGroup>
            <LoadState {...scripts} />
            <Choice
              label="已有剧本"
              value={scriptId}
              options={Object.fromEntries(available.map((s) => [s.id, s.title]))}
              empty={available.length ? "请选择已生成的剧本" : "暂无已生成剧本"}
              onChange={setScriptId}
            />
            {current && <small className="dir-mono">剧目编号 {current.project_id}</small>}
            <TextareaField label="排练现场观察" value={notes} onChange={setNotes} />
            <TextField label="目标幕次（可选）" value={scene} required={false} onChange={setScene} />
          </FieldGroup>
        </Tabs.Content>
        {error && (
          <p role="alert" className="dir-error">
            {error}
          </p>
        )}
        <div className="dir-form-actions">
          <Button disabled={busy || (mode === "rehearsal_diagnose_patch" && !current)}>
            {busy ? "正在提交…" : mode === "project_bootstrap" ? "一键发起联创" : "发起联动诊断"}
            <ArrowRight data-icon="inline-end" />
          </Button>
        </div>
      </form>
    </Tabs.Root>
  );
}

function History() {
  const [mode, setMode] = useState(""),
    [status, setStatus] = useState("");
  const results = useResource(
    useCallback(
      (signal: AbortSignal) =>
        listDirectorRuns(
          {
            mode: (mode as Mode) || undefined,
            status: (status as RunStatus) || undefined,
          },
          signal,
        ),
      [mode, status],
    ),
  );
  const [busy, setBusy] = useState(""),
    [error, setError] = useState("");
  const navigate = useNavigate();
  async function resume(id: string) {
    setBusy(id);
    setError("");
    try {
      await resumeDirectorRun(id);
      navigate("/director-agent/runs/" + id);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy("");
    }
  }
  return (
    <Panel title="历史运行">
      <div className="dir-fields">
        <Choice label="运行模式" empty="全部模式" options={modes} value={mode} onChange={setMode} />
        <Choice label="运行状态" empty="全部状态" options={states} value={status} onChange={setStatus} />
      </div>
      <LoadState {...results} />
      {error && <p role="alert">{error}</p>}
      {results.data?.length === 0 && <p className="dir-empty">当前筛选下没有运行记录。</p>}
      <div className="dir-records">
        {results.data?.map((run) => (
          <article key={run.id}>
            <div className="dir-row">
              <Link className="dir-record-title" to={"/director-agent/runs/" + run.id}>
                {runTitle(run)} <ArrowRight size={15} />
              </Link>
              <Status value={run.status} />
            </div>
            <small>
              {modes[run.mode]} · {formatDateTime(run.created_at)}
            </small>
            <code>Trace {run.trace_id}</code>
            <div className="dir-row">
              <span>
                Token{" "}
                {fmt((run.usage_summary.prompt_tokens ?? 0) + (run.usage_summary.completion_tokens ?? 0))} ·
                缓存 {pct(cacheRate(run.usage_summary))} · 修复 {run.guardrail_summary.repair_rounds ?? 0} 轮
              </span>
              {run.status === "FAILED" && (
                <Button size="sm" variant="outline" disabled={!!busy} onClick={() => void resume(run.id)}>
                  <RotateCcw />
                  断点续跑
                </Button>
              )}
            </div>
          </article>
        ))}
      </div>
    </Panel>
  );
}

function KnowledgeSearch() {
  const [q, setQ] = useState(""),
    [corpus, setCorpus] = useState(""),
    [age, setAge] = useState("");
  const [hits, setHits] = useState<KnowledgeHit[] | null>(null),
    [busy, setBusy] = useState(false),
    [seeding, setSeeding] = useState(false);
  const [error, setError] = useState(""),
    [receipt, setReceipt] = useState("");
  const ctrl = useRef<AbortController | null>(null);
  useEffect(() => () => ctrl.current?.abort(), []);
  async function search(e: FormEvent) {
    e.preventDefault();
    if (!q.trim()) return;
    ctrl.current?.abort();
    const controller = new AbortController();
    ctrl.current = controller;
    setBusy(true);
    setError("");
    setHits(null);
    try {
      const data = await searchKnowledge(
        {
          q: q.trim(),
          corpus_type: (corpus as Corpus) || undefined,
          age_band: (age as Age) || undefined,
        },
        controller.signal,
      );
      if (!controller.signal.aborted) setHits(data);
    } catch (e) {
      if (!controller.signal.aborted) setError(errorText(e));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  async function seed() {
    setSeeding(true);
    setReceipt("");
    try {
      const r = await seedKnowledge();
      setReceipt(
        `共 ${r.documents} 篇 / ${r.chunks} 块 · 新增 ${r.created}、更新 ${r.updated}、跳过 ${r.skipped}`,
      );
    } catch (e) {
      setReceipt(errorText(e));
    } finally {
      setSeeding(false);
    }
  }
  const score = (n: number | null) => (n === null ? "—" : n.toFixed(4));
  return (
    <Panel title="知识库速查" action={<BookOpen aria-hidden />}>
      <form onSubmit={search}>
        <FieldGroup>
          <TextField label="检索词" value={q} onChange={setQ} />
          <div className="dir-fields">
            <Choice label="语料类别" empty="全部语料" options={corpora} value={corpus} onChange={setCorpus} />
            <Choice label="年龄标签" empty="全部年龄" options={ages} value={age} onChange={setAge} />
          </div>
          <div className="dir-row">
            <Button disabled={busy || !q.trim()}>
              <Search />
              {busy ? "正在检索…" : "混合检索"}
            </Button>
            <Button type="button" variant="outline" disabled={seeding} onClick={() => void seed()}>
              {seeding ? "正在同步…" : "同步种子库"}
            </Button>
          </div>
        </FieldGroup>
      </form>
      {receipt && <p role="status">{receipt}</p>}
      {error && <p role="alert">{error}</p>}
      {hits?.length === 0 && <p className="dir-empty">本次检索没有匹配分块。</p>}
      <div className="dir-records">
        {hits?.map((hit) => (
          <article key={hit.chunk_code}>
            <div className="dir-row">
              <strong>{hit.title}</strong>
              <Badge variant="secondary">[{hit.chunk_code}]</Badge>
            </div>
            <p>{hit.content}</p>
            <small>
              {corpora[hit.corpus_type]} · {ages[hit.age_band]}
            </small>
            <code>
              Dense {score(hit.dense_score)} · Sparse {score(hit.sparse_score)} · RRF {score(hit.rrf_score)}
            </code>
            <details>
              <summary>资料出处</summary>
              <p>{hit.source_ref}</p>
            </details>
          </article>
        ))}
      </div>
    </Panel>
  );
}

export function DirectorAgentPage() {
  return (
    <main className="page-frame dir-page">
      <PageTitle
        eyebrow="创编与排演"
        title="总编导工作台"
        description="发起剧目联创或排练诊断，跟踪运行并审阅跨模块修订。"
        action={
          <Button asChild variant="outline">
            <Link to="/harness">
              <Activity />
              质量与记忆看板
            </Link>
          </Button>
        }
      />
      <LaunchPanel />
      <div className="dir-columns">
        <History />
        <KnowledgeSearch />
      </div>
    </main>
  );
}
