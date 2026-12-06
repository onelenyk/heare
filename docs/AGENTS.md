# docs

Rules for edits under `docs/`:

- **Entry point & buckets:** `docs/README.md` indexes three buckets:
  - **Stable core & contracts:** `docs/architecture.md` (canonical stable core & definitions), `docs/laws.md`, `docs/deploy.md`, and stable subsystem specs in `docs/product/`.
  - **Active plans & tracks:** `docs/product/next.md`, `docs/product/brain-v2.md`, `docs/product/omp.md` (plus the other active tracks in `docs/README.md`).
  - **Frozen history:** `docs/archive/` (including `docs/archive/history/`) and files marked «Історичний документ».
- **Do not rewrite history:** leave `docs/archive/` and files marked «Історичний документ» untouched unless explicitly asked to archive or clean up.
- **Language:** write `docs/` guides and product specs in Ukrainian.
- **Sync with code:** update `docs/architecture.md` or the matching `docs/product/*.md` (and root `AGENTS.md` if top-level architecture, packages, or commands change) in the same change as code edits.
- **CI note:** pushes modifying only `docs/**` or `**/*.md` skip CI/deploy.
