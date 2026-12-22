"""Firestore writes that refuse to overwrite a change made since the document was read."""

from typing import Any, Callable, Dict


def update_if_unchanged(db: Any, doc_ref: Any, snapshot: Any, fields: Dict[str, Any]) -> bool:
    """Apply ``fields`` unless the document changed or vanished since ``snapshot``; False means re-read."""
    from google.api_core import exceptions as gexc

    update_time = getattr(snapshot, "update_time", None)
    try:
        if update_time is None:
            doc_ref.update(fields)
        else:
            doc_ref.update(fields, option=db.write_option(last_update_time=update_time))
    except (gexc.FailedPrecondition, gexc.NotFound):
        return False
    return True


def update_with_retry(
    db: Any,
    doc_ref: Any,
    build_fields: Callable[[Dict[str, Any]], Dict[str, Any] | None],
    snapshot: Any = None,
    attempts: int = 3,
) -> tuple[str, Dict[str, Any] | None]:
    """Read, decide and write, re-reading when another writer got there first.

    ``build_fields(data)`` returns the fields to write, or None to leave the document alone.
    Returns ``updated``, ``skipped``, ``missing`` or ``conflict``, with the data the decision used.
    """
    data: Dict[str, Any] | None = None
    for _ in range(attempts):
        if snapshot is None:
            snapshot = doc_ref.get()
        if not getattr(snapshot, "exists", False):
            return "missing", None
        data = snapshot.to_dict() or {}
        fields = build_fields(data)
        if fields is None:
            return "skipped", data
        if update_if_unchanged(db, doc_ref, snapshot, fields):
            return "updated", data
        snapshot = None
    return "conflict", data
