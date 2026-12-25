# traderecord status

Last checked: 2026-12-25

- State: v0.1.0 published (public, Apache-2.0). Since then (unreleased on main): synthetic baseline in `examples/`, restored tests (969 pass, 42 skipped), README diagrams.
- The strategy registry holds invented examples only (`stg-example-a` to `-f`). Replace them with your own strategies; do not publish real ones here.
- Windows desktop app added 2026-12-25 (unreleased on main): viewing works from a fresh clone; registering does not complete, because the full-suite gate includes `ingestion/` tests that are private.
- Known gaps: 41 single tests need private records (listed in `private_only.json`); not installable with `pip install` (runs from a checkout).
- Next step: make app registration work in the public edition; synthetic equivalents for the private-only tests; package for pip.
- Source of the engine: a private repository. Engine changes are exported one way with `scripts/public_export.py` (private side), which sanitizes, scans for leaks and strategy content, and reports drift. Do not edit exported files here; change them in the private repo.
