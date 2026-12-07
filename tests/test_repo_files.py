"""The file guards of the repo, for a contributor on Windows.

Two guards hold the tree in a shape that works on a Windows checkout:

* Every tracked shell script is executable in the index (the mode 100755) and
  its first line starts with a shebang. A script that is not executable, or
  that has no shebang, cannot run as a script after the checkout.
* No tracked file holds CRLF in the index, also not a mix of CRLF and LF
  (i/crlf or i/mixed). A shell script checked out with CRLF fails in bash
  ($'\\r': command not found), and a mixed file breaks tools that read by
  lines.

Both tests read the state of the files that git tracks (`git ls-files`), with
no fixed list of names. They pass also in the exported kenweave tree, where the
folder scripts/ is absent.
"""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _git(*args: str) -> str:
    # All the arguments are constants of these tests, and git is on the CI PATH.
    result = subprocess.run(  # noqa: S603 (constant args, git from the PATH)
        ["git", *args],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr.decode()
    return result.stdout.decode()


def _first_line_of(path: str) -> str:
    """The first line of the tracked content of a file, from the index."""
    return _git("show", ":" + path).split("\n", 1)[0]


def test_every_tracked_shell_script_is_executable_with_a_shebang():
    # Each tracked *.sh file holds the mode 100755 in the index, and its first
    # line starts with #!. The mode is the guard against a script that a
    # contributor checks out but cannot run.
    lines = _git("ls-files", "-s", "--", "*.sh").splitlines()
    bad = []
    for line in lines:
        # The format of a line: "<mode> <object> <stage>\t<path>"
        meta, path = line.split("\t", 1)
        mode = meta.split()[0]
        if mode != "100755":
            bad.append(f"{path}: the mode is {mode}, not 100755")
            continue
        first = _first_line_of(path)
        if not first.startswith("#!"):
            bad.append(f"{path}: the first line has no shebang")
    assert not bad, "A tracked shell script is not executable with a shebang:\n" + "\n".join(bad)


def test_no_tracked_file_holds_crlf_or_a_mix_in_the_index():
    # No tracked file shows i/crlf or i/mixed in the index. A CRLF shell script
    # fails in bash on a Windows checkout, and a file with a mix of CRLF and LF
    # breaks tools that read by lines, so the guard holds the whole tree on LF.
    bad = []
    for line in _git("ls-files", "--eol").splitlines():
        # The format of a line: "i/<eol>  w/<eol>  attr/<eol>\t<path>"
        eols, path = line.split("\t", 1)
        if "i/crlf" in eols or "i/mixed" in eols:
            bad.append(path)
    assert not bad, "A tracked file holds CRLF or a mix of CRLF and LF in the index:\n" + "\n".join(
        bad
    )
