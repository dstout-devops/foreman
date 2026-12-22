import os

import pytest

from foreman import shell


def test_runs_a_posix_command_and_keeps_its_output(tmp_path):
    """The form tier commands take: a variable for one command, a test, a pipe of conditions."""
    if os.name == "nt" and not shell.git_bash():
        pytest.skip("no Git Bash here")
    code, _ = shell.run('test -z "" && A=1 sh -c \'echo "got $A"; exit 4\'', tmp_path, tmp_path / "logs" / "x.log")
    assert code == 4 and (tmp_path / "logs" / "x.log").read_text(encoding="utf-8").strip() == "got 1"


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_windows_uses_git_bash_not_the_one_on_path():
    found = shell.git_bash()
    assert found and "system32" not in found.lower()


@pytest.mark.skipif(os.name == "nt", reason="elsewhere the system shell is right")
def test_no_bash_is_looked_for_elsewhere():
    assert shell.argv("true") is None
