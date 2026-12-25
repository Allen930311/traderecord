"""Voiding a pre-trade draft (Allen, 2026-11-24: retire a duplicate pre-trade draft)."""

from __future__ import annotations

from pathlib import Path

import pytest

from test_backtest_capture_fields import _copy_registry, _draft_kwargs
from test_operational_closeout import _make_fixture
from trading_os.operational_lifecycle import LifecycleError, LifecycleStore

CONFIRMED = "2026-11-24T10:00:00Z"
REASON = "Replaced by the registered trade; the draft was a pre-entry duplicate."


def _store_with_draft(tmp_path: Path):
    _copy_registry(Path(__file__).resolve().parents[1], tmp_path)
    store = LifecycleStore(tmp_path)
    return store, store.create_draft(**_draft_kwargs(trade_type="backtest", source_method="manual_backtest"))["draft_id"]


def test_void_marks_the_draft_voided_and_keeps_history(tmp_path: Path) -> None:
    store, draft_id = _store_with_draft(tmp_path)
    before = list(store.project()["records"][draft_id]["lifecycle_event_ids"])
    event = store.void_draft(draft_id, confirmed_at=CONFIRMED, reason=REASON, superseded_by="T000901")
    record = store.project()["records"][draft_id]
    assert record["state"] == "VOIDED"
    assert record["void"]["superseded_by"] == "T000901"
    assert record["void"]["approval_source"] == "same_conversation_agent_attestation"
    assert record["lifecycle_event_ids"] == before + [event["event_id"]]  # nothing removed


def test_a_voided_draft_accepts_no_further_events(tmp_path: Path) -> None:
    store, draft_id = _store_with_draft(tmp_path)
    store.void_draft(draft_id, confirmed_at=CONFIRMED, reason=REASON)
    with pytest.raises(LifecycleError, match="illegal lifecycle transition"):
        store.attach_evidence(draft_id, {"source_ref": "fixture://x", "timing": "pre_trade", "type": "chart_snapshot", "category": "pre_trade_context", "sha256": "a" * 64})
    with pytest.raises(LifecycleError, match="illegal lifecycle transition"):
        store.mark_entry_pending(draft_id)


def test_void_retry_is_idempotent_and_changed_content_fails_closed(tmp_path: Path) -> None:
    store, draft_id = _store_with_draft(tmp_path)
    first = store.void_draft(draft_id, confirmed_at=CONFIRMED, reason=REASON)
    assert store.void_draft(draft_id, confirmed_at=CONFIRMED, reason=REASON)["event_id"] == first["event_id"]
    with pytest.raises(LifecycleError, match="changed content"):
        store.void_draft(draft_id, confirmed_at=CONFIRMED, reason="another reason")


@pytest.mark.parametrize("bad", [None, "", "not-a-time"])
def test_void_requires_a_confirmation_time(tmp_path: Path, bad) -> None:
    store, draft_id = _store_with_draft(tmp_path)
    with pytest.raises(LifecycleError, match="confirmed_at"):
        store.void_draft(draft_id, confirmed_at=bad, reason=REASON)


@pytest.mark.parametrize("bad", [None, "", "   ", "x" * 2001])
def test_void_requires_a_reason(tmp_path: Path, bad) -> None:
    store, draft_id = _store_with_draft(tmp_path)
    with pytest.raises(LifecycleError, match="reason"):
        store.void_draft(draft_id, confirmed_at=CONFIRMED, reason=bad)


def test_void_refuses_unknown_draft_and_registered_trades(tmp_path: Path) -> None:
    store, draft_id = _store_with_draft(tmp_path)
    with pytest.raises(LifecycleError, match="existing draft"):
        store.void_draft("rec_" + "0" * 20, confirmed_at=CONFIRMED, reason=REASON)
    source = Path(__file__).resolve().parents[1]
    trade_store, _, trade_id = _make_fixture(source, tmp_path / "trade", write_review=False)
    registered_draft = trade_store.project()["records"][trade_id]["draft_id"]
    with pytest.raises(LifecycleError):
        trade_store.void_draft(registered_draft, confirmed_at=CONFIRMED, reason=REASON)
