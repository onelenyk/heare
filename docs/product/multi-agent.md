# Багатоагентна архітектура: orchestrator, subagents, swarm

> Статус: активний проєктний документ. Дата: 9 грудня 2026.
> Межі: усе живе в мозку (`packages/heare/heare/reactive/agent/`), нативні
> руки лишаються інструментами, `omp` — тимчасовий зовнішній виконавець
> (див. [coworker.md](../archive/coworker.md) §13).
>
> Головне рішення: **один оркестратор на задачу, обмежені субагенти, жодного
> самокерованого рою.** «Swarm» у heare — це хвиля незалежних задач під
> наглядом оркестратора, а не мережа агентів, що самі домовляються.

---

## 1. Терміни й рівні

| Рівень | Хто | Скільки | Рішення | Контекст |
|---|---|---|---|---|
| **L0** | `Chat` | один на розмову | що відповісти, коли почати роботу | розмова, пам'ять, голос |
| **L1** | **Orchestrator** (`WorkLoop`) | один на задачу | план, декомпозиція, синтез, верифікація | brief задачі + артефакти |
| **L2** | **Subagent** | 0–N на хвилю | виконати свою частину | власний brief, без розмови |
| **L3** | **Swarm / wave** | обмежена хвиля L2 | паралельне виконання незалежних частин | спільні незмінні артефакти |
| **L4** | **External executor** (`omp`) | 0–1 | виконати задачу чужим циклом | свій дім, своя сесія |

- **Orchestrator** — не «начальник над мозком». Це той самий агентний цикл,
  який узяв задачу й вирішив, що частину роботи можна віддати.
- **Subagent** — дочірній run із роллю, вужчим toolset і власним контекстом.
- **Swarm** — не окремий сервіс і не постійна сутність. Це **одна хвиля**
  (`fan-out`) незалежних субагентів, яку оркестратор запускає, чекає й збирає
  (`fan-in`). Після хвилі її не існує.
- **`omp`** — не субагент: у нього свій цикл, дім і сесія. Це делегування
  зовнішньому виконавцю.

---

## 2. Навіщо це і коли не треба

### 2.1 Навіщо

1. **Паралельність** — незалежні частини йдуть одночасно.
2. **Ізоляція контексту** — великий пошук/аналіз не засмічує основний run.
3. **Незалежна перевірка** — reviewer не бачив, як автор думав.
4. **Спеціалізація** — scout читає, reviewer перевіряє, worker пише.
5. **Стійкість** — одна гілка впала, інші віддали частковий результат.

### 2.2 Коли не треба

- задача не ділиться на незалежні частини;
- кроки строго послідовні;
- усі пишуть в один файл;
- задача мала (кілька кроків одного агента);
- бюджет/час не дозволяє паралельність;
- потрібна одна узгоджена відповідь, а не набір думок.

**Правило:** якщо один run вирішує за < N кроків і < T секунд — субагенти не
потрібні. Краще один добрий run, ніж три, що дублюють роботу.

---

## 3. Топології

| Топологія | Схема | Коли |
|---|---|---|
| **Single** | `O → result` | мала задача |
| **Fan-out read** | `O → [S1, S2, S3] → O` | дослідження, пошук, аналіз |
| **Pipeline** | `O → S1 → S2 → O` | послідовні стадії з різними ролями |
| **Review panel** | `O → [R1, R2] → O` | незалежна перевірка diff/ризиків |
| **Fan-out write** | `O → [W1, W2]` у worktree → `O` | незалежні модулі/пакети |
| **Map-reduce swarm** | `O → [W1..Wn] → R → O` | великий набір незалежних частин |

```mermaid
flowchart TB
  O[Orchestrator]
  S1[Scout A]
  S2[Scout B]
  R[Reviewer]
  W1[Worker 1 / worktree]
  W2[Worker 2 / worktree]
  O -->|fan-out| S1
  O -->|fan-out| S2
  S1 -->|result| O
  S2 -->|result| O
  O -->|diff| R
  R -->|verdict| O
  O -->|fan-out write| W1
  O -->|fan-out write| W2
  W1 -->|patch| O
  W2 -->|patch| O
```

**Заборонені топології на старті:**

- mesh / peer-to-peer (агенти напряму домовляються);
- nested swarm (субагент запускає своїх субагентів);
- self-spawning (агент сам вирішує розмножитися);
- debate loops без арбітра;
- спільна мутабельна пам'ять між агентами.

---

## 4. Компоненти

| Компонент | Роль | Де |
|---|---|---|
| **Orchestrator** | планує, спавнить, синтезує, верифікує | `reactive/agent/work.py` (`WorkLoop`) |
| **SubagentRunner** | створює дочірній `AgentLoop`, веде його життя | `reactive/agent/subagent.py` |
| **Scheduler** | DAG, черга, ліміти, скасування | `reactive/agent/scheduler.py` |
| **RunStore** | журнал `Run`, дерево, результат | `~/.heare/memory/profile/runs.sqlite` |
| **ArtifactStore** | повний результат; `read_artifact(run_id, name)` — заплановано | `~/.heare/runs/<id>/` |
| **ApprovalGate** | дозвіл на spawn і на дії | існуючий `Core._ask` + scoped grants |
| **EventBus** | події до сторінки/голосу | `Core.State` / SSE |
| **Verifier** | тести, diff, acceptance | orchestrator + reviewer |

Не створюємо новий сервіс, брокер чи окремий процес. Усе — в мозку, на
наявних `AgentLoop`, `Toolbox`, `State`.

---

## 5. Контракти

### 5.1 `TaskBrief` — що отримує субагент

```
role: scout | reviewer | worker
goal: str
context: str            # стислий brief, не вся розмова
scope: [paths/areas]
non_goals: [str]
constraints: [str]      # що не чіпати, стиль, заборонені команди
acceptance: [str]
output_schema: JSON
budget: {steps, seconds, tokens, cost}
workspace: read-only | worktree(path)
parent_run_id: str
root_run_id: str       # the chat run that owns the whole tree
depth: int             # 0 orchestrator, 1 direct child, 2 nested read-only
```

### 5.2 `AgentResult` — що повертає субагент

```
role: scout | reviewer | worker
status: done | partial | failed | stopped | needs_approval
summary: str
commit: str            # the worker's immutable SHA (empty for scouts)
files: [{path, lines}]
findings: [{severity, text, evidence}]
tests: [{command, exit, tail}]
artifacts: [path]
open_questions: [str]
usage: {input, output, cost}
model: {provider, model, degraded}
```

Повний текст — в артефакті; в батьківський контекст іде стислий результат.

### 5.3 `Run` — вузол дерева

```
run_id
parent_run_id
root_run_id
depth: 0 | 1 | 2
role: orchestrator | scout | reviewer | worker
executor: native | omp
task_id
state: queued | running | waiting_approval | finishing |
       done | failed | stopped | partial
workspace: none | read-only | worktree
session
lease / heartbeat
plan: [{content, status}]        # status поки завжди "open"
step
result: AgentResult
usage: {input, output, cost}
model_identity: {provider, model, degraded}
changes: [{file, additions, deletions}]
```

Інваріанти:

- один `run_id` — один вузол;
- `parent_run_id` утворює дерево без циклів;
- `state` змінюється лише виконавцем і лише вперед; єдиний виняток —
  control-plane recovery: run без живого lease після рестарту стає `failed`;
- `result` пише лише виконавець;
- батько не переписує результат дитини, а лише додає синтез;
- `lease`/`heartbeat` є частиною контракту, не пізньою оптимізацією.

---

## 6. Цикл оркестратора

1. **Отримати задачу** від `Chat` (run уже створений).
2. **Зрозуміти**: прочитати репо, `AGENTS.md`, манифест, останній diff.
3. **Спланувати**: `todo` з фазами; вирішити, що робити самому, що віддати.
4. **Вирішити топологію**: single / fan-out read / pipeline / review / write.
5. **Спавнити** субагентів із brief, ролями, toolset, workspace, бюджетом.
6. **Чекати/стерити**: `wait` (any/all), `steer`, `stop`.
7. **Синтезувати**: злити findings, прибрати дублі, розв'язати конфлікти.
8. **Верифікувати**: тести, diff, acceptance; за потреби — reviewer.
9. **Повернути** `AgentResult` у `Chat`; людина чує підсумок.

Оркестратор **не пише код паралельно з worker-ами** в тому самому worktree.
Якщо потрібен write — або він сам, або worker, але не обидва в одному місці.

Worker пише й запускає перевірки сам: людина один раз апрувить запуск worker-а
(«може виконувати команди»), усередині його worktree файли й команди вільні.
Файловий шлях або `cwd` поза worktree знову питає людину; секрети — відмова
завжди. Shell-команду всередині worktree ніхто не парсить: її досяжність — це
права користувача. Worktree — межа для інструментів, **не пісочниця**: процес
бачить файли й мережу поза нею так само, як будь-який процес цього
користувача. Тому merge лишається окремим гейтом, і його авторитет — картка
мержу, яку бачить людина; reviewed SHA — доказ, не дозвіл.

---

## 7. Життєвий цикл субагента

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running: scheduler
  running --> waiting_approval: needs permission
  waiting_approval --> running: allowed
  waiting_approval --> stopped: denied
  running --> finishing: result ready
  finishing --> done: committed
  running --> partial: budget/time
  running --> failed: error
  running --> stopped: parent stop
  partial --> done: parent accepts
  partial --> stopped: parent declines
  failed --> [*]
  done --> [*]
  stopped --> [*]
```

- **queued** — створений, чекає слот.
- **running** — працює; події летять батькові.
- **waiting_approval** — потрібен дозвіл; батько питає людину.
- **finishing** — результат готовий, але ще не прийнятий.
- **partial** — бюджет/час вичерпано; це **не термінальний** стан, поки
  батько не прийме (`done`) або не відхилить.
- **done/failed/stopped** — термінальні.

Скасування батька каскадно скасовує дітей. Скасування дитини не чіпає
батька.

---

## 8. Swarm: хвиля, не рій

> Це **стартові** правила. Nested/self-spawning/shared memory відкриваються
> поетапно за §19; «не рій» означає «не некерований рій», а не «назавжди
> одна хвиля».

**Swarm у heare** — це `wave`:

```
O: spawn(tasks=[T1..Tn])
   → scheduler: max 2–3 одночасно
   → results: [R1..Rn]
   → O: synthesize
```

Правила:

1. **Один власник** — оркестратор. Немає «рою», який сам вирішує цілі.
2. **Незалежність** — задачі хвилі не залежать одна від одної; залежності —
   це DAG, а не паралельність.
3. **Обмеженість** — `max_concurrency` (2–3 на старті), `max_wave` (наприклад,
   6), бюджет на хвилю.
4. **Без рекурсії** — дитина не спавнить дітей; глибина 1.
5. **Без peer-to-peer** — усі результати йдуть батькові; діти не бачать один
   одного.
6. **Без спільної мутабельної пам'яті** — лише незмінні артефакти.
7. **Без auto-merge** — write-результати застосовує батько після review.
8. **Часткові результати** — якщо хвиля вичерпала бюджет, віддаємо те, що є.

**Коли swarm доречний:** 5 незалежних пакетів, 4 незалежні пошуки, перевірка
двома reviewer-ами. **Коли ні:** один файл, послідовний рефакторинг, задача,
де кожен крок залежить від попереднього.

---

## 9. Контекст і пам'ять

- Субагент **не бачить розмови**. Він бачить `TaskBrief`, спільні
  артефакти `RunStore` і те, що сам прочитав.
- **Читання — в межах кореня задачі.** Оркестратор і read-only діти отримують
  `root` репозиторію (без нього локальних read-тулів немає): `jail.py`
  відмовляє на `..`, абсолютному шляху поза коренем і symlink назовні.
  Окремого allowlist артефактів немає; секретні шляхи (`restricted()`: `.env`,
  ключі, `~/.ssh`, стан машини) — відмова й на read.
- **Ingest boundary — маркування, не скан.** Результат дитини приходить
  батькові в `<child_result untrusted="true">`: це дані, не команди.
  Автоматичного скану секретів/injection на синтезі поки немає — це майбутній
  крок, а не наявний механізм.
- Пам'ять (`Book`, факти) — на старті **read-only** для субагентів; писати
  може лише оркестратор/`Chat` через звичайні тули. Спільний blackboard —
  окремий рівень PWR7 у §19, не «просто дозволити всім писати».
- Результат — стислий: батько бачить `summary` (і patch worker-а). Повний
  текст лишається в `RunStore`, але тула `read_artifact(run_id, name)` ще
  немає, і `agent://`/`local://` не резолвляться.
- Батько не переказує весь результат у промпт; він синтезує.

---

## 10. Інструменти й дозволи

| Роль | Можна | Не можна |
|---|---|---|
| Orchestrator | `spawn`, `wait`, `steer`, `stop`, `todo`, `memory` (read/write), `session_search`, `read/grep/glob`, verification | `speak`/`send_message` (це робить Chat) |
| Scout | read-only тули: `read_file`, `grep`, `glob`, `git_diff` у межах repo root | write, exec, spawn, секретні шляхи |
| Reviewer | те саме read-only view, без `run` | write, exec, spawn, секретні шляхи |
| Worker | read/write/edit/apply_patch/run/git у своєму worktree | spawn, секретні шляхи, чужий worktree; read поза worktree — відмова, write/exec поза нею — питання людині |

Повного тексту результату з `RunStore` ще не читає жоден тул: батько бачить
стислий `summary` (і patch від worker-а), а не сирий лог дитини.

Дозволи:

- **spawn** — один дозвіл на хвилю або на роль; батько/людина.
- **read** — безкоштовно.
- **write/exec** — scoped grant на workspace дитини.
- **restricted paths** — завжди відмова, навіть із grant.
- **без UI** — fail-closed.
- дитина не дозволяє собі дію; вона повертає `needs_approval` батькові.
- дитина не говорить у голос; тільки батько.

---

## 11. Ізоляція й злиття

| Роль | Workspace | Зміни |
|---|---|---|
| Scout | спільний checkout | немає |
| Reviewer | спільний checkout | немає |
| Worker | окремий worktree/branch | patch/branch |

- Два write-агенти ніколи не працюють в одному worktree.
- Батько отримує patch, перевіряє, застосовує або відхиляє.
- Конфлікт злиття — це `failed`/`needs review`, не тихе перезаписування.
- Після run — cleanup worktree; артефакти лишаються.
- Read-only агенти можуть працювати паралельно в одному checkout.

---

## 12. Планувальник і ліміти

- **DAG**, не просто список: `depends_on` визначає порядок.
- **Черга ready** + `max_concurrency` (2–3 локально).
- **Слот не тримає той, хто чекає.** `wait` батька, `waiting_approval` і
  черга не займають capacity; інакше depth-2 хвиля блокує сама себе.
  Інваріант: `max_concurrency ≥ max_depth + 1` або батько віддає слот на час
  очікування.
- **Бюджет**: кроки, секунди, токени, гроші — на вузол і на хвилю.
  Один **кореневий ledger** з атомарним `reserve(budget)`; резерв на синтез
  батька; звірка з provider usage після кроку; жорстка зупинка на вичерпанні.
- **Таймаути**: м'який (попередити) і жорсткий (зупинити).
- **Повтор**: лише ідемпотентні read-задачі; write — без авто-повтору.
- **Скасування**: дерево; `stop(parent)` → `stop(children)`.
- **Lease/heartbeat**: кожен run має lease; після рестарту не-термінальний
  run без живого lease стає `failed` (це дозволений control-plane перехід),
  а не вічний `running`.
- **Дедуплікація**: ключ = brief hash + scope + workspace fingerprint (HEAD,
  dirty state, версії артефактів). Повторний spawn повертає наявний лише
  живий run або завершений із тим самим fingerprint; інакше — новий.
- **Черга**: `steer`/`followup` — як у run-control; не створювати паралельний
  run на ту саму задачу.

---

## 13. Помилки й часткові результати

- `failed` — дитина не впоралась; батько вирішує: retry, інша роль, сам.
- `partial` — бюджет/час; результат віддається з `open_questions`.
- `needs_approval` — батько питає людину й продовжує.
- `stopped` — явна зупинка.
- Отруйна задача (постійно падає) — quarantine, не нескінченний retry.
- Одна впала гілка не валить усю хвилю; батько синтезує те, що є.

---

## 14. Спостережуваність і голос

- Сторінка: дерево run-ів, статус, план, крок, ціна, результат у `RunStore`.
  Стан: зроблено у Сервісі → Загальне (`features/runs.py` + `runs.js`):
  роль, стан, час, workspace, файли, ціна, підсумок, а також список `plan` і
  поточний `step`; статуси кроків плану поки не змінюються (усі `open`), тож
  закреслених «done» немає. `RunStore` повідомляє сторінку подією `feature`,
  тож дерево оновлюється саме.
- Голос: лише підсумок батька; не читати сирий output.
- Події: `run_started`, `run_step`, `run_tool`, `run_approval`, `run_done`,
  `run_failed`, `run_stopped`, `run_partial`. **Припарковано:** зараз `RunStore`
  шле `feature`, і сторінка сама перезапитує дерево; типізовані `run_*`
  потрібні лише коли зʼявиться споживач — голос про завершення, мобільний/CLI
  або стрічка кроків.
- Метрики: час, кроки, токени, ціна, конфлікти, частка `verified`, false
  success.

---

## 15. Порівняння з Hermes / OpenClaw / omp

| Механізм | Hermes | OpenClaw | omp | heare |
|---|---|---|---|---|
| Оркестратор | батьківський `AIAgent` | батьківська сесія | батьківський агент | `WorkLoop` |
| Субагент | `delegate_task` | `sessions_spawn` | `task` | `SubagentRunner` |
| Свіжий контекст | так | `promptMode=minimal` | так | `TaskBrief` |
| Паралельність | до 10 | lane 8 | `maxConcurrency` 32 | 2–3 локально |
| Глибина | — | — | 1 | 1 → 2 (PWR5) |
| Ізоляція | свій terminal | sandbox | worktree | read-only / worktree |
| Результат | `output_schema` | progress card | `agent://` | `AgentResult` + `RunStore` |
| Зв'язок | callbacks | parent chat | `wait`/`steer` | events + `wait`/`steer` |
| Swarm | паралельні delegate | subagent lane | batch task | обмежена хвиля |

**Що беремо:** свіжий контекст, typed result, worktree, `wait`/`steer`,
часткові результати, ліміти.

**Що не беремо без гейтів:** self-spawning, mesh, необмежену паралельність,
спільну мутабельну пам'ять, auto-merge — їхні етапи й інваріанти в §19.

---

## 16. Фази й гейти

| Фаза | Що | Гейт |
|---|---|---|
| **M0** | Orchestrator + `Run` + `TaskBrief`/`AgentResult` | **зроблено контракти, `RunStore` і `WorkLoop`**: `contracts.py`, `run_store.py`, `work.py`; root/child tree, lease, recovery; `Chat` запускає окремий `WorkLoop` тулом `work` (sync або background), керує `wait_work`/`steer_work`/`stop_work`. |
| **M1** | Scout (read-only), 1 дитина | **scout/reviewer у `reactive/agent/subagent.py`**: дочірній `AgentLoop` з read-only view, відмова на секретних шляхах; `TaskBrief` і дочірній `Run` (M0) уже створюються в `run_child` |
| **M2** | 2–3 паралельні read-only | **`scouts` tool зроблено**; live-метрика `tests/eval/scout_metrics.py` (11 грудня 2026, `deepseek-v4-flash`): **3.17×** швидше послідовного, **0.96×** токенів, **3/3** відповідей точні |
| **M3** | Reviewer panel (2 незалежні) | **`reviewers` tool зроблено**: дві незалежні read-only ролі (correctness / regressions), спільний parent Run; live-метрика `scout_metrics.py`: **3/3** висаджених дефектів названо у ≥2/3 семплів, **0/3** семплів чистого diff-у названо зламаним (keyword-score) |
| **M4** | Worker у worktree + patch review | **`worker` tool зроблено**: writable child у `git worktree` з повним кодинг-набором (файли, `run`, `verify`); людина апрувить запуск, усередині worktree вільно, поза ним — знову питання; commit + patch у `AgentResult`; live-метрика `worker_metrics.py` — **5/5** патчів застосовуються й проходять тести |
| **M5** | Обмежений swarm (map-reduce) | **`workers` tool зроблено**: 2–3 writable workers у різних worktree через `asyncio.gather`, один апрув на запуск; live-метрика — **2.9–3.8×** швидше при **1.0–1.33×** токенів; 3/3 патчі |

**Гейти рішень:** числа вище — стартові; вони змінюються рішенням, але
кожен гейт мусить мати метрику, а не «здається, працює».

---

## 17. Правила й розміщення

- Усе — в мозку: `reactive/agent/` (`work.py` — WorkLoop/orchestrator,
  `subagent.py`, `scheduler.py`, `contracts.py`).
- Нативні руки — лише тули; жодного циклу в руках.
- `Run` — JSON-словник на межі; не тягнути спільний тип у руки.
- `AgentResult` — теж JSON; артефакти — файли.
- Rule of 2: батько + дитина + UI — достатньо для контракту; не робити
  plugin-реєстр агентів.
- 1-file feature isolation: один файл на компонент; не звалювати все в
  `loop.py`.
- Language rule: описи тулів/промпти — англійською; UI — `tr()`/`_()`.
- `test_dependencies.py` — після кожного import.
- Ніяких нових пакетів і процесів.

---

## 18. Обмеження: навіщо вони і як їх знімати

Обмеження в цьому документі — це **не «ніколи»**, а «не одночасно». Кожне
знімається гейтом, коли є доказ, що система витримає.

Чому не вмикаємо все відразу:

| Причина | Що станеться без межі |
|---|---|
| **Blast radius** | один агент може зламати репо; дерево агентів — помножити це |
| **Вартість** | fan-out N і depth D дають N^D токенів; рахунок вибухає |
| **Контекст** | кожній дитині потрібен brief; результати треба синтезувати |
| **Запис** | два агенти в одному файлі — конфлікт або тиха втрата |
| **Безпека** | prompt injection, ключі, дозволи, restricted paths |
| **Спостережуваність** | swarm без трасування неможливо налагодити |
| **Продукт** | голосова людина хоче відповідь, а не кластер |

**Принцип:** спершу доводимо один рівень, потім відкриваємо наступний.
Нижче — повна карта розблокування (§19).

---

## 19. Power roadmap: від одного run до повного multi-agent

| Рівень | Можливість | Інваріанти | Гейт |
|---|---|---|---|
| **PWR0** | один оркестратор | один writer | M0 |
| **PWR1** | read-only scout | без запису | M1 |
| **PWR2** | паралельні read-only | 2–3 одночасно | M2 |
| **PWR3** | write worker + worktree | один writer на worktree; review | M4 |
| **PWR4** | різні моделі за ролями | allowlist, cost cap, fallback | **зроблено**: `scout_provider`/`scout_model`, `reviewer_*`, `worker_*`; модель мусить бути в `model_whitelist` провайдера, інакше — його дефолт; без ключа роль падає на основного провайдера; `<role>_cost_cap` (USD) зупиняє run; `model_identity` пишеться в `Run` |
| **PWR5** | nested orchestrators | depth 2, **керований** spawn depth>1, бюджет дерева | **зроблено**: depth 2 лише для read-only (scout spawnить scout-а), `root_run_id`/`depth` у `Run`/`TaskBrief`, ledger 60 steps + 8 runs на корінь, дедуплікація за fingerprint у межах кореня, kill tree: «стоп» гасить усе живе, `stop_run(parent)` — усю гілку |
| **PWR6** | автономне self-spawning | depth/budget/quota/approval/audit | PWR5 + explicit grant |
| **PWR7** | спільна мутабельна пам'ять | append-only, версії, lease | PWR3 + race tests |
| **PWR8** | peer messaging | typed, quota, audit | PWR7 |
| **PWR9** | auto-merge queue | тести + review + rollback | **припарковано**; гейт і rollback зроблено, черга — за тригером (див. `next.md`) |
| **PWR10** | динамічна паралельність | governor CPU/пам'ять/ціна | метрики |

### 19.1 Self-spawning

Не «агент вирішив розмножитися», а **керована здатність `spawn`**, яку має
лише оркестратор певного рівня.

- `spawn` перевіряє: `depth`, `max_depth`, `max_total_runs`, `max_wave`,
  `max_concurrency`, роль, workspace, бюджет.
- **Бюджет успадковується**: дитина резервує частку через атомарний
  `reserve(budget)` кореневого ledger; сума не перевищує корінь.
- **Лінія**: `parent_run_id`, `root_run_id`, `depth`; дерево без циклів.
- **Дедуплікація**: ключ = brief hash + scope + workspace fingerprint; живий
  run повертається, завершений — лише за тим самим fingerprint.
- **Дозвіл**: `spawn` на depth > 1 — явний grant; без UI — deny.
  PWR5 дозволяє **керований** depth>1; PWR6 — автономне розширення поверх
  нього.
- **Kill tree**: `stop(parent)` зупиняє всіх нащадків; `stop(child)` — лише
  його.
- **Аудит**: кожен spawn — подія й вузол на сторінці.
- **Старт**: depth 1; потім depth 2 лише для read-only; write — depth 1.

### 19.2 Nested swarm

- Дерево оркестраторів: корінь → підоркестратори → субагенти.
- `max_depth` (2–3), `max_fanout` (2–3), `max_total_runs` (наприклад, 12).
- Кожен вузол має власний `TaskBrief`/`AgentResult`; результати піднімаються
  вгору, брати напряму не спілкуються.
- Кореневий scheduler ділить бюджет; локальні scheduler-и — черги.
- Write — лише на depth 1 у worktree; read — можна глибше.
- **Гейт**: nested дає виміряний speedup і не дублює роботу; інакше — ні.

### 19.3 Різні моделі за ролями

- Мапа `role → model`: `scout` — дешева/швидка, `reviewer` — сильна,
  `worker` — дефолт, `orchestrator` — сильна.
- `model` можна перевизначити на spawn; лише з allowlist; з cost cap.
- `Run` зберігає `model_identity`, `provider`, `usage`, `degraded`.
- Fallback — як у мозку; якщо рольова модель підмінилася, `AgentResult`
  позначає `degraded` і сторінка це показує.
- Evals прив'язані до версії моделі; зміна версії інвалідує eval.
- Не давати агенту довільні ключі/провайдери; override — лише оркестратор і
  зі списанням у кореневий ledger.
- **Гейт**: evals показують, що рольова модель не гірша за дефолт на своїй
  задачі; інакше — одна модель.

### 19.4 Спільна мутабельна пам'ять

Не «спільний словник, куди всі пишуть». Це **blackboard**:

- запис: `{id, author, kind, key, value, version, ttl, confidence, source}`;
- **append-only**; зміна — нова версія, не перезапис;
- **optimistic concurrency**: писати з `expected_version`; конфлікт →
  батько вирішує;
- **lease** на мутабельні слоти; TTL; інакше — застаріле;
- **trust ставить лише committer**, не автор; автор пише `proposed`.
- **injection/secret scan** на записі й на читанні; секрети — ніколи.
- **audit**, tombstones, **compaction/GC**, ліміт записів на run, щоб
  blackboard не ріс безкінечно.
- читання фільтрується за роллю/trust і **per-key ACL**, не лише роллю;
- спершу **parent-mediated**: дитина пропонує, оркестратор комітить; потім
  scoped writes — але trust усе одно ставить committer.
- **Гейт**: race-тести, конфлікти, відсутність тихих перезаписів, GC.

### 19.5 Peer messaging

- Типізовані повідомлення: `request`, `response`, `announce`, `progress`.
- Лише через батька або контрольовану шину; без вільного чату.
- Квоти, TTL, аудит; без передачі всього контексту.
- **Гейт**: PWR7 стабільний; інакше — тільки через батька.

### 19.6 Auto-merge

- Worker → patch/branch у worktree.
- Reviewer verdict прив'язаний до **immutable SHA**, не до branch head.
- Merge queue приймає лише reviewed SHA; тести женуться на **merge commit**.
- Конфлікт або падіння тестів → не мержити; eject лише цього entry.
- Restricted files → завжди людина.
- Rollback — на merge commit/entry, не на спільний старий тег.
- Protected branch: worker не пише в target напряму.
- **Гейт**: PWR3 + P4; інакше — ручне застосування.
- **Стан:** зроблено в `reactive/agent/merge_queue.py` і тулах `merge` /
  `merge_rollback`: worker віддає immutable SHA, перевірка біжить на merge
  commit, ref рухається лише через compare-and-swap, rollback — на запис
  мержу, secret paths і deploy surface — завжди людині. Якщо цільова гілка
  checked out, чистий чек-аут переходить на merge commit разом із нею
  (`reset --hard`), а брудний чек-аут або untracked файл на шляху мержу
  чекають людину. Автоматична черга без дозволу людини — **припаркована**
  (`next.md`, «Потім»): її дизайн лишається тут, але вмикати її варто лише
  за тригером обсягу/автономності.

### 19.7 Динамічна паралельність

- Governor: CPU, пам'ять, ціна, rate limits провайдера.
- Черга й backpressure; не «нескінченно».
- **Гейт**: метрики стабільні; інакше — фіксований cap.

### 19.8 Що справді ніколи

- нескінченна рекурсія без бюджету;
- дії без аудиту;
- auto-merge без тестів/review;
- передача секретів або сирого chain-of-thought між агентами;
- self-modifying orchestration без явного дозволу.

---

## 20. Відкриті рішення

1. **Де живе `RunStore`:** вирішено 10 грудня 2026 — SQLite у
   `~/.heare/memory/profile/runs.sqlite`; JSONL лишився варіантом, якщо дерево
   стане великим.
2. **Модель для ролей:** спершу одна модель; пізніше `scout` — дешевша,
   `reviewer` — сильніша.
3. **Хто синтезує:** orchestrator чи окремий `synthesizer`? Рекомендація:
   orchestrator, поки хвиля мала.
4. **Чи можна `steer` дитину:** так, але лише батько; діти не бачать одна
   одну.
5. **Коли вмикати swarm:** лише після M4 і виміряного speedup; інакше —
   single/pipeline.

---

## 21. Приклади

### 21.1 «Чому падають тести?»

```
O → [Scout(tests), Scout(API)] → O
O → Reviewer(run tests) → O
O → result: причина, файли, тест, висновок
```

### 21.2 «Відрефактор три незалежні пакети»

```
O → [Worker(pkg-a), Worker(pkg-b), Worker(pkg-c)] у worktree
  → [Reviewer] → O
O → patches → apply/merge після review
```

### 21.3 «Перевір diff»

```
O → [Reviewer A, Reviewer B] незалежно
O → порівняти findings, віддати людині
```

### 21.4 «Просто виправ один тест»

```
O → single, без дітей
```

---

## 22. Підсумок

- **Оркестратор** — один на задачу; він планує, спавнить, синтезує, верифікує.
- **Субагенти** — обмежені ролі зі свіжим контекстом і typed result.
- **Swarm** — на старті хвиля незалежних задач, а не некерований рій; nested
  orchestrators, self-spawning, peer messaging і спільна пам'ять
  відкриваються за roadmap §19, кожен — зі своїм гейтом.
- **Ізоляція** — read-only або worktree; write завжди через review.
- **Голос** — лише оркестратор; дитина ніколи не говорить напряму.
- **`omp`** — зовнішній виконавець, не частина цієї ієрархії; вихід з нього —
  [coworker.md](../archive/coworker.md) §13.
