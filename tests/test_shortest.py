"""POSIX.1-2024 shortest matching against the shared gawk 5.4.1 table."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLE = json.loads((ROOT / "awk_tests" / "shortest_match.json").read_text(encoding="utf-8"))

PROG = r"""BEGIN {
  s = ENVIRON["TEXT"]
  r = match(s, ENVIRON["PAT"])
  printf "match %d %d\n", RSTART, RLENGTH
  t = s; n = sub(ENVIRON["PAT"], "<&>", t); printf "sub %d %s\n", n, t
  t = s; n = gsub(ENVIRON["PAT"], "<&>", t); printf "gsub %d %s\n", n, t
  n = split(s, A, ENVIRON["PAT"]); printf "split %d", n
  for (i = 1; i <= n; i++) printf " [%s]", A[i]
  printf "\n"
}"""

FS_PROG = r"""BEGIN { FS = ENVIRON["PAT"] } { print NF; for (i = 1; i <= NF; i++) printf "[%s]", $i; print "" }"""


def run(locale: str, pattern: str, text: str, program: str, stdin: str = "") -> str:
    env = dict(os.environ, LC_ALL=locale, PAT=pattern, TEXT=text, PYTHONPATH=str(ROOT))
    proc = subprocess.run(
        [sys.executable, "-m", "pyawk", program],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
    )
    return proc.stdout


def test_shortest_match_table_agrees_with_gawk() -> None:
    assert len(TABLE["cases"]) > 400
    for case in TABLE["cases"]:
        out = run(case["locale"], case["pattern"], case["input"], PROG)
        got = {}
        for line in out.splitlines():
            key, _, rest = line.partition(" ")
            got[key] = rest
        for key in ("match", "sub", "gsub", "split"):
            assert got[key] == case["gawk"][key], (case["locale"], case["pattern"], case["input"], key)
        fs = run(case["locale"], case["pattern"], case["input"], FS_PROG, case["input"] + "\n")
        assert fs.strip().replace("\n", " ") == case["gawk"]["fs"]


def test_empty_shortest_match_does_not_separate_records() -> None:
    # match("abc", /a*?/) is empty, and an empty match is not a record separator.
    out = run("C", "a*?", "", 'BEGIN { RS = "a*?" } { print NR, $0 }', "abc")
    assert out == "1 abc\n"


def test_utf8_shortest_match_counts_characters() -> None:
    # gawk 5.4.1 counts bytes, so this UTF-8 case follows the ASCII string
    # "ae", where gawk's RLENGTH is 2.
    out = run("en_US.UTF-8", "", "", 'BEGIN { print match("aé", /.*.+?/), RLENGTH }')
    assert out == "1 2\n"


def test_posix_gawk_rs_uses_the_first_character() -> None:
    # With --posix, gawk 5.4.1 does not treat a multi-character RS as a
    # regex. pyawk keeps the regex rule: "bc" separates "abc" into "a".
    out = run("C", "bc", "", 'BEGIN { RS = "bc" } { print NR, $0 }', "abc")
    assert out == "1 a\n"


def test_utf8_shortest_match_stays_on_character_boundaries() -> None:
    # A shortest match must not begin or end inside "é".
    out = run(
        "en_US.UTF-8",
        "",
        "",
        "BEGIN {\n"
        '  print match("xé", /x*?/), RSTART, RLENGTH\n'
        '  print match("éx", /(é|x)*?/), RSTART, RLENGTH\n'
        '  print match("aé", /a??|é/), RSTART, RLENGTH\n'
        '  print match("éa", /a??|é/), RSTART, RLENGTH\n'
        "}",
    )
    assert out == "1 1 0\n1 1 0\n1 1 0\n1 1 1\n"


def test_stacked_repeat_keeps_the_older_reading() -> None:
    out = run("C", "", "", 'BEGIN { print match("aaa", /a+??/), RLENGTH }')
    assert out == "1 3\n"
