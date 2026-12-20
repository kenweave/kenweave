"""Shared labels, members and invites (step 3 of the multi-user plan).

The tests run through the tool functions, the members API and the CLI, as the
rules of the repo say. Two users each with a private `work` label cover the name
resolution of the plan ("A name always resolves inside a scope"). The migration,
the backfill and the guards of 0032 have their own file
(test_shared_labels_migration.py).
"""

import uuid

import pytest

from kenweave import admin_cli, keys, members, service, users, vocabulary
from kenweave.errors import StoreError
from kenweave.scope import FIELD_GROUPS, authenticate, hash_key

from .conftest import make_key


def _make_user(conn, login, label_names=(), role="member"):
    """A new user with the private labels of the names, and a key that holds them.

    The web key comes with the user (migration 0030), and every label of the user
    goes to the web key in the same transaction (change 3). A user with labels
    gets a write key; a user without labels gets a read key, because a write key
    needs a default label (0001). Return (user_id, key_text, label_ids).
    """
    user_id = users.add_user(conn, login, full_name=login.title(), role=role)
    label_ids = [keys.add_label(conn, name, user_id) for name in label_names]
    raw = "ps_test_" + uuid.uuid4().hex
    if label_ids:
        make_key(
            conn,
            f"{login}-key",
            user_id,
            access="write",
            key_hash=hash_key(raw),
            fields=sorted(FIELD_GROUPS),
            default_label_id=label_ids[0],
            labels=label_ids,
            kind="person",
        )
    else:
        make_key(
            conn,
            f"{login}-key",
            user_id,
            key_hash=hash_key(raw),
            fields=sorted(FIELD_GROUPS),
            kind="person",
        )
    return user_id, raw, label_ids


def _scope(conn, raw):
    scope = authenticate(conn, raw)
    assert scope is not None
    return scope


def _web_key(conn, user_id):
    """The state of the web key of one user: access, default label and marker."""
    return conn.execute(
        "SELECT access, default_label_id, default_lost FROM keys WHERE user_id = %s AND is_web_key",
        (user_id,),
    ).fetchone()


def test_two_work_labels_resolve_inside_each_user(conn):
    # The plan: two users each with a private `work` label. The labels input of
    # set_person, the audience input of add_note and find_person with `label`
    # resolve the name inside the labels of the key (migration 0030), and the add
    # path of a term inside the labels of the user of the session (answer 3).
    _uid_a, key_a, ids_a = _make_user(conn, "alpha", ["work", "secret_a"])
    _uid_b, key_b, _ids_b = _make_user(conn, "beta", ["work"])
    scope_a = _scope(conn, key_a)
    scope_b = _scope(conn, key_b)

    pa = service.set_person(conn, scope_a, name="Ann Alpha", labels=["work"])["person"]["id"]
    pb = service.set_person(conn, scope_b, name="Ben Beta", labels=["work"])["person"]["id"]

    # The leak rule: A cannot see the person of B, with the answer of a hidden record.
    with pytest.raises(StoreError) as error:
        service.get_person(conn, scope_a, pb)
    assert error.value.code == "not_found"

    # find_person with label: each key finds only the people of its own label.
    found_a = service.find_person(conn, scope_a, label="work")
    found_b = service.find_person(conn, scope_b, label="work")
    assert [m["person"]["id"] for m in found_a] == [pa]
    assert [m["person"]["id"] for m in found_b] == [pb]

    # The audience input resolves inside the labels of the key: the note of A gets
    # the private label of A, and B cannot see the note (the leak rule).
    note_a = service.add_note(
        conn, scope_a, "A zebranotealpha note of Ann.", linked_ids=[pa], audience="work"
    )["note"]["id"]
    visible_a = service.notes_about(conn, scope_a, pa)
    assert [n["id"] for n in visible_a] == [note_a]
    assert service.search_notes(conn, scope_b, query="zebranotealpha") == []

    # The vocabulary: the add path resolves the name inside the labels of the user,
    # and the terms follow the labels of the key. Bug 1 of the review of PR 169:
    # the visibility follows the ID link, not the name, so only one of the two
    # `work` labels can own the term. The test gives the term of the seed to the
    # work label of A; B does not see it.
    vocabulary.add_term(conn, scope_a, "label", "secret_a", preferred={"en": "Secret A"})
    conn.execute(
        "INSERT INTO vocabulary_label_terms (term_id, label_id)"
        " SELECT t.id, %s::uuid FROM vocabulary_terms t"
        " JOIN vocabulary_schemes s ON s.id = t.scheme_id AND s.code = 'label'"
        " WHERE t.code = 'work'"
        " ON CONFLICT (term_id) DO UPDATE SET label_id = EXCLUDED.label_id",
        (ids_a[0],),
    )
    codes_a = {t["code"] for t in vocabulary.get_scheme(conn, scope_a, "label")["terms"]}
    codes_b = {t["code"] for t in vocabulary.get_scheme(conn, scope_b, "label")["terms"]}
    assert {"work", "secret_a"} <= codes_a
    assert "work" not in codes_b  # only the work label of A owns the term
    assert "secret_a" not in codes_b  # the leak rule


def test_shared_label_invite_accept_and_end(conn):
    # The plan, test 207: a shared label, an invite, an accept, the members and the
    # end of a membership. Change 3: the web key of the invited user gets the label
    # with write access, because it is the first label of the user.
    uid_admin, key_admin, _ = _make_user(conn, "alpha", ["own-a"], role="admin")
    crew = members.add_shared_label(conn, "crew", uid_admin)
    # The key of the admin holds the shared label too; the fresh scope sees it.
    key_id = conn.execute(
        "SELECT id FROM keys WHERE user_id = %s AND name = 'alpha-key'", (uid_admin,)
    ).fetchone()["id"]
    conn.execute("INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (key_id, crew))
    scope_admin = _scope(conn, key_admin)
    person = service.set_person(conn, scope_admin, name="Crew One", labels=["crew"])["person"]["id"]

    uid_b, _, _ = _make_user(conn, "epsilon", [])
    invite_id = members.invite(conn, crew, uid_b, invited_by=uid_admin)
    members.accept_invite(conn, invite_id, uid_b)
    assert members.can_use_label(conn, crew, uid_b)
    # Change 3: the first label of the user gives the web key the default and write.
    web = _web_key(conn, uid_b)
    assert web["access"] == "write"
    assert str(web["default_label_id"]) == crew
    assert not web["default_lost"]

    # A read key of the user holds the shared label; the user sees the record.
    raw_b2 = "ps_test_" + uuid.uuid4().hex
    make_key(
        conn,
        "epsilon-reader",
        uid_b,
        access="read",
        key_hash=hash_key(raw_b2),
        fields=sorted(FIELD_GROUPS),
        labels=[crew],
        kind="person",
    )
    scope_b = _scope(conn, raw_b2)
    found = service.find_person(conn, scope_b, label="crew")
    assert [m["person"]["id"] for m in found] == [person]

    # The end of the membership takes the label from each key of the user, in the
    # one transaction of the caller (plan line 98).
    members.end_membership(conn, crew, uid_b)
    held = conn.execute(
        "SELECT count(*) AS n FROM key_labels kl JOIN keys k ON k.id = kl.key_id"
        " WHERE k.user_id = %s AND kl.label_id = %s",
        (uid_b, crew),
    ).fetchone()["n"]
    assert held == 0
    assert not members.can_use_label(conn, crew, uid_b)
    # The record has the shared label still, but the key of the user lost it. A
    # fresh call authenticates again, and the leak rule hides the record.
    scope_b2 = _scope(conn, raw_b2)
    with pytest.raises(StoreError) as error:
        service.get_person(conn, scope_b2, person)
    assert error.value.code == "not_found"


def test_the_invite_never_shows_the_name_clash(conn):
    # Change 5 and the plan, test 209: a user holds a private label with the name
    # of the shared label. The invite still gives "invited", as every invite does.
    # Only the accept fails, and the error goes to the invited user only.
    uid_admin, _, _ = _make_user(conn, "alpha", [], role="admin")
    circle = members.add_shared_label(conn, "family-circle", uid_admin)
    uid_b, _, _ = _make_user(conn, "zeta", ["family-circle"])

    invite_id = members.invite(conn, circle, uid_b, invited_by=uid_admin)
    row = conn.execute("SELECT state FROM label_invites WHERE id = %s", (invite_id,)).fetchone()
    assert row["state"] == "invited"

    # The accept fails, and the error tells the invited user to rename first.
    with pytest.raises(StoreError, match="Rename it first"):
        members.accept_invite(conn, invite_id, uid_b)

    # After the rename of the private label, the accept works.
    keys.rename_label(conn, "family-circle", "family-circle-old", uid_b)
    members.accept_invite(conn, invite_id, uid_b)
    assert members.can_use_label(conn, circle, uid_b)


def test_a_bot_key_becomes_read_only_when_the_membership_ends(conn):
    # Answer 1 and proposal 3: no auto-pick for a bot key. The membership end takes
    # the default label away, the key becomes read-only with the marker, and the
    # operator sets a new default with `keys default` (here: keys.set_default_label).
    uid_admin, _, _ = _make_user(conn, "alpha", [], role="admin")
    botcrew = members.add_shared_label(conn, "botcrew", uid_admin)
    uid_b, _, _ = _make_user(conn, "eta", [])
    invite_id = members.invite(conn, botcrew, uid_b, invited_by=uid_admin)
    members.accept_invite(conn, invite_id, uid_b)

    # A bot key of the user that writes, with the shared label as its default.
    raw = "ps_test_" + uuid.uuid4().hex
    bot_id = make_key(
        conn,
        "eta-bot",
        uid_b,
        access="write",
        key_hash=hash_key(raw),
        fields=sorted(FIELD_GROUPS),
        default_label_id=botcrew,
        labels=[botcrew],
        kind="agent",
    )
    members.end_membership(conn, botcrew, uid_b)
    row = conn.execute(
        "SELECT access, default_label_id, default_lost FROM keys WHERE id = %s", (bot_id,)
    ).fetchone()
    # Plan line 99: the key becomes read-only until the user sets a new default.
    assert row["access"] == "read"
    assert row["default_label_id"] is None
    assert row["default_lost"]
    # The web key of the user follows change 3: no private label, so read-only with
    # the marker (it had the shared label as its default).
    web = _web_key(conn, uid_b)
    assert web["access"] == "read"
    assert web["default_label_id"] is None
    assert web["default_lost"]

    # The operator grants a private label to the bot key and sets it as the
    # default: the write access comes back (plan line 99).
    own = keys.add_label(conn, "own", uid_b)
    conn.execute("INSERT INTO key_labels (key_id, label_id) VALUES (%s, %s)", (bot_id, own))
    keys.set_default_label(conn, "eta-bot", "own", uid_b)
    row = conn.execute(
        "SELECT access, default_label_id, default_lost FROM keys WHERE id = %s", (bot_id,)
    ).fetchone()
    assert row["access"] == "write"
    assert str(row["default_label_id"]) == own
    assert not row["default_lost"]


def test_share_makes_a_private_label_shared_with_its_owner_as_admin(conn):
    # Change 1: the owner starts the change, and becomes the first admin member.
    # The CLI runs it, where the operator acts for the owner and the admin.
    uid_a, _, (circle,) = _make_user(conn, "iota", ["circle"])
    label_id = members.share_label(conn, "circle", uid_a)
    assert label_id == circle
    row = conn.execute(
        "SELECT kind, owner_id FROM label_access WHERE label_id = %s", (circle,)
    ).fetchone()
    assert row["kind"] == "shared"
    assert str(row["owner_id"]) == uid_a
    assert members.is_label_admin(conn, circle, uid_a)
    # The keys of the owner still hold the label: a key never holds more than its
    # user, and the owner can use the label (plan line 97).
    held = conn.execute(
        "SELECT count(*) AS n FROM key_labels WHERE label_id = %s", (circle,)
    ).fetchone()["n"]
    assert held >= 1

    # A user that does not own the private label cannot share it.
    uid_b, _, _ = _make_user(conn, "kappa", [])
    with pytest.raises(StoreError, match="not a private label"):
        members.share_label(conn, "circle", uid_b)

    # The name is unique among the shared labels: a second share of another private
    # label with the same name fails. The error text is neutral (the answer 1 of
    # 2026-12-17): it names no other user and does not say 'shared'.
    uid_c, _, _ = _make_user(conn, "lambda", ["circle"])
    with pytest.raises(StoreError, match="not free"):
        members.share_label(conn, "circle", uid_c)


def test_a_delete_of_a_shared_record_stays_for_the_other_user(conn):
    # The plan, test 211 and change 4: a person with the shared `house` and the
    # private `private-a` of A. B, a member of the shared label, deletes the person.
    # The person stays for A with only `private-a`. The note with only the shared
    # label goes with the delete; the note with A's private label stays. The answer
    # to B is the same as for a full delete (plan line 115).
    uid_admin, _, _ = _make_user(conn, "alpha", [], role="admin")
    house = members.add_shared_label(conn, "house", uid_admin)
    uid_a, _, (private_a,) = _make_user(conn, "lam", ["private-a"])
    uid_b, _, _ = _make_user(conn, "mos", [])
    for uid in (uid_a, uid_b):
        invite_id = members.invite(conn, house, uid, invited_by=uid_admin)
        members.accept_invite(conn, invite_id, uid)

    # A write key of A holds both labels, to make the record and the notes.
    raw_a = "ps_test_" + uuid.uuid4().hex
    make_key(
        conn,
        "lam-writer",
        uid_a,
        access="write",
        key_hash=hash_key(raw_a),
        fields=sorted(FIELD_GROUPS),
        default_label_id=private_a,
        labels=[house, private_a],
        kind="person",
    )
    scope_a = _scope(conn, raw_a)
    person = service.set_person(conn, scope_a, name="Pat Shared", labels=["house", "private-a"])[
        "person"
    ]["id"]
    note_shared = service.add_note(
        conn, scope_a, "A note of the house.", linked_ids=[person], audience="house"
    )["note"]["id"]
    note_private = service.add_note(
        conn, scope_a, "A note of Pat.", linked_ids=[person], audience="private-a"
    )["note"]["id"]

    # A write key of B holds only the shared label.
    raw_b = "ps_test_" + uuid.uuid4().hex
    make_key(
        conn,
        "mos-writer",
        uid_b,
        access="write",
        key_hash=hash_key(raw_b),
        fields=sorted(FIELD_GROUPS),
        default_label_id=house,
        labels=[house],
        kind="person",
    )
    scope_b = _scope(conn, raw_b)
    out = service.delete_person(conn, scope_b, person)
    # The answer is the same as for a full delete.
    assert out == {"deleted": person}

    # The person stays for A, with only the private label.
    left = conn.execute(
        "SELECT e.display_name AS name FROM entity_labels l"
        " JOIN entities e ON e.id = l.label_id WHERE l.entity_id = %s",
        (person,),
    ).fetchall()
    assert [r["name"] for r in left] == ["private-a"]
    got = service.get_person(conn, scope_a, person)
    assert got["person"]["id"] == person

    # Change 4: the note with only the removable label went with the delete, through
    # the delete path of a note. The note with the private label of A stays, with
    # its label and its relation (the relations stay).
    assert conn.execute("SELECT 1 FROM entities WHERE id = %s", (note_shared,)).fetchone() is None
    assert (
        conn.execute("SELECT 1 FROM entities WHERE id = %s", (note_private,)).fetchone() is not None
    )
    links = conn.execute(
        "SELECT count(*) AS n FROM note_links WHERE note_id = %s", (note_private,)
    ).fetchone()["n"]
    assert links == 1


def test_the_web_key_gets_write_access_with_its_first_label(conn):
    # Change 3: a user without labels has a web key with read access. The first
    # label gives the web key the default and write. A second label does not change
    # the default. When the web key loses its default label, it picks the oldest
    # private label, and never picks a shared label by itself.
    uid_c, _, _ = _make_user(conn, "rho", [])
    web = _web_key(conn, uid_c)
    assert web["access"] == "read"
    assert web["default_label_id"] is None

    uid_admin, _, _ = _make_user(conn, "alpha", [], role="admin")
    temp = members.add_shared_label(conn, "temp", uid_admin)
    invite_id = members.invite(conn, temp, uid_c, invited_by=uid_admin)
    members.accept_invite(conn, invite_id, uid_c)
    web = _web_key(conn, uid_c)
    assert web["access"] == "write"
    assert str(web["default_label_id"]) == temp

    # A private label: the web key holds it, but the default stays the shared label.
    own = keys.add_label(conn, "own", uid_c)
    web = _web_key(conn, uid_c)
    assert str(web["default_label_id"]) == temp
    held = conn.execute(
        "SELECT count(*) AS n FROM key_labels kl JOIN keys k ON k.id = kl.key_id"
        " WHERE k.user_id = %s AND k.is_web_key AND kl.label_id = %s",
        (uid_c, own),
    ).fetchone()["n"]
    assert held == 1

    # The membership ends: the shared default is gone. The web key picks the oldest
    # private label and keeps the write access; it never picks a shared label by
    # itself.
    members.end_membership(conn, temp, uid_c)
    web = _web_key(conn, uid_c)
    assert web["access"] == "write"
    assert str(web["default_label_id"]) == own
    assert not web["default_lost"]


def test_cli_share_invite_members_end(conn, capsys):
    # Change 1 and change 5 at the CLI: the operator runs share, invite, members
    # and end. The invite output never shows a name clash.
    uid_nu, _, _ = _make_user(conn, "nu", ["circle"])
    # om holds a private label with the name that becomes shared below (change 5).
    uid_om, _, _ = _make_user(conn, "om", ["circle"])
    uid_pi, _, _ = _make_user(conn, "pi", [])

    def run_cli(*argv):
        args = admin_cli.build_parser().parse_args(list(argv))
        return admin_cli._dispatch(conn, args)

    assert run_cli("labels", "share", "circle", "--user", "nu") == 0
    assert "shared label now" in capsys.readouterr().out
    circle_id = admin_cli._shared_label_id(conn, "circle")
    assert members.can_use_label(conn, circle_id, uid_nu)

    # Change 5: the invite of om, who holds the private label of the same name,
    # still gives "invited", and the output shows no clash.
    assert run_cli("labels", "invite", "circle", "--user", "om") == 0
    out = capsys.readouterr().out
    assert "invited" in out
    assert run_cli("labels", "invite", "circle", "--user", "pi") == 0
    capsys.readouterr()

    # pi accepts in their own session, then the operator ends the membership.
    invite_pi = conn.execute(
        "SELECT id FROM label_invites WHERE label_id = %s AND user_id = %s AND state = 'invited'",
        (circle_id, uid_pi),
    ).fetchone()["id"]
    members.accept_invite(conn, str(invite_pi), uid_pi)
    assert run_cli("labels", "end", "circle", "--user", "pi") == 0
    assert "ended" in capsys.readouterr().out
    assert not members.can_use_label(conn, circle_id, uid_pi)

    # The members list shows the owner, the ended membership and the open invite.
    assert run_cli("labels", "members", "circle") == 0
    out = capsys.readouterr().out
    assert "nu" in out
    assert "pi" in out and "ended" in out
    assert "om" in out and "invited" in out

    # A shared label from the CLI: the owner is its first admin member.
    assert run_cli("labels", "add", "club", "--user", "nu", "--shared") == 0
    assert "Shared label 'club'" in capsys.readouterr().out
    club_id = admin_cli._shared_label_id(conn, "club")
    assert members.is_label_admin(conn, club_id, uid_nu)


def test_the_label_term_follows_the_id_link_not_the_name(conn):
    # Bug 1 of the review of PR 169: the visibility of a label term follows the ID
    # link (vocabulary_label_terms, migration 0032), not the name. A and B each
    # hold a private `projx`. The term of A, with its definition, must not reach B
    # (plan line 105 and the scenario of line 206: vocabulary_list gives each key
    # only its own).
    _uid_a, key_a, _ = _make_user(conn, "alpha", ["projx"])
    _uid_b, key_b, _ = _make_user(conn, "beta", ["projx"])
    scope_a = _scope(conn, key_a)
    scope_b = _scope(conn, key_b)
    vocabulary.add_term(
        conn,
        scope_a,
        "label",
        "projx",
        preferred={"en": "Projx of A"},
        definition="private text of A",
    )
    terms_a = {t["code"]: t for t in vocabulary.get_scheme(conn, scope_a, "label")["terms"]}
    terms_b = {t["code"]: t for t in vocabulary.get_scheme(conn, scope_b, "label")["terms"]}
    assert terms_a["projx"]["definition"] == "private text of A"
    assert "projx" not in terms_b  # the term of A does not reach B
    # The counts of the scheme follow the same rule: A sees its own term, B none.
    counts_a = {s["code"]: s["term_count"] for s in vocabulary.list_schemes(conn, scope_a)}
    counts_b = {s["code"]: s["term_count"] for s in vocabulary.list_schemes(conn, scope_b)}
    assert counts_a["label"] == 1
    assert counts_b["label"] == 0


def test_the_web_key_gets_write_access_after_a_membership_end_and_a_private_label(conn):
    # Bug 2 of the review of PR 169: B accepts the shared labels s1 and s2, and the
    # web key gets s1 as its default. The membership in s1 ends: B has no private
    # label, so the web key becomes read-only with the marker (change 3). A private
    # label of the user must give the write access and the default back. A shared
    # label never becomes the default by itself.
    uid_admin, _, _ = _make_user(conn, "alpha", [], role="admin")
    s1 = members.add_shared_label(conn, "s1", uid_admin)
    s2 = members.add_shared_label(conn, "s2", uid_admin)
    uid_b, _, _ = _make_user(conn, "beta", [])
    for label in (s1, s2):
        members.accept_invite(conn, members.invite(conn, label, uid_b, invited_by=uid_admin), uid_b)
    web = _web_key(conn, uid_b)
    assert web["access"] == "write"
    assert str(web["default_label_id"]) == s1
    # The membership in s1 ends. The web key keeps s2, but it lost its default: no
    # private label, so read-only with the marker.
    members.end_membership(conn, s1, uid_b)
    web = _web_key(conn, uid_b)
    assert web["access"] == "read"
    assert web["default_label_id"] is None
    assert web["default_lost"]
    held = conn.execute(
        "SELECT count(*) AS n FROM key_labels kl JOIN keys k ON k.id = kl.key_id"
        " WHERE k.user_id = %s AND k.is_web_key",
        (uid_b,),
    ).fetchone()["n"]
    assert held == 1  # s2 stays with the web key
    # A shared label never becomes the default by itself (change 3): the accept of
    # s3 leaves the web key read-only with the marker.
    s3 = members.add_shared_label(conn, "s3", uid_admin)
    members.accept_invite(conn, members.invite(conn, s3, uid_b, invited_by=uid_admin), uid_b)
    web = _web_key(conn, uid_b)
    assert web["access"] == "read"
    assert web["default_label_id"] is None
    assert web["default_lost"]
    # A private label of the user gives the write access and the default back.
    mine = keys.add_label(conn, "mine", uid_b)
    web = _web_key(conn, uid_b)
    assert web["access"] == "write"
    assert str(web["default_label_id"]) == mine
    assert not web["default_lost"]


def test_the_rename_of_a_shared_label_refuses_a_member_private_label(conn):
    # Bug 3 of the review of PR 169: B is a member of the shared `s1` and holds the
    # private `team`. The rename of `s1` to `Team` would leave B with two labels
    # that resolve alike. The rename is refused, and the error names the member,
    # because only the CLI renames a label and it runs as the operator.
    uid_admin, _, _ = _make_user(conn, "alpha", [], role="admin")
    s1 = members.add_shared_label(conn, "s1", uid_admin)
    uid_b, _, _ = _make_user(conn, "beta", ["team"])
    members.accept_invite(conn, members.invite(conn, s1, uid_b, invited_by=uid_admin), uid_b)
    with pytest.raises(StoreError, match=r"beta.*team"):
        keys.rename_label(conn, "s1", "Team", uid_admin)
    # Nothing changed: the label keeps its name.
    row = conn.execute("SELECT display_name FROM entities WHERE id = %s", (s1,)).fetchone()
    assert row["display_name"] == "s1"
    # The rename works when no active member holds the name.
    keys.rename_label(conn, "s1", "crew", uid_admin)
    assert members.label_name(conn, s1) == "crew"
