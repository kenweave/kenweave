"""Profile links in properties (docs/plans/done/profiles-plan.md).

A profile is a page of a person on a site. The link lives in `properties.profiles`,
so the field group `properties` gates it, as for every property.
"""

import pytest

from kenweave import importer, service, vcard
from kenweave.errors import StoreError
from kenweave.importer import ADD, CREATE, Decision


def code_of(*args, **kw):
    with pytest.raises(StoreError) as error:
        service.set_person(*args, **kw)
    return error.value.code


def profiles_of(conn, scope, person_id: str):
    return service.get_person(conn, scope, person_id)["person"]["properties"].get("profiles")


def test_set_person_stores_profiles(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    out = service.set_person(
        conn,
        family_bot,
        jan,
        profiles=[{"site": "LinkedIn", "url": "https://www.linkedin.com/in/jan-vos"}],
    )
    assert out["changed"] == ["profiles"]
    assert out["person"]["properties"]["profiles"] == [
        {"site": "linkedin", "url": "https://www.linkedin.com/in/jan-vos"}
    ]
    assert profiles_of(conn, family_bot, jan) == [
        {"site": "linkedin", "url": "https://www.linkedin.com/in/jan-vos"}
    ]


def test_the_list_replaces_the_stored_list(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    service.set_person(
        conn,
        family_bot,
        jan,
        profiles=[
            {"site": "linkedin", "url": "https://www.linkedin.com/in/jan-vos"},
            {"site": "github", "url": "https://github.com/jan-vos"},
        ],
    )
    out = service.set_person(
        conn, family_bot, jan, profiles=[{"site": "website", "url": "https://jvos.example"}]
    )
    assert out["person"]["properties"]["profiles"] == [
        {"site": "website", "url": "https://jvos.example"}
    ]


def test_an_empty_list_clears_the_profiles(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    service.set_person(conn, family_bot, jan, profiles=[{"site": "x", "url": "https://x.example"}])
    out = service.set_person(conn, family_bot, jan, profiles=[])
    assert out["changed"] == ["profiles"]
    assert out["person"]["properties"].get("profiles") is None
    assert "profiles" not in out["person"]["properties"]


def test_a_left_out_list_stays(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    service.set_person(conn, family_bot, jan, profiles=[{"site": "x", "url": "https://x.example"}])
    out = service.set_person(conn, family_bot, jan, description="the new neighbour of the street")
    assert out["changed"] == ["description"]
    assert profiles_of(conn, family_bot, jan) == [{"site": "x", "url": "https://x.example"}]


def test_a_new_person_with_profiles(conn, scope_of):
    family_bot = scope_of("family-bot")
    out = service.set_person(
        conn,
        family_bot,
        name="Femke Profile",
        profiles=[{"site": "linkedin", "url": "https://www.linkedin.com/in/femke"}],
    )
    assert out["created"] and out["changed"] == ["name", "profiles"]
    pid = out["person"]["id"]
    assert profiles_of(conn, family_bot, pid) == [
        {"site": "linkedin", "url": "https://www.linkedin.com/in/femke"}
    ]


# The input rules of the profile list. One row is the happy case; the rest fail with
# invalid_input.
PROFILE_INPUT_RULES = [
    # A URL without http:// or https:// fails.
    ([{"site": "x", "url": "x.example"}], "invalid_input"),
    # A profile without a site fails.
    ([{"url": "https://x.example"}], "invalid_input"),
    # An exact duplicate of site and url fails.
    (
        [{"site": "x", "url": "https://x.example"}, {"site": "x", "url": "https://x.example"}],
        "invalid_input",
    ),
    # A URL of more than 2000 characters fails.
    ([{"site": "x", "url": "https://x.example/" + "a" * 2000}], "invalid_input"),
    # The same site with a second URL is allowed.
    (
        [
            {"site": "website", "url": "https://work.example"},
            {"site": "website", "url": "https://home.example"},
        ],
        None,
    ),
]


@pytest.mark.parametrize(("profiles", "expected"), PROFILE_INPUT_RULES)
def test_profile_rules(conn, scope_of, ids, profiles, expected):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    if expected:
        assert code_of(conn, family_bot, jan, profiles=profiles) == expected
        return
    out = service.set_person(conn, family_bot, jan, profiles=profiles)
    assert len(out["person"]["properties"]["profiles"]) == 2


def test_a_key_without_the_group_cannot_touch_the_profiles(conn, scope_of, ids):
    leak = scope_of("leak")
    hendrik = ids["hendrik"]
    # The leak key writes, but it holds no field groups at all for properties.
    assert "properties" not in scope_of("leak").fields
    assert (
        code_of(conn, leak, hendrik, profiles=[{"site": "x", "url": "https://x.example"}])
        == "forbidden_field"
    )
    # The answer of get_person holds no properties at all.
    assert "properties" not in service.get_person(conn, leak, hendrik)["person"]
    # A write through the normal fields still works for the leak key.
    out = service.set_person(conn, leak, hendrik, gender="male")
    assert "properties" not in out["person"]


def test_create_person_with_profiles_directly(conn, scope_of):
    family_bot = scope_of("family-bot")
    out = service.create_person(
        conn,
        family_bot,
        name="Ida Property",
        profiles=[{"site": "github", "url": "https://github.com/ida"}],
    )
    pid = out["person"]["id"]
    assert profiles_of(conn, family_bot, pid) == [
        {"site": "github", "url": "https://github.com/ida"}
    ]


def test_a_key_without_the_group_cannot_create_with_profiles(conn, scope_of):
    leak = scope_of("leak")
    assert (
        code_of(
            conn,
            leak,
            name="No Profile Here",
            profiles=[{"site": "x", "url": "https://x.example"}],
        )
        == "forbidden_field"
    )


# --- the vCard reader ---------------------------------------------------------------


def test_a_social_profile_line_becomes_a_profile():
    c = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Test Person\n"
        "X-SOCIALPROFILE;type=LinkedIn;u-user=j:https://www.linkedin.com/in/j\nEND:VCARD"
    )[0]
    assert c.profiles == [{"site": "linkedin", "url": "https://www.linkedin.com/in/j"}]
    assert "X-SOCIALPROFILE" not in c.ignored


def test_a_social_profile_without_a_type_is_a_website():
    c = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Test Person\n"
        "X-SOCIALPROFILE:https://person.example\nEND:VCARD"
    )[0]
    assert c.profiles == [{"site": "website", "url": "https://person.example"}]


def test_a_social_profile_with_an_empty_url_is_ignored():
    c = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Test Person\nX-SOCIALPROFILE;type=linkedin:\nEND:VCARD"
    )[0]
    assert c.profiles == []
    assert "X-SOCIALPROFILE" in c.ignored


def test_a_value_that_is_not_a_link_is_ignored():
    # iPhone writes values that are not links, for example x-apple:name.
    c = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Test Person\n"
        "X-SOCIALPROFILE;type=linkedin;u-user=l:x-apple:linkedin_profile\nEND:VCARD"
    )[0]
    assert c.profiles == []
    assert "X-SOCIALPROFILE" in c.ignored


def test_a_javascript_value_is_not_a_profile():
    c = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Test Person\n"
        "X-SOCIALPROFILE;type=linkedin:javascript:alert(1)\nEND:VCARD"
    )[0]
    assert c.profiles == []
    assert "X-SOCIALPROFILE" in c.ignored


def test_telegram_still_a_channel_and_linkedin_a_profile():
    c = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Test Person\n"
        "X-SOCIALPROFILE;type=telegram;x-user=t:https://t.me/t\n"
        "X-SOCIALPROFILE;type=linkedin;u-user=l:https://www.linkedin.com/in/l\nEND:VCARD"
    )[0]
    assert {"kind": "telegram", "value": "t", "preferred": False} in c.channels
    assert c.profiles == [{"site": "linkedin", "url": "https://www.linkedin.com/in/l"}]
    assert "X-SOCIALPROFILE" not in c.ignored


# --- the import ----------------------------------------------------------------------


def test_import_create_with_a_profile(conn, scope_of):
    family_bot = scope_of("family-bot")
    c = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Niek Import\nUID:niek-1\n"
        "X-SOCIALPROFILE;type=linkedin;u-user=n:https://www.linkedin.com/in/niek\nEND:VCARD"
    )[0]
    report = importer.apply(conn, family_bot, [c], {0: Decision(CREATE)})
    pid = report[0]["person_id"]
    assert profiles_of(conn, family_bot, pid) == [
        {"site": "linkedin", "url": "https://www.linkedin.com/in/niek"}
    ]


def test_a_card_with_a_non_link_social_value_imports(conn, scope_of):
    family_bot = scope_of("family-bot")
    # The x-apple value is not a link. The card imports, and the link is the profile.
    c = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Non Link Import\nUID:non-link-1\n"
        "X-SOCIALPROFILE;type=linkedin;u-user=n:x-apple:linkedin_profile\n"
        "X-SOCIALPROFILE;type=github;u-user=n:https://github.com/non-link\nEND:VCARD"
    )[0]
    report = importer.apply(conn, family_bot, [c], {0: Decision(CREATE)})
    assert report[0]["action"] == CREATE
    pid = report[0]["person_id"]
    assert profiles_of(conn, family_bot, pid) == [
        {"site": "github", "url": "https://github.com/non-link"}
    ]
    assert "X-SOCIALPROFILE" in c.ignored


def test_import_add_to_adds_the_missing_profile_once(conn, scope_of, ids):
    family_bot = scope_of("family-bot")
    jan = ids["jan"]
    c = vcard.parse(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Jan Vos\nUID:jan-vos\n"
        "X-SOCIALPROFILE;type=github;u-user=j:https://github.com/jan-vos\nEND:VCARD"
    )[0]
    # The person has a profile on another site.
    service.set_person(
        conn,
        family_bot,
        jan,
        profiles=[{"site": "linkedin", "url": "https://www.linkedin.com/in/jan-vos"}],
    )
    importer.apply(conn, family_bot, [c], {0: Decision(ADD, jan, use_address=False)})
    assert profiles_of(conn, family_bot, jan) == [
        {"site": "linkedin", "url": "https://www.linkedin.com/in/jan-vos"},
        {"site": "github", "url": "https://github.com/jan-vos"},
    ]
    # A second import of the same card adds nothing.
    before = conn.execute(
        "SELECT count(*) AS n FROM audit_log WHERE target_id = %s", (jan,)
    ).fetchone()["n"]
    importer.apply(conn, family_bot, [c], {0: Decision(ADD, jan, use_address=False)})
    after = conn.execute(
        "SELECT count(*) AS n FROM audit_log WHERE target_id = %s", (jan,)
    ).fetchone()["n"]
    assert after == before
    assert profiles_of(conn, family_bot, jan) == [
        {"site": "linkedin", "url": "https://www.linkedin.com/in/jan-vos"},
        {"site": "github", "url": "https://github.com/jan-vos"},
    ]
