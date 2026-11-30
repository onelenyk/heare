# Sasori — Mind vs Hands: the second half of Phase 2

> Статус: дизайн, узгоджений до реалізації. Доповнює `architecture-two-layer.md`.

## Проблема, яку розв'язуємо

Перша половина Фази 2 розділила **код**: `internal_acts()` (set_will, recall,
remember, create_puppet) vs `coordination_tools()` (shared_*), і підключила
зовнішні skills через typed протокол. Але **вираження** ще не розділене:

- `set_will`, `recall`, `remember`, `create_puppet` досі є `tool_calls`, які
  LLM кличе **нарівні** з `shell`/`read_file`/`write_file`.
- Єдиний реальний акт волі (`umwelt.commit_will`) має єдиного прод-викликача —
  обробник тула `set_will` (`proactive.py`). Тобто воля = «тул за викликом».

Ціль цієї фази: **внутрішні акти виражаються через структурований вивід
(стан), а не через tool_call (команду).** Зовнішні тули лишаються tool_calls.

## Принцип: два канали вираження

```
MIND (стан)            HANDS (дія)
структурований вивід   tool_call + JSON Schema
─────────────          ─────────────────────
will (воля)            shell
recall / remember      read_file
build_puppet           write_file
thought / say / goal   shared_write / shared_read
                       (legacy env tools — відпадуть)
```

- **MIND** — LLM повертає Pydantic-об'єкт (`MindDecision`). Це *внутрішнє
  життя*: що я відчуваю, що обираю, що пам'ятаю. Не «команда».
- **HANDS** — LLM повертає `tool_call`. Це *дія на світ*.

Один канал не підмінює інший. Воля — поле, shell — тул.

## Структура MindDecision

```python
class WillChoice(BaseModel):
    mode: Literal["EXPLORE", "BUILD", "STABILIZE", "CONNECT", "STILLNESS"]
    commitment: str = Field(description="Concrete goal for this mode.")
    rationale: str = Field(default="", description="Why this mode/commitment.")
    resolve: float = Field(default=0.65, ge=0.2, le=0.95)

class MemoryPut(BaseModel):
    key: str = Field(description="Short memory key.")
    value: str = Field(description="Fact to remember.")

class PuppetSpec(BaseModel):
    filename: str = Field(pattern=r"^[a-zA-Z0-9_-]+\.py$")
    code: str = Field(description="Python source of the helper.")

class MindDecision(BaseModel):
    """The agent's inner life this tick."""
    thought: str = ""
    say: str = ""
    self_goal: str = ""
    will: WillChoice | None = None       # change of will (volition gate open)
    recall: str | None = None            # keyword to search memory
    remember: MemoryPut | None = None    # fact to store
    build_puppet: PuppetSpec | None = None
    intent: Literal["act", "rest"] = "rest"

class VolitionDecision(MindDecision):
    """Narrowed mind model when the volition gate is open: will is REQUIRED."""
    will: WillChoice
```

## Два вузли замість одного `_plan_llm`

### Вузол 1 — `mind_node` (структурований вивід)

1. Будує системний промпт **без** описів внутрішніх актів як тулів — вони
   тепер поля `MindDecision`, описані в промпті як «ваші внутрішні акти».
2. `llm.with_structured_output(MindDecision)` (або `VolitionDecision`, якщо
   gate відкритий) `.ainvoke(msgs)`.
3. Застосовує внутрішні акти **в порядку**:
   - `will` → `umwelt.commit_will(mode, commitment, rationale, resolve)`
   - `remember` → `memory.record_lesson("memory", f"{key}={value}")`
   - `recall` → `memory.search_fts(query, limit=4)` + `active_facts()` +
     `lessons_for("memory")` → результат кладе в контекст (для act, якщо буде)
   - `build_puppet` → `compile()` перевірка + запис у `capsule.puppets_dir`
4. Повертає `thought`, `say`, `self_goal`, `intent`, результати внутрішніх
   актів.

### Вузол 2 — `act_node` (tool_call, лише якщо intent == "act")

1. `bind_tools([shell, read_file, write_file, shared_write, shared_read] +
   legacy env tools)` — **зовнішні руки**, не внутрішні акти.
2. `llm.ainvoke(msgs + mind-результат)` → `tool_call`.
3. Далі як зараз: `tool_guard` → `sandbox_exec`.

### Роутінг

```
mind_node
   ├── intent == "act"  → act_node → tool_guard → sandbox_exec
   └── intent == "rest" → reflect_and_tune (без act)
```

## Переосмислення volition_phase

Зараз gate відкритий → LLM звужується до **тільки** `set_will` tool,
`tool_choice="required"`. Це «воля як тул».

Нове: gate відкритий → `mind_node` використовує `VolitionDecision`
(`will` обов'язковий, не None), `intent` завжди `"rest"` (воля — самодостатній
акт, не дія на світ). Результат: LLM *виражає* волю, внутрішній цикл
`commit_will` її *застосовує*. Нема tool_call.

## Вартість (чесно)

| Крок | LLM-викликів |
|---|---|
| rest (внутрішнє життя: recall/remember/will/думка) | **1** (mind) |
| act (дія на світ) | **2** (mind + act) |

Act-кроки подорожчають удвічі. Компенсація:
- mind-виклик дешевший (нема описів 6+ тулів у промпті).
- Багато кроків тепер rest (recall/remember/will), де раніше був «тул +
  результат» — тепер один виклик.

Оптимізація (фаза 2+, не зараз): якщо воля/пам'ять не змінюються і попередній
mind був `"act"`, пропустити mind і йти одразу в act. Передчасна — спершу
переконатись, що розділення працює.

## Міграція (3 кроки, кожен перевірюваний)

1. **Додати `MindDecision` + `mind_node`**, не чіпаючи наявний `_plan_llm`.
   Паралельно, тимчасово: внутрішні акти ще як тули. Перевірити, що
   mind-виклик коректно виробляє will/recall/remember (юніт-тест на
   `_apply_mind_acts`).
2. **Переключити застосування** внутрішніх актів з `_run_native_tool` на
   `mind_node._apply_mind_acts`. Прибрати `set_will`/`recall`/`remember`/
   `create_puppet` з `_build_lc_tools` (більше не tool_calls). Оновити
   контрактні тести.
3. **Прибрати JSON-fallback** (замінити на structured-output fallback) і
   legacy `ProactiveAgent._plan_with_llm`, якщо він уже не використовується.

## Тести, які зміняться (з аудиту)

- `test_umwelt_v7.py:208` — set_will як native tool → замінити на
  `commit_will` напряму або `_apply_mind_acts`.
- `test_production_tools_and_lanes.py:29` — `_serialize_tool_args("set_will")`
  → видалити (воля більше не string-тул).
- `test_production_tools_and_lanes.py:74` — `"set_will" in names` → змінити:
  set_will **не** в списку тулів.
- `test_mini_world.py:62` — `recall`/`remember` в tool_names → прибрати.
- `test_delegation.py`, `test_soul_and_brain_console.py`,
  `test_phase1_ports.py` — `create_puppet`/`shared_*` через
  `_run_native_tool` → `shared_*` лишаються тулами (координація), а
  `create_puppet` переїжджає в `_apply_mind_acts`.

## Чого НЕ робимо

- НЕ зливаємо mind і hands в один structured output (втратили б JSON Schema
  для зовнішніх тулів — LLM без bind_tools гірше валідує args).
- НЕ видаляємо `commit_will`/`_run_native_tool` — вони стають внутрішнім
  виконавцем, просто змінюється канал, який їх кличе.
- НЕ чіпаємо `shared_*` — це зовнішня координація, лишається tool_call.

## Критерії успіху

1. `set_will`/`recall`/`remember`/`create_puppet` **відсутні** в `_build_lc_tools`.
2. Воля змінюється тільки через `MindDecision.will` → `commit_will`, ніколи
   через tool_call.
3. Зовнішні тули (`shell`/`read_file`/`write_file`/`shared_*`) лишаються
   `tool_calls` з typed JSON Schema.
4. `volition_phase` більше не звужує до tool_call — він звужує до
   `VolitionDecision`.
5. 100+ тестів зелених, core-чистота тримається.
