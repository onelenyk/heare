"""Hexagonal ports and lightweight local adapters for sasori.core."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from sasori.core.bus import Event, EventBus
from sasori.core.memory import MemoryStore
from sasori.core.state import atomic_write_json, read_json_safe


@runtime_checkable
class StateStorePort(Protocol):
    """Port for reading and persisting JSON-serializable state."""

    def load_json(self, key: str, default: dict[str, object]) -> dict[str, object]: ...

    def save_json(self, key: str, data: dict[str, object]) -> None: ...


@runtime_checkable
class MemoryPort(Protocol):
    """Port for episodic recall and fault-class lessons."""

    def recall(self, query: str, limit: int = 4) -> list[dict[str, object]]: ...

    def record_lesson(self, fault_class: str, lesson: str) -> None: ...

    def lessons_for(self, domain: str) -> list[str]: ...


@runtime_checkable
class ToolPort(Protocol):
    """Port for discovering and executing agent tools."""

    def list_tools(self, agent_id: str) -> list[dict[str, str]]: ...

    def execute(self, agent_id: str, action: str, arg: str = "") -> tuple[bool, str]: ...


@runtime_checkable
class TelemetryPort(Protocol):
    """Port for emitting structured telemetry events."""

    def emit(self, event_type: str, payload: dict[str, object]) -> None: ...


class LocalJsonStateStore:
    """File-backed StateStorePort using atomic JSON writes inside root_dir."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def _path_for(self, key: str) -> Path:
        rel = key if key.endswith(".json") else f"{key}.json"
        root = self.root_dir.resolve()
        target = (root / rel).resolve()
        if target == root or root not in target.parents:
            raise ValueError(f"Invalid state key outside root_dir: {key!r}")
        return target

    def load_json(self, key: str, default: dict[str, object]) -> dict[str, object]:
        return read_json_safe(self._path_for(key), default)

    def save_json(self, key: str, data: dict[str, object]) -> None:
        atomic_write_json(self._path_for(key), data)


class SqliteMemoryAdapter:
    """MemoryPort adapter delegating to the core SQLite WAL/FTS5 MemoryStore."""

    def __init__(self, memory: MemoryStore) -> None:
        self.memory = memory

    def recall(self, query: str, limit: int = 4) -> list[dict[str, object]]:
        hits = self.memory.search_fts(query, limit=limit)
        return [
            {"id": hit.id, "text": hit.text, "created_at": hit.created_at}
            for hit in hits
        ]

    def record_lesson(self, fault_class: str, lesson: str) -> None:
        self.memory.record_lesson(fault_class, lesson)

    def lessons_for(self, domain: str) -> list[str]:
        return self.memory.lessons_for(domain)


class NoOpTelemetry:
    """Default TelemetryPort implementation that discards emitted events."""

    def emit(self, event_type: str, payload: dict[str, object]) -> None:
        return None


class EventBusTelemetryAdapter:
    """TelemetryPort adapter publishing events to the core EventBus telemetry lane."""

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus

    def emit(self, event_type: str, payload: dict[str, object]) -> None:
        self.bus.publish_telemetry(Event(kind=event_type, payload=dict(payload)))
