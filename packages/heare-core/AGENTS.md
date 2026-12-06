# heare-core

Rules for edits under `packages/heare-core/`:

- **Core purity (`heare/core/`):** import only `heare.core.*` and Python stdlib. No `aiohttp`, `httpx`, LangChain, model SDKs, or other `heare.*` packages.
- **Core size cap:** total line count under `heare/core/` must stay `<= CORE_LINES` in `tests/heare/test_dependencies.py`. Do not move part logic into `core`.
- **Leaf / helper modules (`heare/*.py` outside `core/`):** keep imports limited to stdlib, `heare.core.*`, `LEAVES`, and self. Only `LEAVES` modules (`keys`, `laws`, `providers`, `hand`, `words`, `wire`, `logs`, `tokens`) may be imported by other parts.
- **Language rule:** model-facing strings are English; user-facing strings go through `_()` / `N_()` (then `make i18n` to update `locale/uk/LC_MESSAGES/heare.po`).
- **Verify:** `uv run pytest tests/heare/test_dependencies.py tests/heare/test_language_rule.py -q` and `make check`.
