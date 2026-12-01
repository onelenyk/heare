# Sasori — Status

> Підсумок стану на гілці `v2/sasori` (оновлено після переходу до моделі когнітивних сесій).

## Що це

Sasori — автономний когнітивний агент. Істота з безперервним внутрішнім станом
($S_{\text{self}} \times S_{\text{rel}} \times S_{\text{world}} \times S_{\text{umwelt}}$),
що діє неблокуюче через окремих воркерів (`shell` у контейнері) і тримає цілісність
через єдину append-only `Master`-сесію та якісний `Merge Gate`.

## Архітектура — три шари + когнітивні сесії

```
ІСТОТА (core/)       факторизований стан S, пам'ять, воля, увага
   │  Master (append-only + Rollover) ◄── Merge Gate (SILENT | SPEAK) ◄── Spectra / Responsibility
   │  делегує неблокуюче (Workers)
РУКИ (skills/)       shell — єдина дія на світ (повний доступ у Worker-сесіях)
   │
МАШИНА (docker)      межа безпеки = контейнер, не кодові стіни
```

Плюс **наглядач** (`runtime/monitor.py`) — детермінований, дивиться збоку:
coherence (чи компілюється код), volition gate, і паралельні лупи (`MonitorLoop`, `CriticLoop`).

Деталі — у п'яти дизайн-документах:
- `architecture-two-layer.md` — межа «істота vs інструмент».
- `architecture-mind-acts.md` — воля = стан, решта = дія.
- `architecture-two-loops.md` — два лупи (actor + monitor), два канали, математика fast–slow.
- `architecture-multi-loop.md` — узагальнення до N лупів навколо одного стану (Global Workspace).
- `architecture-cognitive-sessions.md` — **актуальний план**: єдиний примітив `Session`, `Master` append-only + `Rollover`, неблокуючі `Workers`, якісний `Merge Gate` без скалярів, захист від дрейфу `S_self`.

## Що реалізовано (в коді, тестується)

| Шматок | Де |
|---|---|
| `shell` — typed скил, повний доступ | `sasori/skills/shell.py` |
| typed протокол (без string round-trip) | `sasori/runtime/graph.py` `_execute_skill` |
| межа internal/coordination | `sasori/core/proactive.py` `internal_acts()` / `coordination_tools()` |
| legacy тули приховані від LLM | `graph.py` `_LEGACY_SHELL_COVERED_TOOLS` |
| воля = structured стан (без містка `set_will`) | `graph.py` `_VolitionDecision` + `_route_after_plan` |
| монітор, критик, відповідальності | `sasori/runtime/monitor.py` (`MonitorLoop`, `CriticLoop`, `ResponsibilityLoop`, `ResponsibilitySlices`) |
| якісний `MergeGate` і `LoopVerdict` | `sasori/runtime/monitor.py` (`SILENT \| SPEAK`, `epoch`, `echo_chamber`, `urge_slot`, `idle_cooldown`) |
| неблокуючі `Workers` | `sasori/runtime/workers.py` (`WorkerDispatcher`), `graph.py` (`spawn_worker`) |
| `Master` append-only + `Rollover` | `brain_sessions.py` (`rollover`, `build_handoff`), `graph.py` (`_context_compactor` без `RemoveMessage`) |
| розведені `step_lock` / `lock` + Console UI | `fastapi_app.py`, `sasori/runtime/static/console.{html,css,js}` |

## Ключові рішення

1. **Не винаходити** — MCP / JSON Schema / Pydantic (індустріальний стандарт).
2. **Один shell** замість 15 тулів (як Claude Code / Codex).
3. **Воля = стан** — `VolitionDecision` (structured output), не тул `set_will`.
4. **Межа = машина** — повний shell у контейнері, не кодові стіни.
5. **Монітор = гібрид** — детермінований нагляд часто, LLM-рефлексія рідко.
6. **Онлайн ≠ офлайн** — shell (typed) для LLM; файлові (string) для
   детермінованого fallback-планера без LLM.

## Запуск

```bash
# локально (Mac)
uv run python -m sasori.runtime --host 127.0.0.1 --port 8790 --target /tmp/sasori-lab

# у контейнері (його «машина»)
docker compose -f docker/sasori-sandbox.compose.yml up --build -d
```

Консоль: http://127.0.0.1:8790 (slash-команди `/tick /hb /reset /help`).

## Що лишилось (todo — за `architecture-cognitive-sessions.md`)

1. **Інжект `[inner]` та `[handoff]` у `Master`-промпт** (`graph.py`, `fastapi_app.py`) —
   подавати `inner_text` з `MergeGate` та `[handoff]` після `Rollover` у хвіст `Master`.
2. **LLM-спектри на `with_structured_output(LoopVerdict)`** (`monitor.py`) —
   додати Pydantic-вердикт для реального LLM-виклику `Critic` / `Self` / `Relationship`
   із `First-Token Commitment` (`SILENT` за замовчуванням).
3. **Адаптер до протоколу `heare`** — підключити `sasori` як новий `brain` до
   `heare-voice`, `heare-cli-hands` і `Sessions` (`/api/input`, `/api/events`, `/api/executor/*`).

## Правило, яке тримало все «в синку»

> Кожна абстракція або працює в коді прямо зараз, або її нема. Жодного коду
> «про запас», жодної функції для майбутнього. (Правило 2 з `AGENTS.md`.)
