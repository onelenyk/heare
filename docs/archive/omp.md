# omp: один транспорт, RPC

> **Перехідний документ.** Ціль heare — власний агентний цикл і **вихід з
> `omp`** (див. [coworker.md](coworker.md) §13, етапи E0–E4). Цей файл описує
> міст, а не цільову архітектуру; нові можливості `omp` не розширюємо.

*5 грудня 2026. Агент рук — **omp** (oh-my-pi). Основні проби зроблено на omp
19.4.4; протокол повторно звірено на 19.4.9 (`ready` v1/v2, `get_state`,
`set_todos`). Мета на цей момент — **максимум можливостей саме з omp**, щоб
пережити перехід; переносність між агентами більше не мета.*

## Рішення

1. **Агент один — omp.** `runner.KNOWN` має один рядок. Колишній CLI-агент
   видалено разом із його транспортом і мостом; Claude і «будь-який агент —
   рядок у таблиці» теж пішли: `_decide`, `_never`, режими виявились агентними.
2. **Один транспорт — RPC через stdio.** `omp --mode rpc --approval-mode write`:
   це власний протокол вбудовування omp, те саме, чим користується його TUI.
   Ніякого порту, ніякого HTTP-сервера — рукам більше не треба тримати локальний
   сервер без ключа, до якого має доступ будь-яка місцева програма.
3. **Кадри лініями JSON.** Кадри: `ready`, `prompt`, `prompt_result`,
   `message_update`, `extension_ui_request` (дозвіл — `select`), `host_tool_call`.
   Команди до агента: `get_state`, `get_session_stats`, `new_session`,
   `switch_session`, `fork`, `abort`, `set_host_tools`.
4. **Немає `undo`/`redo`.** У RPC omp немає ні `diff`, ні `revert` — «відкоти» як
   дієслово прибрано (раніше воно трималось на HTTP-ручках, яких у omp
   немає). «Що змінилось» беремо з **git** — і більше нізвідки.
5. **git — субстрат для «що змінилось».** `changes()` читає `git -C cwd diff
   --numstat` і сам диф по файлах. Тека не під git — змін не видно, і це чесно
   сказано, а не порожня картка з нулями.
6. **План — це наказ, не під-агент.** У RPC omp немає окремого «plan»-агента,
   тож режим `plan` — це промпт-інструкція «спершу покажи план» плюс
   `--approval-mode write` на запис. Файли однаково змінюються лише з дозволу.
7. **Не питаємо двічі.** Дозвіл приходить `extension_ui_request` з `select`
   (`title` на кшталт `Allow tool: bash\nCommand: …`, варіанти `Approve` /
   `Approve <tool> for this session` / `Deny`); відповідь —
   `extension_ui_response` з `value`. Підлога `_never` (sudo, security, …)
   лежить у `agents._decide` на сирому `rawInput` і перевіряється **до** режиму,
   тож діє і в `auto`.

## Власний дім агента

Агент **не живе в домі людини**. Усе його — конфіг, вхід, сесії, моделі — у
`~/.heare/machine/omp/` (див. `runner.agent_home`):

```
omp/            ← HOME агента; omp читає $HOME/.omp
```

`runner.agent_env` дає допоміжному процесові лише дозволене: `PATH`, `HOME`,
`TMPDIR`, локаль, `TERM` і `XDG_*`. Нічого, що несе облікові дані.

**Що переносимо** (інакше кодер не працює): git-особу — `.gitconfig`, ключі —
`.ssh` (симлінком у дім агента). Агент і раніше міг їх прочитати; тепер ssh їх
ще й знаходить.

**Вхід — з картки рук.** Сервер не піднімається заради входу: вхід omp
зображено на картці (провайдер → «Увійти» → браузер відкриває сторінку omp →
ключ вставляється в поле-секрет). Ключ оmp просить кадром `input`;
руки передають його каналом контролів і **ніколи не відлунюють назад** —
поле очищається, у звітах воно `""`. Провайдери бере omp кадром `get_login_providers`
(`runner.login_providers`), кожен — із `authenticated`.

**Модель** задається як `provider/model`; `omp.split_model` ріже її на
`{provider, modelId}`. Порожня модель — дефолт провайдера.

## Що виміряно (19.4.4)

| Проба | Результат |
|---|---|
| `omp --mode rpc --approval-mode write` | перший кадр `ready`; без нього за `START_S` — не запустився |
| `prompt` | робота йде кадрами `message_update`; завершення — `prompt_result` |
| `prompt_result` зі `status:"error"` | `error.message`; **не ковтати** — `Session.prompt` кидає `OmpError` |
| дозвіл | `extension_ui_request` → `select` з `title`/`options`; відповідь `extension_ui_response` `{id, value:"Approve"\|"Deny"}` |
| `get_state` | `sessionFile`, `todoPhases: [{name, tasks:[{content,status}]}]` |
| `get_session_stats` | `{tokens:{input,output,reasoning}, cost}` |
| `switch_session` / `new_session` / `fork` | сесія за `sessionFile`; `fork` дає нову |
| `abort` | зупиняє хід; `prompt_result.status` тоді `"aborted"` → `cancelled` |
| `set_host_tools` + `host_tool_call` | агент кличе `heare_show`; руки дістають `{title, html}` |
| `get_login_providers` | `{providers:[{id,name,authenticated,available}]}` |
| смерть процесу | EOF у `_read()` завершує всі очікувані ф'ючери `OmpError("went away")` — не 60 с тиші |

## Що лишилось, що переписано

| Файл | Доля |
|---|---|
| `reach/life.py` | **без змін** — тиша 5 хв, стеля 30 хв, `LifeOver`, `guarded` |
| `reach/agents.py` | `Agent` поверх omp: `_decide`, `_what`, `_never`, режими — лишились; `undo`/`redo` **прибрані**; `changes()` — з `git diff`; `recent()` — з власного `~/.heare/recent.json` |
| `reach/runner.py` | `KNOWN={"omp": …}`; `resolve`, `detect`, `agent_home`, `agent_env`, `env`, `health`, `login`, `login_providers` |
| `reach/omp.py` | **новий** — транспорт: спавн, кадри, дозвіл, стоп, стан, статистика, план, `show`, вхід |
| колишній транспорт агента | **видалено** |
| колишній міст | **видалено** — `show` тепер звичайний host tool, без сокета й без MCP |
| `cli_hands.py` | переписано; `run(settings=None, host=None)` — тестований; вхід із картки |
| `reach/terminal.py` | читає кадри omp |
| `tests/heare/fake_omp.py` | **новий** — фейковий RPC-процес (WRITE/READ/ASK/HANG/DIE/ERROR/REPORT, `login`, `get_login_providers`) |
| `test_reach.py`, `test_runner.py`, `test_cli_hands.py`, `test_terminal.py`, `test_e2e_login.py` | адаптовані; e2e входу — справжній hub + справжні руки + фейковий omp |

## Стан

**Порт зроблено (5 грудня).** Руки працюють на omp: розмова, дозвіл, стоп,
план, ціна, сесії (перемикання; `fork` лише в транспорті, скілом недосяжний —
D15 у [coworker.md](coworker.md)), `show` як host tool, вхід із картки.
`undo`/`redo` прибрані свідомо: у RPC omp немає ні `diff`, ні `revert`, а
вигадувати відкат поверх git — це повзуча суміжність, не порт. «Що змінилось» —
`git diff` у робочій теці (тека не під git — картки немає, і це сказано).

**Числа.** `pytest tests/heare` — 1949 зелені; `ruff` — лише два давні `F401` у
`scripts/voice_eval.py` (є й на `main`, не чіпали). E2E входу ловив п'ять
справжніх помилок (ковтання `status:"error"`; 60 с тиші після смерті процесу;
необроблений `login_provider`; синхронний `on_open`; крихкий предикат тесту).

**Живий прогін.** Локальний мозок `role=all`, частини одобрені,
`executors=['omp@…']`; картка рук показує `Агент: omp` і режими
Обережно / Звичайно / Авто.

## Відкрите

- **Ціна голосом.** Картка показує `$ · токени` з `get_session_stats`; щоб
  відповісти на «скільки коштувало», мозок має читати звіт рук — наступний крок.
- **`resume` після рестарту.** Сесії лежать у `sessionFile`; `switch_session`
  відновлює розмову. Перевірити, що вона переживає перезапуск процесу omp.
- **Форма `message_update`.** Дельта чи повний текст на кожну подію — для голосу
  важливо: перше речення має звучати, поки пишеться друге.
- **Очі → image-блок.** Знімок від `heare-eyes` до рук має провести мозок — ще
  один канал, не тепер.
- **Ізоляція.** Агент править робочу теку напряму; worktree на справу в
  [hands.md](hands.md) вирішено не робити. Повертатись — свідоме рішення.
- **Модель одна на всі справи.** Поле `model` у задачі (як `verb` і `session`) —
  наступний кандидат.
