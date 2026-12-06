# Мозок

*Зовнішній і структурний контракт мозку (`heare-brain` + `heare-hub` + `heare-core`). Канонічні межі 14 пакетів описані в [../architecture.md](../architecture.md), активна еволюція когнітивного ядра — у [brain-v2.md](brain-v2.md), огляд продукту — у [README.md](README.md).*

## Роль

Єдиний вирішувач системи: те, що памʼятає, ухвалює рішення, планує дії й веде розмову. Мозок сам не виконує локального GPU-інференсу, розпізнавання чи синтезу мови — моделі й аудіосервіси працюють зовні, тому процес мозку легкий і працює як на десктопі, так і на міні-сервері.

## Що тримає

- **памʼять** — єдине SQLite-сховище (`heare-memory`: `heare.db`, профіль, типізовані факти, журнал) спільне для всіх тіл.
- **розмову** — ядро (`heare-core`: поточний хід і дві черги — від людини, що перебиває все, і тиха черга від решти джерел) та реактивний контур ([`reactive/`](../../packages/heare-brain/heare/reactive/)).
- **справи** — `Task` (`running` · `done` · `failed` · `stopped`) зі згодою (`allowed`), `Permission` (запит «так/ні») і `Question` (уточнення від виконавця посеред роботи).
- **проактивність і сон** — [`proactive/`](../../packages/heare-brain/heare/proactive/) (`Attention`, двофазний `Engine`, `MergeGate`, `Critic`, `Intents`) та [`sleep.py`](../../packages/heare-brain/heare/sleep.py) (фонова консолідація, щоденний огляд памʼяті й рефлексія).
- **стан** — журнал подій і знімок: `phase`, `parts`, `tasks`, `permission`, `question`, `approval`, `around` ([`core/state.py`](../../packages/heare-core/heare/core/state.py)).
- **канвас і стрічку** — те, що мозок показує людині: html-картки й артефакти в стрічці сесії ([`api/timeline.py`](../../packages/heare-hub/heare/api/timeline.py); `/api/canvas*` — сумісний шар). Це **вміст, не частина**: сторінка є лише екраном, а ручне редагування записується назад через двері (`POST /api/canvas/put`) і синхронізується між відкритими вікнами.

## Форми й контракти ядра

У [`core/forms.py`](../../packages/heare-core/heare/core/forms.py) зафіксовані пʼять форм частин — **`Input`**, **`Output`**, **`Model`**, **`Memory`**, **`Executor`** — та внутрішні й межові контракти:

- `Port` — усе, що вхід передає в ядро;
- `Surface` — поверхня прямого показу для моделі й стрічки (реалізація на боці дверей — [`api/timeline.py`](../../packages/heare-hub/heare/api/timeline.py));
- `Tools` — каталог інструментів поза ядром;
- `Desk` — інтерфейс кроків, дозволів і запитань для виконавця (клієнтська реалізація на дроті — [`hand.py`](../../packages/heare-core/heare/hand.py));
- `Gate` і `Delegator` — оцінка ризику дій та маршрутизація/підсумки справ.

Ядро (`heare.core`) не знає, що стоїть за цими протоколами: мікрофон, конкретний LLM-провайдер чи `omp`.

## Зовнішній контракт (через двері)

Усі зовнішні взаємодії проходять через двері [`heare-hub`](../../packages/heare-hub/heare/api/) (деталі схем — у [protocol.md](protocol.md)):

- **від частини в ядро:** `started` · `heard(Message)` · `nothing` · `note(key, value)` · `overheard` · `said_over` через `/api/input*` у `forms.Port`;
- **частині від мозку:** потік подій `GET /api/events` (SSE) — шматки відповіді (`reply`), завершення (`said`), керування виводом (`paused`/`resumed`/`stopped`), події стану (`State.emit`), команди важелям (`control`) і виклики скілів (`call`);
- **рукам (pull-черга):** `/api/executor/*` (`claim`, `step`, `permit`, `ask`, `result`, `show`) з адресацією за `pid` (`<channel>@<machine>`).

## Склад процесу та межі

Процес мозку ([`brain.py`](../../packages/heare-brain/heare/brain.py), CLI `heare-brain`: `run`, `code`, `review`, `backup`, `restore`, `unpair`) збирає чотири шари:

- **[`heare-core`](../../packages/heare-core/heare/core/)** — чиста мова розмови й форми протоколу (імпортує лише себе та stdlib);
- **[`heare-hub`](../../packages/heare-hub/heare/api/)** — HTTP-двері (`server.py`), SSE, реєстр частин (`registry.py`), автентифікація й видача тимчасових ключів (`auth.py`, `grants.py`), пульт, машини й бекапи (без логіки розмови й без імпорту частин);
- **[`heare-memory`](../../packages/heare-memory/heare/memory/)** — єдине SQLite-сховище, FTS5-пошук, факти, профіль і журнал;
- **[`heare-brain`](../../packages/heare-brain/heare/)** — когнітивна збірка: [`reactive/`](../../packages/heare-brain/heare/reactive/) (тонкий LangGraph-агент, `Toolbox`, `Router`, системний промпт, мовні правила), [`proactive/`](../../packages/heare-brain/heare/proactive/) (`Attention`, `Engine`, `MergeGate`, `Critic`, `Intents`) та [`sleep.py`](../../packages/heare-brain/heare/sleep.py). Деталі еволюції цього шару — у [brain-v2.md](brain-v2.md).

Частини (`heare-voice`, `heare-eyes`, `heare-cli-hands`, `heare-native-hands`, `heare-chat`, `heare-gateway`, `heare-sources`) підключаються ззовні як окремі процеси. Мозок не тримає дочірніх процесів частин і не імпортує їх; межі автоматично охороняє [`test_dependencies.py`](../../tests/heare/test_dependencies.py).

## Розгортання, довіра й стан

- **Запуск:** локально на машині власника (`role=all` або `brain`) або в серверному контейнері ([`docker/server.Dockerfile`](../../docker/server.Dockerfile), [`docker/compose.yaml`](../../docker/compose.yaml)) через Coolify за Cloudflare Access — див. [../deploy.md](../deploy.md).
- **Довіра й присутність:** [`registry.py`](../../packages/heare-hub/heare/api/registry.py) тримає довіру за ключем (`~/.heare/machine/parts.json`), схвалення людиною, відбитки токенів частин (`part_tokens.json`, лише SHA-256) і присутність за відкритими SSE-потоками. Після перезапуску мозку частини й сторінки перепідключаються самостійно.
- **Спостережуваність:** `/api/state` і `/api/system` віддають версію пакета, коміт (з робочої копії) й аптайм; кожна частина при стукові повідомляє версію і час старту, а реєстр рахує перезапуски (`restarts`) на частину.

