"""User runtime ``Note`` event queue respecting ``method.yml`` ``notes: accept | reject`` policy."""

from __future__ import annotations

import time

from grove.runtime._contracts import EventRow, RunRow
from grove.runtime.store import SQLiteStore
from grove.spec import TERMINAL_RUN_STATUSES, EventKind, NotesPolicy


class NoteRejectedError(ValueError):
    """Raised when ``grove_note`` is invoked on a run that rejects notes or has terminated."""


def enqueue_user_note(
    store: SQLiteStore,
    run: RunRow,
    *,
    notes_policy: NotesPolicy,
    text: str,
    now: float | None = None,
) -> EventRow:
    """Validate ``notes_policy`` and enqueue an atomic ``EventKind.NOTE`` row."""
    if not isinstance(text, str) or not text.strip():
        raise NoteRejectedError("Note text must be a non-empty string")
    if run.status in TERMINAL_RUN_STATUSES:
        raise NoteRejectedError(
            f"Run {run.run_id!r} is in terminal status {str(run.status)!r} and cannot accept notes"
        )
    if notes_policy is NotesPolicy.REJECT:
        raise NoteRejectedError(
            f"Method {run.method_name!r} specifies 'notes: reject' and does not accept runtime grove_note insertions"
        )

    ts = time.time() if now is None else float(now)
    return store.enqueue_event(
        run.run_id,
        EventKind.NOTE,
        payload={"text": text.strip()},
        created_at=ts,
    )


__all__ = ["NoteRejectedError", "enqueue_user_note"]
