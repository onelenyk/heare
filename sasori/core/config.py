"""Immutable configuration dataclasses for SasoriCore soul, playbook, and proactive agent."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SoulConfig:
    """Tuning parameters for SoulEngine affect dynamics and desire gating."""

    initial_curiosity: float = 0.65
    initial_boredom: float = 0.1
    initial_frustration: float = 0.0
    initial_satisfaction: float = 0.3
    initial_loneliness: float = 0.1
    max_recent_sigs: int = 8
    repeat_boredom_delta: float = 0.18
    repeat_curiosity_delta: float = 0.10
    novel_curiosity_delta: float = 0.16
    novel_boredom_delta: float = 0.22
    fail_frustration_delta: float = 0.18
    fail_satisfaction_delta: float = 0.08
    success_satisfaction_delta: float = 0.14
    success_frustration_delta: float = 0.12
    loneliness_tick_delta: float = 0.04
    satiation_action_delta: float = 0.35
    satiation_threshold: float = 0.85
    boredom_switch_threshold: float = 0.65
    speak_loneliness_threshold: float = 0.60
    satiating_actions: tuple[str, ...] = ("create_puppet", "write_file", "write_patch")


@dataclass(frozen=True)
class PlaybookConfig:
    """Tuning parameters for Playbook rule confidence, verification, and pruning."""

    default_confidence: float = 0.6
    verify_min_wins: int = 2
    verify_min_win_rate: float = 0.65
    max_rules: int = 32
    active_limit: int = 8


@dataclass(frozen=True)
class AgentConfig:
    """Top-level configuration for ProactiveAgent and its subsystems."""

    llm_max_tokens: int = 260
    llm_temperature: float = 0.32
    slow_step_budget_usd: float = 0.01
    tool_result_preview_chars: int = 1600
    puppet_timeout_s: float = 5.0
    soul: SoulConfig = field(default_factory=SoulConfig)
    playbook: PlaybookConfig = field(default_factory=PlaybookConfig)
