# Sasori v8 — Context Activation Graph Plan (PPR + Dynamic Tool Activation + Synaptic Pruning)

> **Мета:** замінити плоске набивання контексту і статичний список тулів на **Граф Активації Контексту (`ContextGraph`)** у `Pure Core` (`0` зовнішніх залежностей), де файли, факти про користувача, задачі, події **та самі тулзи** живуть як вузли єдиного зваженого графа з **Personalized PageRank (Spreading Activation)**, **правилом Хебба** та **синаптичним прунінгом у `STILLNESS`**.

---

## 1. Математична модель (`Pure Core`: `sasori/core/context_graph.py`)

### 1.1 Структура графа `G = (V, E)`
Кожен вузол `v ∈ V` має фіксований тип (`NodeKind`) для запобігання хаосу:
- `tool` — інструменти середовища / MCP / `heare` (`write_file`, `run_script`, `run_tests`, `record_journal`, …)
- `file` — файли воркспейсу (`tools/draw_tree.py`, `expr_eval.py`, …)
- `task` — активні та завершені задачі, виклики, мультизадачні нитки (`TaskThread`)
- `fact` — знання про користувача (`UserModel`), уроки, записи журналу
- `concept` — ключові поняття/теги (`svg`, `pytest`, `parsing`, `voice`, `calendar`, …)

Кожне ребро `(u, v) ∈ E` має:
- `relation: str` (`uses_tool`, `depends_on`, `mentions`, `belongs_to`, `solved_by`, `failed_with`, `user_pref`)
- `weight: float ∈ (0, 1]`
- `last_activated_ts: float`

### 1.2 Поширення активації (Personalized PageRank + Fan Effect)
За стартовим вектором якорів `\mathbf{s}` (поточна Воля `V_t`, повідомлення користувача, остання помилка, активний файл) обчислюється нормована матриця переходів `P = D^{-1} W` (природний *Fan Effect* — «шумні хаби» з великим степенем ділять свою активацію і не забивають контекст):

$$\mathbf{a}^{(k+1)} = (1 - \gamma)\,\mathbf{s} + \gamma\,P^\top \mathbf{a}^{(k)}, \qquad \gamma = 0.55, \quad k = 1..4$$

* **Збіжність:** спектральний радіус `\rho(\gamma P^\top) = \gamma < 1` гарантує єдину нерухому точку й похибку `< 10%` уже за `4` ітерації (`< 1 мс` на `2 000+` вузлах у чистому Python).

### 1.3 Навчання та забування (Hebbian Reinforcement + Decay)
* **Правило Хебба (при успішній дії `ok=True`):** ребра між активними якорями та використаним тулом/файлом підсилюються:
  $$w_{uv} \leftarrow \min\big(1.0,\; w_{uv} + \eta\,(1 - w_{uv})\big), \qquad \eta = 0.18$$
* **Штраф при провалі / нерелевантності (`ok=False`):**
  $$w_{uv} \leftarrow \max\big(0.01,\; w_{uv} \cdot 0.85\big)$$
* **Експоненційне затухання (як у `heare/attention.py`):**
  $$w_{uv}(t) = w_{uv}(t_0)\cdot 2^{-\Delta t / T_{1/2}}$$

### 1.4 Синаптичний прунінг у `STILLNESS` (Справжній цифровий сон)
Під час консолідації (`STILLNESS` / `sleep_consolidated`):
1. Застосовується часовий decay до всіх ребер.
2. Видаляються ребра з `weight < 0.05` (`PRUNE_THRESHOLD`).
3. Для кожного вузла зберігається не більше `MAX_EDGES_PER_NODE = 16` найсильніших ребер (захист від «спагеті»-графа).
4. Ізольовані застарілі вузли-епізоди архівуються (крім `tool` та закріплених `fact` про користувача).

---

## 2. Гібридна схема контексту для LLM (Prompt-Cache Friendly)

Щоб **зберегти Prompt Caching (60–90% економії `input_tokens`)** і водночас мати динамічний граф:

1. **Блок 1 — Стабільний префікс (`SystemMessage`, незмінний між тіками → кешується!):**
   - Ідентичність Sasori, 5 універсальних режимів (`EXPLORE / BUILD / STABILIZE / CONNECT / STILLNESS`), незмінні правила.
   - **Базові завжди-доступні тулзи (`CORE_TOOLS`, 5 шт.):** `set_will`, `read_file`, `write_file`, `inspect_habitat`, `recall`.
2. **Блок 2 — Динамічний зріз Графа Активації (вставляється в поточний `HumanMessage`, не ламає кеш префікса!):**
   - `Digital Umwelt` (5 відчуттів + поточна Воля + `J_cycle`).
   - **Активований підграф (`top-8` вузлів `file`/`fact`/`task`):** компактний текст зв'язків (`[0.84] tools/draw_tree.py --(mentions)--> svg`).
   - **Динамічно активовані спеціалізовані тулзи (`top-6` вузлів `tool`):** підмішуються в `bind_tools` разом із `CORE_TOOLS` (замість передачі всіх 30–100 тулів із зовнішніх MCP/`heare`!).
3. **Блок 3 — Короткий лінійний хвіст:** останні `4–6` повідомлень поточного діалогу/дебагу.

---

## 3. Поетапний план реалізації (4 фази)

### Фаза 1 — `Pure Core` (`sasori/core/context_graph.py`)
- [ ] Створити `GraphNode`, `GraphEdge`, `ContextGraph` (`0` зовнішніх імпортів — тільки `math`, `re`, `time`, `dataclasses`, `pathlib`, `StateStorePort`).
- [ ] Реалізувати:
  - `upsert_node()`, `link()`, `reinforce_hebbian()`, `penalize_edge()`.
  - `extract_anchors(text, active_files, will_mode, last_error) -> dict[str, float]` (гібридний екстрактор якорів із точних імен, тегів і підготовленим портом для майбутнього embedding-ретривера).
  - `activate(anchors, *, gamma=0.55, steps=4) -> dict[str, float]` (нормований PPR із Fan Effect).
  - `select_context(anchors, *, max_nodes=8, max_tools=6) -> ContextSlice`.
  - `prune_synapses(now_ts, half_life_s, min_weight=0.05, max_deg=16) -> PruneStats`.
- [ ] Підключити `self.context_graph = ContextGraph(...)` у `ProactiveAgent` (`sasori/core/proactive.py`).

### Фаза 2 — Математичні докази та бенчмарк (`sasori/tests/test_context_graph_math.py`)
- [ ] **Proof 1 (Збіжність PPR):** `\max_v |a^{(k+1)}(v) - a^{(k)}(v)|` монотонно спадає і `< 0.02` за 6 ітерацій.
- [ ] **Proof 2 (Fan Effect):** «шумний хаб» зі 100 ребрами програє вузькому 2-кроковому специфічному зв'язку.
- [ ] **Proof 3 (Динамічна активація тулів):** якір `svg / draw` активує `run_script` і `write_file`, але не активує нерелевантні тулзи.
- [ ] **Proof 4 (Синаптичний прунінг):** після decay + `prune_synapses()` степінь кожного вузла `≤ MAX_EDGES_PER_NODE`, слабкі ребра видалені, `tool`-вузли збережені.
- [ ] **Proof 5 (Продуктивність):** 4 ітерації PPR на графі з `1 000` вузлів і `5 000` ребер виконуються за `< 15 мс`.

### Фаза 3 — Інтеграція в `LangGraphAgentRunner` (`sasori/runtime/graph.py`)
- [ ] Перенести мінливі блоки (`Umwelt`, `ContextSlice`) з `SystemMessage` у поточний `HumanMessage` для **Prompt Caching** стабільного префікса.
- [ ] У `_build_lc_tools`: біндити `CORE_TOOLS` + активовані графом `top-M` спеціалізованих тулів (із можливістю `inspect_habitat` / `recall` підняти будь-який інший тул).
- [ ] У `_sandbox_exec_node`: автоматично оновлювати ребра графа (файл ↔ задача ↔ використаний тул ↔ результат `ok/fail` за Хеббом).
- [ ] У `STILLNESS` / `sleep_consolidated`: викликати `context_graph.prune_synapses()`.

### Фаза 4 — Візуалізація в Консолі UI та підготовка до «Колба + Тіло (`heare`)»
- [ ] Експонувати `context_graph.snapshot()` (`nodes_count`, `edges_count`, `top_activated`, `pruned_last_sleep`) у `/api/brain/state`.
- [ ] Додати в `console.html` / `console.js` компактний блок **Active Context Subgraph** (які вузли й тулзи «засвітилися» на поточному тіку).
- [ ] Зробити універсальний адаптер `ContextGraph` для зовнішніх `skills` (MCP та `heare/api/skills.py`), щоб при підключенні 30–100 реальних скілів `heare` у контекст потрапляли лише 5–8 потрібних зараз.

---

## 4. Критерії успіху (вимірювані метрики)
1. **Швидкість графа:** `< 5 мс` на 1 тік для реальної сесії (`< 15 мс` на 1 000 вузлів).
2. **Економія токенів:** зниження `input_tokens` на **30–50%** (за рахунок стабільного кешованого `SystemMessage` + динамічного відбору тулів).
3. **Асоціативна точність:** агент підтягує пов'язані файли/факти за 2 кроки зв'язку без ручного `recall`.
4. **Чистота ядра:** `test_dependencies.py` підтверджує `0` зовнішніх імпортів у `sasori/core/`.
