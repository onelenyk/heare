"""Runtime configuration for Sasori LangGraph runner and API server."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_str(name: str, default: str) -> str:
    raw = os.environ.get(name, "").strip()
    return raw if raw else default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_cors_origins(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    origins = tuple(item.strip() for item in raw.split(",") if item.strip())
    return origins if origins else default


@dataclass(frozen=True)
class RuntimeConfig:
    """Immutable runtime settings for the LangGraph cognitive runner and API."""

    model: str = "google/gemini-2.5-flash-lite"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    llm_temperature: float = 0.32
    llm_max_tokens: int = 900
    llm_timeout_s: float = 25.0
    input_cost_per_1m: float = 0.15
    output_cost_per_1m: float = 0.60
    summary_char_limit: int = 1200
    tool_result_char_limit: int = 4000
    api_key: str = ""
    cors_origins: tuple[str, ...] = ("*",)
    max_agents_per_session: int = 6
    max_train_episodes: int = 20
    max_delegate_steps: int = 8

    @classmethod
    def from_env(cls) -> RuntimeConfig:
        """Build a RuntimeConfig from environment variables with safe defaults."""
        model = _env_str("OPENROUTER_MODEL", "") or _env_str("SASORI_MODEL", "google/gemini-2.5-flash-lite")
        return cls(
            model=model,
            openrouter_base_url=_env_str("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
            llm_timeout_s=_env_float("SASORI_LLM_TIMEOUT_S", 25.0),
            input_cost_per_1m=_env_float("SASORI_INPUT_COST_PER_1M", 0.15),
            output_cost_per_1m=_env_float("SASORI_OUTPUT_COST_PER_1M", 0.60),
            api_key=os.environ.get("SASORI_API_KEY", "").strip(),
            cors_origins=_env_cors_origins("SASORI_CORS_ORIGINS", ("*",)),
        )
