"""Shared pieces of the end-to-end offline tests (standard library only, no network)."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.dont_write_bytecode = True
for extra in (ROOT / "template-dev" / "lib", ROOT / "scripts", ROOT / "scripts" / "lib"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import e2e_scenario  # noqa: E402
import gh_scan  # noqa: E402

SCENARIO = ROOT / "template-dev" / "e2e" / "scenario.toml"
GRAMMAR = ROOT / "template-dev" / "e2e" / "gh-grammar.toml"

# Documentation-style values for the placeholders of a run; the real ones are typed at prompts in the platform repository's script.
VALUES = {
    "owner": "example-owner",
    "approver_login": "example-approver",
    "approver_id": "4242",
    "machine_login": "example-machine",
}


def scenario():
    return e2e_scenario.load(SCENARIO)


def grammar():
    return gh_scan.load_grammar(GRAMMAR)


def copy_values(data):
    """The values of the first copy: `version` is the scenario's own `copy.first_version`, so the edit and the tag cannot drift apart."""
    return {**VALUES, "version": data["copy"]["first_version"]}


def release_values(data):
    return {**VALUES, "version": data["release"]["version"]}
