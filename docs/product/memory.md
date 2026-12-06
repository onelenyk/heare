# Памʼять і активність: зони й пакети

*22 жовтня 2026, гілка `feat/memory-foundation`; стан і числа звірено з
кодом 28 жовтня. Це карта відповідальності, а не перелік усього, що можна
зробити. Кожна нова фіча спершу отримує зону, потім код.*

## Принцип

Core — це **мова розмови**, а не місце для памʼяті, здібностей чи політики.
Усе, що можна винести з core, виноситься; у core лишається тільки те, без
чого розмова перестає бути розмовою.

Пʼять запитань перед кожною фічею:

1. **Чи це змінює саму розмову?** — core.
2. **Що модель бачить на ході?** — `reactive/agent/prompt/`.
3. **Що запамʼятовується?** — `memory/`.
4. **Коли говорити або діяти?** — `proactive/`.
5. **Що модель може викликати?** — `reactive/tools/`.

Якщо відповідь перетинає три зони — спершу протокол, потім реалізація.

## Зони

| Пакет | Володіє | Не повинен |
|---|---|---|
| `heare-core/heare/core/` | `Message`, `Port`, `Output`, `Executor`, `Memory`, `Tools`; ходи, черги, перебивання, тиша, доставка, `State` | імпортувати будь-що, крім stdlib і себе |
| `heare-core/heare/` (листки) | `config`, `laws`, `keys`, `part`, `lifeline`, `pairing`, `logs`, `layout`, `hand`, `wire`, `tokens`, `words` | знати про частини |
| `heare-hub/heare/api/` | двері, реєстр частин, сторінка, канвас | вирішувати розмову |
| `heare-brain/heare/reactive/agent/prompt/` | персона, `voice_rules.txt`, блок «My body» | памʼять, інструменти, мережу |
| `heare-memory/heare/memory/` | `Book`, журнал, профіль, пошук, `heare-memory` CLI | вирішувати, коли говорити |
| `heare-brain/heare/proactive/` | `Intent`, `Intents`, нагадування, моменти, доставка | модель, памʼять, HTTP |
| `heare-brain/heare/reactive/tools/` | каталог здібностей, схеми, обробники, порти | імпортувати `proactive`, `memory`, `api`, `model` |
| `heare-brain/heare/reactive/agent/` | `Chat`, `llm`, бюджет і компакція ходу (`graph_state.py`) | памʼять, двигун |
| `heare-brain/heare/reactive/agent/language/` | українські слова й правила | стан, мережу |
| `heare-brain/heare/brain.py` | збирання всього; провайдери (`providers.py`) | тримати логіку фічі |
| `heare-voice`, `heare-cli-hands`, `heare-native-hands`, `heare-eyes`, `heare-sources`, `heare-chat`, `heare-gateway`, `heare-keeper`, `heare-reach`, `heare-sim` | тіла й агенти | імпортувати одне одного |

Правило імпорту не змінилося: **частина бачить core і себе; дві частини
ніколи не імпортують одна одну.** `reactive/tools/` тому й отримав порт `Reminders`,
а не імпорт `proactive/store.py`.

## Де що лежить

| Фіча | Зона | Стан |
|---|---|---|
| Профіль власника | `memory/profile.py`, `~/.heare/memory/profile/*.md` | є |
| Закони в промпті | `reactive/agent/prompt/persona.py` | є |
| Журнал подій, `hydrate`, `forget` | `memory/journal.py`, `memory/book.py`, `core/conversation.py` (`Core.hydrate`) | є |
| Один write-path розмови | `memory/book.py` (`Book.keep`) | є |
| Recall за cue | `reactive/agent/language/uk.py`, `core/conversation.py` | є |
| Бюджет ходу | `reactive/agent/graph_state.py` (ліміт і компакція) | є |
| Native tool-result цикл | `core/conversation.py`, `reactive/agent/llm.py` | є: до 5 викликів і 8 с, потім одна відповідь без інструментів |
| Каталог `recall`/`delegate`/`stop_work` | `reactive/tools/` | є |
| Нагадування: створити, показати, скасувати | `reactive/tools/reminders.py`, `proactive/` | є |
| Порт нагадувань | `reactive/tools/ports.py` | є |
| CLI профілю | `memory/cli.py` | є |
| Memory e2e | `tests/heare/test_memory_e2e.py` | є |
| Типізовані факти, провенанс, факти в промпті | `memory/facts.py`, `memory/book.py` | є |
| Review CLI фактів: `facts`, `confirm`, `reject` | `memory/cli.py` | є |
| Автономне запамʼятовування | `memory/review.py` (`notice`), `heare-brain/heare/sleep.py` | є: що 5 хв модель читає нові `heard` і пише факти одразу `confirmed`; підсумків немає |
| Консолідація за фразами | `memory/consolidate.py` | лише CLI `heare-memory consolidate`; мозок її більше не кличе |
| Щоденний AI-огляд памʼяті | `memory/review.py`, `heare-brain/heare/sleep.py` | є: 04:00 локально, друга сітка; факти одразу `confirmed` |
| UI памʼяті: факти, нагадування, профіль | `heare-hub/heare/api/page.html`, `heare-brain/heare/mind.py` | є: `/api/mind`, drawer «Памʼять» |
| UI памʼяті: журнал і пошук | `heare-hub/heare/api/page.html`, `heare-brain/heare/mind.py`, `memory/journal.py` (`latest`), `memory/book.py` (`look_up`) | є: `/api/mind/journal`, `/api/mind/search`, вкладки в drawer «Памʼять» |
| UI: забути запис журналу | `heare-hub/heare/api/page.html`, `heare-brain/heare/mind.py` → `Book.forget` | є: `POST /api/mind/journal/forget`, кнопка «Забути» з підтвердженням |
| Якість щоденного огляду (eval) | `scripts/review_eval.py`, `tests/heare/evals/review_cases.jsonl` | є: ручний, платний |
| Справжня компакція | `reactive/agent/graph_state.py` (`compact_messages`) | є: zero-LLM, виклик із `reactive/agent/graph_nodes.py` |
| Моменти присутності, бюджет переривань | `proactive/` | є: `gate.py` (`MergeGate`), `critic.py`, `attention.py` |
| Абсолютний час нагадувань | `reactive/tools/reminders.py` | є (`at` в ISO або `in_seconds`) |
| Екранна драбина, граф контексту | `eyes/` + `memory/` | немає |
| MCP-конектори | `reactive/tools/` | немає: `mcp__<part>__<skill>` — це скіли частин, не MCP |
| Risk engine, per-action approvals | `proactive/critic.py`, `core/state.py`, `core/conversation.py` | є: правила ризику й картка дозволу |
| Контракт рук (`/api/executor/*`) | `heare-core/heare/hand.py`, `heare-reach/` | є: claim/step/permit/result/show |

Експорту всієї памʼяті в один файл немає: ні маршруту, ні команди CLI, ні
кнопки. `Journal.export` у коді є, але його ніхто не кличе. Є лише копія й
відновлення одним zip (нижче).

## Де лежать дані на диску (з 25.10.2026)

Одна папка `~/.heare`, у розділах. Розклад тримає `heare-core/heare/layout.py`:
кожна точка входу кличе `settle()`, старе переїжджає раз і лишає symlink на
старому місці, щоб `make rollback` знаходив його.

| Розділ | Що там | У копії |
|---|---|---|
| `memory/` | `heare.db` (розмови, факти, пошук), `journal/`, `profile/`, `heard/`, `reminders.json`, `canvas.json`, `screens/` | так (`heard/` — перемикачем) |
| `settings/` | `config.toml`, `identity.json`, `sources.json` | так |
| `machine/` | токени, `parts.json`, `parts/`, сесія рук, `agent-session.json`, залишки opencode, сокети, `keys.json` (Linux) | ні: звʼязки цього мака |
| `backups/` | копії | — |
| `cache/`, `logs/`, `releases/` | кеш, журнали процесів, релізи `make live` | ні |
| `old/` | залишки старої апки і відкладені копії при переїзді | ні |

Ключі моделей на маку — у Keychain, у копію не йдуть.

**Копія** — `heare-hub/heare/api/backup.py`, вкладка «Копії» в шухляді «Памʼять»,
`heare-brain backup|restore`. Один zip: `memory/` і `settings/` плюс `manifest.json`
(формат, версія, лічильники, sha256 кожного файлу). Базу знімає `sqlite3.backup`,
тож копія цілісна й під час запису. Відновлення — у два кроки: `stage` розпаковує
перевірену копію в `restore-pending/`, мозок виходить; на старті `apply` ставить її
на місце до відкриття бази, а замінене кладе в `backups/before-restore-<час>/`.
`machine/` не чіпається.

Забуття не переписує старі копії: копія — знімок на той час, тож
відновлення повертає й забуті рядки. Після «забути» старі копії треба
вважати такими, що містять забуте: зробіть нову копію або видаліть старі.

## Куди додавати нову фічу

- **Змінює хід розмови** (перебивання, тиша, доставка, новий вид повідомлення) — core. Але core вже 1718/1720; спершу доведи, що це справді мова розмови, а не політика. Інакше — інʼєкція з brain.
- **Змінює те, що модель бачить** — `reactive/agent/prompt/` (персона, блок «My body», рецитація); ліміт і компакція — `reactive/agent/graph_state.py`.
- **Зберігає або витягує знання** — `memory/` (профіль, журнал, факти, консолідація).
- **Вирішує, коли і як доставляти** — `proactive/` (інтенти, моменти, бюджет проактивності).
- **Додає здібність моделі** — `reactive/tools/`: схема в `schemas.py`, обробник у своєму модулі, порт у `ports.py`, тест. Ніяких імпортів `proactive`/`memory`/`api`/`model`.
- **Додає тіло або канал** — відповідний пакет `heare-voice`/`heare-cli-hands`/`heare-native-hands`/`heare-eyes`/`heare-sources`/`heare-chat`/`heare-keeper`; звʼязок із мозком через двері, не імпортом.

Якщо фіча перетинає зони — спершу протокол у `core/forms.py` або в `reactive/tools/ports.py`, потім реалізація. Правило 2: один виклик — прямо; три учасники — межа.

## Контракт фактів (Wave 2)

`Fact` — одне твердження з провенансом: `subject`, `predicate`, `value`,
`text`, `source`, `trust`, `status`, `confidence`, `valid_from/valid_to`,
`source_ids`, `supersedes`, `created_at`.

- `status`: `pending` · `confirmed` · `rejected`; у промпт потрапляють лише `confirmed`.
- `trust`: `user_said` · `user_confirmed` · `model_inferred` · `tool_output` · `legacy`.
- `FactStore.add` **ідемпотентний за `source_ids`**: та сама подія, легасі-рядок або прохід консолідації не створює другий факт.
- Три роботи Wave 2 мають спільний контракт у `memory/contracts.py`:
  **факти** (`facts.py`), **консолідація** (`consolidate.py`), **міграція** (`migrate.py`).
  Вони не редагують контракт; якщо контракту не вистачає — це окреме рішення, не тиха зміна.

## Поточний стан

- Гілка `v2/sasori`; останній реліз — `v0.9.29` (див.
  [clock.md](../archive/history/clock.md)).
- 1949 тестів у `tests/heare`, 659 тестів прошивки; 2 живі виключені.
- Core — 1718/1720.
- Памʼять: профіль, журнал, відновлення, recall, бюджет, CLI, e2e; підтверджені факти в промпті; `heare-memory facts/confirm/reject/consolidate`.
- **Чужі нотатки чекають на власника (виняток, 01.11):** імпорт з Claude Code, Engram і claude-mem запускає сам власник, а факти лишаються `pending` до його рішення. Автономність стосується власних розмов; чужий текст може бути застарілим або нести ін'єкцію, тому сам у промпт не потрапляє. Читання лише read-only, вилучення йде тією ж `core.model`, що й `notice` та `review_day`: окремої фонової моделі немає.
- **Памʼять автономна (рішення власника, 23.10):** кожні 5 хвилин мозок бере нові `heard` рядки з журналу (курсор `memory/consolidate.json`) і окремим викликом моделі витягує тривкі факти — вони одразу `confirmed` і йдуть у промпт. Розмова про це не знає: ні нового інструмента, ні довшого промпту. Без нових рядків модель не кличеться; помилка моделі не рухає курсор. Це скасовує D2 («модель лише пропонує»): кнопка підтвердження виявилась бюрократією — на live був 1 факт. Власник бачить і забуває факти в шухляді «Памʼять».
- Щоденний AI-огляд памʼяті (`review_enabled`, `review_hour`; типово увімкнений, 04:00 локально) читає вчорашні `heard` події й дописує пропущене тим самим кроком, що й 5-хвилинний прохід, — одразу `confirmed`; відкинутий факт з тим самим `(predicate, value)` не повертається. Один ручний прохід — `heare-brain review`.
- Якість огляду перевіряє `make eval-review` (`scripts/review_eval.py`): синтетичні випадки з `tests/heare/evals/review_cases.jsonl`, справжня модель і справжні ключі. Це ручний і платний прогін, не частина `make check`; він — якісні ворота для промпту огляду.
- Живий цикл фактів перевіряє `make fact-e2e` (`scripts/fact_e2e.py`): два справжні виклики моделі — «Мене звати Олена», консолідація, підтвердження, рестарт і питання «Як мене звати?». Працює на тимчасовому стані й не пише в `~/.heare`; це ручний і платний прогін, не частина `make check`.
- Активність: нагадування: створити, показати, скасувати, абсолютний час; тихі години 22:00–08:00 і одна новина на день; офлайн- і живий текстовий e2e.
- UI: `/api/mind` і drawer «Памʼять» на сторінці — факти з підтвердженням/відхиленням, нагадування зі скасуванням, редагований профіль; знімок рахує повні counts, списки — до 50.
- Журнал і пошук у тій самій шухляді: журнал — найновіші події без забутого (`Journal.latest` читає з кінця); пошук — сказане й фрагменти з одного `Book.look_up`.
- Наступне: екранний контекст.

## Якість (Q3, 23.10.2026)

- 990 тестів; coverage 80.36%, поріг 80; mypy — 15 файлів `heare-memory`, чисто.
- Hard eval: 20 кейсів × 3 прогони, 19/20 ok, micro recall 0.98, precision 1.00, injection 100%; `identity_change` після промпт-фіксу 3/3, `multi_speaker_home` 2/3 (стохастична межа).
- Незалежне ревʼю знайшло 3 high; усі закриті: права БД, stale `_turn`, атомарний `FactStore.add`.
- Закрито medium: `forget` чистить journal і recall (точний текст, `heare-memory forget ID`), `recent` не показує порожні ходи; review доганяє до 7 днів, ретраїть помилки й бере останні 6000 символів дня; consolidation дедуплікує `(predicate, value)` і читає журнал інкрементально через durable cursor; `identity_change` закрито промптом «тільки поточний стан».
- Відомі обмеження: `multi_speaker_home` іноді не робить факт (2/3) — стохастична межа інференсу; частина тестів усе ще перевіряє механіку, не production-шлях.

## Live (23.10.2026)

- Живе `8b25f8c`: `/api/mind`, drawer «Памʼять» з журналом і пошуком, фічі огляду й згортки; бекап даних: `~/.heare.bak-20261023-1558`.
- Rollback на `51a9685` перевірений, потім повернуто live.
- Реальні `events/`, `memory/consolidate.json`, `memory/review.json` створені; факти-таблиці 0600.
- Міграція: 156 прочитано, 2 активні імпортовано (`pending`), 154 архівні пропущені.
- Live `chat`/`reminder` — 2/2; `make fact-e2e` — PASS.

## Звʼязок з іншими планами

`docs/product/clock.md` — про надійність на одному Mac. Цей файл — про
памʼять і активність. Вони не замінюють один одного: спершу те, що робить
щоденне користування можливим, потім те, що робить його розумним.
