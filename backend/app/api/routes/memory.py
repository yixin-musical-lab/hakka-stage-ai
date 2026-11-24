from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import CurrentUser
from app.core.database import get_db
from app.models import MusicalProject, RehearsalIssueLedger, TeacherPreferenceMemory
from app.schemas.memory import LedgerResponse, MemoryScope, PreferenceResponse


router = APIRouter(prefix="/api", tags=["教师记忆与排练账本"])


@router.get("/memories/preferences", response_model=list[PreferenceResponse], summary="查询当前教师的修订偏好记忆")
def list_preferences(current_user: CurrentUser, scope: MemoryScope | None = Query(None, description="筛选业务范围"),
                     db: Session = Depends(get_db)):
    """教师身份取自登录凭据，返回本人各项规则及其独立产物证据。"""

    statement = select(TeacherPreferenceMemory).where(TeacherPreferenceMemory.user_identifier == str(current_user.id))
    if scope is not None:
        statement = statement.where(TeacherPreferenceMemory.scope == scope)
    return db.scalars(statement.order_by(TeacherPreferenceMemory.confidence.desc(),
                                         TeacherPreferenceMemory.scope, TeacherPreferenceMemory.preference_key)).all()


@router.get("/projects/{project_id}/rehearsal-ledger", response_model=LedgerResponse, summary="查询剧目排练问题演进账本")
def rehearsal_ledger(project_id: UUID, db: Session = Depends(get_db)):
    """返回当前状态统计与逐轮时间线，复发问题排在最前。"""

    if not db.get(MusicalProject, project_id):
        raise HTTPException(status_code=404, detail="剧目不存在")
    states = ("REGRESSED", "OPEN", "IMPROVING", "RESOLVED")
    counts = dict.fromkeys(states, 0)
    rows = db.scalars(select(RehearsalIssueLedger).where(RehearsalIssueLedger.project_id == project_id)).all()
    for row in rows:
        counts[row.status] += 1
    items = sorted(rows, key=lambda row: (states.index(row.status), int(row.issue_code.split("-")[1])))
    return {"project_id": project_id, "status_counts": counts, "items": items}
