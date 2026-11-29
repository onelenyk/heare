# Iteration 5 — Master Architecture (`SasoriCore` + Production Stack)

Цей документ фіксує остаточну архітектуру після 4 ітерацій критики (`v1 → v2 → v3 → v4`).

---

## 1. Головний інваріант: `Pure Core, Pluggable Shell`

**`sasori/core/`** не імпортує `langgraph`, `fastapi`, `sqlalchemy`, `redis`, `mcp` чи `langfuse`.
Увесь когнітивний рушій працює через 4 порти в `sasori/core/ports.py`:

| Порт | Що робить | Local / Test реалізація | Production реалізація |
|---|---|---|---|
| `StateStorePort` | `Playbook`, `SelfConfig`, `TrustBook`, `Budget` | `LocalJsonStore` / `InMemory` | `PostgresStateStore` |
| `MemoryPort` | Факти, уроки, гібридний пошук | `SqliteMemoryAdapter` | `PgVectorMemoryAdapter` |
| `ToolPort` | Схеми й виклик тулзів + `ToolGuard` | `MiniWorld` / `DevSandbox` | `McpToolAdapter` (Zero-Cred Sandbox) |
| `TelemetryPort` | Події, трейси, `score` самопокращення | `EventBus` / `NoOp` | `LangfuseTelemetryAdapter` |

---

## 2. Два профілі розгортання (без змін у коді ядра)

1. **`Profile: lite` (Старт / Одиночний вузол)**
   - `FastAPI + SSE` + `LangGraph (AsyncSqliteSaver)` + `in-process asyncio background loop` + `LocalSqliteMemory` + `Langfuse Cloud (опційно)`.
   - Нуль зайвих контейнерів, миттєвий запуск і дебаг.
2. **`Profile: cluster` (Масштабування / Мультиворкер)**
   - `FastAPI + SSE` + `Redis (ARQ + Pub/Sub + Env Locks)` + `LangGraph (AsyncPostgresSaver)` + `PostgreSQL + pgvector` + `Langfuse`.

---

## 3. Фінальний граф `LangGraph` (8 вузлів)

```text
[Trigger: User / Peer / World Event / Cron]
      │
      ▼
1. attention_gate       ($0, sasori/core AttentionEngine + IntrinsicDrives)
      │ ──(silent / low urgency)──► [END]
      ▼ (active)
2. context_compactor    (стискає старі повідомлення; зберігає pinned_invariants!)
      │
      ▼
3. recall_and_playbook  (бере verified Playbook + TrustBook + MemoryPort.recall)
      │
      ▼
4. plan_llm             (native tool_calls + Langfuse Prompt Management)
      │
      ├──► 5. tool_guard_node  (BudgetTracker + Capability Allowlist + Anti-Loop)
      │          │ (blocked) ──► ToolMessage(error) ──► 4. plan_llm
      │          ▼ (allowed)
      │    6. sandbox_mcp_node (Zero-Credential execution + Env CAS version lock)
      │          └──► 4. plan_llm
      │
      ▼ (episode / turn complete)
7. reflect_and_tune     (SelfConfig EMA/rollback + Playbook candidate->verified)
      │
      ▼
8. telemetry_flush      (Redis Pub/Sub SSE + Langfuse trace & scores)
```

---

## 4. Захисні механізми (виправлення з v4)

1. **Zero-Credential Execution Sandbox**:
   - `puppets` та MCP shell/code тулзи запускаються в ізольованому середовищі з очищеним `env={}` (без `OPENROUTER_API_KEY`, `POSTGRES_DSN`, `LANGFUSE_SECRET_KEY`).
2. **Playbook Quarantine (`candidate` → `verified`)**:
   - Нові правила стартують як `candidate` (тільки для свого домену).
   - У `universal` потрапляють лише після `wins >= 2` і `win_rate >= 0.65`, що захищає інші задачі від шуму.
3. **Immutable `pinned_invariants`**:
   - Головна мета, заборони користувача та активні критичні помилки ніколи не губляться при `context_compactor`.
4. **Environment Concurrency (`CAS version` / `lock:env:{id}`)**:
   - Кілька агентів (Alpha, Beta, Gamma) мають незалежні `thread_id`, але зміни у спільний світ застосовуються атомарно через оптимістичне блокування або Room-актор.

---

## 5. План виконання і Definition of Done (DoD)

- **Фаза 1 (`sasori/core/ports.py`)**:
  - *DoD*: Усі 21+ існуючі тести зелені; `ProactiveAgent` працює через порти; `test_dependencies.py` підтверджує `0` зовнішніх імпортів у `sasori/core/`.
- **Фаза 2 (`Profile: lite` на FastAPI + LangGraph + SQLite)**:
  - *DoD*: `/world` і `/dev` працюють через FastAPI SSE + LangGraph native `tool_calls` (без regex-парсингу `action/arg`), фонові сесії переживають рестарт.
- **Фаза 3 (Zero-Cred Sandbox + MCP + Quarantine Playbook)**:
  - *DoD*: Підключено хоча б 1 реальний MCP-сервер; `create_puppet` виконується без доступу до секретів; тест доводить блокування `candidate` поганого правила перед потраплянням у `universal`.
- **Фаза 4 (`Profile: cluster`: Postgres/pgvector + Redis/ARQ + Langfuse)**:
  - *DoD*: `docker-compose up` піднімає кластер; мультиплеєрні сесії без гонок проходять через ARQ-воркери; у Langfuse видно трейси, ціну та криву `score`.
