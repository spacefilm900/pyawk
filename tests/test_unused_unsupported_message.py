"""The deferred-feature message from spec v0.1 is gone from the package.

Nothing in pyawk raises ``AwkUnsupportedError`` any more: ``nextfile``
was the last POSIX feature that used it.  The leftover wording
``... is not supported yet (deferred in spec v0.1)`` must not remain
in any file under ``pyawk/``.
"""

from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "pyawk"

# The exact unused sentence that used to live in pyawk/errors.py.
UNUSED = "is not supported yet (deferred in spec v0.1)"


def test_unused_unsupported_message_is_absent_from_the_package() -> None:
    """Walk every file in the pyawk package and fail if the unused
    message is still present.  Binary files are skipped."""
    hits = []
    for path in sorted(PACKAGE.rglob("*")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if UNUSED in text:
            hits.append(str(path.relative_to(REPO)))
    assert hits == [], f"unused message still in: {hits}"
