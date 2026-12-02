"""Guards for two bug classes that shipped repeatedly and were invisible to CI.

Both were found only by running the suite on Windows for the first time, and
both had already corrupted real data by then:

* ``str(path.relative_to(root))`` emits OS-native separators, so the vault wrote
  ``archive\\note.md`` into ``vault_fts.path`` / ``file_meta.path`` while the
  rebuild paths wrote ``archive/note.md`` into the *same* tables — duplicate
  rows per file, deletes that removed only one spelling (so removed files stayed
  searchable), and ``[[notes/foo]]`` links that never resolved.
* ``read_text`` / ``write_text`` / ``open`` without ``encoding=`` use the
  platform default — cp1252 on a stock Windows box. The vault is largely
  Portuguese, so accented text is the norm; a bare call silently mojibakes it,
  and ``test_probes.py`` was failing for exactly this reason while the
  byte-identity guarantee it protects went unenforced.

These are source-level greps rather than behavioural tests on purpose: the bugs
are invisible on POSIX, so a behavioural test would pass on CI and on every
maintainer's machine while the defect shipped. Checking the source catches them
everywhere.
"""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "nexus"


def _py_files() -> list[Path]:
    return sorted(p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts)


# ── separator leaks ──────────────────────────────────────────────────────────

# str(x.relative_to(y)) and the same thing spelled over two lines.
_STR_RELATIVE_TO = re.compile(r"str\(\s*[A-Za-z_][\w.]*\.relative_to\(")


def test_no_str_of_relative_to() -> None:
    """Vault-relative paths must be built with .as_posix(), never str().

    Identical to str() on POSIX, so this costs nothing there and is the whole
    ballgame on Windows.
    """
    offenders = [
        f"{p.relative_to(SRC).as_posix()}:{i}"
        for p in _py_files()
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if _STR_RELATIVE_TO.search(line)
    ]
    assert not offenders, (
        "use .as_posix() instead of str() for vault-relative paths:\n  "
        + "\n  ".join(offenders)
    )


def test_norm_path_helpers_return_posix() -> None:
    """The two index/search key normalizers must agree with the rebuild paths.

    They write the same SQLite columns as ``rebuild_from_disk``
    (``vault_search.py``) and ``vault_index_rebuild.py``, which use
    ``.as_posix()``. If these drift back to ``str()`` the tables get two key
    spellings for one file.
    """
    for mod in ("vault_search.py", "vault_index.py"):
        body = (SRC / mod).read_text(encoding="utf-8")
        fn = body.split("def _norm_path(", 1)[1].split("\ndef ", 1)[0]
        assert "as_posix()" in fn, f"{mod}:_norm_path must return .as_posix()"
        assert "return str(p)" not in fn, f"{mod}:_norm_path regressed to str(p)"


# ── encoding-unsafe text I/O ─────────────────────────────────────────────────

_BARE_READ_TEXT = re.compile(r"\.read_text\(\s*\)")
_BARE_WRITE_TEXT = re.compile(r"\.write_text\(")

# Content that is ASCII by construction: PIDs, ports, hex digests, PEM, tokens,
# and json.dumps() at its ensure_ascii=True default. Listed explicitly so the
# exemption is a decision on the record rather than a silent pass.
_ASCII_SAFE_MODULES = {
    "main.py",
    "pairing.py",
    "chrome_install.py",
    "broker/crypto.py",
    "push/keys.py",
    "skills/venv_manager.py",
    "local_llm/binary_update.py",
    "workflows/schema.py",
    "skills/discovery.py",
    "server/routes/update.py",
    "daemon/manager.py",
    "daemon/installer.py",
}


def _is_exempt(rel: str) -> bool:
    return rel in _ASCII_SAFE_MODULES


def test_no_bare_read_text() -> None:
    """``read_text()`` with no arguments decodes with the platform encoding."""
    offenders = [
        f"{rel}:{i}"
        for p in _py_files()
        for rel in [p.relative_to(SRC).as_posix()]
        if not _is_exempt(rel)
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if _BARE_READ_TEXT.search(line)
    ]
    assert not offenders, (
        'pass encoding="utf-8" to read_text:\n  ' + "\n  ".join(offenders)
    )


def test_write_text_passes_encoding() -> None:
    """Every ``write_text`` must name an encoding.

    The call is often multi-line, so this scans the statement rather than the
    single line, stopping at the next statement at the same-or-lower indent.
    """
    offenders: list[str] = []
    for p in _py_files():
        rel = p.relative_to(SRC).as_posix()
        if _is_exempt(rel):
            continue
        lines = p.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            if not _BARE_WRITE_TEXT.search(line):
                continue
            # Accumulate until parens balance, so multi-line calls are covered.
            stmt, depth = "", 0
            for nxt in lines[i:]:
                stmt += nxt
                depth += nxt.count("(") - nxt.count(")")
                if depth <= 0:
                    break
            if "encoding=" not in stmt:
                offenders.append(f"{rel}:{i + 1}")
    assert not offenders, (
        'pass encoding="utf-8" to write_text:\n  ' + "\n  ".join(offenders)
    )


def test_csv_writes_disable_newline_translation() -> None:
    """Writers fed by ``csv.writer`` must not re-translate newlines.

    ``csv.writer`` already emits its dialect terminator (``\\r\\n`` by default),
    so text mode turns every ``\\n`` into ``\\r\\n`` again and each line ends
    ``\\r\\r\\n``. That made a 3-row CSV read back as 7 and left DuckDB unable
    to sniff the dialect — silent corruption of any CSV the user edited.
    """
    checks = {
        "vault_csv.py": "_write_all",
        "vault.py": "def write_file(",
    }
    for mod, marker in checks.items():
        body = (SRC / mod).read_text(encoding="utf-8")
        assert marker in body, f"{mod}: expected {marker!r} — test needs updating"
        region = body.split(marker, 1)[1][:1200]
        assert 'newline=""' in region, (
            f'{mod}: the writer after {marker!r} must pass newline="" '
            "(see the csv.writer double-translation note)"
        )
