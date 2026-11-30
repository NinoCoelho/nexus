"""The chat_stream error paths must stream to the end, not crash mid-frame.

Regression (2026-11-29, CFO session): the precheck-error and oversized-message
frames embedded ``"messages": list(pre_turn_history)`` — raw loom
``ChatMessage`` objects — so ``json.dumps`` raised ``TypeError`` *inside the
SSE generator*. The stream died without a ``done`` event: the web UI spun
forever, showed nothing (not even the user's message, which is deliberately
not persisted when the gate refuses), and the daemon logged a 500 traceback.

Both frames now carry ``"messages": None``, matching the runner's synthetic
done frame (``chat_turn_runner._publish_terminal_error``), which is the
contract every client already handles. This test pins the guard.
"""

from __future__ import annotations

from pathlib import Path

import nexus.server.routes.chat_stream as chat_stream_module


def test_error_path_done_frames_do_not_embed_raw_history() -> None:
    source = Path(chat_stream_module.__file__).read_text(encoding="utf-8")
    assert '"messages": list(pre_turn_history)' not in source, (
        "chat_stream error-path done frames must not embed raw loom "
        "ChatMessage objects — json.dumps raises mid-stream and kills the "
        "SSE without a done event (frozen UI). Carry 'messages': None like "
        "chat_turn_runner._publish_terminal_error does."
    )


def test_error_done_frames_carry_messages_none() -> None:
    """Both refusal paths (oversized message, precheck error) must match the
    runner's synthetic done contract."""
    source = Path(chat_stream_module.__file__).read_text(encoding="utf-8")
    assert source.count('"messages": None,') >= 2
