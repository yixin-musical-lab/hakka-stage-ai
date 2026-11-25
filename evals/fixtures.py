"""为每次命令创建独立的内存数据库。评测只读取随应用发布的种子文件。"""

import hashlib
import json
from pathlib import Path
from uuid import uuid4

from app.database import Base
from app.director_agent import BOOT, DIAG, DirectorAgentRunner
from app.models import (
    AgentRun,
    AgentStepLedger,
    AiTask,
    KnowledgeChunk,
    KnowledgeDocument,
)
from app.rag.embedding import HASH_SPACE, hash_vector
from app.rag.retriever import chunk_text
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "evals/datasets/golden_cases.json"
STEP = dict(zip(("musical_script", "song_adaptation", "musical_fusion_plan", "role_training_plan"), BOOT[1:]))
STEP["rehearsal_review"] = DIAG[1]


def create_lab():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    documents = chunks = 0
    with sessions.begin() as db:
        for path in sorted((ROOT / "backend/app/data/knowledge_seed").glob("*.json")):
            for source in json.loads(path.read_text(encoding="utf-8")):
                digest = hashlib.sha256(
                    json.dumps(source, ensure_ascii=False, sort_keys=True).encode()
                ).hexdigest()
                doc = KnowledgeDocument(
                    **{k: source[k] for k in ("title", "corpus_type", "age_band", "source_ref", "tags")},
                    checksum_sha256=digest,
                    embedding_space=HASH_SPACE,
                )
                db.add(doc)
                db.flush()
                documents += 1
                for chunk in source["chunks"]:
                    vector = hash_vector(
                        chunk_text(doc.title, chunk["section_title"], chunk["keywords"], chunk["content"])
                    )
                    db.add(KnowledgeChunk(document_id=doc.id, embedding_json=vector, **chunk))
                    chunks += 1
    if not chunks:
        raise ValueError("未读取到知识库种子")
    return engine, sessions, {"documents": documents, "chunks": chunks}


def bootstrap_goal(case):
    return {
        **case["goal"],
        "style_requirements": case["task"],
        "required_elements": "客家童谣与地面律动",
        "forbidden_content": "高危动作",
        "rehearsal_days": 3,
        "session_minutes": 30,
        "training_focus": "听拍接唱",
    }


def create_run(sessions, goal, project_id=None):
    """对齐 API 入队后的初始状态。UUID 和任务只存于本次内存库。"""
    run_id = uuid4()
    with sessions.begin() as db:
        task = AiTask(
            task_type="director_agent.run", business_id=run_id, trace_id=run_id.hex, input_snapshot={}
        )
        db.add(task)
        db.flush()
        db.add(
            AgentRun(
                id=run_id,
                task_id=task.id,
                project_id=project_id,
                trace_id=run_id.hex,
                goal_input=goal,
                created_by="benchmark",
                mode="rehearsal_diagnose_patch" if project_id else "project_bootstrap",
            )
        )
    return task.id, run_id


def prepare_run(sessions, case, fixture_client):
    """复盘需要已有剧目。其准备阶段只用离线示例，独立于两个被测实验臂。"""
    goal = bootstrap_goal(case)
    if case["target"] != "rehearsal_review":
        return create_run(sessions, goal)
    seed = DirectorAgentRunner(fixture_client, sessions)
    seed.run(*create_run(sessions, {**goal, "style_requirements": "角色依次进场"}))
    review = {
        "event_date": "2026-11-25",
        "observation_notes": case["task"],
        "related_scene": "",
        "strengths": "孩子能在末拍站定",
        "next_goal": "核对入场拍点",
        "rehearsal_content": "第一幕合排",
    }
    return create_run(sessions, review, seed.project_id)


def ledger(sessions, rid):
    with sessions() as db:
        return list(
            db.scalars(
                select(AgentStepLedger)
                .where(AgentStepLedger.run_id == rid)
                .order_by(AgentStepLedger.step_index)
            )
        )


def grade_stage(rows, target):
    """初稿由 verify 步骤留档；修复失败或未生成目标步骤也应留在分母。"""
    key = STEP[target]
    reports = [
        s.guardrail_report
        for s in rows
        if s.guardrail_report and (s.step_key == key + ".verify" or s.step_key.startswith(key + ".repair."))
    ]
    return {
        "first_pass": bool(reports and reports[0]["passed"]),
        "final_pass": bool(reports and reports[-1]["passed"]),
        "repair_rounds": len(reports[1:]),
        "reports": reports,
    }
