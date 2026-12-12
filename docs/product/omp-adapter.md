# omp як кодувальний виконавець: адаптер замість форка

> Статус: активний проєктний документ. Дата: 11 грудня 2026.
> **Стан (12 грудня 2026):** гейт A пройдено (spike 3 сценарії + live-тест адаптера);
> v1 (`OmpWorker.run()` + диспетч у `run_worker`) і v2 (live `events`/`steer`/`interrupt`/`answer_form`,
> ask-релей) реалізовано; воркери в WorkLoop — фонові (оркестратор живий, тул `wait`).
> Контекст: [coworker.md](../archive/coworker.md) §3–§11 (omp як зовнішній виконавець),
> [multi-agent.md](multi-agent.md) (orchestrator/subagents), [hands.md](hands.md) (руки).

## 1. Проблема

heare будує власний кодувальний агент (`WorkLoop` + scout/reviewer/worker +
`jail` + merge gate), щоб бути «потужнішим за omp у кодингу». Але переписування
commodity (тул-протокол, path-jail, два журнали, власний provider-шар) — це
податок: omp його не платить, тому його зусилля йдуть на LSP/DAP/еволи, а
heare — на ремонт бюджет-дерева й jail-обходів. Підсумок: heare тонший за omp,
а не потужніший.

## 2. Рішення

**Не форк omp, а адаптер над його headless RPC** (`omp --mode rpc`). heare лишає
те, чого omp не має (голос, проактивність, памʼять, людський merge gate), а
кодинг віддає omp. Форк зайвий: він потрібен лише щоб міняти *середину* omp, а
ми хочемо її огорнути.

Чому RPC, а не форк:

- omp уже має headless RPC — перевірено живим прогіном у `coworker.md §11.1`:
  `get_state`, `set_todos`, `steer`, `follow_up`, `abort_and_prompt`,
  `set_*_mode`, `session_settled`.
- omp уже має approval-механіку (`coworker.md §3.4`): tier + grants, режими
  `always-ask` / `always-ask-cached` / `write` / `yolo`, `restrictedFolders`
  (питають завжди й не грантуються), headless `ask` = відмова.
- Форк = тягнути TUI/browser/computer-use + синхронізація апстріма + питання
  відкритості сорсу й ліцензії.

## 3. Де стоїть адаптер

Розʼєм — `run_worker` у `packages/heare/heare/reactive/agent/subagent.py`:

```text
in:  (settings, box, brief, repo)
out: AgentResult(patch, commit)
```

Агент усередині (зараз `AgentLoop` у worktree з `WorkspaceTools`) — деталь
реалізації. Адаптер замінює **лише цей внутрішній цикл**; оркестратор, бюджет,
resume, run-store, merge gate стоять вище й не знають, хто пише код.

`Task.executor` уже допускає `native | omp` (див. `multi-agent.md` §5.3), а
`coworker.md §9.2` уже називав адаптер `cli_hands` — цей документ робить його
конкретним контрактом.

## 4. Інтерфейс

```python
# один клас — один omp-процес на одну задачу в одному worktree
class OmpWorker:
    async def start(self, brief: TaskBrief, repo: Path) -> str: ...
        # spawn `omp --mode rpc --no-session --offline`, cwd=worktree
        # режим дозволів: "write" (v1) | "always-ask" (v2)
        # prompt = brief.prompt()

    async def events(self) -> AsyncIterator[Event]: ...
        # Event: delta | plan | step | tool_ask | result | settled
        # (мапує omp get_state / ask / session_settled у форму heare)

    async def steer(self, text: str) -> None: ...         # -> omp `steer`
    async def follow_up(self, text: str) -> None: ...     # -> omp `follow_up`
    async def interrupt(self) -> None: ...                # -> omp `abort_and_prompt`
    async def answer_ask(self, allow: bool) -> None: ...  # -> релей «так/ні»

    async def collect(self) -> AgentResult: ...           # diff+commit -> AgentResult
```

`run_worker` стає тонким розгалуженням:

```python
async def run_worker(settings, box, brief, repo, ...):
    if executor_for(brief) == "omp":
        return await _run_omp_worker(brief, repo, ...)   # <- адаптер
    return await _run_native_worker(settings, box, brief, repo, ...)
```

## 5. Стан-машина

```mermaid
stateDiagram-v2
  [*] --> running: start(brief, repo)
  running --> waiting_person: omp ask (тулу треба дозвіл)
  waiting_person --> running: answer_ask(так)
  waiting_person --> stopped: answer_ask(ні) / стоп
  running --> running: steer / follow_up
  running --> done: session_settled + результат
  running --> stopped: interrupt (стоп)
  done --> [*]
  stopped --> [*]
```

Стан `waiting_person` — це вже наявний механізм `Core._ask` (озвучити →
`Permission` → людина → `permit`). Таймаут, «стоп» посеред запиту, повторний
запит — усе вже написано в heare для частин (`ask_child`); адаптер його
**перевикористовує**, не пише заново.

## 6. Мапа heare ↔ omp

| heare (голос/сторінка) | omp RPC | Примітка |
|---|---|---|
| «можна запустити X?» (озвучити) | omp `ask` → адаптер тримає → `answer_ask` | v2; headless omp на ask = відмова, тому релей обовʼязковий |
| «фокусуйся на beta.py» | `steer` | вливається в поточний хід |
| «стоп» | `abort_and_prompt` | v2 |
| «продовж» | `follow_up` | v2 |
| план/крок на сторінці | `get_state` / `set_todos` | уже перевірено |
| «пора проактивно заговорити?» | `session_settled` + heare `settled` | межа «не мішати» |
| мерж (кінець) | **heare merge gate**, не omp | наш moat, лишається |

## 7. Два етапи

**v1 (мінімум)** — omp пише у worktree, людина каже «так/ні» **лише на картці
мержу**. Адаптер = `start` + `collect` + `AgentResult`. Без `ask`-релея: omp у
режимі `write` всередині ізольованого worktree, а єдиний людський чек — merge
gate, який уже є.

**v2 (повний голосовий цикл)** — релей omp-`ask` у голос + `steer` /
`abort_and_prompt` / `follow_up` + `session_settled`→проактивність. Це робить
адаптер «справжнім» голосовим кодувальним агентом; це найбільша частина
роботи, але вона зводиться до перевикористаного `Core._ask` і omp RPC.

## 8. Що лишається / що зникає

**Лишається:** `work.py` (оркестратор), бюджет/resume, `run_store.py`,
`merge_queue.py`, `Core._ask`, голос/проактивність/памʼять.

**Зникає (якщо omp стане єдиним виконавцем):** `jail.py` (path-jail),
`WorkspaceTools`/`ReadOnlyTools` (вʼю тулів для worker-а), частина
`ToolSpec`/`part.live`-проводки для кодингових скілів. Це *видалення*, не
написання.

## 9. Ризики

1. **RPC-версія.** Протокол багатший за використовуване; feature-detect, не
   хардкодити (`coworker.md §9.1`).
2. **Залежність від чужого RPC.** Триматись за публічний інтерфейс, не за
   внутрішності omp.
3. **Головний omp на сервері.** omp має жити headless у Coolify-контейнері з
   ключами; питання доставки/оновлення.
4. **Відкритість сорсу.** Для *форка* потрібен публічний сорс і ліцензія;
   для *адаптера* — ні, лише стабільний RPC.
5. **diff → `AgentResult`.** Точність збору змін omp у `patch`+`commit`, які
   змержить `merge gate`.

## 10. Spike

Перший крок — **spike, не продуктовий код** (за правилом `coworker.md §11.2`,
живе в `tests/eval/` або `scripts/`, видаляється після рішення):

- засіяна кодинг-задача в тимчасовому git-репо;
- один `omp --mode rpc` з `cwd=worktree`, режим `write`;
- перевірити: чи `collect()` дає `patch`+`commit`, які `MergeGate` змержить без
  змін.

Критерій: `collect()` віддає коректний диф + SHA, і `merge gate` приймає його.

## 11. Гейти рішень

| Гейт | Після | Питання | Рішення |
|---|---|---|---|
| A | spike | Чи omp у worktree віддає диф, який merge gate змержить? | **так — пройдено** (spike, 3 сценарії) |
| B | v1 | Чи потрібен голосовий ask/steer усередині задачі, а не лише merge gate? | **так — зроблено**: `ask`→`form`-релей, `steer`→живий оркестратор (фонові воркери), `interrupt`→`stop_run` |
| C | v2 | Чи голосовий `ask`/`steer`/`interrupt` через RPC працюють без зависань і таймаутів? | так — omp стає виконавцем; ні — повернутись до native |
