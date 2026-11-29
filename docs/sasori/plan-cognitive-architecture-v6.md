# Sasori v6 — Cognitive Architecture & Living World Plan

> **Мета:** перевести Sasori з реактивного циклу `1 тік = 1 тул` із симптоматичними обмежувачами (`anti_loop`) на цілісну когнітивну архітектуру **Perception → World Model → Homeostasis (Soul) → Active Intent → Action → Sleep Consolidation**, зберігаючи 100% чистоту `sasori/core/` (0 зовнішніх залежностей).

---

## 1. Кореневі проблеми, зафіксовані в сесії `T878` (`513` кроків)

1. **Дедлок бюджету `slow_cap` + `offline` + `anti_loop`:**
   - 100% LLM-кроків списувалися в `slow` (`spent_slow_usd = 0.3405 / 0.35`, тоді як `fast = 0.0`, `motor = 0.0`).
   - При залишку `< $0.01` `plan_llm` назавжди падав в `offline`, `_offline_life_planner` повертав `sense()`, а `_tool_guard_node` блокував `sense()` (`anti_loop:sense()`, 113 разів), що дало **107 порожніх `ok=False` кроків поспіль**.
2. **«Сліпий» `SoulEngine` та накопичення `bored`-бажань:**
   - Блокування в `_tool_guard_node` оминали `SoulEngine.observe_outcome()`, тому `affect` застиг на `curiosity=1.0, satisfaction=1.0, frustration=0.0` під час 107 помилок.
   - `_activate_fresh_desire()` не перевикористовував і не обрізав `bored`-бажання → **176** записів (`162 bored`).
3. **Подвійна бухгалтерія `LifeWorldEnv` ↔ `LifeEngine`:**
   - `rest` додавав `+22` двічі (`_handle_rest` і `record_tick`).
   - `submit_job` інкрементував `jobs_completed` двічі (`_handle_submit_job` і `record_tick`).
   - `completed_job_ids` жив лише в RAM і скидався після рестарту контейнера.
4. **Амнезія контексту + фейковий сон:**
   - `compacted_summary` затирав вміст файлів → `read_file` викликався **127 разів** на 11 файлах (`files_explored = 147`), причому кожне повторне читання давало `+8 XP`.
   - `sleep_cycles = 14` лише додавав `+35` енергії без реальної консолідації фактів у довгу пам'ять (`memories_stored = 1`).
5. **Відсутність утримання наміру (`ActiveIntent`):**
   - `Soul` і вибір дії були розірвані: без активного `Intent` модель на кожному тіку скочувалася в рутинні звички (`read_file → rest → list_files → search_code`).
6. **Скінченний статичний світ після `worker`:**
   - `JOB_BOARD` містив лише 4 роботи; після їх завершення світ зупинявся.

---

## 2. Цільова архітектура (5 чистих шарів)

### Шар 1 — `WorldKnowledge` + `Information Gain` (`sasori/core/world_model.py`, Pure Core)
- Структурована робоча карта світу:
  - `files: dict[str, FileKnowledge]` (`path`, `content_hash`, `summary`, `last_seen_tick`, `read_count`).
  - `active_intent: ActiveIntent | None` (`id`, `desire_kind`, `goal`, `target`, `steps_taken`, `max_steps`, `status`).
  - Персистентність через `StateStorePort` / `world_model_<agent>.json`.
- **Information Gain (`novelty`):**
  - `record_file_observation(path, content, tick) -> bool` (повертає `True`, лише якщо файл новий або `sha256` змінився).
  - `record_file_mutation(path, content, tick)` оновлює хеш після `write_file`/`write_patch`.
  - `prompt_summary()` формує компактну карту вже вивчених файлів (`Known files (unchanged): calc.py (add/subtract/divide), ...`) і поточного `ActiveIntent`, яка **завжди** входить у системний промпт незалежно від `compacted_summary`.

### Шар 2 — Гомеостаз `SoulEngine` (`sasori/core/soul.py`, Pure Core)
- **Дедуплікація та cap бажань:**
  - Перевикористання існуючого бажання тієї ж категорії при перемиканні або обмеження історії `desires` (`MAX_DESIRE_HISTORY = 12` неактивних записів).
  - `observe_outcome(..., novelty: bool = True)`: повторна дія без інформаційної новизни (`novelty=False`) збільшує `boredom` і знижує `curiosity`, не сатисфікуючи бажання.
- **Зворотний зв'язок для всіх кроків:** навіть відхилені `_tool_guard_node` спроби проходять через `observe_outcome(..., ok=False)`, щоб `frustration` адекватно реагував.

### Шар 3 — Єдине джерело правди в `LifeEngine` (`sasori/core/life.py`, Pure Core)
- `LifeEngine` — єдиний власник `energy`, `xp`, `jobs_completed`, `files_explored`, `stage`, `sleep_cycles`.
- `record_tick(action, ok, *, is_new_file=False, is_novel_read=True)`:
  - `read_file` дає `+8 XP` і `+1 files_explored` **тільки коли `is_novel_read=True`**.
  - `rest` при `energy >= 95` не дає зайвого приросту і не дублюється середовищем.
  - `submit_job` інкрементує `jobs_completed` один раз (лише в `LifeEngine`).
- **Реальна консолідація у сні:** при `sleep_consolidated` `LangGraphAgentRunner` / `LifeWorldEnv` записує структурований підсумок вивчених файлів, виконаних робіт і навичок у довгу пам'ять агента (`agent.memory_entries` / `memories_stored`).

### Шар 4 — Живе середовище `LifeWorldEnv` (`sasori/sandbox/life_world.py`)
- **Персистентність стану дошки робіт** (`world_state.json` у `life_dir`): `completed_job_ids`, `active_job`, `generated_contract_seq` переживають рестарт контейнера.
- **Прибрати подвійні мутації** `energy` у `_handle_rest()` та `jobs_completed` у `_handle_submit_job()` — усе веде `LifeEngine`.
- **Динамічні контракти (Tier 2+):** коли базові 4 роботи `JOB_BOARD` завершені, середовище автоматично генерує наступний реальний інженерний контракт із тестами (напр., `job_stats_vN`, `job_log_filter_vN`, `job_kv_store_vN`, `job_text_metrics_vN`, `job_scheduler_vN`) з унікальними артефактами та `pytest`-перевіркою.
- **Офлайн-планер без зациклення:** якщо всі дії вичерпані або `offline`, планер чергує корисні дії (контракти, створення/запуск папета, тести, пам'ять), ніколи не спамлячи однаковий `sense()`.

### Шар 5 — Когнітивний цикл і маршрутизація бюджету (`sasori/runtime/graph.py`)
- **Маршрутизація бюджету (`fast` / `slow`):**
  - За замовчуванням LLM-виклики рутинних тіків списуються у `fast` (поки є бюджет `fast`), а при вичерпанні `fast` або для складних кроків (новий `Intent`, `user_msg`, `frustration >= 0.4`) — у `slow`.
  - Поріг `can_spend(lane, 0.0005)` замість завищеного `0.01`, щоб використовувати бюджет до кінця без передчасного падіння.
- **Системна передача `WorldKnowledge` + `ActiveIntent` у `_plan_llm`:**
  - Автоматична синхронізація `ActiveIntent` із `SoulEngine.dominant_desire()` та `active_job`.
  - Автоматичне оновлення `WorldKnowledge` при `read_file`, `write_file`, `write_patch`, `list_files`.
  - Коректний виклик `SoulEngine.observe_outcome` при `blocked` у `_tool_guard_node` (щоб не було «сліпої» фрустрації).
  - Узагальнений детектор циклів у `_tool_guard_node` (1–4-крокові повтори як страховка безпеки).

---

## 3. План реалізації та верифікації

1. **Pure Core:**
   - Створити `sasori/core/world_model.py` (`FileKnowledge`, `ActiveIntent`, `WorldKnowledge`).
   - Оновити `sasori/core/soul.py` (гомеостаз бажань, cap/dedup, `novelty` в `observe_outcome`).
   - Оновити `sasori/core/life.py` (`is_novel_read`, єдиний облік `energy`/`jobs_completed`).
   - Підключити `world_model: WorldKnowledge` до `ProactiveAgent` (`sasori/core/proactive.py`).
2. **Living World (`sasori/sandbox/life_world.py`):**
   - Прибрати подвійні інкременти `energy` і `jobs_completed`.
   - Додати персистентність дошки робіт (`world_state.json`) і динамічну генерацію контрактів після перших 4-х.
   - Покращити `_offline_life_planner` для динамічних контрактів і уникнення зациклення `sense()`.
3. **Runtime (`sasori/runtime/graph.py` + `sasori/runtime/fastapi_app.py`):**
   - Інтегрувати `WorldKnowledge` + `ActiveIntent` у `_plan_llm` і `_sandbox_exec_node`.
   - Додати `fast`/`slow` маршрутизацію бюджету з реальним порогом.
   - Пропустити `blocked`-виходи `_tool_guard_node` через `SoulEngine.observe_outcome` і додати страховку від 2–4-крокових циклів.
   - Реалізувати реальну консолідацію пам'яті при `sleep_consolidated`.
4. **Тести та жива перевірка:**
   - Додати unit/integration тести в `sasori/tests/test_cognitive_architecture_v6.py`.
   - Перевірити `ruff check /work/sasori` та `pytest /work/sasori/tests -q` у `sasori-lab` (включно з `test_dependencies.py` — 0 зовнішніх імпортів у `core`).
   - Перезібрати та перезапустити `docker-sasori-brain-sandbox-1` і перевірити живу сесію.
