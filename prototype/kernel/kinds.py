"""Loading kind files: NAME, CONTRACT, SECTION, FORM, check, attach."""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

CONTRACT_VERSION = 1
FORMS = ("list", "map", "single")


@dataclass(frozen=True)
class Kind:
    name: str
    contract: int
    section: str
    form: str
    check: Callable[[Any], Any]
    attach: Callable[[Any, Any], None]
    path: Path


def _load_module(path: Path, index: int) -> Any:
    spec = importlib.util.spec_from_file_location(f"_kind_{index}_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load kind {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_kinds(directory: Path) -> dict[str, Kind]:
    kinds: dict[str, Kind] = {}
    for index, path in enumerate(sorted(Path(directory).glob("*.py"))):
        if path.name.startswith("_"):
            continue
        module = _load_module(path, index)
        name = str(getattr(module, "NAME", ""))
        contract = int(getattr(module, "CONTRACT", 0))
        section = str(getattr(module, "SECTION", ""))
        form = str(getattr(module, "FORM", "list"))
        check = getattr(module, "check", None)
        attach = getattr(module, "attach", None)
        if not name or not section:
            raise ValueError(f"{path.name}: NAME and SECTION are required")
        if contract != CONTRACT_VERSION:
            raise ValueError(f"{path.name}: contract {contract} != {CONTRACT_VERSION}")
        if form not in FORMS:
            raise ValueError(f"{path.name}: form must be one of {FORMS}")
        if not callable(check) or not callable(attach):
            raise ValueError(f"{path.name}: check and attach must be callable")
        if section in kinds:
            raise ValueError(
                f"section {section!r} claimed by {kinds[section].path.name} and {path.name}"
            )
        kinds[section] = Kind(name, contract, section, form, check, attach, path)
    return kinds
