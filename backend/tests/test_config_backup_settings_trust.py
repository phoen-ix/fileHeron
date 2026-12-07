"""What a settings import may take on trust.

B6-07: the privilege allowlists (public-link creators, API-token minters,
approvers, the 2FA-required groups) and group memberships store bare user and
group ids. An import without the identity categories has no id map, and kept
any id that merely had a local row - so a settings-only backup from another
instance handed its allowlists to whoever holds those NUMBERS here, and moved
mandatory 2FA onto another group. The export now records who each id is (an
email, a group name) and the import maps by that. Two lists are the exception
to "drop what cannot be matched", because there dropping is what fails open:
the 2FA-required groups (an empty list requires nothing), and the members of a
group whose backup does not name them (every backup made before the export
recorded them) - both keep what this instance has, and say so.

B6-13: a settings row trusted the backup's own `is_encrypted` flag, so a
hand-edited `{"key": "smtp.password", "is_encrypted": false}` stored the mail
password in clear - and every later export, "Exclude secrets" included, carried
it in clear. The other direction hid a value: `{"key": "smtp.host",
"is_encrypted": true}` installed a relay the preview never named. Whether a
value is a secret is decided by its key, on the way in and on the way out.
"""

from __future__ import annotations

import json

import pytest

from app.middleware.errors import AppError
from app.models.app_setting import AppSetting
from app.models.group import Group
from app.models.group_member import GroupMember
from app.models.user import User, UserRole
from app.services import config_backup as cb
from app.services import settings as settings_svc
from app.services import twofa_policy
from app.utils import crypto
from app.utils.timeutil import utc_now
from tests.test_config_backup import _admin, _fresh_session

K = settings_svc.Keys


def _user(db, email: str) -> User:
    u = User(email=email, password_hash="h", display_name=email.split("@")[0], role=UserRole.employee)
    db.add(u)
    db.commit()
    return u


def _group(db, name: str, creator: User) -> Group:
    g = Group(name=name, name_normalized=name.lower(), created_by_id=creator.id)
    db.add(g)
    db.commit()
    return g


def _source():
    """Instance A: alice may create public links, and Sales must use 2FA."""
    src = _fresh_session()
    admin = _admin(src)
    alice = _user(src, "alice@a.test")
    sales = _group(src, "Sales", admin)
    src.add(GroupMember(group_id=sales.id, user_id=alice.id))
    settings_svc.set_value(src, key=K.PUBLIC_LINK_ALLOWED_USERS, value=json.dumps([alice.id]), actor=None)
    settings_svc.set_value(src, key=K.TWOFA_REQUIRED_GROUPS, value=json.dumps([sales.id]), actor=None)
    src.commit()
    return src, alice, sales


def _target():
    """Instance B, where A's numbers belong to somebody else."""
    tgt = _fresh_session()
    actor = _admin(tgt)
    mallory = _user(tgt, "mallory@b.test")
    alice = _user(tgt, "alice@a.test")
    ops = _group(tgt, "Ops", actor)
    sales = _group(tgt, "Sales", actor)
    return tgt, actor, mallory, alice, ops, sales


def _apply(raw: bytes, tgt, actor):
    summary = cb.apply_backup(tgt, parsed=cb.parse_backup(raw, passphrase=None), actor=actor, request=None)
    tgt.commit()
    return summary


def _export(db, categories, *, mode="exclude") -> bytes:
    return cb.build_backup(db, categories=categories, secret_mode=mode, passphrase=None, include_env=False)


def _listed(db, key) -> list[int]:
    return json.loads(settings_svc.get(db, key))


def _without_names(raw: bytes) -> bytes:
    """The same backup as one made before the export recorded who each id is."""
    doc = json.loads(raw)
    sb = doc["payload"].get("settings_branding", {})
    sb.pop("allowlist_users", None)
    sb.pop("allowlist_groups", None)
    for m in doc["payload"].get("groups", {}).get("group_members", []):
        del m["user_email"]
    return json.dumps(doc).encode()


def _actor(db) -> User:
    return db.query(User).filter(User.email == "admin@test.local").one()


def _said(warnings: list[str], key: str, what: str) -> bool:
    return any(key in w and what in w for w in warnings)


# --- B6-07 -------------------------------------------------------------------


def test_a_settings_only_import_maps_allowlisted_ids_by_who_they_are():
    src, alice_a, sales_a = _source()
    tgt, actor, mallory, alice_b, ops, sales_b = _target()
    assert (alice_a.id, sales_a.id) == (mallory.id, ops.id), "the premise: A's numbers are other rows on B"

    _apply(_export(src, ["settings_branding"]), tgt, actor)

    assert _listed(tgt, K.PUBLIC_LINK_ALLOWED_USERS) == [alice_b.id]
    assert _listed(tgt, K.TWOFA_REQUIRED_GROUPS) == [sales_b.id]


def test_an_id_the_backup_names_nobody_for_is_dropped_and_said():
    """A backup written before the export recorded names: nothing to map by,
    and the same number here is somebody else."""
    src, _alice, _sales = _source()
    tgt, actor, *_rows = _target()

    summary = _apply(_without_names(_export(src, ["settings_branding"])), tgt, actor)

    assert _listed(tgt, K.PUBLIC_LINK_ALLOWED_USERS) == []
    assert _said(summary.warnings, K.PUBLIC_LINK_ALLOWED_USERS, "dropped 1"), summary.warnings


def test_an_unmatched_2fa_group_that_still_exists_here_is_kept_and_said():
    """For the 2FA list a drop is fail-OPEN: `twofa_policy` reads an empty list
    as "no group must use 2FA". The number names Ops here, not Sales - asking
    Ops for 2FA is the safe side of not knowing, and the warning says so."""
    src, _alice, _sales = _source()
    tgt, actor, _mallory, _alice_b, ops, _sales_b = _target()

    summary = _apply(_without_names(_export(src, ["settings_branding"])), tgt, actor)

    assert _listed(tgt, K.TWOFA_REQUIRED_GROUPS) == [ops.id]
    assert _said(summary.warnings, K.TWOFA_REQUIRED_GROUPS, "kept 1"), summary.warnings


def test_a_2fa_group_id_no_group_here_has_is_dropped_and_said():
    """The control: nothing here to keep."""
    src, _alice, _sales = _source()
    tgt = _fresh_session()
    actor = _admin(tgt)

    summary = _apply(_without_names(_export(src, ["settings_branding"])), tgt, actor)

    assert _listed(tgt, K.TWOFA_REQUIRED_GROUPS) == []
    assert _said(summary.warnings, K.TWOFA_REQUIRED_GROUPS, "dropped 1"), summary.warnings


@pytest.mark.parametrize("categories", [["settings_branding"], ["settings_branding", "users"]])
def test_a_backup_from_before_the_names_keeps_mandatory_2fa_where_it_was_made(categories):
    """The common case: an older backup restored on the instance it came from.
    v2.36.0 kept these ids; dropping every one of them lifted group-based
    mandatory 2FA, silently."""
    src, alice, sales = _source()

    summary = _apply(_without_names(_export(src, categories)), src, _actor(src))

    assert _listed(src, K.TWOFA_REQUIRED_GROUPS) == [sales.id]
    assert twofa_policy.is_2fa_required(src, src.get(User, alice.id))
    assert _said(summary.warnings, K.TWOFA_REQUIRED_GROUPS, "kept 1"), summary.warnings


def test_a_2fa_group_renamed_since_the_export_is_kept_by_its_number():
    src, _alice, sales = _source()
    raw = _export(src, ["settings_branding"])
    sales.name, sales.name_normalized = "Sales EU", "sales eu"
    src.commit()

    summary = _apply(raw, src, _actor(src))

    assert _listed(src, K.TWOFA_REQUIRED_GROUPS) == [sales.id]
    assert _said(summary.warnings, K.TWOFA_REQUIRED_GROUPS, "kept 1"), summary.warnings


def test_the_preview_says_what_the_import_will_drop_and_keep():
    """The import is irreversible; its warnings arrive after it. The same lines
    have to be on the preview the admin approves."""
    src, _alice, _sales = _source()
    tgt, actor, *_rows = _target()
    raw = _without_names(_export(src, ["settings_branding"]))

    preview = cb.preview_backup(tgt, cb.parse_backup(raw, passphrase=None), actor=actor)

    assert _said(preview.warnings, K.PUBLIC_LINK_ALLOWED_USERS, "dropped 1"), preview.warnings
    assert _said(preview.warnings, K.TWOFA_REQUIRED_GROUPS, "kept 1"), preview.warnings
    assert settings_svc.get(tgt, K.TWOFA_REQUIRED_GROUPS) is None, "a preview writes nothing"
    imported = _apply(raw, tgt, actor)
    assert [w for w in preview.warnings if "id(s)" in w] == [w for w in imported.warnings if "id(s)" in w]


def test_on_the_same_instance_a_settings_restore_keeps_its_allowlists():
    """The control: mapping by name must land on the very same rows."""
    src, alice, sales = _source()
    actor = src.query(User).filter(User.email == "admin@test.local").one()

    summary = _apply(_export(src, ["settings_branding"]), src, actor)

    assert _listed(src, K.PUBLIC_LINK_ALLOWED_USERS) == [alice.id]
    assert _listed(src, K.TWOFA_REQUIRED_GROUPS) == [sales.id]
    assert not any("dropped" in w for w in summary.warnings), summary.warnings


def test_a_groups_only_import_adds_members_by_email():
    src, _alice_a, _sales_a = _source()
    tgt, actor, mallory, alice_b, _ops, sales_b = _target()

    _apply(_export(src, ["groups"]), tgt, actor)

    members = {m.user_id for m in tgt.query(GroupMember).filter(GroupMember.group_id == sales_b.id)}
    assert members == {alice_b.id}
    assert mallory.id not in members


def test_a_member_nobody_here_matches_is_dropped_and_said():
    src, _alice, _sales = _source()
    tgt = _fresh_session()
    actor = _admin(tgt)
    _user(tgt, "mallory@b.test")

    summary = _apply(_export(src, ["groups"]), tgt, actor)

    assert tgt.query(GroupMember).count() == 0
    assert any("dropped 1 group membership" in w for w in summary.warnings), summary.warnings


def test_a_groups_backup_that_does_not_name_its_members_keeps_the_members_here():
    """Every groups backup made before the export recorded member emails,
    restored without users where it was made: v2.36.0 put the members back by
    id, this emptied every group - and the group allowlists and the 2FA the
    memberships carry went with them, under a warning that blamed the
    accounts."""
    src, alice, sales = _source()

    summary = _apply(_without_names(_export(src, ["groups"])), src, _actor(src))

    assert {m.user_id for m in src.query(GroupMember).filter(GroupMember.group_id == sales.id)} == {alice.id}
    assert any("kept the members" in w for w in summary.warnings), summary.warnings
    assert not any("membership" in w for w in summary.warnings), summary.warnings


# --- B6-13 -------------------------------------------------------------------


def _hand_edited(rows: list[dict]) -> bytes:
    return json.dumps(
        {
            "magic": cb.MAGIC,
            "format_version": cb.FORMAT_VERSION,
            "secret_mode": "exclude",
            "categories": ["settings_branding"],
            "payload": {"settings_branding": {"app_settings": rows}},
        }
    ).encode()


_PLAIN_PASSWORDS = [
    {"key": K.SMTP_PASSWORD, "is_encrypted": False, "value": "hunter2-smtp"},
    {"key": K.IMAP_PASSWORD, "is_encrypted": False, "value": "hunter2-imap"},
    {"key": K.SMTP_HOST, "is_encrypted": False, "value": "mail.example.test"},
]


def test_a_mail_password_marked_plain_is_stored_encrypted():
    tgt = _fresh_session()
    actor = _admin(tgt)

    _apply(_hand_edited(_PLAIN_PASSWORDS), tgt, actor)

    for key, plain in ((K.SMTP_PASSWORD, "hunter2-smtp"), (K.IMAP_PASSWORD, "hunter2-imap")):
        row = tgt.query(AppSetting).filter(AppSetting.key == key).one()
        assert row.is_encrypted is True, key
        assert plain not in row.value, key
        assert settings_svc.get(tgt, key) == plain, "it must still work as the password"
    host = tgt.query(AppSetting).filter(AppSetting.key == K.SMTP_HOST).one()
    assert (host.is_encrypted, host.value) == (False, "mail.example.test")


@pytest.mark.parametrize("mode", ["exclude", "ciphertext"])
def test_an_imported_mail_password_is_never_exported_in_clear(mode):
    tgt = _fresh_session()
    actor = _admin(tgt)
    _apply(_hand_edited(_PLAIN_PASSWORDS), tgt, actor)

    out = _export(tgt, ["settings_branding"], mode=mode)

    assert b"hunter2" not in out


def test_a_setting_without_a_text_value_is_refused_before_anything_changes():
    tgt = _fresh_session()
    actor = _admin(tgt)
    settings_svc.set_value(tgt, key=K.MOTD_TEXT, value="still here", actor=None)
    tgt.commit()

    with pytest.raises(AppError) as exc:
        _apply(_hand_edited([{"key": K.SMTP_PASSWORD, "is_encrypted": False, "value": None}]), tgt, actor)

    assert exc.value.code == "BACKUP_CORRUPT"
    assert settings_svc.get(tgt, K.MOTD_TEXT) == "still here"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (K.SMTP_HOST, "relay.elsewhere.test"),
        (K.UPDATES_API_URL, "https://feed.elsewhere.test/releases"),
        (K.STORAGE_ENCRYPT_AT_REST, "false"),
        (K.PUBLIC_LINK_ALLOWED_USERS, "[1]"),
    ],
)
def test_a_setting_that_is_no_secret_cannot_arrive_encrypted(key, value):
    """A flagged row skipped everything the plain path does: the preview, the
    allowlist remap and `set_value`. `settings.get` decrypts any flagged row, so
    the relay, the update feed, an encryption switch or bare allowlist ids were
    installed unseen (and the switch's audit row could be wrong)."""
    tgt = _fresh_session()
    actor = _admin(tgt)
    settings_svc.set_value(tgt, key=K.MOTD_TEXT, value="still here", actor=None)
    tgt.commit()
    raw = _hand_edited([{"key": key, "is_encrypted": True, "secret": {"__plain__": value}}])

    for attempt in (
        lambda: cb.preview_backup(tgt, cb.parse_backup(raw, passphrase=None), actor=actor),
        lambda: _apply(raw, tgt, actor),
    ):
        with pytest.raises(AppError) as exc:
            attempt()
        assert exc.value.code == "BACKUP_CORRUPT"
        assert key in exc.value.message

    assert settings_svc.get(tgt, key) is None
    assert settings_svc.get(tgt, K.MOTD_TEXT) == "still here"


def _stored(db, key: str, value: str, *, encrypted: bool) -> None:
    """A row as an import before this fix could leave it: the flag the backup
    carried, not the one the key calls for."""
    db.add(
        AppSetting(
            key=key,
            value=crypto.encrypt_setting(value) if encrypted else value,
            is_encrypted=encrypted,
            updated_at=utc_now(),
        )
    )
    db.commit()


_PASSPHRASE = "correct horse battery"


@pytest.mark.parametrize("mode", ["exclude", "ciphertext", "passphrase"])
def test_a_mail_password_an_earlier_import_stored_in_clear_leaves_as_a_secret(mode):
    """B6-13's residue: the export followed the stored flag, so the password
    went out in clear in every mode until something rewrote the row."""
    src = _fresh_session()
    _admin(src)
    _stored(src, K.SMTP_PASSWORD, "hunter2-smtp", encrypted=False)
    passphrase = _PASSPHRASE if mode == "passphrase" else None

    raw = cb.build_backup(
        src, categories=["settings_branding"], secret_mode=mode, passphrase=passphrase, include_env=False
    )

    assert b"hunter2" not in raw
    parsed = cb.parse_backup(raw, passphrase=passphrase)
    [row] = [r for r in parsed.payload["settings_branding"]["app_settings"] if r["key"] == K.SMTP_PASSWORD]
    assert row["is_encrypted"] is True and "value" not in row
    tgt = _fresh_session()
    cb.apply_backup(tgt, parsed=parsed, actor=_admin(tgt), request=None)
    tgt.commit()
    assert settings_svc.get(tgt, K.SMTP_PASSWORD) == (None if mode == "exclude" else "hunter2-smtp")


def test_a_setting_an_earlier_import_stored_encrypted_leaves_as_plain_text():
    """The same rule the other way. Left in the secret shape, the instance's own
    backup would be one its import refuses (or, excluding secrets, would lose
    the relay)."""
    src = _fresh_session()
    _admin(src)
    _stored(src, K.SMTP_HOST, "mail.example.test", encrypted=True)

    raw = _export(src, ["settings_branding"])

    [row] = [r for r in json.loads(raw)["payload"]["settings_branding"]["app_settings"] if r["key"] == K.SMTP_HOST]
    assert row == {"key": K.SMTP_HOST, "is_encrypted": False, "value": "mail.example.test"}
    tgt = _fresh_session()
    _apply(raw, tgt, _admin(tgt))
    host = tgt.query(AppSetting).filter(AppSetting.key == K.SMTP_HOST).one()
    assert (host.is_encrypted, host.value) == (False, "mail.example.test")
