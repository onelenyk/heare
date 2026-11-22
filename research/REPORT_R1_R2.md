# Звіт досліджень: Step 0 — Ізольований Docker-стенд + Spikes R1 & R2

*Дата: 22 листопада 2026 · Гілка: `v2/sasori`*

---

## 1. Ізольований контейнер (`sasori-lab`)

* **Образ:** `sasori-lab:dev` (`research/Dockerfile` на базі `python:3.12-slim`, `aarch64`)
* **Встановлені інструменти всередині образу:** `Python 3.12.16`, `uv`, `bun`, `nodejs`/`npm`, `git`, `ripgrep`, `sqlite3`, `@oh-my-pi/pi-coding-agent` (`omp/19.1.0`)
* **Користувач та ізоляція:** non-root `sasori`, робоча тека `/work`; примонтовано лише `research:/work/research` та read-only фікстуру `/work/fixtures/review_cases.jsonl`. Хостові `~/.omp` та `~/.heare` не монтуються.
* **Статус контейнера:** `sasori-lab` запущено та перевірено (`whoami -> sasori`, `omp --version -> omp/19.1.0`).

---

## 2. Spike R1 — Перевірка `omp --mode rpc` та ізоляції (`research/spike_r1_omp_rpc.py`)

### Спостережені факти
* **Обов'язкові параметри старту:** без `--model` та `--api-key` (або провайдер-ключа в env/`models.yml`) `omp --mode rpc` одразу завершується з `rc=1` і повідомленням про відсутність дефолтної моделі. Із флагами `--model openai/gpt-4o-mini --api-key dummy-spike-key` процес стартує без мережевого запиту до провайдера.
* **Холодний старт до `ready`:** **`806.0 мс`**.
* **Формат `ready`-фрейму:**
  ```json
  {
    "type": "ready",
    "protocolVersion": 1,
    "supportedProtocolVersions": [1, 2],
    "maxFrameBytes": 1048576,
    "maxReassembledFrameBytes": 67108864,
    "supportsBashExcludeFromContext": true
  }
  ```
* **Перевірені RPC-команди (таймаути < 100 мс):**
  * `get_state` (`99.0 мс`) → повертає 26 ключів (`model`, `thinkingLevels`, `isStreaming`, `isSettled`, `sessionFile`, `sessionId`, `systemPrompt`, `dumpTools`, `contextUsage`, `goal` тощо). Базовий контекст `gpt-4o-mini` при старті вже займає `6656` токенів (`5.2%` від `128000`).
  * `get_available_thinking_levels` (`8.0 мс`) → `{"levels": ["off"]}` (для non-reasoning моделі `gpt-4o-mini`; на CLI `--thinking` підтримує `off|minimal|low|medium|high|xhigh|max|auto`).
  * `set_thinking_level` (`8.3 мс`) → `success: true`.
  * `set_host_tools` (`46.7 мс`) → `success: true`, реєструє зовнішній тул (`["core_memory_search"]`) і шле інформаційний `notice`-фрейм.
* **Ізоляція та завершення:**
  * Усі артефакти профілю записались виключно в `/home/sasori/.omp/profiles/sasori-test/...` (без забруднення глобального `config.yml`).
  * `STDERR_BYTES: 0`.
  * Завершення через `os.killpg(..., SIGTERM)` дало `rc=143` і **0 сиротілих процесів** (`ORPHAN_PROCESSES: 0`).
  * Важлива дрібниця коду: якщо `omp` помирає достроково, `os.getpgid(proc.pid)` кидає `ProcessLookupError`, якщо не перевірити `proc.returncode is None`.

---

## 3. Spike R2 — Бенчмарк пам'яті (`research/spike_r2_memory.py`)

Прогін виконано всередині `sasori-lab` на **226 епізодах** (21 реальний кейс з `tests/heare/evals/review_cases.jsonl` + стрес-тести суперечностей, код-світчингу UA↔EN, каскадного забування та 200 фонових нотаток).

### Спостережені цифри

| Метрика | Наївна лінійна формула (`cos + rec + aff`) | Гібрид (`SQLite WAL + FTS5 + Temporal Facts`) |
| :--- | :---: | :---: |
| **Temporal Override** (суперечності, напр. `Fly.io → Coolify`, `Полтава → Чернівці`) | **0 / 2** | **2 / 2** (`Coolify`, `Чернівці`) |
| **Ukrainian Recall (top-3)** | **5 / 5** | **5 / 5** |
| **UA ↔ EN Code-Switching (top-3)** | **1 / 3** | **1 / 3** |
| **Forget Cascade (`source_ids`)** | — | **`true`** (видаляє епізод і похідний факт) |
| **Prompt Injection Isolation** | — | **`true`** (2/2 ін'єкції відсічено до індексу) |
| **Латентність p50 / p95** | `2.563 мс` / `2.736 мс` | **`0.048 мс` / `0.073 мс`** |
| **Пікове споживання RAM (`tracemalloc`)** | — | **`1095.4 KiB`** (~1.07 MiB разом) |

### Висновки щодо пам'яті для M0
1. **Наївна сума `similarity + recency + emotion_weight` небезпечна**: емоційний вчорашній епізод (`Fly.io`, `emotion_weight=0.9`) переміг спокійне сьогоднішнє скасування (`Coolify`, `emotion_weight=0.2`). Для істини обов'язкові структуровані **Temporal Facts (`valid_from` / `valid_to` / `supersedes` + `fact_sources`)**.
2. **`SQLite WAL + FTS5 + Temporal Facts`** дає миттєвий пошук (**0.073 мс p95**), точне каскадне забуття (`forget_cascade`) і мінімальну пам'ять (~1 MiB).
3. **Чесна прогалина FTS5 — міжмовний пошук UA ↔ EN (`1/3`)**: запит *"deploy pull request to staging"* не знаходить *"Задеплой PR у стейджинг"* без семантичних/білінгвальних містків. Рішення для M0: стартувати на `SQLite WAL + FTS5 + Temporal Facts` із білінгвальними ключовими словами/синонімами під час фонової консолідації, а мультимовні ембединги в окремому воркері додати лише тоді, коли реальні логи Пісочниці покажуть, що FTS5 + перекладні теги промахуються.

---

## 3.5. Живий OpenRouter roundtrip (`research/spike_r1_live_openrouter.py`)

* **Модель:** `openrouter/google/gemini-2.5-flash-lite` (під лімітом `--max-cost 0.05`, із `"loadMode": "essential"` для `core_memory_search`).
* **Латентність:** старт до `ready` — **`786.1 мс`**; повний живий цикл (`prompt` → виклик `host_tool_call` → відповідь `host_tool_result` → фінальна відповідь моделі `"Coolify"`) — **`3941.4 мс`**.
* **Спостережені типи фреймів:** `ready`, `response`, `agent_start`, `turn_start`, `message_start`, `message_update`, `tool_execution_start`, `host_tool_call`, `tool_execution_end`, `message_end`, `turn_end`, `agent_end`, `advisor_cost_changed`, `available_commands_update`.
* **Формат `host_tool_call` / `host_tool_result`:** запит містить `id`, `toolCallId`, `toolName`, `arguments`; відповідь від Python має формат `{"type": "host_tool_result", "id": req["id"], "result": {"content": [{"type": "text", "text": "..."}]}}`.
* **Завершення:** `SIGTERM` на групу процесів, **`0` сиротілих процесів**.

---

## 4. Наступний крок (M0 усередині `sasori-lab`)

Готові переходити до **M0 (Ядро + Headless Пісочниця + `OmpMotor`)** у цьому ж контейнері:
1. Загорнути перевірений транспорт `OmpMotor` (`limit=16 MiB`, `stderr` у файл, окремі процеси `Action`/`Builder`, кожен `host_tool_call` у власному `asyncio.Task`, `os.killpg` teardown).
2. Побудувати компактний Core на `SQLite WAL + FTS5 + Temporal Facts`, детерміновану увагу (за інваріантами `attention.py`), `$`-квоти (`--max-cost`) та стрімінговий вивід без блокуючого JSON.
3. Запустити першу автоматичну Пісочницю з прихованими acceptance-тестами й перевіркою на `review_cases.jsonl`.
