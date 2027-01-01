"""Re-running an importer must keep the committed ``.status`` files.

The onetrue and gawk importers rebuild ``awk_tests/onetrue/`` and
``awk_tests/gawk/`` from the upstream test sources.  Those folders also
hold ``NAME.status`` files: the expected process exit code for a case
(see awk_tests/harness.py).  The importers do not write ``.status``
files, so a rebuild must leave every existing one byte-for-byte as it
was.

Each test copies the repository into a scratch directory and runs the
importer there, so the real tree is never rewritten.  The importer needs
the three reference awks and the upstream test sources; if any of those
are missing the test skips, with the same kind of reason as the other
reference-dependent tests (see tests/test_references.py).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "awk_tests"))
import references  # noqa: E402

# Directories the importer reads: the package, the scripts, and the
# committed test data.  Copying only these keeps the scratch tree small
# and avoids copying .git or a virtual environment.
COPY_DIRS = ("pyawk", "scripts", "awk_tests")

# (importer script stem, destination folder under awk_tests/, testdir name)
IMPORTERS = (
    ("import_onetrue", "onetrue", "onetrue"),
    ("import_gawk", "gawk", "gawk"),
)


def _require_import_sources(testdir_name: str) -> None:
    """Skip unless the three reference awks and this suite's sources exist.

    The skip reason is the same message the import scripts print, so a
    maintainer can see which PYAWK_REF_* variable to set.
    """
    try:
        references.commands(("onetrue", "mawk", "gawk"))
        references.test_dir(testdir_name, None)
    except references.MissingReference as exc:
        pytest.skip(str(exc))


def _copy_repo(scratch: Path) -> None:
    """Copy the importer's inputs into ``scratch``, a throwaway repository."""
    scratch.mkdir()
    for name in COPY_DIRS:
        shutil.copytree(REPO / name, scratch / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def _status_bytes(directory: Path) -> dict[str, bytes]:
    """Map each ``*.status`` file name in ``directory`` to its raw bytes."""
    return {path.name: path.read_bytes() for path in sorted(directory.glob("*.status"))}


@pytest.mark.parametrize("script, dest_name, testdir_name", IMPORTERS)
def test_reimport_keeps_existing_status_files(
    script: str, dest_name: str, testdir_name: str, tmp_path: Path
) -> None:
    """After a reimport, every ``.status`` file that was there is still
    present and unchanged.  Missing or rewritten files fail the test."""
    _require_import_sources(testdir_name)

    scratch = tmp_path / "repo"
    _copy_repo(scratch)
    dest = scratch / "awk_tests" / dest_name
    before = _status_bytes(dest)
    # The committed suites do have .status files; an empty snapshot would
    # make the later comparison succeed even if the importer deleted them.
    assert before, f"no .status files in awk_tests/{dest_name}/ to preserve"

    importer = scratch / "scripts" / f"{script}.py"
    proc = subprocess.run(
        [sys.executable, str(importer)],
        cwd=scratch,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=600,
        env=os.environ.copy(),
    )
    assert proc.returncode == 0, (
        f"{script} failed with status {proc.returncode}:\n{proc.stdout}\n{proc.stderr}"
    )

    after = _status_bytes(dest)
    missing = sorted(name for name in before if name not in after)
    changed = sorted(name for name in before if name in after and after[name] != before[name])
    assert missing == [], f"{script} deleted .status files: {missing}"
    assert changed == [], f"{script} changed .status files: {changed}"
