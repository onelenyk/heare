# Мак (тіло й руки)

*Деталь до [README.md](README.md) §3. Життєвий цикл і політика дозволів рук — у [hands.md](hands.md), транспорт агента `omp` — у [omp.md](omp.md).*

## Роль

Голос **і руки**. Єдина частина, яка вміє **діяти** на машині власника: виконувати код,
правити файли, водити агентів. Саме тому вона лишається на Mac (або локальному хості)
і не переїжджає ні на сервер, ні в браузер.

## Що дає (чого немає в інших частин)

- **руки** — два доповнювані контури на машині:
  - агентні CLI-руки (`heare-cli-hands`): виконавець `omp` через RPC по stdio
    (`omp --mode rpc --approval-mode write`, [`reach/agents.py`](../../packages/heare-reach/heare/reach/agents.py),
    [`cli_hands.py`](../../packages/heare-cli-hands/heare/cli_hands.py)): бере справу,
    питає дозвіл на зміни, показує кроки й картку змін, зупиняє, повертає результат;
  - нативні руки (`heare-native-hands`, [`native_hands.py`](../../packages/heare-native-hands/heare/native_hands.py)):
    прямі скіли хоста без вторинного LLM (`read_file`, `list_dir`, `grep`, `run`) і CLI
    `heare-bodies` ([`bodies.py`](../../packages/heare-native-hands/heare/bodies.py)) для виклику скілів підключених частин.
- **обстановка** — що грає (CoreAudio); пізніше «що спереду», «чи людина
  поруч» ([`surroundings/`](../../packages/heare-eyes/heare/surroundings/); нині лише «що
  грає»).
- **голос** — мікрофон і динамік, приглушення луни, кінець ходу, кивок
  ([`channels/voice/`](../../packages/heare-voice/heare/channels/voice/)).

## Контракт

Крім спільного контракту частини ([README.md](README.md) §4):

- **виконує справу** на прохання мозку — доносить `step` і результат;
- **ставить запитання дозволу** — мозок → людині → відповідь назад (`Desk`).

## Архітектура та поточний стан

- **`reach/runner.py`:** [`runner.py`](../../packages/heare-reach/heare/reach/runner.py) знаходить
  бінарник `omp` через `resolve()` / `detect()` (на `PATH` і в типових теках, яких бракує
  в мінімальному `PATH` `launchd`), ізолює дім агента в `~/.heare/machine/omp/`
  (`agent_home` / `agent_env`), переносить лише `.gitconfig` і `.ssh` та фільтрує змінні
  середовища; `executor_cwd` — типова тека `~/heare-work`.
- **Руки, голос і очі — окремі частини:** [`cli_hands.py`](../../packages/heare-cli-hands/heare/cli_hands.py),
  [`native_hands.py`](../../packages/heare-native-hands/heare/native_hands.py),
  [`voice.py`](../../packages/heare-voice/heare/voice.py),
  [`eyes.py`](../../packages/heare-eyes/heare/eyes.py): кожна реєструється через `part.live`,
  проходить схвалення і говорить із мозком по дроту. Очі шлють `note` — активний застосунок,
  простій, що грає.
- Мозок керує агентними руками через pull-чергу `/api/executor/*`, а прямими скілами
  нативних рук — через `/api/skills*` (`call`).
- **Наглядач (`heare-keeper`):** [`keeper.py`](../../packages/heare-keeper/heare/keeper.py) читає
  `~/.heare/machine/parts/*/heare.json`, запускає команди з `run`, перезапускає з backoff
  при падінні, паркує відхилені/забуті частини й зупиняє процес, коли маніфест прибрали.
  Один процес замість окремих команд; на macOS — дитина застосунку `heare.app`.
- **Стійкість запуску:** частина при старті тримає життєвий цикл через `part.live` — **чекає
  мозку** і перепідключається після його перезапуску, тож одночасний старт мозку й частин
  не валить їх. Падіння запиту посеред рестарту мозку — Г1 у [clock.md](../archive/history/clock.md).
- **Мак як віддалене тіло (`role = body`):** `install.sh --role body --url … --code …` пише
  `~/.heare/machine/machine_token` (`0600`) і `settings.url`; частини самі стукають у мозок
  за цією адресою й отримують власний токен. Застосунок `heare.app` має `Config.brainBase`
  жорстко `http://127.0.0.1:<api_port>`; коли мозок деінде (`role = body`), «Відкрити heare»
  відкриває `url` у типовому браузері, а не вбудовує сторінку.

## Локально й віддалено (Ф1 / Ф3)

- **Ф1 — працює:** мак — незалежний клієнт мозку за протоколом `forms`, як на одній
  машині (`role=all`), так і окремо.
- **Ф3 — працює:** мозок розгорнутий на сервері (Docker / Coolify, див. [../deploy.md](../deploy.md)),
  а машина з руками й голосом спарюється через `install.sh --role body --url … --code …`;
  частини самі стукають у мозок назовні й отримують окремий токен на кожну.

## Відкрите

- політика робочої теки агентів (`executor_cwd` / ізоляція через `git worktree`), щоб руки
  не писали в код самого `heare` без явної вказівки;
- **перший оберт петлі:** вказати виконавцю теку `heare` і дати йому змінити себе
  ([../vision.md](../vision.md)).
