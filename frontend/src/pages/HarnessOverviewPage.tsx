import { useCallback, useMemo, useState } from "react";
import { Link } from "react-router";
import { Clapperboard } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { PageTitle } from "@/components/ui/PageTitle";
import {
  Choice,
  LoadState,
  Panel,
  Stats,
  Status,
  fmt,
  issues,
  modules,
  pct,
  scopes,
  states,
  useResource,
} from "@/components/director/Workbench";
import {
  fetchMusicalScripts,
  getHarnessOverview,
  getRehearsalLedger,
  listTeacherPreferences,
} from "@/lib/api";
import type { IssueStatus, RunStatus, Scope } from "@/types/director";

function Rate({ label, value, note }: { label: string; value: number; note: string }) {
  return (
    <div className="dir-rate">
      <div className="dir-row">
        <strong>{label}</strong>
        <span>{pct(value)}</span>
      </div>
      <Progress value={value * 100} aria-label={label} aria-valuenow={Math.round(value * 100)} />
      <small>{note}</small>
    </div>
  );
}
function ProjectLedger({ id }: { id: string }) {
  const result = useResource(useCallback((signal: AbortSignal) => getRehearsalLedger(id, signal), [id]));
  return (
    <>
      <LoadState {...result} />
      {result.data && (
        <>
          <Stats
            items={Object.entries(issues).map(([key, label]) => [
              label,
              result.data!.status_counts[key as IssueStatus] ?? 0,
            ])}
          />
          {!result.data.items.length && <p className="dir-empty">这个剧目还没有排练问题记录。</p>}
          {result.data.items.map((item) => (
            <article className="dir-ledger" key={item.issue_code}>
              <div className="dir-row">
                <strong>
                  {item.issue_code} · {item.category}
                </strong>
                <Status value={item.status} />
              </div>
              <p>{item.summary}</p>
              <small>
                {item.target_role_or_scene || "全剧"} · 出现 {item.occurrence_count} 轮
              </small>
              <details>
                <summary>逐轮记录 · {item.timeline.length}</summary>
                <ol className="dir-track">
                  {item.timeline.map((e) => (
                    <li key={e.review_id}>
                      <div className="dir-row">
                        <Link to={"/rehearsal-reviews/" + e.review_id}>{e.event_date} 复盘</Link>
                        <Status value={e.status} />
                      </div>
                      <p>{e.kind === "highlight" ? e.highlight : e.summary}</p>
                    </li>
                  ))}
                </ol>
              </details>
            </article>
          ))}
        </>
      )}
    </>
  );
}
export function HarnessOverviewPage() {
  const overview = useResource(getHarnessOverview),
    scripts = useResource(fetchMusicalScripts);
  const [scope, setScope] = useState(""),
    [selected, setSelected] = useState("");
  const preferences = useResource(
    useCallback(
      (signal: AbortSignal) => listTeacherPreferences((scope as Scope) || undefined, signal),
      [scope],
    ),
  );
  // 原剧本列表包含 project_id。按剧目去重，避免同一剧目的多个剧本出现多个账本入口。
  const projects = useMemo(
    () => Object.fromEntries((scripts.data ?? []).map((s) => [s.project_id, s.title])),
    [scripts.data],
  );
  const project = selected || Object.keys(projects)[0] || "";
  const o = overview.data;
  return (
    <main className="page-frame dir-page">
      <PageTitle
        eyebrow="Harness"
        title="质量与记忆看板"
        description="从人工确认稿、模型用量和逐轮排练记录观察创编质量。"
        action={
          <Button asChild variant="outline">
            <Link to="/director-agent">
              <Clapperboard />
              总编导工作台
            </Link>
          </Button>
        }
      />
      <LoadState {...overview} />
      {o && (
        <>
          <Panel title="质量与用量">
            <Stats
              items={[
                ["已确认产物", o.total_metrics],
                ["平均初稿保留率", pct(o.overall_retention_rate)],
                [
                  "输入 / 输出 Token",
                  fmt(o.token_usage.prompt_tokens) + " / " + fmt(o.token_usage.completion_tokens),
                ],
                ["KV Cache 命中率", pct(o.token_usage.cache_hit_rate)],
              ]}
            />
            <p className="dir-muted">缓存命中 {fmt(o.token_usage.cached_tokens)} 个输入 Token</p>
            {o.overall_retention_rate !== null && (
              <Rate
                label="总体保留率"
                value={o.overall_retention_rate}
                note={o.total_metrics + " 份确认稿"}
              />
            )}
            <div className="dir-chips" aria-label="智能体运行状态">
              {Object.entries(states).map(([k, v]) => (
                <span key={k}>
                  {v} <b>{o.run_status_counts[k as RunStatus] ?? 0}</b>
                </span>
              ))}
            </div>
          </Panel>
          <div className="dir-columns">
            <Panel title="分模块初稿保留率">
              {o.by_module.map((m) => (
                <Rate
                  key={m.artifact_type}
                  label={modules[m.artifact_type] ?? m.artifact_type}
                  value={m.average_retention_rate}
                  note={m.sample_count + " 份确认稿"}
                />
              ))}
              {!o.by_module.length && <p className="dir-empty">尚无人工确认稿。</p>}
            </Panel>
            <Panel title="高频修改字段 · Top 10">
              <ol className="dir-ranked">
                {o.top_modified_fields.slice(0, 10).map((f) => (
                  <li key={f.field}>
                    <code>{f.field}</code>
                    <span>{f.count} 份</span>
                  </li>
                ))}
              </ol>
              {!o.top_modified_fields.length && <p className="dir-empty">暂无字段修订记录。</p>}
            </Panel>
          </div>
        </>
      )}
      <div className="dir-columns">
        <Panel title="我的修订偏好">
          <Choice label="业务范围" empty="全部范围" options={scopes} value={scope} onChange={setScope} />
          <LoadState {...preferences} />
          {preferences.data?.map((p) => (
            <article className="dir-ledger" key={p.scope + p.preference_key}>
              <strong>{p.rule_text}</strong>
              <Rate
                label="置信度"
                value={p.confidence}
                note={scopes[p.scope] + " · " + p.evidence_count + " 份独立产物证据"}
              />
              <details>
                <summary>修订证据</summary>
                <ul>
                  {p.sample_diffs.map((s) => (
                    <li key={s.artifact_id}>
                      {modules[s.artifact_type] ?? s.artifact_type} · {s.diff}
                    </li>
                  ))}
                </ul>
              </details>
            </article>
          ))}
          {preferences.data?.length === 0 && <p className="dir-empty">当前范围尚未积累修订偏好。</p>}
        </Panel>
        <Panel title="跨轮次排练账本">
          <LoadState {...scripts} />
          <Choice
            label="选择剧目"
            value={project}
            empty="暂无可选剧目"
            options={projects}
            onChange={setSelected}
          />
          {project && <ProjectLedger key={project} id={project} />}
        </Panel>
      </div>
    </main>
  );
}
