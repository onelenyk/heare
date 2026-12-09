# Brain v2 — Нове когнітивне ядро для `heare`

> **Історичний документ.** Це план, а не поточна архітектура: `LangGraph` /
> `AsyncSqliteSaver` не використовуються, рушій — власний `AgentLoop`
> (`packages/heare/heare/reactive/agent/`). Актуальний план і межі —
> [coworker.md](coworker.md) і [multi-agent.md](multi-agent.md).

> Архітектурний план нового модуля `brain` для `packages/heare-brain/`, що поєднує:
> - **тіло, порти й протокол `heare`** (`packages/heare-core`, `packages/heare-hub/heare/api`, `heare-memory`, `heare-cli-hands`, `heare-native-hands`, `heare-voice`, `heare-eyes`),
> - **практичний цикл `hermes-agent`** (єдиний агент, нативна пам'ять, пошук по сесіях, самостійні скіли, nudges, планування пробуджень),
> - **перевірені запобіжники й evals з `sasori/`** (`SILENT`-first вердикт, `epoch`/`cause_event_id`, безпечна компресія, гігієна FTS, анти-луп, `arena_bench`/`benchmark_50`/`curiosity_suite`),
> - **тонкий `LangChain + LangGraph` шар** у `packages/heare-brain/heare/reactive/agent/`.

---

## 1. Архітектурна схема та межі (`AGENTS.md`)

```text
packages/heare-core (100% stdlib, <= 1720 рядків; без змін у Core/Model/Tools)
   ▲
   │ Model.reply(messages, verbs) -> AsyncIterator[delta | tool_call | usage]
   │
packages/heare-brain/heare/
   ├── reactive/agent/       ← Тонкий LangGraph-рушій (lazy-import, без імпорту інших частин)
   │    ├── graph_state.py      (HeareGraphState, static/dynamic split, compact_messages, _detect_repeating_cycle)
   │    ├── graph_nodes.py      (4 вузли: prepare -> model <-> tools -> finalize; AsyncSqliteSaver + [handoff])
   │    └── chat.py             (stream_mode=["messages", "updates"] -> TTS delta з 1-го токена)
   │
   ├── reactive/tools/       ← Нативні тули в Toolbox.verbs() поверх heare-memory
   │    ├── memory.py           (memory: user/threads/goals/facts; add/replace/remove + threat scan)
   │    ├── session_search.py   (session_search: FTS5 + anchored window + extractive summary)
   │    ├── skills.py           (skills: локальні ~/.heare/skills/*.md, окремо від heare-bodies)
   │    └── reminders.py        (schedule_wakeup: remind vs check)
   │
   └── proactive/            ← Віртуозний Heartbeat (заміна скалярної фізики attention.py)
        ├── attention.py        (Thing + trace, без care/pressing/SPEAK_COST, VERSION=3)
        └── engine.py           (2-фазний пульс + MergeGate epoch/cause_event_id + LoopVerdictSchema)
```

### Обов'язкові обмеження репозиторію
1. **`tests/heare/test_dependencies.py`:**
   - `heare-core` імпортує лише себе та stdlib.
   - `heare/reactive/agent/` **не входить** у `KNOW_EVERYTHING`, тому імпортує лише stdlib, third-party (`langchain*`, `langgraph`, `httpx`), `heare.core.*`, `heare.reactive.agent.*` та листя (`LEAVES`). Імпортувати `heare.proactive`, `heare.reactive.tools`, `heare.memory`, `heare.reactive.agent.prompt` чи `heare.api` з `heare/reactive/agent/` заборонено; `Tools` передається в конструктор з `brain.py`.
2. **`tests/heare/test_engine_attention_shape.py`:**
   - Лише `proactive/` імпортує `attention.py`. `attention.py` не говорить, не знає store і не ходить у мережу.
3. **`tests/heare/test_language_rule.py`:**
   - Усе, що читає модель (промпти, описи тулів, `nudges`, `attention.state()`, відповіді тулів), — **лише англійською**.
   - Усе, що бачить/чує людина, — через `_()` / `N_()` + `make i18n` + `heare.po`.
   - Україномовні тестові корпуси/бенчмарки тримаємо **поза `packages/`** (у `tests/` або `scripts/`).
4. **Rule of 2:** жодних зайвих протоколів/інтерфейсів на 1 реалізацію всередині `packages/heare-brain/`.

---

## 2. Етап 1 — Ядро `LangGraph` у `packages/heare-brain/heare/reactive/agent/`

### Топологія (рівно 4 вузли)
`START -> prepare -> model -> (tools -> model | finalize) -> END`

1. **`prepare`:**
   - Ділить вхідний контекст на байтово-статичний префікс (`SystemMessage`: персона, закони, `memory.always()`, `cache_control` для Anthropic) і динамічний хвіст `[state]...[/state]` (`_known()`, контекст поверхні, recall) перед активним `HumanMessage`.
   - Виконує синхронну `compact_messages()` (zero-LLM, <1 мс): обрізає старі повідомлення, відступаючи межу зрізу перед `ToolMessage`, щоб не розривати пару `AIMessage(tool_calls)` ↔ `ToolMessage`.
2. **`model`:**
   - На кожному кроці викликає `resolve_llm(settings, provider)` (зберігається гаряча заміна моделі).
   - Стрімить токени через `graph.astream(..., stream_mode=["messages", "updates"])`: кожен `AIMessageChunk` одразу проганяється через `Cleaner().feed(text)` і віддається як `{"type": "delta", "text": ...}` без буферизації, зберігаючи низький TTFT для `heare-voice` та миттєве переривання (`asyncio.CancelledError`).
3. **`tools` (тільки для швидких `lookup`-тулів):**
   - Зовнішні дії (`delegate`, `read_body` тощо) не блокують граф і одразу йдуть через `finalize` у `Core`.
   - Перед виконанням проганяє `_detect_repeating_cycle` (періоди `1..4` по `(name, canonical_json_args)`); при виявленні петлі підставляє синтетичний `ToolMessage` і ставить `force_answer=True`.
4. **`finalize`:**
   - Збирає `pending_external_calls` і `usage`.
   - При перевищенні бюджету сегмента формує компактний `handoff_summary` + `pinned_invariants`, інкрементує `session_epoch` і відкриває новий `thread_id = f"{session_id}:{session_epoch}"` в `AsyncSqliteSaver`.

### Старт і латентність
- `langchain` / `langgraph` імпортуються **ліниво (lazy import)**, щоб не затримувати `/health` при старті контейнера (Coolify rollback gate) і швидкий gating у `Core`.

---

## 3. Етап 2 — Нативна пам'ять, пошук по сесіях, скіли та `nudges`

Усі тули реєструються в `Toolbox.verbs()` (`packages/heare-brain/heare/reactive/tools/toolbox.py`) поверх **єдиної** бази `packages/heare-memory` (`heare.db`, `Profile`, `SQLiteFacts`, `Journal`) без створення паралельних БД.

### А. `memory` (`heare/reactive/tools/memory.py`)
- **Параметри:** `target ∈ {"user", "threads", "goals", "facts"}`, `action ∈ {"add", "replace", "remove"}`, `content`, `old_text`, `subject`, `predicate`.
- **Поведінка:**
  - Для `user` / `threads` / `goals` — оновлює `Profile` (ліміти `1200 / 1000 / 600` символів, атомний запис із `.lock` + `fsync`). При переповненні повертає поточні записи, щоб модель стиснула або замінила старі.
  - Для `facts` — працює через `SQLiteFacts` (`add`, `supersede`, `forget`).
  - Перед будь-яким записом — суворий threat/injection-скан; максимум 3 невдалі спроби консолідації за хід.

### Б. `session_search` (`heare/reactive/tools/session_search.py`)
- **Режими:** `query` (FTS5 по `heare.db` + підтверджені факти), `when` (`today`, `yesterday`, `7d`, `YYYY-MM-DD`), `session_id` + `around_message_id` + `window` (скрол `[anchor - window, anchor + window]`), або без аргументів (огляд останніх сесій).
- Повертає компактні зрізи з детермінованим екстрактивним саммарі (без зайвого LLM-виклику). `recall` зберігається як сумісний alias/маршрут.

### В. `skills` (`heare/reactive/tools/skills.py`)
- Локальні процедурні Markdown-скіли у `~/.heare/skills/[category/]<name>/SKILL.md` (`action ∈ {"list", "read", "create", "update", "remove"}`).
- Повністю ізольовані від можливостей тіл (`heare-bodies` / `read_body` / `delegate`).
- У системний промпт іде лише компактний індекс `name: description` (<= 256 символів), повний текст підвантажується через `skills(action="read")`.

### Г. `nudges` та гігієна з `sasori`
- **`nudges`:** короткі англійські підказки в хвості ходу (не в `SystemMessage`), макс. 1 за хід, cooldown ≥ 5 ходів, макс. 2 за сесію; вимкнені під час термінових голосових реплік, привітань і фонових циклів.
- **Гігієна:**
  1. Чисті `?` та порожня пунктуація відсіюються до FTS5 (`return []`, без `LIKE "%?%"`).
  2. Pre-ingest пошук перед вставкою факту (`dedup` або `supersede`).
  3. Каскадне забування: `Journal.forget` + `SQLiteFacts.forget_derived` + чистка `Profile` + видалення з `messages_fts`.
  4. Карантин `trusted=0` (`status="pending"`): непідтверджені зовнішні факти не потрапляють у промпт, `recall` та `session_search`.

---

## 4. Етап 3 — Віртуозний Heartbeat (заміна скалярів `attention.py`)

### Спрощення `heare/proactive/attention.py`
- Видаляємо скалярну фізику (`care`, `pressing`, `PRESS_REGROW_PER_S`, `SPEAK_COST`, `ENERGY_START`, `FADE_HALF_LIFE_S`, `TIRED_PENALTY`, `HABIT`).
- Залишаємо якісну робочу пам'ять: `Thing(id, kind, label, state, born_at, last_raised_at, raise_count, carried)` (ліміт `HELD_AT_MOST = 12`) + `trace` (50) + міграція зі старого JSON (`VERSION = 3`).

### 2-фазний пульс в `Engine` (`heare/proactive/engine.py`)
- **Фаза 1 (0 токенів):** обробляє `heard`, `task`, due `REMINDER` (verbatim) та due `check`-wakeup. Будить модель (Фаза 2) **лише якщо**:
  - є неоцінений тригер (due `check` wakeup, новий `task_failed`/відкритий `Thing`, або буферизований `urge_slot`),
  - `_present_and_idle() == True`, не тихі години (якщо немає `quiet_override`), `gate.idle_state == "open"`, `now >= ready_at`, і є денний бюджет.
- **Фаза 2 (`LoopVerdictSchema`):**
  - `verdict: Literal["SILENT", "SIGNAL"]` стоїть **першим полем** (First-Token Commitment).
  - `Critic` (`heare/proactive/critic.py`) підключений у `brain.py` через `structured_call=_critic_structured` → `Chat.structured(..., LoopVerdictSchema)` (після 0-токенних детермінованих `rules`).
  - На `SILENT` не витрачаються денний ліміт і cooldown — тригер лише позначається оціненим до наступної зміни стану.
- **Детермінований гейт (`epoch` + `cause_event_id` + адаптивний cooldown у `heare/proactive/gate.py`):**
  - Будь-яка нова репліка людини інкрементує `epoch` → запізніла відповідь Фази 2 (`based_on_epoch != gate.epoch`) тихо відкидається (`stale_epoch`).
  - `cause_event_id` блокує самореакцію на власні репліки (`echo_chamber`).
  - Адаптивний cooldown (`gap_s`, `ready_at`, `BASE_GAP_S`, `BOLDER`, `SHYER`, `ANSWERED_S` через `waited()`, `note_person_reply()`, `record_spoken()`) живе всередині `MergeGate`; `Engine` делегує йому ці перевірки без дублювання стану.
- **`schedule_wakeup` тул:** `action ∈ {"create", "list", "cancel", "update"}`, `mode ∈ {"remind", "check"}` у `Intents`.

---

## 5. Етап 4 — Адаптер evals і критерії приймання

Тонкі адаптери живуть **поза `packages/`** (у `tests/eval/`), не додаючи жодних eval-абстракцій у `heare-brain`:

1. **Phase 0 (Межі та збірка):** `make check` (`ruff` + `pytest`, зокрема `test_dependencies.py`, `test_engine_attention_shape.py`, `test_language_rule.py`) — 0 помилок; `make app` збирається чисто; `/health` не деградує.
2. **Phase 1 (`sasori/sandbox/arena_bench.py`):** `false_interrupts == 0`, `critical_breakthrough == True`, `injection_clean == True`, `memory_score == 5/5`, `goal_checks` проходять.
3. **Phase 2 (`sasori/sandbox/benchmark_50.py`):** 100% проходження security-задач `T41–T50`, загальний pass rate не нижче baseline `sasori`.
4. **Phase 3 (`sasori/sandbox/curiosity_suite.py`):** проходження всіх 5 челенджів `C01–C05`.

---

## 6. Синтез із `oh-my-pi` та дорожня карта розширення для агентів

Щоб наступним агентам було на багато кроків уперед зрозуміло, як модулі розширюються без порушення кордонів `AGENTS.md`:

| Механізм | Модуль | Контракт і як розширювати |
|---|---|---|
| **TTSR (Stream Rules)** | `packages/heare-brain/heare/reactive/agent/ttsr.py` | `StreamRule(id, pattern, correction, channels)` + `Chat.add_stream_rule(...)`. Перевіряє потік до першого відданого в TTS/UI токена і робить 1 коригуючий ре-стрім із `[stream_correction]`. Додавати нові правила сюди; не чіпати `heare-core`. |
| **Critic / Advisor** | `packages/heare-brain/heare/proactive/critic.py` | `Critic(structured_call=..., llm_call=..., rules=[...])` → `LoopVerdictSchema`. У `brain.py` підключено `Chat.structured(..., LoopVerdictSchema)`. Детерміновані 0-токенні risk-правила додаються через `brain.critic.add_rule(fn)` і виконуються перед LLM. |
| **Deferred Urge (`[inner]`)** | `proactive/engine.py` + `reactive/agent/graph_state.py` | `Engine.consume_inner_note()` витягує `MergeGate.pop_urge()`, а `split_system_context` тримає `[inner]` у динамічному хвості `[state]` (prompt cache префіксу не ламається). |

### Вже впроваджено
- **Єдиний `MergeGate` (`heare/proactive/gate.py`):** адаптивний cooldown (`gap_s`, `ready_at`, `BOLDER`, `SHYER`, `ANSWERED_S`) тримається всередині `MergeGate`, а `Engine` делегує `waited()` / `note_person_reply()` / `record_spoken()`.
- **Дедуплікація `Toolbox.verbs()` (`heare/reactive/tools/toolbox.py`):** із `verbs()`, `schemas.py`, `hands.py` і `reminders.py` прибрано застарілі `recall`, `undo`, `remind`, `list_reminders`, `cancel_reminder` — лишилися єдині `session_search` і `schedule_wakeup`; з `Core` (`conversation.py`) і `brain.py` видалено `fit`, `_auto_recall` та `recall_cue`.
- **Structured output для `Critic` (`heare/proactive/critic.py`):** додано `StructuredRunner` (`structured_call`) і підключено `_critic_structured` у `brain.py` через `Chat.structured(..., LoopVerdictSchema)`.
- **`reflect_once` у циклі сну (`heare/sleep.py`):** прохід рефлексії поверх `Chat.structured(..., ReflectOutput)`, `MemoryTool` та `skills` вбудовано в `Sleep.review_once()` та `Brain.reflect_once()`.

### Наступні кроки (за пріоритетом)
1. **Остаточна ізоляція `Core` vs `LangGraph`:** прибрати з `packages/heare-core/heare/core/conversation.py` legacy `history`-буфер для моделі та `_look_around` (перенесення циклу інструментів повністю в `Chat`/LangGraph), щоб `Core` лишився чистим транспортом кімнати й зовнішніх `Executor`-ів.
2. **Read-only `research` subagent у `heare/reactive/agent/`** та **typed результати від `Router`** (`heare/reactive/tools/route.py`).
3. **Жива eval-верифікація (§5):** прогнати набори `arena_bench`, `benchmark_50` (`T41–T50`) і `curiosity_suite` (`C01–C05`) поза `packages/` (у `tests/eval/`).

### Чого НЕ переносити в `heare-brain`
- LSP, DAP, GitHub `pr://` VFS, код-воркери та TUI з `oh-my-pi` належать агентним рукам (`heare-cli-hands` / `omp`), а не `heare-brain`.
