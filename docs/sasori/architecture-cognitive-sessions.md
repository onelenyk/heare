# Sasori — Cognitive Sessions: Master, Responsibilities, Workers, and Qualitative Merge Gate

> Статус: дизайн, узгоджений після 4-стороннього аудиту (Критик, Інженер, Пам'ять/Самість, Протокол).
> Доповнює та еволюціонує `architecture-two-layer.md`, `architecture-mind-acts.md`,
> `architecture-two-loops.md` і `architecture-multi-loop.md`.

## Ідея

Уся когнітивна система побудована з одного універсального примітива — **Сесії** (`SessionSpec`), підключеної до спільного простору **`CognitiveHub`** (журнал подій `L` + факторизований стан `S`).

Різниця між процесами не в «природі», а в **ролі, масштабі часу та праві на вихід**:

1. **`Master`** (рівно 1) — голос, живий діалог із людиною, воля, постановка задач. Строго **append-only** + **Rollover**. Ніколи не блокується довгою роботою.
2. **`Responsibility`** (`Self`, `Relationship`, `World`) — повільні довгоживучі сесії, що тримають еволюцію своєї сфери й підтримують актуальний зріз у `S`.
3. **`Worker`** (`0..N`, динамічні) — руки в світі (`shell`, код, тести, пошук). Живуть на час задачі (`until_done`) і пишуть у `L`.
4. **`Spectrum`** (постійні `Monitor`, `Critic`, `Memory`, `Drive` або динамічні лінзи на кшталт `Security`) — спостерігають за траєкторією в `L` і мовчать (`SILENT`), поки не мають якісного сигналу (`SPEAK`).

---

## 1. Контракт Сесії та `CognitiveHub`

```text
SessionSpec:
  id:       str
  role:     "master" | "responsibility" | "worker" | "spectrum"
  wake_on:  list[Trigger]        # user_msg | on_event | every_N_events | on_idle
  reads:    list[str]            # проєкція P_i(S) + вікно журналу L
  writes:   str                  # єдиний дозволений вихід ("dialogue" | "world/shell" | "state:self" | "impulse" ...)
  ttl:      "permanent" | "until_done" | Duration
```

### Канал вгору: Журнал подій `L` (`chronicle.jsonl`, append-only)
Усі реальні події пишуться в єдиний хронологічний лог:
- `UserMessage`, `MasterReply`;
- `WorkerSpawned`, `WorkerProgress`, `WorkerFinished`, `WorkerBlocked`;
- `StateUpdated(factor, rev)`;
- `MasterRollover(segment_id, epoch)`.

### Канал вниз: Факторизований Стан `S` (Write-Slices + CAS)
$$S = S_{\text{self}} \times S_{\text{rel}} \times S_{\text{world}} \times S_{\text{umwelt}}$$

| Фактор | Єдиний власник (`writes`) | Що тримає | Як оновлюється |
|---|---|---|---|
| `S_self` | `Self` | `constitution_ref` (L0), `voice_exemplars` (3–5 дослівних реплік), `temperament` (L1, $\Delta \le 0.03$), `will`, `open_tensions`, `self_promises` (з `chronicle_ref`), `identity_narrative` | Асинхронно: на значущому уроці, конфлікті волі, перед `Rollover` або у `STILLNESS` |
| `S_rel` | `Relationship` | `person_id`, `live_quotes` (2–4 дослівні цитати людини «…»), `shared_ground`, `relational_stance`, `open_loops`, `friction_patterns` | Асинхронно: після завершеного діалогу або фідбеку |
| `S_world` | `World` | `active_threads`, `workspace_frontier` (файли, гілка, тести), `recent_outcomes` | Асинхронно: на `WorkerFinished` або кожні N змін |
| `S_umwelt` | `Monitor` (детермінований) | фізика моменту: активні воркери, падіння тестів, петлі, час тиші, бюджет, `IdentityDriftGuard` | Щотик / кожні 5 с |

Кожен слайс має версію `rev`; `CognitiveHub` приймає `patch` лише з `expected_rev` (оптимістичний CAS, без silent last-write-wins).

---

## 2. `Master`-сесія: строго `Append-Only` + `Rollover`

`Master` ніколи не мутує минулі повідомлення (`RemoveMessage` не використовується) і не змінює `system` prompt на ходу.

### Анатомія сегмента $H_k$
1. **`P_static` (System Prompt — байт-в-байт незмінний):**
   - закони (`laws.py`), стиль голосу, фіксований порядок тулів (`spawn_worker`, `cancel_worker`, `attach_spectrum`);
   - контракт каналів: `[human]` / звичайний `user` — мова людини; `[inner ...]` — внутрішній сигнал (ніколи не папужити вголос; при `expect_speech=false` відповідати токеном `SILENT`).
   - дає **100% KV/prompt cache** на префіксі.
2. **`[handoff]` (перше повідомлення нового сегмента $k > 0$):**
   - зрізи $(s_{\text{self}}, s_{\text{rel}}, s_{\text{world}})$ — включно з дослівними `voice_exemplars` і `live_quotes` (проти «робота з резюме»);
   - список `active_workers` (щоб не губити обіцяні відповіді при rollover);
   - останні 4–6 дослівних реплік діалогу + `handoff_thought` від 1-ї особи.
3. **Хвіст сегмента:**
   - звичайні репліки `user` ↔ `assistant` (плюс `assistant: SILENT`, який залишається в історії для чергування ролей, але не йде в TTS/юзеру);
   - рідкісні телеграфні `[inner]`-повідомлення (лише `fact:`, `delta:`, `ask:`, без привітань).

### Протокол `Rollover` ($H_k \to H_{k+1}$)
Спрацьовує лише при перевищенні бюджету сегмента **І** коли `Master` у паузі (`idle`):
1. `Self` / `Relationship` / `World` дожувають актуальний хвіст `L`.
2. Старий сегмент $H_k$ закривається недоторканим.
3. Інкрементується `BrainSession.seq` (новий `thread_id`) та `epoch`, і відкривається $H_{k+1} = P_{\text{static}} \cdot \mathrm{Handoff}(S, \mathrm{tail}_r(H_k))$.

---

## 3. Якісний `Merge Gate` (без скалярного `urgency`)

Фонові сесії (`Spectrum`, `Responsibility`) повертають **не число**, а типізований вердикт (`LoopVerdict`):
- **`SILENT`** ($\varepsilon$ — нуль токенів у хвіст `Master`);
- **`SPEAK(kind, text, patch, based_on_epoch, origin, cause_event_id)`**, де `kind ∈ {"risk", "context", "urge"}`.

Щоб прибити «синдром корисного асистента» і змусити спектри мовчати у 80%+ випадків:
- інверсія ролі в `P_static` спектра (*«ти мовчазний фільтр, за замовчуванням `SILENT`»*);
- **First-Token Commitment** (вихід починається з `SILENT` або `SIGNAL:`);
- 3-кроковий бар'єр (Новизна + Терміновість + Впевненість $\ge 0.85$) та 4:1 few-shot приклади на користь `SILENT`.

### Детерміновані запобіжники в `Merge Gate`
1. **`epoch`-фільтр (проти TOCTOU):** `SPEAK` із застарілим `based_on_epoch` відкидається до виклику `Master`.
2. **Причинний фільтр (проти Echo Chamber):** роль `X` не допускається до `Master`, якщо тригернулась на подію в `L`, породжену її ж попереднім `[inner]` у поточному `epoch` (без нової зовнішньої події від юзера або `Worker`).
3. **Фільтрація за фазою `Master`** ($\Phi \in \{\text{dialogue}, \text{busy}, \text{idle}\}$):
   - `dialogue` / `busy` → `risk`, критичний `worker_result`, релевантний `context`; `urge` не перебиває.
   - `idle` → `risk`, `worker_result`, `context`, `urge`.
4. **Максимум 1 `[inner]` на turn `Master`:** пріоритет `risk > worker_result > context > urge`. Кілька дозволених сигналів зливаються в один телеграфний `[inner]`-блок; решта оновлює лише $S$ без запису в хвіст.
5. **Анти-буфер `urge` та гальмо в тиші:**
   - замість черги `urge` — **1–2 слоти `urge_slot` з TTL** (новий або замінює/зливається, або відхиляється);
   - **state machine тиші:** `idle_open` → (після 1 проактивної ініціативи) → `idle_cooldown` (блокує `urge`/`context` до наступної дії юзера, пропускаючи тільки `risk`).

---

## 4. Неблокуючі `Workers`

1. Коли задача потребує `shell` / коду / пошуку (>2 с), `Master` викликає `spawn_worker(goal, reply_expected)` і **в тому ж ході** відповідає людині без очікування.
2. `Worker` працює в ізольованій фоновій сесії та пише `WorkerProgress` / `WorkerFinished` / `WorkerBlocked` у `L`.
3. `worker_result` із `reply_expected=True` іде окремим пріоритетним каналом (не тоне в буфері `urge`), щоб людина гарантовано отримала обіцяну відповідь.

---

## 5. Пам'ять і захист від дрейфу ідентичності

- **Двоконтурна пам'ять:**
  - швидкий детермінований **`ContextGraph`** (`plan-v8`: PPR + Fan Effect, `< 5 мс` щотик з якорів `S_world`, `S_rel`, `S_self`);
  - повільний **`MemoryLoop`** у фоні / `STILLNESS` (інтерпретація `L`, Deep Recall через SQLite FTS, консолідація та pruning).
- **Проти дрейфу `S_self`:**
  - `L0` незмінне (сама `Self` не має туди запису);
  - **заборона «резюме від резюме»**: `identity_narrative` перезбирається з першоджерел (`L0` + закріплені факти + `chronicle_ref`);
  - **`Identity Drift Guard`** у `MonitorLoop` (евклідовий дрейф темпераменту, штампи канцеляриту, безпідставні обіцянки без `chronicle_ref`);
  - баги в коді б'ють по `S_world` / `S_umwelt`, але не змінюють особистість `S_self`.

---

## 6. Математична модель

- **Факторизований стан:** $S = S_{\text{self}} \times S_{\text{rel}} \times S_{\text{world}} \times S_{\text{umwelt}}$ (ортогональні write-slices).
- **Три масштаби часу:** $f_{\text{master}} \gg f_{\text{worker}} \gg f_{\text{resp}}$.
- **Append-only потік + достатня статистика:**
  $$H_{k,t+1} = H_{k,t} \cdot m_t \quad (\text{SILENT} = \varepsilon), \qquad H_{k+1,0} = P_{\text{static}} \cdot \mathrm{Handoff}\big(S,\, \mathrm{tail}_r(H_{k,T})\big)$$
- **Неблокування:** час відповіді `Master` не залежить від $f_{\text{worker}}$ та $f_{\text{resp}}$.
- **Узгодженість ($E(s) \equiv 0$):** усі сесії читають один журнал `L`, і кожен фактор $S_i$ має одного автора.

---

## 7. План міграції з поточного `v2/sasori` (`6659e52`)

1. **Крок 1 — `LoopVerdict` і `Merge Gate` (`monitor.py`, `fastapi_app.py`):** замінити скалярний `Candidate(urgency)` / `should_commit` на `SILENT | SPEAK(kind, text, patch)` + `merge_verdict` з `epoch`, `cause_event_id`, фазовим фільтром і лімітом 1 `[inner]` на turn.
2. **Крок 2 — Неблокуючі `Workers` (`graph.py`, `delegation.py`):** винести `shell` і `delegate` із синхронного `_sandbox_exec_node` у фоновий `dispatch` (`job_id` + черга `worker_result`).
3. **Крок 3 — `Master` Append-Only + `Rollover` (`graph.py`, `brain_sessions.py`, `proactive.py`):** замінити `RemoveMessage`-мутації в `_context_compactor` на `Rollover` через `BrainSession.seq` + `[handoff]`; прибрати місток `_VolitionDecision → set_will` і дублюючий `ProactiveAgent.step`.
4. **Крок 4 — Розведення `session.lock` + `ResponsibilityLoop` (`fastapi_app.py`, `brain_sessions.py`):** прибрати утримання `session.lock` на час мережевих LLM-викликів (короткий read-snapshot + короткий CAS-commit) і підключити повільні сесії `Self` / `Relationship` / `World`.
