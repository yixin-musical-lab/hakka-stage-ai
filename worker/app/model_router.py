"""智能体步骤的模型档位与计费字段，复用现有供应商白名单。"""

from collections.abc import Mapping
from typing import Any

from app.config import WorkerSettings
from app.llm_options import provider_models


class ModelRouter:
    def __init__(self, settings: WorkerSettings) -> None:
        self.settings = settings

    def resolve(self, tier: str) -> tuple[str, str]:
        """根据步骤档位选择已配置的供应商和模型，在发起计费请求前校验。"""

        routes = {
            "lite": (self.settings.harness_lite_provider, self.settings.harness_lite_model),
            "pro": (self.settings.harness_pro_provider, self.settings.harness_pro_model),
        }
        if tier not in routes:
            raise ValueError(f"未知模型档位：{tier}")
        provider, model = routes[tier]
        if model not in provider_models(provider):
            raise ValueError(f"档位 {tier} 配置错误：{provider} 不支持模型 {model}")
        return provider, model


def extract_usage(usage: Any) -> dict[str, int]:
    """接受 OpenAI SDK usage 对象或已序列化的字典；缓存命中是输入 Token 的子集。"""

    def field(source: Any, name: str) -> Any:
        return source.get(name) if isinstance(source, Mapping) else getattr(source, name, None)

    cached = field(usage, "prompt_cache_hit_tokens")
    if cached is None:
        cached = field(field(usage, "prompt_tokens_details"), "cached_tokens")
    if cached is None:
        cached = field(usage, "cached_tokens")
    return {
        "prompt_tokens": int(field(usage, "prompt_tokens") or 0),
        "completion_tokens": int(field(usage, "completion_tokens") or 0),
        "cached_tokens": int(cached or 0),
    }
