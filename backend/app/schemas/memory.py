"""教师偏好与剧目问题账本的只读响应。"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.schemas.base import ApiSchema


MemoryScope = Literal["lesson_plan", "musical", "rehearsal"]
IssueStatus = Literal["REGRESSED", "OPEN", "IMPROVING", "RESOLVED"]


class PreferenceSample(ApiSchema):
    artifact_type: str = Field(description="提供修订证据的产物类型")
    artifact_id: UUID = Field(description="产物编号，同一产物只保留一份证据")
    rule: str = Field(description="该样例支持的规则")
    diff: str = Field(description="字段差异摘要")


class PreferenceResponse(ApiSchema):
    scope: MemoryScope = Field(description="偏好的业务范围")
    preference_key: str = Field(description="稳定的偏好键")
    rule_text: str = Field(description="从人工修订提炼的偏好")
    evidence_count: int = Field(description="独立产物证据数")
    confidence: float = Field(description="按独立证据数计算的置信度")
    sample_diffs: list[PreferenceSample] = Field(description="各产物的当前修订证据")
    updated_at: datetime = Field(description="证据最后变更时间")


class IssueEvent(ApiSchema):
    review_id: UUID = Field(description="本轮复盘编号")
    event_date: date = Field(description="排练日期")
    created_at: datetime = Field(description="复盘创建时间（UTC），用于同日轮次排序")
    kind: Literal["issue", "highlight"] = Field(description="问题再现或亮点解决证据")
    status: IssueStatus = Field(description="本轮结束后的状态")
    category: str = Field(description="问题类别")
    target: str = Field(description="相关角色或幕次")
    summary: str = Field(description="问题观察")
    priority: str = Field(description="观察优先级")
    highlight: str | None = Field(None, description="支持解决状态的亮点原文")


class LedgerItem(ApiSchema):
    issue_code: str = Field(description="剧目内的问题编号")
    category: str = Field(description="问题类别")
    target_role_or_scene: str = Field(description="相关角色或幕次")
    summary: str = Field(description="最近一次问题观察")
    status: IssueStatus = Field(description="当前演进状态")
    occurrence_count: int = Field(description="出现该问题的独立复盘轮数")
    first_review_id: UUID | None = Field(description="首次出现问题的复盘")
    latest_review_id: UUID | None = Field(description="最近一条事件对应的复盘")
    timeline: list[IssueEvent] = Field(description="按轮次排序的观察和解决证据")


class LedgerResponse(ApiSchema):
    project_id: UUID = Field(description="剧目编号")
    status_counts: dict[IssueStatus, int] = Field(description="四种状态各自的问题数，含零值")
    items: list[LedgerItem] = Field(description="按复发、待解决、改善、已解决排序的问题")
