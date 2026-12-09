# heare

macOS voice assistant: it listens, decides when to answer, and acts
through an agent (omp, over its stdio RPC) without blocking the
conversation.
The app is four distributions under `packages/` sharing one `heare`
namespace (`heare`, `heare-hands`, `heare-gateway`, `heare-voice`); the old app that
lived in `src/` was removed on 18 October 2026 and its last commit is
tagged `legacy-app`.

## THE APP (`packages/`, four distributions)

One core and five kinds of part: **input, output, model, memory,
executor** (`packages/heare/heare/core/forms.py`). A channel (voice, text) is an input,
an output, or both. `packages/heare/heare/api/server.py` builds the
door — the page, the events, the API the parts knock on.

HARD RULES:

- **The core imports only itself and the standard library.** No
  `aiohttp`, no `httpx`, no model SDK. The core's language is `Message`,
  `Port`, `Output`, `Executor` — everything else is a part.
- **A part imports only the core and itself.** Two parts never import
  each other. `packages/heare/heare/reactive/agent/` is not in
  `KNOW_EVERYTHING`: it imports only stdlib, third-party packages
  (`langchain*`, `langgraph`, `httpx`), `heare.core.*`,
  `heare.reactive.agent.*`, and `LEAVES` — never `heare.proactive`,
  `heare.reactive.tools`, `heare.memory`, `prompt/`, or `heare.api`.
  `tests/heare/test_dependencies.py` enforces these edges; run it after
  any import change.
- **1-file feature isolation (never sprawl features across `Core`, `api/server.py`, or `page.js`):**
  - **New model tool** → one file in `packages/heare/heare/reactive/tools/<name>.py` exporting `TOOLS: tuple[ToolSpec, ...]` (`spec.py`); `Toolbox` auto-discovers it.
  - **New machine/host capability** → a skill in `packages/heare-hands` via `part.live(..., skills=[...])` (auto-exposed as `mcp__<part>__<skill>`).
  - **New proactive drive** → a row in `packages/heare/heare/proactive/attention.py`, not a module. `attention.py` does not speak, does not know the store, and hands the model one sentence; only `proactive/` imports it (`tests/heare/test_engine_attention_shape.py`).
  - **New UI toggle, service action, or custom feature UI** → one file in `packages/heare/heare/features/<name>.py` exporting `build(brain, features)` (plus optional co-located `<name>.js` / `<name>.css` via `ui=` / `css=` on `Feature`); `build_features` auto-discovers it and `api/ui/features.js` mounts it without touching `Core`, `api/server.py`, or `page.js`.
  - **Page UI modules** → domain ES modules live under `packages/heare/heare/api/ui/*.js` sharing `ui/core.js` (`api`, `tr`, `on`/`emit`) and `ui/controls.js`; keep `page.js` as thin bootstrap.
- Import style: `from heare.core.conversation import Core` — always
  absolute, always the `heare.` prefix.

### LANGUAGE

- **What a model reads is English**: prompts, context blocks, part and
  skill descriptions, states, tool answers. Just write it in English.
- **What the person hears and sees goes through one catalog**: `_()` /
  `N_()` in Python, `tr()` / `data-t` in the pages, `tr()` in Swift; the key
  is the English line. Then `make i18n` and the Ukrainian in
  `packages/heare/heare/core/locale/uk/LC_MESSAGES/heare.po`.
- **The person's words are never translated**; «…» quotes them.
- `tests/heare/test_language_rule.py` fails on a word typed into the code,
  a marked line with no translation, a stale catalog. How and why:
  `docs/product/language.md`.

### THE RULE OF 2

When wiring a new capability, count the participants: one caller + one
implementation = the core calls it directly. If a third participant
needs it (a CLI, an agent, a second part), introduce the boundary —
protocol first, implementation second. Never abstract for one.

## Commands

```bash
uv sync
uv run heare-brain      # the brain, and the page on 127.0.0.1:9790
uv run heare-chat       # the conversation in a terminal
uv run heare-voice      # speech in, speech out

make test                         # the core against stand-ins: no network, no keys
make lint                         # ruff
make format                       # ruff format
make check                        # lint + test + panel-test + i18n-check (default check after code edits)
make quality                      # check + coverage + mypy typecheck (for core / heare-memory edits)

make live                         # check, then put this checkout live on this Mac and wait
make release V=x.y.z              # one version everywhere, a commit and a tag (pushes nothing)
make app                          # dist/heare.app and dist/heare.dmg, Python inside
make i18n                         # find marked lines, merge into the catalogs, compile
make prompt                       # the system prompt the running brain gives its model now
make rollback                     # the release before (TO=name for another)
make releases                     # what is kept; ● is live
make digest                       # what irritated this week, from the journal
```

Never copy files into the installed tools by hand: `make live` is the
update, and the release it leaves behind is the way back. Do not run
paid/network targets (`make eval-*`, `make fact-e2e`, `spine_live`)
unless explicitly asked.

## DELIVERING

Two tracks; start with the runbook at the top of `docs/deploy.md` — the
commands, where the tokens live, how to verify and how to roll back.

- **Clients** — a tag `vX.Y.Z` (`make release V=…`, then `git push origin
  main vX.Y.Z`) makes CI publish the two dmg, the APK, `install.sh`, the
  wheels and sums. The Mac app updates through its own `Updater` on the
  pult's word; a Linux body through `install.sh` or the keeper.
- **The server** — one image built from `docker/server.Dockerfile` (brain,
  keeper, native hands; the page ships inside it). `develop` builds
  `:dev` and deploys dev (`dev-brain.onelenyk.dev`); `main` builds `:stable`
  and `:sha-<commit>` and deploys prod (`brain.onelenyk.dev`) through
  Coolify. The deploy job pins the commit's `sha-…` tag, waits for the
  deployment, checks `/health` at the door and rolls back to the previous
  `sha-…` when it does not answer.

A container never installs into itself (`HEARE_NO_SELF_UPDATE`): change the
image, not the running container. The old systemd units on the mini-PC are
stopped and disabled, kept only as the way back.

A push that changes only documentation (`docs/**`, `**/*.md`) runs no CI and
deploys nothing; a tag always builds the client release.

Parts — separate processes that knock and wait for approval on the page:

```bash
uv run heare-cli-hands     # руки через агентний CLI (omp)
uv run heare-native-hands  # термінал на цій машині й тіла, без агента
uv run heare-bodies        # що вміють тіла; один скіл однієї частини
uv run heare-eyes
uv run heare-voice
uv run heare-chat
uv run heare-keeper     # наглядач: піднімає частини з ~/.heare/machine/parts
```

Tests marked `spine_live` leave the machine — the real recogniser, the real
model — and are excluded by default.

## WHERE TO LOOK

| Task | Location |
|---|---|
| Architecture & canonical definitions (stable core) | `docs/architecture.md`, `docs/architecture.html` |
| A spoken sentence becomes a reply | `packages/heare/heare/core/conversation.py` |
| The door: HTTP, events, page, parts registry | `packages/heare/heare/api/server.py`, `packages/heare/heare/api/page.html` |
| The canvas & timeline: what the model shows | `packages/heare/heare/api/timeline.py` |
| Hands: omp, over stdio RPC | `packages/heare-hands/heare/cli_hands.py`, `packages/heare-hands/heare/reach/omp.py`; `docs/product/omp.md`; the agent's way back (`show`) as a host tool (`set_host_tools`), no socket |
| Native hands: a terminal on this machine, no agent | `packages/heare-hands/heare/native_hands.py` (`run`, `read_file`, `list_dir`, `grep`) |
| Skills: what a part can do, calls with answers | `packages/heare/heare/api/skills.py`; protocol §6 |
| Hands' runner: which CLI, sign-in, models | `packages/heare-hands/heare/reach/runner.py` — the hands', never the brain's |
| How a part lives: knock, key, stream, reports, outliving the brain | `packages/heare/heare/part.py` — `part.live(about, work)`; every part uses it |
| Which parts the brain knows, trust, presence, who hears what | `packages/heare/heare/api/registry.py` |
| Gateway: external messaging bridges (Telegram, etc.) | `packages/heare-gateway/heare/gateway_cli.py`, `packages/heare-gateway/heare/gateway/` |
| Intents, reminders, moments, delivery (proactive loop) | `packages/heare/heare/proactive/` |
| Sleep: consolidation, daily review, reflection | `packages/heare/heare/sleep.py` |
| What presses, and how much: attention | `packages/heare/heare/proactive/attention.py`; `docs/architecture.md`, `docs/laws.md` |
| Machines: pairing and registry | `packages/heare/heare/api/machines.py`; `docs/product/machines.md` |
| What the agent sees and says: loop, prompt, language (reactive loop) | `packages/heare/heare/reactive/agent/`, `packages/heare/heare/reactive/agent/prompt/`; `docs/product/brain-v2.md` |
| What the model can call: self-describing `ToolSpec` tools (reactive loop) | `packages/heare/heare/reactive/tools/` (`spec.py`, `toolbox.py`) |
| Profile, journal, recall, memory CLI | `packages/heare/heare/memory/` |
| Delivering: branches, images, Coolify, rollback | `docs/deploy.md`, `.github/workflows/ci.yml`, `docker/server.Dockerfile`, `docker/entrypoint.sh` |
| A release on this Mac | `make live` (`scripts/live.py`); client releases `scripts/release.py`, `docs/product/delivery.md` |
| The plan & doc index | `docs/README.md`, `docs/architecture.md`, `docs/product/README.md`, `docs/product/next.md`, `docs/product/brain-v2.md`, `docs/product/omp.md`, `docs/product/memory.md` |
| Language: the catalog, the page words, the Mac's | `packages/heare/heare/core/i18n.py`, `packages/heare/heare/words.py`, `apps/mac/Sources/heare/Words.swift`; `docs/product/language.md` |
| What the voice knows of its body | `packages/heare/heare/reactive/agent/prompt/body.py`; `docs/product/voice-context.md` |
| The laws | `packages/heare/heare/laws.py`, `docs/laws.md` |

## WRITING CODE

Write Python the way it reads. Type hints on public functions; docstrings
only where the reason for a choice is not obvious — the code says what,
the docstring says why it is that way and not the other. No `Any` where a
real type exists. No `# type: ignore` without a reason in a comment beside
it.

## PLANS

Documentation in `docs/` is split into **Stable / Active / Archive** (see `docs/README.md`):

- **Stable core & contracts:** `docs/architecture.md` (canonical stable core & definitions), `docs/laws.md`, `docs/deploy.md`, and stable subsystem contracts in `docs/product/`. Keep them aligned when contracts, boundaries, or CLI behavior change.
- **Active plans & tracks:** `docs/product/next.md`, `docs/product/brain-v2.md`, `docs/product/omp.md`, `docs/product/observability.md`, `docs/product/delivery.md`, `docs/product/hands-machines.md`, `docs/product/mobile.md`.
- Before architectural or cross-module changes, check `docs/README.md`, `docs/architecture.md`, and the matching spec in `docs/product/`, plus any local `AGENTS.md` inside the directory you edit (`firmware/`, `docs/`).
- **Archive & history (frozen):** ignore `docs/archive/` (including `docs/archive/history/`), files marked «Історичний документ», `.omc/`, and `.sisyphus/` as sources of current truth. Session notes and drafts are not committed.

