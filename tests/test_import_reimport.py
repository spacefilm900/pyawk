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


def _pin_path_form_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn path-form PYAWK_REF_* values into absolute paths.

    A later change of working directory would otherwise make a relative
    value such as ``./a.out`` resolve from the new directory.  A bare
    command name is left unchanged so PATH lookup still works.
    """
    for var in (
        "PYAWK_REF_MAWK",
        "PYAWK_REF_ONETRUE",
        "PYAWK_REF_GAWK",
        "PYAWK_REF_ONETRUE_TESTDIR",
        "PYAWK_REF_GAWK_TESTDIR",
    ):
        value = os.environ.get(var, "")
        # ``os.sep in value`` is true for ``./a.out`` and ``tools/gawk``,
        # and false for a bare name such as ``gawk``.
        if value and os.sep in value:
            monkeypatch.setenv(var, os.path.abspath(value))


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
    # Keep the pytest working directory so a relative PYAWK_REF_* value
    # resolves the same way as the prerequisite check.  The importer
    # writes beside its own script path, which is inside the scratch copy.
    proc = subprocess.run(
        [sys.executable, str(importer)],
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


def _real_awk_tests_fingerprint() -> dict[str, bytes]:
    """Raw bytes of every file under the real awk_tests/ tree.

    Used to confirm a reimport of the scratch copy did not rewrite the
    repository's own test data.
    """
    root = REPO / "awk_tests"
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            files[str(path.relative_to(root))] = path.read_bytes()
    return files


@pytest.mark.parametrize("script, dest_name, testdir_name", IMPORTERS)
def test_reimport_accepts_a_relative_reference_path(
    script: str,
    dest_name: str,
    testdir_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A relative PYAWK_REF_* value such as ``./gawk`` is valid (README).

    The prerequisite check resolves that path from the pytest working
    directory.  The importer subprocess must resolve it from the same
    directory; otherwise the check passes and the importer then exits 2.
    """
    _require_import_sources(testdir_name)

    # Build a working directory that holds a relative name for gawk, the
    # same shape as PYAWK_REF_GAWK=./a.out in the README.
    work = tmp_path / "cwd"
    work.mkdir()
    real_gawk = Path(references.program("gawk"))
    (work / "gawk").symlink_to(real_gawk)
    # Pin any other relative overrides before the directory changes, then
    # set the relative gawk path that this case is meant to exercise.
    _pin_path_form_overrides(monkeypatch)
    monkeypatch.chdir(work)
    monkeypatch.setenv("PYAWK_REF_GAWK", "./gawk")
    # The check must succeed with the relative value, or this case would
    # skip instead of showing the importer failure.
    references.program("gawk")

    before_real = _real_awk_tests_fingerprint()
    scratch = tmp_path / "repo"
    _copy_repo(scratch)
    dest = scratch / "awk_tests" / dest_name
    before = _status_bytes(dest)
    assert before, f"no .status files in awk_tests/{dest_name}/ to preserve"

    importer = scratch / "scripts" / f"{script}.py"
    # Same working directory as the check above, so ./gawk still names
    # the symlink created in ``work``.
    proc = subprocess.run(
        [sys.executable, str(importer)],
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
    assert _real_awk_tests_fingerprint() == before_real, "reimport rewrote the real awk_tests/ tree"


@pytest.mark.parametrize("script, dest_name, testdir_name", IMPORTERS)
def test_reimport_keeps_other_relative_reference_paths(
    script: str,
    dest_name: str,
    testdir_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A relative path already in another PYAWK_REF_* variable must still
    work after this test changes directory to exercise ``./gawk``.

    The documented relative forms are valid.  If the test rewrites the
    working directory without first pinning those other path-form values
    to absolute paths, the importer looks for them under the new
    directory and exits 2.
    """
    _require_import_sources(testdir_name)

    # Record a relative onetrue path from the directory pytest started in.
    original = Path.cwd()
    real_onetrue = Path(references.program("onetrue"))
    # Start the value with "./" so it is always read as a path.  A bare
    # name such as "a.out" would instead be looked up on PATH.
    relative = os.path.join(os.curdir, os.path.relpath(real_onetrue, original))
    monkeypatch.setenv("PYAWK_REF_ONETRUE", relative)
    references.program("onetrue")

    work = tmp_path / "cwd"
    work.mkdir()
    real_gawk = Path(references.program("gawk"))
    (work / "gawk").symlink_to(real_gawk)
    _pin_path_form_overrides(monkeypatch)
    monkeypatch.chdir(work)
    monkeypatch.setenv("PYAWK_REF_GAWK", "./gawk")
    references.program("gawk")

    before_real = _real_awk_tests_fingerprint()
    scratch = tmp_path / "repo"
    _copy_repo(scratch)
    dest = scratch / "awk_tests" / dest_name
    before = _status_bytes(dest)
    assert before, f"no .status files in awk_tests/{dest_name}/ to preserve"

    importer = scratch / "scripts" / f"{script}.py"
    proc = subprocess.run(
        [sys.executable, str(importer)],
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
    assert _real_awk_tests_fingerprint() == before_real, "reimport rewrote the real awk_tests/ tree"
