"""The old names of the settings, for one release.

Part 4 of the open-source release plan: the settings changed from `PEOPLE_*` to
`KENWEAVE_*`. The store reads the old name for one release, with a warning in the log.
The new name wins when both are set. The warning names the new name and never a value.

The settings of the database are the exception: the old URL settings
(`KENWEAVE_DATABASE_URL` and `PEOPLE_DATABASE_URL`) are gone with the change that moves
the credentials to the secret file. The store reads the parts, and it stops with an
error that names the new settings.
"""

import pytest

from kenweave import settings
from kenweave.db import database_conninfo
from kenweave.errors import StoreError


def test_the_old_name_works_with_a_warning(monkeypatch, caplog):
    # A name no other test uses, so this test owns the warning of the name.
    monkeypatch.delenv("KENWEAVE_TEST_OLD", raising=False)
    monkeypatch.setenv("PEOPLE_TEST_OLD", "sentinel-not-for-the-log")
    try:
        assert (
            settings.setting("KENWEAVE_TEST_OLD", "PEOPLE_TEST_OLD") == "sentinel-not-for-the-log"
        )
        # The second read takes the old name too, but the warning is one time.
        assert (
            settings.setting("KENWEAVE_TEST_OLD", "PEOPLE_TEST_OLD") == "sentinel-not-for-the-log"
        )
    finally:
        monkeypatch.delenv("PEOPLE_TEST_OLD", raising=False)
    log = caplog.text
    assert "PEOPLE_TEST_OLD" in log
    assert "KENWEAVE_TEST_OLD" in log
    # The warning never holds a value.
    assert "sentinel-not-for-the-log" not in log
    assert log.count("is a name of the old release") == 1


def test_the_new_name_wins_when_both_are_set(monkeypatch, caplog):
    monkeypatch.setenv("KENWEAVE_TEST_NEW", "the-new-value")
    monkeypatch.setenv("PEOPLE_TEST_NEW", "the-old-value")
    try:
        assert settings.setting("KENWEAVE_TEST_NEW", "PEOPLE_TEST_NEW") == "the-new-value"
    finally:
        monkeypatch.delenv("KENWEAVE_TEST_NEW", raising=False)
        monkeypatch.delenv("PEOPLE_TEST_NEW", raising=False)
    assert caplog.text == ""


def test_without_both_names_the_setting_is_none(monkeypatch):
    monkeypatch.delenv("KENWEAVE_TEST_ABSENT", raising=False)
    monkeypatch.delenv("PEOPLE_TEST_ABSENT", raising=False)
    assert settings.setting("KENWEAVE_TEST_ABSENT", "PEOPLE_TEST_ABSENT") is None


def test_the_connection_comes_from_the_parts(monkeypatch):
    monkeypatch.setenv("KENWEAVE_DB_HOST", "h1")
    monkeypatch.setenv("KENWEAVE_DB_PORT", "5433")
    monkeypatch.setenv("KENWEAVE_DB_NAME", "the-db")
    monkeypatch.setenv("KENWEAVE_DB_USER", "the-user")
    monkeypatch.setenv("KENWEAVE_DB_PASSWORD", "the-secret")
    conninfo = database_conninfo()
    # The key=value form of libpq, never a URL.
    assert "://" not in conninfo
    assert "host=h1" in conninfo
    assert "port=5433" in conninfo
    assert "dbname=the-db" in conninfo
    assert "user=the-user" in conninfo
    assert "the-secret" in conninfo


def test_the_password_may_stay_out_of_the_connection(monkeypatch):
    # The database can take the password from its own settings (the trust
    # authentication of the tests): the part stays out, and the connection is still made.
    monkeypatch.setenv("KENWEAVE_DB_USER", "the-user")
    monkeypatch.delenv("KENWEAVE_DB_PASSWORD", raising=False)
    conninfo = database_conninfo()
    assert "password" not in conninfo


def test_the_old_url_settings_stop_the_store(monkeypatch):
    for name in ("KENWEAVE_DATABASE_URL", "PEOPLE_DATABASE_URL"):
        monkeypatch.delenv("KENWEAVE_DATABASE_URL", raising=False)
        monkeypatch.delenv("PEOPLE_DATABASE_URL", raising=False)
        monkeypatch.setenv(name, "postgresql://x@h/db")
        with pytest.raises(StoreError) as exc:
            database_conninfo()
        # The error names the new settings, never a value.
        assert "KENWEAVE_DB_HOST" in exc.value.message
        assert "KENWEAVE_DB_PASSWORD" in exc.value.message
        assert "x@h" not in exc.value.message
    monkeypatch.delenv("KENWEAVE_DATABASE_URL", raising=False)
    monkeypatch.delenv("PEOPLE_DATABASE_URL", raising=False)


def test_without_the_user_the_store_stops(monkeypatch):
    monkeypatch.delenv("KENWEAVE_DB_USER", raising=False)
    with pytest.raises(StoreError) as exc:
        database_conninfo()
    assert "KENWEAVE_DB_USER" in exc.value.message
    assert "KENWEAVE_DB_PASSWORD" in exc.value.message
