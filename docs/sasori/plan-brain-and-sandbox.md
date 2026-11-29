# План: Sasori як Мозок + Linux Docker-пісочниця

Цей документ фіксує остаточне бачення та план реалізації **Sasori** як автономного когнітивного ядра («Мозок»), що живе й тренується в ізольованій **Linux Docker-пісочниці** («тренувальне тіло») перед інтеграцією з `heare`.

---

## 1. Архітектурне бачення

### Sasori = Мозок (`sasori/core/` + `sasori/runtime/`)
- **Soul (`SoulEngine`)**:
  - `AffectState` — внутрішні стани (цікавість `curiosity`, нудьга `boredom`, задоволення `satisfaction`, самотність `loneliness`, напруга/терміновість).
  - `DesireEngine` — динамічні бажання, перемикання домінантного бажання та позначення застряглих цілей (`"bored"`), щоб агент не зациклювався на повторюваних діях.
  - `Gate` (`AttentionEngine`) — $0-фільтр уваги, який вирішує, чи варто витрачати LLM-токен на подію, тік або повідомлення.
- **Memory (`MemoryPort` / SQLite / pgvector)**:
  - Довготривалі факти, уроки, гібридний пошук, інваріанти (`pinned_invariants`), що не губляться при стисненні контексту.
- **`Playbook` quarantine (`candidate` → `verified`)**:
  - Нові правила потрапляють у карантин (`candidate` лише для свого домену) і просуваються до `verified` / `universal` тільки після доведеної ефективності (`wins >= 2`, `win_rate >= 0.65`).
- **`LangGraph` + `Context Compactor`**:
  - Стейт-машина з чекпоїнтером (`AsyncSqliteSaver` у `lite`, `AsyncPostgresSaver` у `cluster`), нативними `tool_calls`, `ToolGuard` та `compact_messages` без осиротілих `ToolMessage`.

### Linux Docker-пісочниця = тренувальне тіло (`docker/sasori-sandbox.*`)
- **Ізольована файлова система**: окремий том `/workspace` та не-root користувач `sasori`, без доступу до секретів хоста (`Zero-Credential Execution Sandbox`).
- **Середовище виконання**: Python 3.12, `pytest`, `ruff`, MCP-інструменти та `puppets` для безпечних експериментів і самоперевірки.
- **Brain Console на порту `8790`**: єдина веб-консоль (`/`, `/console`) та компактний Brain API (`/api/brain/*`) для спостереження за душею, афектами, бажаннями, бюджетом і керування серцебиттям.

---

## 2. Три етапи реалізації

### Крок 1: Душа й цикл росту (`sasori/core/soul.py`, `ProactiveAgent`)
- **Мета**: дати агенту внутрішню мотивацію, відчуття прогресу та захист від нескінченних повторів без зовнішніх LLM-викликів на кожному тіку.
- **Компоненти**:
  - `AffectState`, `DesireEngine`, `Gate`, `SoulEngine` у `sasori/core/soul.py` (0 зовнішніх залежностей — лише stdlib).
  - Інтеграція `SoulEngine` у `ProactiveAgent` (`agent.soul`, оновлення після `observe_outcome(...)`, скидання `loneliness` при зверненні користувача).
- **Критерій готовності**:
  - Повтор одного й того ж результату (`list_files` × 5) піднімає `boredom >= 0.5`, знижує `curiosity` та перемикає домінантне бажання (або позначає застрягле як `"bored"`).
  - Прогрес (`create_puppet`) підвищує `satisfaction` і знижує `boredom`.
  - `test_dependencies.py` підтверджує `0` зовнішніх імпортів у `sasori/core/`.

### Крок 2: Компактний Brain API, єдина консоль, Linux Docker-пісочниця
- **Мета**: зібрати чистий HTTP/SSE-інтерфейс Мозку й запустити його в окремому Linux-контейнері.
- **Компоненти**:
  - Компактний Brain API у `sasori/runtime/fastapi_app.py`:
    - `GET /`, `GET /console` — єдина Brain Console;
    - `GET /api/brain/state` — зріз `soul`, `affect`, `desires`, `budget`;
    - `POST /api/brain/perceive`, `POST /api/brain/tick`, `POST /api/brain/reset`, `POST /api/brain/heartbeat`.
  - Docker-пакування: `docker/sasori-sandbox.Dockerfile` і `docker/sasori-sandbox.compose.yml` (порт `127.0.0.1:8790:8790`, том `sasori_sandbox_data:/workspace`, healthcheck `/health`).
- **Критерій готовності**:
  - Усі ендпоїнти Brain API та консолі проходять `TestClient`-тести без OpenRouter.
  - Контейнер `sasori-brain-sandbox` піднімається однією командою `docker compose -f docker/sasori-sandbox.compose.yml up -d` і проходить `/health`.

### Крок 3: Тривале життя в пісочниці + місток до `heare`
- **Мета**: перевірити стабільність Мозку на довгих автономних сесіях у пісочниці й підготувати безпечний контракт підключення до `heare`.
- **Компоненти**:
  - Автономний heartbeat у `/workspace`: генерація й перевірка `puppets` через `pytest`/`ruff`, накопичення `Playbook` у карантині, авто-тюнінг `SelfConfig` та компакція контексту.
  - Місток до `heare`: експорт перевіреного стану (увага, бажання, пам'ять, події) через стандартизовані порти й HTTP/SSE-контракт без змішування кодових баз.
- **Критерій готовності**:
  - Тривалі прогони в Linux-пісочниці без деградації контексту, без витоків секретів і з відтворюваним відновленням стану після рестарту контейнера.
