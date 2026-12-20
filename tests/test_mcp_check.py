"""The `kenweave mcp check` command: the store answers a tool call with each key of
keys.txt, and no key value reaches the output.

The agent that runs the command must not read keys.txt (the rule for an agent).
The command reads the file itself, makes one real tool call per key against the
running store, and prints the name of the key, never the value.
"""

from kenweave import admin_cli, mcp_check
from kenweave.seed import DEV_KEYS

from .test_http import base_url  # noqa: F401  (module fixture)
from .test_mcp_bearer import base_url_bearer  # noqa: F401  (module fixture)


def _args(*argv: str):
    """One mcp check namespace, through the real parser, so the wiring is tested too."""
    return admin_cli.build_parser().parse_args(["mcp", "check", *argv])


def test_mcp_check_is_dispatched_without_a_database(tmp_path):
    # The command talks to the running store over the endpoint. It must run without
    # the settings of a database, so it dispatches without a connection, as init.
    (tmp_path / "keys.txt").write_text("family-bot  x\n")
    rc = admin_cli.run(
        ["mcp", "check", "--dir", str(tmp_path), "--url", "http://127.0.0.1:59999/mcp"]
    )
    assert rc == 1


def test_the_store_answers_with_the_key_and_never_the_value(tmp_path, capsys, base_url):
    key = DEV_KEYS["family-bot"]
    (tmp_path / "keys.txt").write_text(f"family-bot  {key}\n")
    rc = mcp_check.execute(_args("--dir", str(tmp_path), "--url", base_url))
    assert rc == 0
    out = capsys.readouterr()
    assert "The store answered the tool call with the key 'family-bot'." in out.out
    assert "All the keys of keys.txt work with the store." in out.out
    assert key not in out.out
    assert key not in out.err


def test_the_check_fails_on_a_key_the_store_refuses(tmp_path, capsys, base_url):
    (tmp_path / "keys.txt").write_text("family-bot  wrong-key-0000\n")
    rc = mcp_check.execute(_args("--dir", str(tmp_path), "--url", base_url))
    assert rc == 1
    out = capsys.readouterr()
    assert "The key 'family-bot': the store refused the key." in out.out
    assert "wrong-key-0000" not in out.out
    assert "wrong-key-0000" not in out.err


def test_the_bearer_option_sends_the_authorization_header(tmp_path, capsys, base_url_bearer):
    # The answer 3 of the build of step 6 (2026-12-17): --bearer sends the key
    # as Authorization: Bearer, for an install with KENWEAVE_MCP_BEARER on.
    # The output holds the name of the key, never the value.
    key = DEV_KEYS["family-bot"]
    (tmp_path / "keys.txt").write_text(f"family-bot  {key}\n")
    rc = mcp_check.execute(_args("--dir", str(tmp_path), "--url", base_url_bearer, "--bearer"))
    assert rc == 0
    out = capsys.readouterr()
    assert "The check sends the key as Authorization: Bearer." in out.out
    assert "The store answered the tool call with the key 'family-bot'." in out.out
    assert key not in out.out
    assert key not in out.err


def test_the_bearer_option_fails_when_the_store_ignores_it(tmp_path, capsys, base_url):
    # The setting off: the store ignores Authorization, so the check with
    # --bearer fails like a wrong key. The default stays X-Kenweave-Key.
    (tmp_path / "keys.txt").write_text("family-bot  wrong-key-0000\n")
    rc = mcp_check.execute(_args("--dir", str(tmp_path), "--url", base_url, "--bearer"))
    assert rc == 1
    out = capsys.readouterr()
    assert "The key 'family-bot': the store refused the key." in out.out
    assert "wrong-key-0000" not in out.out


def test_the_check_fails_on_a_store_that_does_not_answer(tmp_path, capsys):
    (tmp_path / "keys.txt").write_text("family-bot  some-key-1111\n")
    rc = mcp_check.execute(_args("--dir", str(tmp_path), "--url", "http://127.0.0.1:59999/mcp"))
    assert rc == 1
    out = capsys.readouterr()
    assert "the store did not answer" in out.out
    assert "some-key-1111" not in out.out


def test_the_check_needs_the_keys_file(tmp_path, capsys, base_url):
    rc = mcp_check.execute(_args("--dir", str(tmp_path), "--url", base_url))
    assert rc == 1
    out = capsys.readouterr()
    assert "keys.txt is missing" in out.err


def test_the_check_needs_a_key_line(tmp_path, capsys, base_url):
    (tmp_path / "keys.txt").write_text("# no key yet\n")
    rc = mcp_check.execute(_args("--dir", str(tmp_path), "--url", base_url))
    assert rc == 1
    out = capsys.readouterr()
    assert "holds no key" in out.err


def test_a_key_name_with_a_space_keeps_its_name(tmp_path):
    # init writes "name  value" lines, and the name of the web app key may hold a
    # space. The value holds none, so the split is at the last space.
    keys = tmp_path / "keys.txt"
    keys.write_text("# a comment\nweb app  value-one\nnetwork-bot  value-two\n")
    assert mcp_check._read_keys(keys) == [
        ("web app", "value-one"),
        ("network-bot", "value-two"),
    ]
