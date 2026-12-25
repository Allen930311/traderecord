"""Private/local Trade View V3 (Trading Workspace presentation layer).

The browser is a presentation layer only.  It filters rows and renders
precomputed values; it never calculates performance or health metrics.
V3 is a presentation-only workspace over the existing V2 read model. It adds
calm navigation, Home / Journal / Review / Insights information hierarchy,
responsive rows, and a case-reading Trade Detail view (evidence / planned vs
actual / timeline / review / collapsed advanced details), all still generated
as static local files (index.html + style.css + app.js + trade-view-data.json)
served by the same safe local handler below. It does not change canonical
semantics, lifecycle state, analytics authority, or countability.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit

from .evidence_store import EvidenceStore, EvidenceStoreError
from .operational_analytics import load_current
from .operational_lifecycle import LIFECYCLE_STATES
from .provider_sync_status import read_provider_sync_recency
from .registration_census import build_census, select_candidates
from .registry import load_registry
from .strategy_health import load_current_health


TRADE_VIEW_SCHEMA = "trade-view.v1"
DEFAULT_OUTPUT = Path("exports/operational/trade-view")

_LIFECYCLE_STATE_SET = frozenset(LIFECYCLE_STATES)
_ACTIVE_LIFECYCLE_STATES = frozenset(
    state
    for state in ("PRE_TRADE_DRAFT", "ENTRY_PENDING_VERIFICATION", "OPEN", "PARTIALLY_CLOSED")
    if state in _LIFECYCLE_STATE_SET
)
_REVIEWABLE_LIFECYCLE_STATES = frozenset(
    state for state in ("CLOSED", "REVIEW_PENDING") if state in _LIFECYCLE_STATE_SET
)


def _lifecycle_state(row: Mapping[str, Any]) -> str | None:
    """Return only a formal lifecycle state; historical labels stay separate."""

    for value in (row.get("lifecycle_state"), row.get("state"), row.get("status")):
        if value in _LIFECYCLE_STATE_SET:
            return str(value)
    return None


def _is_active_lifecycle(row: Mapping[str, Any]) -> bool:
    return _lifecycle_state(row) in _ACTIVE_LIFECYCLE_STATES


def _needs_review(row: Mapping[str, Any]) -> bool:
    """Only closed/review-pending lifecycle records can enter Review."""

    if row.get("status") in {"historical_seed", "linked_to_historical_seed"}:
        return False
    if row.get("exclusion_reason") in {"inactive_strategy", "migrated_canonical_overlap"}:
        return False
    return _lifecycle_state(row) in _REVIEWABLE_LIFECYCLE_STATES and row.get("review_status") != "reviewed"

# Evidence artifact filenames are always exactly "<64 hex chars><ext>"
# (see evidence_store.EvidenceStore -- sha256 hex digest plus a magic-byte
# or extension-derived suffix). Anything not shaped like this is rejected
# before it ever touches the filesystem, including any request containing
# "..", "/", or a character outside this allow-list.
_EVIDENCE_FILENAME_RE = re.compile(r"^[0-9a-f]{64}\.[a-z0-9]{1,10}$")
_EVIDENCE_CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def make_trade_view_handler(doc_root: Path, evidence_dir: Path) -> type[SimpleHTTPRequestHandler]:
    """Build a request handler for the local Trade View server.

    Serves the Trade View ``doc_root`` (index.html, trade-view-data.json)
    exactly as :class:`SimpleHTTPRequestHandler` always has, plus one
    additional, narrowly scoped route: ``GET /evidence/<sha256>.<ext>``,
    which serves a file from the content-addressed evidence store
    (``evidence_dir``) -- and only a file that (a) has a filename shaped
    like a store artifact and (b) resolves to a real path still inside
    ``evidence_dir`` after resolution. This is what lets evidence links
    actually open through the local HTTP server, which cannot otherwise
    traverse above its own document root to reach
    ``canonical/evidence/artifacts/``.
    """

    doc_root = Path(doc_root).resolve()
    evidence_dir = Path(evidence_dir).resolve()
    evidence_store = EvidenceStore(evidence_dir.parents[2])

    class TradeViewRequestHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(doc_root), **kwargs)

        def _serve_evidence(self, raw_name: str) -> None:
            name = unquote(raw_name)
            if not _EVIDENCE_FILENAME_RE.fullmatch(name):
                self.send_error(404)
                return
            candidate = (evidence_dir / name).resolve()
            if candidate.parent != evidence_dir:
                self.send_error(404)
                return
            try:
                data = evidence_store.read(f"artifact:{name}")
            except EvidenceStoreError:
                self.send_error(404)
                return
            content_type = _EVIDENCE_CONTENT_TYPES.get(candidate.suffix.lower(), "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 - stdlib method name
            path_only = urlsplit(self.path).path
            if path_only.startswith("/evidence/"):
                self._serve_evidence(path_only[len("/evidence/"):])
                return
            super().do_GET()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    return TradeViewRequestHandler


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Trade View</title>
<link rel="stylesheet" href="style.css">
</head><body>
<div id="app" role="application" aria-label="Trade View"></div>
<script src="app.js"></script>
</body></html>
"""


# Trade View V2 journal aesthetic: dark, calm, financial. Kept as a plain
# stylesheet (no framework) consistent with the existing local/private
# architecture -- see trade_view.py module docstring.
STYLE_CSS = r"""
:root{color-scheme:dark;--bg:#0a0e17;--panel:#111827;--panel-2:#0d1420;--line:#232d40;--text:#e7edf8;--muted:#8b98b3;--accent:#5fd3c4;--accent-2:#6fa8ff;--win:#4fd07f;--loss:#f26d6d;--be:#c9c26a;--warn:#e2a444;--live:#5fd3c4;--backtest:#8f7ee0}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 -apple-system,Segoe UI,system-ui,sans-serif}
a{color:var(--accent-2)}
button{font:inherit}
.app-shell{max-width:1360px;margin:0 auto;padding:20px 20px 60px}
.app-header{display:flex;align-items:baseline;justify-content:space-between;gap:12px;margin-bottom:18px;flex-wrap:wrap}
.app-header h1{font-size:18px;letter-spacing:.08em;margin:0;text-transform:uppercase;color:var(--text)}
.app-header .tagline{color:var(--muted);font-size:12px}
.segmented{display:inline-flex;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:3px;gap:2px}
.segmented button{background:transparent;border:0;color:var(--muted);padding:7px 16px;border-radius:8px;cursor:pointer;font-size:12px;letter-spacing:.04em;text-transform:uppercase}
.segmented button.active{background:var(--panel-2);color:var(--text);box-shadow:inset 0 0 0 1px var(--line)}
.combined-warning{color:var(--warn);font-size:12px;margin:6px 0 18px;opacity:.9}
.kpi-row{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:16px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.kpi .kpi-label{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.06em}
.kpi .kpi-value{font-size:26px;font-weight:600;margin-top:6px}
.kpi .kpi-value.pos{color:var(--win)}
.kpi .kpi-value.neg{color:var(--loss)}
.kpi-ring{display:flex;align-items:center;gap:10px}
.spark-panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin-bottom:22px}
.spark-panel h3{margin:0 0 8px;font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);font-weight:600}
.spark-empty{color:var(--muted);font-size:12px;padding:8px 0}
.section-title{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin:26px 0 10px;display:flex;align-items:center;justify-content:space-between}
.toolbar{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;margin-bottom:12px}
.toolbar label{display:flex;flex-direction:column;gap:4px;color:var(--muted);font-size:11px}
.toolbar input,.toolbar select{background:var(--panel);border:1px solid var(--line);border-radius:8px;color:var(--text);padding:7px 9px;font-size:12px}
.toolbar details{position:relative}
.toolbar details[open] .filter-pop{display:grid}
.filter-toggle{background:var(--panel);border:1px solid var(--line);border-radius:8px;color:var(--text);padding:7px 12px;font-size:12px;cursor:pointer}
.filter-pop{display:none;grid-template-columns:repeat(2,1fr);gap:8px;position:absolute;z-index:5;top:calc(100% + 6px);background:var(--panel-2);border:1px solid var(--line);border-radius:10px;padding:12px;min-width:280px}
.table-wrap{overflow-x:auto;border:1px solid var(--line);border-radius:12px}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:9px 12px;border-bottom:1px solid var(--line);white-space:nowrap;font-size:13px}
th{color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.04em;position:sticky;top:0;background:var(--panel-2)}
tr.trade-row{cursor:pointer}
tr.trade-row:hover{background:rgba(255,255,255,.03)}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;letter-spacing:.03em;text-transform:uppercase}
.badge-win{background:rgba(79,208,127,.15);color:var(--win)}
.badge-loss{background:rgba(242,109,109,.15);color:var(--loss)}
.badge-be{background:rgba(201,194,106,.15);color:var(--be)}
.badge-unknown{background:rgba(139,152,179,.15);color:var(--muted)}
.badge-live{background:rgba(95,211,196,.15);color:var(--live)}
.badge-paper{background:rgba(236,180,92,.15);color:var(--warning)}
.badge-backtest{background:rgba(143,126,224,.15);color:var(--backtest)}
.badge-long{background:rgba(95,211,196,.12);color:var(--accent)}
.badge-short{background:rgba(242,109,109,.12);color:var(--loss)}
.badge-status{background:rgba(139,152,179,.12);color:var(--muted)}
.empty-row td{color:var(--muted);text-align:center;padding:26px}
.trade-cards{display:grid;gap:8px}
.trade-card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin-bottom:10px;cursor:pointer}
.trade-card .row1{display:flex;justify-content:space-between;align-items:center}
.trade-card .row2{display:flex;gap:8px;margin-top:6px;flex-wrap:wrap;color:var(--muted);font-size:12px}
.health-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
.health-item{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px}
.health-item h3{margin:0 0 6px;font-size:13px}
.state{color:var(--accent);text-transform:uppercase;letter-spacing:.06em;font-size:11px}
.queue{display:grid;gap:8px}
.queue-item{background:var(--panel);border:1px solid #4a3a1f;border-radius:10px;padding:10px 12px}
.provenance{margin-top:26px}
.provenance summary{cursor:pointer;color:var(--muted);font-size:12px}
.provenance .kv{display:grid;grid-template-columns:200px 1fr;gap:6px;font-size:12px;color:var(--muted);margin-top:10px}
.provenance code{color:var(--text);word-break:break-all}
.note{color:var(--muted);font-size:12px}

/* --- Trade Detail overlay --- */
#detail-overlay{position:fixed;inset:0;background:rgba(4,7,14,.72);display:none;align-items:flex-start;justify-content:center;padding:28px 16px;overflow-y:auto;z-index:50}
#detail-overlay.open{display:flex}
.detail-panel{background:var(--panel-2);border:1px solid var(--line);border-radius:16px;max-width:980px;width:100%;padding:24px;position:relative}
.detail-close{position:absolute;top:16px;right:16px;background:var(--panel);border:1px solid var(--line);color:var(--text);border-radius:8px;padding:6px 10px;cursor:pointer}
.detail-header{display:flex;flex-wrap:wrap;gap:10px 18px;align-items:baseline;margin-bottom:6px}
.detail-header h2{margin:0;font-size:20px}
.detail-sub{color:var(--muted);font-size:12px;margin-bottom:18px}
.detail-grid{display:grid;grid-template-columns:1fr 1fr;gap:18px}
.detail-block{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin-bottom:16px}
.detail-block h3{margin:0 0 10px;font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}
.kv-list{display:grid;grid-template-columns:auto 1fr;gap:6px 14px;font-size:13px}
.kv-list dt{color:var(--muted)}
.kv-list dd{margin:0}
.hero-image{border-radius:12px;overflow:hidden;border:1px solid var(--line);background:var(--panel);cursor:zoom-in}
.hero-image img{width:100%;display:block;max-height:520px;object-fit:contain;background:#000}
.evidence-empty{color:var(--muted);font-size:13px;background:var(--panel);border:1px dashed var(--line);border-radius:12px;padding:22px;text-align:center}
.gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:10px}
.gallery figure{margin:0;cursor:zoom-in}
.gallery img{width:100%;height:90px;object-fit:cover;border-radius:8px;border:1px solid var(--line)}
.gallery figcaption{font-size:10px;color:var(--muted);margin-top:4px;text-transform:uppercase;letter-spacing:.03em}
.evidence-subgroup h4{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;margin:14px 0 8px}
.lightbox{position:fixed;inset:0;background:rgba(0,0,0,.88);display:none;align-items:center;justify-content:center;z-index:60;padding:24px}
.lightbox.open{display:flex}
.lightbox img{max-width:100%;max-height:100%;border-radius:8px}
.historical-note{color:var(--muted);font-size:13px;font-style:italic}

@media(max-width:860px){
  .kpi-row{grid-template-columns:repeat(2,1fr)}
  .detail-grid{grid-template-columns:1fr}
}
@media(max-width:760px){
  .table-wrap{display:none}
  .trade-cards{display:block}
}
@media(max-width:520px){
  .kpi-row{grid-template-columns:1fr 1fr}
  .app-shell{padding:14px 14px 50px}
  .detail-panel{padding:16px}
}
"""


# Browser is presentation-only: it fetches trade-view-data.json (already
# fully computed by trading_os.operational_analytics /
# trading_os.strategy_health) and renders it. There is no ratio/statistic
# arithmetic anywhere in this file beyond pure display formatting of an
# already-governed number (e.g. 0.639 -> "63.9%"). The cumulative_r_by_mode
# series plotted below is computed entirely in operational_analytics.py
# (_cumulative_r_by_mode) and reaches the browser unmodified; this script
# only maps its already-summed points onto an SVG viewBox (display scaling,
# not a derived metric). Filtering only narrows which already-governed rows
# are displayed.
APP_JS = r"""
(function () {
  "use strict";
  var state = { data: null, mode: "all", filters: { from: "", to: "", strategy: "", symbol: "", status: "", search: "" } };

  function esc(v) {
    if (v === null || v === undefined || v === "") return "—";
    return String(v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  // Pure formatting of an already-governed number. Never derives a new ratio.
  function fmtPct(v) { return (v === null || v === undefined) ? "—" : (Math.round(v * 1000) / 10).toFixed(1) + "%"; }
  function fmtR(v) { return (v === null || v === undefined) ? "—" : (Math.round(v * 100) / 100).toFixed(2); }
  function fmtNum(v) { return (v === null || v === undefined) ? "—" : String(v); }
  function displayStrategy(row) { return row.strategy_display_name || row.strategy_id || "—"; }

  function outcomeBadge(outcome) {
    var cls = { win: "badge-win", loss: "badge-loss", breakeven: "badge-be" }[outcome] || "badge-unknown";
    var label = { win: "WIN", loss: "LOSS", breakeven: "BE" }[outcome] || "UNKNOWN";
    return '<span class="badge ' + cls + '">' + label + "</span>";
  }
  function modeBadge(mode) {
    if (mode === "live") return '<span class="badge badge-live">LIVE</span>';
    if (mode === "paper") return '<span class="badge badge-paper">PAPER</span>';
    if (mode === "backtest") return '<span class="badge badge-backtest">BACKTEST</span>';
    return '<span class="badge badge-unknown">' + esc(mode) + "</span>";
  }
  function sideBadge(direction) {
    var d = (direction || "").toLowerCase();
    if (d === "long") return '<span class="badge badge-long">LONG</span>';
    if (d === "short") return '<span class="badge badge-short">SHORT</span>';
    return '<span class="badge badge-unknown">—</span>';
  }
  function statusBadge(row) {
    if (row.counted !== true) return '<span class="badge badge-status" title="' + esc(row.exclusion_reason) + '">Needs review</span>';
    if (row.status === "historical_seed") return '<span class="badge badge-status">Historical</span>';
    if (row.review_status === "reviewed") return '<span class="badge badge-status">Reviewed</span>';
    return '<span class="badge badge-status">Open</span>';
  }

  function visible(row, f) {
    if (state.mode !== "all" && row.mode !== state.mode) return false;
    if (f.from && (!row.open_date || row.open_date < f.from)) return false;
    if (f.to && (!row.open_date || row.open_date > f.to)) return false;
    if (f.strategy && row.strategy_id !== f.strategy) return false;
    if (f.symbol && row.symbol !== f.symbol) return false;
    if (f.status) {
      if (f.status === "reviewed" && row.review_status !== "reviewed") return false;
      if (f.status === "needs_review" && row.counted === true) return false;
      if (f.status === "historical" && row.status !== "historical_seed") return false;
    }
    if (f.search) {
      var hay = (esc(row.symbol) + " " + esc(displayStrategy(row)) + " " + esc(row.reference) + " " + esc((row.advanced && row.advanced.trade_no) || "")).toLowerCase();
      if (hay.indexOf(f.search.toLowerCase()) === -1) return false;
    }
    return true;
  }

  function currentModeSummary() {
    var modes = (state.data && state.data.summary_by_mode) || {};
    return modes[state.mode] || {};
  }

  function renderKpis() {
    var s = currentModeSummary();
    var totalCls = (s.total_r > 0) ? "pos" : (s.total_r < 0) ? "neg" : "";
    var html = [
      ["Total R", fmtR(s.total_r), totalCls],
      ["Profit Factor", fmtNum(s.profit_factor), ""],
      ["Win Rate", fmtPct(s.win_rate), ""],
      ["Avg R", fmtR(s.mean_r), ""]
    ].map(function (x) {
      return '<div class="kpi"><div class="kpi-label">' + esc(x[0]) + '</div><div class="kpi-value ' + x[2] + '">' + x[1] + "</div></div>";
    }).join("");
    document.getElementById("kpi-row").innerHTML = html;
    var warn = document.getElementById("combined-warning");
    warn.style.display = state.mode === "all" ? "block" : "none";
  }

  function renderSpark() {
    var series = ((state.data && state.data.cumulative_r_by_mode) || {})[state.mode] || [];
    var el = document.getElementById("spark");
    if (!series.length) { el.innerHTML = '<div class="spark-empty">No governed closed trades in this mode yet.</div>'; return; }
    var w = 640, h = 90, pad = 6;
    var values = series.map(function (p) { return p.cumulative_r; });
    var min = Math.min(0, values.reduce(function (a, b) { return Math.min(a, b); }, 0));
    var max = Math.max(0, values.reduce(function (a, b) { return Math.max(a, b); }, 0));
    var span = (max - min) || 1;
    var stepX = series.length > 1 ? (w - pad * 2) / (series.length - 1) : 0;
    var points = values.map(function (v, i) {
      var x = pad + i * stepX;
      var y = h - pad - ((v - min) / span) * (h - pad * 2);
      return x.toFixed(1) + "," + y.toFixed(1);
    }).join(" ");
    var zeroY = (h - pad - ((0 - min) / span) * (h - pad * 2)).toFixed(1);
    el.innerHTML = '<svg viewBox="0 0 ' + w + " " + h + '" preserveAspectRatio="none" style="width:100%;height:90px">' +
      '<line x1="0" y1="' + zeroY + '" x2="' + w + '" y2="' + zeroY + '" stroke="#232d40" stroke-dasharray="4 3" />' +
      '<polyline fill="none" stroke="#5fd3c4" stroke-width="2" points="' + points + '" /></svg>';
  }

  function renderModeSelector() {
    var el = document.getElementById("mode-selector");
    var modes = [["live", "Live"], ["paper", "Paper"], ["backtest", "Backtest"], ["all", "All"]];
    el.innerHTML = modes.map(function (m) {
      return '<button data-mode="' + m[0] + '" class="' + (state.mode === m[0] ? "active" : "") + '">' + m[1] + "</button>";
    }).join("");
    Array.prototype.forEach.call(el.querySelectorAll("button"), function (btn) {
      btn.addEventListener("click", function () { state.mode = btn.getAttribute("data-mode"); renderAll(); });
    });
  }

  function tradeRowsHtml(rows) {
    if (!rows.length) return '<tr class="empty-row"><td colspan="9">No trades match the selected filters.</td></tr>';
    return rows.map(function (r) {
      return '<tr class="trade-row" data-testid="trade-row" data-ref="' + esc(r.reference) + '" tabindex="0">' +
        "<td>" + esc(r.open_date) + "</td>" +
        "<td>" + esc(r.symbol) + "</td>" +
        "<td>" + sideBadge(r.direction) + "</td>" +
        "<td>" + esc(displayStrategy(r)) + "</td>" +
        "<td>" + modeBadge(r.mode) + "</td>" +
        "<td>" + outcomeBadge(r.outcome) + "</td>" +
        "<td>" + fmtR(r.realized_r) + "</td>" +
        "<td>" + statusBadge(r) + "</td>" +
        '<td class="opt-col">' + fmtR(r.entry) + " / " + fmtR(r.exit) + "</td>" +
        "</tr>";
    }).join("");
  }
  function tradeCardsHtml(rows) {
    if (!rows.length) return '<div class="note">No trades match the selected filters.</div>';
    return rows.map(function (r) {
      return '<div class="trade-card" data-testid="trade-row" data-ref="' + esc(r.reference) + '">' +
        '<div class="row1"><strong>' + esc(r.symbol) + " · " + esc(displayStrategy(r)) + "</strong>" + outcomeBadge(r.outcome) + "</div>" +
        '<div class="row2">' + esc(r.open_date) + " " + modeBadge(r.mode) + " " + sideBadge(r.direction) + " R=" + fmtR(r.realized_r) + "</div>" +
        "</div>";
    }).join("");
  }

  function renderTrades() {
    var d = state.data;
    var rows = d.rows.filter(function (r) { return visible(r, state.filters); });
    document.getElementById("trades-body").innerHTML = tradeRowsHtml(rows);
    document.getElementById("trade-cards").innerHTML = tradeCardsHtml(rows);
    Array.prototype.forEach.call(document.querySelectorAll('[data-testid="trade-row"]'), function (el) {
      el.addEventListener("click", function () { location.hash = "#/trade/" + encodeURIComponent(el.getAttribute("data-ref")); });
    });
  }

  function renderHealth() {
    var d = state.data;
    document.getElementById("health").innerHTML = (d.health || []).map(function (h) {
      return '<article class="health-item"><h3>' + esc(h.strategy_id) + ' <span class="state">' + esc(h.health_state) + "</span></h3>" +
        "<div>n=" + esc(h.sample_n) + " · live=" + esc(h.live_n) + " · backtest=" + esc(h.backtest_n) + "</div>" +
        "<div>win rate=" + fmtPct(h.performance_summary.win_rate) + " · expectancy=" + fmtR(h.performance_summary.expectancy_r) + " · PF=" + fmtNum(h.performance_summary.profit_factor) + "</div>" +
        '<p class="note">' + esc((h.limitations || []).join(" ")) + "</p></article>";
    }).join("");
  }
  function renderQueue() {
    var d = state.data;
    document.getElementById("queue").innerHTML = (d.review_queue || []).map(function (q) {
      return '<div class="queue-item"><strong>' + esc(q.reference) + "</strong> — " + esc(q.reason) + "</div>";
    }).join("") || '<div class="note">Review queue cleared.</div>';
  }
  function renderProvenance() {
    var d = state.data;
    document.getElementById("provenance-body").innerHTML =
      '<div class="kv"><span>Analytics artifact digest</span><code>' + esc(d.sources.analytics_artifact_digest) + "</code></div>" +
      '<div class="kv"><span>Health artifact digest</span><code>' + esc(d.sources.health_artifact_digest) + "</code></div>" +
      '<div class="kv"><span>Canonical projection</span><code>' + esc(d.sources.canonical_projection) + "</code></div>" +
      '<div class="kv"><span>Generated at</span><code>' + esc(d.generated_at) + "</code></div>";
  }

  function populateFilterOptions() {
    var d = state.data;
    var strategySel = document.getElementById("f-strategy");
    strategySel.innerHTML = '<option value="">All strategies</option>' + d.filters.strategy.map(function (s) {
      return '<option value="' + esc(s) + '">' + esc(d.strategy_display_names[s] || s) + "</option>";
    }).join("");
    var symbolSel = document.getElementById("f-symbol");
    symbolSel.innerHTML = '<option value="">All symbols</option>' + d.filters.symbol.map(function (s) { return '<option value="' + esc(s) + '">' + esc(s) + "</option>"; }).join("");
  }

  // ---- Trade Detail ----
  function findRow(ref) { return (state.data.rows || []).find(function (r) { return String(r.reference) === String(ref); }); }

  function evidenceEmptyOr(items, label) {
    if (!items || !items.length) return '<div class="evidence-empty">No ' + label + " were preserved for this trade.</div>";
    return null;
  }

  function galleryHtml(items) {
    return '<div class="gallery">' + items.map(function (it) {
      return "<figure><img loading=\"lazy\" src=\"" + esc(it.href) + "\" alt=\"" + esc(it.categories.join(", ")) + "\" data-lightbox=\"" + esc(it.href) + "\" />" +
        "<figcaption>" + esc(it.categories.join(", ")) + "</figcaption></figure>";
    }).join("") + "</div>";
  }

  function renderDetail(ref) {
    var row = findRow(ref);
    var overlay = document.getElementById("detail-overlay");
    if (!row) { overlay.classList.remove("open"); return; }
    var gallery = row.evidence_gallery || [];
    var chartItems = gallery.filter(function (g) { return g.kind === "chart_context"; });
    var providerItems = gallery.filter(function (g) { return g.kind === "provider_execution"; });
    var hero = chartItems[0];
    var isHistorical = row.status === "historical_seed";

    var planEmpty = !row.plan.entry && !row.plan.stop_loss && !row.plan.take_profit && !row.plan.thesis;
    var reviewEmpty = row.review.status === "not_observable" && !row.review.what_went_well && !row.review.owner_notes;
    var executionEmpty = !row.execution.provider && !row.execution.actual_entry && !row.execution.actual_exit;

    var html = "";
    html += '<button class="detail-close" id="detail-close-btn" aria-label="Close">Close ✕</button>';
    html += '<div class="detail-header"><h2>' + esc(row.symbol) + "</h2>" + sideBadge(row.direction) + modeBadge(row.mode) + outcomeBadge(row.outcome) + "</div>";
    html += '<div class="detail-sub">' + esc(displayStrategy(row)) + " · rule " + esc(row.rule_version) + " · " + esc(row.open_date) +
      (row.close_date ? " → " + esc(row.close_date) : "") + " · Realized R " + fmtR(row.realized_r) +
      (row.strategy_display_name ? "" : "") + "</div>";

    // Evidence hero + gallery (section 10)
    html += '<div class="detail-block"><h3>Chart & Evidence</h3>';
    if (hero) {
      html += '<div class="hero-image" data-lightbox="' + esc(hero.href) + '"><img src="' + esc(hero.href) + '" alt="Primary chart evidence" /></div>';
    } else {
      html += evidenceEmptyOr([], isHistorical ? "chart evidence" : "chart or setup evidence") || "";
    }
    if (chartItems.length > 1) {
      html += '<div class="evidence-subgroup"><h4>Setup / Chart / Review evidence</h4>' + galleryHtml(chartItems) + "</div>";
    }
    if (providerItems.length) {
      html += '<div class="evidence-subgroup"><h4>Provider / execution evidence (not chart authority)</h4>' + galleryHtml(providerItems) + "</div>";
    }
    if (isHistorical && !gallery.length) {
      html += '<p class="historical-note">Historical evidence — detailed chart evidence was not preserved for this sample.</p>';
    }
    html += "</div>";

    html += '<div class="detail-grid">';

    // Plan
    html += '<div class="detail-block"><h3>Plan</h3>';
    if (planEmpty) {
      html += '<p class="historical-note">' + (isHistorical ? "Historical evidence — detailed plan was not preserved for this sample." : "No plan detail recorded.") + "</p>";
    } else {
      html += '<dl class="kv-list">' +
        "<dt>Planned entry</dt><dd>" + fmtR(row.plan.entry) + "</dd>" +
        "<dt>Stop loss</dt><dd>" + fmtR(row.plan.stop_loss) + "</dd>" +
        "<dt>Take profit</dt><dd>" + fmtR(row.plan.take_profit) + "</dd>" +
        "<dt>Planned R:R</dt><dd>" + fmtNum(row.plan.planned_rr) + "</dd>" +
        "<dt>Context timeframe</dt><dd>" + esc(row.plan.timeframe_context) + "</dd>" +
        "<dt>Trigger timeframe</dt><dd>" + esc(row.plan.timeframe_trigger) + "</dd>" +
        "<dt>Market context</dt><dd>" + esc(row.plan.market_context) + "</dd>" +
        "<dt>Setup tags</dt><dd>" + esc((row.plan.setup_tags || []).join(", ")) + "</dd>" +
        "<dt>Confirmation tags</dt><dd>" + esc((row.plan.confirmation_tags || []).join(", ")) + "</dd>" +
        "<dt>Thesis</dt><dd>" + esc(row.plan.thesis) + "</dd>" +
        "</dl>";
    }
    html += "</div>";

    // Execution (kept visually and semantically distinct from Plan/Method)
    html += '<div class="detail-block" id="execution-block"><h3>Execution' + (row.mode === "paper" ? " (PAPER / deterministic)" : row.mode === "backtest" ? " (simulated / replay)" : "") + "</h3>";
    if (executionEmpty) {
      html += '<p class="historical-note">' + (isHistorical ? "Historical evidence — execution detail was not preserved for this sample." : "No execution detail recorded.") + "</p>";
    } else if (row.mode === "backtest") {
      html += '<dl class="kv-list">' +
        "<dt>Source method</dt><dd>" + esc(row.source_method) + "</dd>" +
        "<dt>Recording timing</dt><dd>" + esc(row.recording_timing) + "</dd>" +
        "<dt>Outcome known at recording</dt><dd>" + esc(row.outcome_known_at_recording) + "</dd>" +
        "<dt>Entry evidence quality</dt><dd>" + esc(row.evidence_quality) + "</dd>" +
        "<dt>Actual entry</dt><dd>" + fmtR(row.execution.actual_entry) + "</dd>" +
        "<dt>Actual exit</dt><dd>" + fmtR(row.execution.actual_exit) + "</dd>" +
        "</dl>";
    } else {
      html += '<dl class="kv-list">' +
        "<dt>Provider</dt><dd>" + esc(row.execution.provider) + "</dd>" +
        "<dt>Verification</dt><dd>" + esc(row.execution.entry_verification && row.execution.entry_verification.state) + "</dd>" +
        "<dt>Actual entry</dt><dd>" + fmtR(row.execution.actual_entry) + "</dd>" +
        "<dt>Actual exit</dt><dd>" + fmtR(row.execution.actual_exit) + "</dd>" +
        "<dt>Realized R</dt><dd>" + fmtR(row.realized_r) +
        (row.r_performance_eligible === false ? " (estimated; excluded from verified R statistics)" : "") + "</dd>" +
        "<dt>Provider P&amp;L</dt><dd>" + (row.execution.provider_pnl_verified ? fmtR(row.execution.provider_pnl) : "not verified") + "</dd>" +
        "</dl>";
    }
    html += "</div>";
    html += "</div>"; // detail-grid

    // Review: METHOD and EXECUTION quality kept in distinct sub-blocks (section 13)
    html += '<div class="detail-block"><h3>Review</h3>';
    if (reviewEmpty) {
      html += '<p class="historical-note">' + (isHistorical ? "Historical evidence — no post-trade review was preserved for this sample." : "No review recorded yet.") + "</p>";
    } else {
      html += '<div class="detail-grid">';
      html += '<div id="review-method"><h4>Method</h4><dl class="kv-list">' +
        "<dt>Diagnostic class</dt><dd>" + esc(row.review.diagnostic_class) + "</dd>" +
        "<dt>Thesis validity</dt><dd>" + esc(row.review.thesis_validity) + "</dd>" +
        "<dt>Rule compliance</dt><dd>" + esc(row.review.rule_compliance) + "</dd>" +
        "</dl></div>";
      html += '<div id="review-execution"><h4>Execution quality</h4><dl class="kv-list">' +
        "<dt>Entry quality</dt><dd>" + esc(row.review.entry_quality) + "</dd>" +
        "<dt>Exit quality</dt><dd>" + esc(row.review.exit_quality) + "</dd>" +
        "<dt>Execution deviation</dt><dd>" + esc(row.review.execution_deviation) + "</dd>" +
        "</dl></div>";
      html += "</div>";
      html += "<dl class=\"kv-list\"><dt>What happened</dt><dd>" + esc(row.review.what_went_well || row.review.what_went_wrong) + "</dd>" +
        "<dt>Owner notes</dt><dd>" + esc(row.review.owner_notes) + "</dd>" +
        "<dt>Evidence completeness</dt><dd>" + esc(row.review.evidence_completeness) + "</dd></dl>";
    }
    html += "</div>";

    // Advanced details / provenance (collapsed, section 15)
    html += '<details class="provenance"><summary>Advanced details / data provenance</summary><div class="kv">' +
      "<span>Trade ID</span><code>" + esc(row.advanced.trade_id) + "</code>" +
      "<span>Draft / observation ID</span><code>" + esc(row.advanced.observation_id) + "</code>" +
      "<span>Canonical episode ID</span><code>" + esc(row.advanced.canonical_episode_id) + "</code>" +
      "<span>Strategy ID</span><code>" + esc(row.strategy_id) + "</code>" +
      "<span>Rule version</span><code>" + esc(row.advanced.rule_version) + "</code>" +
      "<span>Source kind</span><code>" + esc(row.advanced.source_kind) + "</code>" +
      "<span>Raw status</span><code>" + esc(row.advanced.raw_status) + "</code>" +
      "<span>Counted</span><code>" + esc(row.advanced.counted) + "</code>" +
      "<span>Exclusion reason</span><code>" + esc(row.advanced.exclusion_reason) + "</code>" +
      "<span>Evidence quality</span><code>" + esc(row.advanced.evidence_quality) + "</code>" +
      "<span>Evidence SHA-256</span><code>" + esc((row.advanced.evidence_sha256 || []).join(", ")) + "</code>" +
      "<span>Evidence ref</span><code>" + esc(row.advanced.evidence_ref) + "</code>" +
      "</div></details>";

    document.getElementById("detail-panel").innerHTML = html;
    document.getElementById("detail-close-btn").addEventListener("click", function () { location.hash = "#/"; });
    Array.prototype.forEach.call(document.querySelectorAll("[data-lightbox]"), function (el) {
      el.addEventListener("click", function () { openLightbox(el.getAttribute("data-lightbox")); });
    });
    overlay.classList.add("open");
  }

  function openLightbox(href) {
    var lb = document.getElementById("lightbox");
    document.getElementById("lightbox-img").src = href;
    lb.classList.add("open");
  }

  function handleHash() {
    var m = /^#\/trade\/(.+)$/.exec(location.hash);
    if (m) { renderDetail(decodeURIComponent(m[1])); }
    else { document.getElementById("detail-overlay").classList.remove("open"); }
  }

  function renderAll() {
    renderModeSelector();
    renderKpis();
    renderSpark();
    renderTrades();
    handleHash();
  }

  function wireFilters() {
    var ids = ["f-from", "f-to", "f-strategy", "f-symbol", "f-status", "f-search"];
    ids.forEach(function (id) {
      document.getElementById(id).addEventListener("input", function () {
        state.filters = {
          from: document.getElementById("f-from").value,
          to: document.getElementById("f-to").value,
          strategy: document.getElementById("f-strategy").value,
          symbol: document.getElementById("f-symbol").value,
          status: document.getElementById("f-status").value,
          search: document.getElementById("f-search").value
        };
        renderTrades();
      });
    });
  }

  function shell() {
    return '' +
      '<div class="app-shell">' +
      '<header class="app-header"><h1>Trade View</h1><span class="tagline">Private journal · governed Trading Record V1 data</span></header>' +
      '<div id="mode-selector" class="segmented"></div>' +
      '<p id="combined-warning" class="combined-warning">Combined descriptive only — LIVE, PAPER, and BACKTEST are separate evidence populations.</p>' +
      '<div id="kpi-row" class="kpi-row"></div>' +
      '<div class="spark-panel"><h3>Cumulative R</h3><div id="spark"></div></div>' +
      '<div class="section-title">Trades' +
        '<span><details><summary class="filter-toggle">Filters</summary><div class="filter-pop">' +
          '<label>From<input id="f-from" type="date"></label>' +
          '<label>To<input id="f-to" type="date"></label>' +
          '<label>Strategy<select id="f-strategy"></select></label>' +
          '<label>Symbol<select id="f-symbol"></select></label>' +
          '<label>Status<select id="f-status"><option value="">All</option><option value="reviewed">Reviewed</option><option value="needs_review">Needs review</option><option value="historical">Historical</option></select></label>' +
          '<label>Search<input id="f-search" type="text" placeholder="symbol, strategy, id"></label>' +
        '</div></details></span>' +
      '</div>' +
      '<div class="table-wrap"><table><thead><tr><th>Date</th><th>Symbol</th><th>Side</th><th>Strategy</th><th>Mode</th><th>Result</th><th>R</th><th>Status</th><th>Entry / Exit</th></tr></thead><tbody id="trades-body"></tbody></table></div>' +
      '<div id="trade-cards" class="trade-cards"></div>' +
      '<div class="section-title">Strategy Health</div><div id="health" class="health-grid"></div>' +
      '<div class="section-title">Needs Review</div><div id="queue" class="queue"></div>' +
      '<details class="provenance"><summary>Data provenance (analytics / health digests)</summary><div id="provenance-body"></div></details>' +
      '</div>' +
      '<div id="detail-overlay"><div class="detail-panel" id="detail-panel"></div></div>' +
      '<div class="lightbox" id="lightbox"><img id="lightbox-img" src="" alt="Evidence enlarged" /></div>';
  }

  document.getElementById("app").innerHTML = shell();
  document.getElementById("lightbox").addEventListener("click", function () { this.classList.remove("open"); });
  wireFilters();
  window.addEventListener("hashchange", handleHash);

  fetch("trade-view-data.json").then(function (r) { return r.json(); }).then(function (d) {
    state.data = d;
    populateFilterOptions();
    renderHealth();
    renderQueue();
    renderProvenance();
    renderAll();
  });
})();
"""


# Trade View V3 presentation pass.  The V2 strings above remain in the module
# as the historical implementation reference; build_trade_view emits these
# V3 assets.  The data contract stays additive/read-only and the browser still
# consumes governed analytics, health, and evidence bindings without deriving
# authoritative metrics.
HTML_V3 = r"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>交易紀錄</title>
<link rel="stylesheet" href="style.css">
</head><body>
<div id="app" aria-label="交易紀錄"></div>
<script src="app.js"></script>
</body></html>
"""

STYLE_CSS_V3 = r"""
:root{color-scheme:dark;--bg-app:#0b0e13;--bg-sidebar:#0e1218;--surface-1:#12161c;--surface-2:#181d25;--surface-hover:#1c222b;--border-subtle:rgba(255,255,255,.07);--border-strong:rgba(255,255,255,.14);--text-primary:#f2f4f7;--text-secondary:#b3bac5;--text-muted:#8590a0;--profit:#26a69a;--profit-text:#4cc4b6;--loss:#ef5350;--loss-text:#f58583;--warning:#fbb315;--series:#338ced;--live:#6fb0f5;--backtest:#b3a5f3;--paper:#e2b45f;--focus:#92b7e8;--radius:14px;--shadow:0 18px 50px rgba(0,0,0,.45)}
*{box-sizing:border-box}
html{background:var(--bg-app)}
body{margin:0;background:var(--bg-app);color:var(--text-primary);font:15px/1.6 "Segoe UI","Microsoft JhengHei UI","Microsoft JhengHei",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
a{color:inherit;text-decoration:none}
h1,h2,h3,p{margin:0}
button,input,select,textarea{font:inherit;color:inherit}
button{cursor:pointer}
:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.num{font-variant-numeric:tabular-nums}
.muted{color:var(--text-muted)}
.profit{color:var(--profit-text)}.loss{color:var(--loss-text)}.neutral{color:var(--text-secondary)}
.app-shell{min-height:100vh;display:grid;grid-template-columns:208px minmax(0,1fr)}
.sidebar{position:sticky;top:0;height:100vh;background:var(--bg-sidebar);border-right:1px solid var(--border-subtle);padding:22px 14px 52px;display:flex;flex-direction:column;gap:6px}
.brand{display:block;padding:0 10px 18px;font-size:18px;font-weight:700;letter-spacing:.02em}
.nav-list{display:flex;flex-direction:column;gap:4px}
.nav-item{display:flex;align-items:center;gap:11px;padding:10px 12px;border-radius:10px;color:var(--text-secondary);transition:background .15s,color .15s}
.nav-item:hover{background:var(--surface-hover);color:var(--text-primary)}
.nav-item.active{background:var(--surface-2);color:var(--text-primary);font-weight:600}
.nav-icon{width:20px;height:20px;flex:none}
.nav-icon svg{width:20px;height:20px;display:block;stroke:currentColor;fill:none;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.nav-count{margin-left:auto;font-size:12px;color:var(--text-muted);font-variant-numeric:tabular-nums}
.sidebar-note{margin-top:auto;padding:0 10px;font-size:12px;color:var(--text-muted);line-height:1.5}
.main-content{min-width:0;padding:26px 34px 76px}
.content-wrap{max-width:1180px;margin:0 auto}
.page-header{display:flex;justify-content:space-between;align-items:center;gap:20px;margin-bottom:20px;flex-wrap:wrap}
.page-title{font-size:24px;font-weight:700;line-height:1.3}
.page-subtitle{color:var(--text-muted);font-size:14px}
.segmented,.mode-selector{display:inline-flex;background:var(--surface-1);border:1px solid var(--border-subtle);border-radius:10px;padding:3px;gap:2px}
.segmented button,.mode-selector button{border:0;background:transparent;color:var(--text-muted);padding:6px 14px;border-radius:8px;font-size:14px;transition:background .15s,color .15s}
.segmented button:hover,.mode-selector button:hover{color:var(--text-primary)}
.segmented button.active,.mode-selector button.active{background:var(--surface-hover);color:var(--text-primary);font-weight:600}
.card{background:var(--surface-1);border:1px solid var(--border-subtle);border-radius:var(--radius);padding:22px 24px}
.section{margin-top:18px}
.section-heading{display:flex;justify-content:space-between;align-items:baseline;gap:14px;margin-bottom:12px;flex-wrap:wrap}
.section-heading h2{font-size:17px;font-weight:650}
.section-heading p{font-size:13px;color:var(--text-muted)}
.section-link{font-size:14px;color:var(--live)}
.section-link:hover{text-decoration:underline}
.hero{padding:26px 28px 14px}
.hero-label{font-size:14px;color:var(--text-secondary)}
.hero-row{display:flex;justify-content:space-between;align-items:flex-end;gap:24px;flex-wrap:wrap}
.hero-value{font-size:64px;line-height:1.12;font-weight:700;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.hero-value .unit{font-size:20px;font-weight:500;letter-spacing:0;margin-left:8px;color:var(--text-muted)}
.hero-note{font-size:13px;color:var(--text-muted);margin-top:4px;max-width:62ch}
.hero-side{display:flex;gap:30px}
.mini-label{font-size:13px;color:var(--text-muted)}
.mini-value{font-size:20px;font-weight:650;font-variant-numeric:tabular-nums;white-space:nowrap}
.chart{position:relative;margin-top:14px}
.chart svg{display:block;width:100%;overflow:visible}
.chart text{fill:var(--text-muted);font-size:12px;font-variant-numeric:tabular-nums}
.chart .end-label{fill:var(--text-primary);font-weight:600;font-size:13px}
.chart .grid{stroke:rgba(255,255,255,.06);stroke-width:1}
.chart .zero{stroke:rgba(255,255,255,.26);stroke-width:1}
.chart .line{fill:none;stroke:var(--series);stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.chart .area{fill:var(--series);opacity:.1}
.chart .cross{stroke:rgba(255,255,255,.35);stroke-width:1;opacity:0}
.chart .dot{fill:var(--series);stroke:var(--surface-1);stroke-width:2}
.chart .bar{transition:opacity .15s}
.chart .bar-hit{fill:transparent}
.chart .bar-hit:hover+.bar,.chart .bar-hit:focus+.bar{opacity:.75}
.tip{position:absolute;pointer-events:none;z-index:4;background:#232a35;border:1px solid var(--border-strong);border-radius:10px;padding:8px 12px;font-size:13px;line-height:1.5;white-space:nowrap;opacity:0;transition:opacity .1s;box-shadow:var(--shadow)}
.tip strong{display:block;font-size:15px;font-variant-numeric:tabular-nums}
.kpis{display:grid;grid-template-columns:minmax(230px,1fr) minmax(320px,1.5fr) minmax(230px,1fr);gap:16px}
.kpi-title{font-size:14px;color:var(--text-secondary);margin-bottom:10px}
.ring-row{display:flex;align-items:center;gap:18px}
.ring{width:96px;height:96px;flex:none}
.ring circle{fill:none;stroke-width:9}
.ring .track{stroke:rgba(255,255,255,.08)}
.ring .fill{stroke:var(--series);stroke-linecap:round;transform:rotate(-90deg);transform-origin:50% 50%}
.ring .need{stroke:var(--text-primary);stroke-width:2}
.big{font-size:32px;line-height:1.2;font-weight:700;font-variant-numeric:tabular-nums;letter-spacing:-.01em}
.sub{font-size:13px;color:var(--text-muted);line-height:1.55}
.rr-bars{display:grid;gap:10px;margin-top:12px}
.rr-line{display:grid;grid-template-columns:64px 1fr 70px;align-items:center;gap:10px;font-size:13px;color:var(--text-secondary)}
.rr-track{height:12px}
.rr-fill{height:12px;border-radius:0 4px 4px 0;transform-origin:left}
.rr-fill.win{background:var(--profit)}.rr-fill.lose{background:var(--loss)}
.rr-num{text-align:right;font-variant-numeric:tabular-nums;color:var(--text-primary)}
.verdict{margin-top:12px;font-size:13px;color:var(--text-secondary);line-height:1.6}
.two-col{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(0,1fr);gap:16px;align-items:start}
.combined-warning,.notice{margin-bottom:16px;padding:12px 16px;border-radius:10px;background:rgba(251,179,21,.08);border:1px solid rgba(251,179,21,.24);color:#f4d48d;font-size:14px}
.badge{display:inline-flex;align-items:center;gap:5px;padding:1px 9px;border-radius:999px;font-size:12px;line-height:20px;border:1px solid var(--border-strong);color:var(--text-secondary);white-space:nowrap}
.badge-live{color:var(--live)}.badge-backtest{color:var(--backtest)}.badge-paper{color:var(--paper)}
.badge.reviewed{color:var(--profit-text)}.badge.pending{color:#f0c66e}.badge.problem{color:var(--loss-text)}
.dir{font-size:13px;color:var(--text-secondary)}
.toolbar{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px}
.toolbar input,.toolbar select{background:var(--surface-1);border:1px solid var(--border-subtle);border-radius:10px;padding:8px 12px;min-width:130px;max-width:230px}
.toolbar .toolbar-search{flex:1;min-width:200px;max-width:none}
.toolbar select option{background:var(--surface-2)}
.month-head{display:flex;justify-content:space-between;gap:12px;padding:18px 4px 6px;font-size:13px;color:var(--text-muted)}
.trade-cards{display:block}
.trade-list{display:block}
.trade-row-card{display:grid;grid-template-columns:minmax(150px,1.2fr) minmax(130px,1.3fr) minmax(90px,.8fr) 120px 118px 92px;align-items:center;gap:14px;padding:11px 14px;border-radius:10px;cursor:pointer;transition:background .12s}
.trade-row-card+.trade-row-card{box-shadow:0 -1px 0 var(--border-subtle)}
.trade-row-card:hover{background:var(--surface-hover)}
.trade-symbol{font-weight:650;font-size:16px;margin-right:8px}
.trade-card-date,.trade-card-meta{font-size:13px;color:var(--text-muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.rbar{position:relative;height:10px}
.rbar:before{content:"";position:absolute;left:50%;top:-3px;bottom:-3px;width:1px;background:rgba(255,255,255,.22)}
.rbar i{position:absolute;top:0;height:10px;display:block}
.rbar i.w{left:50%;background:var(--profit);border-radius:0 4px 4px 0}
.rbar i.l{right:50%;background:var(--loss);border-radius:4px 0 0 4px}
.trade-r{font-weight:650;font-variant-numeric:tabular-nums;text-align:right;font-size:16px}
.trade-money{text-align:right;font-variant-numeric:tabular-nums;font-size:14px}
.compact .trade-row-card{grid-template-columns:minmax(120px,1fr) 110px 100px}
.compact .trade-row-card .hide-compact{display:none}
.trade-row-card .stack{min-width:0}
.trade-row-card .right{text-align:right}
.table-wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:14px}
th{font-weight:500;color:var(--text-muted);text-align:left;padding:8px 12px;border-bottom:1px solid var(--border-strong);white-space:nowrap}
td{padding:10px 12px;border-bottom:1px solid var(--border-subtle)}
th.r,td.r{text-align:right;font-variant-numeric:tabular-nums}
details.data-table{margin-top:10px;font-size:13px}
details>summary{cursor:pointer;color:var(--text-muted);font-size:13px}
details>summary:hover{color:var(--text-primary)}
.empty-state,.evidence-empty{padding:22px;text-align:center;color:var(--text-muted);font-size:14px}
.empty-state strong{display:block;color:var(--text-secondary);font-weight:600}
.attention-item{display:flex;justify-content:space-between;gap:14px;align-items:center;padding:11px 14px;border-radius:10px}
.attention-item+.attention-item{box-shadow:0 -1px 0 var(--border-subtle)}
.attention-symbol{font-weight:650;margin-right:8px}
.attention-sub,.attention-reason,.attention-foot{font-size:13px;color:var(--text-muted)}
.review-card{padding:16px 18px;border-radius:12px;background:var(--surface-1);border:1px solid var(--border-subtle);cursor:pointer;transition:border-color .15s,transform .15s}
.review-card:hover{border-color:var(--border-strong);transform:translateY(-1px)}
.review-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:12px}
.review-head{display:flex;justify-content:space-between;align-items:baseline;gap:10px}
.review-excerpt{margin-top:8px;font-size:14px;color:var(--text-secondary);display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.review-tags{display:flex;gap:6px;flex-wrap:wrap;margin-top:10px}
.btn{border:1px solid var(--border-strong);background:var(--surface-2);border-radius:10px;padding:8px 16px;font-size:14px;transition:background .15s}
.btn:hover{background:var(--surface-hover)}
.btn.primary{background:#2370c4;border-color:#2370c4;color:#fff;font-weight:600}
.btn.primary:hover{background:#2b7dd8}
.btn:disabled{opacity:.45;cursor:default}
.back-row{display:flex;justify-content:space-between;gap:12px;margin-bottom:14px;font-size:14px;color:var(--text-secondary)}
.back-row a:hover{color:var(--text-primary)}
.back-row span{display:flex;gap:18px}
.detail-head{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:4px}
.detail-head h1{font-size:28px;font-weight:700;line-height:1.3}
.detail-hero{display:grid;grid-template-columns:minmax(0,1fr) minmax(320px,1fr);gap:16px;align-items:stretch}
.detail-r{font-size:58px;line-height:1.12;font-weight:700;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.detail-money{font-size:28px;font-weight:650;line-height:1.35;font-variant-numeric:tabular-nums}
.detail-money .unit{font-size:14px;font-weight:500;margin-left:6px;color:var(--text-muted)}
.facts .long{grid-column:1/-1;max-width:80ch}
.money-lines{margin-top:18px;display:grid;gap:7px;font-size:14px}
.money-lines div{display:flex;justify-content:space-between;color:var(--text-secondary)}
.money-lines .total{border-top:1px solid var(--border-strong);padding-top:9px;color:var(--text-primary);font-weight:650;font-size:16px}
.ladder text{font-size:13px}
.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:14px 22px}
.facts dt{font-size:13px;color:var(--text-muted)}
.facts dd{margin:0;overflow-wrap:anywhere}
.shots{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px}
.shots figure{margin:0;cursor:zoom-in}
.shots img{width:100%;height:270px;object-fit:cover;object-position:right center;border-radius:10px;display:block;border:1px solid var(--border-subtle);background:var(--surface-2)}
.shots.single img{height:auto;max-height:520px;object-fit:contain}
.shots figcaption{font-size:13px;color:var(--text-muted);margin-top:6px}
.story{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.story-item{padding:16px 18px;border-radius:12px;background:var(--surface-2)}
.story-item.wide{grid-column:1/-1}
.story-item h3{font-size:14px;font-weight:650;margin-bottom:6px}
.story-text{font-size:15px;line-height:1.75;color:var(--text-secondary);white-space:pre-wrap;overflow-wrap:anywhere}
.story-text.clamped{display:-webkit-box;-webkit-line-clamp:6;-webkit-box-orient:vertical;overflow:hidden}
.more{border:0;background:none;padding:6px 0 0;color:var(--live);font-size:13px}
.provenance{margin-top:18px}
.provenance pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;color:var(--text-muted)}
.strategy-row{display:grid;grid-template-columns:minmax(150px,1.4fr) 60px 74px 80px minmax(120px,1fr) 90px;gap:14px;align-items:center;padding:11px 4px;font-size:14px;border-bottom:1px solid var(--border-subtle)}
.strategy-row.head{color:var(--text-muted);font-size:13px}
.strategy-row .r{text-align:right;font-variant-numeric:tabular-nums}
.lightbox{position:fixed;inset:0;background:rgba(5,7,10,.94);display:none;align-items:center;justify-content:center;z-index:50;cursor:zoom-out;padding:24px}
.lightbox.open{display:flex}
.lightbox img{max-width:100%;max-height:100%}
.form-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px 16px}
.field:has(>.drop){grid-column:span 2}
@media(max-width:760px){.field:has(>.drop){grid-column:auto}}
.field{display:flex;flex-direction:column;gap:5px;min-width:0}
.field.wide{grid-column:1/-1}
.field label,.field .label{font-size:13px;color:var(--text-secondary)}
.field input,.field select,.field textarea{background:var(--surface-2);border:1px solid var(--border-strong);border-radius:10px;padding:9px 12px;width:100%}
.field textarea{min-height:84px;resize:vertical}
.field .hint{font-size:12px;color:var(--text-muted)}
.form-actions{display:flex;gap:12px;align-items:center;margin-top:18px;flex-wrap:wrap}
.form-error{color:var(--loss-text);font-size:14px;white-space:pre-wrap;overflow-wrap:anywhere}
.steps{list-style:none;margin:0;padding:0;display:grid;gap:9px}
.steps li{color:var(--text-muted)}
.steps li.now{color:var(--text-primary);font-weight:600}
.steps li.done{color:var(--profit-text)}
.drop{border:1px dashed var(--border-strong);border-radius:12px;padding:16px;text-align:center;color:var(--text-muted);font-size:14px;cursor:pointer;background:var(--surface-2);min-height:120px;display:flex;align-items:center;justify-content:center}
.drop-list{display:flex;flex-wrap:wrap;gap:12px;justify-content:center}.drop-list figure{margin:0;display:grid;gap:6px;justify-items:center}
.drop-remove{border:0;background:transparent;color:var(--text-secondary);font-size:13px;padding:4px 10px;border-radius:8px}.drop-remove:hover{background:var(--surface-hover)}
.field .check{display:flex;gap:8px;align-items:center;min-height:42px;color:var(--text-primary);font-size:14px}.field .check input{width:auto}
.drop.over{border-color:var(--series);color:var(--text-primary)}
.drop img{max-width:100%;max-height:190px;border-radius:8px;display:block}
@keyframes rise{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
@keyframes growx{from{transform:scaleX(0)}to{transform:scaleX(1)}}
@keyframes growy{from{transform:scaleY(0)}to{transform:scaleY(1)}}
.enter .card,.enter .review-card{animation:rise .4s ease-out both}
.enter .section:nth-of-type(2) .card{animation-delay:.06s}.enter .section:nth-of-type(3) .card{animation-delay:.12s}
.enter .rr-fill{animation:growx .8s cubic-bezier(.2,.7,.2,1) both}
.enter .bar{animation:growy .7s cubic-bezier(.2,.7,.2,1) both}
@media(max-width:1000px){.kpis{grid-template-columns:1fr 1fr}.kpis .rr-card{grid-column:1/-1;order:-1}.two-col,.detail-hero{grid-template-columns:minmax(0,1fr)}.trade-row-card{grid-template-columns:minmax(130px,1.2fr) minmax(90px,1fr) 100px 110px 80px}.trade-row-card .col-status{display:none}}
@media(max-width:760px){.app-shell{display:block}.sidebar{position:static;height:auto;padding:12px;border-right:0;border-bottom:1px solid var(--border-subtle)}.brand{padding-bottom:8px}.nav-list{flex-direction:row;overflow-x:auto}.nav-count,.sidebar-note{display:none}.nav-item{white-space:nowrap}.main-content{padding:18px 14px 70px}.hero-value{font-size:44px}.kpis,.story{grid-template-columns:minmax(0,1fr)}.table-wrap{display:none}.trade-cards{display:block}.trade-row-card,.compact .trade-row-card{grid-template-columns:minmax(0,1fr) 90px 76px}.trade-row-card .hide-compact{display:none}.strategy-row{grid-template-columns:minmax(0,1fr) 44px 60px 74px}.strategy-row .opt{display:none}}
@media(prefers-reduced-motion:reduce){*,*:before,*:after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
"""

APP_JS_V3 = r"""
(function () {
  "use strict";
  // Extensions add a view that the static read-only page does not have. The desktop app uses
  // this for trade registration; this file itself never writes anything.
  var extensions = {};
  var state = { data: null, mode: "live", cohort: "with_money", view: "home", filters: { search: "", strategy: "", symbol: "", status: "" }, display: "rows", reviewTab: "done", reviewFilter: "" };

  function esc(v) { if (v === null || v === undefined || v === "") return "—"; return String(v).replace(/[&<>\"']/g, function (c) { return { "&":"&amp;", "<":"&lt;", ">":"&gt;", "\"":"&quot;", "'":"&#39;" }[c]; }); }
  function missing(v) { return v === null || v === undefined || v === "" || isNaN(Number(v)); }
  function signed(n, digits) { var text = Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits }); return (n > 0 ? "+" : n < 0 ? "−" : "") + text; }
  function fmtR(v) { return missing(v) ? "—" : signed(Number(v), 2) + "R"; }
  function fmtMoney(v) { return missing(v) ? "—" : signed(Number(v), 2); }
  function fmtPct(v) { return missing(v) ? "—" : (Number(v) * 100).toFixed(1) + "%"; }
  function fmtNum(v) { return missing(v) ? "—" : Number(v).toFixed(2); }
  function fmtPrice(v) { return missing(v) ? "—" : String(Number(Number(v).toPrecision(8))); }
  function fmtDate(v) { if (!v) return "—"; return String(v).slice(0, 10); }
  function fmtDateTime(v) { if (!v) return "—"; return String(v).replace("T", " ").replace("Z", "").slice(0, 16); }
  function strategyName(row) { var name = row.strategy_display_name || row.strategy_id; return { "No matching strategy": "沒有對應策略", "Strategy unresolved": "策略未判定" }[name] || name || "未分類策略"; }
  function modeName(mode) { return mode === "live" ? "實盤" : mode === "paper" ? "模擬" : mode === "backtest" ? "回測" : "全部"; }
  function modeClass(mode) { return mode === "live" ? "live" : mode === "paper" ? "paper" : mode === "backtest" ? "backtest" : ""; }
  function resultClass(v) { return missing(v) ? "neutral" : Number(v) > 0 ? "profit" : Number(v) < 0 ? "loss" : "neutral"; }
  function meaningful(v) { return v !== null && v !== undefined && v !== "" && v !== "unknown" && v !== "not_observable" && v !== "None"; }
  var ACTIVE_LIFECYCLE_STATES = ["PRE_TRADE_DRAFT", "ENTRY_PENDING_VERIFICATION", "OPEN", "PARTIALLY_CLOSED"];
  var REVIEWABLE_LIFECYCLE_STATES = ["CLOSED", "REVIEW_PENDING"];
  function lifecycleState(row) { return row.lifecycle_state || (row.status && (ACTIVE_LIFECYCLE_STATES.indexOf(row.status) >= 0 || REVIEWABLE_LIFECYCLE_STATES.indexOf(row.status) >= 0 || row.status === "REVIEWED") ? row.status : null); }
  function isActiveLifecycle(row) { return ACTIVE_LIFECYCLE_STATES.indexOf(lifecycleState(row)) >= 0; }
  function isHistoricalSeed(row) { return row.status === "historical_seed"; }
  function isHistoricalLink(row) { return row.status === "linked_to_historical_seed"; }
  function isInactiveStrategy(row) { return row.exclusion_reason === "inactive_strategy"; }
  function hasIncompleteEvidence(row) { return row.evidence_quality === "owner_declared_unverified" || row.evidence_completeness === "incomplete" || row.evidence_completeness === "insufficient"; }
  function requiresReview(row) { var state = lifecycleState(row); return !isHistoricalLink(row) && !isInactiveStrategy(row) && REVIEWABLE_LIFECYCLE_STATES.indexOf(state) >= 0 && row.review_status !== "reviewed"; }
  function isReviewed(row) { return row.review_status === "reviewed" || lifecycleState(row) === "REVIEWED"; }
  function lifecycleLabel(row) { var state = lifecycleState(row); return { PRE_TRADE_DRAFT: "持倉中", ENTRY_PENDING_VERIFICATION: "等待進場確認", OPEN: "持倉中", PARTIALLY_CLOSED: "部分平倉", CLOSED: "已平倉", REVIEW_PENDING: "待復盤", REVIEWED: "已復盤" }[state] || "狀態不明"; }
  function statusClass(row) { if (isHistoricalSeed(row) || isHistoricalLink(row)) return "historical"; if (isInactiveStrategy(row)) return "excluded"; if (isReviewed(row)) return "reviewed"; if (requiresReview(row)) return "pending"; if (hasIncompleteEvidence(row)) return "problem"; return "pending"; }
  function statusLabel(row) { if (isHistoricalSeed(row)) return "早期紀錄"; if (isHistoricalLink(row)) return "早期紀錄（連結）"; if (isInactiveStrategy(row)) return "不列入 · 停用策略"; if (isReviewed(row)) return "已復盤"; if (requiresReview(row)) return "待復盤"; if (hasIncompleteEvidence(row)) return "證據不完整"; return lifecycleLabel(row); }
  function directionLabel(row) { var d = String(row.direction || "").toLowerCase(); return d === "long" ? "做多" : d === "short" ? "做空" : "方向不明"; }
  function rowDate(row) { return row.close_date || row.open_date || ""; }
  function sortRecent(a, b) { return String(rowDate(b)).localeCompare(String(rowDate(a))); }
  function rowMoney(row) { return row.provider_pnl_verified !== true ? null : row.provider_net_pnl_complete === true ? row.provider_net_pnl : row.provider_pnl; }
  function rowUnit(row) { return row.execution && row.execution.provider === "vest" ? "USD" : "USDT"; }
  function tradeNo(row) { return (row.advanced && row.advanced.trade_no) || row.reference; }
  function modeBadge(row) { return '<span class="badge badge-' + modeClass(row.mode) + '">' + modeName(row.mode) + '</span>'; }
  function statusBadge(row) { return '<span class="badge badge-status ' + statusClass(row) + '">' + statusLabel(row) + '</span>'; }
  function tradeDateLabel(row) { var label = fmtDateTime(row.open_date); if (row.close_date) return label + " → " + fmtDateTime(row.close_date); return isActiveLifecycle(row) ? label + " · 持倉中" : label; }
  function rBar(v) { if (missing(v)) return '<div class="rbar"></div>'; var width = Math.min(50, Math.abs(Number(v)) / 5 * 50); return '<div class="rbar" aria-hidden="true"><i class="' + (Number(v) >= 0 ? "w" : "l") + '" style="width:' + Math.max(1, width).toFixed(1) + '%"></i></div>'; }
  function tradeRowCard(row) {
    var money = rowMoney(row);
    return '<article class="trade-row-card" data-testid="trade-row" data-ref="' + esc(row.reference) + '" tabindex="0" role="link" aria-label="打開 ' + esc(row.symbol) + ' 這筆交易">' +
      '<div class="stack"><span class="trade-symbol">' + esc(row.symbol) + '</span><span class="dir">' + directionLabel(row) + '</span><div class="trade-card-date">' + esc(fmtDateTime(rowDate(row))) + '</div></div>' +
      '<div class="stack hide-compact"><div class="trade-card-meta">' + esc(strategyName(row)) + '</div>' + (state.mode === "all" ? modeBadge(row) : "") + '</div>' +
      '<div class="hide-compact">' + rBar(row.realized_r) + '</div>' +
      '<div class="trade-money ' + resultClass(money) + '">' + (money === null ? '<span class="muted">無金額</span>' : esc(fmtMoney(money))) + '</div>' +
      '<div class="trade-r ' + resultClass(row.realized_r) + '">' + esc(fmtR(row.realized_r)) + '</div>' +
      '<div class="right hide-compact col-status">' + statusBadge(row) + '</div></article>';
  }
  function tradeTableRow(row) { return '<tr class="trade-row" data-testid="trade-row" data-ref="' + esc(row.reference) + '" tabindex="0"><td>' + esc(fmtDate(rowDate(row))) + '</td><td><strong>' + esc(row.symbol) + '</strong> ' + directionLabel(row) + '</td><td>' + esc(strategyName(row)) + '</td><td>' + modeName(row.mode) + '</td><td class="r">' + esc(fmtPrice(row.entry)) + '</td><td class="r">' + esc(fmtPrice(row.exit)) + '</td><td class="r">' + esc(fmtNum(row.planned_rr)) + '</td><td class="r ' + resultClass(row.realized_r) + '">' + esc(fmtR(row.realized_r)) + '</td><td class="r ' + resultClass(rowMoney(row)) + '">' + esc(fmtMoney(rowMoney(row))) + '</td><td>' + statusLabel(row) + '</td></tr>'; }
  function tradeCardsHtml(rows) { /* narrow layout keeps each data-testid="trade-row" target clickable */
    var month = "", html = "";
    rows.forEach(function (row) { var key = String(rowDate(row)).slice(0, 7); if (key !== month) { month = key; html += '<div class="month-head"><span>' + esc(key.replace("-", " 年 ") + (key ? " 月" : "")) + '</span></div>'; } html += tradeRowCard(row); });
    return html;
  }
  function renderTrades() { return visibleRows(); }

  function summary() { return (state.data.summary_by_mode && state.data.summary_by_mode[state.mode]) || {}; }
  function strategySummary() { return (state.data.strategy_summary_by_mode && state.data.strategy_summary_by_mode[state.mode]) || {}; }
  function money() { return (state.data.money_by_mode && state.data.money_by_mode[state.mode]) || null; }
  function reviewedSummary() { return (state.data.reviewed_summary_by_mode && state.data.reviewed_summary_by_mode[state.mode]) || {}; }
  function allRows() { return state.data.rows || []; }
  function modeRows() { return allRows().filter(function (r) { return state.mode === "all" || r.mode === state.mode; }); }
  function visibleRows() {
    var f = state.filters;
    return modeRows().filter(function (r) {
      if (f.strategy && r.strategy_id !== f.strategy) return false;
      if (f.symbol && r.symbol !== f.symbol) return false;
      if (f.status === "win" && r.outcome !== "win") return false;
      if (f.status === "loss" && r.outcome !== "loss") return false;
      if (f.status === "reviewed" && r.review_status !== "reviewed") return false;
      if (f.status === "needs_review" && !requiresReview(r) && !hasIncompleteEvidence(r)) return false;
      if (f.search) { var hay = [r.symbol, strategyName(r), r.reference, r.advanced && r.advanced.trade_no, r.review && r.review.owner_notes].join(" ").toLowerCase(); if (hay.indexOf(f.search.toLowerCase()) === -1) return false; }
      return true;
    });
  }
  function attentionItems() { var refs = {}; allRows().forEach(function (r) { refs[String(r.reference)] = r; }); return (state.data.review_queue || []).map(function (q) { return { queue: q, row: refs[String(q.reference)] }; }).filter(function (item) { return state.mode === "all" || (item.row && item.row.mode === state.mode); }).sort(function (a, b) { return sortRecent(a.row || {}, b.row || {}); }); }
  function reasonLabel(reason) { return { strategy_no_match: "沒有對應策略，還沒復盤", strategy_unresolved: "策略還沒判定，也還沒復盤", "canonical record needs review": "還沒復盤", "closed operational trade has no completed review": "還沒復盤", inactive_strategy: "策略已停用" }[reason] || reason || "還沒復盤"; }

  /* ---- shell ---- */
  var ICONS = {
    home: '<path d="M3 17l5-6 4 3 7-9"/><path d="M14 5h5v5"/>',
    journal: '<path d="M4 6h16M4 12h16M4 18h10"/>',
    review: '<path d="M4 12a8 8 0 1 0 2.5-5.8"/><path d="M4 4v4h4M12 8v4l3 2"/>',
    insights: '<path d="M5 20V11M12 20V4M19 20v-6"/>',
    register: '<path d="M12 5v14M5 12h14"/>'
  };
  function navLink(view, label, count) { return '<a class="nav-item" href="#/' + view + '" data-view="' + view + '"><span class="nav-icon" aria-hidden="true"><svg viewBox="0 0 24 24">' + (ICONS[view] || ICONS.register) + '</svg></span><span>' + label + '</span>' + (count ? '<span class="nav-count">' + count + '</span>' : '') + '</a>'; }
  function navHtml() { var links = navLink("home", "總覽") + navLink("journal", "交易紀錄") + navLink("review", "復盤", attentionItems().length) + navLink("insights", "策略表現"); Object.keys(extensions).forEach(function (key) { links += navLink(key, extensions[key].label); }); return links; }
  function shell() { return '<div class="app-shell"><aside class="sidebar"><a class="brand" href="#/home">交易紀錄</a><nav class="nav-list" aria-label="主選單"></nav><div class="sidebar-note">資料更新<br>' + esc(fmtDateTime(state.data.generated_at)) + ' UTC</div></aside><main id="page-root" class="main-content"></main></div><div id="lightbox" class="lightbox" role="dialog" aria-label="放大圖片"><img id="lightbox-img" alt="放大的圖片"></div>'; }
  function modeSelectorHtml() { return '<div id="mode-selector" class="mode-selector" role="group" aria-label="資料種類">' + [["live", "實盤"], ["backtest", "回測"], ["paper", "模擬"], ["all", "全部"]].map(function (m) { return '<button type="button" data-mode="' + m[0] + '" aria-pressed="' + (state.mode === m[0]) + '" class="' + (state.mode === m[0] ? "active" : "") + '">' + m[1] + '</button>'; }).join("") + '</div>'; }
  function headerHtml(title, subtitle) { return '<header class="page-header"><div><h1 class="page-title">' + title + '</h1>' + (subtitle ? '<p class="page-subtitle">' + subtitle + '</p>' : '') + '</div>' + modeSelectorHtml() + '</header>' + (state.mode === "all" ? '<div class="combined-warning">這裡把實盤、回測和模擬混在一起看，三者可信度不同，數字只能參考，不能當成實際戰績。</div>' : ''); }
  function each(selector, fn, root) { Array.prototype.forEach.call((root || document).querySelectorAll(selector), fn); }
  function setPage(html) { var root = document.getElementById("page-root"); root.innerHTML = '<div class="content-wrap enter">' + html + '</div>'; wireCommon(root); animateNumbers(root); }
  function onActivate(el, fn) { el.addEventListener("click", fn); el.addEventListener("keydown", function (event) { if (event.target === el && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); fn(); } }); }
  function wireCommon(root) {
    each("#mode-selector button", function (btn) { btn.addEventListener("click", function () { state.mode = btn.getAttribute("data-mode"); renderAll(); }); }, root);
    each('[data-testid="trade-row"],[data-testid="attention-item"],.review-card', function (el) { onActivate(el, function () { location.hash = "#/trade/" + encodeURIComponent(el.getAttribute("data-ref")); }); }, root);
    each("[data-lightbox]", function (el) { onActivate(el, function () { document.getElementById("lightbox-img").src = el.getAttribute("data-lightbox"); document.getElementById("lightbox").classList.add("open"); }); }, root);
    each("[data-copy]", function (btn) { btn.addEventListener("click", function (event) { event.stopPropagation(); copyText(btn.getAttribute("data-copy")).then(function (ok) { var old = btn.textContent; btn.textContent = ok ? "已複製，貼給 Agent 即可" : "無法複製，請手動選取"; setTimeout(function () { btn.textContent = old; }, 2200); }); }); }, root);
  }
  function copyText(text) { if (navigator.clipboard && navigator.clipboard.writeText) return navigator.clipboard.writeText(text).then(function () { return true; }, function () { return legacyCopy(text); }); return Promise.resolve(legacyCopy(text)); }
  function legacyCopy(text) { var area = document.createElement("textarea"); area.value = text; document.body.appendChild(area); area.select(); var ok = false; try { ok = document.execCommand("copy"); } catch (e) { ok = false; } area.remove(); return ok; }
  function reviewRequest(row) { return "請幫我復盤 " + tradeNo(row) + "（" + (row.symbol || "") + " " + directionLabel(row) + "，" + fmtDate(rowDate(row)) + "）"; }

  /* ---- motion ---- */
  function calm() { return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches; }
  // The final text is already in the page; the count-up only replays it, so a paused tab never shows a wrong number.
  function animateNumbers(root) {
    if (calm()) return;
    each("[data-count]", function (el) {
      var target = Number(el.getAttribute("data-count")), kind = el.getAttribute("data-kind"), final = el.textContent, start = null, duration = 1100;
      var format = kind === "r" ? fmtR : kind === "pct" ? fmtPct : kind === "num" ? fmtNum : fmtMoney;
      function step(now) { if (!el.isConnected) return; if (start === null) start = now; var t = Math.min(1, (now - start) / duration), eased = 1 - Math.pow(1 - t, 4); el.textContent = t < 1 ? format(target * eased) : final; if (t < 1) requestAnimationFrame(step); }
      requestAnimationFrame(step);
    }, root);
  }
  function counter(v, kind) { var text = kind === "r" ? fmtR(v) : kind === "pct" ? fmtPct(v) : kind === "num" ? fmtNum(v) : fmtMoney(v); return missing(v) ? '<span>—</span>' : '<span data-count="' + Number(v) + '" data-kind="' + kind + '">' + text + '</span>'; }

  /* ---- charts: one series, one axis, hover on every chart ---- */
  function niceTicks(min, max, count) { var span = max - min || 1, raw = span / count, mag = Math.pow(10, Math.floor(Math.log(raw) / Math.LN10)), step = [1, 2, 2.5, 5, 10].map(function (m) { return m * mag; }).filter(function (s) { return s >= raw; })[0], ticks = []; for (var t = Math.ceil(min / step) * step; t <= max + step * 1e-6; t += step) ticks.push(Math.abs(t) < step * 1e-6 ? 0 : t); return ticks; }
  function tickText(v) { return (v < 0 ? "−" : "") + Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 1 }); }
  function showTip(host, tip, x, y, html) { tip.innerHTML = html; tip.style.opacity = 1; var w = tip.offsetWidth, left = x + 14; if (left + w > host.clientWidth) left = x - w - 14; tip.style.left = Math.max(0, left) + "px"; tip.style.top = Math.max(0, y - tip.offsetHeight - 10) + "px"; }
  function lineChart(host, series, options) {
    if (!series.length) { host.innerHTML = '<div class="empty-state">這個分類還沒有資料可以畫線。</div>'; return; }
    var w = Math.max(300, host.clientWidth), h = options.height || 270, left = 58, right = 82, top = 16, bottom = 28;
    var times = series.map(function (p) { return Date.parse(p.date); }), values = series.map(function (p) { return p.value; });
    var t0 = Math.min.apply(Math, times), t1 = Math.max.apply(Math, times), ticks = niceTicks(Math.min(0, Math.min.apply(Math, values)), Math.max(0, Math.max.apply(Math, values)), 4);
    var lo = Math.min(0, ticks[0], Math.min.apply(Math, values)), hi = Math.max(0, ticks[ticks.length - 1], Math.max.apply(Math, values));
    function X(t) { return left + (t1 === t0 ? .5 : (t - t0) / (t1 - t0)) * (w - left - right); }
    function Y(v) { return top + (hi - v) / (hi - lo || 1) * (h - top - bottom); }
    var path = "M" + X(times[0]).toFixed(1) + "," + Y(0).toFixed(1); series.forEach(function (p, i) { path += "L" + X(times[i]).toFixed(1) + "," + Y(p.value).toFixed(1); });
    var last = series.length - 1, ex = X(times[last]), ey = Y(values[last]), svg = '<svg height="' + h + '" viewBox="0 0 ' + w + ' ' + h + '" role="img" aria-label="' + esc(options.label) + '">';
    ticks.forEach(function (t) { svg += '<line class="' + (t === 0 ? "zero" : "grid") + '" x1="' + left + '" x2="' + (w - right) + '" y1="' + Y(t).toFixed(1) + '" y2="' + Y(t).toFixed(1) + '"/><text x="' + (left - 10) + '" y="' + (Y(t) + 4).toFixed(1) + '" text-anchor="end">' + tickText(t) + '</text>'; });
    [0, .5, 1].forEach(function (f) { var t = t0 + (t1 - t0) * f; if (f && t1 === t0) return; svg += '<text x="' + X(t).toFixed(1) + '" y="' + (h - 6) + '" text-anchor="' + (f === 0 ? "start" : f === 1 ? "end" : "middle") + '">' + new Date(t).toISOString().slice(0, 7) + '</text>'; });
    svg += '<path class="area" d="' + path + 'L' + ex.toFixed(1) + ',' + Y(0).toFixed(1) + 'Z"/><path class="line" pathLength="1" d="' + path + '"/><line class="cross" y1="' + top + '" y2="' + (h - bottom) + '"/><circle class="dot end" r="5" cx="' + ex.toFixed(1) + '" cy="' + ey.toFixed(1) + '"/><text class="end-label" x="' + (ex + 11).toFixed(1) + '" y="' + (ey + 4).toFixed(1) + '">' + options.format(values[last]) + '</text><circle class="dot hover" r="5" opacity="0"/></svg><div class="tip"></div>';
    host.innerHTML = svg;
    var line = host.querySelector(".line"), area = host.querySelector(".area"), dot = host.querySelector(".dot.end"), label = host.querySelector(".end-label");
    if (options.animate && !calm() && line.animate) {
      line.setAttribute("stroke-dasharray", "1"); line.animate([{ strokeDashoffset: 1 }, { strokeDashoffset: 0 }], { duration: 1300, easing: "cubic-bezier(.4,0,.2,1)" }).onfinish = function () { line.removeAttribute("stroke-dasharray"); };
      area.animate([{ opacity: 0 }, { opacity: 0, offset: .5 }, { opacity: .1 }], { duration: 1600 });
      [dot, label].forEach(function (el) { el.animate([{ opacity: 0 }, { opacity: 0, offset: .8 }, { opacity: 1 }], { duration: 1500 }); });
    }
    var tip = host.querySelector(".tip"), cross = host.querySelector(".cross"), hover = host.querySelector(".dot.hover"), current = -1;
    host.onmousemove = function (event) {
      var mx = event.clientX - host.getBoundingClientRect().left, best = 0, distance = Infinity;
      times.forEach(function (t, i) { var d = Math.abs(X(t) - mx); if (d <= distance) { distance = d; best = i; } });
      current = best; var x = X(times[best]), y = Y(values[best]);
      cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.style.opacity = 1; hover.setAttribute("cx", x); hover.setAttribute("cy", y); hover.setAttribute("opacity", 1);
      showTip(host, tip, x, y, options.tip(series[best]));
    };
    host.onmouseleave = function () { tip.style.opacity = 0; cross.style.opacity = 0; hover.setAttribute("opacity", 0); current = -1; };
    host.onclick = function () { if (current >= 0 && series[current].reference) location.hash = "#/trade/" + encodeURIComponent(series[current].reference); };
  }
  function barChart(host, bars, options) {
    if (!bars.length) { host.innerHTML = '<div class="empty-state">還沒有每月資料。</div>'; return; }
    var w = Math.max(280, host.clientWidth), h = 230, left = 48, right = 6, top = 20, bottom = 26, known = bars.map(function (b) { return b.value || 0; });
    var ticks = niceTicks(Math.min(0, Math.min.apply(Math, known)), Math.max(0, Math.max.apply(Math, known)), 3), lo = Math.min(ticks[0], Math.min.apply(Math, known), 0), hi = Math.max(ticks[ticks.length - 1], Math.max.apply(Math, known), 0);
    function Y(v) { return top + (hi - v) / (hi - lo || 1) * (h - top - bottom); }
    var slot = (w - left - right) / bars.length, bw = Math.min(24, slot - 4), svg = '<svg height="' + h + '" viewBox="0 0 ' + w + ' ' + h + '" role="img" aria-label="' + esc(options.label) + '">';
    ticks.forEach(function (t) { svg += '<line class="' + (t === 0 ? "zero" : "grid") + '" x1="' + left + '" x2="' + (w - right) + '" y1="' + Y(t).toFixed(1) + '" y2="' + Y(t).toFixed(1) + '"/><text x="' + (left - 8) + '" y="' + (Y(t) + 4).toFixed(1) + '" text-anchor="end">' + tickText(t) + '</text>'; });
    bars.forEach(function (b, i) {
      var x = left + slot * i + (slot - bw) / 2, v = b.value || 0, y0 = Y(0), y1 = Y(v), r = Math.min(4, Math.abs(y1 - y0)), up = v >= 0, s = up ? 1 : -1;
      svg += '<rect class="bar-hit" data-i="' + i + '" tabindex="0" x="' + (left + slot * i) + '" y="' + top + '" width="' + slot + '" height="' + (h - top - bottom) + '"/>';
      svg += '<path class="bar" fill="var(--' + (up ? "profit" : "loss") + ')" style="pointer-events:none;transform-origin:0 ' + y0.toFixed(1) + 'px;animation-delay:' + (i * 35) + 'ms" d="M' + x + ',' + y0 + 'V' + (y1 + s * r) + 'Q' + x + ',' + y1 + ' ' + (x + r) + ',' + y1 + 'H' + (x + bw - r) + 'Q' + (x + bw) + ',' + y1 + ' ' + (x + bw) + ',' + (y1 + s * r) + 'V' + y0 + 'Z"/>';
      if (bars.length < 9 || i % 3 === 0) svg += '<text x="' + (left + slot * i + slot / 2) + '" y="' + (h - 6) + '" text-anchor="middle">' + b.month.slice(2).replace("-", "/") + '</text>';
    });
    host.innerHTML = svg + '</svg><div class="tip"></div>';
    var tip = host.querySelector(".tip");
    each(".bar-hit", function (el) { var i = Number(el.getAttribute("data-i")); function on() { showTip(host, tip, left + slot * (i + .5), Y(Math.max(0, bars[i].value || 0)), options.tip(bars[i])); } function off() { tip.style.opacity = 0; } el.addEventListener("mouseenter", on); el.addEventListener("focus", on); el.addEventListener("mouseleave", off); el.addEventListener("blur", off); }, host);
  }
  function ringHtml(rate, need) { var r = 42, c = 2 * Math.PI * r, v = missing(rate) ? 0 : Number(rate), mark = ""; if (!missing(need)) { var a = Number(need) * 2 * Math.PI - Math.PI / 2; mark = '<line class="need" x1="' + (48 + 35 * Math.cos(a)).toFixed(1) + '" y1="' + (48 + 35 * Math.sin(a)).toFixed(1) + '" x2="' + (48 + 47.5 * Math.cos(a)).toFixed(1) + '" y2="' + (48 + 47.5 * Math.sin(a)).toFixed(1) + '"/>'; } return '<svg class="ring" viewBox="0 0 96 96" aria-hidden="true"><circle class="track" cx="48" cy="48" r="' + r + '"/>' + (v ? '<circle class="fill" cx="48" cy="48" r="' + r + '" stroke-dasharray="' + (v * c).toFixed(1) + ' ' + c.toFixed(1) + '"/>' : '') + mark + '</svg>'; }
  function animateRings(root) { if (calm()) return; each(".ring .fill", function (el) { if (el.animate) el.animate([{ strokeDasharray: "0 264" }, { strokeDasharray: el.getAttribute("stroke-dasharray") }], { duration: 1000, easing: "cubic-bezier(.2,.7,.2,1)" }); }, root); }
  // Three cards that answer: how often do I win, how big are wins against losses, what is one trade worth.
  function kpiHtml(s, countLabel) {
    if (!s.count) return '<div class="card empty-state"><strong>這個分類還沒有可以統計的交易</strong></div>';
    var need = s.break_even_win_rate, enough = !missing(need) && !missing(s.win_rate) && Number(s.win_rate) >= Number(need), scale = Math.max(Math.abs(Number(s.average_win_r) || 0), Math.abs(Number(s.average_loss_r) || 0)) || 1;
    function bar(label, v, cls) { return '<div class="rr-line"><span>' + label + '</span><div class="rr-track"><div class="rr-fill ' + cls + '" style="width:' + (Math.abs(Number(v) || 0) / scale * 100).toFixed(1) + '%"></div></div><span class="rr-num">' + fmtR(v) + '</span></div>'; }
    return '<div class="kpis"><div class="card"><div class="kpi-title">勝率</div><div class="ring-row">' + ringHtml(s.win_rate, need) + '<div><div class="big">' + counter(s.win_rate, "pct") + '</div><div class="sub">' + s.win_count + ' 勝 ' + s.loss_count + ' 敗<br>' + countLabel + '</div></div></div></div>' +
      '<div class="card rr-card"><div class="kpi-title">平均 RR（賺的時候賺多少，對上賠的時候賠多少）</div><div class="big">' + counter(s.payoff_ratio, "num") + '</div><div class="rr-bars">' + bar("平均賺", s.average_win_r, "win") + bar("平均賠", s.average_loss_r, "lose") + '</div>' + (missing(need) ? '' : '<div class="verdict">這個 RR 需要勝率 ' + fmtPct(need) + ' 才打平，目前 ' + fmtPct(s.win_rate) + '，' + (enough ? "有超過。" : "還不夠。") + '</div>') + '</div>' +
      '<div class="card"><div class="kpi-title">累計 R</div><div class="big ' + resultClass(s.total_r) + '">' + counter(s.total_r, "r") + '</div><div class="sub">平均每筆 ' + fmtR(s.mean_r) + '<br>賺賠總額比 ' + fmtNum(s.profit_factor) + '（大於 1 才是賺）<br>最大回落 ' + (missing(s.max_observed_drawdown_r) ? "—" : fmtNum(s.max_observed_drawdown_r) + "R") + '</div></div></div>';
  }

  /* ---- pages ---- */
  function renderRegistrationCensus() {
    if (state.mode !== "live" && state.mode !== "all") return "";
    var c = state.data.registration_census || {}, sync = state.data.provider_sync_recency || {}, f = c.freshness || {}, status = String(f.status || "unknown").toUpperCase(), counts = c.counts || {}, candidates = c.candidates || [], content;
    var syncAt = sync.last_successful_sync_at ? "PropW 上次成功同步：" + fmtDateTime(sync.last_successful_sync_at) + " UTC" : "沒有 PropW 成功同步的時間紀錄";
    if (status !== "FRESH") content = '<div class="empty-state"><strong>暫時不列出待登記交易（清單狀態：' + esc(status.toLowerCase()) + '）</strong><span>' + esc(f.detail || "清單需要先更新。") + '</span></div>';
    else if (!candidates.length) content = '<div class="empty-state"><strong>沒有等待登記的 PropW 交易</strong></div>';
    else content = candidates.map(function (r) { return '<div class="attention-item"><div><span class="attention-symbol">' + esc(r.instrument || r.operation || "PropW 交易") + '</span><span class="dir">' + esc(r.direction || "") + '</span><div class="attention-sub">' + esc(fmtDateTime(r.exit_time || r.entry_time)) + '</div></div><span class="badge pending">' + (r.strategy_pending ? "策略待確認" : "待登記") + '</span></div>'; }).join("");
    return '<div class="card section"><div class="section-heading"><h2>待登記的 PropW 交易</h2><p>已登記 ' + (Number(counts.REGISTERED || 0) + Number(counts.REGISTERED_INCOMPLETE || 0)) + ' 筆，其中 ' + Math.max(0, Number(counts.REGISTERED_INCOMPLETE || 0) - Number(c.legacy_acknowledged_count || 0)) + ' 筆資料待補' + (Number(c.legacy_acknowledged_count) ? '、' + Number(c.legacy_acknowledged_count) + ' 筆舊紀錄已確認補不回來' : '') + '</p></div>' + content + '<p class="sub">' + esc(syncAt) + '。這是上次同步的結果，不代表 PropW 現在的狀態。</p></div>';
  }
  function renderHome() {
    var s = summary(), m = money(), hasMoney = !!(m && m.net_count), openCount = modeRows().filter(isActiveLifecycle).length, queue = attentionItems(), recent = modeRows().slice().sort(sortRecent).slice(0, 7), page = headerHtml("總覽");
    if (hasMoney) {
      var month = m.by_month[m.by_month.length - 1], monthValue = month.net_count === month.count ? month.net : month.pnl;
      page += '<section class="card hero"><div class="hero-label">實盤淨損益（已扣手續費和資金費）</div><div class="hero-row"><div class="hero-value ' + resultClass(m.net) + '">' + counter(m.net, "money") + '<span class="unit">USDT</span></div><div class="hero-side"><div><div class="mini-label">' + Number(month.month.slice(5)) + ' 月' + (month.net_count === month.count ? '' : '（未扣完費用）') + '</div><div class="mini-value ' + resultClass(monthValue) + '">' + fmtMoney(monthValue) + '</div></div><div><div class="mini-label">最大一筆賺</div><div class="mini-value">' + fmtMoney(m.largest_win) + '</div></div><div><div class="mini-label">最大一筆賠</div><div class="mini-value">' + fmtMoney(m.largest_loss) + '</div></div></div></div><p class="hero-note">' + m.net_count + ' 筆有完整費用的交易加總。' + (m.count > m.net_count ? '另有 ' + (m.count - m.net_count) + ' 筆缺手續費資料，沒有算進來。' : '') + 'Vest 的 USD 以 1:1 併入，資金費沒有紀錄所以沒扣。</p><div class="chart" id="equity"></div></section>';
    } else page += '<section class="card hero"><div class="hero-label">' + modeName(state.mode) + '累計 R' + (state.mode === "backtest" ? '（回測沒有真實金額）' : '') + '</div><div class="hero-value ' + resultClass(s.total_r) + '">' + counter(s.total_r, "r") + '</div><p class="hero-note">' + (s.count || 0) + ' 筆可統計的交易。1R 是一筆交易一開始願意賠的金額。</p><div class="chart" id="equity"></div></section>';
    var kpi = s, label = "共 " + (s.count || 0) + " 筆";
    if (hasMoney) {
      kpi = state.cohort === "all" ? s : m[state.cohort] || s; label = "共 " + (kpi.count || 0) + " 筆";
      page += '<section class="section"><div class="section-heading"><div><h2>勝率與 RR</h2></div><div class="segmented" role="group" aria-label="統計範圍">' + [["with_money", "有帳戶金額 " + m.with_money.count], ["without_money", "早期紀錄 " + m.without_money.count], ["all", "全部 " + s.count]].map(function (c) { return '<button type="button" data-cohort="' + c[0] + '" aria-pressed="' + (state.cohort === c[0]) + '" class="' + (state.cohort === c[0] ? "active" : "") + '">' + c[1] + '</button>'; }).join("") + '</div></div>' + kpiHtml(kpi, label) + (state.cohort === "with_money" ? '' : '<p class="sub" style="margin-top:10px">早期紀錄只記了 R，沒有帳戶金額可以核對，所以上面的金額不包含它們。這批合計 ' + fmtR(m.without_money.total_r) + '；有金額的那批合計 ' + fmtR(m.with_money.total_r) + '。</p>') + '</section>';
    } else page += '<section class="section">' + kpiHtml(s, label) + '</section>';
    page += '<section class="section two-col"><div class="card"><div class="section-heading"><h2>最近的交易</h2><a class="section-link" href="#/journal">看全部</a></div><div class="compact">' + (recent.length ? recent.map(tradeRowCard).join("") : '<div class="empty-state">還沒有交易。</div>') + '</div></div><div>' +
      (hasMoney ? '<div class="card"><div class="section-heading"><h2>每月淨損益</h2><p>USDT</p></div><div class="chart" id="months"></div><details class="data-table"><summary>看數字</summary><table><thead><tr><th>月份</th><th class="r">筆數</th><th class="r">扣費後</th><th class="r">扣費前</th></tr></thead><tbody>' + m.by_month.map(function (b) { return '<tr><td>' + esc(b.month) + '</td><td class="r">' + b.count + '</td><td class="r">' + fmtMoney(b.net) + '</td><td class="r">' + fmtMoney(b.pnl) + '</td></tr>'; }).join("") + '</tbody></table></details></div>' : '') +
      '<div class="card section"><div class="section-heading"><h2>復盤進度</h2><a class="section-link" href="#/review">打開復盤</a></div><p>還有 <strong>' + queue.length + '</strong> 筆沒復盤' + (openCount ? '，' + openCount + ' 筆還在持倉' : '') + '。</p></div></div></section>' + renderRegistrationCensus() +
      '<p class="sub" data-population="overall" style="margin-top:16px">全部績效 ' + (s.count || 0) + ' 筆；其中有歸到策略的 ' + (strategySummary().count || 0) + ' 筆；有核對過帳戶金額的 ' + (s.provider_pnl_observation_count || 0) + ' 筆。</p>';
    setPage(page); animateRings(document.getElementById("page-root")); drawHome(true);
    each("[data-cohort]", function (btn) { btn.addEventListener("click", function () { state.cohort = btn.getAttribute("data-cohort"); var y = window.scrollY; renderHome(); window.scrollTo(0, y); }); });
  }
  function drawHome(animate) {
    var host = document.getElementById("equity"), m = money(); if (!host) return;
    var rows = {}; allRows().forEach(function (r) { rows[r.reference] = r; });
    function tipName(p) { var r = rows[p.reference]; return fmtDate(p.date) + (r ? "　" + esc(r.symbol) + " " + directionLabel(r) : ""); }
    if (m && m.net_count) {
      lineChart(host, m.points.filter(function (p) { return p.net !== null && p.date; }).map(function (p) { return { date: p.date, value: p.cumulative_net, change: p.net, reference: p.reference }; }), { animate: animate, label: "累計淨損益走勢", format: fmtMoney, tip: function (p) { return '<strong>' + fmtMoney(p.value) + '</strong>' + tipName(p) + '<br>這筆 ' + fmtMoney(p.change); } });
      barChart(document.getElementById("months"), m.by_month.map(function (b) { return { month: b.month, value: b.net, raw: b }; }), { label: "每月淨損益", tip: function (b) { return '<strong>' + (b.value === null ? "缺手續費資料" : fmtMoney(b.value)) + '</strong>' + b.month + '　' + b.raw.count + ' 筆' + (b.raw.net_count < b.raw.count ? '<br>' + (b.raw.count - b.raw.net_count) + ' 筆缺手續費，未計入' : ''); } });
    } else lineChart(host, ((state.data.cumulative_r_by_mode || {})[state.mode] || []).filter(function (p) { return p.date; }).map(function (p) { return { date: p.date, value: p.cumulative_r, change: p.r, reference: p.reference }; }), { animate: animate, label: "累計 R 走勢", format: fmtR, tip: function (p) { return '<strong>' + fmtR(p.value) + '</strong>' + tipName(p) + '<br>這筆 ' + fmtR(p.change); } });
  }

  function toolbarHtml() {
    var d = state.data;
    function options(first, items, name) { return '<option value="">' + first + '</option>' + items.map(function (s) { return '<option value="' + esc(s) + '">' + esc(name ? name(s) : s) + '</option>'; }).join(""); }
    return '<div class="toolbar"><input class="toolbar-search" id="journal-search" type="search" placeholder="搜尋幣種、編號、筆記" aria-label="搜尋交易" value="' + (state.filters.search ? esc(state.filters.search) : '') + '"><select id="journal-strategy" aria-label="策略">' + options("所有策略", d.filters.strategy || [], function (s) { return d.strategy_display_names[s] || s; }) + '</select><select id="journal-symbol" aria-label="幣種">' + options("所有幣種", d.filters.symbol || []) + '</select><select id="journal-status" aria-label="狀態"><option value="">所有結果</option><option value="win">只看賺</option><option value="loss">只看賠</option><option value="reviewed">已復盤</option><option value="needs_review">待復盤</option></select><div class="segmented" role="group" aria-label="顯示方式"><button type="button" data-display="rows" class="' + (state.display === "rows" ? "active" : "") + '">列表</button><button type="button" data-display="table" class="' + (state.display === "table" ? "active" : "") + '">表格</button></div></div>';
  }
  function journalResults() { var rows = renderTrades().slice().sort(sortRecent); if (!rows.length) return '<div class="card empty-state"><strong>沒有符合條件的交易</strong><span>換個條件或分類試試。</span></div>'; var cards = '<div class="trade-cards card">' + tradeCardsHtml(rows) + '</div>'; if (state.display !== "table") return cards; return '<div class="table-wrap card"><table><thead><tr><th>日期</th><th>交易</th><th>策略</th><th>種類</th><th class="r">進場</th><th class="r">出場</th><th class="r">計畫 RR</th><th class="r">結果</th><th class="r">損益</th><th>狀態</th></tr></thead><tbody>' + rows.map(tradeTableRow).join("") + '</tbody></table></div>'; }
  function renderJournal() { setPage(headerHtml("交易紀錄", modeRows().length + " 筆") + toolbarHtml() + '<div id="journal-results">' + journalResults() + '</div>'); wireJournalFilters(); }
  function wireJournalFilters() {
    function refresh() { var box = document.getElementById("journal-results"); box.innerHTML = journalResults(); wireCommon(box); }
    var search = document.getElementById("journal-search"); search.addEventListener("input", function () { state.filters.search = search.value; refresh(); });
    ["strategy", "symbol", "status"].forEach(function (key) { var el = document.getElementById("journal-" + key); el.value = state.filters[key]; el.addEventListener("change", function () { state.filters[key] = el.value; refresh(); }); });
    each("[data-display]", function (btn) { btn.addEventListener("click", function () { state.display = btn.getAttribute("data-display"); renderJournal(); }); });
  }

  var COMPLIANCE = { compliant: "照規則做", violation: "違反規則", unknown: "是否照規則：不明", not_observable: null };
  var DIAGNOSIS = { EXECUTION: "執行問題", INSUFFICIENT: "證據不足以判斷", MIXED: "原因不只一種", METHOD: "方法問題", "PROCESS-RISK": "流程風險" };
  function reviewLead(row) { var r = row.review || {}; return [r.what_went_wrong, r.owner_notes, r.what_went_well, r.execution_deviation].filter(meaningful)[0] || "這筆沒有留下文字說明。"; }
  function reviewTags(row) { var r = row.review || {}, tags = []; if (COMPLIANCE[r.rule_compliance]) tags.push('<span class="badge ' + (r.rule_compliance === "violation" ? "problem" : r.rule_compliance === "compliant" ? "reviewed" : "") + '">' + COMPLIANCE[r.rule_compliance] + '</span>'); if (meaningful(r.diagnostic_class)) tags.push('<span class="badge">' + esc(DIAGNOSIS[r.diagnostic_class] || r.diagnostic_class) + '</span>'); return tags.join(""); }
  function reviewCard(row) { return '<article class="review-card" tabindex="0" role="link" data-ref="' + esc(row.reference) + '"><div class="review-head"><div><span class="trade-symbol">' + esc(row.symbol) + '</span><span class="dir">' + directionLabel(row) + '</span></div><span class="trade-r ' + resultClass(row.realized_r) + '">' + fmtR(row.realized_r) + '</span></div><div class="trade-card-meta">' + esc(fmtDate(rowDate(row))) + '　' + esc(strategyName(row)) + (rowMoney(row) === null ? '' : '　' + fmtMoney(rowMoney(row))) + '</div><p class="review-excerpt">' + esc(reviewLead(row)) + '</p><div class="review-tags">' + reviewTags(row) + '</div></article>'; }
  function renderReview() {
    var queue = attentionItems(), done = modeRows().filter(function (r) { return r.review_status === "reviewed"; }).sort(sortRecent), s = reviewedSummary(), page = headerHtml("復盤", "已復盤 " + done.length + " 筆，還有 " + queue.length + " 筆沒復盤");
    page += state.mode === "all" ? '' : kpiHtml(s, "復盤過 " + (s.reviewed_count || 0) + " 筆，" + (s.count || 0) + " 筆可統計");
    page += '<section class="section"><div class="section-heading"><div class="segmented" role="group" aria-label="復盤清單">' + [["done", "已復盤 " + done.length], ["queue", "待復盤 " + queue.length]].map(function (t) { return '<button type="button" data-review-tab="' + t[0] + '" class="' + (state.reviewTab === t[0] ? "active" : "") + '">' + t[1] + '</button>'; }).join("") + '</div>';
    if (state.reviewTab === "done") {
      page += '<div class="segmented" role="group" aria-label="篩選">' + [["", "全部"], ["win", "賺"], ["loss", "賠"], ["violation", "違反規則"]].map(function (t) { return '<button type="button" data-review-filter="' + t[0] + '" class="' + (state.reviewFilter === t[0] ? "active" : "") + '">' + t[1] + '</button>'; }).join("") + '</div></div>';
      var shown = done.filter(function (r) { return !state.reviewFilter || r.outcome === state.reviewFilter || (state.reviewFilter === "violation" && r.rule_compliance === "violation"); });
      page += shown.length ? '<div class="review-grid">' + shown.map(reviewCard).join("") + '</div>' : '<div class="card empty-state">沒有符合的復盤紀錄。</div>';
    } else {
      page += '<p>復盤交給 Agent：按「複製」，貼給它就好。</p></div><div class="card">' + (queue.length ? queue.map(function (item) { var r = item.row || {}; return '<div class="attention-item" data-testid="attention-item" data-ref="' + esc(item.queue.reference) + '" tabindex="0" role="link" style="cursor:pointer"><div><span class="attention-symbol">' + esc(r.symbol || item.queue.reference) + '</span><span class="dir">' + directionLabel(r) + '</span> <span class="' + resultClass(r.realized_r) + ' num">' + fmtR(r.realized_r) + '</span><div class="attention-sub">' + esc(fmtDate(rowDate(r))) + '　' + esc(strategyName(r)) + '　' + esc(reasonLabel(item.queue.reason)) + '</div></div><button type="button" class="btn" data-copy="' + esc(reviewRequest(r)) + '">複製</button></div>'; }).join("") : '<div class="empty-state"><strong>都復盤完了</strong></div>') + '</div>';
    }
    setPage(page + '</section>'); animateRings(document.getElementById("page-root"));
    each("[data-review-tab]", function (btn) { btn.addEventListener("click", function () { state.reviewTab = btn.getAttribute("data-review-tab"); renderReview(); }); });
    each("[data-review-filter]", function (btn) { btn.addEventListener("click", function () { state.reviewFilter = btn.getAttribute("data-review-filter"); renderReview(); }); });
  }

  function renderInsights() {
    var d = state.data, s = summary(), named = d.named_strategy_summary_by_mode || {}, rows = Object.keys(named).map(function (id) { return { id: id, s: named[id][state.mode] || {} }; }).filter(function (x) { return x.s.count; }).sort(function (a, b) { return Number(b.s.total_r) - Number(a.s.total_r); });
    var most = Math.max.apply(Math, rows.map(function (x) { return Math.abs(Number(x.s.total_r) || 0); }).concat([1]));
    var chronology = s.chronology_quality && s.chronology_quality.true_execution_chronology_observable === true ? "看得到" : "看不到";
    setPage(headerHtml("策略表現", "只算有歸到策略的交易，依累計 R 排序") + '<div class="card"><div class="strategy-row head"><span>策略</span><span class="r">筆數</span><span class="r">勝率</span><span class="r opt">平均 RR</span><span class="opt"></span><span class="r">累計 R</span></div>' + (rows.map(function (x) { var share = Math.abs(Number(x.s.total_r) || 0) / most * 50; return '<div class="strategy-row"><strong>' + esc(d.strategy_display_names[x.id] || x.id) + '</strong><span class="r">' + x.s.count + '</span><span class="r">' + fmtPct(x.s.win_rate) + '</span><span class="r opt">' + fmtNum(x.s.payoff_ratio) + '</span><div class="rbar opt" aria-hidden="true"><i class="' + (Number(x.s.total_r) >= 0 ? "w" : "l") + '" style="width:' + share.toFixed(1) + '%"></i></div><span class="r ' + resultClass(x.s.total_r) + '">' + fmtR(x.s.total_r) + '</span></div>'; }).join("") || '<div class="empty-state">這個分類沒有歸到策略的交易。</div>') + '<p class="sub" style="margin-top:14px">筆數少於 30 筆的策略，勝率和 RR 還很容易變動，先別當結論。</p></div><p class="sub section">全部績效：' + (s.count || 0) + ' 筆，累計 ' + fmtR(s.total_r) + '，平均每筆 ' + fmtR(s.mean_r) + '，勝率 ' + fmtPct(s.win_rate) + '，賺賠總額比 ' + fmtNum(s.profit_factor) + '。實際成交先後順序：' + chronology + '。</p>');
  }

  function ladderHtml(row) {
    var plan = row.plan || {}, stop = plan.stop_loss, target = plan.take_profit, entry = missing(row.entry) ? plan.entry : row.entry, exit = row.exit, levels = [];
    if (!missing(target)) levels.push({ key: "target", label: "目標", price: Number(target), note: missing(row.planned_rr) ? "" : fmtR(row.planned_rr), color: "var(--profit)" });
    if (!missing(exit)) levels.push({ key: "exit", label: "出場", price: Number(exit), note: fmtR(row.realized_r), color: "var(--series)" });
    if (!missing(entry)) levels.push({ key: "entry", label: "進場", price: Number(entry), note: "", color: "var(--text-primary)" });
    if (!missing(stop)) levels.push({ key: "stop", label: "停損", price: Number(stop), note: missing(entry) ? "" : "−1.00R", color: "var(--loss)" });
    if (levels.length < 2) return '<div class="evidence-empty">這筆沒有足夠的價位可以畫圖。</div>';
    var h = 290, prices = levels.map(function (l) { return l.price; }), hi = Math.max.apply(Math, prices), lo = Math.min.apply(Math, prices), at = {};
    function Y(p) { return 22 + (hi - p) / (hi - lo || 1) * (h - 44); }
    levels.sort(function (a, b) { return b.price - a.price; }); levels.forEach(function (l) { l.y = Y(l.price); l.ty = l.y; at[l.key] = l; });
    for (var i = 1; i < levels.length; i++) levels[i].ty = Math.max(levels[i].ty, levels[i - 1].ty + 25);
    for (var j = levels.length - 1, limit = h - 10; j >= 0; j--) { levels[j].ty = Math.min(levels[j].ty, limit); limit = levels[j].ty - 25; }
    function zone(a, b, color) { return a && b ? '<rect x="16" width="120" y="' + Math.min(a.y, b.y).toFixed(1) + '" height="' + Math.max(1, Math.abs(a.y - b.y)).toFixed(1) + '" fill="' + color + '" opacity=".16"/>' : ''; }
    var svg = '<svg height="' + h + '" viewBox="0 0 400 ' + h + '" role="img" aria-label="停損、進場、目標與出場價位">' + zone(at.entry, at.target, "var(--profit)") + zone(at.entry, at.stop, "var(--loss)");
    levels.forEach(function (l) { svg += (l.key === "exit" ? '' : '<line x1="16" x2="136" y1="' + l.y.toFixed(1) + '" y2="' + l.y.toFixed(1) + '" stroke="' + l.color + '" stroke-width="2"/>') + '<path d="M138,' + l.y.toFixed(1) + 'L156,' + l.ty.toFixed(1) + 'H164" fill="none" stroke="rgba(255,255,255,.2)"/><text x="172" y="' + (l.ty + 5).toFixed(1) + '" style="fill:var(--text-secondary)">' + l.label + '</text><text x="296" y="' + (l.ty + 5).toFixed(1) + '" text-anchor="end" style="fill:var(--text-primary);font-weight:600">' + esc(fmtPrice(l.price)) + '</text><text x="384" y="' + (l.ty + 5).toFixed(1) + '" text-anchor="end">' + l.note + '</text>'; });
    if (at.exit && at.entry) svg += '<path class="line trip" pathLength="1" d="M34,' + at.entry.y.toFixed(1) + 'L118,' + at.exit.y.toFixed(1) + '"/><circle class="dot" cx="34" cy="' + at.entry.y.toFixed(1) + '" r="5"/><circle class="dot" cx="118" cy="' + at.exit.y.toFixed(1) + '" r="6"/>';
    return '<div class="chart ladder">' + svg + '</svg></div>';
  }
  function moneyLines(row) {
    if (row.provider_pnl_verified !== true) return '<p class="hero-note" style="margin-top:14px">' + (row.mode === "live" ? "這筆沒有核對過的帳戶金額，只有 R。" : modeName(row.mode) + "沒有真實金額，只看 R。") + '</p>';
    var fee = missing(row.provider_open_fee) ? null : -Math.abs(Number(row.provider_open_fee)), unit = rowUnit(row), gross = !missing(row.provider_close_fee_not_in_pnl);
    if (row.provider_net_pnl_complete !== true) return '<p class="hero-note" style="margin-top:14px">這是平倉損益。開倉手續費或資金費的資料不完整，還沒扣掉。</p>';
    return '<div class="money-lines"><div><span>' + (gross ? "平倉損益（還沒扣手續費）" : "平倉損益（已扣平倉手續費）") + '</span><span class="num">' + fmtMoney(row.provider_pnl) + '</span></div><div><span>開倉手續費</span><span class="num">' + fmtMoney(fee) + '</span></div>' + (gross ? '<div><span>平倉手續費</span><span class="num">' + fmtMoney(-Math.abs(Number(row.provider_close_fee_not_in_pnl))) + '</span></div>' : '') + '<div><span>資金費</span><span class="num">' + (gross ? "沒有紀錄" : fmtMoney(row.provider_funding_fee)) + '</span></div><div class="total"><span>實際入袋（' + unit + '）</span><span class="num ' + resultClass(row.provider_net_pnl) + '">' + fmtMoney(row.provider_net_pnl) + '</span></div></div>';
  }
  function evidenceEmptyOr(items, label) { if (!items || !items.length) return '<div class="evidence-empty">這筆沒有留下' + label + '。</div>'; return null; }
  function renderEvidence(row) {
    var images = (row.evidence_gallery || []).filter(function (g) { return String(g.media_type || "").indexOf("image/") === 0 && g.href; }), names = { "Setup / Chart": "看盤圖", Entry: "進場", Exit: "出場", Review: "復盤圖" };
    return '<section class="section"><div class="card"><div class="section-heading"><h2>圖</h2><p>' + (images.length ? "點圖可以放大" : "") + '</p></div>' + (evidenceEmptyOr(images, "圖片") || '<div class="shots' + (images.length === 1 ? " single" : "") + '">' + images.map(function (it) { var label = (it.categories || []).map(function (c) { return names[c] || c; }).join("、") + (it.kind === "provider_execution" ? "（交易所紀錄）" : ""); return '<figure tabindex="0" data-lightbox="' + esc(it.href) + '"><img loading="lazy" src="' + esc(it.href) + '" alt="' + esc(label) + '"><figcaption>' + esc(label) + '</figcaption></figure>'; }).join("") + '</div>') + '</div></section>';
  }
  function storyItem(title, text, wide) { return meaningful(text) ? '<div class="story-item' + (wide ? " wide" : "") + '"><h3>' + title + '</h3><div class="story-text clamped">' + esc(text) + '</div><button type="button" class="more" hidden>展開全文</button></div>' : ''; }
  function reviewHtml(row) {
    var r = row.review || {};
    if (!isReviewed(row)) return '<section class="section" id="review-method"><div class="card"><div class="section-heading"><h2>復盤</h2></div>' + (requiresReview(row) ? '<p style="margin-bottom:12px">這筆還沒復盤。複製下面這句給 Agent，它會接著問你。</p><button type="button" class="btn primary" data-copy="' + esc(reviewRequest(row)) + '">複製復盤請求</button>' : '<p class="muted">' + (isActiveLifecycle(row) ? "平倉之後才能復盤。" : "這筆沒有復盤紀錄。") + '</p>') + '</div></section>';
    var method = storyItem("做對的地方", r.what_went_well) + storyItem("做錯的地方", r.what_went_wrong) + storyItem("我自己的說法", r.owner_notes, true) + storyItem("想法站不站得住", r.thesis_validity), execution = storyItem("和計畫的差別", r.execution_deviation, true) + storyItem("進場品質", r.entry_quality) + storyItem("出場品質", r.exit_quality);
    return '<section class="section" id="review-method"><div class="card"><div class="section-heading"><h2>復盤</h2><div class="review-tags" style="margin:0">' + reviewTags(row) + '</div></div><div class="story">' + (method || '<p class="muted">這次復盤沒有留下文字說明。</p>') + '</div>' + (execution ? '<div class="story" id="review-execution" style="margin-top:12px">' + execution + '</div>' : '') + '</div></section>';
  }
  function factsHtml(row) {
    var plan = row.plan || {}, items = [["計畫 RR", missing(row.planned_rr) ? null : fmtNum(row.planned_rr)], ["大方向週期", plan.timeframe_context], ["進場週期", plan.timeframe_trigger], ["盤勢", plan.market_context], ["進場理由", plan.thesis], ["型態", (plan.setup_tags || []).join("、")], ["確認訊號", (plan.confirmation_tags || []).join("、")]].filter(function (x) { return meaningful(x[1]); });
    return items.length ? '<section class="section"><div class="card"><div class="section-heading"><h2>進場前的計畫</h2>' + (row.plan_corrected_after_review ? '<span class="badge" id="plan-corrected-after-review">復盤後依圖修正過</span>' : '') + '</div><dl class="facts" style="margin:0">' + items.map(function (x) { return '<div' + (String(x[1]).length > 60 ? ' class="long"' : '') + '><dt>' + x[0] + '</dt><dd>' + esc(x[1]) + '</dd></div>'; }).join("") + '</dl></div></section>' : '';
  }
  function renderTrade(ref) {
    var row = allRows().find(function (r) { return String(r.reference) === ref || tradeNo(r) === ref; });
    if (!row) { setPage('<div class="card empty-state"><strong>找不到這筆交易</strong><a class="section-link" href="#/journal">回到交易紀錄</a></div>'); return; }
    var list = allRows().filter(function (r) { return r.mode === row.mode; }).sort(sortRecent), at = list.indexOf(row), newer = list[at - 1], older = list[at + 1];
    function link(r, text) { return r ? '<a href="#/trade/' + encodeURIComponent(r.reference) + '">' + text + '</a>' : ''; }
    setPage('<div class="back-row"><a href="#/journal">← 交易紀錄</a><span>' + link(newer, "較新一筆") + link(older, "較舊一筆") + '</span></div><div class="detail-head"><h1>' + esc(row.symbol) + ' ' + directionLabel(row) + '</h1>' + modeBadge(row) + statusBadge(row) + '</div><p class="page-subtitle" style="margin-bottom:18px">' + esc(strategyName(row)) + '　' + esc(tradeDateLabel(row)) + '　' + esc(row.advanced && row.advanced.trade_no) + '</p>' +
      '<div class="detail-hero"><div class="card"><div class="hero-label">' + (isActiveLifecycle(row) ? "還沒平倉" : row.outcome === "win" ? "賺" : row.outcome === "loss" ? "賠" : "結果") + '</div><div class="detail-r ' + resultClass(row.realized_r) + '">' + counter(row.realized_r, "r") + '</div>' + (rowMoney(row) === null ? '' : '<div class="detail-money ' + resultClass(rowMoney(row)) + '">' + counter(rowMoney(row), "money") + '<span class="unit">' + rowUnit(row) + '</span></div>') + (row.exclusion_reason ? '<p class="hero-note">不列入策略統計：' + esc(reasonLabel(row.exclusion_reason).replace("，還沒復盤", "").replace("，也還沒復盤", "")) + '</p>' : '') + moneyLines(row) + '</div><div class="card"><div class="hero-label">價位</div>' + ladderHtml(row) + '</div></div>' +
      reviewHtml(row) + renderEvidence(row) + factsHtml(row) + '<details class="provenance"><summary>系統資料（編號、來源、證據雜湊）</summary><pre>' + esc(JSON.stringify(row.advanced || {}, null, 2)) + '</pre></details>');
    each(".story-text", function (el) { var btn = el.nextSibling; if (el.scrollHeight > el.clientHeight + 4) { btn.hidden = false; btn.addEventListener("click", function () { var clamped = el.classList.toggle("clamped"); btn.textContent = clamped ? "展開全文" : "收起"; }); } });
    var trip = document.querySelector(".trip"); if (trip && trip.animate && !calm()) { trip.setAttribute("stroke-dasharray", "1"); trip.animate([{ strokeDashoffset: 1 }, { strokeDashoffset: 0 }], { duration: 900, easing: "ease-out" }).onfinish = function () { trip.removeAttribute("stroke-dasharray"); }; }
  }

  /* ---- routing ---- */
  function renderAll() {
    if (!state.data) return;
    var parts = location.hash.replace(/^#\/?/, "").split("/"), view = parts[0] || "home", nav = view === "trade" ? "journal" : view;
    state.view = view;
    document.querySelector(".nav-list").innerHTML = navHtml();
    each(".nav-item", function (item) { var on = item.getAttribute("data-view") === nav; item.classList.toggle("active", on); if (on) item.setAttribute("aria-current", "page"); });
    if (view === "trade") renderTrade(decodeURIComponent(parts[1] || ""));
    else if (view === "journal") renderJournal();
    else if (view === "review") renderReview();
    else if (view === "insights") renderInsights();
    else if (extensions[view]) { var root = document.getElementById("page-root"); root.innerHTML = '<div class="content-wrap enter"></div>'; extensions[view].render(root.firstChild, state.data); }
    else renderHome();
  }
  window.TradingRecordView = { register: function (key, extension) { extensions[key] = extension; renderAll(); }, esc: esc, reviewRequest: reviewRequest };
  window.addEventListener("hashchange", function () { renderAll(); window.scrollTo(0, 0); });
  var resizeTimer = null; window.addEventListener("resize", function () { clearTimeout(resizeTimer); resizeTimer = setTimeout(function () { drawHome(false); }, 120); });
  fetch("trade-view-data.json").then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); }).then(function (d) {
    state.data = d; document.getElementById("app").innerHTML = shell();
    var box = document.getElementById("lightbox"); function close() { box.classList.remove("open"); } box.addEventListener("click", close); document.addEventListener("keydown", function (event) { if (event.key === "Escape") close(); });
    renderAll();
  }).catch(function (e) { document.getElementById("app").innerHTML = '<div class="empty-state"><strong>資料讀不出來</strong><span>' + esc(e && e.message) + '</span></div>'; });
})();
"""


# Evidence category -> human-facing gallery grouping (spec section 10).
# Purely a presentation label; the underlying "category"/"type" values are
# still carried through verbatim in "evidence_gallery" items and in Advanced
# Details, so nothing here can silently change countability or provenance.
_EVIDENCE_CATEGORY_LABEL = {
    "pre_trade_context": "Setup / Chart",
    "entry": "Entry",
    "exit": "Exit",
    "review": "Review",
}
# Presentation role priority when the same binary carries more than one
# logical evidence_role tag (see _evidence_gallery below): a genuinely
# governed-provider-bound artifact must never be downgraded to ordinary
# chart evidence just because it was *also* attached under a chart-shaped
# category.
_ROLE_PRIORITY = {"provider_execution": 2, "chart_context": 1, "other": 0}


def _evidence_gallery(evidence_artifacts: list[Mapping[str, Any]], evidence_href_by_binding: Mapping[tuple[str, Any], str]) -> list[dict[str, Any]]:
    """Group raw evidence_artifacts by locator so one binary is never shown twice.

    A single durable artifact (one sha256-addressed file) may be attached
    under more than one logical evidence link (e.g. the same chart used for
    both a category tag and a duplicate attach call); spec section 10
    forbids rendering that binary twice. Grouping by locator collapses those
    into one gallery entry that still lists every category it was tagged
    with.

    "kind" (provider_execution / chart_context / other) is read directly off
    the governed "evidence_role" field computed in
    operational_analytics.py -- never re-derived here from a "type" string
    (review blocker #2, issue #44 / PR #45): Trade View only presents an
    already-governed classification, it does not guess one.
    """

    groups: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for item in evidence_artifacts:
        if not isinstance(item, Mapping):
            continue
        locator = item.get("locator")
        if not isinstance(locator, str):
            continue
        href = evidence_href_by_binding.get((locator, item.get("sha256")))
        if not isinstance(locator, str) or href is None:
            continue
        role = item.get("evidence_role") if item.get("evidence_role") in _ROLE_PRIORITY else "other"
        if locator not in groups:
            groups[locator] = {
                "href": href,
                "kind": role,
                "categories": [],
                "media_type": item.get("media_type"),
                "original_filename": item.get("original_filename"),
            }
            order.append(locator)
        entry = groups[locator]
        if _ROLE_PRIORITY[role] > _ROLE_PRIORITY[entry["kind"]]:
            entry["kind"] = role
        label = _EVIDENCE_CATEGORY_LABEL.get(item.get("category"), item.get("category") or "evidence")
        if label not in entry["categories"]:
            entry["categories"].append(label)
    return [groups[locator] for locator in order]


def registration_census_read_model(root: Path) -> dict[str, Any]:
    """Return a read-only Census slice, withholding candidates unless fresh."""

    try:
        census = build_census(root, "propw")
    except FileNotFoundError:
        return {
            "schema_version": "trade-view-registration-census.v1",
            "provider": "propw",
            "freshness": {"status": "unknown", "detail": "PROVIDER_LEDGER_MISSING"},
            "source_digests": {},
            "source_identity_sha256": hashlib.sha256(b"{}").hexdigest(),
            "total": 0,
            "counts": {},
            "registered_identity_count": 0,
            "legacy_acknowledged_count": 0,
            "candidate_count": 0,
            "candidates": [],
        }

    source_digests = census.get("source_digests", {})
    source_identity = json.dumps(source_digests, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    freshness = census.get("freshness", {"status": "unknown", "detail": "FRESHNESS_UNAVAILABLE"})
    selected = select_candidates(census, phase="ALL") if freshness.get("status") == "fresh" else []
    candidates = [
        {
            "provider_lifecycle_key": row.get("provider_lifecycle_key"),
            "open_id": row.get("open_id"),
            "instrument": row.get("instrument"),
            "direction": row.get("direction"),
            "entry_time": row.get("entry_time"),
            "provider_phase": row.get("provider_phase"),
            "status": row.get("status"),
        }
        for row in selected
    ]
    return {
        "schema_version": "trade-view-registration-census.v1",
        "provider": census.get("provider", "propw"),
        "generated_at": census.get("generated_at"),
        "freshness": freshness,
        "source_digests": source_digests,
        "source_identity_sha256": hashlib.sha256(source_identity).hexdigest(),
        "total": census.get("total", 0),
        "counts": census.get("counts", {}),
        "registered_identity_count": census.get("registered_identity_count", 0),
        "legacy_acknowledged_count": census.get("legacy_acknowledged_count", 0),
        "candidate_count": len(candidates),
        "candidates": candidates,
    }


def _view_row(row: Mapping[str, Any], *, evidence_href_by_binding: Mapping[tuple[str, Any], str] | None = None, strategy_display_names: Mapping[str, str] | None = None) -> dict[str, Any]:
    evidence_href_by_binding = evidence_href_by_binding or {}
    strategy_display_names = strategy_display_names or {}
    raw_evidence = [item for item in (row.get("evidence_artifacts") or []) if isinstance(item, Mapping)]
    evidence_links = [
        {
            "category": item.get("category"),
            "href": evidence_href_by_binding.get((item.get("locator"), item.get("sha256"))),
            "media_type": item.get("media_type"),
            "original_filename": item.get("original_filename"),
        }
        for item in raw_evidence
        if (item.get("locator"), item.get("sha256")) in evidence_href_by_binding
    ]
    strategy_id = row.get("strategy_id")
    lifecycle_state = _lifecycle_state(row)
    entry_verification = row.get("entry_verification") if isinstance(row.get("entry_verification"), Mapping) else None
    exit_verification = row.get("exit_verification") if isinstance(row.get("exit_verification"), Mapping) else None
    return {
        "open_date": row.get("event_date"),
        "close_date": row.get("closed_at"),
        "symbol": row.get("symbol") or row.get("instrument"),
        "mode": row.get("sample_origin") or row.get("mode"),
        "status": row.get("status"),
        "lifecycle_state": lifecycle_state,
        "strategy_id": strategy_id,
        "strategy_display_name": (
            "No matching strategy"
            if row.get("strategy_resolution_status") == "no_match"
            else "Strategy unresolved"
            if row.get("strategy_resolution_status") == "unresolved"
            else (strategy_display_names.get(str(strategy_id)) if strategy_id else None)
        ),
        "strategy_resolution_status": row.get("strategy_resolution_status"),
        "performance_eligible": row.get("performance_eligible"),
        "r_performance_eligible": row.get("r_performance_eligible"),
        "realized_r_authority_status": row.get("realized_r_authority_status"),
        "strategy_stats_eligible": row.get("strategy_stats_eligible"),
        "rule_version": row.get("rule_version"),
        "direction": row.get("direction"),
        "entry": row.get("entry_price") or row.get("entry"),
        "exit": row.get("exit_price") or row.get("exit"),
        "planned_rr": row.get("planned_rr"),
        "plan_corrected_after_review": row.get("plan_corrected_after_review") is True,
        "realized_r": row.get("realized_r"),
        "outcome": row.get("outcome"),
        "provider_pnl": row.get("provider_pnl"),
        "provider_pnl_verified": row.get("provider_pnl_verified"),
        "provider_net_pnl": row.get("provider_net_pnl"),
        "provider_net_pnl_complete": row.get("provider_net_pnl_complete") is True,
        "provider_open_fee": row.get("provider_open_fee"),
        "provider_close_fee_not_in_pnl": row.get("provider_close_fee_not_in_pnl"),
        "provider_funding_fee": row.get("provider_funding_fee"),
        "provider_funding_complete": row.get("provider_funding_complete") is True,
        "review_status": row.get("review_status", "not_observable"),
        "rule_compliance": row.get("rule_compliance") or "not_observable",
        "evidence_completeness": row.get("evidence_completeness", "not_observable"),
        "reference": row.get("trade_id") or row.get("observation_id"),
        # Backtest audit fields (source_method is backtest-only by
        # vocabularies.SOURCE_METHODS); recording_timing applies to both
        # live and backtest rows. Presentation-only passthrough.
        "source_method": row.get("source_method"),
        "outcome_known_at_recording": row.get("outcome_known_at_recording"),
        "recording_timing": row.get("recording_timing"),
        "evidence_links": evidence_links,
        "evidence_gallery": _evidence_gallery(raw_evidence, evidence_href_by_binding),
        # Correction pass #2, C7: expose whether a row counts toward
        # analytics and why not, so a recorded-but-not-counted BACKTEST row
        # (e.g. evidence_quality=insufficient/owner_declared_unverified) is
        # still explainable in Trade View instead of silently vanishing.
        "counted": row.get("counted"),
        "exclusion_reason": row.get("exclusion_reason"),
        "evidence_quality": row.get("evidence_quality"),
        # --- Trade View V2 additive fields (section 20 minimum read-model
        # exposure): plan / execution / review detail for Trade Detail. All
        # already existed on canonical records or lifecycle/review payloads;
        # this is presentation passthrough only.
        "plan": {
            "entry": row.get("planned_entry"),
            "stop_loss": row.get("planned_stop_loss"),
            "take_profit": row.get("planned_take_profit"),
            "planned_rr": row.get("planned_rr"),
            "timeframe_context": row.get("timeframe_context"),
            "timeframe_trigger": row.get("timeframe_trigger"),
            "market_context": row.get("market_context"),
            "thesis": row.get("thesis"),
            "setup_tags": row.get("setup_tags"),
            "confirmation_tags": row.get("confirmation_tags"),
        },
        "execution": {
            "provider": row.get("provider"),
            "entry_verification": entry_verification,
            "exit_verification": exit_verification,
            "actual_entry": row.get("entry_price") or row.get("entry"),
            "actual_exit": row.get("exit_price") or row.get("exit"),
            "provider_pnl": row.get("provider_pnl"),
            "provider_pnl_verified": row.get("provider_pnl_verified"),
        },
        "review": {
            "status": row.get("review_status", "not_observable"),
            "diagnostic_class": row.get("diagnostic_class"),
            "rule_compliance": row.get("rule_compliance"),
            "execution_deviation": row.get("execution_deviation"),
            "thesis_validity": row.get("review_thesis_validity"),
            "entry_quality": row.get("review_entry_quality"),
            "exit_quality": row.get("review_exit_quality"),
            "what_went_well": row.get("review_what_went_well"),
            "what_went_wrong": row.get("review_what_went_wrong"),
            "owner_notes": row.get("review_owner_notes"),
            "evidence_completeness": row.get("evidence_completeness"),
        },
        "advanced": {
            "trade_id": row.get("trade_id"),
            "trade_no": row.get("trade_no"),
            "observation_id": row.get("observation_id"),
            "canonical_episode_id": row.get("canonical_episode_id"),
            "source_kind": row.get("source_kind"),
            "source_path": row.get("source_path"),
            "evidence_ref": row.get("evidence_ref"),
            "recorded_at": row.get("recorded_at"),
            "occurred_at": row.get("event_date"),
            "raw_status": row.get("status"),
            "lifecycle_state": lifecycle_state,
            "source_method": row.get("source_method"),
            "outcome_known_at_recording": row.get("outcome_known_at_recording"),
            "evidence_quality": row.get("evidence_quality"),
            "counted": row.get("counted"),
            "performance_eligible": row.get("performance_eligible"),
            "r_performance_eligible": row.get("r_performance_eligible"),
            "realized_r_authority_status": row.get("realized_r_authority_status"),
            "strategy_stats_eligible": row.get("strategy_stats_eligible"),
            "exclusion_reason": row.get("exclusion_reason"),
            "rule_version": row.get("rule_version"),
            "evidence_sha256": sorted({item.get("locator", "").split(":", 1)[-1].split(".", 1)[0] for item in raw_evidence if isinstance(item.get("locator"), str) and item.get("locator", "").startswith("artifact:")}),
        },
    }


def build_trade_view(root: Path, *, output_dir: Path | None = None, analytics_path: Path | None = None, health_path: Path | None = None) -> dict[str, Any]:
    """Build the static Trade View.

    ``analytics_path`` / ``health_path`` default to the committed projections; the desktop viewer
    points them at a private rebuild when the committed projections are stale.
    """
    root = root.resolve()
    analytics = load_current(root, analytics_path) if analytics_path is not None else load_current(root)
    health = load_current_health(root, health_path) if health_path is not None else load_current_health(root)
    output = output_dir or DEFAULT_OUTPUT
    output = (root / output if not output.is_absolute() else output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    evidence_dir = root / "canonical" / "evidence" / "artifacts"
    evidence_store = EvidenceStore(root)
    # A locator such as "artifact:<sha256><ext>" maps 1:1 to a file already
    # durably stored by evidence_store.EvidenceStore.ingest. Trade View never
    # inlines these bytes (they may be private images); it only offers a
    # link into the safe "/evidence/<sha256><ext>" route served by the
    # handler in make_trade_view_handler -- a relative filesystem path would
    # not resolve through the local HTTP server, which cannot traverse above
    # its own document root (this output directory) to reach
    # canonical/evidence/artifacts/. If Trade View's index.html is instead
    # opened directly as a file:// URL (no server), this root-relative route
    # simply will not resolve -- links degrade to non-functional rather than
    # breaking anything, which is acceptable for that unsupported mode.
    def _evidence_href(locator: str, expected_sha256: Any) -> str | None:
        if (
            not isinstance(expected_sha256, str)
            or len(expected_sha256) != 64
            or any(char not in "0123456789abcdefABCDEF" for char in expected_sha256)
        ):
            return None
        try:
            evidence_store.read(locator, expected_sha256=expected_sha256)
        except EvidenceStoreError:
            return None
        name = locator.split(":", 1)[1]
        return f"/evidence/{name}"
    all_bindings = {
        (item.get("locator"), item.get("sha256"))
        for row in (*analytics.get("observations", []), *analytics.get("canonical_read_model", []))
        for item in (row.get("evidence_artifacts") or [])
        if (
            isinstance(item, Mapping)
            and isinstance(item.get("locator"), str)
            and isinstance(item.get("sha256"), str)
            and len(item.get("sha256")) == 64
            and all(char in "0123456789abcdefABCDEF" for char in item.get("sha256"))
        )
    }
    evidence_href_by_binding = {
        binding: href
        for binding in all_bindings
        if (href := _evidence_href(*binding)) is not None
    }
    registry = load_registry(root)
    strategies = [item for item in registry.get("strategies", []) if isinstance(item, Mapping)]
    # Registry display_name is the authoritative owner-facing strategy label
    # (registry/strategy-registry.yaml); Trade View only looks it up, it
    # never invents or alters strategy identity (spec section 7).
    strategy_display_names = {
        str(item.get("strategy_id")): str(item.get("display_name"))
        for item in strategies
        if item.get("strategy_id") and item.get("display_name")
    }
    rows = [_view_row(row, evidence_href_by_binding=evidence_href_by_binding, strategy_display_names=strategy_display_names) for row in analytics.get("observations", [])]
    # Keep non-countable canonical records visible to the owner so the UI can
    # explain why a row needs review; countable canonical records are already
    # present in observations and must not be appended a second time.
    # A countable record leaves observations when its R is not qualified (for
    # example an unknown original stop), so skip only rows actually present.
    observed_refs = {
        ref for row in analytics.get("observations", [])
        for ref in (row.get("trade_id"), row.get("trade_no")) if ref
    }
    for row in analytics.get("canonical_read_model", []):
        if row.get("counted") is True and (
            row.get("trade_id") in observed_refs or row.get("trade_no") in observed_refs
        ):
            continue
        item = _view_row(row, evidence_href_by_binding=evidence_href_by_binding, strategy_display_names=strategy_display_names)
        item["status"] = row.get("status")
        item["reference"] = row.get("trade_id") or row.get("trade_no")
        rows.append(item)
    queue = []
    queued_refs: set[str] = set()

    def _queue_row(row: Mapping[str, Any], reason: str) -> None:
        reference = row.get("trade_id") or row.get("observation_id") or row.get("trade_no") or "canonical-record"
        if not isinstance(reference, str) or reference in queued_refs:
            return
        queued_refs.add(reference)
        queue.append({"reference": reference, "reason": reason})

    for row in analytics.get("canonical_read_model", []):
        if _needs_review(row):
            _queue_row(row, row.get("reason") or row.get("exclusion_reason") or "canonical record needs review")
    for row in analytics.get("observations", []):
        if row.get("source_kind") == "post_cutover_operational" and _needs_review(row):
            _queue_row(row, "closed operational trade has no completed review")
    data = {
        "schema_version": TRADE_VIEW_SCHEMA,
        "generated_at": analytics.get("generated_at"),
        "sources": {"analytics_artifact_digest": analytics.get("artifact_digest"), "health_artifact_digest": health.get("artifact_digest"), "canonical_projection": "canonical/lifecycle/current.json"},
        "filters": {"strategy": sorted({str(item.get("strategy_id")) for item in strategies if item.get("strategy_id")}), "symbol": sorted({str(row.get("symbol")) for row in rows if row.get("symbol")}), "status": sorted({str(row.get("status")) for row in rows if row.get("status")})},
        "strategy_display_names": strategy_display_names,
        "summary": analytics.get("metrics", {}).get("global", {}),
        "summary_by_mode": analytics.get("summary_by_mode", {}),
        "strategy_summary_by_mode": analytics.get("strategy_summary_by_mode", {}),
        "named_strategy_summary_by_mode": analytics.get("named_strategy_summary_by_mode", {}),
        # Governed in operational_analytics.py (_cumulative_r_by_mode); Trade
        # View passes it through byte-for-byte and performs no arithmetic on
        # realized_r itself (review blocker #1, issue #44 / PR #45).
        "cumulative_r_by_mode": analytics.get("cumulative_r_by_mode", {"live": [], "paper": [], "backtest": [], "all": []}),
        # Governed in operational_analytics.py (_money_results, _reviewed_summary_by_mode).
        "money_by_mode": analytics.get("money_by_mode", {}),
        "reviewed_summary_by_mode": analytics.get("reviewed_summary_by_mode", {}),
        "rows": rows,
        "health": health.get("strategies", []),
        "review_queue": queue,
        "registration_census": registration_census_read_model(root),
        "provider_sync_recency": read_provider_sync_recency(root, "propw"),
        "guardrails": {"read_only_presentation": True, "performance_recalculation": False, "health_recalculation": False, "deployment": False},
    }
    data["artifact_digest"] = _digest(data)
    (output / "trade-view-data.json").write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    (output / "index.html").write_text(HTML_V3, encoding="utf-8", newline="\n")
    (output / "style.css").write_text(STYLE_CSS_V3, encoding="utf-8", newline="\n")
    (output / "app.js").write_text(APP_JS_V3, encoding="utf-8", newline="\n")
    manifest = {
        "schema_version": "trade-view-manifest.v1",
        "data_path": "exports/operational/trade-view/trade-view-data.json",
        "html_path": "exports/operational/trade-view/index.html",
        "style_path": "exports/operational/trade-view/style.css",
        "app_path": "exports/operational/trade-view/app.js",
        "data_sha256": hashlib.sha256((output / "trade-view-data.json").read_bytes()).hexdigest(),
        "html_sha256": hashlib.sha256((output / "index.html").read_bytes()).hexdigest(),
        "style_sha256": hashlib.sha256((output / "style.css").read_bytes()).hexdigest(),
        "app_sha256": hashlib.sha256((output / "app.js").read_bytes()).hexdigest(),
        "health_artifact_digest": health.get("artifact_digest"),
        "analytics_artifact_digest": analytics.get("artifact_digest"),
        "registration_census_source_identity_sha256": data["registration_census"]["source_identity_sha256"],
        "registration_census_freshness": data["registration_census"]["freshness"].get("status"),
        "local_only": True,
        "deployment": False,
    }
    manifest["manifest_digest"] = _digest(manifest)
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest
