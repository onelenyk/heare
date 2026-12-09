# Що в процесі

Активна черга робіт після переходу на власний `AgentLoop` (без LangGraph), агентні руки `omp` через stdio RPC (перехідний міст), шлюз `heare-gateway` та чисті скіли `heare-native-hands`. Архітектурні межі — у [../architecture.md](../architecture.md), загальна мапа продукту — у [README.md](README.md).

## Опора зараз

- **Мозок (`heare-brain`):** контейнер у Coolify на сервері та локальний запуск `role=all`; власний `AgentLoop`, єдиний `MergeGate` (з адаптивним cooldown у `gate.py`), `Critic` через `Chat.structured(..., LoopVerdictSchema)`, дедуплікований `Toolbox.verbs()` (`session_search`, `schedule_wakeup`), `reflect_once` у циклі сну (`sleep.py`) та нова `Attention` без скалярної фізики працюють.
- **Руки:** `heare-cli-hands` ведуть `omp` через stdio RPC (`show`, дозвіл, сесії, `git diff`); `heare-native-hands` дають прямі машинні скіли та `heare-bodies`.
- **Канали:** голос (`heare-voice`), очі (`heare-eyes`), джерела (`heare-sources`), сторінка пульта (`heare-hub`) та Telegram-шлюз (`heare-gateway`).

## Активні треки

### Brain v2 ([brain-v2.md](brain-v2.md) — історичний план)

- **Дочищення `Core` від legacy-контексту:** `fit`, `_auto_recall` та `recall_cue` уже прибрано з `Core` (`packages/heare/heare/core/conversation.py`) і `brain.py`; у `Core` лишається модельний `history`-буфер — його перенесення зробить `AgentLoop` єдиним власником контексту, а `Core` — чистим транспортом кімнати й зовнішніх `Executor`-ів.
- **`research` subagent і typed `Router`:** додати read-only `research` subagent у `heare/reactive/agent/` і перевести результати `Router` (`heare/reactive/tools/route.py`) на типізовані контракти.
- **Жива eval-верифікація:** прогнати `arena_bench`, `benchmark_50` (`T41–T50`) і `curiosity_suite` (`C01–C05`) у `tests/eval/` проти поточного рушія.

### Кожуер: власний цикл і вихід з `omp` ([coworker.md](coworker.md))

- **P0 — правда й безпека:** зупинка рук із голосу/кнопки, адаптер дозволу, 60-секундний кап `prompt`, `session_settled`, втрачений paused-approval, повний `git diff`.
- **P1 — run control:** `run_id`, `status`, `wait`, `steer`, `followup`, `interrupt`; `Core.Task` як дзеркало `Run`; `omp` — єдиний/дефолтний виконавець до E2, запасний — після G4.
- **P2 — власний work mode:** той самий агентний `AgentLoop` отримує `toolset="work"` і нативні інструменти (`read/write/edit/apply_patch/glob/grep/run/git`), без `omp`; дочірній run — лише якщо метрики покажуть, що довга робота блокує розмову.
- **P3–P4 — дозволи, верифікація, evals:** сесійні гранти й restricted paths, результат із тестами й diff, порівняння native проти `omp`, перемикання дефолту.
- **E0–E4 — вихід з `omp`:** E2 — native дефолт, E3 — `omp` не запускається за замовчуванням, E4 — пакет/тести/документація `omp` видалені або архівовані.
- **M0–M5 — orchestrator / subagents / swarm:** див. [multi-agent.md](multi-agent.md); read-only scouts спершу, write-workers у worktree — після P3, swarm — лише після виміряного speedup.

### Руки `omp` ([omp.md](omp.md))

- **`resume` між перезапусками процесу:** перевірити й закріпити відновлення сесій (`switch_session` за `sessionFile`) після рестарту процесу `omp`.
- **Ціна та статистика голосом:** віддавати дані `get_session_stats` у звіт рук для відповідей мозку на «скільки коштувало».
- **Потокові дельти `message_update`:** гарантувати інкрементальну віддачу шматків тексту, щоб перше речення йшло в TTS одразу.
- **Прокидання знімків `heare-eyes`:** передавати візуальний контекст від очей у руки як `image`-блоки через мозок.

### Надійність і доставка ([observability.md](observability.md), [delivery.md](delivery.md))

- **Конвеєр системних логів:** збір подій процесу без слів розмови (`logs.event`), доставка на мозок і вкладка діагностики на пульті.
- **Оновлення з пульта й перенесення ключів:** керування оновленням клієнтських машин із пульта та збереження дозволу на ключі (`grants`), коли код частини не змінився.
- **Зовнішні резервні копії:** винесення бекапів `memory/` і `settings/` поза межі однієї серверної машини.

## Потім / припарковано

- **Мобільний напрямок ([mobile.md](mobile.md)):** живі слухові перевірки клієнта й завершення мобільного сценарію через HTTPS.
- **Руки на кількох машинах ([hands-machines.md](hands-machines.md)):** політика маршрутизації й явний вибір машини за `pid`.
- **Фільтр шуму:** відсікання типових хибних розпізнавань (на кшталт фантомних коротких реплік у тиші).
