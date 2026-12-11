# Що в процесі

Активна черга робіт після переходу на власний `AgentLoop` (без LangGraph), нативні руки `heare-native-hands` та шлюз `heare-gateway`. Архітектурні межі — у [../architecture.md](../architecture.md), загальна мапа продукту — у [README.md](README.md).

## Опора зараз

- **Мозок (`heare-brain`):** контейнер у Coolify на сервері та локальний запуск `role=all`; власний `AgentLoop`, єдиний `MergeGate` (з адаптивним cooldown у `gate.py`), `Critic` через `Chat.structured(..., LoopVerdictSchema)`, дедуплікований `Toolbox.verbs()` (`session_search`, `schedule_wakeup`), `reflect_once` у циклі сну (`sleep.py`) та нова `Attention` без скалярної фізики працюють. `merge` і `merge_rollback` ідуть у картку згоди людини (PR1): reviewed SHA — доказ, не дозвіл.
- **Руки:** `heare-native-hands` дають прямі машинні скіли, `verify`, `review` і картку diff.
- **Канали:** голос (`heare-voice`), очі (`heare-eyes`), джерела (`heare-sources`), сторінка пульта (`heare-hub`) та Telegram-шлюз (`heare-gateway`).

## Активні треки

### Brain v2 ([brain-v2.md](brain-v2.md) — історичний план)

- **Дочищення `Core` від legacy-контексту (зроблено 11 грудня 2026):** `fit`, `_auto_recall`, `recall_cue` прибрано раніше; буфер `history` належить `AgentLoop` (`Chat.history`). `Core` додає хід у цей буфер і збирає для моделі `system` + останні 12 записів (`HISTORY_TURNS`); окремий буфер лишається для моделей без історії. `Core` далі — транспорт кімнати.
- **`research` subagent і typed `Router`:** додати read-only `research` subagent у `heare/reactive/agent/` і перевести результати `Router` (`heare/reactive/tools/route.py`) на типізовані контракти.
- **Жива eval-верифікація:** прогнати `arena_bench`, `benchmark_50` (`T41–T50`) і `curiosity_suite` (`C01–C05`) у `tests/eval/` проти поточного рушія.


- **P0 — правда й безпека:** зупинка рук із голосу/кнопки, адаптер дозволу, 60-секундний кап `prompt`, `session_settled`, втрачений paused-approval, повний `git diff`.
- **P1 — run control:** `run_id`, `status`, `wait`, `steer`, `followup`, `interrupt`; `Core.Task` як дзеркало `Run`.
- **P2 — власний work mode:** той самий агентний `AgentLoop` отримує `toolset="work"` і нативні інструменти (`read/write/edit/apply_patch/glob/grep/run/git/verify/review`).
- **P3–P4 — дозволи, верифікація, evals:** сесійні гранти й restricted paths, результат із тестами й diff, native review.
- **P5a — контекст і стійкість:** mid-turn pruning tool-результатів із збереженням шляхів/команд/помилок; paused-run у SQLite, тож дозвіл переживає рестарт мозку.
- **P5b — зроблено:** retry/backoff для модельного стріму; `RunJournal` у SQLite позначає залишений `running`-хід як `interrupted` і `Chat.recovered_runs` його віддає; після вичерпання retry `Chat` переходить на наступного провайдера з ключем (`provider_chain`) і запамʼятовує робочого.
- **Два журнали, дві області:** дерево run-ів (`RunStore`: дочірні run-и, lease, план/крок) і `RunJournal` ходу/турна в SQLite — різні журнали; поки немає рішення звести їх в один, кожен лишається правдою для свого рівня.
- **E4 — зроблено:** `omp`-пакет, тести й документацію видалено/архівовано.
- **M0–M5 — orchestrator / subagents / swarm:** [multi-agent.md](multi-agent.md); **M0 контракти/RunStore, M1 scout/reviewer, M2 паралельні read-only, M3 reviewer panel, M4 worktree worker і M5 worker fan-out зроблено**. Метрики знято `tests/eval/worker_metrics.py`: M4 — **5/5** патчів застосовуються й проходять тести; M5 — **2.9–3.8×** швидше при **1.0–1.33×** токенів. Worker після одного апруву на запуск пише й запускає перевірки у своєму worktree; файловий шлях або `cwd` поза worktree — знову питання, секрети — завжди відмова; shell-команду всередині ніхто не парсить. Merge-гейт зроблено (`merge`, `merge_rollback`): перевірка на merge commit, compare-and-swap, rollback на запис мержу, secret paths і deploy surface — людині. Автоматична merge-черга припаркована до появи тригера (див. «Потім»): гейта з апрувом достатньо, поки мержів мало й людина поруч.

- **WorkLoop — зроблено (11 грудня 2026):** окремий оркестратор `reactive/agent/work.py` з `plan`/`step`, дітьми, синтезом; `Chat` керує тулами `work`, `wait_work`, `stop_work`; root-вузол у run tree, бюджет дерева; `steer_work` доносить зміну курсу на межу кроку; `plan`/`step` видно в дереві.
- **M2/M3 — виміряно (11 грудня 2026):** `tests/eval/scout_metrics.py` (`make eval-scouts`, paid): fan-out **3.17×** швидше при **0.96×** токенів, 3/3 відповідей точні; reviewer panel **3/3** дефектів і **0/3** false-positive на чистому diff. M2/M3 у `multi-agent.md` закрито.
- **PWR4 — моделі за ролями (зроблено):** `scout_model`/`reviewer_model`/`worker_model` з allowlist провайдера, fallback на основного, `<role>_cost_cap` у USD; обрана модель видна в `Run.model_identity`; UI — Сервіс → Загальне → Work → Models per role (`features/role_models.py`).
- **PWR5 — nested orchestrators (зроблено):** depth 2 лише для read-only — scout може спавнити ще одного scout-а; `root_run_id`/`depth` пишуться в `Run` і `TaskBrief`; бюджет дерева — 60 steps і 8 runs на корінь, резерв атомарний; однаковий brief у межах кореня повертає вже знайдене; kill tree — «стоп» гасить усі живі дитячі run-и, а `stop_run(parent)` — усю гілку, `stop_run(child)` — лише його.


- **`resume` між перезапусками процесу (зроблено 11 грудня 2026):** `RunStore.recover` ставить залишений `running`-вузол у `interrupted` і зберігає `brief`; `resume_work(run)` запускає новий `WorkLoop` з того самого brief, бере залишок бюджету з ledger старого кореня (`ledger_root`) і лишає старий run як історію (`resumed_from`). Дерево показує `interrupted`.
- **Ціна та статистика голосом:** віддавати дані `get_session_stats` у звіт рук для відповідей мозку на «скільки коштувало».
- **Потокові дельти `message_update`:** гарантувати інкрементальну віддачу шматків тексту, щоб перше речення йшло в TTS одразу.
- **Прокидання знімків `heare-eyes`:** передавати візуальний контекст від очей у руки як `image`-блоки через мозок.

### Надійність і доставка ([observability.md](observability.md), [delivery.md](delivery.md))

- **Конвеєр системних логів:** збір подій процесу без слів розмови (`logs.event`), доставка на мозок і вкладка діагностики на пульті.
- **Оновлення з пульта й перенесення ключів:** керування оновленням клієнтських машин із пульта та збереження дозволу на ключі (`grants`), коли код частини не змінився.
- **Зовнішні резервні копії:** винесення бекапів `memory/` і `settings/` поза межі однієї серверної машини.

## Потім / припарковано

- **Мобільний напрямок ([mobile.md](mobile.md)):** живі слухові перевірки клієнта й завершення мобільного сценарію через HTTPS.
- **Автоматична merge-черга (PWR9):** планувальник, що шикує reviewed SHA, ре-тестить кожен на свіжому target і мержить без людини. Чекає на тригер: >5–10 мержів на день, кілька агентів реально конкурують за `main`, фоновий/автономний режим або кілька хостів. Поки є merge-гейт з апрувом, rollback і CAS — черга додала б складність, а не користь.
- **Run events (`run_started/step/done`):** типізований потік, щоб голос/мобільний/CLI дізнавались про кроки й завершення без перезапиту. Тригери: фоновий WorkLoop має сам сказати «готово», зʼявився інший клієнт дерева, або потрібна стрічка кроків для аудиту. Поки сторінка оновлюється подією `feature` — цього достатньо.
- **Руки на кількох машинах ([hands-machines.md](hands-machines.md)):** політика маршрутизації й явний вибір машини за `pid`.
- **Фільтр шуму:** відсікання типових хибних розпізнавань (на кшталт фантомних коротких реплік у тиші).
