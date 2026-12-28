"""The module catalogs must name every source module.

Source-only: generated clients copy the whole docs tree but only the selected
modules, so this check lives under scripts/ and is never copied into a client.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODULE_NAMES = sorted(path.parent.name for path in (ROOT / "apps").glob("*/manifest.py"))
CATALOGS = ("docs/modules.md", "docs/en/modules.md")


def documented_modules(text: str) -> set[str]:
    """Module names that open a table row, e.g. ``| `listings` | ... |``."""
    return set(re.findall(r"^\|\s*`([a-z][a-z0-9_]*)`\s*\|", text, flags=re.MULTILINE))


def test_source_catalog_has_manifests():
    assert {"core", "users", "notifications"} <= set(MODULE_NAMES)


@pytest.mark.parametrize("catalog", CATALOGS)
def test_every_manifest_module_has_a_catalog_row(catalog):
    documented = documented_modules((ROOT / catalog).read_text(encoding="utf-8"))
    missing = [name for name in MODULE_NAMES if name not in documented]
    assert not missing, (
        f"{catalog} has no table row for: {', '.join(missing)}. "
        "Add a row `| `<name>` | ... |` derived from apps/<name>/manifest.py."
    )


def test_documented_modules_parser_reads_only_row_names():
    text = "| `orders` | Orders | users | — |\nSee `ghost` and | `inline` mention.\n"
    assert documented_modules(text) == {"orders"}
