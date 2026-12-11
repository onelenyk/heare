.PHONY: help brain chat voice keeper test bench eval-route eval-scouts panel-preview panel-test panel-smoke panel-deploy coverage voice-coverage typecheck lint format check quality eval-review eval-judge eval-voice latency fact-e2e clean app live rollback releases release soak e2e-dist prompt i18n i18n-check

help:
	@echo "heare — the app (heare/), the tests (tests/heare/)"
	@echo ""
	@echo "  make brain     - the brain, and the page on 127.0.0.1:9790"
	@echo "  make chat      - the conversation in a terminal"
	@echo "  make voice     - speech in, speech out"
	@echo "  make keeper    - the keeper: parts from ~/.heare/machine/parts, kept alive"
	@echo "  make test      - the core against stand-ins: no network, no keys"
	@echo "  make panel-test - the panel's pure modules on the host: no board"
	@echo "  make panel-smoke - identify the board and its OLED over USB"
	@echo "  make panel-deploy - firmware/esp32-c3 frozen into MicroPython, settings kept (PORT=...)"
	@echo "  make coverage  - test, with the coverage floor at 80%"
	@echo "  make typecheck - mypy over heare-memory"
	@echo "  make lint      - ruff"
	@echo "  make format    - ruff format"
	@echo "  make check     - lint + test + panel-test"
	@echo "  make quality   - check + coverage + typecheck"
	@echo "  make eval-review - live quality eval for the daily review (manual, paid)"
	@echo "  make eval-judge - live quality eval for the judge of actions (manual, paid)"
	@echo "  make eval-voice - live quality eval for the voice (manual, paid)"
	@echo "  make eval-scouts - live metrics for the scout fan-out and reviewer panel (manual, paid)"
	@echo "  make latency    - how long a voice turn takes, from the journal"
	@echo "  make fact-e2e  - live fact loop end to end (manual, paid)"
	@echo "  make clean     - caches and bytecode"
	@echo "  make app       - dist/heare.app and dist/heare.dmg: the menubar app, Python inside"
	@echo ""
	@echo "  make live      - check, then put this checkout live on this Mac and wait"
	@echo "  make rollback  - the release before the live one (TO=name for another)"
	@echo "  make releases  - the kept releases; ● is the live one"
	@echo "  make release V=x.y.z - one version everywhere, checked, committed, tagged here"

brain:
	uv run heare-brain

chat:
	uv run heare-chat

voice:
	uv run heare-voice

keeper:
	uv run heare-keeper

test:
	uv run pytest tests/heare -q

panel-test:
	uv run pytest tests/firmware -q

# The hands and the bodies on a bench: a real brain on a temporary home,
# native hands and virtual boards over 127.0.0.1, scripted models.
bench:
	uv run pytest tests/heare/test_e2e_mcp.py -v

# Which hands each phrase reaches, and how fast: the live heare, the real model.
eval-route:
	uv run python scripts/eval_route.py

# A scene as the panel would draw it, as a PNG, before it goes to the board.
OUT ?= scene.png
panel-preview:
	uv run python scripts/panel_preview.py '$(SCENE)' $(OUT)

panel-smoke:
	uvx mpremote run firmware/tools/probe.py

PORT ?= /dev/cu.usbmodem214201

# MicroPython with the panel's code frozen in (built in Docker), flashed below
# its files: settings and the part key stay. NOFLASH=1 only builds.
panel-deploy:
	uv run --no-project --with esptool --with littlefs-python \
		python scripts/panel_deploy.py $(if $(NOFLASH),,--port $(PORT)) $(if $(DEBUG),--debug)

coverage:
	uv run pytest tests/heare -q --cov=heare --cov-report=term-missing --cov-fail-under=80

voice-coverage:
	COVERAGE_FILE=.coverage.voice uv run coverage run --rcfile=scripts/voice_coverage.ini -m pytest tests/heare/test_voice_routing.py -q
	COVERAGE_FILE=.coverage.voice uv run coverage report --rcfile=scripts/voice_coverage.ini

typecheck:
	uv run mypy

lint:
	uv run ruff check packages/ tests/ firmware/

format:
	uv run ruff format packages/ tests/ firmware/

check: lint test panel-test i18n-check

quality: check coverage typecheck voice-coverage

# Not part of check: a real model, real keys, real cost. The quality gate
# for the daily review prompt.
eval-scouts:
	uv run python tests/eval/scout_metrics.py

eval-review:
	uv run python scripts/review_eval.py

eval-judge:
	uv run python scripts/judge_eval.py

# Not part of check: a real model, real keys, real cost. What the voice does
# with real phrases: the verbs it calls, what it says, how long.
eval-voice:
	uv run python scripts/voice_eval.py

# Whole talks as a recogniser hands them over: same terms as eval-voice.
eval-talk:
	uv run python scripts/voice_talk_eval.py

latency:
	uv run python scripts/voice_latency.py

# Read-only: what irritated the person this week, from the journal.
digest:
	uv run python scripts/digest.py

# Not part of check: two real model calls, real cost, a temporary state root.
fact-e2e:
	uv run python scripts/fact_e2e.py

clean:
	find . -type d -name "__pycache__" -prune -exec rm -rf {} +
	rm -rf .pytest_cache .ruff_cache

# A stranger's Mac: no uv, no terminal, no launchd plists.
app:
	sh apps/mac/build.sh

# The daily update on this Mac: never a red tree, and always a way back.
smoke:
	uv run --no-project python scripts/smoke.py

live: check
	uv run --no-project python scripts/live.py live

# Install, update and uninstall in a sandbox beside the live heare (dist/e2e).
e2e-dist:
	uv run --no-project python scripts/e2e_dist.py

# The person's lines: find what is marked with _(), merge into each
# language's catalog, compile. i18n-check fails when a uk line is missing.
LOCALE := packages/heare/heare/core/locale
i18n:
	PYTHONPATH=scripts uv run pybabel extract -F babel.cfg -o $(LOCALE)/heare.pot --no-location --no-wrap --omit-header -k _ -k N_ .
	@for l in uk en; do \
	  if [ -f $(LOCALE)/$$l/LC_MESSAGES/heare.po ]; then \
	    uv run pybabel update -i $(LOCALE)/heare.pot -d $(LOCALE) -D heare -l $$l --no-fuzzy-matching --no-wrap; \
	  else uv run pybabel init -i $(LOCALE)/heare.pot -d $(LOCALE) -D heare -l $$l --no-wrap; fi; \
	done
	uv run pybabel compile -d $(LOCALE) -D heare

i18n-check:
	uv run --no-project python scripts/i18n_check.py $(LOCALE)

# What the model reads every turn, from the brain that is running here.
prompt:
	uv run --no-project python scripts/prompt.py

soak:
	uv run --no-project python scripts/soak.py $(or $(N),1)

rollback:
	uv run --no-project python scripts/live.py rollback $(TO)

releases:
	uv run --no-project python scripts/live.py releases

# A public release: committed and tagged here, pushed by hand.
release:
	uv run --no-project python scripts/release.py $(V)
