"""计算人工确认稿的编辑幅度，并汇总质量、运行状态和模型用量。"""

import json
from collections import Counter

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AgentRun, AgentStepLedger, AiTask, ArtifactEditMetric, LessonPlan, MusicalFusionPlan,
    MusicalScript, RehearsalReview, RoleTrainingPlan, SongAdaptation,
)
from app.schemas.harness import HarnessOverview, ModifiedFieldCount, ModuleRetention, TokenUsage


EditableArtifact = LessonPlan | MusicalScript | SongAdaptation | MusicalFusionPlan | RoleTrainingPlan | RehearsalReview
_MISSING = object()


def _edit_distance(left: str, right: str) -> int:
    """按 Unicode 字符计算最少插入、删除、替换次数，三种操作的成本均为一。"""

    if left == right:
        return 0
    if len(left) > len(right):
        left, right = right, left
    if not left:
        return len(right)

    # Myers 位向量算法：较短文本的每个位置占一位，用整数位运算更新整列
    # Levenshtein 距离，避免长篇教案在 PUT 请求中构造二维 Python 数组。
    matches: dict[str, int] = {}
    for index, char in enumerate(left):
        matches[char] = matches.get(char, 0) | (1 << index)
    mask = (1 << len(left)) - 1
    last_bit = 1 << (len(left) - 1)
    positive, negative, distance = mask, 0, len(left)
    for char in right:
        equal = matches.get(char, 0)
        vertical = equal | negative
        horizontal = (((equal & positive) + positive) ^ positive) | equal
        increase = negative | ~(horizontal | positive)
        decrease = positive & horizontal
        distance += bool(increase & last_bit) - bool(decrease & last_bit)
        increase = (increase << 1) | 1
        positive = ((decrease << 1) | ~(vertical | increase)) & mask
        negative = increase & vertical
    return distance


def _field_text(value: object, *, text_field: bool) -> str:
    if value is _MISSING:
        return ""
    if text_field:
        return str(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def calculate_retention(content: dict, edited_content: dict) -> tuple[float, int, list[str]]:
    """逐顶层字段比较，保留率 = 1 - 总编辑距离 / 各字段较长字符数之和。

    文本直接按字符比较。结构化字段用紧凑 JSON 保留列表顺序，对象键排序，
    避免 PostgreSQL JSONB 的键顺序变化被误记为编辑。
    """

    modified_fields = []
    char_diff_count = total_length = 0
    for key in sorted(content.keys() | edited_content.keys()):
        left = content.get(key, _MISSING)
        right = edited_content.get(key, _MISSING)
        text_field = all(isinstance(v, str) or v is _MISSING for v in (left, right))

        before = _field_text(left, text_field=text_field)
        after = _field_text(right, text_field=text_field)
        # 添加或移除空字段也算一次结构编辑，不能和未改动混为一谈。
        missing = left is _MISSING or right is _MISSING
        total_length += max(len(before), len(after), int(missing))
        if missing or before != after:
            modified_fields.append(key)
            char_diff_count += max(int(missing), _edit_distance(before, after))
    retention = 1 - char_diff_count / total_length if total_length else 1.0
    return retention, char_diff_count, modified_fields


def record_edit_metric(
    db: Session, artifact_type: str, artifact: EditableArtifact, confirmed: BaseModel, editor_identifier: str,
) -> ArtifactEditMetric | None:
    """调用方已锁定产物行；返回观测供偏好提炼复用同一项初稿溯源判断。"""

    if artifact.content is None:
        return
    task_types = [f"{artifact_type}.generate"]
    if artifact_type == "lesson_plan":
        task_types.append("lesson_plan.variant.generate")
    task = db.scalar(
        select(AiTask).where(
            AiTask.business_id == artifact.id, AiTask.task_type.in_(task_types), AiTask.status == "SUCCESS",
        ).order_by(AiTask.finished_at.desc().nulls_last(), AiTask.created_at.desc(), AiTask.id.desc()).limit(1)
    )
    info = artifact.raw_model_info or {}
    # 旧 PUT 允许用手工稿补齐空 content，后续再保存也不能把这种稿件当成 AI 初稿。
    if task is None and not info:
        return

    edited = confirmed.model_dump()
    # 历史教案可能没有后来添加的可选字段。前端回传其默认值时，排除自动补齐的差异。
    for name in edited.keys() - artifact.content.keys():
        field = type(confirmed).model_fields[name]
        if not field.is_required() and edited[name] == field.get_default(call_default_factory=True):
            del edited[name]
    retention, distance, fields = calculate_retention(artifact.content, edited)
    metric = db.scalar(select(ArtifactEditMetric).where(
        ArtifactEditMetric.artifact_type == artifact_type, ArtifactEditMetric.artifact_id == artifact.id,
    ))
    if metric is None:
        metric = ArtifactEditMetric(artifact_type=artifact_type, artifact_id=artifact.id)
        db.add(metric)
    # 编导 DAG 在同一任务内生成多类产物，生成时会把原始链路号记入产物元数据。
    metric.trace_id = task.trace_id if task else (info.get("trace_id") or "")
    snapshot = task.input_snapshot if task else {}
    metric.prompt_version = info.get("prompt_version") or snapshot.get("prompt_version") or ""
    metric.overall_retention_rate = retention
    metric.char_diff_count = distance
    metric.modified_fields = fields
    metric.editor_identifier = editor_identifier
    return metric


def metrics_overview(db: Session) -> HarnessOverview:
    """样本按产物等权；成本取步骤账本，避免与运行主表中的汇总快照重复累计。"""

    metric = ArtifactEditMetric
    modules = db.execute(select(
        metric.artifact_type, func.count(metric.id), func.avg(metric.overall_retention_rate),
    ).group_by(metric.artifact_type).order_by(metric.artifact_type))
    by_module = [
        ModuleRetention(artifact_type=name, sample_count=n, average_retention_rate=rate)
        for name, n, rate in modules
    ]
    total = sum(module.sample_count for module in by_module)
    weighted_sum = sum(module.average_retention_rate * module.sample_count for module in by_module)
    average = weighted_sum / total if total else None
    frequencies: Counter[str] = Counter()
    for fields in db.scalars(select(metric.modified_fields).execution_options(yield_per=500)):
        frequencies.update(fields)
    top = sorted(frequencies.items(), key=lambda item: (-item[1], item[0]))[:10]
    statuses = db.execute(select(AgentRun.status, func.count()).group_by(AgentRun.status))
    ledger = AgentStepLedger
    prompt, completion, cached = db.execute(select(
        func.coalesce(func.sum(ledger.prompt_tokens), 0), func.coalesce(func.sum(ledger.completion_tokens), 0),
        func.coalesce(func.sum(ledger.cached_tokens), 0),
    )).one()
    return HarnessOverview(
        total_metrics=total, overall_retention_rate=average, by_module=by_module,
        top_modified_fields=[ModifiedFieldCount(field=name, count=count) for name, count in top],
        run_status_counts=dict(statuses.all()),
        token_usage=TokenUsage(prompt_tokens=prompt, completion_tokens=completion, cached_tokens=cached,
                              cache_hit_rate=cached / prompt if prompt else 0.0),
    )
