"""Persistent record of what officials research has spent, and the caps on it.

Every paid call is reserved here, at its worst-case price, before it is made.
The reservation is replaced by the billed cost once that is known. A process
that dies mid-call leaves its reservation behind, and it keeps counting as
spent, so a restart can never spend the same money twice.

Three caps are checked in one atomic update: this ledger's total (default $10),
the batch, and the official within the batch. Amounts are whole micro-dollars,
rounded up. If the ledger cannot be read or written, the call is not made.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import uuid
from abc import ABC, abstractmethod
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional, TypeVar

from shared.config import FIRESTORE_OFFICIAL_SPEND_COLLECTION, local_paths

DEFAULT_TOTAL_CAP_USD = 10.0
LEDGER_VERSION = "official_spend.v1"
#: One ledger per environment. Its id is fixed so no caller can start a fresh one by accident.
LEDGER_DOCUMENT_ID = "ledger"

_BATCH_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
T = TypeVar("T")


class LedgerCapReached(RuntimeError):
    """A cap has no room for the worst case of the next call."""

    def __init__(self, scope: str, needed: int, left: int, *, may_free_up: bool) -> None:
        super().__init__(
            f"{scope} spending cap reached: the next call could cost up to ${needed / 1e6:.4f} "
            f"and ${max(left, 0) / 1e6:.4f} is left"
        )
        self.scope = scope
        #: Whether reservations still open could make room once they settle.
        self.may_free_up = may_free_up


class LedgerError(RuntimeError):
    """The ledger is unreadable or does not have the expected shape."""


def to_micros(usd: float) -> int:
    """Dollars as micro-dollars, rounded up. Rejects negative, infinite and NaN amounts."""
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not math.isfinite(usd) or usd < 0:
        raise ValueError(f"not a valid dollar amount: {usd!r}")
    return int((Decimal(repr(usd)) * 1_000_000).to_integral_value(rounding=ROUND_CEILING))


def cap_micros(usd: float) -> int:
    """A cap as micro-dollars, rounded down and never zero."""
    amount = int(Decimal(repr(usd)) * 1_000_000) if to_micros(usd) else 0
    if amount <= 0:
        raise ValueError("a spending cap must be more than $0")
    return amount


def new_batch_id() -> str:
    return f"{datetime.now(timezone.utc):%Y%m%dt%H%M%S}-{uuid.uuid4().hex[:6]}"


def validate_batch_id(batch_id: Any) -> str:
    if not isinstance(batch_id, str) or not _BATCH_ID.fullmatch(batch_id):
        raise ValueError(f"Invalid batch id {batch_id!r}")
    return batch_id


def _new_state() -> Dict[str, Any]:
    return {
        "schema_version": LEDGER_VERSION,
        "cap_micros": cap_micros(DEFAULT_TOTAL_CAP_USD),
        "settled_micros": 0,
        "open": {},
        "batches": {},
    }


def _checked(state: Any) -> Dict[str, Any]:
    if (
        not isinstance(state, dict)
        or state.get("schema_version") != LEDGER_VERSION
        or not isinstance(state.get("open"), dict)
        or not isinstance(state.get("batches"), dict)
        or any(type(state.get(key)) is not int or state[key] < 0 for key in ("cap_micros", "settled_micros"))
    ):
        raise LedgerError("The spend ledger is damaged; refusing to spend. Inspect it before continuing.")
    return state


def _batch_settled(state: Dict[str, Any], batch_id: str) -> Dict[str, int]:
    return state["batches"].get(batch_id, {}).get("officials", {})


class SpendLedger(ABC):
    """Cap checks and bookkeeping; subclasses supply one atomic read-modify-write."""

    description = "ledger"

    def __init__(self) -> None:
        self._inflight = 0
        self._inflight_lock = threading.Lock()

    @abstractmethod
    def _update(self, change: Callable[[Dict[str, Any]], T]) -> T:
        """Run *change* on the state and store the result, atomically and durably."""

    @abstractmethod
    def _read(self) -> Dict[str, Any]:
        """Current state; a new state when nothing is stored yet."""

    # -- calls in progress in this process ----------------------------------

    @property
    def calls_in_flight(self) -> int:
        return self._inflight

    @contextmanager
    def call_in_flight(self) -> Iterator[None]:
        with self._inflight_lock:
            self._inflight += 1
        try:
            yield
        finally:
            with self._inflight_lock:
                self._inflight -= 1

    # -- spending -----------------------------------------------------------

    def reserve(self, *, batch_id: str, slug: str, micros: int, batch_cap: int, official_cap: int, purpose: str = "") -> str:
        """Hold *micros* against all three caps, or raise :class:`LedgerCapReached`.

        A batch keeps the lowest cap it was ever given: a restarted worker or a
        repeated command cannot raise it.
        """
        validate_batch_id(batch_id)
        if type(micros) is not int or micros <= 0:
            raise ValueError("a reservation must be a positive whole number of micro-dollars")

        def change(state: Dict[str, Any]) -> str:
            batch = state["batches"].setdefault(batch_id, {"cap_micros": batch_cap, "officials": {}})
            batch["cap_micros"] = min(int(batch["cap_micros"]), batch_cap)
            held = list(state["open"].values())
            in_batch = [entry for entry in held if entry["batch"] == batch_id]
            in_official = [entry for entry in in_batch if entry["slug"] == slug]
            checks = (
                ("total", state["cap_micros"], state["settled_micros"], held),
                ("batch", batch["cap_micros"], sum(batch["officials"].values()), in_batch),
                ("official", official_cap, int(batch["officials"].get(slug, 0)), in_official),
            )
            for scope, cap, settled, entries in checks:
                left = cap - settled - sum(int(entry["micros"]) for entry in entries)
                if micros > left:
                    raise LedgerCapReached(scope, micros, left, may_free_up=micros <= cap - settled)
            reservation_id = uuid.uuid4().hex
            state["open"][reservation_id] = {
                "batch": batch_id,
                "slug": slug,
                "micros": micros,
                "purpose": purpose[:100],
                "at": datetime.now(timezone.utc).isoformat(),
            }
            return reservation_id

        return self._update(change)

    def settle(self, reservation_id: str, micros: Optional[int]) -> None:
        """Replace a reservation by its actual cost. ``None`` means unknown: the full amount counts as spent."""

        def change(state: Dict[str, Any]) -> None:
            entry = state["open"].pop(reservation_id, None)
            if entry is None:
                raise LedgerError(f"Unknown reservation {reservation_id}")
            actual = int(entry["micros"]) if micros is None else micros
            if actual < 0:
                raise ValueError("cost cannot be negative")
            officials = state["batches"].setdefault(entry["batch"], {"cap_micros": 0, "officials": {}})["officials"]
            officials[entry["slug"]] = int(officials.get(entry["slug"], 0)) + actual
            state["settled_micros"] += actual

        self._update(change)

    def set_total_cap(self, usd: float) -> None:
        micros = cap_micros(usd)

        def change(state: Dict[str, Any]) -> None:
            state["cap_micros"] = micros

        self._update(change)

    # -- reporting ----------------------------------------------------------

    def summary(self) -> Dict[str, Any]:
        state = _checked(self._read())
        held = sum(int(entry["micros"]) for entry in state["open"].values())
        return {
            "ledger": self.description,
            "total_cap_usd": state["cap_micros"] / 1e6,
            "spent_usd": state["settled_micros"] / 1e6,
            "held_usd": held / 1e6,
            "left_usd": max(0, state["cap_micros"] - state["settled_micros"] - held) / 1e6,
            "open_reservations": len(state["open"]),
        }

    def spent_usd(self, batch_id: str, slug: Optional[str] = None) -> float:
        """Settled plus held spending of a batch, or of one official in it."""
        state = _checked(self._read())
        settled = _batch_settled(state, batch_id)
        total = sum(settled.values()) if slug is None else int(settled.get(slug, 0))
        for entry in state["open"].values():
            if entry["batch"] == batch_id and slug in (None, entry["slug"]):
                total += int(entry["micros"])
        return total / 1e6


# ---------------------------------------------------------------------------
# Local file
# ---------------------------------------------------------------------------


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Exclusive lock across processes and threads, on Linux, macOS and Windows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        try:
            import fcntl
        except ImportError:  # Windows
            import msvcrt

            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def default_ledger_path() -> Path:
    return local_paths.data_dir / "officials" / "spend_ledger.json"


class FileSpendLedger(SpendLedger):
    def __init__(self, path: Optional[Path] = None) -> None:
        super().__init__()
        self.path = Path(path) if path else default_ledger_path()
        self.description = str(self.path)

    def _read(self) -> Dict[str, Any]:
        if not self.path.exists():
            return _new_state()
        try:
            return _checked(json.loads(self.path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise LedgerError(f"The spend ledger {self.path} is not valid JSON; refusing to spend") from exc

    def _update(self, change: Callable[[Dict[str, Any]], T]) -> T:
        with _locked(self.path.with_name(self.path.name + ".lock")):
            state = self._read()
            result = change(state)
            temporary = self.path.with_name(self.path.name + ".tmp")
            with open(temporary, "w", encoding="utf-8") as handle:
                json.dump(state, handle, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            return result


# ---------------------------------------------------------------------------
# Firestore
# ---------------------------------------------------------------------------


class FirestoreSpendLedger(SpendLedger):
    """The same state in one Firestore document, changed in a transaction."""

    def __init__(self, db: Any) -> None:
        super().__init__()
        self._ref = db.collection(FIRESTORE_OFFICIAL_SPEND_COLLECTION).document(LEDGER_DOCUMENT_ID)
        self._db = db
        self.description = f"Firestore {FIRESTORE_OFFICIAL_SPEND_COLLECTION}/{LEDGER_DOCUMENT_ID}"

    @staticmethod
    def _state_of(snapshot: Any) -> Dict[str, Any]:
        return _checked(snapshot.to_dict()) if snapshot.exists else _new_state()

    def _read(self) -> Dict[str, Any]:
        return self._state_of(self._ref.get())

    def _update(self, change: Callable[[Dict[str, Any]], T]) -> T:
        from google.cloud import firestore  # type: ignore

        @firestore.transactional
        def run(transaction: Any) -> T:
            state = self._state_of(self._ref.get(transaction=transaction))
            result = change(state)
            transaction.set(self._ref, state)
            return result

        # Many calls can finish at once; Firestore retries a contended transaction.
        return run(self._db.transaction(max_attempts=20))
