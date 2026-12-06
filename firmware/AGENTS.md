# firmware (ESP32-C3 panel)

Rules for edits under `firmware/`:

- **MicroPython target:** `firmware/esp32-c3/` runs frozen on ESP32-C3 MicroPython (`docs/product/panel-screen.md`). Do not use CPython-only stdlib modules or heavy allocations.
- **Host tests:** run `make panel-test` (`uv run pytest tests/firmware -q`) after every change.
- **Visual check:** preview scenes on host with `make panel-preview SCENE=<name> OUT=scene.png` before flashing (`make panel-deploy`).
