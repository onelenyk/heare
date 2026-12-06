# heare-brain

Rules for edits under `packages/heare-brain/`:

- **Spec:** read `docs/architecture.md`, `docs/laws.md`, `docs/product/brain-v2.md`, and `docs/product/brain.md` before changing the reactive graph, tools, or proactive pulse.
- **`reactive/agent/` isolation (`tests/heare/test_dependencies.py`):** `heare.reactive.agent` is **not** in `KNOW_EVERYTHING`. Import only stdlib, third-party libs (`langchain*`, `langgraph`, `httpx`), `heare.core.*`, `heare.reactive.agent.*`, and `LEAVES` — never `heare.proactive`, `heare.reactive.tools`, `heare.memory`, `prompt/`, or `heare.api`. Wire `Tools` from `brain.py`.
- **`attention.py` shape (`tests/heare/test_engine_attention_shape.py`):** only `heare.proactive.*` may import `attention.py`; keep its `PUBLIC` API and `ATTENTION_LINES` cap intact; add new drives as rows in the table, not new modules.
- **Rule of 2 & language:** avoid abstractions for a single implementation; keep prompts, nudges, and tool schemas/outputs in English (`test_language_rule.py`).
- **Verify:** `make check` (`make quality` if touching `heare-memory` or `heare-core`). Never run paid `make eval-*` targets unless asked.
