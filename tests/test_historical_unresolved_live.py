"""Historical LIVE executions may remain strategy-unresolved without losing owner-performance truth."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest

from resolver_helpers import matching_observations, no_match_observations, write_observations
from trading_os.operational_analytics import (
    _active_rule_pins,
    _canonical_observations,
    _group_metrics,
    _in_population,
    _load_b1,
    _summary_by_mode,
    refresh_analytics,
)
from trading_os.operational_lifecycle import LifecycleError, LifecycleStore
from trading_os.unified_capture import capture_retrospective_live
from review_test_support import owner_confirmed_review


def _copy_operational_inputs(source: Path, destination: Path) -> None:
    for relative in ("registry", "exports/method-validation", "exports/trader-dna/v1"):
        shutil.copytree(source / relative, destination / relative)
    for relative in (
        "canonical/adjudications",
        "canonical/sequences",
        "canonical/records/trades",
        "canonical/records/observations",
        "canonical/records/superseded",
    ):
        (destination / relative).mkdir(parents=True)
    (destination / "canonical/sequences/numbers.json").write_text(
        json.dumps({"live_next": 1, "backtest_next": 1, "allocated": [], "tombstones": []}) + "\n",
        encoding="utf-8",
    )
    (destination / "canonical/sequences/finalizations.json").write_text(
        json.dumps({"schema_version": "finalization-index.v1", "records": {}}) + "\n",
        encoding="utf-8",
    )


def _unresolved_kwargs(**overrides):
    values = {
        "strategy_observations": no_match_observations(),
        "symbol": "AAVEUSDT",
        "direction": "long",
        "intended_entry": "unknown",
        "stop_loss": "unknown",
        "take_profit": "unknown",
        "planned_rr": "unknown",
        "timeframe_context": "unknown",
        "timeframe_trigger": "15m",
        "market_context": "unknown",
        "setup_tags": [],
        "confirmation_tags": [],
        "thesis": "unknown",
        "chart_refs": [],
        "created_at": "2025-06-04T09:49:00+08:00",
        "provider_evidence": {
            "source_ref": "fixture://propw-unresolved-entry",
            "timing": "execution",
            "type": "broker_fill",
            "category": "entry",
            "sha256": "a" * 64,
            "captured_at": "2025-06-04T09:49:00+08:00",
        },
        "provider": "propw",
        "provider_lifecycle_id": "9900000000000001",
        "provider_execution_timestamp": "2025-06-04T09:49:00+08:00",
        "candidate_source": "fixture://propw-unresolved-match",
        "actual_entry": 270.5,
        "outcome_known_at_recording": True,
    }
    values.update(overrides)
    return values


def test_retrospective_live_no_match_uses_null_identity_and_stays_out_of_named_stats(tmp_path: Path) -> None:
    source = Path(__file__).resolve().parents[1]
    _copy_operational_inputs(source, tmp_path)
    store = LifecycleStore(tmp_path)

    result = capture_retrospective_live(store, **_unresolved_kwargs())
    draft_id = result["draft_id"]
    trade_id = result["trade_id"]

    draft = json.loads((tmp_path / "canonical/drafts" / f"{draft_id}.json").read_text(encoding="utf-8"))
    assert draft["type"] == "live"
    assert draft["recording_timing"] == "retrospective"
    assert draft["strategy"] == {
        "strategy_id": None,
        "rule_version": None,
        "setup_tags": [],
        "confirmation_tags": [],
        "variant": None,
    }
    assert store.current()["records"][trade_id]["strategy_id"] is None
    assert store.current()["records"][trade_id]["strategy_resolution"]["status"] == "no_match"

    exit_ref = "fixture://propw-unresolved-exit"
    store.final_close(
        trade_id,
        exit_price=265.25,
        closed_at="2025-06-04T10:12:00+08:00",
        realized_r=-1.0,
        provider_pnl=-10.0,
        source_ref=exit_ref,
    )
    store.attach_evidence(
        draft_id,
        {
            "source_ref": exit_ref,
            "timing": "post_trade",
            "type": "broker_fill",
            "category": "exit",
            "sha256": "b" * 64,
            "captured_at": "2025-06-04T10:12:00+08:00",
        },
    )
    store.verify_exit(
        trade_id,
        authority_class="owner_attestation",
        evidence_refs=[exit_ref],
        realized_r=-1.0,
    )
    owner_confirmed_review(
        store,
        trade_id,
        {
            "rule_compliance": "not_observable",
            "diagnostic_class": "INSUFFICIENT",
            "entry_quality": "unknown",
            "evidence_completeness": "complete",
        },
        reviewed_at="2025-06-04T10:14:00+08:00",
    )

    refresh_analytics(tmp_path, generated_at="2026-09-22T00:00:00Z", source_commit="a" * 40)
    analytics = json.loads((tmp_path / "exports/operational/analytics/current.json").read_text(encoding="utf-8"))
    row = next(item for item in analytics["canonical_read_model"] if item["trade_id"] == trade_id)
    assert row["strategy_id"] is None
    assert row["rule_version"] is None
    assert row["counted"] is False
    assert row["exclusion_reason"] == "strategy_no_match"
    assert all(item["trade_id"] != trade_id for item in analytics["canonical_read_model"] if item["strategy_id"] == "stg-example-c")


def test_unresolved_strategy_placeholder_is_retrospective_live_only(tmp_path: Path) -> None:
    source = Path(__file__).resolve().parents[1]
    _copy_operational_inputs(source, tmp_path)
    store = LifecycleStore(tmp_path)

    with pytest.raises(LifecycleError, match="requires a strategy_resolution"):
        store.create_draft(
            strategy_id="unknown",
            rule_version="historical-unknown",
            symbol="AAVEUSDT",
            direction="long",
            intended_entry=270.5,
            stop_loss=260.0,
            take_profit=270.0,
            planned_rr=1.0,
            timeframe_context="15m",
            timeframe_trigger="15m",
            market_context="historical live capture",
            setup_tags=[],
            confirmation_tags=[],
            thesis="historical live capture",
            chart_refs=[],
            created_at="2025-06-04T09:49:00+08:00",
            trade_type="live",
            recording_timing="contemporaneous",
        )


def test_v2_review_correction_preserves_execution_identity_and_evidence(tmp_path: Path) -> None:
    source = Path(__file__).resolve().parents[1]
    _copy_operational_inputs(source, tmp_path)
    store = LifecycleStore(tmp_path)
    result = capture_retrospective_live(store, **_unresolved_kwargs())
    draft_id = result["draft_id"]
    trade_id = result["trade_id"]
    exit_ref = "fixture://v2-correction-exit"
    store.final_close(
        trade_id,
        exit_price=265.25,
        closed_at="2025-06-04T10:12:00+08:00",
        realized_r=-1.0,
        provider_pnl=-10.0,
        source_ref=exit_ref,
    )
    store.attach_evidence(
        draft_id,
        {
            "source_ref": exit_ref,
            "timing": "post_trade",
            "type": "broker_fill",
            "category": "exit",
            "sha256": "b" * 64,
            "captured_at": "2025-06-04T10:12:00+08:00",
        },
    )
    store.verify_exit(
        trade_id,
        authority_class="owner_attestation",
        evidence_refs=[exit_ref],
        realized_r=-1.0,
        provider_pnl=-10.0,
        provider_pnl_authority="provider_read_only",
    )
    owner_confirmed_review(
        store,
        trade_id,
        {"rule_compliance": "not_observable", "diagnostic_class": "INSUFFICIENT", "entry_quality": "unknown", "evidence_completeness": "complete"},
        reviewed_at="2025-06-04T10:14:00+08:00",
    )
    record_path = tmp_path / "canonical/records/trades" / f"{trade_id}.json"
    before = json.loads(record_path.read_text(encoding="utf-8"))
    immutable_before = {key: before[key] for key in ("trade_id", "trade_no", "identity", "actual", "evidence", "strategy")}

    store.correct_review(
        trade_id,
        {"entry_quality": "owner_observed_no_meaningful_setup_at_actual_entry"},
        {
            "status": "unresolved",
            "strategy_id": None,
            "rule_version": None,
            "resolution_source": "tradingview_replay_owner_review",
            "confidence": "high_for_unresolved",
            "reason": "No recognized setup is observable at the actual entry timestamp.",
            "strategy_stats_eligible": False,
        },
        corrected_at="2026-09-22T10:00:00Z",
        correction_id="v2-aave-9900000000000001",
    )

    current = store.current()["records"][trade_id]
    after = json.loads(record_path.read_text(encoding="utf-8"))
    assert current["review"]["entry_quality"] == "owner_observed_no_meaningful_setup_at_actual_entry"
    assert current["strategy_resolution"]["status"] == "unresolved"
    assert current["strategy_resolution"]["strategy_id"] is None
    assert current["strategy_resolution"]["strategy_stats_eligible"] is False
    assert after["strategy_resolution"]["status"] == "unresolved"
    assert after["review"]["entry_quality"] == "owner_observed_no_meaningful_setup_at_actual_entry"
    assert {key: after[key] for key in immutable_before} == immutable_before

    refresh_analytics(tmp_path, generated_at="2026-09-22T00:00:00Z", source_commit="a" * 40)
    analytics = json.loads((tmp_path / "exports/operational/analytics/current.json").read_text(encoding="utf-8"))
    row = next(item for item in analytics["canonical_read_model"] if item["trade_id"] == trade_id)
    assert row["strategy_resolution_status"] == "unresolved"
    assert row["strategy_stats_eligible"] is False
    assert row["review_entry_quality"] == "owner_observed_no_meaningful_setup_at_actual_entry"
    assert row["counted"] is False
    assert row["performance_eligible"] is True
    assert row["exclusion_reason"] == "strategy_unresolved"
    assert row["provider_pnl_verified"] is True
    assert any(item["trade_id"] == trade_id for item in analytics["performance_observations"])
    assert all(item["trade_id"] != trade_id for item in analytics["observations"])
    assert analytics["summary_by_mode"]["live"]["provider_pnl_observation_count"] == 1
    assert analytics["summary_by_mode"]["live"]["verified_provider_pnl"] == -10.0
    assert analytics["strategy_summary_by_mode"]["live"]["provider_pnl_observation_count"] == 0
    assert analytics["summary_by_mode"]["live"]["count"] == analytics["strategy_summary_by_mode"]["live"]["count"] + 1
