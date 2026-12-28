"""Semantic assertions on the edge config that no linter can express.

`nginx -t` (now in the infra-lint CI job) catches syntax and directive context.
It cannot catch any of these, which are all about what the config MEANS:

nginx-3   without `real_ip`, this container only ever sees the docker bridge
          gateway, so `limit_req_zone $binary_remote_addr` was ONE GLOBAL
          5 r/s bucket rather than per-IP - a single scanner could exhaust the
          scanner throttle for the entire internet - and the `X-Real-IP` handed
          to the backend was the gateway too.
nginx-13  a location-level `add_header` DISCARDS every add_header inherited
          from the server block. /assets/ and /fonts/ each declared a
          Cache-Control and thereby silently dropped all three security
          headers - a trap this same file documents 90 lines further down for
          /index.html, and then falls into twice above it.
nginx-12  `return 200` builds the response before `add_header` runs, and
          Content-Type is not one of the headers add_header replaces, so
          /healthz emitted it twice.
nginx-4   the file's own comment claimed access_log was off for /api and
          /uploads. It was not, so signed `?dt=` download tokens and
          /api/public/<token> paths were written to a json-file log.
docker-9  an upstream written as a literal hostname is resolved ONCE, at config
          load. `docker compose up -d backend` on its own therefore left this
          container proxying to an address nothing answers on - and, worse, an
          unresolvable upstream at STARTUP makes nginx refuse to boot at all, so
          a tusd that is slow to come up took the entire SPA down with it.
files-9   client_max_body_size was pinned at 110m to "match
          MAX_DIRECT_UPLOAD_BYTES", which is an admin-tunable value: raising it
          in the UI changed nothing except that the refusal came from nginx as a
          bare 413 with no error envelope.
fe-xss-5  the SPA shipped with no CSP, justified in a comment by Element Plus -
          removed two releases earlier.

From the 2026-07-30 audit.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

CONF = Path(__file__).resolve().parents[3] / "docker" / "frontend" / "nginx.conf"


def _strip_comments(text: str) -> str:
    """Comments mention directives by name. Matching on raw text made the test
    flag /healthz for an `add_header` that only appears in the comment
    explaining why it was removed."""
    return "\n".join(re.sub(r"#.*$", "", ln) for ln in text.splitlines())


@pytest.fixture(scope="module")
def conf() -> str:
    """The config as nginx sees it: each `include /etc/nginx/snippets/<f>;` is
    replaced by that snippet's text (docker/frontend/snippets/, copied there by
    the frontend Dockerfile), so every check below reads what is in force."""
    text = CONF.read_text(encoding="utf-8")

    def _inline(m: re.Match) -> str:
        return (CONF.parent / "snippets" / m.group(1)).read_text(encoding="utf-8")

    text = re.sub(r"include /etc/nginx/snippets/([\w.-]+);", _inline, text)
    return _strip_comments(text)


def _location_blocks(text: str) -> dict[str, str]:
    """Crude but sufficient: split on `location <match> {` and brace-count to
    the matching close. The file has no nested blocks inside a location."""
    out: dict[str, str] = {}
    for m in re.finditer(r"location\s+([^\{]+?)\s*\{", text):
        name = m.group(1).strip()
        depth, i = 1, m.end()
        while i < len(text) and depth:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        out[name] = text[m.end() : i]
    return out


def test_the_parser_finds_the_blocks():
    """If this ever returns nothing, every assertion below passes for free."""
    assert len(_location_blocks(_strip_comments(CONF.read_text(encoding="utf-8")))) >= 6


# --- nginx-3 ----------------------------------------------------------------


def test_real_client_ip_is_resolved(conf):
    assert "real_ip_header X-Forwarded-For;" in conf, (
        "without real_ip the rate-limit zone keys on the docker bridge gateway"
    )
    assert re.search(r"set_real_ip_from\s+\S+;", conf)


def test_real_ip_recursion_is_off(conf):
    """Traefik overwrites rather than appends XFF, so the single value it sends
    is the trustworthy one. Recursion would walk past a genuine RFC1918 client
    on a VPN and misattribute it."""
    assert "real_ip_recursive off;" in conf


def test_trusted_sources_are_not_the_whole_internet(conf):
    """Nothing outside the compose network can reach this listener, so there is
    no reason to accept a forwarded header from anywhere."""
    assert "set_real_ip_from 0.0.0.0/0" not in conf


def test_the_probe_zone_still_keys_per_ip(conf):
    assert "limit_req_zone $binary_remote_addr zone=probe" in conf


# --- nginx-13 ---------------------------------------------------------------

_SECURITY_HEADERS = (
    "X-Frame-Options",
    "X-Content-Type-Options",
    "Referrer-Policy",
)


def test_every_location_that_sets_a_header_resets_the_security_set(conf):
    """The inheritance trap, asserted exhaustively rather than for the two
    blocks that happened to be reported. Any future location that adds a header
    and forgets the set fails here."""
    offenders = []
    for name, body in _location_blocks(conf).items():
        if "add_header" not in body:
            continue
        missing = [h for h in _SECURITY_HEADERS if h not in body]
        if missing:
            offenders.append(f"{name}: missing {missing}")
    assert not offenders, (
        "location blocks declare add_header and thereby drop the server-level security headers: " + "; ".join(offenders)
    )


def test_the_server_block_still_declares_them(conf):
    """Control: the per-location copies are a workaround for inheritance, not a
    replacement for the default."""
    # Up to the first location BLOCK, not the first occurrence of the word -
    # "see the bait locations below" appears in a comment far earlier.
    server_level = re.split(r"location\s+[^\{]+\{", conf, maxsplit=1)[0]
    for h in _SECURITY_HEADERS:
        assert h in server_level


# --- nginx-12 ---------------------------------------------------------------


def test_healthz_sets_content_type_once(conf):
    body = _location_blocks(conf)["= /healthz"]
    assert "default_type text/plain;" in body
    assert "add_header Content-Type" not in body, "two Content-Type headers"


# --- nginx-4 ----------------------------------------------------------------


@pytest.mark.parametrize("loc", ["/api/", "/uploads/"])
def test_token_bearing_routes_do_not_log_request_lines(conf, loc):
    """`?dt=` signed download tokens and /api/public/<token> both live in the
    request line."""
    assert "access_log off;" in _location_blocks(conf)[loc]


# --- docker-9 ---------------------------------------------------------------


def test_upstreams_are_resolved_per_request(conf):
    """A literal hostname in proxy_pass is resolved once and cached for the life
    of the worker; a variable forces a lookup per request."""
    assert "resolver 127.0.0.11" in conf, "no resolver, so no re-resolution"
    literal = re.findall(r"proxy_pass\s+http://(?!\$)([a-z]+):", conf)
    assert not literal, f"these upstreams are pinned at startup: {set(literal)}"


def test_every_proxy_pass_carries_the_request_uri(conf):
    """Naming the upstream through a variable disables proxy_pass's implicit URI
    handling. Forgetting $request_uri sends every request to `/`."""
    targets = re.findall(r"proxy_pass\s+(http://\$[^;]+);", conf)
    assert targets, "no proxy_pass names its upstream through a variable any more - nothing was checked"
    for target in targets:
        assert "$request_uri" in target, target


# --- files-9 ----------------------------------------------------------------


def test_the_api_body_cap_is_above_the_tunable_ceiling(conf):
    """The BACKEND must be what enforces the direct-upload limit, so that
    exceeding it produces the standard error envelope rather than a bare nginx
    413 the SPA cannot explain."""
    body = _location_blocks(conf)["/api/"]
    m = re.search(r"client_max_body_size\s+(\d+)m;", body)
    assert m, "the /api/ body cap is gone; nginx defaults to 1 MB"
    assert int(m.group(1)) >= 512, (
        f"{m.group(1)}m is at or near the admin-tunable ceiling; raising "
        "MAX_DIRECT_UPLOAD_BYTES would 413 at the edge instead"
    )


def test_the_api_path_streams_rather_than_spooling_downloads(conf):
    """Downloads through nginx's /api/ were buffered into temp files in the
    frontend container; only an operator routing everything via :8080 hits it."""
    assert "proxy_buffering off;" in _location_blocks(conf)["/api/"]


def test_the_tus_path_stays_uncapped(conf):
    """Control: resumable uploads run to ~30 GB and must never be capped here."""
    assert "client_max_body_size 0;" in _location_blocks(conf)["/uploads/"]


def test_the_tus_path_passes_only_the_tus_methods(conf):
    """tusd answers GET /uploads/<id> with the bytes received so far, unscanned
    and unapproved, to anyone holding the URL (B2-01). Nothing in the product
    sends a GET there, so the edge refuses every method tus does not use, as
    defence in depth beside tusd's own -disable-download."""
    body = _location_blocks(conf)["/uploads/"]
    m = re.search(r"limit_except\s+([A-Z ]+?)\s*\{\s*deny\s+all;\s*\}", body)
    assert m, "the /uploads/ location passes every method to tusd"
    assert set(m.group(1).split()) == {"POST", "PATCH", "HEAD", "DELETE", "OPTIONS"}


def test_the_version_banner_is_off(conf):
    """`server: nginx/<version>` on every response tells a scanner which CVEs to
    try (host audit 2026-11-14)."""
    assert re.search(r"^\s*server_tokens\s+off;", conf, re.M)


# --- fe-xss-5 / fe-auth-10 --------------------------------------------------


def test_a_csp_is_shipped(conf):
    assert "Content-Security-Policy" in conf


def test_the_csp_goes_out_under_exactly_one_header_name(conf):
    """Enforcing or report-only, chosen by the operator (CSP_ENFORCE): each
    add_header carries its own mapped variable, and nginx sends no header for
    an empty value. A literal `$fh_csp` on either line would send both."""
    enforced = re.findall(r"add_header\s+Content-Security-Policy\s+(\S+)\s+always;", conf)
    reported = re.findall(r"add_header\s+Content-Security-Policy-Report-Only\s+(\S+)\s+always;", conf)
    assert enforced and set(enforced) == {"$fh_csp_enforced"}
    assert reported and set(reported) == {"$fh_csp_reported"}
    assert len(enforced) == len(reported)
    assert re.search(r"map\s+\$fh_csp_enforce\s+\$fh_csp_enforced\s*\{\s*default\s+\"\";\s*1\s+\$fh_csp;\s*\}", conf)
    assert re.search(r"map\s+\$fh_csp_enforce\s+\$fh_csp_reported\s*\{\s*default\s+\$fh_csp;\s*1\s+\"\";\s*\}", conf)


def test_the_csp_is_report_only_unless_the_operator_says_true():
    """A wrongly enforced policy is a blank SPA, which reads as a total outage,
    and on the S3 backend the shipped policy does block previews. So the
    default, an unset variable and a typo all mean report-only."""
    root = CONF.parent
    template = _strip_comments((root / "templates" / "fh-csp-mode.conf.template").read_text(encoding="utf-8"))
    body = re.search(r"map\s+\"\$\{FH_CSP_ENFORCE\}\"\s+\$fh_csp_enforce\s*\{([^}]*)\}", template)
    assert body, "the template no longer maps FH_CSP_ENFORCE to $fh_csp_enforce"
    entries = dict(re.findall(r"(\S+)\s+(\S+);", body.group(1)))
    assert entries.pop("default") == "0"
    assert entries == {'"true"': "1", '"1"': "1"}

    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY docker/frontend/templates/ /etc/nginx/templates/" in dockerfile
    # Defined in the image, so envsubst always renders the template.
    assert re.search(r"^ENV FH_CSP_ENFORCE=false$", dockerfile, re.M)

    compose = (root.parent.parent / "docker-compose.yml").read_text(encoding="utf-8")
    assert "FH_CSP_ENFORCE: ${CSP_ENFORCE:-false}" in compose


def test_the_policy_has_somewhere_to_report_to(conf):
    """Without a sink, "observe for a release" observes nothing."""
    assert "report-uri /api/telemetry/csp-report" in conf


@pytest.mark.parametrize(
    "directive",
    ["script-src 'self'", "object-src 'none'", "frame-ancestors 'none'", "base-uri 'self'", "form-action 'self'"],
)
def test_the_policy_locks_down_the_directives_that_matter(conf, directive):
    assert directive in conf


def test_script_src_has_no_unsafe_escape_hatch(conf):
    """style-src keeps 'unsafe-inline' deliberately; script-src is the directive
    doing the actual work, and an escape hatch there voids the whole policy."""
    csp = re.search(r'set \$fh_csp "([^"]+)"', conf).group(1)
    script = [d for d in csp.split(";") if d.strip().startswith("script-src")][0]
    assert "unsafe-inline" not in script and "unsafe-eval" not in script


def test_no_comment_still_blames_a_removed_library(conf):
    """The comment may reference Element Plus only to record that it USED to be
    the excuse - never as a live reason."""
    raw = CONF.read_text(encoding="utf-8")
    for idx in [m.start() for m in re.finditer(r"Element Plus", raw)]:
        window = raw[max(0, idx - 200) : idx + 200]
        assert "was removed" in window or "removed two releases" in window, (
            "Element Plus is cited as a live constraint; it was removed in v1.14"
        )


# --- the anonymous telemetry beacons -----------------------------------------


def test_the_telemetry_beacons_are_capped_far_below_the_upload_path(conf):
    """`/api/telemetry/*` are the only unauthenticated POSTs on the API and
    exist to accept a few hundred bytes of JSON, but inherited the 1024m cap
    that exists for `/api/uploads/direct`.

    The bound in every topology is the backend's own body limit
    (middleware/body_limit.py), which the Traefik route past nginx meets too;
    this cap is defence in depth, so never below it - or the nginx route would
    refuse beacons the other one accepts."""
    from app.main import BODY_LIMIT_CAPS

    blocks = _location_blocks(conf)
    assert "/api/telemetry/" in blocks, "the telemetry beacons fell back to the /api/ block's 1024m cap"
    body = blocks["/api/telemetry/"]
    m = re.search(r"client_max_body_size\s+(\d+)k;", body)
    assert m, f"expected a kilobyte-scale cap, got: {body}"
    assert int(m.group(1)) <= 256, f"{m.group(1)}k is not a beacon-sized cap"
    assert int(m.group(1)) * 1024 >= BODY_LIMIT_CAPS["/api/telemetry/"], "nginx refuses what the backend accepts"


def test_the_telemetry_block_still_proxies_to_the_backend(conf):
    """A longer prefix than /api/ wins in nginx, so this block must carry the
    full proxy config - otherwise capping the body silently breaks the route."""
    body = _location_blocks(conf)["/api/telemetry/"]
    assert "proxy_pass" in body
    assert "X-Forwarded-For" in body
    assert "X-Real-IP" in body


# --- B5-10 / I1-09: the probe limiter's shed is a served 404 -----------------
#
# A scanner faster than 5 r/s on the bait paths gets some 404s from the backend
# and the rest from nginx's @probe_shed. Any header or body detail only one of
# the two carries tells it when it is being shed - the oracle the 503 -> 404
# change was meant to close (docs/engineering/scan-guard.md: same envelope, same
# code, same headers). The bait locations therefore drop every header the
# backend adds, so a served 404 carries exactly the set nginx adds itself, and
# the shed sends that same set.

# Written by nginx itself on both answers (Date and Server it never passes on).
_NGINX_WRITES = {"content-type", "content-length", "date", "server", "connection"}


def _bait_locations(conf: str) -> dict[str, str]:
    bait = {name: body for name, body in _location_blocks(conf).items() if "zone=probe" in body}
    assert len(bait) == 2, f"expected the two scanner-bait locations, found {sorted(bait)}"
    return bait


def _add_headers(text: str) -> list[tuple[str, str]]:
    return re.findall(r"^\s*add_header\s+(\S+)\s+(.+?)\s+always;", text, re.M)


async def _backend_404(client):
    """A bait path's 404 as the backend serves it, with an inbound X-Request-Id
    (the backend echoes it back as X-Client-Request-Id)."""
    r = await client.get("/wp-login.php", headers={"X-Request-Id": "scanner-chosen"})
    assert r.status_code == 404, r.text
    return r


async def _production_security_headers() -> set[str]:
    """What SecurityHeadersMiddleware adds in production (HSTS on top); the
    test app is not production."""
    from app.middleware.security_headers import SecurityHeadersMiddleware

    sent: list[dict] = []

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def capture(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b""}

    mw = SecurityHeadersMiddleware(inner, is_production=True)
    await mw({"type": "http", "method": "GET", "path": "/x", "headers": []}, receive, capture)
    return {k.decode().lower() for k, _v in sent[0]["headers"]}


async def test_the_bait_locations_drop_every_header_the_backend_adds(conf, client):
    backend = {k.lower() for k in (await _backend_404(client)).headers} | await _production_security_headers()
    backend -= _NGINX_WRITES
    assert {"x-request-id", "x-client-request-id", "permissions-policy", "strict-transport-security"} <= backend, (
        f"vacuity guard: the backend's header set was not read ({sorted(backend)})"
    )
    for name, body in _bait_locations(conf).items():
        hidden = {h.lower() for h in re.findall(r"^\s*proxy_hide_header\s+(\S+);", body, re.M)}
        assert backend <= hidden, f"{name}: a served 404 still carries {sorted(backend - hidden)}; a shed one does not"
        assert not _add_headers(body), f"{name}: its own add_header drops the server-level set the shed sends"


def test_the_shed_sends_exactly_what_nginx_adds_to_a_served_404(conf):
    server_level = re.split(r"location\s+[^\{]+\{", conf, maxsplit=1)[0]
    added = _add_headers(server_level)
    assert len(added) == 5, f"vacuity guard: {added}"
    assert _add_headers(_location_blocks(conf)["@probe_shed"]) == added


async def test_the_shed_body_is_the_backends_404_envelope(conf, client):
    r = await _backend_404(client)
    shed = _location_blocks(conf)["@probe_shed"]
    m = re.search(r"return\s+404\s+'([^']*)';", shed)
    assert m, "the shed no longer answers 404 with a literal body"
    rid = r.json()["request_id"]
    assert m.group(1).replace("$request_id", rid).encode() == r.content
    assert re.search(r"default_type\s+(\S+);", shed).group(1) == r.headers["content-type"]


def _bait_ending_re(conf: str) -> re.Pattern[str]:
    """The file endings nginx hands to the backend as probes, as a Python
    pattern (the nginx one is `location ~* \\.(a|b|...)$`)."""
    name = next(n for n in _bait_locations(conf) if n.startswith("~*"))
    pattern = name.split(None, 1)[1].strip()
    return re.compile(pattern, re.IGNORECASE)


@pytest.mark.parametrize(
    "path",
    [
        "/backup.sql.gz",
        "/site.tar",
        "/www.zip",
        "/db.7z",
        "/dump.rar",
        "/backup.tar.bz2",
        "/a.xz",
        "/db.dump",
        "/x.TGZ",
    ],
)
def test_a_request_for_a_backup_archive_is_bait(conf, path):
    """`GET /backup.sql.gz` was answered 200 with the app's page: a scanner that
    reads only the status takes that for a hit, and the request was neither
    logged as a probe nor counted (promotion analysis F-006)."""
    assert _bait_ending_re(conf).search(path), path


def test_nothing_the_app_serves_ends_in_a_bait_ending(conf):
    """The bait location is a regex, so it wins over `location /api/` and over
    the SPA: a real route or asset ending in a listed ending would be answered
    by the probe limiter with its headers stripped."""
    from app.main import app
    from tests._route_helpers import iter_api_routes

    bait = _bait_ending_re(conf)
    paths = [route.path for route in iter_api_routes(app)]
    assert len(paths) > 200
    # A path parameter can hold anything, so only a literal last segment counts.
    literal = [p for p in paths if not p.rstrip("/").rsplit("/", 1)[-1].startswith("{")]
    assert not [p for p in literal if bait.search(p)]
    # What the web image serves itself: the build's asset kinds and the files
    # in the SPA's root.
    for name in (
        "app.js",
        "app.css",
        "app.js.map",
        "font.woff2",
        "font.woff",
        "logo.png",
        "favicon.ico",
        "heron.svg",
        "site.webmanifest",
        "robots.txt",
        "sitemap.xml",
        "index.html",
        "x.wasm",
        "config.json",
    ):
        assert not bait.search("/" + name), name


def test_both_bait_locations_shed_with_the_404(conf):
    """Without `limit_req_status 404` nginx sheds with its default 503 and an HTML
    page; without the error_page that 404 is nginx's own HTML one."""
    for name, body in _bait_locations(conf).items():
        assert re.search(r"^\s*limit_req_status\s+404;", body, re.M), name
        assert re.search(r"^\s*error_page\s+404\s+=\s+@probe_shed;", body, re.M), name


async def test_the_backends_request_id_has_the_shape_of_nginxs():
    """nginx's $request_id is 32 random hex digits. A uuid4().hex is 32 hex
    digits too, but its 13th is always `4` and its 17th one of 8/9/a/b: one
    request's id told a scanner which of the two had answered it."""
    from app.middleware.request_id import RequestIdMiddleware

    ids: list[str] = []

    async def inner(scope, receive, send):
        ids.append(scope["state"]["request_id"])

    for _ in range(64):
        await RequestIdMiddleware(inner)({"type": "http", "headers": []}, None, None)
    assert all(re.fullmatch(r"[0-9a-f]{32}", i) for i in ids), ids[:3]
    assert {i[12] for i in ids} != {"4"} and not {i[16] for i in ids} <= set("89ab"), (
        "the backend still mints uuid4 ids (backend/app/middleware/request_id.py); "
        "mint 32 random hex digits like nginx's $request_id"
    )
