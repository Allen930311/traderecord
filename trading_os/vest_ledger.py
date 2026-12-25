"""Owner-supplied Vest fills -> the same normalized provider ledger PropW uses.

Source: Allen, 2026-11-24 - Vest Markets (evaluation account) has no API or sync, and
Allen approved Vest official-page fill screenshots (positions page, trade history) as
execution evidence. This replaces nothing in the PropW path: it is the Vest writer for
the existing `provider-ledgers/<provider>/normalized/trade-lifecycles.jsonl`, so census,
registration packets and the registration executor run unchanged for provider `vest`.

Vest shows no fill or lifecycle id, so `open_id` is a composite of
account + UTC entry time + instrument + direction + entry price + size. The Owner confirms the
numbers read from the screenshots before this runs; the screenshots' evidence hashes are
stored on the row so the fill can be traced back to what Allen supplied.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

PROVIDER = "vest"
LEDGER = Path("provider-ledgers") / PROVIDER / "normalized" / "trade-lifecycles.jsonl"
SOURCE_NOTE = "Allen, 2026-11-24: Vest official-page screenshots count as execution evidence"


class VestLedgerError(ValueError):
    pass


def _dec(name: str, value: Any, *, positive: bool = True) -> Decimal:
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise VestLedgerError(f"{name} must be a number: {value!r}") from exc
    if not number.is_finite() or (positive and number <= 0):
        raise VestLedgerError(f"{name} must be a positive number: {value!r}")
    return number


def _utc(name: str, local_time: str, utc_offset_hours: float) -> str:
    """Page-local time + the Owner-stated UTC offset -> UTC. The offset is never guessed."""

    try:
        naive = datetime.strptime(local_time.strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError as exc:
        raise VestLedgerError(f"{name} must look like 'YYYY-MM-DD HH:MM:SS': {local_time!r}") from exc
    utc = naive.replace(tzinfo=timezone(timedelta(hours=float(utc_offset_hours)))).astimezone(timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(value: Decimal) -> str:
    return format(value.normalize(), "f")


def open_id_for(account: str, entry_time: str, instrument: str, direction: str, price: Decimal, size: Decimal) -> str:
    slug = re.sub(r"[^a-z0-9]+", "", account.lower()) or "acct"
    stamp = re.sub(r"[^0-9]", "", entry_time)
    core = f"{PROVIDER}|{account}|{entry_time}|{instrument}|{direction}|{_num(price)}|{_num(size)}"
    return f"vest-{slug}-{stamp}-{hashlib.sha256(core.encode()).hexdigest()[:8]}"


def build_row(
    *,
    account: str,
    instrument: str,
    direction: str,
    entry_price: Any,
    size: Any,
    entry_time_local: str,
    utc_offset_hours: float,
    open_fee: Any,
    leverage: Any,
    evidence_sha256: list[str],
    exit_price: Any = None,
    exit_time_local: str | None = None,
    close_fee: Any = None,
    net_profit: Any = None,
    initial_stop_loss: Any = None,
    initial_take_profit: Any = None,
) -> dict[str, Any]:
    direction = direction.strip().lower()
    if direction not in {"long", "short"}:
        raise VestLedgerError("direction must be long or short")
    if not evidence_sha256 or not all(re.fullmatch(r"[0-9a-f]{64}", s) for s in evidence_sha256):
        raise VestLedgerError(f"at least one screenshot evidence sha256 is required ({SOURCE_NOTE})")
    price, qty = _dec("entry_price", entry_price), _dec("size", size)
    entry_time = _utc("entry_time_local", entry_time_local, utc_offset_hours)
    lifecycle: dict[str, Any] = {
        "provider": PROVIDER,
        "account": account,
        "instrument": instrument.strip().upper(),
        "direction": direction,
        "entry_price": _num(price),
        "entry_time": entry_time,
        "open_size": _num(qty),
        "open_fee": _num(_dec("open_fee", open_fee, positive=False)),
        "leverage": _num(_dec("leverage", leverage)),
        "initial_stop_loss": None if initial_stop_loss is None else _num(_dec("initial_stop_loss", initial_stop_loss)),
        "initial_take_profit": None if initial_take_profit is None else _num(_dec("initial_take_profit", initial_take_profit)),
        "evidence_sha256": sorted(set(evidence_sha256)),
        "source_note": SOURCE_NOTE,
        "funding_fee_sum": "0.0",
        "event_count": 1,
        "lifecycle_reason": None,
    }
    closing = (exit_price, exit_time_local, close_fee, net_profit)
    if any(v is not None for v in closing):
        if any(v is None for v in closing):
            raise VestLedgerError("a closed row needs exit_price, exit_time_local, close_fee and net_profit together")
        lifecycle.update(
            {
                "weighted_exit_price": _num(_dec("exit_price", exit_price)),
                "exit_time": _utc("exit_time_local", exit_time_local, utc_offset_hours),
                "close_fee_sum": _num(_dec("close_fee", close_fee, positive=False)),
                "net_profit_sum": format(_dec("net_profit", net_profit, positive=False), "f"),
                "closed_size": _num(qty),
                "is_closed": 1,
                "is_partial": 0,
                "provider_lifecycle_phase": "CLOSED",
                "normalization_status": "ok",
                "event_count": 2,
            }
        )
    else:
        lifecycle.update(
            {
                "is_closed": 0,
                "is_partial": 0,
                "provider_lifecycle_phase": "OPEN",
                "normalization_status": "open_only",
            }
        )
    open_id = open_id_for(account, entry_time, lifecycle["instrument"], direction, price, qty)
    lifecycle["open_id"] = open_id
    return {"open_id": open_id, "lifecycle": lifecycle}


def upsert_row(root: Path, row: dict[str, Any]) -> dict[str, Any]:
    """Add the row, or replace the same fill's OPEN row with its CLOSED row. Never touches other fills."""

    path = Path(root) / LEDGER
    rows: list[dict[str, Any]] = []
    if path.exists():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise VestLedgerError(f"invalid JSON in {path} line {number}") from exc
    action = "added"
    for index, existing in enumerate(rows):
        if existing.get("open_id") == row["open_id"]:
            was = existing["lifecycle"].get("provider_lifecycle_phase")
            if was == "CLOSED":
                raise VestLedgerError(f"{row['open_id']} is already CLOSED in the Vest ledger; refusing to rewrite a closed fill")
            rows[index] = row
            action = "updated"
            break
    else:
        rows.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return {"action": action, "open_id": row["open_id"], "path": str(LEDGER), "phase": row["lifecycle"]["provider_lifecycle_phase"]}
