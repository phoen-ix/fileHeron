"""The scan-guard page's number inputs carry their own min/max, a copy of the
bounds the PUT schema and the settings registry enforce (audit 2026-12, F3-15
follow-up). Nothing read both sides, so a widened bound in one place left the
page refusing (or offering) values the server decides otherwise. Read from the
page as it is: each `v-model.number="x"` input's min/max, followed through the
save payload's `key: x.value` to the schema field and the registry tunable."""

from __future__ import annotations

import pathlib
import re

from annotated_types import Ge, Le

from app.schemas.scan_guard import UpdateScanGuardSettingsRequest
from app.services import settings_registry

PAGE = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src" / "views" / "AdminSettingsScanGuard.vue"

_INPUT = re.compile(r'<input\s+v-model\.number="(\w+)"[^>]*?\bmin="(\d+)"[^>]*?\bmax="(\d+)"')
_PAYLOAD = re.compile(r"^\s*(\w+):\s*(\w+)\.value,?$", re.M)


def _page_bounds() -> dict[str, tuple[int, int]]:
    src = PAGE.read_text()
    by_var = {var: (int(lo), int(hi)) for var, lo, hi in _INPUT.findall(src)}
    key_of = {var: key for key, var in _PAYLOAD.findall(src)}
    assert set(by_var) <= set(key_of), f"inputs the save payload does not send: {set(by_var) - set(key_of)}"
    return {key_of[var]: bounds for var, bounds in by_var.items()}


def _schema_bounds(field: str) -> tuple[int, int]:
    meta = UpdateScanGuardSettingsRequest.model_fields[field].metadata
    ge = next(m.ge for m in meta if isinstance(m, Ge))
    le = next(m.le for m in meta if isinstance(m, Le))
    return int(ge), int(le)


def test_the_scan_guard_page_offers_the_bounds_the_server_enforces():
    page = _page_bounds()
    # Not vacuous: every bounded number the page edits was found.
    assert len(page) >= 10, page
    for key, bounds in page.items():
        assert bounds == _schema_bounds(key), f"{key}: page {bounds} vs schema {_schema_bounds(key)}"
        tunable = settings_registry.BY_KEY[f"scan_guard.{key}"]
        assert bounds == (tunable.min, tunable.max), f"{key}: page {bounds} vs registry {(tunable.min, tunable.max)}"
