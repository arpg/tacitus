"""Pluggable VLM UX judge package (defaulting to OpenAI-compatible Qwen4 VLM)."""
from .evaluator import build_prompts, judge_diff_report, judge_run_bundle
from .providers import (
    DEFAULT_ENV_PROFILE,
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_VLM_BASE_URL,
    DEFAULT_VLM_MODEL,
    CommandProvider,
    MockVLMProvider,
    OllamaNativeProvider,
    OpenAICompatibleVLMProvider,
    Qwen4OpenAIProvider,
    VLMProvider,
    create_provider,
    list_providers,
    load_env_profile,
    register_provider,
)

__all__ = [
    "DEFAULT_ENV_PROFILE",
    "DEFAULT_MAX_CONCURRENCY",
    "DEFAULT_VLM_BASE_URL",
    "DEFAULT_VLM_MODEL",
    "VLMProvider",
    "OpenAICompatibleVLMProvider",
    "Qwen4OpenAIProvider",
    "OllamaNativeProvider",
    "CommandProvider",
    "MockVLMProvider",
    "create_provider",
    "list_providers",
    "load_env_profile",
    "register_provider",
    "build_prompts",
    "judge_run_bundle",
    "judge_diff_report",
]
