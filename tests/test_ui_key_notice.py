"""The KENWEAVE_UI_KEY notice of the web app start.

The older releases used the value of KENWEAVE_UI_KEY as the token of the first
person key, and the web app read the value at start. After the upgrade the web
app uses the login, and the notice of the start names the key that held the
value, so the admin can decide about it. The notice names the key, never the
value (the finding of the first production upgrade, 2026-12-20).
"""

from kenweave import keys
from kenweave.__main__ import _ui_key_name


def test_the_ui_key_name_finds_the_key_with_the_value(conn):
    # The older releases put the value of the first person key into
    # KENWEAVE_UI_KEY. The lookup finds that key by the value.
    keys.add_label(conn, "friends")
    value = keys.add_key(conn, "ui-notice", "read", ["friends"], [], None, "person")
    assert _ui_key_name(conn, value) == "ui-notice"


def test_the_ui_key_name_is_none_for_an_unknown_value(conn):
    # The value matches no key: the name stays out of the notice, and the start
    # prints the notice for the setting only.
    assert _ui_key_name(conn, "ps_no-key-holds-this-value") is None
