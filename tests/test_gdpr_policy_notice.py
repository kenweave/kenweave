"""Step 3 of the GDPR plan (docs/plans/done/gdpr-support-plan.md): the policy of a label,
the notices and the last contact.

The tests run through the tool functions, as test_sources.py does, on the shared test
database of the seed. Each test runs in a transaction that rolls back. The lines of the
plan are "The policy" and "The notice". The leak rule has a test that names the rule.
"""

from datetime import date, timedelta

import pytest

from kenweave import periods, service
from kenweave.errors import StoreError

from .conftest import World, _fresh_database, set_db_settings

PAGE = "https://harbor-bridge.example.org"
URL_A = "https://policy-a.example.org"
URL_B = "https://policy-b.example.org"


def code_of(func, *args, **kw) -> str:
    """The error code of a call that must fail."""
    with pytest.raises(StoreError) as error:
        func(*args, **kw)
    return error.value.code


def message_of(func, *args, **kw) -> str:
    with pytest.raises(StoreError) as error:
        func(*args, **kw)
    return error.value.message


def source_rows(conn, person_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT field, item, kind, url, purpose, obtained_on, status, notice_due,"
        " notice_given_on FROM fact_sources WHERE target_type = 'entity' AND target_id = %s"
        " ORDER BY field, coalesce(item, '')",
        (person_id,),
    ).fetchall()
    return [dict(r) for r in rows]


# --- the policy of a label (part 2) ------------------------------------------------------


def test_the_store_makes_no_policy_row_of_its_own(conn, ids):
    # The migration and the seed make no row of the table: the store holds no legal words,
    # so the label `family` has no reviews and no deadlines, until the operator sets them.
    count = conn.execute("SELECT count(*) AS n FROM label_policies").fetchone()["n"]
    assert count == 0
    assert service.get_label_policy(conn, None, ids["label:work"]) is None
    assert service.effective_policy(conn, ids["jan"]) is None


def test_set_show_and_clear_the_policy_of_a_label(conn, ids):
    work = ids["label:work"]
    out = service.set_label_policy(
        conn,
        None,
        work,
        review_no_contact_days=730,
        review_web_days=365,
        notice_days=30,
        lookup_needs_purpose=True,
        policy_url=URL_A,
    )
    assert out["review_no_contact_days"] == 730
    assert out["review_web_days"] == 365
    assert out["notice_days"] == 30
    assert out["lookup_needs_purpose"] is True
    assert out["policy_url"] == URL_A
    # One row per label. The second call updates the same row.
    assert service.get_label_policy(conn, None, work)["policy_url"] == URL_A
    out = service.set_label_policy(conn, None, work, notice_days=60)
    assert out["notice_days"] == 60 and out["review_no_contact_days"] is None
    count = conn.execute("SELECT count(*) AS n FROM label_policies").fetchone()["n"]
    assert count == 1
    # The audit rows of the three actions.
    rows = conn.execute(
        "SELECT tool, action, old_values, new_values FROM audit_log WHERE target_id = %s"
        " AND target_type = 'entity' ORDER BY at",
        (work,),
    ).fetchall()
    tools = [(r["tool"], r["action"]) for r in rows if r["tool"] == "set_label_policy"]
    assert tools == [("set_label_policy", "create"), ("set_label_policy", "update")]
    assert rows[0]["new_values"]["notice_days"] == 30
    assert rows[1]["old_values"]["notice_days"] == 30
    service.clear_label_policy(conn, None, work)
    assert service.get_label_policy(conn, None, work) is None
    rows = conn.execute(
        "SELECT action FROM audit_log WHERE target_id = %s"
        " AND target_type = 'entity' AND tool = 'clear_label_policy'",
        (work,),
    ).fetchall()
    assert [r["action"] for r in rows] == ["delete"]


def test_the_policy_of_two_labels_is_the_shorter_period(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    greta = service.create_person(
        conn,
        family_bot,
        name="Greta two labels",
        labels=[ids["label:family"], ids["label:daycare"]],
    )["person"]["id"]
    service.set_label_policy(
        conn,
        None,
        ids["label:family"],
        review_no_contact_days=90,
        review_web_days=30,
        notice_days=20,
        lookup_needs_purpose=True,
        policy_url=URL_A,
    )
    service.set_label_policy(
        conn,
        None,
        ids["label:daycare"],
        review_no_contact_days=730,
        review_web_days=365,
        notice_days=30,
        lookup_needs_purpose=False,
        policy_url=URL_B,
    )
    policy = service.effective_policy(conn, greta)
    # The shorter period of each rule of the two labels.
    assert policy["review_no_contact_days"] == 90
    assert policy["review_web_days"] == 30
    assert policy["notice_days"] == 20
    assert policy["lookup_needs_purpose"] is True
    assert policy["policy_url"] == URL_A


def test_a_label_without_a_policy_gives_no_reviews_and_no_deadlines(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    ada = service.create_person(conn, family_bot, name="Ada no policy")["person"]["id"]
    assert service.effective_policy(conn, ada) is None
    service.set_person(
        conn, family_bot, ada, interests=["Jazz"], source={"kind": "web", "url": PAGE}
    )
    assert [r["notice_due"] for r in source_rows(conn, ada)] == [None]


def test_a_key_without_the_label_cannot_touch_the_policy(conn, scope_of, ids):
    family_bot = scope_of("family-bot")  # holds family and daycare, not work
    assert code_of(service.get_label_policy, conn, family_bot, ids["label:work"]) == "not_found"
    assert code_of(service.set_label_policy, conn, family_bot, ids["label:work"]) == "not_found"
    network_bot = scope_of("network-bot")  # holds work, not family
    assert code_of(service.get_label_policy, conn, network_bot, ids["label:family"]) == "not_found"
    assert (
        code_of(service.clear_label_policy, conn, network_bot, ids["label:family"]) == "not_found"
    )


def test_a_read_key_cannot_set_the_policy(conn, scope_of, ids):
    cos_bot = scope_of("cos-bot")  # read access
    assert code_of(service.set_label_policy, conn, cos_bot, ids["label:family"]) == "read_only"
    assert code_of(service.clear_label_policy, conn, cos_bot, ids["label:family"]) == "read_only"


def test_set_the_policy_refuses_a_bad_value(conn, ids):
    work = ids["label:work"]
    assert code_of(service.set_label_policy, conn, None, work, notice_days=0) == "invalid_input"
    assert code_of(service.set_label_policy, conn, None, work, notice_days=-5) == "invalid_input"
    assert code_of(service.set_label_policy, conn, None, work, notice_days="30") == "invalid_input"
    assert code_of(service.set_label_policy, conn, None, work, policy_url="   ") == "invalid_input"
    # The label of a person is not a label.
    assert code_of(service.get_label_policy, conn, None, ids["jan"]) == "not_found"
    assert code_of(service.get_label_policy, conn, None, "not a uuid") == "not_found"


def test_a_web_source_without_a_purpose_fails_with_the_label(conn, scope_of, ids):
    network_bot = scope_of("network-bot")
    service.set_label_policy(conn, None, ids["label:work"], lookup_needs_purpose=True)
    # jan holds the label work. The error names the label and says how to fix the call.
    message = message_of(
        service.set_person,
        conn,
        network_bot,
        ids["jan"],
        interests=["Sailing"],
        source={"kind": "web", "url": PAGE},
    )
    assert "'work'" in message and "purpose" in message
    # The same call with a purpose goes through.
    service.set_person(
        conn,
        network_bot,
        ids["jan"],
        interests=["Sailing"],
        source={"kind": "web", "url": PAGE, "purpose": "the lookup"},
    )
    # A new person gets the label work from the key. The check sees the new label too.
    greta = service.create_person(conn, network_bot, name="Greta lookup")["person"]["id"]
    message = message_of(
        service.set_person,
        conn,
        network_bot,
        greta,
        interests=["Chess"],
        source={"kind": "web", "url": PAGE},
    )
    assert "'work'" in message and "purpose" in message
    # A source of another kind needs no purpose.
    service.set_person(
        conn, network_bot, greta, interests=["Chess"], source={"kind": "other_person"}
    )
    service.clear_label_policy(conn, None, ids["label:work"])
    # Without the policy the same call goes through.
    service.set_person(
        conn, network_bot, ids["jan"], interests=["Sailing"], source={"kind": "web", "url": PAGE}
    )


def test_the_purpose_error_names_only_a_label_the_key_holds(conn, scope_of, ids):
    # The check applies the policy of all the labels of the person, but the error names
    # only a label the key holds, so it does not leak a hidden label.
    service.set_label_policy(conn, None, ids["label:work"], lookup_needs_purpose=True)
    family_bot = scope_of("family-bot")  # holds family and daycare, not work
    message = message_of(
        service.set_person,
        conn,
        family_bot,
        ids["jan"],
        interests=["Diving"],
        source={"kind": "web", "url": PAGE},
    )
    # The call fails and says how to fix it, but it names no label.
    assert "purpose" in message and "work" not in message
    # A key that holds the label gets the named label.
    network_bot = scope_of("network-bot")
    message = message_of(
        service.set_person,
        conn,
        network_bot,
        ids["jan"],
        interests=["Diving"],
        source={"kind": "web", "url": PAGE},
    )
    assert "'work'" in message and "purpose" in message
    service.clear_label_policy(conn, None, ids["label:work"])


def test_a_non_uuid_person_id_with_a_source_gives_the_normal_error(conn, scope_of, ids):
    # The review of PR 94: the purpose check queries only the checked IDs, so a value that
    # is not a UUID gives the normal error, not a database error.
    network_bot = scope_of("network-bot")
    # A person_id that is not a UUID gives the normal error, with a policy that needs a
    # purpose as well.
    service.set_label_policy(conn, None, ids["label:work"], lookup_needs_purpose=True)
    assert (
        code_of(
            service.set_person,
            conn,
            network_bot,
            "not a uuid",
            interests=["Diving"],
            source={"kind": "web", "url": PAGE},
        )
        == "not_found"
    )
    service.clear_label_policy(conn, None, ids["label:work"])
    # The query of the check gets only the checked IDs: a value that is not a UUID must
    # not go into the cast of the query.
    people = service._person_ids(conn, [ids["jan"], "not a uuid"])
    assert people == [ids["jan"]]
    # Through the tools, a mixed list gives the normal error of the bad link.
    assert (
        code_of(
            service.add_note,
            conn,
            network_bot,
            "A note with a bad link",
            linked_ids=[ids["jan"], "not a uuid"],
            source={"kind": "web", "url": PAGE},
        )
        == "not_found"
    )


# --- the notice (part 3) ------------------------------------------------------------------


def test_a_new_source_gets_the_deadline_when_a_label_has_a_policy(conn, scope_of, ids):
    network_bot = scope_of("network-bot")
    service.set_label_policy(conn, None, ids["label:work"], notice_days=30)
    greta = service.create_person(conn, network_bot, name="Greta notice")["person"]["id"]
    service.set_person(
        conn,
        network_bot,
        greta,
        interests=["Jazz"],
        source={"kind": "web", "url": PAGE, "purpose": "the lookup"},
    )
    row = source_rows(conn, greta)[0]
    assert row["notice_due"] == periods.today() + timedelta(days=30)
    # A source of another kind gets no deadline.
    service.set_person(
        conn,
        network_bot,
        greta,
        skills=["Singing"],
        source={"kind": "from_person", "purpose": "told by the user"},
    )
    assert source_rows(conn, greta)[1]["notice_due"] is None


def test_no_deadline_when_the_policy_comes_later(conn, scope_of, ids):
    # Decision 5: the source that exists before the policy gets no deadline, also when a
    # policy comes later. The write of the policy sets no deadline on an existing row.
    network_bot = scope_of("network-bot")
    greta = service.create_person(conn, network_bot, name="Greta early")["person"]["id"]
    service.set_person(
        conn,
        network_bot,
        greta,
        interests=["Jazz"],
        source={"kind": "web", "url": PAGE, "purpose": "the lookup"},
    )
    assert source_rows(conn, greta)[0]["notice_due"] is None
    service.set_label_policy(conn, None, ids["label:work"], notice_days=30)
    assert source_rows(conn, greta)[0]["notice_due"] is None
    # A new write of the source gets the deadline.
    service.set_person(
        conn,
        network_bot,
        greta,
        interests=["Chess"],
        source={"kind": "web", "url": PAGE, "purpose": "the lookup"},
    )
    assert source_rows(conn, greta)[0]["notice_due"] == periods.today() + timedelta(days=30)


def test_record_notice_closes_the_open_notices(conn, scope_of, ids):
    network_bot = scope_of("network-bot")
    service.set_label_policy(conn, None, ids["label:work"], notice_days=30)
    greta = service.create_person(conn, network_bot, name="Greta told")["person"]["id"]
    club = service.set_place(conn, network_bot, name="Greta club")["place"]["id"]
    # Two open notices of greta: the web source of a value, and the web source of a
    # member_of link.
    service.set_person(
        conn,
        network_bot,
        greta,
        interests=["Jazz"],
        source={"kind": "web", "url": PAGE, "purpose": "the lookup"},
    )
    service.add_relation(
        conn,
        network_bot,
        greta,
        "member_of",
        club,
        source={"kind": "web", "url": PAGE, "purpose": "the lookup"},
    )
    open_rows = conn.execute(
        "SELECT notice_given_on FROM fact_sources WHERE target_type = 'entity' AND"
        " target_id = %s AND kind = 'web'"
        " UNION ALL SELECT notice_given_on FROM fact_sources fs"
        " JOIN relations r ON r.id = fs.target_id"
        " WHERE fs.target_type = 'relation' AND fs.kind = 'web'"
        " AND (r.subject_id = %s OR r.object_id = %s)",
        (greta, greta, greta),
    ).fetchall()
    assert len(open_rows) == 2 and all(r["notice_given_on"] is None for r in open_rows)
    out = service.record_notice(
        conn, network_bot, greta, given_on=date(2026, 3, 1), channel="Email", text="the notice"
    )
    assert out["closed"] == 2
    assert out["person"]["id"] == greta
    closed = conn.execute(
        "SELECT notice_given_on FROM fact_sources WHERE target_type = 'entity' AND"
        " target_id = %s AND kind = 'web'"
        " UNION ALL SELECT notice_given_on FROM fact_sources fs"
        " JOIN relations r ON r.id = fs.target_id"
        " WHERE fs.target_type = 'relation' AND fs.kind = 'web'"
        " AND (r.subject_id = %s OR r.object_id = %s)",
        (greta, greta, greta),
    ).fetchall()
    assert [r["notice_given_on"] for r in closed] == [date(2026, 3, 1), date(2026, 3, 1)]
    # The audit row holds the day, the channel and the text, where the plan gives no
    # place of their own. The channel is kept in the lower case.
    row = conn.execute(
        "SELECT tool, action, new_values FROM audit_log WHERE target_id = %s"
        " AND target_type = 'entity' AND tool = 'record_notice'",
        (greta,),
    ).fetchone()
    assert row["tool"] == "record_notice" and row["action"] == "update"
    assert row["new_values"]["given_on"] == "2026-03-01"
    assert row["new_values"]["channel"] == "email"
    assert row["new_values"]["text"] == "the notice"
    assert row["new_values"]["notices"] == 2
    # A second call closes nothing, and writes an audit row with the count zero.
    out = service.record_notice(conn, network_bot, greta, given_on=date(2026, 3, 2), channel="Mail")
    assert out["closed"] == 0


def test_record_notice_closes_only_the_notices_the_key_sees(conn, scope_of, custom_scope, ids):
    # The leak rule of step 2: a source shows only where its value shows. A key without
    # the field group of the value sees no source of it, and record_notice leaves its
    # notice open.
    network_bot = scope_of("network-bot")
    service.set_label_policy(conn, None, ids["label:work"], notice_days=30)
    greta = service.create_person(conn, network_bot, name="Greta hidden")["person"]["id"]
    service.set_person(
        conn,
        network_bot,
        greta,
        interests=["Jazz"],
        source={"kind": "web", "url": PAGE, "purpose": "the lookup"},
    )
    # The key sees the person, but not the field group properties.
    k1 = custom_scope({"g": greta}, ["g"], fields=("relations", "gender"), write=True)
    out = service.record_notice(conn, k1, greta, given_on=date(2026, 3, 1), channel="Email")
    assert out["closed"] == 0
    assert source_rows(conn, greta)[0]["notice_given_on"] is None
    # The key that sees the value closes the notice.
    out = service.record_notice(
        conn, network_bot, greta, given_on=date(2026, 3, 1), channel="Email"
    )
    assert out["closed"] == 1
    assert source_rows(conn, greta)[0]["notice_given_on"] == date(2026, 3, 1)


def test_record_notice_refuses_a_forgotten_person(conn, scope_of, ids):
    network_bot = scope_of("network-bot")
    service.forget_person(conn, network_bot, ids["jan"], "jan")
    assert (
        code_of(
            service.record_notice,
            conn,
            network_bot,
            ids["jan"],
            given_on=date(2026, 3, 1),
            channel="Email",
        )
        == "invalid_input"
    )


def test_record_notice_refuses_a_bad_call(conn, scope_of, ids):
    network_bot = scope_of("network-bot")
    cos_bot = scope_of("cos-bot")  # read access
    greta = service.create_person(conn, network_bot, name="Greta refused")["person"]["id"]
    future = periods.today() + timedelta(days=1)
    assert (
        code_of(service.record_notice, conn, network_bot, greta, given_on=future, channel="Email")
        == "invalid_input"
    )
    assert (
        code_of(
            service.record_notice, conn, network_bot, greta, given_on=date(2026, 3, 1), channel="  "
        )
        == "invalid_input"
    )
    assert (
        code_of(
            service.record_notice, conn, cos_bot, greta, given_on=date(2026, 3, 1), channel="Email"
        )
        == "read_only"
    )


# --- the last contact (part 4) -------------------------------------------------------------


def test_contacted_on_keeps_the_latest_date(conn, scope_of, ids):
    network_bot = scope_of("network-bot")
    service.set_person(conn, network_bot, ids["jan"], contacted_on="2026-05-01")
    day = conn.execute("SELECT contacted_on FROM entities WHERE id = %s", (ids["jan"],)).fetchone()
    assert day["contacted_on"] == date(2026, 5, 1)
    # An earlier date does not move the day.
    service.set_person(conn, network_bot, ids["jan"], contacted_on="2026-04-01")
    day = conn.execute("SELECT contacted_on FROM entities WHERE id = %s", (ids["jan"],)).fetchone()
    assert day["contacted_on"] == date(2026, 5, 1)
    # A later date moves it.
    service.set_person(conn, network_bot, ids["jan"], contacted_on="2026-06-01")
    day = conn.execute("SELECT contacted_on FROM entities WHERE id = %s", (ids["jan"],)).fetchone()
    assert day["contacted_on"] == date(2026, 6, 1)
    # A future day and a bad format are refused.
    future = (periods.today() + timedelta(days=1)).isoformat()
    assert (
        code_of(service.set_person, conn, network_bot, ids["jan"], contacted_on=future)
        == "invalid_input"
    )
    assert (
        code_of(service.set_person, conn, network_bot, ids["jan"], contacted_on="05-06-2026")
        == "invalid_input"
    )
    # A read key cannot set a day.
    cos_bot = scope_of("cos-bot")
    assert (
        code_of(service.set_person, conn, cos_bot, ids["jan"], contacted_on="2026-06-02")
        == "read_only"
    )


def test_last_contact_is_the_latest_of_the_three_dates(conn, scope_of, ids):
    network_bot = scope_of("network-bot")
    family_bot = scope_of("family-bot")
    # The bot sets a day, an event the person attends, and a note with the person as
    # source. The last contact is the latest of the three, for a key that sees all three.
    service.set_person(conn, network_bot, ids["jan"], contacted_on="2026-05-01")
    service.add_relation(conn, family_bot, ids["jan"], "attends", ids["party"])
    service.add_note(
        conn,
        family_bot,
        "The last call",
        date=date(2026, 8, 15),
        source_id=ids["jan"],
        linked_ids=[ids["jan"]],
    )
    person = service.get_person(conn, family_bot, ids["jan"])
    assert person["person"]["properties"]["last_contact"] == "2026-08-15"
    # A person without a contact, an event or a note has no day.
    ada = service.create_person(conn, network_bot, name="Ada silent")["person"]["id"]
    person = service.get_person(conn, network_bot, ada)
    assert person["person"]["properties"].get("last_contact") is None
    # A key without the field group properties sees no last contact.
    person = service.get_person(conn, scope_of("cos-bot"), ids["jan"])
    assert "last_contact" not in person["person"].get("properties", {})


def test_a_hidden_event_does_not_move_the_last_contact(conn, scope_of, custom_scope, ids):
    # The rule of the plan: an event the key cannot see must not move the day.
    family_bot = scope_of("family-bot")
    network_bot = scope_of("network-bot")
    service.set_person(conn, network_bot, ids["jan"], contacted_on="2026-05-01")
    service.add_relation(conn, family_bot, ids["jan"], "attends", ids["party"])
    # the network bot sees the day of the contact, but not the party (network_bot does not hold
    # the label daycare of the event).
    person = service.get_person(conn, network_bot, ids["jan"])
    assert person["person"]["properties"]["last_contact"] == "2026-05-01"
    # the family bot sees the party and gets its day.
    person = service.get_person(conn, family_bot, ids["jan"])
    assert person["person"]["properties"]["last_contact"] == "2026-06-20"


def test_a_hidden_note_does_not_move_the_last_contact(conn, scope_of, custom_scope, ids):
    # The note rule: a key that holds none of the labels of the note sees no note.
    family_bot = scope_of("family-bot")  # the note gets the label family
    network_bot = scope_of("network-bot")
    service.set_person(conn, network_bot, ids["jan"], contacted_on="2026-05-01")
    service.add_note(
        conn,
        family_bot,
        "The family note",
        date=date(2026, 9, 1),
        source_id=ids["jan"],
        linked_ids=[ids["jan"]],
    )
    # the network bot does not hold the label family. The note must not move the day.
    person = service.get_person(conn, network_bot, ids["jan"])
    assert person["person"]["properties"]["last_contact"] == "2026-05-01"
    # the family bot holds the label of the note and gets the day of the note.
    person = service.get_person(conn, family_bot, ids["jan"])
    assert person["person"]["properties"]["last_contact"] == "2026-09-01"


def test_a_future_event_does_not_move_the_last_contact(conn, scope_of, ids):
    # The store counts only days up to today: a planned event must not move the day, so a
    # future date never blocks the review of step 4.
    from kenweave import events

    family_bot = scope_of("family-bot")
    network_bot = scope_of("network-bot")
    service.set_person(conn, network_bot, ids["jan"], contacted_on="2026-05-01")
    future = periods.today() + timedelta(days=30)
    events.add_event(conn, family_bot, "The coming party", date=future, people_ids=[ids["jan"]])
    person = service.get_person(conn, family_bot, ids["jan"])
    assert person["person"]["properties"]["last_contact"] == "2026-05-01"
    # A note with a future date does not move the day either.
    events_day = future + timedelta(days=1)
    service.add_note(
        conn,
        family_bot,
        "A note from the future",
        date=events_day,
        source_id=ids["jan"],
        linked_ids=[ids["jan"]],
    )
    person = service.get_person(conn, family_bot, ids["jan"])
    assert person["person"]["properties"]["last_contact"] == "2026-05-01"


def test_forget_removes_the_contacted_on(conn, scope_of, ids):
    network_bot = scope_of("network-bot")
    service.set_person(conn, network_bot, ids["jan"], contacted_on="2026-05-01")
    service.forget_person(conn, network_bot, ids["jan"], "jan")
    day = conn.execute("SELECT contacted_on FROM entities WHERE id = %s", (ids["jan"],)).fetchone()
    assert day["contacted_on"] is None


def test_forget_blanks_the_values_of_the_notice_audit_row(conn, scope_of, ids):
    # The redact of the forget covers the audit rows of record_notice: the notice text is
    # personal data, and it goes with the person.
    network_bot = scope_of("network-bot")
    greta = service.create_person(conn, network_bot, name="Greta forget")["person"]["id"]
    service.set_person(
        conn,
        network_bot,
        greta,
        interests=["Jazz"],
        source={"kind": "web", "url": PAGE, "purpose": "the lookup"},
    )
    service.record_notice(
        conn, network_bot, greta, given_on=date(2026, 6, 1), channel="Email", text="The notice"
    )
    query = (
        "SELECT old_values, new_values FROM audit_log"
        " WHERE tool = 'record_notice' AND target_id = %s"
    )
    row = conn.execute(query, (greta,)).fetchone()
    assert row["new_values"]["text"] == "The notice"
    service.forget_person(conn, network_bot, greta, "Greta forget")
    row = conn.execute(query, (greta,)).fetchone()
    assert row["old_values"] is None and row["new_values"] is None


def test_merge_keeps_the_latest_contacted_on(conn, scope_of, ids):
    from kenweave.merge import merge_person

    family_bot = scope_of("family-bot")
    ada = service.create_person(conn, family_bot, name="Ada merge")["person"]["id"]
    ben = service.create_person(conn, family_bot, name="Ben merge")["person"]["id"]
    service.set_person(conn, family_bot, ada, contacted_on="2026-04-01")
    service.set_person(conn, family_bot, ben, contacted_on="2026-05-01")
    merge_person(conn, family_bot, ada, ben, resolve={"name": "keep"})
    day = conn.execute("SELECT contacted_on FROM entities WHERE id = %s", (ada,)).fetchone()
    assert day["contacted_on"] == date(2026, 5, 1)


def test_the_export_gives_the_notice_fields(conn, scope_of, ids):
    network_bot = scope_of("network-bot")
    service.set_label_policy(conn, None, ids["label:work"], notice_days=30)
    greta = service.create_person(conn, network_bot, name="Greta file")["person"]["id"]
    service.set_person(
        conn,
        network_bot,
        greta,
        interests=["Jazz"],
        source={"kind": "web", "url": PAGE, "purpose": "the lookup"},
    )
    service.set_person(conn, network_bot, greta, contacted_on="2026-05-01")
    service.record_notice(conn, network_bot, greta, given_on=date(2026, 6, 1), channel="Email")
    data = service.export_person(conn, network_bot, greta)
    source = data["sources"][0]
    assert source["notice_due"] == (periods.today() + timedelta(days=30)).isoformat()
    assert source["notice_given_on"] == "2026-06-01"
    assert data["person"]["properties"]["last_contact"] == "2026-05-01"


# --- the CLI of the policy ----------------------------------------------------------------


def test_the_cli_policy_commands(monkeypatch, capsys):
    """The commands of the plan, on a database of their own, because the commands commit."""
    import psycopg
    from psycopg.rows import dict_row

    from kenweave import admin_cli, seed
    from kenweave.migrate import migrate

    url = _fresh_database("people_policy_cli_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        seed.load(conn)
    set_db_settings(monkeypatch, World(url, {}))

    def run(*argv: str) -> tuple[int, str, str]:
        code = admin_cli.run(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err

    code, _, _ = run(
        "policy",
        "set",
        "--label",
        "work",
        "--review-no-contact-days",
        "730",
        "--review-web-days",
        "365",
        "--notice-days",
        "30",
        "--lookup-needs-purpose",
        "--policy-url",
        URL_A,
    )
    assert code == 0
    code, out, _ = run("policy", "show", "--label", "work")
    assert code == 0
    assert out.strip() == f"work\tno_contact=730\tweb=365\tnotice=30\tpurpose=yes\turl={URL_A}"
    code, out, err = run("policy", "show")
    assert code == 0 and "1 policies." in err and "work\tno_contact=730" in out
    code, _, _ = run("policy", "set", "--label", "work", "--notice-days", "60")
    assert code == 0
    code, out, _ = run("policy", "show", "--label", "work")
    assert out.strip() == "work\tno_contact=-\tweb=-\tnotice=60\tpurpose=no\turl=-"
    code, _, _ = run("policy", "clear", "--label", "work")
    assert code == 0
    code, out, err = run("policy", "show", "--label", "work")
    assert code == 0 and out.strip() == "" and "has no policy" in err
    code, out, err = run("policy", "set", "--label", "nope", "--notice-days", "30")
    assert code == 2 and "does not exist" in err
