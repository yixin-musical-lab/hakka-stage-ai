"""运行投递、租约续跑与教师审批的事务边界。"""

import json
from datetime import datetime
from uuid import uuid4

import redis
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.trace import get_trace_id
from app.json_patch import (
    PatchPathError,
    apply_json_patch,
    compute_version_hash,
    resolve_json_path,
    validate_patch_schema,
)
from app.models import (
    AgentPatchProposal,
    AgentRun,
    AiTask,
    MusicalFusionPlan,
    MusicalProject,
    MusicalScript,
    RoleTrainingPlan,
    SongAdaptation,
)
from app.schemas.musical import (
    MusicalFusionContent,
    MusicalScriptContent,
    RoleTrainingContent,
    SongAdaptationContent,
)
from app.services.harness_metrics_service import record_edit_metric
from app.services.memory_service import extract_teacher_preferences


TARGETS = {
    "musical_script": (MusicalScript, MusicalScriptContent, "musical_script", ("title",)),
    "song_adaptation": (
        SongAdaptation,
        SongAdaptationContent,
        "song_adaptation",
        ("title", "source_song", "related_scene", "adaptation_goal"),
    ),
    "musical_fusion_plan": (
        MusicalFusionPlan,
        MusicalFusionContent,
        "musical_fusion",
        ("title", "related_scene", "fusion_goal", "stage_space", "actor_count"),
    ),
    "role_training_plan": (RoleTrainingPlan, RoleTrainingContent, "role_training", ("title",)),
}


def publish(db, run, task):
    """先提交业务行，Worker 出队后即可读取；队列不可用时留下可续跑的失败记录。"""

    db.commit()
    payload = {
        "task_type": "director_agent.run",
        "task_id": str(task.id),
        "run_id": str(run.id),
        "trace_id": run.trace_id,
    }
    try:
        redis.Redis.from_url(get_settings().redis_url).rpush("ai:director_agent", json.dumps(payload))
    except redis.RedisError as exc:
        task = db.get(AiTask, task.id, with_for_update=True, populate_existing=True)
        if task.status == "PENDING":
            run.status = task.status = "FAILED"
            task.error_code = "QUEUE_UNAVAILABLE"
            run.error_message = task.error_message = "编导队列暂不可用"
            run.finished_at = task.finished_at = datetime.utcnow()
            db.commit()
        raise HTTPException(503, detail={"message": "编导任务入队未确认", "run_id": str(run.id)}) from exc
    return run


def create_run(db, request, user):
    project_id = getattr(request, "project_id", None)
    if project_id and db.get(MusicalProject, project_id) is None:
        raise HTTPException(404, "剧目不存在")
    run_id, trace = uuid4(), get_trace_id()
    goal = request.goal_input.model_dump(mode="json")
    task = AiTask(
        task_type="director_agent.run",
        business_id=run_id,
        input_snapshot=goal,
        trace_id=trace,
        created_by=str(user.id),
    )
    db.add(task)
    db.flush()
    run = AgentRun(
        id=run_id,
        task_id=task.id,
        project_id=project_id,
        trace_id=trace,
        mode=request.mode,
        status="PLANNING",
        goal_input=goal,
        created_by=str(user.id),
    )
    db.add(run)
    return publish(db, run, task)


def resume_run(db, run_id):
    task_id = db.scalar(select(AgentRun.task_id).where(AgentRun.id == run_id))
    if not task_id:
        raise HTTPException(404, "运行不存在")
    task = db.get(AiTask, task_id, with_for_update=True, populate_existing=True)
    run = db.get(AgentRun, run_id, with_for_update=True)
    now = datetime.utcnow()
    if task.lease_expires_at is not None and task.lease_expires_at > now:
        raise HTTPException(409, "运行仍有活跃租约")
    expired = task.lease_expires_at is not None and task.lease_expires_at <= now
    if run.status != "FAILED" and not (expired and run.status in {"EXECUTING", "VERIFYING", "PLANNING"}):
        raise HTTPException(409, "只可续跑失败或租约过期的未完成运行")
    task.status, run.status = "PENDING", "PLANNING"
    task.progress, task.result_id = 0, None
    task.lease_expires_at = task.error_code = task.error_message = run.error_message = None
    task.finished_at = run.finished_at = None
    task.retry_count += 1
    return publish(db, run, task)


def _decision(db, proposal_id):
    # 先串行化同一运行的审批，再依次锁住当前提案和目标行，两个兄弟同时采纳也不会相互等待。
    run_id = db.scalar(select(AgentPatchProposal.run_id).where(AgentPatchProposal.id == proposal_id))
    if run_id is None:
        raise HTTPException(404, "提案不存在")
    run = db.get(AgentRun, run_id, with_for_update=True)
    row = db.get(AgentPatchProposal, proposal_id, with_for_update=True, populate_existing=True)
    if row.status != "PENDING":
        raise HTTPException(409, "该提案已处理")
    return run, row


def _finish(db, run, row, status, user, reason=""):
    row.status, row.decided_by, row.decided_at, row.decision_reason = (
        status,
        str(user.id),
        datetime.utcnow(),
        reason,
    )
    db.flush()
    pending = db.scalar(
        select(func.count())
        .select_from(AgentPatchProposal)
        .where(AgentPatchProposal.run_id == run.id, AgentPatchProposal.status == "PENDING")
    )
    if run.status == "AWAITING_APPROVAL" and not pending:
        run.status, run.finished_at = "SUCCEEDED", datetime.utcnow()
    db.commit()
    return row


def reject_proposal(db, proposal_id, user, reason):
    run, row = _decision(db, proposal_id)
    return _finish(db, run, row, "REJECTED", user, reason)


def apply_proposal(db: Session, proposal_id, user):
    run, row = _decision(db, proposal_id)
    model, schema, metric_kind, summaries = TARGETS[row.target_type]
    target = db.get(model, row.target_id, with_for_update=True, populate_existing=True)
    current = (target.edited_content or target.content) if target and target.project_id == row.project_id else None
    current_hash = compute_version_hash(current) if current is not None else None
    if current_hash != row.base_version_hash:
        try:
            value = resolve_json_path(current, row.json_path)
        except PatchPathError:
            value = None
        detail = {
            "message": "有效稿与提案基线不一致",
            "expected_hash": row.base_version_hash,
            "current_hash": current_hash,
            "current_value": value,
            "json_path": row.json_path,
        }
        _finish(db, run, row, "CONFLICT", user)
        raise HTTPException(409, detail)
    try:
        updated = apply_json_patch(current, row.json_path, row.operation, row.after_value)
        validated = validate_patch_schema(schema, updated, row.json_path, row.operation)
    except (PatchPathError, ValidationError) as exc:
        raise HTTPException(422, "补丁路径、值或完整产物结构无效") from exc
    if record_edit_metric(db, metric_kind, target, validated, str(user.id)) is not None:
        extract_teacher_preferences(db, str(user.id), metric_kind, target.content, updated, artifact_id=target.id)
    target.edited_content, target.status = updated, "reviewed"
    for key in summaries:
        setattr(target, key, getattr(validated, key))

    new_hash = compute_version_hash(updated)
    siblings = db.scalars(
        select(AgentPatchProposal)
        .where(
            AgentPatchProposal.run_id == run.id,
            AgentPatchProposal.target_type == row.target_type,
            AgentPatchProposal.target_id == row.target_id,
            AgentPatchProposal.id != row.id,
            AgentPatchProposal.status == "PENDING",
            AgentPatchProposal.base_version_hash == current_hash,
        )
        .with_for_update()
    )
    for sibling in siblings:
        try:
            current_value = resolve_json_path(updated, sibling.json_path)
        except PatchPathError:
            continue  # 祖先被替换或数组变短，保留旧基线，下一次审批返回冲突。
        # 追加数组元素不影响已有下标。按路径实际值判断，也区分 JSON 布尔值与数字。
        if compute_version_hash({"value": current_value}) == compute_version_hash({"value": sibling.before_value}):
            sibling.base_version_hash = new_hash
    return _finish(db, run, row, "ACCEPTED", user)
