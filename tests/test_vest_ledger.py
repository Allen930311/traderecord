from __future__ import annotations

import json

import pytest

from trading_os.registration_census import build_census
from trading_os.vest_ledger import VestLedgerError, build_row, upsert_row

SHA = "a" * 64
# Invented numbers: this file is exported to the public edition, so no real fill here (2026-12-25).
FILL = dict(
    account="Account 01", instrument="nq", direction="short", entry_price="20000.00", size="0.5000",
    entry_time_local="2026-01-15 14:00:00", utc_offset_hours=8, open_fee="0.30", leverage="50",
    evidence_sha256=[SHA],
)


def _census_root(tmp_path):
    (tmp_path / "canonical" / "lifecycle").mkdir(parents=True)
    (tmp_path / "canonical" / "lifecycle" / "identity-links.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "canonical" / "sequences").mkdir(parents=True)
    (tmp_path / "canonical" / "sequences" / "finalizations.json").write_text('{"records": []}', encoding="utf-8")
    return tmp_path


def test_open_row_uses_owner_offset_and_is_a_valid_open_lifecycle(tmp_path):
    row = build_row(**FILL)
    life = row["lifecycle"]
    assert life["entry_time"] == "2026-01-15T06:00:00Z"  # 14:00:00 at the Owner-stated UTC+8
    assert life["provider_lifecycle_phase"] == "OPEN" and life["normalization_status"] == "open_only"
    root = _census_root(tmp_path)
    upsert_row(root, row)
    census = build_census(root, "vest")
    (entry,) = census["rows"] if "rows" in census else census["lifecycles"]
    assert entry["provider_phase"] == "OPEN" and entry["open_id"] == row["open_id"]


def test_same_fill_gives_same_id_and_open_row_is_replaced_by_closed_row(tmp_path):
    first = build_row(**FILL)
    assert build_row(**FILL)["open_id"] == first["open_id"]
    upsert_row(tmp_path, first)
    closed = build_row(**FILL, exit_price="19900.00", exit_time_local="2026-01-15 20:00:00", close_fee="0.29", net_profit="50.0")
    assert closed["open_id"] == first["open_id"]
    assert upsert_row(tmp_path, closed)["action"] == "updated"
    rows = (tmp_path / "provider-ledgers/vest/normalized/trade-lifecycles.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1 and json.loads(rows[0])["lifecycle"]["provider_lifecycle_phase"] == "CLOSED"
    with pytest.raises(VestLedgerError, match="already CLOSED"):
        upsert_row(tmp_path, closed)


def test_refuses_missing_evidence_and_partial_close():
    with pytest.raises(VestLedgerError, match="Allen, 2026-11-24"):
        build_row(**{**FILL, "evidence_sha256": []})
    with pytest.raises(VestLedgerError, match="together"):
        build_row(**FILL, exit_price="19900.00")
