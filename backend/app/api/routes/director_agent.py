from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import CurrentUser
from app.core.database import get_db
from app.models import AgentPatchProposal, AgentRun, AgentStepLedger
from app.schemas.director_agent import Mode, ProposalInfo, RejectRequest, RunDetail, RunInfo, RunRequest, RunStatus
from app.services import director_agent_service as service


router = APIRouter(prefix="/api/director-agent", tags=["总编导智能体"])


@router.post("/runs", response_model=RunInfo, status_code=202, summary="创建总编导智能体运行")
def start(request: RunRequest, current_user: CurrentUser, db: Session = Depends(get_db)):
    return service.create_run(db, request, current_user)


@router.get("/runs", response_model=list[RunInfo], summary="查询编导运行列表")
def runs(
    project_id: UUID | None = Query(None, description="剧目编号"),
    mode: Mode | None = None,
    status: RunStatus | None = None,
    db: Session = Depends(get_db),
):
    stmt = select(AgentRun)
    for column, value in ((AgentRun.project_id, project_id), (AgentRun.mode, mode), (AgentRun.status, status)):
        if value is not None:
            stmt = stmt.where(column == value)
    return db.scalars(stmt.order_by(AgentRun.created_at.desc(), AgentRun.id.desc())).all()


@router.get("/runs/{run_id}", response_model=RunDetail, summary="读取编导运行详情、步骤与提案")
def detail(run_id: UUID, db: Session = Depends(get_db)):
    run = db.get(AgentRun, run_id)
    if not run:
        raise HTTPException(404, "运行不存在")
    result = RunInfo.model_validate(run, from_attributes=True).model_dump()
    result["steps"] = db.scalars(
        select(AgentStepLedger)
        .where(AgentStepLedger.run_id == run_id)
        .order_by(AgentStepLedger.step_index, AgentStepLedger.step_key)
    ).all()
    result["proposals"] = db.scalars(
        select(AgentPatchProposal)
        .where(AgentPatchProposal.run_id == run_id)
        .order_by(AgentPatchProposal.created_at, AgentPatchProposal.id)
    ).all()
    return result


@router.post("/runs/{run_id}/resume", response_model=RunInfo, status_code=202, summary="断点续跑编导任务")
def resume(run_id: UUID, db: Session = Depends(get_db)):
    return service.resume_run(db, run_id)


@router.post("/proposals/{proposal_id}/apply", response_model=ProposalInfo, summary="校验版本并采纳编导提案")
def apply(proposal_id: UUID, current_user: CurrentUser, db: Session = Depends(get_db)):
    return service.apply_proposal(db, proposal_id, current_user)


@router.post("/proposals/{proposal_id}/reject", response_model=ProposalInfo, summary="驳回编导修订提案")
def reject(
    proposal_id: UUID,
    current_user: CurrentUser,
    request: RejectRequest | None = None,
    db: Session = Depends(get_db),
):
    return service.reject_proposal(db, proposal_id, current_user, request.reason if request else "")
