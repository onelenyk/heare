# Sasori — Will, Self-acts, and Hands: the second half of Phase 2

> Статус: дизайн, виправлений після критики. Доповнює `architecture-two-layer.md`.

## Проблема

Перша половина Фази 2 розділила **код** (`internal_acts()` vs `coordination_tools()`,
підключила зовнішні skills через typed протокол). Але **вираження** ще не
розділене: `set_will`, `recall`, `remember`, `create_puppet` досі є
`tool_calls`, які LLM кличе нарівні з `shell`. Єдиний реальний акт волі
(`umwelt.commit_will`) має єдиного прод-викликача — обробник тула `set_will`.

## Дві осі — правильна модель

Внутрішні акти не можна зливати в один кошик. Є **дві осі**:

| | **Стан** (вибір, без результату) | **Дія** (запит-відповідь) |
|---|---|---|
| **На себе** | `will` | `recall` / `remember` / `create_puppet` |
| **На світ** | — | `shell` / `read_file` / `write_file` / `shared_*` |

- **Стан** (`will`) — «я обираю BUILD». Нема результату назад. **Не тул.**
- **Дія** — дає результат назад (згадане, записане, створений тул, вміст,
  вивід). Це tool_call, незалежно від того, діє вона на себе чи на світ.

Помилка першої версії дизайну: злиття «стану» з «діями на себе» в один
`MindDecision`. Виправлення: **тільки воля — structured output; решта — дії.**

## Фінальна модель — три категорії, два механізми

```
ВОЛЯ (стан)
   structured output (VolitionDecision), ТІЛЬКИ коли volition gate відкритий
   → commit_will (внутрішній цикл). Рідкісна подія.

ДІЯ НА СЕБЕ (self-acts)   tool_call, source="self"
   recall / remember / create_puppet

ДІЯ НА СВІТ (world-tools) tool_call, source="world"
   shell / read_file / write_file / shared_write / shared_read
```

**Ключова вигода:** подвоєння LLM-викликів зникає. Воля — рідкісна подія
(gate відкривається не щокроку). Звичайний крок = один виклик (self-act або
world-tool). Вольовий крок = один structured виклик. Жодного «mind перед
кожним act».

## Структура VolitionDecision

```python
class WillChoice(BaseModel):
    mode: Literal["EXPLORE", "BUILD", "STABILIZE", "CONNECT", "STILLNESS"]
    commitment: str = Field(description="Concrete goal for this mode.")
    rationale: str = Field(default="", description="Why this mode/commitment.")
    resolve: float = Field(default=0.65, ge=0.2, le=0.95)

class VolitionDecision(BaseModel):
    """The agent's conscious choice when the volition gate is open."""
    thought: str = ""
    say: str = ""
    self_goal: str = ""
    will: WillChoice  # REQUIRED — gate open means a will must be chosen
```

## Переосмислення volition_phase

Зараз gate відкритий → LLM звужується до **тільки** `set_will` tool,
`tool_choice="required"`. Це «воля як тул».

Нове: gate відкритий → `_plan_llm` використовує
`llm.with_structured_output(VolitionDecision)` замість `bind_tools`. LLM
*виражає* волю, `_plan_llm` викликає `commit_will`. Жодного tool_call.

В усіх інших кроках `_plan_llm` працює як зараз — `bind_tools` зі списком дій
(self + world), без `set_will` у списку.

## Зміни в `_build_lc_tools`

1. `set_will` **видалити** зі списку тулів повністю.
2. `recall` / `remember` / `create_puppet` — лишити, але з `source="self"`.
3. `shell` / `read_file` / `write_file` / `shared_*` — `source="world"`.

Диспетчеризація в `_sandbox_exec_node` не змінюється: self-acts ідуть через
`_run_native_tool` (як зараз), world-tools через `_execute_skill` / `env.execute`.

## Міграція (3 кроки, кожен перевірюваний)

1. **Додати `VolitionDecision` + structured-виклик для gate**, не чіпаючи
   наявний `set_will` тул. Паралельно, тимчасово. Перевірити юніт-тестом,
   що `commit_will` викликається з `VolitionDecision.will`.
2. **Переключити** gate-кроки на structured (прибрати `set_will` тул з
   `bind_tools`). Оновити контрактні тести.
3. **Позначити source="self"/"world"** і прибрати JSON-fallback на користь
   structured fallback.

## Тести, які зміняться (з аудиту)

- `test_umwelt_v7.py:208` — set_will як native tool → замінити на `commit_will`
  напряму або через structured.
- `test_production_tools_and_lanes.py:29` — `_serialize_tool_args("set_will")`
  → видалити (воля більше не string-тул).
- `test_production_tools_and_lanes.py:74` — `"set_will" in names` → змінити:
  set_will **не** в списку тулів.
- `test_mini_world.py:62` — `recall`/`remember` в tool_names → лишаються
  (source="self"), але перевірити source.
- `test_delegation.py`, `test_soul_and_brain_console.py`,
  `test_phase1_ports.py` — `create_puppet`/`shared_*` через `_run_native_tool`
  → без змін (лишаються діями).

## Чого НЕ робимо

- НЕ зливаємо will з recall/remember/create_puppet в один structured output
  (стан ≠ дія).
- НЕ переводимо зовнішні тули на structured output (втратили б JSON Schema
  для args).
- НЕ видаляємо `commit_will`/`_run_native_tool` — вони лишаються внутрішнім
  виконавцем; змінюється лише канал вираження волі.
- НЕ чіпаємо `shared_*` — зовнішня координація, tool_call.

## Критерії успіху

1. `set_will` **відсутній** у `_build_lc_tools` — воля більше не tool_call.
2. Воля змінюється тільки через `VolitionDecision.will` → `commit_will`.
3. `recall`/`remember`/`create_puppet` — tool_calls з `source="self"`.
4. Зовнішні тули — tool_calls з `source="world"`, typed JSON Schema.
5. Без подвоєння викликів: кожен крок = один LLM-виклик.
6. 100+ тестів зелених, core-чистота тримається.
