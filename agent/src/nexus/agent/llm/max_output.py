"""Learned ``max_tokens`` ceilings from server rejections.

The output-cap registry (``loop/overflow.py``) guesses each model family's
output ceiling conservatively; this module is the correction loop. When a
strict server rejects ``max_tokens`` as too large, its 400 body usually
states the real maximum ("max_tokens: 16384 > 8192, which is the maximum
allowed number of tokens" / "max_tokens is too large: 30000. This model
supports at most 8192"). Parsing that number turns a dead turn into a
clamped retry, and remembering it per model keeps later calls from ever
repeating the mistake.

Lives in the llm layer (not the loop) so providers can import it without a
package cycle; the loop imports nothing from here — learned caps are a
provider-side transport detail, invisible to the budget math.
"""

from __future__ import annotations

import logging
import re
from typing import Any

log = logging.getLogger(__name__)

# Phrases that introduce the *ceiling* ("supports at most 8192", "the limit
# of 8192", "cannot exceed 8192"). Four digits minimum: real output caps are
# >= 1024 and usually >= 4096, while shorter numbers in rejection bodies are
# ports, error codes, or line numbers.
_CAP_PHRASE_RE = re.compile(
    r"(?:at\s+most"
    r"|maximum(?:\s+of|\s+allowed|\s+value)?"
    r"|limit\s+of"
    r"|no\s+greater\s+than"
    r"|cannot\s+(?:exceed|be\s+greater\s+than)"
    r"|up\s+to)"
    r"[^0-9]{0,40}(\d{4,})",
    re.IGNORECASE,
)
# Comparison style: "max_tokens: 16384 > 8192, ..." — the ceiling sits on the
# right-hand side of the '>' (the left number is what we asked for).
_GT_RE = re.compile(r"(\d{4,})\s*(?:>|>=)\s*(\d{4,})")

# model name (as resolved for the request) -> learned ceiling. In-memory and
# per-process by design: the registry in loop/overflow.py is the durable
# knowledge; this only caches what this process has personally been told.
_LEARNED: dict[str, int] = {}


def parse_rejected_max_tokens(status_code: int | None, message: Any) -> int | None:
    """Extract the server's stated output ceiling from a rejection.

    Returns ``None`` unless this looks like a 400 whose body blames
    ``max_tokens`` and quotes a plausible number — anything else must fall
    through to the normal error path untouched.
    """
    if status_code is not None and status_code != 400:
        return None
    text = str(message or "")
    if "max_tokens" not in text and "max_output_tokens" not in text:
        return None
    # Every quoted value in a rejection is either what we asked for or the
    # ceiling — and the ceiling is never the larger one. Take the smallest
    # plausible candidate from ceiling phrases and '>' comparisons.
    candidates: list[int] = [int(m) for m in _CAP_PHRASE_RE.findall(text)]
    for m in _GT_RE.finditer(text):
        candidates.append(int(m.group(2)))
    candidates = [n for n in candidates if n >= 1024]
    if not candidates:
        return None
    return min(candidates)


def learned_cap(model: str) -> int | None:
    """This process's learned ceiling for ``model``, if any."""
    return _LEARNED.get(_key(model))


def remember_learned_cap(model: str, cap: int) -> None:
    """Record a server-stated ceiling; the lowest reported one wins."""
    if cap <= 0:
        return
    key = _key(model)
    current = _LEARNED.get(key)
    if current is None or cap < current:
        _LEARNED[key] = cap


def clamp_with_learned(model: str, max_tokens: int | None) -> int | None:
    """Clamp a requested ``max_tokens`` by any ceiling learned for ``model``."""
    if not max_tokens:
        return max_tokens
    cap = learned_cap(model)
    if cap and cap < int(max_tokens):
        return cap
    return max_tokens


def _key(model: str | None) -> str:
    return (model or "").split("/")[-1].strip().lower()
