"""Harness 看板的公共响应契约，所有比率均使用 0～1 的小数。"""

from pydantic import Field

from app.schemas.base import ApiSchema


class ModuleRetention(ApiSchema):
    artifact_type: str = Field(description="产物模块，例如 lesson_plan 或 musical_script")
    sample_count: int = Field(description="已保存人工确认稿的产物数")
    average_retention_rate: float = Field(description="本模块各产物初稿保留率的算术平均值")


class ModifiedFieldCount(ApiSchema):
    field: str = Field(description="被修改的顶层字段名")
    count: int = Field(description="最新确认稿中修改了该字段的产物数")


class TokenUsage(ApiSchema):
    prompt_tokens: int = Field(description="步骤账本累计输入 Token，包含缓存命中部分")
    completion_tokens: int = Field(description="步骤账本累计输出 Token")
    cached_tokens: int = Field(description="输入 Token 中命中供应商缓存的数量")
    cache_hit_rate: float = Field(description="缓存命中数除以输入 Token 数，暂无输入时为 0")


class HarnessOverview(ApiSchema):
    total_metrics: int = Field(description="有初稿编辑打点的独立产物总数")
    overall_retention_rate: float | None = Field(description="逐份产物平均的初稿保留率，尚无样本时为空")
    by_module: list[ModuleRetention] = Field(description="分模块样本数与平均保留率")
    top_modified_fields: list[ModifiedFieldCount] = Field(description="修改产物数最多的十个字段，同频按字段名排序")
    run_status_counts: dict[str, int] = Field(description="按智能体运行状态汇总的运行次数")
    token_usage: TokenUsage = Field(description="从步骤账本汇总的用量，每个步骤只计一次")
