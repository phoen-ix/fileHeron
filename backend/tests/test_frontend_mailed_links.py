"""A page a signed-out visitor can open changes nothing when it LOADS.

Mail link scanners (Microsoft 365, Proofpoint, Mimecast) open every link in a
mail and render the page in a real browser, scripts and all. Four pages acted
when they mounted - unsubscribe (`?off=`), confirm and cancel an email change,
verify an email - so the scanner did it for the recipient: on 2026-11-20 and
2026-11-26 a user was unsubscribed within 80 seconds of the mail going out.
Each now acts on a button (frontend/src/composables/useMailedLinkAction.ts).

Checked over EVERY public route in the router, not a list of today's pages:
for the route's view and every component it imports (transitively), the code
that runs at mount - `onMounted` / `onBeforeMount`, `watchEffect`, an immediate
`watch`, a call at the top level of the script - and every local function that
code reaches, may call no API function that sends anything but a GET. The verb
is read from the API module itself. A POST that only reads is declared below
with the reason, and a declaration nothing uses any more fails.

Out of sight: a call made inside a composable (`.ts`) rather than in a `.vue`
file. `useMailedLinkAction` is the one the four pages use, and it calls only
from `act`.
"""

from __future__ import annotations

import pathlib
import re

FRONTEND = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src"
ROUTER = FRONTEND / "router" / "index.ts"

# (file relative to src, API function) -> why a non-GET at mount is no change
ALLOWED: dict[tuple[str, str], str] = {
    ("views/PublicSecret.vue", "peekSecret"): (
        "POST only so the token stays out of the URL; reads the label, consumes no view (services/secret.py)"
    ),
    ("views/PublicSecretRequest.vue", "peekSecretRequest"): (
        "POST only so the token stays out of the URL; reads the request, answers nothing"
    ),
    ("views/NotFound.vue", "reportPage404"): ("the anonymous page-404 beacon: an error-log line, nothing of anyone's"),
}

_ROUTE = re.compile(r"\{\s*path:\s*'(?P<path>[^']+)'(?P<body>[^{}]*?meta:\s*\{(?P<meta>[^}]*)\})", re.S)
_COMPONENT = re.compile(r"import\('@/(views/[^']+\.vue)'\)")
# Reads the script blocks of the repo's own .vue files, nothing is filtered with it. Written to match the tag in
# any case and with anything before the closing bracket all the same: code scanning reads it as an HTML filter.
_SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script\b[^>]*>", re.S | re.I)
_VUE_IMPORT = re.compile(r"from\s+'@/((?:components|views)/[^']+\.vue)'")
_API_IMPORT = re.compile(r"import\s*(?:type\s*)?\{([^}]*)\}\s*from\s*'@/api/(\w+)'", re.S)
_VERB = re.compile(r"\.\s*(get|post|put|patch|delete)\s*[<(]")
# A request sent some way `_VERB` does not read: `api(...)`, `.request(`, `fetch(`.
_UNREADABLE_SEND = re.compile(r"\b(?:api|axios)\s*\(|\.\s*request\s*[<(]|\bfetch\s*\(")
_MOUNT_HOOK = re.compile(r"\b(onMounted|onBeforeMount|watchEffect|watch)\s*\(")
_CALL = re.compile(r"\b([A-Za-z_$][\w$]*)\b")
_OPEN, _CLOSE = "([{", ")]}"


def _skip(text: str, i: int) -> int:
    """Index just past the string or comment that starts at `i`, else `i`."""
    c = text[i]
    if c in "'\"`":
        j = i + 1
        while j < len(text) and text[j] != c:
            j += 2 if text[j] == "\\" else 1
        return j + 1
    if text.startswith("//", i):
        j = text.find("\n", i)
        return len(text) if j < 0 else j
    if text.startswith("/*", i):
        j = text.find("*/", i)
        return len(text) if j < 0 else j + 2
    return i


def _matching(text: str, start: int) -> int:
    """Index of the bracket closing the one at `start`."""
    depth, i = 0, start
    while i < len(text):
        j = _skip(text, i)
        if j != i:
            i = j
            continue
        if text[i] in _OPEN:
            depth += 1
        elif text[i] in _CLOSE:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise AssertionError("unbalanced brackets in a script block")


def _functions(script: str) -> dict[str, str]:
    """Local function name -> its source, declarations and arrow constants."""
    out: dict[str, str] = {}
    for m in re.finditer(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(", script):
        close = _matching(script, m.end() - 1)
        brace = script.find("{", close)
        if brace >= 0:
            out[m.group(1)] = script[brace : _matching(script, brace) + 1]
    for m in re.finditer(r"\bconst\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(", script):
        close = _matching(script, m.end() - 1)
        arrow = re.match(r"\s*(?::[^=]+)?=>\s*", script[close + 1 :])
        if not arrow:
            continue
        at = close + 1 + arrow.end()
        if at < len(script) and script[at] == "{":
            out[m.group(1)] = script[at : _matching(script, at) + 1]
        else:
            end = script.find("\n", at)
            out[m.group(1)] = script[at : len(script) if end < 0 else end]
    return out


def _top_level(script: str) -> str:
    """The script with every bracketed body blanked: what runs at setup itself."""
    out, depth, i = [], 0, 0
    while i < len(script):
        j = _skip(script, i)
        if j != i:
            i = j
            continue
        c = script[i]
        if c in _OPEN:
            depth += 1
            if depth == 1:
                out.append(c)
        elif c in _CLOSE:
            if depth == 1:
                out.append(c)
            depth -= 1
        elif depth == 0:
            out.append(c)
        i += 1
    return "".join(out)


def mount_time_calls(script: str) -> set[str]:
    """Every identifier the script's mount-time code can reach."""
    functions = _functions(script)
    roots: list[str] = []
    for m in _MOUNT_HOOK.finditer(script):
        call = script[m.end() - 1 : _matching(script, m.end() - 1) + 1]
        if m.group(1) != "watch" or re.search(r"immediate:\s*true", call):
            roots.append(call)
    # `load()` / `void load()` written straight into the setup script.
    top = _top_level(script)
    roots += [name for name in functions if re.search(rf"(?m)^\s*(?:void\s+|await\s+)?{re.escape(name)}\(", top)]

    seen: set[str] = set()
    queue = list(roots)
    while queue:
        code = queue.pop()
        for name in _CALL.findall(code):
            if name not in seen:
                seen.add(name)
                if name in functions:
                    queue.append(functions[name])
    return seen


def _scripts(path: pathlib.Path) -> str:
    return "\n".join(_SCRIPT.findall(path.read_text()))


def _api_imports(script: str) -> dict[str, tuple[str, str]]:
    """Local name -> (api module, exported name)."""
    out: dict[str, tuple[str, str]] = {}
    for names, module in _API_IMPORT.findall(script):
        for raw in names.split(","):
            part = raw.strip()
            if not part or part.startswith("type "):
                continue
            exported, _, local = part.partition(" as ")
            out[(local or exported).strip()] = (module, exported.strip())
    return out


def _verbs(module: str, name: str) -> set[str]:
    src = (FRONTEND / "api" / f"{module}.ts").read_text()
    m = re.search(rf"export\s+(?:async\s+)?function\s+{re.escape(name)}\s*[<(]", src) or re.search(
        rf"export\s+const\s+{re.escape(name)}\s*=", src
    )
    assert m, f"api/{module}.ts exports no `{name}` this scan can read"
    paren = src.index("(", m.end() - 1)
    brace = src.find("{", _matching(src, paren))
    body = src[brace : _matching(src, brace) + 1] if brace >= 0 else src[m.end() :]
    verbs = set(_VERB.findall(body))
    # No verb: a helper that sends nothing (`asEnvelope`) - unless it touches
    # the HTTP client in a way this scan cannot read, which must not pass.
    assert verbs or not _UNREADABLE_SEND.search(body), (
        f"api/{module}.ts::{name} sends a request this scan cannot classify"
    )
    return verbs


def _public_views() -> dict[str, list[str]]:
    """View file -> the public route paths that serve it."""
    out: dict[str, list[str]] = {}
    for m in _ROUTE.finditer(ROUTER.read_text()):
        if not re.search(r"public:\s*true", m.group("meta")):
            continue
        component = _COMPONENT.search(m.group("body"))
        if component:
            out.setdefault(component.group(1), []).append(m.group("path"))
    return out


def _with_components(view: str) -> list[str]:
    """The view and every .vue file it imports, transitively."""
    seen, queue = [], [view]
    while queue:
        rel = queue.pop()
        if rel in seen or not (FRONTEND / rel).is_file():
            continue
        seen.append(rel)
        queue += _VUE_IMPORT.findall(_scripts(FRONTEND / rel))
    return seen


def _mount_time_api_calls() -> dict[tuple[str, str], tuple[set[str], list[str]]]:
    """(file, api function) -> (its verbs, the public routes that load it)."""
    out: dict[tuple[str, str], tuple[set[str], list[str]]] = {}
    for view, routes in _public_views().items():
        for rel in _with_components(view):
            script = _scripts(FRONTEND / rel)
            imports = _api_imports(script)
            for local in mount_time_calls(script) & imports.keys():
                module, exported = imports[local]
                verbs = _verbs(module, exported)
                if verbs:
                    out[(rel, exported)] = (verbs, routes)
    return out


def test_the_scan_walks_the_public_pages():
    views = _public_views()
    assert "views/ManageNotifications.vue" in views and "views/EmailVerify.vue" in views, views
    assert len(views) >= 12, f"only {len(views)} public views found - the router pattern drifted"
    calls = _mount_time_api_calls()
    # A read it must see, with the verb read from the API module.
    assert calls.get(("views/ManageNotifications.vue", "fetchSubscriptions"), (set(), []))[0] == {"get"}, (
        "the scan no longer sees the manage page loading its preferences at mount"
    )


def test_the_scan_sees_each_shape_of_mount_time_call():
    inline = "onMounted(async () => { await confirmEmailChange({ token }) })"
    named = "async function load() { await a(); await unsubscribeCategory(t, c) }\nonMounted(load)"
    nested = (
        "async function apply(c) { await unsubscribeCategory(t, c) }\n"
        "async function load() { if (off) await apply(off) }\nonMounted(load)"
    )
    arrow = "const run = async () => { await verifyEmail({ token }) }\nonBeforeMount(run)"
    bare = "async function go() { await cancelEmailChange({ token }) }\nvoid go()"
    watched = "watch(token, async () => { await verifyEmail({ token }) }, { immediate: true })"
    for source, name in [
        (inline, "confirmEmailChange"),
        (named, "unsubscribeCategory"),
        (nested, "unsubscribeCategory"),
        (arrow, "verifyEmail"),
        (bare, "cancelEmailChange"),
        (watched, "verifyEmail"),
    ]:
        assert name in mount_time_calls(source), source

    on_click = "async function act() { await verifyEmail({ token }) }\nonMounted(() => { ready.value = true })"
    lazy_watch = "watch(token, async () => { await verifyEmail({ token }) })"
    for source in (on_click, lazy_watch):
        assert "verifyEmail" not in mount_time_calls(source), source


def test_no_public_page_changes_anything_when_it_loads():
    offences = {
        key: (sorted(verbs), routes)
        for key, (verbs, routes) in _mount_time_api_calls().items()
        if verbs != {"get"} and key not in ALLOWED
    }
    assert not offences, (
        "a page a signed-out visitor can open sends a state-changing request when "
        "it loads - a mail link scanner will send it for the recipient. Act on a "
        f"button instead (composables/useMailedLinkAction.ts): {offences}"
    )


def test_every_declared_exception_is_still_in_use():
    live = {key for key, (verbs, _) in _mount_time_api_calls().items() if verbs != {"get"}}
    stale = sorted(set(ALLOWED) - live)
    assert not stale, f"declared but no longer a mount-time non-GET call: {stale}"
