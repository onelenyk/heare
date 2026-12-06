# Що в процесі

Активна черга робіт після переходу на `Brain v2` (LangGraph), агентні руки `omp` через stdio RPC, шлюз `heare-gateway` та чисті скіли `heare-native-hands`. Архітектурні межі — у [../architecture.md](../architecture.md), загальна мапа продукту — у [README.md](README.md).

## Опора зараз

- **Мозок (`heare-brain`):** контейнер у Coolify на сервері та локальний запуск `role=all`; LangGraph-агент, `MergeGate` і нова `Attention` без скалярної фізики працюють.
- **Руки:** `heare-cli-hands` ведуть `omp` через stdio RPC (`show`, дозвіл, сесії, `git diff`); `heare-native-hands` дають прямі машинні скіли та `heare-bodies`.
- **Канали:** голос (`heare-voice`), очі (`heare-eyes`), джерела (`heare-sources`), сторінка пульта (`heare-hub`) та Telegram-шлюз (`heare-gateway`).

## Активні треки

### Brain v2 ([brain-v2.md](brain-v2.md))

- **Радикальна ізоляція `Core` vs `LangGraph`:** залишити `Core` чистим транспортом кімнати й зовнішніх `Executor`-ів; перенести керування історією сегмента, компакцією, `auto_recall` та `lookup`-циклом повністю в `LangGraph` (`AsyncSqliteSaver`).
- **Єдиний `MergeGate` у `Engine`:** тримати адаптивний cooldown (`gap_s`, `ready_at`, `BOLDER` / `SHYER`) усередині `MergeGate` без дублювання в `Engine`.
- **Дедуплікація `Toolbox.verbs()`:** прибрати застарілі дублі `recall` і `remind`/`list_reminders`/`cancel_reminder`, лишивши єдині `session_search` і `schedule_wakeup`.
- **Нативний structured output для `Critic`:** перевести вердикти на `with_structured_output(LoopVerdictSchema)` замість JSON-екстракції.
- **`reflect`-прохід у фоновій консолідації (`sleep.py`):** перевести `_review` / `_consolidate` на цикл `retain / recall / reflect` через `MemoryTool` та `skills`.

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
