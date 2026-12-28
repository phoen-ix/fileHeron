"""Migrations must survive being run twice. Nothing checked that they do.

MariaDB auto-commits DDL and alembic does not bump `alembic_version` until a
revision RETURNS, so a crash partway through leaves the database partly migrated
and the revision is retried from the top. That retry is the case the `_has_*`
guards exist for - and three revisions guarded the wrong granularity:

schema-3  202605031600 wrapped the users.email NOT NULL + UNIQUE tightening
          inside `if not _has_column(...)`, so a crash between the add and the
          tighten left the column nullable and NOT UNIQUE forever: the retry saw
          the column and skipped everything. The uniqueness the whole migration
          exists to establish was silently absent, on the login identity column.
schema-8  four revisions created indexes inside the create_table guard (or
          behind an early `return`), including the UNIQUE index on
          analytics_snapshots.snapshot_date that snapshot_storage_today's
          idempotency depends on.
schema-2  202606130001 rendered Markdown to HTML with `html: False`, which
          ESCAPES existing HTML - so a second pass turned the imprint page into
          visible tag soup. Its docstring asserted the opposite.
schema-11 CLAUDE.md and alembic/env.py both said revisions import the shared
          guards. Zero did; there were seven divergent local copies, one of
          which RAISES on a missing table where the others return False.

These run against SQLite: they call `upgrade()` twice with a bind that already
has the objects, which is exactly the retry shape, without needing MariaDB.
The full-chain roundtrip lives in test_alembic_roundtrip.py.

From the 2026-07-30 audit.
"""

from __future__ import annotations

import ast
import pathlib

import pytest
import sqlalchemy as sa

VERSIONS = pathlib.Path(__file__).resolve().parents[1] / "alembic" / "versions"


# --- P25: the generic nesting check, for revisions nobody has written yet ----


def _calls_in(node) -> set[str]:
    return {n.func.id for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}


def _create_guards(test) -> set[str]:
    """Guards that mean "it is ABSENT, so make it" - `if not _has_table(...)`.

    Only the NEGATED form is a create guard, and the distinction is the whole
    precision of this check. `if _has_column(...): op.alter_column(...)` reruns
    happily, because its body runs whenever the column exists; a positive check
    is idempotent by construction. Treating both alike flags three correctly
    guarded ops in 202605031600_email_plaintext."""
    found: set[str] = set()
    for n in ast.walk(test):
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            found |= _calls_in(n.operand)
    return found & {"_has_table", "_has_column"}


_PROTECTING = {"_has_index", "_column_nullable"}
# `execute`: a backfill under the add_column guard is skipped on the retry once
# the column landed (202606051200 had one).
_NESTABLE = {"create_index", "create_unique_constraint", "alter_column", "execute"}


def _is_indexed_column(node: ast.Call) -> bool:
    """`sa.Column(..., index=True)`: create_table runs its CREATE INDEX as a
    statement of its own, so inside a create guard it is a nested index
    (202606110001 had five)."""
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "Column"
        and any(k.arg == "index" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords)
    )


def _find_nested_ops(node, *, creating: bool, protected: bool, out: list, where: str) -> None:
    if isinstance(node, ast.If):
        names = _calls_in(node.test)
        for sub in node.body:
            _find_nested_ops(
                sub,
                creating=creating or bool(_create_guards(node.test)),
                protected=protected or bool(names & _PROTECTING),
                out=out,
                where=where,
            )
        for sub in node.orelse:
            _find_nested_ops(sub, creating=creating, protected=protected, out=out, where=where)
        return
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and (node.func.attr in _NESTABLE or _is_indexed_column(node))
        and creating
        and not protected
    ):
        out.append(f"{where}:{node.lineno}::{node.func.attr}")
    for child in ast.iter_child_nodes(node):
        _find_nested_ops(child, creating=creating, protected=protected, out=out, where=where)


def test_no_revision_nests_an_index_or_not_null_inside_a_create_guard():
    """Guard each op SEPARATELY, in every revision - including the next one.

    A `create_index` nested inside the `if not _has_table(...)` that creates the
    table is skipped FOREVER if the run crashes between them: the table now
    exists, the guard is False, and the body never runs again. The coverage
    above names by hand the three revisions that once got this wrong - it cannot
    see a migration nobody has written yet, which is exactly where the mistake
    gets made. CLAUDE.md's Conventions section claimed this file already failed
    on that; it does now.

    Green today: the scan finds no offender across every revision."""
    offenders: list[str] = []
    for f in sorted(VERSIONS.glob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        _find_nested_ops(tree, creating=False, protected=False, out=offenders, where=f.name)

    assert not offenders, (
        f"an op is nested inside a create guard, so a crash between the two skips it forever on the retry: {offenders}"
    )


_CREATES = {"create_table", "create_index", "add_column"}


def _unguarded_creates(tree: ast.AST) -> list[str]:
    """`op.create_table` / `create_index` / `add_column` calls in `upgrade()`
    that nothing asks about first: not inside an `if` that calls a `_has_*`
    guard, and not behind an earlier `if _has_*(...): return`."""
    upgrade = next(
        (n for n in getattr(tree, "body", []) if isinstance(n, ast.FunctionDef) and n.name == "upgrade"), None
    )
    if upgrade is None:
        return []
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(upgrade):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    def asks(test: ast.AST) -> bool:
        return any(name.startswith("_has_") for name in _calls_in(test))

    returns_early = [
        st.lineno
        for st in upgrade.body
        if isinstance(st, ast.If) and asks(st.test) and any(isinstance(b, ast.Return) for b in st.body)
    ]
    out: list[str] = []
    for node in ast.walk(upgrade):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _CREATES
            and getattr(node.func.value, "id", "") == "op"
        ):
            continue
        cur, guarded = parents.get(node), False
        while cur is not None and not guarded:
            guarded = isinstance(cur, ast.If) and asks(cur.test)
            cur = parents.get(cur)
        if not guarded and not any(line < node.lineno for line in returns_early):
            out.append(f"{node.lineno}::{node.func.attr}")
    return out


def test_no_revision_creates_a_table_an_index_or_a_column_without_asking_first():
    """The 21 oldest revisions had no guard at all: `create_table`, then its
    indexes, bare. MariaDB commits each statement, and alembic records a
    revision only when it returns - so a first install interrupted between two
    of them (a restart while the chain runs) answered "Table 'users' already
    exists" at every later start, until someone dropped the database. Found on
    the line-by-line read of the upgrade steps, 2026-12-28.

    A revision that creates through its own helper (`_index`, `_add_column`)
    passes: the helper holds the guard and the `op.*` call sits inside it,
    outside `upgrade()`."""
    offenders = {
        f.name: found
        for f in sorted(VERSIONS.glob("*.py"))
        if (found := _unguarded_creates(ast.parse(f.read_text(encoding="utf-8"))))
    }
    assert not offenders, f"created without asking whether it is already there: {offenders}"


def test_the_unguarded_scan_sees_a_bare_create_and_accepts_the_two_guard_shapes():
    bare = "def upgrade():\n    op.create_table('t')\n    op.create_index('ix', 't', ['c'])\n"
    assert _unguarded_creates(ast.parse(bare)) == ["2::create_table", "3::create_index"]
    guarded = (
        "def upgrade():\n    bind = op.get_bind()\n"
        "    if not _has_table(bind, 't'):\n        op.create_table('t')\n"
        "    for name in ('a', 'b'):\n        if not _has_index(bind, 't', name):\n            op.create_index(name, 't', ['c'])\n"
    )
    assert _unguarded_creates(ast.parse(guarded)) == []
    early = "def upgrade():\n    if _has_table(op.get_bind(), 't'):\n        return\n    op.create_table('t')\n"
    assert _unguarded_creates(ast.parse(early)) == []


@pytest.mark.parametrize(
    ("module", "table", "setup"),
    [
        ("202605020900_initial_users", "users", []),
        (
            "202605020918_phase6a_notifications",
            "notifications",
            ["CREATE TABLE users (id INTEGER PRIMARY KEY)", "CREATE TABLE shares (id VARCHAR(36) PRIMARY KEY)"],
        ),
    ],
)
def test_an_interrupted_first_install_can_be_started_again(module, table, setup):
    """Run the revision, drop one of its indexes - the state a crash before
    that statement leaves - and run it again: the second pass must finish and
    put the index back."""
    import importlib

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine, conn = _apply(module, setup, times=1)
    try:
        before = {ix["name"] for ix in sa.inspect(conn).get_indexes(table)}
        assert before
        conn.execute(sa.text(f"DROP INDEX {sorted(before)[0]}"))
        conn.commit()
        with Operations.context(MigrationContext.configure(conn)):
            importlib.import_module(f"alembic.versions.{module}").upgrade()
            conn.commit()
        assert {ix["name"] for ix in sa.inspect(conn).get_indexes(table)} == before
    finally:
        conn.close()
        engine.dispose()


def test_the_nesting_scan_sees_an_index_column_and_a_backfill():
    """Control for the two shapes the scan learned in B8-07 (no revision has
    them any more, so the scan over the real tree cannot show it sees them)."""
    planted = ast.parse(
        "def upgrade():\n"
        "    if not _has_table(bind, 't'):\n"
        "        op.create_table('t', sa.Column('a', sa.Integer(), index=True), sa.Column('b', sa.Integer()))\n"
        "    if not _has_column(bind, 't', 'c'):\n"
        "        op.add_column('t', sa.Column('c', sa.Integer(), index=False))\n"
        "        op.execute('UPDATE t SET c = a WHERE c IS NULL')\n"
        "    op.execute('UPDATE t SET b = a WHERE b IS NULL')\n"
    )
    found: list[str] = []
    _find_nested_ops(planted, creating=False, protected=False, out=found, where="planted")
    assert found == ["planted:3::Column", "planted:6::execute"]


def _foreign_keys_unguarded(tree: ast.AST, where: str) -> list[str]:
    """Every `create_foreign_key` must sit under an `if` that asks
    `_has_foreign_key`, and never inside a `try`: a bare try/except also
    swallows a real failure (a lock-wait timeout, errno 150) and the revision
    carries on without the constraint."""
    found: list[str] = []

    def walk(node, guarded: bool, in_try: bool) -> None:
        if isinstance(node, ast.If):
            asks = "_has_foreign_key" in _calls_in(node.test)
            for sub in node.body:
                walk(sub, guarded or asks, in_try)
            for sub in node.orelse:
                walk(sub, guarded, in_try)
            return
        if isinstance(node, ast.Try):
            for sub in node.body:
                walk(sub, guarded, True)
            for sub in (*node.handlers, *node.orelse, *node.finalbody):
                walk(sub, guarded, in_try)
            return
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "create_foreign_key"
            and (in_try or not guarded)
        ):
            found.append(f"{where}:{node.lineno}")
        for child in ast.iter_child_nodes(node):
            walk(child, guarded, in_try)

    walk(tree, False, False)
    return found


def test_every_foreign_key_is_guarded_on_its_name():
    offenders: list[str] = []
    for f in sorted(VERSIONS.glob("*.py")):
        offenders += _foreign_keys_unguarded(ast.parse(f.read_text(encoding="utf-8")), f.name)
    assert not offenders, f"create_foreign_key without a _has_foreign_key guard, or inside a try: {offenders}"


def test_the_foreign_key_scan_sees_a_try_and_a_missing_guard():
    planted = ast.parse(
        "def upgrade():\n"
        "    try:\n"
        "        op.create_foreign_key('fk_a', 't', 'u', ['a'], ['id'])\n"
        "    except Exception:\n"
        "        pass\n"
        "    op.create_foreign_key('fk_b', 't', 'u', ['b'], ['id'])\n"
        "    if bind.dialect.name != 'sqlite' and not _has_foreign_key(bind, 't', 'fk_c'):\n"
        "        op.create_foreign_key('fk_c', 't', 'u', ['c'], ['id'])\n"
    )
    assert _foreign_keys_unguarded(planted, "planted") == ["planted:3", "planted:6"]


# --- schema-11: one definition, not seven -----------------------------------


def test_no_revision_defines_its_own_guard():
    offenders = []
    for f in sorted(VERSIONS.glob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in (
                "_has_table",
                "_has_column",
                "_has_index",
                "_column_nullable",
            ):
                offenders.append(f"{f.name}::{node.name}")
    assert not offenders, f"local guard copies are back - they are what diverged into seven variants: {offenders}"


def test_every_guard_user_imports_the_shared_module():
    missing = []
    for f in sorted(VERSIONS.glob("*.py")):
        src = f.read_text(encoding="utf-8")
        uses = any(g in src for g in ("_has_table(", "_has_column(", "_has_index("))
        if uses and "from app.db_guards import" not in src:
            missing.append(f.name)
    assert not missing, missing


def test_a_guard_on_a_missing_table_answers_false_rather_than_raising():
    """The divergence that mattered: the `sa.inspect(bind).get_columns(table)`
    variant raises NoSuchTableError, which in a guard reads as a crash rather
    than "not there yet"."""
    from app.db_guards import has_column, has_index, has_table

    engine = sa.create_engine("sqlite://")
    with engine.connect() as conn:
        assert has_table(conn, "nope") is False
        assert has_column(conn, "nope", "col") is False
        assert has_index(conn, "nope", "ix") is False


def test_column_nullable_reads_the_current_state():
    from app.db_guards import column_nullable

    engine = sa.create_engine("sqlite://")
    with engine.connect() as conn:
        conn.execute(sa.text("CREATE TABLE t (a TEXT, b TEXT NOT NULL)"))
        assert column_nullable(conn, "t", "a") is True
        assert column_nullable(conn, "t", "b") is False
        assert column_nullable(conn, "t", "absent") is False


# --- schema-3 / schema-8: the retry ------------------------------------------


def _apply(revision_module: str, setup_sql: list[str], *, times: int = 2):
    """Apply one revision's upgrade() against a SQLite database prepared by
    `setup_sql`, `times` times over. Returns (engine, connection).

    `setup_sql` is how the interrupted state is expressed: the point of these
    tests is not "running twice from scratch is safe" - that was always true,
    since the outer guard skips everything - but "resuming from the state a
    crash actually leaves behind finishes the job"."""
    import importlib

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = sa.create_engine("sqlite://")
    conn = engine.connect()
    for stmt in setup_sql:
        conn.execute(sa.text(stmt))
    conn.commit()

    mod = importlib.import_module(f"alembic.versions.{revision_module}")
    ctx = MigrationContext.configure(conn)
    with Operations.context(ctx):
        for _ in range(times):
            mod.upgrade()
            conn.commit()
    return engine, conn


def _run_twice(revision_module: str, setup_sql: list[str]):
    return _apply(revision_module, setup_sql, times=2)


@pytest.fixture(autouse=True)
def _versions_importable(monkeypatch):
    """`alembic/versions` is a script directory, not a package. Load the
    revisions under a synthetic package name so they can be imported."""
    import importlib.util
    import sys
    import types

    pkg = types.ModuleType("alembic_versions_under_test")
    pkg.__path__ = [str(VERSIONS)]
    sys.modules.setdefault("alembic.versions", pkg)
    for f in VERSIONS.glob("*.py"):
        name = f"alembic.versions.{f.stem}"
        if name in sys.modules:
            continue
        spec = importlib.util.spec_from_file_location(name, f)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    yield


_EMAIL_FRESH = [
    "CREATE TABLE users (id INTEGER PRIMARY KEY, email_hash TEXT, email_hint TEXT)",
    "CREATE TABLE invite_tokens (id INTEGER PRIMARY KEY, email_hash TEXT, email_hint TEXT)",
    "CREATE TABLE login_attempts (id INTEGER PRIMARY KEY, email_hash TEXT)",
]

# The state a crash between add_column and the NOT NULL + UNIQUE tightening
# leaves behind on MariaDB, where each DDL statement has already committed.
_EMAIL_INTERRUPTED = [
    "CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR(254), email_hash TEXT, email_hint TEXT)",
    "CREATE TABLE invite_tokens (id INTEGER PRIMARY KEY, email VARCHAR(254), email_hash TEXT, email_hint TEXT)",
    "CREATE TABLE login_attempts (id INTEGER PRIMARY KEY, email VARCHAR(254), email_hash TEXT)",
    "INSERT INTO users (id) VALUES (1)",
]


def test_a_resumed_email_migration_still_establishes_uniqueness():
    """schema-3, the actual failure. The retry saw `users.email` already there
    and skipped the whole block, so the column stayed nullable and NOT UNIQUE -
    permanently, because no later revision revisits it. Two accounts could then
    hold the same address on the login identity column."""
    engine, conn = _apply("202605031600_email_plaintext", _EMAIL_INTERRUPTED, times=1)
    from app.db_guards import column_nullable, has_index

    assert has_index(conn, "users", "ix_users_email"), "the UNIQUE index on users.email was never created"
    assert column_nullable(conn, "users", "email") is False, "users.email is still nullable"
    assert has_index(conn, "invite_tokens", "ix_invite_tokens_email")
    assert has_index(conn, "login_attempts", "ix_login_attempts_email")
    conn.close()


def test_the_resumed_backfill_does_not_clobber_real_addresses():
    """Control: the placeholder backfill runs unguarded now, so it has to stay
    `WHERE email IS NULL` - a second pass must not rename a live user to
    legacy-N@placeholder.invalid."""
    engine, conn = _apply(
        "202605031600_email_plaintext",
        _EMAIL_INTERRUPTED + ["UPDATE users SET email = 'real@person.example' WHERE id = 1"],
        times=2,
    )
    assert conn.execute(sa.text("SELECT email FROM users WHERE id = 1")).scalar() == "real@person.example"
    conn.close()


def test_the_email_migration_still_works_from_scratch():
    """Control: the fresh-install path is the one every new deployment takes."""
    engine, conn = _run_twice("202605031600_email_plaintext", _EMAIL_FRESH)
    from app.db_guards import column_nullable, has_column, has_index

    assert has_index(conn, "users", "ix_users_email")
    assert column_nullable(conn, "users", "email") is False
    assert has_column(conn, "users", "email_hash") is False, "the legacy hash column should have been dropped"
    conn.close()


# Tables created, indexes not yet - the state a crash inside the table guard
# leaves on MariaDB.
_INDEX_CASES = [
    (
        "202606070001_analytics_snapshots",
        "analytics_snapshots",
        ["ix_analytics_snapshots_snapshot_date"],
        "CREATE TABLE analytics_snapshots (id INTEGER PRIMARY KEY, "
        "snapshot_date DATE NOT NULL, storage_bytes BIGINT NOT NULL, "
        "files_clean INTEGER NOT NULL, files_infected INTEGER NOT NULL, "
        "files_total INTEGER NOT NULL, created_at TIMESTAMP NOT NULL)",
    ),
    (
        "202605030001_cron_runs",
        "cron_runs",
        ["ix_cron_runs_job_name", "ix_cron_runs_started_at"],
        "CREATE TABLE cron_runs (id INTEGER PRIMARY KEY, job_name VARCHAR(64) "
        "NOT NULL, started_at TIMESTAMP NOT NULL, completed_at TIMESTAMP, "
        "status VARCHAR(20) NOT NULL, result_summary TEXT, error_msg TEXT, "
        "duration_ms INTEGER)",
    ),
]


@pytest.mark.parametrize(
    "module,table,indexes,create",
    _INDEX_CASES,
    ids=[c[1] for c in _INDEX_CASES],
)
def test_a_resumed_run_creates_the_indexes_it_skipped(module, table, indexes, create):
    """schema-8. Created inside the table guard - or behind an early `return` -
    these were created once or never. A retry after the table landed saw the
    table and stopped, so the index simply never existed."""
    engine, conn = _apply(module, [create], times=1)
    from app.db_guards import has_index

    for ix in indexes:
        assert has_index(conn, table, ix), f"{ix} was skipped because the table already existed"
    conn.close()


@pytest.mark.parametrize(
    "module,table,indexes,create",
    _INDEX_CASES,
    ids=[c[1] for c in _INDEX_CASES],
)
def test_the_fresh_path_still_creates_both(module, table, indexes, create):
    """Control: hoisting the indexes must not lose them on a clean install."""
    engine, conn = _run_twice(module, [])
    from app.db_guards import has_index

    for ix in indexes:
        assert has_index(conn, table, ix)
    conn.close()


def test_the_unique_snapshot_index_is_actually_unique():
    """It is the only thing making snapshot_storage_today idempotent; a
    non-unique recreation would be a silent downgrade."""
    engine, conn = _run_twice("202606070001_analytics_snapshots", [])
    rows = conn.execute(sa.text("PRAGMA index_list(analytics_snapshots)")).fetchall()
    unique = {r[1]: r[2] for r in rows}
    assert unique.get("ix_analytics_snapshots_snapshot_date") == 1
    conn.close()


# --- schema-2 ----------------------------------------------------------------


def test_legal_pages_are_not_escaped_by_a_second_conversion():
    """The defect: `html: False` escapes existing HTML, so the imprint page came
    back as literal &lt;p&gt; tag soup - on the public page a visitor reads."""
    engine, conn = _run_twice(
        "202606130001_richtext_html",
        [
            "CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, "
            "is_encrypted INTEGER NOT NULL DEFAULT 0, updated_at TIMESTAMP NOT NULL, "
            "updated_by_id INTEGER)",
            "CREATE TABLE email_template_override (id INTEGER PRIMARY KEY, body_markdown TEXT NOT NULL)",
            "INSERT INTO app_settings (key, value, updated_at) "
            "VALUES ('legal.imprint_en', '# Imprint', '2026-01-01 00:00:00')",
        ],
    )
    value = conn.execute(sa.text("SELECT value FROM app_settings WHERE key = 'legal.imprint_en'")).scalar()
    assert "&lt;" not in value, f"the second pass escaped the HTML: {value!r}"
    assert "<h1>" in value
    conn.close()


def test_the_marker_records_that_the_conversion_ran():
    engine, conn = _run_twice(
        "202606130001_richtext_html",
        [
            "CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, "
            "is_encrypted INTEGER NOT NULL DEFAULT 0, updated_at TIMESTAMP NOT NULL, "
            "updated_by_id INTEGER)",
            "CREATE TABLE email_template_override (id INTEGER PRIMARY KEY, body_markdown TEXT NOT NULL)",
        ],
    )
    assert conn.execute(sa.text("SELECT value FROM app_settings WHERE key = 'legal.richtext_migrated'")).scalar() == "1"
    conn.close()


def test_markdown_still_converts_on_the_first_pass():
    """Control: this migration has a job to do, and skipping it would leave
    every legal page rendering raw Markdown."""
    import importlib

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = sa.create_engine("sqlite://")
    conn = engine.connect()
    conn.execute(
        sa.text(
            "CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, "
            "is_encrypted INTEGER NOT NULL DEFAULT 0, updated_at TIMESTAMP NOT NULL, "
            "updated_by_id INTEGER)"
        )
    )
    conn.execute(sa.text("CREATE TABLE email_template_override (id INTEGER PRIMARY KEY, body_markdown TEXT NOT NULL)"))
    conn.execute(
        sa.text(
            "INSERT INTO app_settings (key, value, updated_at) "
            "VALUES ('legal.privacy_de', '**fett**', '2026-01-01 00:00:00')"
        )
    )
    conn.execute(sa.text("INSERT INTO email_template_override (id, body_markdown) VALUES (1, 'Hello [RESET_URL]')"))
    conn.commit()

    mod = importlib.import_module("alembic.versions.202606130001_richtext_html")
    ctx = MigrationContext.configure(conn)
    with Operations.context(ctx):
        mod.upgrade()
        conn.commit()

    assert (
        "<strong>fett</strong>"
        in conn.execute(sa.text("SELECT value FROM app_settings WHERE key = 'legal.privacy_de'")).scalar()
    )
    body = conn.execute(sa.text("SELECT body_html FROM email_template_override WHERE id = 1")).scalar()
    assert "[RESET_URL]" in body, "the placeholder token was mangled"
    conn.close()


# --- B8-07 / B8-08: the inbound mailbox's indexes ------------------------------

_INBOUND_TABLES_ONLY = [
    "CREATE TABLE inbound_messages (id INTEGER PRIMARY KEY, created_at TIMESTAMP NOT NULL, "
    "sender_email VARCHAR(320) NOT NULL, sender_user_id INTEGER, message_id VARCHAR(320), "
    "classification VARCHAR(12) NOT NULL, status VARCHAR(12) NOT NULL)",
    "CREATE TABLE inbound_attachments (id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL)",
]


def test_a_resumed_inbound_migration_creates_its_column_indexes():
    """`index=True` columns inside the guarded create_table: each was its own
    CREATE INDEX, so a crash after CREATE TABLE left them missing for good."""
    engine, conn = _apply("202606110001_inbound_mail", _INBOUND_TABLES_ONLY, times=1)
    from app.db_guards import has_index

    for table, ix in (
        ("inbound_messages", "ix_inbound_messages_created_at"),
        ("inbound_messages", "ix_inbound_messages_sender_email"),
        ("inbound_messages", "ix_inbound_messages_sender_user_id"),
        ("inbound_messages", "ix_inbound_messages_message_id"),
        ("inbound_attachments", "ix_inbound_attachments_message_id"),
    ):
        assert has_index(conn, table, ix), f"{ix} was skipped because {table} already existed"
    conn.close()


def test_the_inbound_migration_creates_exactly_the_indexes_the_models_declare():
    """The model declared ix_inbound_messages_classification and _status, which
    no revision ever created: the create_all test schema had two indexes
    production lacks, and autogenerate proposed them. Compared by name and
    columns, both tables, against what the revision actually builds."""
    from app.models.inbound_attachment import InboundAttachment
    from app.models.inbound_message import InboundMessage

    engine, conn = _run_twice("202606110001_inbound_mail", [])
    inspector = sa.inspect(conn)
    for model in (InboundMessage, InboundAttachment):
        table = model.__table__
        declared = {ix.name: [c.name for c in ix.columns] for ix in table.indexes}
        migrated = {ix["name"]: ix["column_names"] for ix in inspector.get_indexes(table.name)}
        assert migrated == declared, table.name
    conn.close()


def test_a_resumed_refresh_token_migration_still_backfills():
    """The backfill sat inside the add_column guard: a crash between the two
    left every session reading "never used" for good."""
    engine, conn = _apply(
        "202606051200_refresh_token_last_used_at",
        [
            "CREATE TABLE refresh_tokens (id INTEGER PRIMARY KEY, created_at TIMESTAMP NOT NULL, last_used_at TIMESTAMP)",
            "INSERT INTO refresh_tokens (id, created_at) VALUES (1, '2026-06-01 10:00:00')",
        ],
        times=1,
    )
    assert conn.execute(sa.text("SELECT last_used_at FROM refresh_tokens WHERE id = 1")).scalar() is not None
    conn.close()


def test_the_models_package_registers_every_model_module():
    """`alembic/env.py` builds autogenerate's target_metadata from
    `from app.models import *` alone, and the package never imported cron_run:
    an autogenerate proposed `op.drop_table("cron_runs")`. The suite could not
    notice, because conftest imports app.main, which reaches every model. A
    fresh interpreter importing only the package can."""
    import subprocess
    import sys

    code = (
        "import pkgutil, sys\n"
        "import app.models as m\n"
        "print(','.join(i.name for i in pkgutil.iter_modules(m.__path__) if f'app.models.{i.name}' not in sys.modules))\n"
    )
    r = subprocess.run(  # noqa: S603 - this interpreter, a fixed snippet
        [sys.executable, "-c", code], cwd=VERSIONS.parents[1], capture_output=True, text=True, check=True, timeout=60
    )
    assert r.stdout.strip() == "", f"model modules app.models does not import: {r.stdout.strip()}"
