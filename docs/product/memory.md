# Памʼять і активність: зони й пакети

*Карта відповідальності для памʼяті, зон даних і проактивності. Кожна нова фіча спершу отримує зону, потім код; канонічні межі 14 пакетів — у [../architecture.md](../architecture.md), когнітивний шар v2 — у [brain-v2.md](brain-v2.md).*

## Принцип

`Core` (`heare-core/heare/core/`) — це **мова розмови**, а не місце для памʼяті, здібностей чи політики. Усе, що можна винести з ядра, виноситься; у `Core` лишається тільки те, без чого розмова перестає бути розмовою.

Пʼять запитань перед кожною фічею:

1. **Чи це змінює саму розмову?** — `heare.core`.
2. **Що модель бачить на ході?** — `heare-brain/heare/reactive/agent/prompt/`.
3. **Що запамʼятовується?** — `heare-memory/heare/memory/`.
4. **Коли говорити або діяти?** — `heare-brain/heare/proactive/`.
5. **Що модель може викликати?** — `heare-brain/heare/reactive/tools/`.

Якщо відповідь перетинає три зони — спершу протокол, потім реалізація.

## Зони

| Пакет / модуль | Володіє | Не повинен |
|---|---|---|
| `heare-core/heare/core/` | `Message`, `Port`, `Output`, `Executor`, `Memory`, `Tools`, `Surface`, `Desk`; ходи, черги, перебивання, тиша, доставка, `State` | імпортувати будь-що, крім stdlib і себе |
| `heare-core/heare/` (листки й середовище частин) | `config`, `laws`, `keys`, `part`, `lifeline`, `pairing`, `logs`, `layout`, `hand`, `wire`, `tokens`, `words` | знати про конкретні частини |
| `heare-hub/heare/api/` | двері, реєстр частин, сторінка, стрічка/канвас, `/api/mind`, `/api/backup` | вирішувати розмову |
| `heare-memory/heare/memory/` | `Book`, `Profile`, `Journal`, `SQLiteFacts`, FTS5-пошук, `importing`, `review`, `heare-memory` CLI | вирішувати, коли говорити |
| `heare-brain/heare/reactive/agent/` | LangGraph-рушій (`Chat`, `graph_nodes.py`, `graph_state.py`), `llm.py`, `judge.py`, `ttsr.py` | імпортувати `proactive`, `tools`, `memory`, `prompt`, `api` |
| `heare-brain/heare/reactive/agent/prompt/` | персона, `voice_rules.txt`, блок «My body» | тримати стан, памʼять чи мережу |
| `heare-brain/heare/reactive/agent/language/` | правила мови й обіцянок (`uk.py`, `en.py`) | тримати стан, мережу |
| `heare-brain/heare/reactive/tools/` | `Toolbox`, `Router`, схеми й обробники (`memory`, `session_search`, `skills`, `schedule_wakeup`, `web`, `delegate`), порти (`ports.py`) | імпортувати `proactive`, `memory`, `api`, `model` напряму |
| `heare-brain/heare/proactive/` | `Attention`, двофазний `Engine`, `MergeGate`, `Critic`, `Intent`, `Intents`, тихі години й бюджет | імпортувати модель чи HTTP-двері напряму |
| `heare-brain/heare/sleep.py` | фонова консолідація (`consolidate_once`), щоденний огляд (`review_once`) і рефлексія (`reflect_once`) | ламати синхронний хід розмови |
| `heare-brain/heare/brain.py` | збирання всіх шарів; провайдери (`providers.py`); проксі для UI (`mind.py`) | тримати бізнес-логіку окремої фічі |
| `heare-voice`, `heare-native-hands`, `heare-eyes`, `heare-sources`, `heare-chat`, `heare-gateway`, `heare-keeper`, `heare-sim` | тіла, шлюзи, наглядач й агенти | імпортувати одне одного |

Правило імпорту незмінне: **частина бачить `heare.core` (і листки `LEAVES`), але дві частини ніколи не імпортують одна одну.** Модуль `reactive/tools/` тому й працює через порти в `ports.py` (`Reminders`, `Plans`, `Bodies`), а не прямими імпортами `proactive/` чи `api/`.

## Де що лежить

| Фіча | Зона | Стан |
|---|---|---|
| Профіль власника (`user`, `threads`, `goals`) | `memory/profile.py`, `~/.heare/memory/profile/*.md` | є |
| Закони й персона в промпті | `reactive/agent/prompt/persona.py` | є |
| Журнал подій, `hydrate`, `forget` | `memory/journal.py`, `memory/book.py`, `core/conversation.py` (`Core.hydrate`) | є |
| Єдиний write-path розмови | `memory/book.py` (`Book.keep`) + SQLite (`heare.db`) | є |
| Пошук по сесіях і контексту | `reactive/tools/session_search.py`, `memory/book.py` (`look_up`), FTS5 (`messages_fts`, `facts_fts`) | є |
| Локальні процедурні скіли | `reactive/tools/skills.py`, `~/.heare/memory/skills/` | є (ізольовані від `heare-bodies`) |
| Бюджет ходу, компакція, сегменти графа | `reactive/agent/graph_state.py` (`compact_messages`), `graph_nodes.py` (`AsyncSqliteSaver`) | є |
| Нативна памʼять як інструмент моделі | `reactive/tools/memory.py` (`user`/`threads`/`goals`/`facts`, threat scan) | є |
| Пробудження й нагадування | `reactive/tools/reminders.py` (`schedule_wakeup`), `proactive/` (`Intents`) | є (`at` в ISO або `in_seconds`) |
| Порти здібностей | `reactive/tools/ports.py` (`Reminders`, `Plans`, `Bodies`) | є |
| Типізовані факти з провенансом | `memory/facts.py` (`facts`, `fact_sources`, `facts_fts`), `memory/book.py` | є |
| CLI памʼяті й фактів | `memory/cli.py` (`heare-memory`) | є |
| Автономне запамʼятовування | `memory/review.py` (`notice`), `heare-brain/heare/sleep.py` | є: що 5 хв модель читає нові `heard` і пише факти одразу `confirmed` |
| Щоденний AI-огляд і рефлексія | `memory/review.py`, `heare-brain/heare/sleep.py` | є: о 04:00 локально (`review_hour`), доганяє до 7 днів; опісля `reflect_once` |
| Імпорт нотаток із зовнішніх інструментів | `memory/importing.py`, `memory/sources/` | є: ручний запуск власником, факти потрапляють як `pending` |
| UI памʼяті: факти, нагадування, профіль, журнал, пошук, забуття | `heare-hub/heare/api/page.html`, `heare-brain/heare/mind.py` | є: `/api/mind*`, шухляда «Памʼять» |
| Проактивність і бюджет переривань | `heare-brain/heare/proactive/` | є: `Attention`, `Engine`, `MergeGate`, `Critic` |
| Оцінка ризику дій рук | `reactive/agent/judge.py`, `core/state.py`, `core/conversation.py` | є: правила ризику й картка дозволу |
| Контракт рук (`/api/executor/*`) | `heare-core/heare/hand.py`, `heare-reach/` | є: `claim`/`step`/`permit`/`ask`/`result`/`show` |

Експорту всієї памʼяті в один текстовий файл немає: `Journal.export` є в коді, але публічного маршруту чи команди немає — натомість є цілісна zip-копія та відновлення (`heare-brain backup|restore` і шухляда «Памʼять»).

## Дані на диску та межа приватності

Усі локальні дані живуть у `~/.heare/` і впорядковані через `heare-core/heare/layout.py` (`settle()` на старті кожного процесу; права `0700` на приватні розділи):

| Розділ | Що там | У бекапі |
|---|---|---|
| `memory/` | `heare.db` (таблиці розмов `transcripts`, `conversations`, `turns`, `displays`, `actions`, `usage_events`, `user_profile`; таблиці фактів `facts`, `fact_sources`, `facts_fts` та індекс `messages_fts`), `journal/`, `profile/` (`user.md`, `threads.md`, `goals.md`, `consolidate.json`, `review.json`), `skills/`, `heard/`, `reminders.json`, `screens/`, `sessions/pins.json`, `graph_checkpoints.sqlite` | так (`heard/` — перемикачем `--no-sound`) |
| `settings/` | `config.toml`, `identity.json`, `sources.json` | так |
| `machine/` | `api_token`, `machine_token`, `machine_name`, `part_tokens.json`, `pair_codes.json`, `parts.json`, `parts/`, `agent-session.json`, `keys.json` (Linux) | ні: локальна привʼязка цього хоста |
| `backups/` | zip-копії (`heare-YYYYMMDD-HHMMSS.zip`), `restore-pending/`, `before-restore-<час>/` | — |
| `cache/`, `logs/`, `releases/` | кеш, журнали процесів, релізи `make live` | ні |
| `old/` | артефакти попередніх міграцій і відкладені файли при `settle()` | ні |

Ключі моделей і токенів на macOS зберігаються в системному Keychain і в бекап не потрапляють (на новій машині вводяться заново).

**Резервне копіювання і відновлення** (`heare-hub/heare/api/backup.py`, вкладка «Копії» в шухляді «Памʼять», CLI `heare-brain backup` / `heare-brain restore <file>`):

- Один zip містить `memory/`, `settings/` та `manifest.json` (формат, версія, лічильники, SHA-256 кожного файлу).
- База даних копіюється через `sqlite3.backup`, тому знімок цілісний навіть під час активних записів мозку (паралельні зʼєднання дотримуються політики `busy_timeout` і `retry_busy` у `memory/db.py`).
- Відновлення двокрокове: `stage` перевіряє архів і розпаковує його в `backups/restore-pending/`, після чого мозок завершує роботу; при наступному старті `apply` переносить поточні дані в `backups/before-restore-<час>/` і ставить копію на місце до відкриття БД. `machine/` при цьому не зачіпається.
- **Забуття не переписує старі копії:** бекап — це знімок на момент створення, тому відновлення старого архіву повертає й забуті пізніше рядки. Після «Забути» варто створити нову копію або прибрати застарілі.
- **Копія поза машиною:** `backup_external_dir` у `~/.heare/settings/config.toml` називає теку — змонтований диск, мережеву теку, теку іншої машини. Після кожної копії (`heare-brain backup`, кнопка «Зробити копію», копія перед оновленням) туди кладеться той самий zip; він звіряється з локальним за SHA-256 і розміром. Локальний архів у `~/.heare/backups` лишається джерелом відновлення, а тека зовні мусить існувати — друкарська помилка не створює її й не пише всередину `~/.heare`.
- **Відновлення з копії поза машиною:** `heare-brain restore /mnt/backup/heare/heare-YYYYMMDD-HHMMSS.zip` — `check`/`stage` перевіряють архів так само, звідки б він не прийшов.
- **Зовнішня копія — best-effort:** якщо тека зникла, диск переповнений або мережа обірвалась, локальний архів лишається, CLI каже про помилку копії, а відповідь API містить `external_error`; оновлення не скасовується.

## Куди додавати нову фічу

- **Змінює хід розмови** (перебивання, тиша, доставка, новий вид повідомлення) — `heare-core`. Розмір `heare.core` жорстко обмежено тестом у CI ([`test_dependencies.py`](../../tests/heare/test_dependencies.py)); спершу треба довести, що це мова розмови, а не політика — інакше інʼєкція з `heare-brain`.
- **Змінює те, що модель бачить** — `reactive/agent/prompt/` або `reactive/agent/graph_state.py` (`compact_messages`, поділ на статичний префікс і динамічний хвіст `[state]`).
- **Зберігає або витягує знання** — `heare-memory/heare/memory/` або `reactive/tools/memory.py` / `session_search.py`.
- **Вирішує, коли і як доставляти** — `heare-brain/heare/proactive/`.
- **Додає здібність моделі** — `reactive/tools/`: схема, обробник, за потреби порт у `ports.py`, тест. Жодних прямих імпортів `proactive`/`memory`/`api`.
- **Додає тіло або канал** — окремий пакет (`heare-voice`, `heare-native-hands`, `heare-eyes`, `heare-sources`, `heare-chat`, `heare-gateway`, `heare-keeper`); звʼязок із мозком виключно через двері `heare-hub`.

Якщо фіча перетинає зони — спершу контракт у `core/forms.py` або в `reactive/tools/ports.py`, потім реалізація.

## Контракт фактів і SQLite

`Fact` (`memory/contracts.py`) — одне твердження з провенансом: `subject`, `predicate`, `value`, `text`, `source`, `trust`, `status`, `confidence`, `valid_from`, `valid_to`, `source_ids`, `supersedes`, `created_at`.

- `status`: `pending` · `confirmed` · `rejected`; у системний промпт, `recall` та `session_search` потрапляють лише `confirmed`.
- `trust`: `user_said` · `user_confirmed` · `model_inferred` · `tool_output` · `legacy` · `consolidated` · `external`.
- **Ідемпотентність:** таблиця `fact_sources` у `memory/facts.py` гарантує унікальність за `source_ids` — повторний прохід консолідації чи огляду не створює дублікат.
- **Каскадне забуття (`Book.forget` / `heare-memory forget ID`):** прибирає запис журналу, похідні факти (`SQLiteFacts.forget_derived`), чистить індекс `messages_fts` і записує подію `forget`.
- Контракт у `memory/contracts.py` є спільним кордоном для `facts.py`, `review.py` та `importing.py`.

## Ключові рішення та команди

- **Автономна консолідація власних розмов:** кожні 5 хвилин (`sleep.py`) мозок бере нові `heard` рядки з журналу (інкрементально через курсор `memory/profile/consolidate.json`) і витягує тривкі факти окремим викликом моделі (`memory/review.py`). Такі факти зберігаються одразу як `confirmed` і потрапляють у промпт без проміжної черги затвердження; власник бачить і може забути будь-який факт у шухляді «Памʼять». Без нових повідомлень модель не викликається; при помилці курсор не зсувається.
- **Щоденний AI-огляд і рефлексія:** щоденний прохід (`review_enabled`, `review_hour`, типово `04:00` локально) добирає пропущене зі вчорашніх розмов (із доганянням до 7 пропущених днів і ретраями при збоях) і також зберігає факти `confirmed`; відхилений факт із тим самим `(predicate, value)` не повертається. Після успішного огляду запускається структурована рефлексія (`reflect_once` у `sleep.py`), яка безпечно оновлює `Profile` та локальні процедурні `skills`.
- **Карантин зовнішнього імпорту (`pending`):** імпорт нотаток із зовнішніх інструментів (`memory/importing.py`, `memory/sources/`) запускає сам власник; вилучені з чужого тексту факти зберігаються як `pending` і не потрапляють у промпт чи пошук, доки власник їх не підтвердить. Читання лише read-only, вилучення йде основною моделлю (`core.model`).
- **Стабільні команди та перевірки:**
  - `heare-memory show|set|add|clear|facts|confirm|reject|forget` — CLI керування профілем, фактами та забуттям;
  - `heare-brain backup [--no-sound]` / `heare-brain restore <file>` / `heare-brain review` — резервне копіювання, підготовка відновлення та ручний добовий огляд;
  - `make typecheck` — перевірка типів `mypy` для `packages/heare-memory/heare/memory`;
  - `make eval-review` — ручний платний eval якості промпту щоденного огляду (`scripts/review_eval.py`, `tests/heare/evals/review_cases.jsonl`);
  - `make fact-e2e` — ручний платний e2e-прогін циклу фактів на ізольованому тимчасовому стані (`scripts/fact_e2e.py`, не пише в `~/.heare`).

