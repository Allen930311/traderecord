# traderecord

**An evidence-first trading journal engine for humans and AI agents.**

traderecord keeps one durable record of your trades: what happened, why you took
it, the chart evidence, and an independent review afterwards. The design goal is
that nothing in the record can be quietly rewritten, and that an AI agent can help
you maintain it without ever being the authority on what is true.

> **Status: early public release (v0.1).** The engine was extracted from a private
> repository that has run a real trading record for months. This public edition
> ships without any real trade data. It carries a small synthetic baseline
> ([`examples/`](examples/)) so most of the test suite runs; the tests that need the
> maintainer's private records are listed in [`private_only.json`](private_only.json)
> (see [Roadmap](#roadmap)). Expect rough edges
> and open an issue when you hit one.

## What it does

| Operation | Purpose |
|---|---|
| **Sync** | Read-only acquisition of provider/exchange facts into a deterministic ledger. |
| **Register** | Turn a candidate trade into a record, only after the owner confirms the facts, rationale and chart evidence. |
| **Review** | Review one registered trade independently, then save only the owner-confirmed judgment. |
| **Analyze** | Descriptive results and explicitly requested cross-trade diagnosis. |

The four operations are independent: registering never implies reviewing, and
analysis never rewrites records. Each operation is a YAML workflow in
[`workflows/`](workflows/).

## Demo

[![Trading Record concept demo (28 s, silent, Traditional Chinese)](docs/media/demo-zh-TW.gif)](docs/media/demo-zh-TW.mp4)

28-second silent concept demo (Traditional Chinese) of the four operations. Click it for the full-quality MP4. It uses fictional interface data and makes no performance claims.

## Architecture

YAML workflows drive the public engine, which writes canonical records, content-addressed evidence and generated exports. Personal data stays out of the repository.

## Open-source model

The engine is exported one way from a private repository, sanitized and leak-scanned. Real trading data is never exported.

## Design principles

- **Owner-confirmed writes.** An agent proposes; the owner confirms once; a frozen
  registration packet is what actually gets executed.
- **Content-addressed evidence.** Chart images and artifacts are stored by SHA-256
  and referenced by hash, so evidence cannot be swapped silently.
- **Append-only history.** Corrections are new records that supersede old ones.
- **Capability routing, not agent names.** Any agent (or person) that has the
  needed read/write permissions can run a workflow.
- **Pinned strategy versions.** Every trade is bound to the frozen rule version it
  was registered under ([`registry/`](registry/)).

## Quick start

Requires Python 3.10+. Run from a checkout.

```bash
git clone https://github.com/Allen930311/traderecord.git
cd traderecord
pip install pyyaml pytest
python -m pytest             # runs the public test suite
python -m trading_os --help  # list the engine commands
```

The strategies in [`registry/`](registry/) are **synthetic examples**
(`stg-example-a`, `stg-example-b`, ...) with placeholder rules. Replace them with your own strategy definitions.

## Desktop app (Windows)

![Desktop app overview with synthetic example trades](docs/media/desktop-app.png)

A read-only window over your journal: cumulative R, win rate, RR, trade list, review
progress and strategy performance. The interface is in Traditional Chinese. After the
Quick start above, run from the checkout:

```powershell
python -m trading_os projections refresh      # first run only: build the example data
python -m trading_os.desktop_app install      # creates a private venv and the shortcuts
```

Then open **Trading Record** from the desktop or Start menu. It needs the Microsoft Edge
WebView2 runtime, and pip downloads `pywebview` during the install. The app serves its page
on `127.0.0.1` only.

> **Known limitation:** the registration page (登記交易) does not complete in the public
> edition yet. Its publish step runs a test suite that includes private-only tests.
> When it does work, it commits and pushes to `origin/main`, so keep your real journal in
> a **private** repository, never in a public fork.

## Roadmap

- [x] A synthetic baseline (12 invented trades, fake pins) so the register, review and analyze flow and most tests run. Regenerate with `python examples/make_synthetic_baseline.py`.
- [ ] Synthetic equivalents for the 41 single tests still listed in `private_only.json` (they need private records or documents).
- [ ] Installable package (`pip install traderecord`); today the engine runs from a checkout.
- [ ] More provider adapters (contributions welcome).

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).
Security reports: [SECURITY.md](SECURITY.md).

## Disclaimer

This is record-keeping software, not financial advice, and not an execution or
signal system. Nothing here recommends any trade.

## License

[Apache-2.0](LICENSE)
