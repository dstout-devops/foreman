"""The reviewer's evaluation cases are what they say: they load, and their tests pass, so that a review is what tells
a seeded change from a clean one."""
import importlib.util
import re
import subprocess
import sys

import pytest

from tests.test_shipped_files import ROOT

spec = importlib.util.spec_from_file_location("reviewer_evals", ROOT / "evals" / "reviewer" / "run.py")
evals = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evals)
CASES = evals.cases()


def test_there_are_seeded_and_clean_cases():
    seeded = [n for n, c in CASES.items() if c["defect"]]
    assert len(seeded) >= 10 and len(CASES) - len(seeded) >= 5
    for name in seeded:
        re.compile(CASES[name]["expect"])


@pytest.mark.parametrize("name", CASES)
def test_case_passes_its_own_tests(name, tmp_path):
    case = CASES[name]
    evals.write_files(tmp_path, {**case["base"], **case["change"]})
    out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "."], cwd=tmp_path,
                         capture_output=True, text=True)
    assert out.returncode in (0, 5), out.stdout[-1500:]  # 5: the case has no tests


def test_grading():
    seeded, clean = {"defect": "x", "expect": "timeout"}, {"defect": ""}
    assert evals.grade(seeded, "NEEDS_WORK\nthe timeout drops")["right"]
    assert not evals.grade(seeded, "PASS\nthe timeout drops, minor")["right"]
    assert not evals.grade(seeded, "NEEDS_WORK\nsomething else")["right"]
    assert evals.grade(clean, "**PASS**\n")["right"] and not evals.grade(clean, "NEEDS_WORK")["right"]
