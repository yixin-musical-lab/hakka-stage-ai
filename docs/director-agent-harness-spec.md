# 总编导智能体（Director Agent）与全链路 Harness 引擎接入规范

## 1. 目标与边界

在不破坏现有 `T01/T02`（教案）、`M01`（剧本）、`M03`（唱段适配）、`M04`（歌舞融合）、`M05`（分角色训练）、`M08`（排练复盘）及媒体工作台独立使用链路的前提下，新增**总编导智能体（Director Copilot）与全链路质量效能（Harness）底座**。

核心涵盖六大能力：
1. **规划推理（Bounded Plan-Execute-Verify）**：支持 `project_bootstrap`（剧目全链路受控联创）与 `rehearsal_diagnose_patch`（排练问题跨模块联动诊断与补丁提案）两条有向图（DAG）执行链路。
2. **可靠工具调用（Reliable Function Calling）**：只读探针工具与暂存提案写工具读写隔离；写操作一律生成 `AgentPatchProposal` 暂存记录，携带 `idempotency_key` 防重与 `base_version_hash` 乐观并发校验，经老师人工确认后原子写入 `edited_content`。
3. **混合检索（Hybrid RAG）**：基于 PostgreSQL（`pgvector` 稠密向量 + `tsvector` 全文检索 + `RRF(k=60)` 倒数秩融合）构建客家童谣山歌民俗库与少儿分龄动作/小场地安全规范库，输出强制校验 `[HK-xxx]` / `[SF-xxx]` 引用码真实性。
4. **上下文工程（ContextCompiler）**：三段式缓存友好消息组装（纯静态 System + Tool Schema 前缀置顶以命中 KV Cache、约 250 Tokens 的剧目 `EntityRegistry` 全局契约锚点、按幕次/角色动态切片投影），记录裁剪前后字节指标。
5. **三层记忆（3-Tier Memory）**：`Working Memory`（单次运行子任务状态与上下文预算）、`Preference Memory`（从 `content` 与 `edited_content` 结构化 Diff 提炼教师修订偏好）、`Episodic Memory`（按 `project_id` 维护 `RehearsalIssueLedger` 跨轮次排练问题状态流转 `OPEN -> IMPROVING -> RESOLVED / REGRESSED`）。
6. **Agent Harness（全链路观测、断点恢复与双闭环评测）**：`X-Trace-Id` 跨 `FastAPI -> Redis -> Worker` 透传；`AiTask` 租约代次（`lease_epoch`）CAS 抢占防脏写 + `AgentStepLedger` 步骤级幂等断点续跑；`Lite / Pro` 动态模型分级路由；50 条离线 Golden Benchmark 对照评测 + 线上 `content vs edited_content` 初稿编辑保留率自动打点。

---

## 2. 仓库级工程红线（开发必读）

1. **双端 ORM 模型镜像同步**：`backend/app/models/` 与 `worker/app/models.py` 必须保持新表及字段完全同步，确保任意服务先执行 `Base.metadata.create_all` 时表结构一致。
2. **SQLite 内存单测兼容**：`backend/tests` 与 `worker/tests` 使用标准库 `unittest` 及 `sqlite+pysqlite:///:memory:`。所有新表中的 JSON 列必须声明为 `JSON().with_variant(JSONB(), "postgresql")`；向量在 ORM 层保留 `embedding_json`（JSON 数组供 SQLite 测试与离线回退使用），PostgreSQL 原生 `vector(1024)` 列、HNSW 索引及 `tsvector` GIN 索引统一在 `backend/app/core/schema_migrations.py` 中仅针对 PostgreSQL 幂等执行。
3. **严守人工确认与视频边界**：严禁 Agent 工具直接覆盖已确认业务数据；`M08` 复盘严禁声称已观看或分析排练视频画面。
4. **轻依赖与算力约束**：本机开发显卡为 RTX 3060 6G。**禁止引入 `langchain`、`llamaindex`、`torch`、`sentence-transformers` 等重依赖**。Embedding 支持 OpenAI/百炼兼容接口（如 `text-embedding-v3`）与本地确定性 N-gram 特征哈希向量自动回退。
5. **代码与 Git 规范**：遵守 `AGENTS.md` 中的中文详细注释、OpenAPI 中文 `summary` 与英文 REST 路径一致、配置走环境变量要求；开发前从 `main` 切独立特性分支，**严禁 `git add .` 混入工作区已有的无关文档改动**。

---

## 3. 数据模型与增量迁移契约

### 3.1 `ai_tasks` 增量字段（`backend/app/core/schema_migrations.py`）
- `trace_id VARCHAR(64) NOT NULL DEFAULT ''`（索引 `ix_ai_tasks_trace_id`）
- `lease_epoch INTEGER NOT NULL DEFAULT 0`
- `lease_expires_at TIMESTAMP NULL`
- `checkpoint_step VARCHAR(80) NOT NULL DEFAULT ''`

### 3.2 新增核心表结构
1. **`agent_runs`（智能体运行主表）**
   - `id` (UUID PK), `task_id` (UUID FK `ai_tasks.id`), `project_id` (UUID nullable, index), `trace_id` (VARCHAR(64), index)
   - `mode` (VARCHAR(40): `project_bootstrap` | `rehearsal_diagnose_patch`)
   - `status` (VARCHAR(40): `PLANNING` | `EXECUTING` | `VERIFYING` | `AWAITING_APPROVAL` | `SUCCEEDED` | `FAILED`)
   - `goal_input` (JSON/JSONB), `plan_dag` (JSON/JSONB), `entity_registry` (JSON/JSONB), `guardrail_summary` (JSON/JSONB), `usage_summary` (JSON/JSONB)
   - `error_message` (TEXT nullable), `created_by` (VARCHAR(80)), `created_at`, `updated_at`, `finished_at`

2. **`agent_step_ledgers`（步骤级幂等检查点与调用账本）**
   - `id` (UUID PK), `run_id` (UUID FK `agent_runs.id`, index), `step_index` (INTEGER), `step_key` (VARCHAR(80))
   - `step_type` (VARCHAR(40): `PLAN` | `TOOL_READ` | `LLM_GENERATE` | `GUARDRAIL_CHECK` | `CRITIQUE_REPAIR` | `PATCH_PROPOSE`)
   - `model_tier` (VARCHAR(20): `lite` | `pro` | `deterministic`), `provider` (VARCHAR(40)), `model` (VARCHAR(80))
   - `input_digest` (VARCHAR(64)), `context_metrics` (JSON/JSONB), `tool_interactions` (JSON/JSONB), `output_snapshot` (JSON/JSONB), `guardrail_report` (JSON/JSONB)
   - `prompt_tokens` (INTEGER DEFAULT 0), `completion_tokens` (INTEGER DEFAULT 0), `cached_tokens` (INTEGER DEFAULT 0), `latency_ms` (INTEGER DEFAULT 0)
   - `status` (VARCHAR(30): `RUNNING` | `COMPLETED` | `FAILED`), `created_at`
   - 联合唯一约束：`UniqueConstraint("run_id", "step_key", name="uq_agent_step_ledgers_run_step")`

3. **`artifact_edit_metrics`（线上初稿编辑保留率表）**
   - `id` (UUID PK), `artifact_type` (VARCHAR(40)), `artifact_id` (UUID, index), `trace_id` (VARCHAR(64), index), `prompt_version` (VARCHAR(60))
   - `overall_retention_rate` (FLOAT), `modified_fields` (JSON/JSONB), `char_diff_count` (INTEGER), `editor_identifier` (VARCHAR(120)), `created_at`

4. **`knowledge_documents` & `knowledge_chunks`（混合 RAG 知识库表，Phase 2 引入）**
   - `knowledge_documents`：`id` (UUID PK), `corpus_type` (VARCHAR(40): `hakka_culture` | `child_stage_safety` | `pedagogy_exemplar`), `title` (VARCHAR(200)), `source_ref` (VARCHAR(240)), `age_band` (VARCHAR(40)), `tags` (JSON/JSONB), `checksum_sha256` (VARCHAR(64) UNIQUE), `created_at`
   - `knowledge_chunks`：`id` (UUID PK), `document_id` (UUID FK, index), `chunk_code` (VARCHAR(32) UNIQUE), `section_title` (VARCHAR(200)), `content` (TEXT), `keywords` (VARCHAR(300)), `embedding_json` (JSON/JSONB), `created_at`（PostgreSQL 迁移额外维护 `embedding vector(1024)` 与 `search_tsv tsvector`）

5. **`teacher_preference_memories` & `rehearsal_issue_ledgers`（记忆表，Phase 3 引入）**
   - `teacher_preference_memories`：`id` (UUID PK), `user_identifier` (VARCHAR(120), index), `scope` (VARCHAR(40)), `preference_key` (VARCHAR(80)), `rule_text` (TEXT), `evidence_count` (INTEGER), `confidence` (FLOAT), `sample_diffs` (JSON/JSONB), `updated_at`；唯一约束 `UniqueConstraint("user_identifier", "scope", "preference_key", name="uq_teacher_pref_user_scope_key")`
   - `rehearsal_issue_ledgers`：`id` (UUID PK), `project_id` (UUID, index), `issue_code` (VARCHAR(32)), `category` (VARCHAR(60)), `target_role_or_scene` (VARCHAR(160)), `summary` (TEXT), `status` (VARCHAR(30): `OPEN` | `IMPROVING` | `RESOLVED` | `REGRESSED`), `occurrence_count` (INTEGER), `first_review_id` (UUID nullable), `latest_review_id` (UUID nullable), `timeline` (JSON/JSONB), `updated_at`

6. **`agent_patch_proposals`（跨模块暂存提案表，Phase 4 引入）**
   - `id` (UUID PK), `run_id` (UUID FK, index), `project_id` (UUID, index), `idempotency_key` (VARCHAR(128) UNIQUE)
   - `target_type` (VARCHAR(40)), `target_id` (UUID), `target_title` (VARCHAR(200)), `json_path` (VARCHAR(200)), `operation` (VARCHAR(20))
   - `base_version_hash` (VARCHAR(64)), `before_value` (JSON/JSONB), `after_value` (JSON/JSONB)
   - `rationale` (TEXT), `citations` (JSON/JSONB), `risk_level` (VARCHAR(20))
   - `status` (VARCHAR(20): `PENDING` | `ACCEPTED` | `REJECTED` | `CONFLICT`), `decided_by` (VARCHAR(80) default `""`), `decided_at` (TIMESTAMP nullable), `created_at`

---

## 4. 确定性护栏规则清单（`GuardrailEngine`，Phase 4 实现）

1. **`DurationConservationGuard`**：`M01` 各幕 `acts[].duration_minutes` 之和与剧目目标总时长偏差不超过 `±1` 分钟。
2. **`CharacterSetGuard`**：`M01` 对白、`M03/M04` 演唱角色、`M05` 训练卡角色必须属于 `EntityRegistry.characters` 或允许的群体角色集合（`全体`、`群演`、`旁白`、`领舞`）。
3. **`StageCapacityAndSafetyGuard`**：队形人数不超过 `actor_count`；小场地或低龄段拦截高危动作词（托举、连续翻滚、下腰、闭灯跑动交叉等）。
4. **`CitationGroundingGuard`**：输出及提案引用的 `[HK-xxx]` / `[SF-xxx]` 必须全部存在于本轮检索召回候选集内。
5. **`VideoBoundaryGuard`**：`M08` 复盘禁止伪造视频画面分析事实，且保留人工查看边界说明。
6. **`PatchPathValidGuard`**：提案 `json_path` 可在目标文档寻址，且应用修改后文档仍完整通过原业务 Pydantic Schema 校验。

---

## 5. REST API 路由规划

- `POST /api/director-agent/runs`：创建总编导智能体运行任务（`HTTP 202`）
- `GET /api/director-agent/runs`：查询智能体运行列表
- `GET /api/director-agent/runs/{run_id}`：读取运行详情、Step 账本与关联提案
- `POST /api/director-agent/runs/{run_id}/resume`：断点续跑中断或失败任务
- `POST /api/director-agent/proposals/{proposal_id}/apply`：校验 `base_version_hash` 乐观锁并采纳合并提案（冲突返回 `HTTP 409`）
- `POST /api/director-agent/proposals/{proposal_id}/reject`：驳回单条修订提案
- `GET /api/knowledge/search`：混合检索查询接口（返回稠密、稀疏与 RRF 分数）
- `POST /api/knowledge/seed`：幂等导入内置种子语料
- `GET /api/projects/{project_id}/rehearsal-ledger`：查询排练问题演进账本
- `GET /api/harness/metrics/overview`：查询 Harness 质量与成本聚合指标

---

## 6. 分阶段交付路线图

- **Phase 1（`feat/agent-p1-harness-foundation`）**：`X-Trace-Id` 全链路透传、`ai_tasks` 租约与检查点迁移、`AgentRun / AgentStepLedger / ArtifactEditMetric` 双端模型、Worker `CheckpointRunner`（CAS `lease_epoch` + 断点跳过回放）与 `ModelRouter`、保存 `edited_content` 自动统计初稿保留率及 `/api/harness/metrics/overview`。
- **Phase 2（`feat/agent-p2-hybrid-rag`）**：`pgvector/pgvector:pg16` 升级、内置 25+ 篇客家非遗与少儿美育种子语料、稠密+稀疏+RRF 混合检索器、`/api/knowledge/*` 接口与引用真实性校验器。
- **Phase 3（`feat/agent-p3-context-memory`）**：`ContextCompiler`（静态前缀置顶 + `EntityRegistry` + 幕次切片投影）、`TeacherPreferenceMemory` Diff 偏好提炼、`RehearsalIssueLedger` 多轮排练状态流转。
- **Phase 4（`feat/agent-p4-director-agent`）**：白名单只读探针工具 + 幂等 `propose_artifact_patch`、6 大确定性护栏 + 2 轮局部重修闭环、`DirectorAgentRunner` 双模式编排、乐观锁提案采纳接口。
- **Phase 5（`feat/agent-p5-workbench-and-evals`）**：React 总编导智能体工作台（执行轨迹时间轴、Diff 提案审阅卡、Harness 指标面板）+ `evals/` 50 条离线对抗评测集与 Baseline 对比报告生成器。
