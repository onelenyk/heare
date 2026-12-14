# Що в процесі

Активна черга робіт після переходу на власний `AgentLoop` (без LangGraph), нативні руки `heare-native-hands` та шлюз `heare-gateway`. Архітектурні межі — у [../architecture.md](../architecture.md), загальна мапа продукту — у [README.md](README.md).

## Опора зараз

- **Мозок (`heare-brain`):** контейнер у Coolify на сервері та локальний запуск `role=all`; `Chat` + власний `AgentLoop` + OOP `Delegator` (`delegate_task` із профілями `work`/`research`), єдиний `Toolbox` (включно з `show` у `reactive/tools/show.py` та динамічними навичками `Bodies` `mcp__<part>__<skill>`), замкнений цикл самовдосконалення в стилі Hermes (`review_signals.py`, `background_review.py` поверх траєкторії сесії, `skills.py` з `patch`/допоміжними файлами/гардами, `/learn`, `/<skill-name>`), явний `ENVS` (`local`/`dev`/`prod`) і loopback-авторизація власника; також працюють `MergeGate`, `Critic` (`Chat.structured(..., LoopVerdictSchema)`), `reflect_once` у `sleep.py` та `Attention`. `merge` і `merge_rollback` ідуть у картку згоди людини (PR1): reviewed SHA — доказ, не дозвіл.
- **Руки:** `heare-native-hands` дають прямі машинні скіли, `verify`, `review` і картку diff.
- **Канали:** голос (`heare-voice`), очі (`heare-eyes`), джерела (`heare-sources`), сторінка пульта (`heare-hub`) та Telegram-шлюз (`heare-gateway`).

## Активні треки

### Brain v2 ([brain-v2.md](brain-v2.md) — історичний план)

- **Дочищення `Core` від legacy-контексту (зроблено):** `fit`, `_auto_recall`, `recall_cue` прибрано; буфер `history` належить `AgentLoop` (`Chat.history`), а `Core` лишається транспортом кімнати.
- **Делегація замість `WorkLoop`/`omp` (зроблено):** `WorkLoop` (`reactive/agent/work.py`) і `omp` замінено на OOP `Delegator` (`reactive/agent/delegate.py`, `reactive/tools/delegate.py`) з 1-рівневим `delegate_task` (`profile="work" | "research"`, `background=true|false`) та `RunStore`.
- **Єдиний `Toolbox`, `show` і Hermes-самовдосконалення (зроблено, `b502e1c`):** `show*` обʼєднано в один `show` (`reactive/tools/show.py` з міні-браузером і code/diff-картками); додано `review_signals.py`, `background_review.py` поверх траєкторії сесії, `skills.py` (`patch`, допоміжні файли, гарди) та `/learn` і `/<skill-name>`.
- **Жива eval-верифікація:** офлайн-набори в `tests/eval/` (`test_brain_v2_evals.py`, `test_coder_eval.py`) актуальні й проходять; за потреби — ручний live-прогін (`coder_eval.py --live`, `make eval-*`).

- **P0 — правда й безпека (основне закрито):** правки QA у UI/безпеці/таймлайні/ядрі та зупинка делегованих задач (`_stop_runs`) зроблені; далі — точкове доопрацювання адаптера дозволів і edge-кейсів.
- **P1 — run control:** `run_id`, `status`, `wait`, `steer`, `followup`, `interrupt`; `Core.Task` як дзеркало `Run`.
- **P2 — власний work mode (зроблено):** `AgentLoop` і `Delegator` (`profile="work"`) працюють із `toolset="work"` і нативними руками.
- **P3–P4 — дозволи, верифікація, evals:** сесійні гранти й restricted paths, результат із тестами й diff, native review.
- **P5a — контекст і стійкість:** mid-turn pruning tool-результатів із збереженням шляхів/команд/помилок; paused-run у SQLite, тож дозвіл переживає рестарт мозку.
- **P5b — зроблено:** retry/backoff для модельного стріму; `RunJournal` у SQLite позначає залишений `running`-хід як `interrupted` і `Chat.recovered_runs` його віддає; після вичерпання retry `Chat` переходить на наступного провайдера з ключем (`provider_chain`) і запамʼятовує робочого.
- **Два журнали, дві області:** дерево run-ів (`RunStore`: дочірні run-и, lease, статус) і `RunJournal` ходу/турна в SQLite — різні журнали; поки немає рішення звести їх в один, кожен лишається правдою для свого рівня.
- **M0–M5 — orchestrator / subagents / swarm:** [multi-agent.md](multi-agent.md); **базові етапи й `Delegator` зроблено**, merge-гейт (`merge`, `merge_rollback`) працює з апрувом людини, автоматична merge-черга припаркована до появи тригера (див. «Потім»).
- **PWR4 — моделі за ролями (зроблено):** `scout_model`/`reviewer_model`/`worker_model` з allowlist провайдера, fallback на основного, `<role>_cost_cap` у USD; обрана модель видна в `Run.model_identity`; UI — Сервіс → Загальне → Work → Models per role (`features/role_models.py`).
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
- **Run events (`run_started/step/done`):** типізований потік, щоб голос/мобільний/CLI дізнавались про кроки й завершення без перезапиту. Тригери: фоновий `Delegator` (`background=true`) має сам сказати «готово», зʼявився інший клієнт дерева, або потрібна стрічка кроків для аудиту. Поки сторінка оновлюється подією `feature` — цього достатньо.
- **Руки на кількох машинах ([hands-machines.md](hands-machines.md)):** політика маршрутизації й явний вибір машини за `pid`.
- **Фільтр шуму:** відсікання типових хибних розпізнавань (на кшталт фантомних коротких реплік у тиші).
