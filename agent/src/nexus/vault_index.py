"""vault_index — SQLite-backed tags and backlinks index for the vault.

Index lives at ~/.nexus/vault_meta.sqlite (separate from FTS index).
Thread-safe via a module-level Lock.

Tag sources (both are indexed):
  - Frontmatter:  `tags: [alpha, beta]`
  - Body hashtags: `#tagname` at word boundaries; code blocks are stripped first.

Link sources (shared with vault_graph.py logic):
  - Markdown link destinations: ](path/to/file.md) or ](vault://path.md)
  - Bare path mentions: has at least one slash, ends in .md/.mdx
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

from . import home as _home
from .markdown_links import extract_md_links
from .markdown_links import strip_code_fences as _strip_fences

log = logging.getLogger(__name__)

_lock = threading.Lock()

# ── Regex patterns ────────────────────────────────────────────────────────────

# Strip fenced code blocks before scanning for hashtags (shared with
# markdown_links so graph + index agree on what counts as code).

# Hashtag: word boundary, starts with letter/digit, 1-32 chars total
_HASHTAG_RE = re.compile(r"(?:^|\s)#([a-z0-9][a-z0-9_-]{0,31})\b", re.IGNORECASE | re.MULTILINE)

_DDL = """
CREATE TABLE IF NOT EXISTS file_tags (
    path TEXT NOT NULL,
    tag  TEXT NOT NULL,
    PRIMARY KEY (path, tag)
);
CREATE INDEX IF NOT EXISTS idx_file_tags_tag ON file_tags(tag);

CREATE TABLE IF NOT EXISTS file_links (
    from_path TEXT NOT NULL,
    to_path   TEXT NOT NULL,
    PRIMARY KEY (from_path, to_path)
);
CREATE INDEX IF NOT EXISTS idx_file_links_to ON file_links(to_path);

CREATE TABLE IF NOT EXISTS file_meta (
    path TEXT PRIMARY KEY,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL
);
"""


def _connect() -> sqlite3.Connection:
    meta = _home.vault_meta_db()
    meta.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(meta), check_same_thread=False)
    con.executescript(_DDL)
    con.commit()
    return con


def _norm_path(path: str) -> str:
    """Normalise to a vault-relative **posix** path.

    ``as_posix()`` not ``str()`` — see the matching note in
    ``vault_search._norm_path``. These keys are compared against forward-slash
    link targets parsed out of markdown (``_all_known_paths`` feeds
    ``resolve_targets``), and ``vault_index_rebuild`` writes the same table with
    ``.as_posix()``. A no-op on POSIX.
    """
    p = Path(path)
    if p.is_absolute():
        try:
            p = p.relative_to(_home.vault_root())
        except ValueError:
            pass
    return p.as_posix()


# ── Extraction helpers ────────────────────────────────────────────────────────

def _extract_tags(body: str, frontmatter: dict[str, Any] | None) -> list[str]:
    """Extract tags from frontmatter `tags` list and `#hashtag` mentions in body."""
    tags: set[str] = set()

    # Frontmatter tags
    if frontmatter:
        fm_tags = frontmatter.get("tags")
        if isinstance(fm_tags, list):
            for t in fm_tags:
                if isinstance(t, str) and t:
                    tags.add(t.lower())
        elif isinstance(fm_tags, str) and fm_tags:
            tags.add(fm_tags.lower())

    # Body hashtags (strip code blocks first)
    stripped = _strip_fences(body or "")
    for m in _HASHTAG_RE.finditer(stripped):
        tags.add(m.group(1).lower())

    return sorted(tags)


def extract_links(body: str) -> set[str]:
    """Extract raw link destinations from markdown body (shared parser with
    the vault link graph — wiki-links, aliases, anchors, code fences)."""
    return extract_md_links(body)


# ── Public API ────────────────────────────────────────────────────────────────

def _all_known_paths(con: sqlite3.Connection) -> set[str]:
    try:
        return {r[0] for r in con.execute("SELECT path FROM file_meta")}
    except sqlite3.Error:
        return set()


def reindex_file(path: str, body: str, frontmatter: dict[str, Any] | None) -> None:
    """Delete prior rows for path and re-insert tags + links."""
    norm = _norm_path(path)
    tags = _extract_tags(body or "", frontmatter)
    raw_links = extract_links(body or "")

    # Resolve link destinations to normalized paths, using the same order as
    # the vault link graph (exact → +ext → relative → stem) so the two
    # never disagree. file_meta supplies the known-path view.
    vault_root = _home.vault_root()
    src_rel = norm
    with _lock:
        con = _connect()
        try:
            known = _all_known_paths(con)
            from nexus.markdown_links import resolve_targets

            link_paths = resolve_targets(raw_links, src_rel=src_rel, path_set=known)
            for dest in raw_links:
                # Also accept targets that exist on disk but not yet in
                # file_meta (fresh files indexed out of order).
                dest_norm = dest.strip().lstrip("/").removeprefix("./")
                candidate = vault_root / dest_norm
                if candidate.is_file():
                    link_paths.add(dest_norm)
                else:
                    resolved = (vault_root / src_rel).parent / dest_norm
                    try:
                        resolved_real = resolved.resolve()
                        if resolved_real.is_relative_to(vault_root) and resolved_real.is_file():
                            link_paths.add(resolved_real.relative_to(vault_root).as_posix())
                    except OSError:
                        pass

            try:
                st = (vault_root / norm).stat()
                mtime, size = st.st_mtime, st.st_size
            except OSError:
                mtime = 0.0
                size = len((body or "").encode("utf-8", errors="replace"))

            con.execute("DELETE FROM file_tags WHERE path = ?", (norm,))
            con.execute("DELETE FROM file_links WHERE from_path = ?", (norm,))
            for tag in tags:
                con.execute(
                    "INSERT OR IGNORE INTO file_tags(path, tag) VALUES (?, ?)", (norm, tag)
                )
            for to_path in link_paths:
                if to_path != norm:
                    con.execute(
                        "INSERT OR IGNORE INTO file_links(from_path, to_path) VALUES (?, ?)",
                        (norm, to_path),
                    )
            con.execute(
                "INSERT OR REPLACE INTO file_meta(path, mtime, size) VALUES (?, ?, ?)",
                (norm, mtime, size),
            )
            con.commit()
        finally:
            con.close()


def remove_file(path: str) -> None:
    """Remove all index rows for path."""
    norm = _norm_path(path)
    with _lock:
        con = _connect()
        try:
            con.execute("DELETE FROM file_tags WHERE path = ?", (norm,))
            con.execute("DELETE FROM file_links WHERE from_path = ?", (norm,))
            con.execute("DELETE FROM file_links WHERE to_path = ?", (norm,))
            con.execute("DELETE FROM file_meta WHERE path = ?", (norm,))
            con.commit()
        finally:
            con.close()


def rename_file(from_path: str, to_path: str) -> None:
    """Update all references when a file is renamed/moved."""
    from_norm = _norm_path(from_path)
    to_norm = _norm_path(to_path)
    with _lock:
        con = _connect()
        try:
            con.execute(
                "UPDATE file_tags SET path = ? WHERE path = ?", (to_norm, from_norm)
            )
            con.execute(
                "UPDATE file_links SET from_path = ? WHERE from_path = ?", (to_norm, from_norm)
            )
            con.execute(
                "UPDATE file_links SET to_path = ? WHERE to_path = ?", (to_norm, from_norm)
            )
            con.execute(
                "UPDATE file_meta SET path = ? WHERE path = ?", (to_norm, from_norm)
            )
            con.commit()
        finally:
            con.close()


def list_tags() -> list[dict]:
    """Return [{tag, count}] ordered by count desc."""
    with _lock:
        con = _connect()
        try:
            rows = con.execute(
                "SELECT tag, COUNT(*) as count FROM file_tags GROUP BY tag ORDER BY count DESC, tag ASC"
            ).fetchall()
        finally:
            con.close()
    return [{"tag": r[0], "count": r[1]} for r in rows]


def files_with_tag(tag: str) -> list[str]:
    """Return list of paths that have this tag."""
    with _lock:
        con = _connect()
        try:
            rows = con.execute(
                "SELECT path FROM file_tags WHERE tag = ? ORDER BY path", (tag.lower(),)
            ).fetchall()
        finally:
            con.close()
    return [r[0] for r in rows]


def backlinks(path: str) -> list[str]:
    """Return list of paths that link TO this file."""
    norm = _norm_path(path)
    with _lock:
        con = _connect()
        try:
            rows = con.execute(
                "SELECT from_path FROM file_links WHERE to_path = ? ORDER BY from_path", (norm,)
            ).fetchall()
        finally:
            con.close()
    return [r[0] for r in rows]


def forward_links(path: str) -> list[str]:
    """Return list of paths that this file links TO."""
    norm = _norm_path(path)
    with _lock:
        con = _connect()
        try:
            rows = con.execute(
                "SELECT to_path FROM file_links WHERE from_path = ? ORDER BY to_path", (norm,)
            ).fetchall()
        finally:
            con.close()
    return [r[0] for r in rows]


def all_links() -> list[tuple[str, str]]:
    """Return all (from_path, to_path) link pairs."""
    with _lock:
        con = _connect()
        try:
            rows = con.execute(
                "SELECT from_path, to_path FROM file_links ORDER BY from_path, to_path"
            ).fetchall()
        finally:
            con.close()
    return [(r[0], r[1]) for r in rows]


def tags_for_file(path: str) -> list[str]:
    """Return tags for a specific file."""
    norm = _norm_path(path)
    with _lock:
        con = _connect()
        try:
            rows = con.execute(
                "SELECT tag FROM file_tags WHERE path = ? ORDER BY tag", (norm,)
            ).fetchall()
        finally:
            con.close()
    return [r[0] for r in rows]


def is_empty() -> bool:
    """Return True if both tables are empty."""
    with _lock:
        con = _connect()
        try:
            row = con.execute("SELECT COUNT(*) FROM file_tags").fetchone()
            return (row[0] if row else 0) == 0
        finally:
            con.close()


def ensure_ready() -> None:
    """Rebuild the index from disk if it is currently empty."""
    if is_empty():
        rebuild_from_disk()


def rebuild_from_disk(full: bool = False) -> int:
    """Re-index .md/.mdx files under the vault root.

    With ``full=True``, drop everything and rebuild. Otherwise consult
    ``file_meta(mtime, size)`` and only touch new or changed files.
    """
    from .vault_index_rebuild import rebuild_from_disk as _rebuild
    return _rebuild(
        vault_root=_home.vault_root(),
        connect_fn=_connect,
        lock=_lock,
        extract_tags_fn=_extract_tags,
        extract_links_fn=extract_links,
        full=full,
    )
