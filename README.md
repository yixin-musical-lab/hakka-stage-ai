# 客韵智演 / hakka-stage-ai（Agent + Harness 进阶版）

面向客家文化歌舞剧教学与排演全流程的 AI 辅助平台（三下乡梅州市文化馆试点项目）。

> **分支说明**：`main` 保持为团队公共业务底座；本分支（`agent-harness`）在完整教学排演全栈平台之上，独立维护 **受控总编导 Agent、PostgreSQL 混合 RAG、上下文工程与三层记忆、全链路 Harness 可观测性及 50 例离线 / 云端真实模型对照评测体系**，且保持零新增第三方 Python / npm 依赖。详细架构设计见 [`docs/director-agent-harness-spec.md`](docs/director-agent-harness-spec.md)。

---

## 核心架构总览

系统采用「React 工作台 + FastAPI API + PostgreSQL (`pgvector:pg16`) + Redis 7 异步队列 + MinIO 私有对象存储 + Python Worker」的 6 服务解耦架构。长耗时大模型推理、受控 Agent DAG 编排与多模态媒体处理统一由 Worker 异步执行，避免阻塞 API 服务，也便于后续将重算力任务迁移至云端 GPU。

![客韵智演系统总体架构图](docs/assets/system-architecture.svg)

---

## Agent + Harness 闭环设计与核心优势

相比「单轮大模型直接输出整套 JSON」，本分支将复杂编导生成拆解为 **有界 DAG 编排 + 上下文编译 + 原生混合 RAG + 三层记忆 + 确定性护栏 + Lite→Pro 升档自愈 + Golden Benchmark 评测闭环** 的生产级工程架构：

![受控总编导 Agent 与 Harness 闭环设计架构图](docs/assets/agent-harness-architecture.svg)

### 1. 受控总编导 Agent 与可靠执行底座
- **有界 DAG 编排**：实现 `Plan-Execute-Verify` 受控状态机，避免开放式循环失控；支持从单句需求联创完整教学排演包或按幕定向修改。
- **分布式租约与断点续跑**：基于短事务 `lease_epoch` CAS 抢占租约防止僵尸 Worker 脏写，同事务持久化步骤检查点账本；故障重试时已完成步骤 100% 跳过，直接复用产物。
- **可靠 Function Calling 与并发审批**：封装 7 类白名单只读探针与幂等暂存补丁（不直接覆写业务主表）；教师审批采用「先锁运行记录、再锁目标资源」的固定锁序配合 `base_version_hash` 乐观锁校验——外部人工修改返回 `409`，同运行不相交字段路径自动 Rebase，保障人工稿零覆盖。

### 2. 混合 RAG 与强制引用核验
- **PostgreSQL 原生混合检索**：在同一 `pgvector/pgvector:pg16` 实例内落地 `pgvector HNSW` 稠密检索 + `tsvector` 稀疏检索 + RRF 倒数秩融合，内置 31 篇 / 64 块客家非遗文化与少儿舞台安全知识库。
- **工程化防护**：采用编码坐标系隔离（`embedding_provider` / `embedding_model` 变更后不混算旧向量）与数据库咨询锁防止并发灌库冲突；所有检索证据在输出阶段执行强制引用核验，拦截伪造编号、未召回编号与错误摘录。

### 3. 上下文工程与三层记忆
- **ContextCompiler 上下文编译**：固化跨轮不变的静态系统前缀以最大化云端 Prompt KV Cache 命中率；针对长剧本按幕投影切片，大幅压缩上下文输入字节。
- **三层记忆机制**：
  - 短期运行记忆：步骤检查点与结构化中间产物。
  - 教师修订偏好记忆：基于 Myers Diff 自动提炼教师对 AI 初稿的改写习惯并沉淀复用。
  - 跨轮排练问题账本：基于事件溯源持续跟踪排练诊断中的未闭环问题。

### 4. 全链路 Harness 可观测性与评测闭环
- **链路追踪与质量打点**：全链路透传 `X-Trace-Id`；自动统计教师对 AI 初稿的 Myers 编辑保留率（Edit Retention），并在前端提供「总编导工作台」与「Harness 评测看板」。
- **分级路由与升档自愈（Escalating Repair）**：常规步骤由 Lite 模型（如 `qwen3.6-flash` / `deepseek-v4-flash`）生成，触发确定性业务护栏（时长、角色、少儿舞台安全、视频边界、引用、Schema 等 6 类校验）后，按失败归因升档至 Pro 模型（如 `qwen3.7-max` / `deepseek-v4-pro`）定点修复。

### 5. 教学排演全流程与多模态媒体底座
- **教学与排演核心模块**：课前教案生成、T02 多版本教案变体与快照对照、课堂互动方案（支持教案版本预填）、歌舞剧剧本创编、唱段适配、歌舞融合、分角色训练计划（支持按角色独立保存并导出 Markdown 训练卡）、M08 排练 / 演出复盘及课后练习提交复核。
- **鉴权与多模态媒体链路**：邮箱密码登录、Bearer 鉴权、登录后单条 / 1-50 条原子批量建号；接入 RunningHub 克隆音频、GRS AI 多参考图生图、阿里云百炼 Wan 2.7 首尾帧图生视频及 Wan 2.2 人物动作模仿工作台；素材统一经私有 MinIO 两小时签名地址供上游回源，浏览器端始终通过后端鉴权代理与 Range 流式播放，不暴露桶公开地址。

---

## 评测结果（Golden Benchmark）

项目内置 50 条覆盖标准建剧、时长/角色/安全对抗、混合 RAG 引用核验、长台本压缩与故障断点续跑的评测集（`evals/datasets/`），支持全离线确定性回归与真实云端模型对照评测。

### 1. 离线 50 例 Golden Benchmark
完整逐例报告见 [`evals/reports/benchmark_offline.md`](evals/reports/benchmark_offline.md)（SQLite + `mock_hash` + 确定性桩模型，31 篇 / 64 块知识库）：

| 评测维度 | 核心指标 | 实测结果 |
|---|---|---:|
| 混合检索（8 查询） | Hybrid RRF `Recall@3` / `MRR@15` | **100.00% / 1.0000**（对比稀疏检索 `93.75%`） |
| 强制引用核验（8 样本） | 伪造 / 未召回 / 错摘录拦截 & 合法放行 | **100.00%**（各类均 `2/2`） |
| 上下文工程（6 样本） | 长台本总字节压缩（全量 → 编译） | **`337,157 B → 157,379 B`（总降 53.32% / 均值 50.85%）** |
| 前缀缓存友好性 | 同剧两幕静态前缀 SHA-256 一致率 | **100.00% (3/3)** |
| 业务护栏与自愈（37 样本） | 基线首轮通过率 → Agent 修复后终轮通过率 | **`35.14% (13/37) → 100.00% (37/37)`**（金标一致 100%） |
| 故障断点续跑（F1/F2） | 已完成步骤跳过率 / 节省重复模型调用 | **100.00% (10/10) / 60.00% (6/10)** |

### 2. 阿里云百炼真实云端对照评测（10 例配对样本）
使用真实云端 API（Lite：`qwen3.6-flash`；Pro：`qwen3.7-max`），对比「单轮 Pro 一次生成 Baseline」与「Agent + Harness 生产 DAG」，经历 3 轮 Bad Case 归因迭代（v1 `10%` → v2 `70%` → v3 `80%`）。完整逐例报告见 [`evals/reports/benchmark_live.md`](evals/reports/benchmark_live.md)：

| 评测指标 | 单轮 Pro Baseline | Agent + Harness（v3） | 对比变化 |
|---|---:|---:|---:|
| 终轮全套业务产物通过率 | 0.00% (0/10) | **80.00% (8/10)** | **+80.00 pp**（首轮 10% → 升档自愈 80%） |
| 云端 Prompt KV Cache 命中率 | 8.74% (4,608 / 52,695) | **33.01% (117,120 / 354,849)** | **3.8×** |
| 整臂端到端 P50 耗时 | 106.17 s | **97.39 s** | **-8.3%** |
| 整臂端到端 P95 耗时 | 228.47 s | **156.35 s** | **-31.6%** |
| Token Usage 覆盖率 | 100.00% (10/10) | **100.00% (56/56)** | 全链路可计量 |

---

## 项目目录结构

```text
hakka-stage-ai/
├── backend/                  # FastAPI API 服务（uv 管理依赖）
│   ├── app/
│   │   ├── api/routes/       # 业务路由 + director_agent / harness / knowledge / memory
│   │   ├── core/             # 配置、鉴权、数据库连接、X-Trace-Id 中间件
│   │   ├── models/           # SQLAlchemy ORM 模型（业务 + Agent/RAG/Memory/Harness）
│   │   ├── schemas/          # Pydantic 请求与响应契约
│   │   └── services/         # 编导审批流、混合检索、记忆提炼、媒体回源与业务服务
│   ├── tests/                # 109 项后端自动化测试（含跨进程断点续跑验证）
│   └── pyproject.toml / uv.lock
├── worker/                   # Python Worker 长任务与 Agent 执行服务（conda 管理依赖）
│   ├── app/                  # Worker 入口、DAG 编排器、ContextCompiler、护栏与自愈路由
│   ├── tests/                # 78 项 Worker 自动化测试
│   └── environment.yml
├── frontend/                 # React + Vite + TypeScript + shadcn/ui + Tailwind CSS 前端
│   └── src/                  # 业务工作台 + 总编导工作台 + Harness 评测看板
├── evals/                    # 50 例 Golden Benchmark 套件（offline / live）与实测报告
│   ├── datasets/             # 知识库语料与 50 条评测样本
│   ├── reports/              # benchmark_offline.md / benchmark_live.md
│   └── run_benchmark.py      # 统一评测 CLI 入口
├── docs/                     # 架构 spec、需求文档、媒体接入与评审文档
├── docker-compose.yml        # 6 服务编排（pgvector/pg16, redis, minio, backend, worker, frontend）
├── .env.example              # 本地开发环境配置模板
└── AGENTS.md                 # 协作与开发规范
```

---

## 核心 API 模块一览

所有业务路由在 [`backend/app/api/router.py`](backend/app/api/router.py) 统一注册。除 `/health`、登录及上游媒体回源签名回调外，其余接口均在总路由层强制要求 Bearer 鉴权：

- **Agent 与 Harness 能力**：`director_agent`（编导运行与提案审批）、`harness`（链路追踪、指标聚合与看板）、`knowledge`（知识库灌库与混合检索）、`memory`（教师偏好与排练问题账本）
- **教学与排演核心模块**：`lesson_plans`（含 T02 多版本变体）、`class_interactions`、`musical`（剧本/唱段/歌舞融合/分角色训练卡）、`movement_guides`、`rehearsal_reviews`（含 M08 私有视频代理）、`practice`、`workspace_overview`
- **基础与多模态媒体**：`system`、`auth`、`llm_options`、`media_generations`、`media_studio`、`motion_transfer`

---

## 快速启动

### 方式一：Docker Compose 6 服务全栈启动（推荐联调）

```bash
cp .env.example .env
docker compose up --build -d
```

启动后访问：
- 前端工作台：`http://localhost:5173`
- 后端健康检查：`http://localhost:8000/health`
- FastAPI Swagger UI：`http://localhost:8000/docs`
- MinIO 控制台：`http://localhost:9001`
- PostgreSQL (`pgvector:pg16`)：`localhost:5432`
- Redis：`localhost:6379`

按改动范围增量重建：

| 改动范围 | 推荐命令 |
|---|---|
| 仅改 `.env` | `docker compose up -d` |
| 仅改后端代码 / 依赖 | `docker compose up --build -d backend` |
| 仅改 Worker 代码 / `environment.yml` | `docker compose up --build -d worker` |
| 仅改前端代码 / 依赖 | `docker compose up --build -d frontend` |
| 改 Compose / Dockerfile / 多服务 | `docker compose up --build -d` |

> `docker compose config` 会展开 `.env` 中的密钥，仅用于本机校验，切勿将完整输出粘贴到公开位置。停止服务使用 `docker compose down`（连同数据卷清理使用 `docker compose down -v`）。

### 方式二：Docker 基础设施 + 宿主机本地开发（推荐日常改代码）

```bash
# 1. 启动基础设施（PostgreSQL pgvector、Redis、MinIO）
cp .env.example .env
docker compose up -d postgres redis minio

# 2. 启动后端（uv）
cd backend
uv sync
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# 3. 启动 Worker（Miniforge / conda）
cd ../worker
conda env create -f environment.yml   # 已存在时改用: conda env update -f environment.yml --prune
conda activate hakka-worker
python -m app.main

# 4. 启动前端（Node.js 22+）
cd ../frontend
npm install
npm run dev -- --host 0.0.0.0
```

> **依赖管理边界**：`backend/` 使用 `uv + pyproject.toml + uv.lock`；`worker/` 使用 `conda + environment.yml`。重型 AI / 媒体依赖仅放入 Worker 环境，避免污染 API 服务镜像。

---

## 环境变量说明

复制 `.env.example` 为 `.env` 后按需填写，**严禁将 `.env` 与真实 API Key 提交到 Git**。

| 分组 | 关键变量 | 默认值 | 说明 |
|---|---|---|---|
| 基础服务 | `BACKEND_PORT` / `FRONTEND_HOST_PORT` | `8000` / `5173` | 前后端服务端口；`VITE_API_BASE_URL=auto` 自动跟随访问主机请求 `8000` |
| 鉴权与首账号 | `AUTH_SECRET_KEY` / `AUTH_ACCESS_TOKEN_MINUTES` / `AUTH_COOKIE_SECURE` | 本地演示值 / `480` / `false` | 公开部署前须更换 >=32 字节随机密钥，HTTPS 下设 `AUTH_COOKIE_SECURE=true` |
| 首账号引导 | `BOOTSTRAP_ACCOUNT_EMAIL` / `BOOTSTRAP_ACCOUNT_PASSWORD` | 空 | 全新空库首次启动创建首账号，创建后请删除密码配置并重启 |
| 对话大模型 | `DEEPSEEK_API_KEY` / `QWEN_API_KEY` / `LLM_DEFAULT_PROVIDER` / `LLM_DEFAULT_MODEL` | 空 / `deepseek` / `deepseek-v4-flash` | 支持 DeepSeek 与阿里云百炼 OpenAI 兼容端点；`LLM_TIMEOUT_SECONDS=120`；断网联调可设 `LLM_MOCK_MODE=true` |
| 混合检索 RAG | `RAG_EMBEDDING_PROVIDER` / `RAG_EMBEDDING_MODEL` / `RAG_EMBEDDING_DIM` | `auto` / `text-embedding-v3` / `1024` | `auto` 在配置 `QWEN_API_KEY` 时用百炼向量，否则回退本地特征哈希；切换编码模型后调用 `POST /api/knowledge/seed` 重建向量 |
| Agent & Harness | `HARNESS_LITE_PROVIDER` / `HARNESS_LITE_MODEL` / `HARNESS_PRO_PROVIDER` / `HARNESS_PRO_MODEL` / `HARNESS_LEASE_SECONDS` | `deepseek` / `deepseek-v4-flash` / `deepseek` / `deepseek-v4-pro` / `300` | 配置常规步骤 Lite 与升档修复 Pro 路由，以及 Worker 租约时长（秒） |
| 百炼视频/动作 | `DASHSCOPE_API_KEY` / `DASHSCOPE_BASE_URL` / `VIDEO_PUBLIC_BASE_URL` | 空 / `https://dashscope.aliyuncs.com` / 空 | 支撑 Wan 2.7 图生视频与 Wan 2.2 动作模仿；本地素材回源需填写公网 HTTPS 根地址；无费用联调设 `VIDEO_MOCK_MODE=true` |
| 其他媒体 | `MEDIA_MOCK_MODE` / `GRSAI_API_KEY` / `RUNNINGHUB_API_KEY` | `true` / 空 / 空 | 默认 Mock 模式，不产生第三方费用 |
| 存储组件 | `POSTGRES_*` / `REDIS_*` / `MINIO_*` | `hakka_stage_ai` / `6379` / `hakka-stage-ai` | `POSTGRES_HOST_PORT` 与容器内 `5432` 分离，规避 Windows 端口占用 |

---

## 测试与评测运行

提交代码前建议运行以下自动化验证（全离线、零外部 API 费用）：

```bash
# 1. Compose 配置语法校验
docker compose config -q

# 2. 后端 109 项自动化测试
cd backend
uv run python -m unittest discover -s tests

# 3. Worker 78 项自动化测试 + 健康检查
cd ../worker
conda run -n hakka-worker python -m app.healthcheck
conda run -n hakka-worker python -m unittest discover -s tests

# 4. 前端 TypeScript 类型检查与生产构建
cd ../frontend
npm run build

# 5. 离线 50 例 Golden Benchmark（复现 evals/reports/benchmark_offline.md）
cd ..
conda run -n hakka-worker python -m evals.run_benchmark --mode offline
```

运行真实云端模型对照评测（会产生真实模型 Token 费用，建议先用 `--limit 10` 小样本验证，确保当前终端已加载 `QWEN_API_KEY` / `QWEN_BASE_URL` 及 `HARNESS_*` 路由）：

```bash
conda run -n hakka-worker python -m evals.run_benchmark --mode live --limit 10
```

---

## 系统边界与工程约定

- **时间与时区**：PostgreSQL、Backend 与 Worker 统一使用 UTC 存储与计算，API 序列化为带 `Z` 的 ISO 8601 字符串；前端统一经 `frontend/src/lib/format.ts` 展示；纯日历字段（如 `event_date`）不做时区转换。
- **账号创建边界**：不提供匿名注册接口；`POST /api/accounts` 与 `POST /api/accounts/batch`（单批 1-50 个）均需已登录 Bearer 鉴权，批内任一异常整批事务回滚。
- **媒体与隐私边界**：M08 排练视频与 Wan 动作模仿素材保存在私有 MinIO 桶，通过后端鉴权代理播放，不暴露永久公开链接；AI 仅整理教师观察记录，**不对上传视频做视觉内容分析**；Wan 2.2 动作模仿限定人物图 <=5MB、参考视频 <=200MB（2-30s），详见 [`docs/wan-motion-transfer-integration.md`](docs/wan-motion-transfer-integration.md)。
- **算力边界**：本地开发环境仅用于服务联调、轻量功能验证与短样例评测；长视频批量分析、模型训练 / 微调或大规模视频生成应迁移至云端 GPU 执行。

---

## Troubleshooting

- **端口冲突**：若 `5173`、`8000`、`5432`、`6379`、`9000`、`9001` 被占用，修改 `.env` 对应端口后执行 `docker compose config -q` 验证。
- **前端提示后端未连接**：先检查 `curl http://localhost:8000/health`；`VITE_API_BASE_URL` 建议保持 `auto`，修改后需重启 Vite。
- **Docker 拉取 Worker 基础镜像超时**：Worker 基础镜像已锁定为 `condaforge/miniforge3:26.3.2-3`（切勿改回 `latest`），网络中断时可单独执行 `docker pull condaforge/miniforge3:26.3.2-3` 后重试 `docker compose build worker`。
- **老数据升级后向量列初始化**：`postgres` 容器镜像已升级为 `pgvector/pgvector:pg16`；首次切换到 `agent-harness` 分支启动时请使用最新镜像并在启动后调用 `POST /api/knowledge/seed` 同步知识库向量。

---

## Git 协作规范

- 应提交：源码、`pyproject.toml`、`uv.lock`、`environment.yml`、`package-lock.json`、Dockerfile、Compose 配置、评测脚本与文档。
- 不应提交：`.env`、`backend/.venv/`、`node_modules/`、`dist/`、`__pycache__/`、临时媒体与本地日志。
- 团队公共开发以 `main` 为基准切 `feature/*` / `fix/*` 分支；Agent + Harness 进阶特性在本分支（`agent-harness`）独立演进维护，互不污染。
