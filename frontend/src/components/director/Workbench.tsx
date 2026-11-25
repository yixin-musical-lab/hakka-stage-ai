import { useEffect, useId, useState, type ReactNode } from "react";
import "./workbench.css";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, FieldLabel } from "@/components/ui/field";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import type { DirectorRun, Json, RunStatus, Usage } from "@/types/director";

export const modes = {
  project_bootstrap: "剧目受控联创",
  rehearsal_diagnose_patch: "跨模块排练诊断",
};
export const states: Record<RunStatus, string> = {
  PLANNING: "规划中",
  EXECUTING: "执行中",
  VERIFYING: "核验中",
  AWAITING_APPROVAL: "待审批",
  SUCCEEDED: "已完成",
  FAILED: "失败",
};
export const issues = {
  REGRESSED: "复发",
  OPEN: "待解决",
  IMPROVING: "改善中",
  RESOLVED: "已解决",
};
export const modules: Record<string, string> = {
  lesson_plan: "教案",
  musical_script: "剧本",
  song_adaptation: "唱段适配",
  musical_fusion: "歌舞融合",
  musical_fusion_plan: "歌舞融合",
  role_training: "角色训练",
  role_training_plan: "角色训练",
  rehearsal_review: "排练复盘",
};
export const corpora = {
  hakka_culture: "客家非遗",
  child_stage_safety: "少儿舞台安全",
  pedagogy_exemplar: "教学范例",
};
export const scopes = {
  lesson_plan: "教案",
  musical: "剧目创编",
  rehearsal: "排练复盘",
};
export const ages = {
  "6-8": "6–8 岁",
  "8-10": "8–10 岁",
  "10-12": "10–12 岁",
  all: "全龄通用",
};
export const fmt = (n: number) => n.toLocaleString("zh-CN");
export const pct = (n: number | undefined | null) => (n == null ? "—" : (n * 100).toFixed(1) + "%");
export const errorText = (e: unknown) => (e instanceof Error ? e.message : "请求未完成，请重试。");
export const showJson = (v: Json) => (typeof v === "string" ? v : JSON.stringify(v, null, 2));
export const cacheRate = (u: Partial<Usage>) =>
  u.prompt_tokens ? (u.cached_tokens ?? 0) / u.prompt_tokens : null;
export const runTitle = (run: DirectorRun) =>
  String(run.goal_input.theme || run.goal_input.rehearsal_content || modes[run.mode]);

/** 独立读取每个面板；筛选或卸载会取消旧请求，避免迟到响应覆盖当前选择。 */
export function useResource<T>(load: (signal: AbortSignal) => Promise<T>) {
  const [state, setState] = useState<{
    data?: T;
    error?: string;
    loading: boolean;
  }>({ loading: true });
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setState({ loading: true });
    void load(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setState({ data, loading: false });
      })
      .catch((e) => {
        if (!controller.signal.aborted) setState({ error: errorText(e), loading: false });
      });
    return () => controller.abort();
  }, [load, revision]);
  return { ...state, retry: () => setRevision((n) => n + 1) };
}

export function Panel({
  title,
  action,
  children,
}: {
  title: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Card className="dir-panel">
      <CardHeader>
        <div className="dir-row">
          <CardTitle role="heading" aria-level={2}>
            {title}
          </CardTitle>
          {action}
        </div>
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}
export function LoadState({
  loading,
  error,
  retry,
}: {
  loading: boolean;
  error?: string;
  retry: () => void;
}) {
  if (error)
    return (
      <div className="dir-error" role="alert">
        {error}{" "}
        <Button type="button" size="sm" variant="outline" onClick={retry}>
          重试
        </Button>
      </div>
    );
  return loading ? (
    <p className="dir-muted" role="status">
      正在读取…
    </p>
  ) : null;
}
export function Status({ value }: { value: string }) {
  const labels: Record<string, string> = {
    ...states,
    ...issues,
    PENDING: "待审批",
    ACCEPTED: "已采纳",
    REJECTED: "已驳回",
    CONFLICT: "版本冲突",
    RUNNING: "执行中",
    COMPLETED: "已完成",
  };
  return (
    <Badge
      variant={
        ["FAILED", "CONFLICT", "REGRESSED"].includes(value)
          ? "destructive"
          : value === "AWAITING_APPROVAL" || value === "PENDING"
            ? "default"
            : "secondary"
      }
    >
      {labels[value] ?? value}
    </Badge>
  );
}
export function Choice({
  label,
  value,
  options,
  onChange,
  empty,
  disabled,
}: {
  label: string;
  value: string;
  options: Record<string, string>;
  onChange: (v: string) => void;
  empty?: string;
  disabled?: boolean;
}) {
  const id = useId();
  return (
    <Field>
      <FieldLabel htmlFor={id}>{label}</FieldLabel>
      <Select
        value={value || "__empty__"}
        onValueChange={(v) => onChange(v === "__empty__" ? "" : v)}
        disabled={disabled}
      >
        <SelectTrigger id={id} className="w-full">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectGroup>
            {empty && <SelectItem value="__empty__">{empty}</SelectItem>}
            {Object.entries(options).map(([key, name]) => (
              <SelectItem key={key} value={key}>
                {name}
              </SelectItem>
            ))}
          </SelectGroup>
        </SelectContent>
      </Select>
    </Field>
  );
}
export function Stats({ items }: { items: [string, string | number][] }) {
  return (
    <dl className="dir-stats">
      {items.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
