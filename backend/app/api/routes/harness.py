from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.harness import HarnessOverview
from app.services.harness_metrics_service import metrics_overview


router = APIRouter(prefix="/api/harness", tags=["Harness 质量与成本"])


@router.get("/metrics/overview", response_model=HarnessOverview, summary="查询 Harness 初稿编辑质量与模型用量总览")
def get_metrics_overview(db: Session = Depends(get_db)) -> HarnessOverview:
    """汇总人工确认稿的保留率、高频修改字段、智能体运行状态及步骤 Token 和缓存用量。"""

    return metrics_overview(db)
