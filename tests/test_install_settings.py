"""The install settings of the page "General" (step 1 of the help plan).

The tests run through the web routes and the CLI, as the repo rules hold. They
cover: the page and its two toggles, the audit row of a change, the read at
each request (a change works at the next request, without a restart), the
environment settings KENWEAVE_PAGE_CARD and KENWEAVE_PAID_FEATURES (the row
wins, the environment gives the default without a row, and the page shows the
source and the note of the clash), the CLI list and set, and the migration
0034 on a store with audit rows of each old target type (the build prompt of
step 1).

The password values of these tests are built at runtime, as the rule of the
secret masking in AGENTS.md holds for a fake secret of a test.
"""

import re
import shutil
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from kenweave import admin_cli, login, seed, users
from kenweave.db import make_pool
from kenweave.migrate import migrate
from kenweave.web.app import build_ui_app

from . import license_util
from .conftest import ROOT, World, _fresh_database, login_as, set_db_settings

HOST = "127.0.0.1:8095"
ORIGIN = f"http://{HOST}"
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
# The old target types of the audit CHECK, before migration 0034.
OLD_TARGET_TYPES = (
    "entity",
    "relation",
    "category",
    "proposal",
    "vocab_scheme",
    "vocab_term",
    "key",
)


@pytest.fixture(scope="module")
def world():
    url = _fresh_database("people_install_settings_test")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        migrate(conn)
        ids = seed.load(conn)
    return World(url, ids)


@pytest.fixture(scope="module")
def pool(world):
    pool = make_pool(world.conninfo)
    yield pool
    pool.close()


@pytest.fixture(autouse=True)
def clean_rows(world):
    """The settings rows of a test stay out of the next test: the module world
    holds one store, and the tests change it through the page and the CLI."""
    yield
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        conn.execute("DELETE FROM install_settings")
        conn.execute("DELETE FROM audit_log WHERE target_type = 'install_setting'")
        conn.commit()


def admin_client(pool):
    """A client logged in as the seed user `owner`, the admin of the install."""
    app = build_ui_app(pool, hosts=(HOST, "localhost:8095"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    login_as(client, "owner", seed.DEV_PASSWORD, ORIGIN)
    return client


def _member(pool, world):
    """A member user of the world, logged in. Call this before _free_install:
    the add of a user needs the license of the session."""
    name = f"is-{uuid.uuid4().hex[:8]}"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        users.add_user(conn, login=name, full_name="Settings Test", role="member")
        user_id = str(
            conn.execute("SELECT id FROM users WHERE login_name = %s", (name,)).fetchone()["id"]
        )
        conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s",
            (login.hash_password(seed.DEV_PASSWORD), user_id),
        )
        conn.commit()
    app = build_ui_app(pool, hosts=(HOST, "localhost:8095"))
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    login_as(client, name, seed.DEV_PASSWORD, ORIGIN)
    return client, name


def _right(html: str) -> str:
    """The right part of the nav bar: the menus and the theme toggle."""
    return html[html.index('class="navbar-end"') :]


def _free_install(monkeypatch):
    """No license: the gate is closed, and the hints show."""
    monkeypatch.delenv("KENWEAVE_LICENSE_KEY", raising=False)
    monkeypatch.delenv("KENWEAVE_PAID", raising=False)


def _csrf(client, path: str) -> str:
    """The CSRF token of the client: a pure function of its cookie."""
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', client.get(path).text)
    assert match
    return match.group(1)


def _save(client, name: str, value: str):
    """One toggle of the page "General", as the form sends it: a checked
    checkbox sends the field, an unchecked one sends nothing (the handler
    reads the state). The Origin header follows the post helper of test_web:
    the middleware checks it on every POST."""
    data = {"csrf_token": _csrf(client, "/admin/general"), "setting": name}
    if value == "on":
        data["value"] = "on"
    return client.post("/admin/general", data=data, headers={"Origin": ORIGIN})


# --- the page ----------------------------------------------------------------------------------


def test_the_page_shows_the_two_toggles(pool, monkeypatch):
    # Step 1 of the help plan: the page "General" holds the two toggles of the
    # install settings. Both default to on: the checkboxes show checked.
    _free_install(monkeypatch)
    c = admin_client(pool)
    answer = c.get("/admin/general")
    assert answer.status_code == 200
    assert "<h1>General</h1>" in answer.text
    assert answer.text.count('name="value" value="on" checked') == 2
    assert 'name="setting" value="page_card"' in answer.text
    assert 'name="setting" value="paid_features"' in answer.text
    # The Settings menu holds the item General (the answer 2).
    assert '<a href="/admin/general"' in _right(answer.text)


def test_a_member_gets_403_on_the_page_and_on_the_post(pool, world, monkeypatch):
    # The answer 5 of the build prompt: the page is for the role admin, as the
    # other admin pages are. It shows no data of the store.
    member, _name = _member(pool, world)
    _free_install(monkeypatch)
    answer = member.get("/admin/general")
    assert answer.status_code == 403
    token = _csrf(member, "/keys")
    r = member.post(
        "/admin/general",
        data={"csrf_token": token, "setting": "page_card", "value": "off"},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 403
    # The leak rule: the gate text names the role, and no setting name or value.
    assert "role admin" in r.text
    assert "paid_features" not in r.text and "page_card" not in r.text


def test_the_post_without_a_csrf_token_fails(pool, monkeypatch):
    # The build prompt: a new POST route uses csrf_protected, like the others.
    # The Origin header lets the request reach the CSRF check (the middleware
    # runs before the wrapper).
    _free_install(monkeypatch)
    c = admin_client(pool)
    r = c.post(
        "/admin/general",
        data={"setting": "page_card", "value": "off"},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 403
    assert "form token" in r.text


def test_a_forged_setting_name_gives_the_error_page(pool, monkeypatch):
    # The rule of the build prompt: a name goes into SQL only from the fixed
    # list of the code. A forged name gives the error of an unknown setting.
    _free_install(monkeypatch)
    c = admin_client(pool)
    token = _csrf(c, "/admin/general")
    r = c.post(
        "/admin/general",
        data={"csrf_token": token, "setting": "no_such_setting", "value": "off"},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 400
    # The error page escapes the quotes, so the check reads the words only.
    assert "No setting named" in r.text and "no_such_setting" in r.text


# --- the change: row, audit row, next request ---------------------------------------------------


def test_a_change_writes_the_row_and_the_audit_row(pool, world, monkeypatch):
    # The answer 1 of the build prompt: the target of the row is the UUID of the
    # settings row, and the name of the setting goes into the values. The row
    # holds the web key and the user of the session, as every web write does.
    _free_install(monkeypatch)
    c = admin_client(pool)
    r = _save(c, "page_card", "off")
    assert r.status_code == 303
    assert r.headers["location"] == "/admin/general?done=saved"
    # The redirect shows the message of the store.
    assert "Saved." in c.get("/admin/general?done=saved").text
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT id, value FROM install_settings WHERE name = 'page_card'"
        ).fetchone()
        assert row["value"] == "off"
        rows = conn.execute(
            "SELECT * FROM audit_log WHERE target_type = 'install_setting' ORDER BY id"
        ).fetchall()
        assert len(rows) == 1
        audit = rows[0]
        assert audit["target_id"] == row["id"]
        assert audit["tool"] == "settings"
        assert audit["action"] == "update"
        assert audit["old_values"] == {"name": "page_card", "value": "on"}
        assert audit["new_values"] == {"name": "page_card", "value": "off"}
        assert audit["key_id"] is not None
        assert audit["user_id"] is not None


def test_a_value_that_stays_writes_nothing(pool, world, monkeypatch):
    # A change that keeps the value writes no row and no audit row: the install
    # that never touched the page keeps no row (the answer 4).
    _free_install(monkeypatch)
    c = admin_client(pool)
    r = _save(c, "page_card", "on")
    assert r.status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert conn.execute("SELECT count(*) AS n FROM install_settings").fetchone()["n"] == 0
        assert (
            conn.execute(
                "SELECT count(*) AS n FROM audit_log WHERE target_type = 'install_setting'"
            ).fetchone()["n"]
            == 0
        )


def test_a_change_works_at_the_next_request_without_a_restart(pool, monkeypatch):
    # The answer 3 of the build prompt: one app, one client, no rebuild between
    # the requests. The toggle on the page works at the next request.
    _free_install(monkeypatch)
    c = admin_client(pool)
    assert "Pro" in _right(c.get("/").text)
    r = _save(c, "paid_features", "off")
    assert r.status_code == 303
    right = _right(c.get("/").text)
    assert "Pro" not in right
    assert 'href="/features/' not in right
    for slug in ("users", "shared-labels", "audit"):
        assert c.get(f"/features/{slug}").status_code == 404
    # And back on: the next request shows the hints again.
    r = _save(c, "paid_features", "on")
    assert r.status_code == 303
    assert "Pro" in _right(c.get("/").text)
    assert c.get("/features/users").status_code == 200


# --- the environment settings -------------------------------------------------------------------


def test_the_environment_setting_without_a_row_hides_the_hints(pool, world, monkeypatch):
    # The environment setting KENWEAVE_PAID_FEATURES=off hides the hints for
    # the whole install, also without a row: the operator sets everything
    # without the web app. The page shows the value and the source .env.
    _free_install(monkeypatch)
    monkeypatch.setenv("KENWEAVE_PAID_FEATURES", "off")
    c = admin_client(pool)
    assert "Pro" not in _right(c.get("/").text)
    assert c.get("/features/users").status_code == 404
    page = c.get("/admin/general").text
    assert "The source of the value: .env." in page
    # No row exists: the environment stays in charge for the install.
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert conn.execute("SELECT count(*) AS n FROM install_settings").fetchone()["n"] == 0


def test_the_environment_setting_of_page_card_hides_the_cards(pool, monkeypatch):
    # The environment setting KENWEAVE_PAGE_CARD=off hides the cards, without
    # a row, as the toggle of the page does. The read runs at each request.
    _free_install(monkeypatch)
    monkeypatch.setenv("KENWEAVE_PAGE_CARD", "off")
    c = admin_client(pool)
    for path in ("/", "/keys", "/labels", "/import", "/vcard"):
        html = c.get(path).text
        assert 'class="page-aside"' not in html, path
        assert 'class="page-fold"' not in html, path
    # A row of the page wins over the environment setting.
    r = _save(c, "page_card", "on")
    assert r.status_code == 303
    assert 'class="page-aside"' in c.get("/").text


def test_a_row_wins_over_the_environment_setting(pool, monkeypatch):
    # The order of the sources: a row of the table (from the page or the CLI)
    # wins over the environment setting. The page shows the effective value
    # and the source page.
    _free_install(monkeypatch)
    monkeypatch.setenv("KENWEAVE_PAID_FEATURES", "off")
    c = admin_client(pool)
    # Without a row the environment hides the hints.
    assert "Pro" not in _right(c.get("/").text)
    page = c.get("/admin/general").text
    paid_form = page.split('name="setting" value="paid_features"')[1].split("</form>")[0]
    assert "checked" not in paid_form
    # A row of the page wins over the environment.
    r = _save(c, "paid_features", "on")
    assert r.status_code == 303
    assert "Pro" in _right(c.get("/").text)
    assert c.get("/features/users").status_code == 200
    page = c.get("/admin/general").text
    paid_form = page.split('name="setting" value="paid_features"')[1].split("</form>")[0]
    assert "checked" in paid_form
    assert "The source of the value: page." in page


def test_a_save_with_the_env_value_writes_no_row(pool, world, monkeypatch):
    # The environment gives the default when there is no row. A save of the
    # same value writes no row and no audit row: the environment stays in
    # charge. The old rule of PR 193 wrote the row also with the same value,
    # to survive the release that removed the switch. The switch is gone, and
    # the environment settings stay.
    _free_install(monkeypatch)
    monkeypatch.setenv("KENWEAVE_PAID_FEATURES", "off")
    c = admin_client(pool)
    r = _save(c, "paid_features", "off")
    assert r.status_code == 303
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        assert conn.execute("SELECT count(*) AS n FROM install_settings").fetchone()["n"] == 0
        assert (
            conn.execute(
                "SELECT count(*) AS n FROM audit_log WHERE target_type = 'install_setting'"
            ).fetchone()["n"]
            == 0
        )
    assert "Pro" not in _right(c.get("/").text)


def test_the_page_shows_the_source_of_each_value(pool, monkeypatch):
    # The page shows the source of each value: default, .env or page, as the
    # CLI does.
    _free_install(monkeypatch)
    c = admin_client(pool)
    page = c.get("/admin/general").text
    assert page.count("The source of the value: default.") == 2
    # A row of the page shows as page, and the other setting keeps default.
    r = _save(c, "page_card", "off")
    assert r.status_code == 303
    page = c.get("/admin/general").text
    assert "The source of the value: page." in page
    assert "The source of the value: default." in page
    # The environment setting shows as .env.
    monkeypatch.setenv("KENWEAVE_PAID_FEATURES", "off")
    page = c.get("/admin/general").text
    assert "The source of the value: .env." in page


def test_the_page_says_so_when_the_environment_sets_another_value(pool, world, monkeypatch):
    # The clash: a row exists and the environment sets another value. The row
    # wins, and the page says so, with the name and the value of the
    # environment setting.
    _free_install(monkeypatch)
    c = admin_client(pool)
    r = _save(c, "paid_features", "off")
    assert r.status_code == 303
    monkeypatch.setenv("KENWEAVE_PAID_FEATURES", "on")
    page = c.get("/admin/general").text
    assert "The environment setting KENWEAVE_PAID_FEATURES is on." in page
    assert "The value on this page wins." in page
    # The row keeps the hints hidden.
    assert "Pro" not in _right(c.get("/").text)
    # A bad environment value stays out: no note, and the row holds the value.
    monkeypatch.setenv("KENWEAVE_PAID_FEATURES", "nonsense")
    page = c.get("/admin/general").text
    assert "The environment setting KENWEAVE_PAID_FEATURES is" not in page
    assert "Pro" not in _right(c.get("/").text)
    # Without the environment setting the note stays away too.
    monkeypatch.delenv("KENWEAVE_PAID_FEATURES")
    page = c.get("/admin/general").text
    assert "The environment setting KENWEAVE_PAID_FEATURES is" not in page


@pytest.mark.skipif(
    not (ROOT / "ee").is_dir(),
    reason="the paid features need the ee/ folder, which this build does not hold",
)
def test_the_audit_pages_still_render_with_an_install_setting_row(pool, monkeypatch):
    # The new target type must not break the audit pages of the ee folder: the
    # summary counts the entity and relation rows only and shows the rest as
    # changes (audit_summary.py).
    monkeypatch.setenv("KENWEAVE_LICENSE_KEY", license_util.sign(features=("audit",)))
    monkeypatch.setenv("KENWEAVE_LICENSE_PUBLIC_KEY_PATH", str(license_util.PUBLIC_KEY_FILE))
    c = admin_client(pool)
    r = _save(c, "page_card", "off")
    assert r.status_code == 303
    assert c.get("/audit").status_code == 200


# --- the CLI -----------------------------------------------------------------------------------


def test_the_cli_lists_the_settings(pool, world, monkeypatch, capsys):
    # The CLI shows every known setting with the value and the source. Without
    # rows the defaults hold.
    _free_install(monkeypatch)
    set_db_settings(monkeypatch, world)
    code = admin_cli.run(["settings", "list"])
    captured = capsys.readouterr()
    out = captured.out.strip().splitlines()
    assert code == 0
    assert out == ["page_card\ton\tdefault", "paid_features\ton\tdefault"]
    assert captured.err == "2 settings.\n"


def test_the_cli_set_writes_the_row_and_no_audit_row(pool, world, monkeypatch, capsys):
    # The answer 2 of the build prompt: the operator of the CLI has no key, so
    # the command writes no audit rows. Only the page "General" writes them.
    _free_install(monkeypatch)
    set_db_settings(monkeypatch, world)
    code = admin_cli.run(["settings", "set", "page_card", "off"])
    out = capsys.readouterr().out
    assert code == 0
    assert out == "The setting 'page_card' is off.\n"
    with psycopg.connect(world.conninfo, row_factory=dict_row) as conn:
        row = conn.execute("SELECT value FROM install_settings WHERE name = 'page_card'").fetchone()
        assert row["value"] == "off"
        assert (
            conn.execute(
                "SELECT count(*) AS n FROM audit_log WHERE target_type = 'install_setting'"
            ).fetchone()["n"]
            == 0
        )
    # The same value again: the store writes nothing and says so.
    code = admin_cli.run(["settings", "set", "page_card", "off"])
    out = capsys.readouterr().out
    assert code == 0
    assert out == "The setting 'page_card' keeps the value off.\n"


def test_the_cli_set_refuses_an_unknown_name(pool, world, monkeypatch, capsys):
    # The rule of the build prompt: a name goes into SQL only from the fixed
    # list of the code, and the error names the list.
    _free_install(monkeypatch)
    set_db_settings(monkeypatch, world)
    code = admin_cli.run(["settings", "set", "no_such_setting", "off"])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.err == (
        "Error: No setting named 'no_such_setting'. The store holds page_card and paid_features.\n"
    )


def test_the_cli_list_shows_the_env_source(pool, world, monkeypatch, capsys):
    # The environment settings show as the source .env, also without a row.
    _free_install(monkeypatch)
    monkeypatch.setenv("KENWEAVE_PAGE_CARD", "off")
    monkeypatch.setenv("KENWEAVE_PAID_FEATURES", "on")
    set_db_settings(monkeypatch, world)
    code = admin_cli.run(["settings", "list"])
    out = capsys.readouterr().out.strip().splitlines()
    assert code == 0
    assert out == ["page_card\toff\t.env", "paid_features\ton\t.env"]


def test_the_cli_set_writes_a_row_over_the_environment(pool, world, monkeypatch, capsys):
    # A set writes the row only when the value changes. The row wins over the
    # environment setting, and the list shows the source page.
    _free_install(monkeypatch)
    monkeypatch.setenv("KENWEAVE_PAID_FEATURES", "off")
    set_db_settings(monkeypatch, world)
    code = admin_cli.run(["settings", "set", "paid_features", "on"])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "The setting 'paid_features' is on.\n"
    code = admin_cli.run(["settings", "list"])
    out = capsys.readouterr().out.strip().splitlines()
    assert code == 0
    assert out == ["page_card\ton\tdefault", "paid_features\ton\tpage"]


def test_the_cli_set_with_the_env_value_writes_no_row(pool, world, monkeypatch, capsys):
    # A set of the value of the environment writes no row: the environment
    # stays in charge, and the list keeps the source .env.
    _free_install(monkeypatch)
    monkeypatch.setenv("KENWEAVE_PAGE_CARD", "off")
    set_db_settings(monkeypatch, world)
    code = admin_cli.run(["settings", "set", "page_card", "off"])
    out = capsys.readouterr().out
    assert code == 0
    assert out == "The setting 'page_card' keeps the value off.\n"
    code = admin_cli.run(["settings", "list"])
    out = capsys.readouterr().out.strip().splitlines()
    assert code == 0
    assert out == ["page_card\toff\t.env", "paid_features\ton\tdefault"]


# --- the migration ------------------------------------------------------------------------------


def test_the_migration_0034_runs_on_a_store_with_old_audit_rows(tmp_path):
    # The build prompt: the migration test runs 0034 on a store with audit rows
    # of each old target type. The rows survive, the new type joins the CHECK,
    # and the old types stay valid.
    url = _fresh_database("people_install_settings_mig")
    folder = tmp_path / "migrations"
    folder.mkdir()
    for file in sorted(MIGRATIONS.glob("[0-9]*.sql")):
        if file.stem != "0034_install_settings":
            shutil.copyfile(file, folder / file.name)
    insert = (
        "INSERT INTO audit_log (key_id, tool, action, target_type, target_id) "
        "VALUES (NULL, 'test', 'update', %s, %s)"
    )
    with psycopg.connect(url, row_factory=dict_row) as conn:
        applied = migrate(conn, folder)
        assert "0034_install_settings" not in applied
        for target_type in OLD_TARGET_TYPES:
            conn.execute(insert, (target_type, uuid.uuid4()))
        conn.commit()
    with psycopg.connect(url, row_factory=dict_row) as conn:
        assert migrate(conn) == ["0034_install_settings"]
        # The old rows survive, in the old order.
        rows = conn.execute("SELECT target_type FROM audit_log ORDER BY id").fetchall()
        assert [r["target_type"] for r in rows] == list(OLD_TARGET_TYPES)
        # The new type joins the CHECK, and the old types stay valid.
        for target_type in (*OLD_TARGET_TYPES, "install_setting"):
            conn.execute(insert, (target_type, uuid.uuid4()))
        conn.commit()
        # The table holds the CHECK on the name and no CHECK on the value.
        conn.execute("INSERT INTO install_settings (name, value) VALUES ('page_card', 'off')")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO install_settings (name, value) VALUES ('no_such', 'off')")
        conn.rollback()
