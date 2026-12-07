"""Lists and limits the SPA keeps its own copy of, read against the backend.

Each SPA copy carried a "mirrors / keep in sync with services/..." comment and
no test read both sides (audit 2026-12, B2-13 / F1-09 / F2-21), so a change on
one side shipped green:

- the preview allowlist (`utils/preview.ts`): a type added to
  `services/preview.py` never got a Preview button, a type dropped there kept
  one the server answers 415 PREVIEW_UNSUPPORTED for;
- the landing routes (`composables/useEffectiveLanding.ts`, which the Account
  picker now builds its options from): a route the PATCH accepts that the SPA
  can neither offer nor resolve;
- the secret limits (`utils/secretLimits.ts`): the three secret forms would let
  through a passphrase or a text the API answers 422 for, or block one it
  accepts. The backend holds the same numbers as Field limits on every schema
  that takes a secret's text or passphrase, so those are read too.
"""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import annotated_types
import pytest
from pydantic import BaseModel

from app.schemas import secret as secret_schemas
from app.schemas import secret_request as secret_request_schemas
from app.services import account_prefs
from app.services import preview as preview_svc
from app.services import secret as secret_svc

_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"

pytestmark = pytest.mark.skipif(not _SRC.is_dir(), reason="frontend/ is not present in this checkout")


def _ts(rel: str) -> str:
    return (_SRC / rel).read_text(encoding="utf-8")


def _quoted(block: str) -> list[str]:
    return re.findall(r"'([^']+)'", block)


def _ts_int(src: str, name: str) -> int:
    m = re.search(rf"export const {name} = ([0-9_]+);", src)
    assert m, f"{name} not found - the regex rotted"
    return int(m.group(1).replace("_", ""))


# --- preview allowlist ---------------------------------------------------------


def test_the_spa_previews_exactly_the_image_types_the_server_serves_inline():
    src = _ts("utils/preview.ts")
    m = re.search(r"const PREVIEWABLE_IMAGE_TYPES = \[(.*?)\];", src, re.S)
    assert m, "PREVIEWABLE_IMAGE_TYPES not found in utils/preview.ts - the regex rotted"
    spa = _quoted(m.group(1))
    assert len(spa) >= 2, spa  # anti-vacuity
    assert set(spa) == set(preview_svc.PREVIEWABLE_IMAGE_TYPES)
    for mime in spa:
        assert preview_svc.preview_kind(mime) == "image"


def test_the_spa_treats_pdf_and_text_as_the_server_does():
    src = _ts("utils/preview.ts")
    pdf = re.search(r"if \(mime === '([^']+)'\) return 'pdf';", src)
    assert pdf, "the pdf rule in utils/preview.ts moved - the regex rotted"
    assert pdf.group(1) == preview_svc.PDF_TYPE
    assert preview_svc.preview_kind(pdf.group(1)) == "pdf"
    text = re.search(r"if \(mime\.startsWith\('([^']+)'\)\) return 'text';", src)
    assert text, "the text rule in utils/preview.ts moved - the regex rotted"
    assert preview_svc.preview_kind(text.group(1) + "x-anything") == "text"


# --- landing routes -----------------------------------------------------------


def _spa_landing_routes() -> list[str]:
    src = _ts("composables/useEffectiveLanding.ts")
    m = re.search(r"export const ALLOWED_LANDING_ROUTES = \[(.*?)\] as const;", src, re.S)
    assert m, "ALLOWED_LANDING_ROUTES not found in useEffectiveLanding.ts - the regex rotted"
    return _quoted(m.group(1))


def test_the_spa_offers_and_resolves_exactly_the_landing_routes_the_server_accepts():
    spa = _spa_landing_routes()
    assert len(spa) >= 3, spa
    assert len(spa) == len(set(spa))
    assert set(spa) == set(account_prefs.ALLOWED_LANDING_ROUTES)


def test_the_account_picker_builds_its_options_from_that_list():
    """Account.vue hard-coded the five options a third time."""
    src = _ts("views/Account.vue")
    assert "ALLOWED_LANDING_ROUTES" in src
    for name in _spa_landing_routes():
        assert f'value="{name}"' not in src, f"Account.vue hard-codes the {name!r} option again"


@pytest.mark.parametrize("locale", ["en", "de"])
def test_every_landing_label_exists(locale):
    """`$t(LANDING_LABEL_KEYS[name])` is not a static key, so the i18n scan
    cannot see a typo in the map."""
    src = _ts("composables/useEffectiveLanding.ts")
    m = re.search(r"LANDING_LABEL_KEYS: Record<LandingRouteName, string> = \{(.*?)\};", src, re.S)
    assert m, "LANDING_LABEL_KEYS not found - the regex rotted"
    keys = [k for k in _quoted(m.group(1)) if k.startswith("account.landing.")]
    assert len(keys) == len(_spa_landing_routes())
    landing = json.loads((_SRC / "i18n" / "locales" / f"{locale}.json").read_text(encoding="utf-8"))["account"][
        "landing"
    ]
    assert [k for k in keys if k.removeprefix("account.landing.") not in landing] == []


# --- secret limits ------------------------------------------------------------


def _schema_bounds(field: str, kind: type) -> list[tuple[str, int]]:
    """(model, bound) for every model in the two secret schema modules whose
    `field` carries a `kind` (MinLen / MaxLen) constraint."""
    attr = "min_length" if kind is annotated_types.MinLen else "max_length"
    out = []
    for mod in (secret_schemas, secret_request_schemas):
        for name, cls in inspect.getmembers(mod, inspect.isclass):
            if not issubclass(cls, BaseModel) or cls.__module__ != mod.__name__ or field not in cls.model_fields:
                continue
            for meta in cls.model_fields[field].metadata:
                if isinstance(meta, kind):
                    out.append((name, getattr(meta, attr)))
    return out


def test_the_secret_forms_cap_the_text_where_the_server_does():
    spa = _ts_int(_ts("utils/secretLimits.ts"), "MAX_CONTENT_CHARS")
    assert spa == secret_svc.MAX_CONTENT_CHARS
    bounds = _schema_bounds("content", annotated_types.MaxLen)
    # create, answer, public answer
    assert len(bounds) >= 3, bounds
    assert [(m, b) for m, b in bounds if b != spa] == []


def test_the_secret_forms_ask_for_the_passphrase_length_the_server_does():
    spa = _ts_int(_ts("utils/secretLimits.ts"), "MIN_PASSPHRASE_CHARS")
    bounds = _schema_bounds("passphrase", annotated_types.MinLen)
    # create secret, create request, answer, public answer
    assert len(bounds) >= 4, bounds
    assert [(m, b) for m, b in bounds if b != spa] == []


def test_no_secret_form_keeps_its_own_copy_of_the_limits():
    for rel in ("views/SecretCreate.vue", "views/SecretRequestCreate.vue", "components/SecretAnswerForm.vue"):
        src = _ts(rel)
        assert "@/utils/secretLimits" in src, rel
        assert not re.search(r"\b10_?000\b|MIN_PASSPHRASE\s*=|MAX_CONTENT\s*=", src), rel


def test_the_fallback_limits_are_the_servers_shipped_defaults(db):
    """`DEFAULT_SECRET_LIMITS` is what the forms use before `/me` carries the
    instance's limits: the server's shipped defaults, read from what
    `secret.limits` answers on an untouched instance - not a third copy."""
    m = re.search(r"export const DEFAULT_SECRET_LIMITS: \w+ = \{(.*?)\};", _ts("utils/secretLimits.ts"), re.S)
    assert m, "DEFAULT_SECRET_LIMITS not found - the regex rotted"
    spa = {
        k: (v.strip("'") if v.startswith("'") else int(v)) for k, v in re.findall(r"(\w+): ('[^']*'|\d+)", m.group(1))
    }
    lim = secret_svc.limits(db)
    server = {k: getattr(lim, k) for k in spa}
    assert len(spa) == 5, spa
    assert spa == server
