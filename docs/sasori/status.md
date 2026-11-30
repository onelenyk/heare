# Sasori — Status

> Підсумок стану на кінець роботи над двошаровою архітектурою (гілка `v2/sasori`).

## Що це

Sasori — автономний когнітивний агент. Істота з реальним внутрішнім станом
(воля, драйви, тиск), яка діє через одну руку (`shell`) на власній машині
(Docker/Linux-контейнер) і тримає свій стан чесним через окремий нагляд.

## Архітектура — три шари

```
ІСТОТА (core/)       воля, душа, пам'ять, тиск — стан, не тули
   │  виражає волю (VolitionDecision), не викликає її
РУКИ (skills/)       shell — єдина дія на світ (повний доступ)
   │
МАШИНА (docker)      межа безпеки = контейнер, не кодові стіни
```

Плюс **наглядач** (`runtime/monitor.py`) — детермінований, дивиться збоку:
coherence (чи компілюється код), volition gate.

Деталі — у чотирьох дизайн-документах:
- `architecture-two-layer.md` — межа «істота vs інструмент».
- `architecture-mind-acts.md` — воля = стан, решта = дія.
- `architecture-two-loops.md` — два лупи (actor + monitor), два канали, математика.
- `architecture-multi-loop.md` — N лупи навколо одного стану: кандидат → воротар-увага → commit → broadcast.

## Що реалізовано (в коді, тестується)

| Шматок | Де |
|---|---|
| `shell` — typed скил, повний доступ | `sasori/skills/shell.py` |
| typed протокол (без string round-trip) | `sasori/runtime/graph.py` `_execute_skill` |
| межа internal/coordination | `sasori/core/proactive.py` `internal_acts()` / `coordination_tools()` |
| legacy тули приховані від LLM | `graph.py` `_LEGACY_SHELL_COVERED_TOOLS` |
| воля = structured стан | `graph.py` `_VolitionDecision` / `_WillChoice` |
| монітор (детермінований нагляд) | `sasori/runtime/monitor.py` `MonitorLoop.run_tick` |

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

## Що лишилось (todo)

1. **Фіналізувати волю** — прибрати місток `set_will` tool_call; `commit_will`
   напряму з `VolitionDecision.will` (вимагає routing-зміни).
2. **Паралельний моніторний цикл** — витягнути 5 моніторних вузлів в окремий
   `asyncio.task` (зараз `MonitorLoop.run_tick` викликається з `_plan_llm`).
3. **Prompt caching** — стискати історію рідше (раз на N кроків), винести
   `rules`/`lessons` зі статичного префікса.
4. **recall/remember** — вирішити, чи лишаються тулами, чи зливаються з
   автоматичним циклом пам'яті (`loop.py` вже робить search_fts/ingest).

## Правило, яке тримало все «в синку»

> Кожна абстракція або працює в коді прямо зараз, або її нема. Жодного коду
> «про запас», жодної функції для майбутнього. (Правило 2 з `AGENTS.md`.)
