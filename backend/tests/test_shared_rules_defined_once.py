"""A rule two services share is defined in one of them and imported by the
other. Each of these had a second, identical copy (audit 2026-12, B3-13): the
secrets' distinct-source lock threshold beside the public-link one it says it
follows, the approver/policy id-list parser, and the recipient kinds reached
without an account. Raise one copy and the other stays behind.

Scans every module under app/, so a copy re-added anywhere fails, whatever its
leading underscore."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_APP = Path(__file__).resolve().parents[1] / "app"


def _definers(name: str) -> list[str]:
    out = []
    for path in sorted(_APP.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef) and node.name.lstrip("_") == name:
                out.append(path.stem)
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(t, ast.Name) and t.id.lstrip("_") == name for t in targets):
                    out.append(path.stem)
    return out


@pytest.mark.parametrize(
    "name, home",
    [
        ("MIN_DISTINCT_IPS_FOR_LOCK", "public_link"),
        ("parse_id_list", "policy_gate"),
        ("ANONYMOUS_KINDS", "secret"),
    ],
)
def test_the_rule_has_one_definition(name, home):
    assert _definers(name) == [home]
