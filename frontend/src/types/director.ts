/** 编导、知识库与记忆 API 的线协议。旧账本的指标字典可能为空。 */
export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
export type Mode = "project_bootstrap" | "rehearsal_diagnose_patch";
export type RunStatus = "PLANNING" | "EXECUTING" | "VERIFYING" | "AWAITING_APPROVAL" | "SUCCEEDED" | "FAILED";
export type Corpus = "hakka_culture" | "child_stage_safety" | "pedagogy_exemplar";
export type Age = "6-8" | "8-10" | "10-12" | "all";
export type Scope = "lesson_plan" | "musical" | "rehearsal";
export type IssueStatus = "REGRESSED" | "OPEN" | "IMPROVING" | "RESOLVED";
export type BootstrapGoal = {
  theme: string;
  duration_minutes?: number;
  actor_count?: number;
  age_group?: string;
  stage_space?: string;
  source_song?: string;
  rehearsal_days?: number;
  session_minutes?: number;
  style_requirements?: string;
  required_elements?: string;
  forbidden_content?: string;
  training_focus?: string;
};
export type DiagnoseGoal = {
  observation_notes: string;
  script_id?: string;
  event_date?: string;
  rehearsal_content?: string;
  related_scene?: string;
  strengths?: string;
  next_goal?: string;
};
export type RunRequest =
  | { mode: "project_bootstrap"; goal_input: BootstrapGoal }
  | {
      mode: "rehearsal_diagnose_patch";
      project_id: string;
      goal_input: DiagnoseGoal;
    };
export type Usage = {
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
};
export type Registry = {
  characters?: { name: string; role_type: string }[];
  acts?: { name: string; duration_minutes: number }[];
  actor_count?: number;
  duration_minutes?: number;
  age_group?: string;
  stage_space?: string;
  forbidden_content?: string;
};
export type Violation = {
  code: string;
  guard_name: string;
  json_path: string;
  expected: Json;
  actual: Json;
  fix_hint: string;
};
export type GuardReport = {
  passed?: boolean;
  violations?: Violation[];
  round?: number;
  violations_before?: number;
  violations_after?: number;
};
export interface DirectorRun {
  id: string;
  task_id: string;
  project_id: string | null;
  trace_id: string;
  mode: Mode;
  status: RunStatus;
  goal_input: Record<string, Json>;
  plan_dag: Record<string, Json>;
  entity_registry: Registry;
  guardrail_summary: {
    repair_rounds?: number;
    steps?: Record<string, GuardReport>;
  };
  usage_summary: Partial<Usage>;
  error_message: string | null;
  created_by: string;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
}
export interface DirectorStep extends Usage {
  step_index: number;
  step_key: string;
  step_type: string;
  status: string;
  model_tier: "lite" | "pro" | "deterministic";
  provider: string;
  model: string;
  input_digest: string;
  latency_ms: number;
  output_snapshot: Record<string, Json>;
  context_metrics: {
    compression_ratio?: number;
    rag_chunk_codes?: string[];
    raw_bytes?: number;
    compiled_bytes?: number;
    static_prefix_sha256?: string;
    truncated?: boolean;
    active_preference_keys?: string[];
    active_issue_codes?: string[];
  };
  tool_interactions: {
    tool: string;
    arguments?: Record<string, Json>;
    ok?: boolean;
  }[];
  guardrail_report: GuardReport;
}
export interface Proposal {
  id: string;
  run_id: string;
  project_id: string;
  idempotency_key: string;
  target_type: string;
  target_id: string;
  target_title: string;
  json_path: string;
  operation: "append" | "replace";
  base_version_hash: string;
  before_value: Json;
  after_value: Json;
  rationale: string;
  citations: (string | { chunk_code: string; excerpt?: string | null })[];
  risk_level: "low" | "medium" | "high";
  status: "PENDING" | "ACCEPTED" | "REJECTED" | "CONFLICT";
  decided_by: string;
  decided_at: string | null;
  decision_reason: string;
  created_at: string;
}
export interface RunDetail extends DirectorRun {
  steps: DirectorStep[];
  proposals: Proposal[];
}
export interface ConflictInfo {
  message: string;
  expected_hash: string;
  current_hash: string | null;
  current_value: Json;
  json_path: string;
}
export interface KnowledgeHit {
  chunk_code: string;
  corpus_type: Corpus;
  title: string;
  source_ref: string;
  age_band: Age;
  content: string;
  dense_score: number | null;
  sparse_score: number | null;
  rrf_score: number;
}
export interface SeedResult {
  documents: number;
  chunks: number;
  created: number;
  updated: number;
  skipped: number;
}
export interface HarnessOverview {
  total_metrics: number;
  overall_retention_rate: number | null;
  by_module: {
    artifact_type: string;
    sample_count: number;
    average_retention_rate: number;
  }[];
  top_modified_fields: { field: string; count: number }[];
  run_status_counts: Partial<Record<RunStatus, number>>;
  token_usage: Usage & { cache_hit_rate: number };
}
export interface Preference {
  scope: Scope;
  preference_key: string;
  rule_text: string;
  evidence_count: number;
  confidence: number;
  sample_diffs: {
    artifact_type: string;
    artifact_id: string;
    rule: string;
    diff: string;
  }[];
  updated_at: string;
}
export interface IssueEvent {
  review_id: string;
  event_date: string;
  created_at: string;
  kind: "issue" | "highlight";
  status: IssueStatus;
  category: string;
  target: string;
  summary: string;
  priority: string;
  highlight: string | null;
}
export interface LedgerItem {
  issue_code: string;
  category: string;
  target_role_or_scene: string;
  summary: string;
  status: IssueStatus;
  occurrence_count: number;
  first_review_id: string | null;
  latest_review_id: string | null;
  timeline: IssueEvent[];
}
export interface RehearsalLedger {
  project_id: string;
  status_counts: Record<IssueStatus, number>;
  items: LedgerItem[];
}
