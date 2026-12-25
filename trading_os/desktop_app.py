"""Trading Record desktop app: a Windows window over Trade View V3, plus a registration form.

Allen, 2026-12-16: the Owner must open trade records and performance by double-clicking a desktop
icon, without VS Code, an Agent, a browser or a CLI. This module wraps the existing Trade View V3
(``trade_view.build_trade_view`` + ``trade_view.make_trade_view_handler``) in a WebView2 window
(pywebview). It replaces the manual ``python -m trading_os trade-view`` + browser step for daily
viewing; the CLI stays for Agents.

Registration (Allen, 2026-12-25: "let me register one record directly in the app, and ask an Agent
for the review") is the only write. ``desktop_registration`` runs the existing registration writers
in a private worktree under the app home, after the Owner confirmed a preview, and then
fast-forwards the checkout to origin/main only when it is on a clean ``main``.

Viewing stays read-only. It never syncs a provider and never writes tracked files in the checkout:

* projections CURRENT (``projections.verify_projections``): the committed Trade View is copied into
  a private snapshot, after checking every file against its manifest SHA-256 (a half-written
  projection refresh is rejected and retried).
* projections stale: the existing refresh functions (analytics -> health -> Trade View) are run into
  a private cache under ``%LOCALAPPDATA%\\TradingRecordDesktop``, never into ``exports/`` or
  ``PERFORMANCE.md``. The window says so; committing a refresh stays the Agent's job.

The local HTTP server binds 127.0.0.1 only, with an exclusive port (fallback to a free port on
conflict), rejects any Host header other than its own loopback address (DNS rebinding), and keeps
the Evidence Store route of ``make_trade_view_handler`` unchanged.

Commands (run by an Agent once; the Owner only double-clicks the shortcut):

    python -m trading_os.desktop_app install   # runtime venv, icon, desktop + Start menu shortcut
    python -m trading_os.desktop_app run       # what the shortcut starts (pythonw, no console)
    python -m trading_os.desktop_app snapshot  # headless: prepare one snapshot, print its status
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, quote, urlsplit
import urllib.request
import uuid
import zlib

from .operational_analytics import refresh_analytics
from .projections import ProjectionStaleError, verify_projections
from .provider_sync_status import STATUS_PATH as PROVIDER_SYNC_STATUS_PATH
from .strategy_health import refresh_health
from .desktop_registration import MAX_BODY_BYTES, DeskError, RegistrationDesk
from .desktop_registration_ui import REGISTER_JS
from .trade_view import build_trade_view, make_trade_view_handler


APP_NAME = "Trading Record"
APP_DIR_NAME = "TradingRecordDesktop"
# 8765 is the CLI `trade-view` default; a different default keeps a manually started CLI server
# and the desktop app from colliding. Any conflict still falls back to a free port.
DEFAULT_PORT = 8766
MUTEX_NAME = "Local\\TradingRecordDesktop.SingleInstance"
TRADE_VIEW_DIR = Path("exports/operational/trade-view")
VIEW_FILES = {
    "index.html": "html_sha256",
    "style.css": "style_sha256",
    "app.js": "app_sha256",
    "trade-view-data.json": "data_sha256",
}
# Files whose change means the shown data may be out of date. The canonical lifecycle projection is
# what every Agent write updates; the manifests change when an Agent refreshes projections.
WATCHED_PATHS = (
    Path("canonical/lifecycle/current.json"),
    Path("exports/operational/analytics/manifest.json"),
    Path("exports/operational/health/manifest.json"),
    TRADE_VIEW_DIR / "manifest.json",
    Path("provider-ledgers/propw/normalized/trade-lifecycles.jsonl"),
    PROVIDER_SYNC_STATUS_PATH,
    Path("registry/strategy-registry.yaml"),
    Path("provider-ledgers/propw/registration-census.json"),
    Path(".git/HEAD"),  # a branch switch or pull changes code and pins (analytics_generator)
)
# Directories whose file set or contents feed verify_projections (provider_fee_index reads every
# trade and bill event file; a new sync may add only bills).
WATCHED_DIRS = (
    Path("provider-ledgers/propw/raw/trade-events"),
    Path("provider-ledgers/propw/raw/bill-events"),
)
# Timing choices below are the author's defaults from the 2026-12-16 acceptance run (Claude, for
# Allen's desktop app request), not external limits; change them freely.
KEEP_SNAPSHOTS = 3  # current + 2 previous: enough to fall back, small on disk
QUIET_SECONDS = 3.0  # inputs must stop changing this long before a read
SETTLE_SECONDS = 20.0  # observed: an Agent `projections refresh` took ~20 s in the acceptance run
RECHECK_SECONDS = 600.0  # re-verify even without a watched change (inputs we do not watch)
FAILURE_BACKOFF_SECONDS = 30.0
COPY_ATTEMPTS = 3
CREATE_NO_WINDOW = 0x08000000
TIMING_SOURCE = "desktop_app timing defaults, 2026-12-16 acceptance run"

log = logging.getLogger("trading_os.desktop_app")


class DesktopAppError(RuntimeError):
    """A failure the window can explain to the Owner in plain words."""


class IncompleteProjectionError(DesktopAppError):
    """The committed Trade View changed while it was being copied (a refresh is in progress)."""


# --------------------------------------------------------------------------------------------
# Paths and small helpers


def app_home() -> Path:
    override = os.environ.get("TRADING_RECORD_DESKTOP_HOME")
    if override:
        return Path(override).resolve()  # relative would make refresh outputs land under the repo
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_DIR_NAME


def default_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(root: Path, *args: str) -> str | None:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, timeout=10,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        ).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def git_state(root: Path) -> dict[str, Any]:
    """Branch and distance to the local origin/main ref. Never fetches: works offline."""

    head = _git(root, "rev-parse", "HEAD")
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    behind = ahead = None
    counts = _git(root, "rev-list", "--left-right", "--count", "HEAD...origin/main")
    if counts and len(counts.split()) == 2:
        ahead, behind = (int(part) for part in counts.split())
    return {"head": head, "branch": branch, "ahead_of_origin_main": ahead, "behind_origin_main": behind}


def _stat(path: Path) -> tuple:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (None, None)


def fingerprint(root: Path) -> tuple:
    out = [(str(rel), *_stat(root / rel)) for rel in WATCHED_PATHS]
    try:  # the ref HEAD points to moves on commit/pull without HEAD itself changing
        head = (root / ".git" / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref: "):
            out.append((head, *_stat(root / ".git" / head[5:])))
    except OSError:
        pass
    for rel in WATCHED_DIRS:
        try:
            entries = sorted((p.name, *_stat(p)) for p in (root / rel).iterdir())
        except OSError:
            entries = []
        out.append((str(rel), hashlib.sha256(repr(entries).encode()).hexdigest()))
    return tuple(out)


# --------------------------------------------------------------------------------------------
# Snapshots: a private, verified, immutable copy of one Trade View build


@dataclass
class Snapshot:
    snapshot_id: str
    directory: Path
    mode: str  # "projection" | "local_rebuild"
    generated_at: str | None
    prepared_at: str
    analytics_artifact_digest: str | None
    data_sha256: str
    stale_reasons: list[str] = field(default_factory=list)
    provider_sync_recency: dict[str, Any] = field(default_factory=dict)
    git: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["directory"] = str(self.directory)
        return payload

    @classmethod
    def from_json(cls, payload: Mapping[str, Any]) -> "Snapshot":
        data = dict(payload)
        data["directory"] = Path(data["directory"])
        return cls(**data)


DESKTOP_JS = r"""(function () {
  "use strict";
  var SNAPSHOT_ID = __SNAPSHOT_ID__;
  var start = new URLSearchParams(location.search).get("start");
  if (start) { history.replaceState(null, "", "/" + (start.charAt(0) === "#" ? start : "#" + start)); window.dispatchEvent(new HashChangeEvent("hashchange")); }
  var bar = document.createElement("div");
  bar.id = "desktop-status-bar";
  bar.setAttribute("role", "status");
  bar.style.cssText = "position:fixed;left:0;right:0;bottom:0;z-index:9999;display:flex;gap:16px;align-items:center;" +
    "padding:5px 14px;font:12px/1.4 'Segoe UI','Microsoft JhengHei',sans-serif;background:#0f172a;color:#cbd5e1;" +
    "border-top:1px solid #1e293b;white-space:nowrap;overflow:hidden;text-overflow:ellipsis";
  document.body.style.paddingBottom = "30px";
  document.body.appendChild(bar);
  function esc(v) { return String(v == null ? "" : v).replace(/[&<>"]/g, function (c) { return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]; }); }
  function local(ts) { if (!ts) return "未知"; var d = new Date(ts); return isNaN(d) ? esc(ts) : d.toLocaleString("zh-TW", {hour12: false}); }
  function dot(color) { return '<span style="display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:' + color + '"></span>'; }
  function render(s) {
    var snap = s.snapshot || {};
    var parts = [];
    var sourceColor = snap.mode === "projection" ? "#22c55e" : "#f59e0b";
    parts.push(dot(s.serving_last_good ? "#ef4444" : sourceColor) + esc(s.source_label || ""));
    parts.push("資料產生於 " + local(snap.generated_at));
    var sync = snap.provider_sync_recency || {};
    parts.push("PropW 最後同步 " + (sync.last_successful_sync_at ? local(sync.last_successful_sync_at) : "無紀錄"));
    var g = snap.git || {};
    if (g.behind_origin_main) parts.push('<span style="color:#fbbf24">本機落後 origin/main ' + esc(g.behind_origin_main) + " 個 commit（App 不會自動拉取）</span>");
    if (g.branch && g.branch !== "main") parts.push('<span style="color:#fbbf24">目前分支 ' + esc(g.branch) + "</span>");
    if (s.busy) parts.push('<span style="color:#93c5fd">正在檢查最新資料…</span>');
    if (s.last_error) parts.push('<span style="color:#fca5a5">' + esc(s.last_error) + "</span>");
    parts.push('<span style="color:#64748b">檢查於 ' + local(snap.prepared_at) + "</span>");
    bar.innerHTML = parts.join('<span style="color:#334155">｜</span>');
    bar.title = (snap.stale_reasons || []).join(", ");
  }
  function poll() {
    fetch("/__desktop/status", {cache: "no-store"}).then(function (r) { return r.json(); }).then(function (s) {
      // Never throw away a half-filled registration form: reload only after leaving that page.
      var filling = location.hash.indexOf("#/register") === 0;
      if (s.snapshot && s.snapshot.snapshot_id && s.snapshot.snapshot_id !== SNAPSHOT_ID && !filling) { location.reload(); return; }
      render(s);
    }).catch(function () {}).then(function () { setTimeout(poll, 3000); });
  }
  poll();
})();
"""


def _ui_digest(directory: Path) -> str:
    """Snapshot folders are reused by id, so a UI change must change the id even if the data did not."""

    parts = [_sha256(directory / name) for name in ("index.html", "style.css", "app.js")]
    return hashlib.sha256("".join([*parts, DESKTOP_JS, REGISTER_JS]).encode("utf-8")).hexdigest()[:8]


def _install_overlay(directory: Path, snapshot_id: str) -> None:
    (directory / "desktop.js").write_text(
        DESKTOP_JS.replace("__SNAPSHOT_ID__", json.dumps(snapshot_id)) + REGISTER_JS, encoding="utf-8", newline="\n"
    )
    index = directory / "index.html"
    html = index.read_text(encoding="utf-8")
    if "</body>" not in html:
        raise DesktopAppError("Trade View index.html has no </body>; cannot add the desktop status bar")
    index.write_text(html.replace("</body>", '<script src="desktop.js"></script>\n</body>', 1), encoding="utf-8", newline="\n")


def _copy_verified_view(source: Path, staging: Path) -> dict[str, Any]:
    """Copy one Trade View build, proving every file matches the manifest read before and after."""

    manifest_path = source / "manifest.json"
    try:
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
    except (OSError, json.JSONDecodeError) as exc:
        raise IncompleteProjectionError(f"Trade View manifest unreadable: {exc}") from exc
    staging.mkdir(parents=True, exist_ok=True)
    for name, key in VIEW_FILES.items():
        try:
            shutil.copyfile(source / name, staging / name)
        except OSError as exc:
            raise IncompleteProjectionError(f"Trade View file missing: {name}") from exc
        if _sha256(staging / name) != manifest.get(key):
            raise IncompleteProjectionError(f"Trade View file {name} does not match its manifest (refresh in progress?)")
    try:
        if manifest_path.read_bytes() != manifest_bytes:
            raise IncompleteProjectionError("Trade View manifest changed during copy (refresh in progress?)")
    except OSError as exc:
        raise IncompleteProjectionError(f"Trade View manifest unreadable: {exc}") from exc
    return manifest


class SnapshotStore:
    def __init__(self, home: Path) -> None:
        self.home = home = Path(home).resolve()
        self.directory = home / "snapshots"
        self.directory.mkdir(parents=True, exist_ok=True)

    def _finalize(self, staging: Path, snapshot: Snapshot) -> Snapshot:
        final = self.directory / snapshot.snapshot_id
        if final.exists():
            shutil.rmtree(staging, ignore_errors=True)
        else:
            _install_overlay(staging, snapshot.snapshot_id)
            os.replace(staging, final)
        snapshot.directory = final
        (final / "snapshot.json").write_text(json.dumps(snapshot.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp = self.directory / "current.json.tmp"
        tmp.write_text(json.dumps(snapshot.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.directory / "current.json")
        self._prune(keep=snapshot.snapshot_id)
        return snapshot

    def _prune(self, keep: str) -> None:
        candidates = sorted(
            (p for p in self.directory.iterdir() if p.is_dir() and not p.name.startswith(".")),
            key=lambda p: p.stat().st_mtime, reverse=True,
        )
        for old in [p for p in candidates if p.name != keep][KEEP_SNAPSHOTS - 1:]:
            shutil.rmtree(old, ignore_errors=True)
        for leftover in self.directory.glob(".staging-*"):
            if time.time() - leftover.stat().st_mtime > 3600:
                shutil.rmtree(leftover, ignore_errors=True)

    def last_good(self) -> Snapshot | None:
        try:
            snap = Snapshot.from_json(json.loads((self.directory / "current.json").read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, KeyError):
            return None
        return snap if (snap.directory / "index.html").is_file() else None

    def _staging(self) -> Path:
        return self.directory / f".staging-{uuid.uuid4().hex}"

    def from_projection(self, root: Path, *, git: dict[str, Any]) -> Snapshot:
        staging = self._staging()
        try:
            manifest = _copy_verified_view(root / TRADE_VIEW_DIR, staging)
            data = json.loads((staging / "trade-view-data.json").read_text(encoding="utf-8"))
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        snapshot = Snapshot(
            snapshot_id=f"p-{manifest['data_sha256'][:20]}-{_ui_digest(staging)}",
            directory=staging, mode="projection", generated_at=data.get("generated_at"), prepared_at=_now(),
            analytics_artifact_digest=manifest.get("analytics_artifact_digest"), data_sha256=manifest["data_sha256"],
            provider_sync_recency=data.get("provider_sync_recency") or {}, git=git,
        )
        return self._finalize(staging, snapshot)

    def from_private_rebuild(self, root: Path, *, stale_reasons: list[str], git: dict[str, Any]) -> Snapshot:
        """Run the existing analytics -> health -> Trade View refresh into the app cache only."""

        work = self.home / "rebuild" / uuid.uuid4().hex
        staging = self._staging()
        try:
            analytics_dir, health_dir, view_dir = work / "analytics", work / "health", work / "trade-view"
            refresh_analytics(
                root, output_dir=analytics_dir, performance_path=work / "PERFORMANCE.md",
                source_commit=git.get("head") or "unknown",
            )
            refresh_health(root, output_dir=health_dir, analytics_path=analytics_dir / "current.json")
            build_trade_view(
                root, output_dir=view_dir,
                analytics_path=analytics_dir / "current.json", health_path=health_dir / "current.json",
            )
            manifest = _copy_verified_view(view_dir, staging)
            data = json.loads((staging / "trade-view-data.json").read_text(encoding="utf-8"))
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)
        snapshot = Snapshot(
            snapshot_id=f"r-{manifest['data_sha256'][:20]}-{_ui_digest(staging)}",
            directory=staging, mode="local_rebuild", generated_at=data.get("generated_at"), prepared_at=_now(),
            analytics_artifact_digest=manifest.get("analytics_artifact_digest"), data_sha256=manifest["data_sha256"],
            stale_reasons=stale_reasons, provider_sync_recency=data.get("provider_sync_recency") or {}, git=git,
        )
        return self._finalize(staging, snapshot)


def stale_reasons(root: Path) -> list[str]:
    """[] when the committed projections are CURRENT, else verify_projections' error names."""

    try:
        verify_projections(root)
        return []
    except ProjectionStaleError as exc:
        text = str(exc).split(":", 1)[-1]
        return [part.strip() for part in text.split(",") if part.strip()] or ["PROJECTION_STALE"]
    except (OSError, ValueError) as exc:
        return [f"projection unreadable: {exc}"]


def prepare_snapshot(root: Path, store: SnapshotStore, *, settle: Callable[[], bool] | None = None) -> Snapshot:
    """Verify, then serve the committed view (CURRENT) or rebuild privately (stale).

    ``settle`` is called once when the projections look stale; it waits for an Agent that may be in
    the middle of ``projections refresh`` and returns True if the inputs changed meanwhile (then
    verification runs again before falling back to a private rebuild).
    """

    for attempt in range(COPY_ATTEMPTS):
        reasons = stale_reasons(root)
        git = git_state(root)
        if not reasons:
            try:
                return store.from_projection(root, git=git)
            except IncompleteProjectionError as exc:
                log.info("projection copy incomplete (%s); retrying", exc)
                time.sleep(1.5)
                continue
        if settle is not None and attempt == 0 and settle():
            continue
        log.info("projections stale (%s); private rebuild", ", ".join(reasons))
        return store.from_private_rebuild(root, stale_reasons=reasons, git=git)
    raise DesktopAppError(
        f"Trade View 資料一直在變動（可能有 Agent 正在更新），稍後會自動再試。（重試 {COPY_ATTEMPTS} 次；來源：{TIMING_SOURCE}）"
    )


# --------------------------------------------------------------------------------------------
# Local server


class LoopbackServer(ThreadingHTTPServer):
    """127.0.0.1 only; exclusive bind so a port held by another program is a real conflict."""

    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self) -> None:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def bind_loopback(handler: type, preferred_port: int) -> LoopbackServer:
    for port in (preferred_port, 0):
        try:
            return LoopbackServer(("127.0.0.1", port), handler)
        except OSError as exc:
            log.info("port %s unavailable (%s)", port, exc)
    raise DesktopAppError("無法在本機 127.0.0.1 開啟任何連接埠。")


def make_desktop_handler(app: "DesktopApp", snapshot_dir: Path) -> type:
    base = make_trade_view_handler(snapshot_dir, app.root / "canonical" / "evidence" / "artifacts")

    class DesktopRequestHandler(base):  # type: ignore[misc, valid-type]
        def end_headers(self) -> None:
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            super().end_headers()

        def _host_allowed(self) -> bool:
            return self.headers.get("Host", "") in app.allowed_hosts()

        def _json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_allowed():
                self.send_error(403)
                return
            parts = urlsplit(self.path)
            if parts.path == "/__desktop/status":
                self._json(200, app.status())
                return
            if parts.path == "/__desktop/focus":
                token = parse_qs(parts.query).get("token", [""])[0]
                if not secrets.compare_digest(token, app.token):
                    self.send_error(403)
                    return
                app.focus_window()
                self._json(200, {"focused": True})
                return
            if parts.path == "/__desktop/registration/options":
                self._registration(lambda: {**app.desk.options(), "token": app.form_token, "job": app.desk.job()})
                return
            if parts.path == "/__desktop/registration/job":
                self._json(200, app.desk.job())
                return
            super().do_GET()

        def _registration(self, action: Callable[[], Any]) -> None:
            try:
                self._json(200, action())
            except DeskError as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001 - shown to the Owner, logged in full
                log.exception("registration request failed")
                self._json(500, {"error": f"讀取登記資料失敗：{exc}"})

        def do_POST(self) -> None:  # noqa: N802
            """Registration only. Another web page must not be able to submit a trade: it cannot
            read the form token, set this header, or send our Origin."""

            token = self.headers.get("X-Desktop-Token", "")
            if (not self._host_allowed() or self.headers.get("Origin", "") != f"http://{self.headers.get('Host')}"
                    or not secrets.compare_digest(token.encode(), app.form_token.encode())):
                self.close_connection = True
                self.send_error(403)
                return
            command = {"/__desktop/registration/preview": app.desk.preview,
                       "/__desktop/registration/publish": app.desk.publish,
                       "/__desktop/registration/discard": app.desk.discard}.get(urlsplit(self.path).path)
            length = self.headers.get("Content-Length", "")
            if command is None or not length.isdigit() or int(length) > MAX_BODY_BYTES:
                self.close_connection = True
                if command is None:
                    self.send_error(404)
                else:
                    self._json(413, {"error": "圖片太大了，全部加起來請小於 40 MB。"})
                return
            try:
                payload = json.loads(self.rfile.read(int(length)))
            except ValueError:
                payload = None
            if not isinstance(payload, dict):
                self._json(400, {"error": "表單內容讀不出來，請重新整理後再試。"})
                return
            self._registration(lambda: command(payload))

        def do_HEAD(self) -> None:  # noqa: N802
            if not self._host_allowed():
                self.send_error(403)
                return
            super().do_HEAD()

    return DesktopRequestHandler


# --------------------------------------------------------------------------------------------
# Application controller (no GUI imports: testable headless)


class DesktopApp:
    def __init__(self, root: Path, home: Path, *, port: int = DEFAULT_PORT, poll_seconds: float = 2.0,
                 quiet_seconds: float = QUIET_SECONDS, settle_seconds: float = SETTLE_SECONDS,
                 recheck_seconds: float = RECHECK_SECONDS) -> None:
        self.root = root.resolve()
        self.home = Path(home).resolve()
        self.store = SnapshotStore(home)
        self.preferred_port = port
        self.poll_seconds = poll_seconds
        self.quiet_seconds = quiet_seconds
        self.settle_seconds = settle_seconds
        self.recheck_seconds = recheck_seconds
        self._serving = False
        self._closed = False
        self.token = secrets.token_urlsafe(24)
        self.form_token = secrets.token_urlsafe(24)
        self.desk = RegistrationDesk(self.root, self.home)
        self.snapshot: Snapshot | None = None
        self.serving_last_good = False
        self.busy = False
        self.last_error: str | None = None
        self.server: LoopbackServer | None = None
        self.focus_callback: Callable[[], None] | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    # -- state
    @property
    def port(self) -> int:
        return self.server.server_address[1] if self.server else 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def allowed_hosts(self) -> set[str]:
        return {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    def status(self) -> dict[str, Any]:
        snap = self.snapshot
        if snap is None:
            label = "尚無資料"
        elif self.serving_last_good:
            label = "顯示上次成功載入的資料（目前無法讀取最新資料）"
        elif snap.mode == "projection":
            label = "已驗證：與 Analytics projection 一致"
        else:
            label = "repo projections 過期：已在本機重建（未寫入 repo，待 Agent refresh）"
        return {
            "app": APP_NAME, "snapshot": snap.to_json() if snap else None, "source_label": label,
            "serving_last_good": self.serving_last_good, "busy": self.busy, "last_error": self.last_error,
            "root": str(self.root), "port": self.port,
        }

    def focus_window(self) -> None:
        # Never block the HTTP thread on the GUI thread (a blocking cross-thread window call made
        # while the page loads froze the whole app in the 2026-12-16 acceptance run).
        if self.focus_callback:
            threading.Thread(target=self.focus_callback, name="desktop-focus", daemon=True).start()

    def _set_snapshot(self, snapshot: Snapshot, *, last_good: bool = False) -> None:
        with self._lock:
            self.snapshot = snapshot
            self.serving_last_good = last_good
            if self.server:
                self.server.RequestHandlerClass = make_desktop_handler(self, snapshot.directory)

    # -- lifecycle
    def _settle(self) -> bool:
        """Wait while an Agent may be refreshing; True if watched inputs changed meanwhile."""

        before = fingerprint(self.root)
        self._stop.wait(self.settle_seconds)
        return fingerprint(self.root) != before

    def refresh(self, *, wait_for_agent: bool) -> bool:
        self.busy = True
        try:
            snapshot = prepare_snapshot(self.root, self.store, settle=self._settle if wait_for_agent else None)
        except Exception as exc:  # noqa: BLE001 - shown to the Owner, logged in full
            log.exception("refresh failed")
            self.last_error = f"讀取最新資料失敗：{exc}"
            if self.snapshot is not None:
                self.serving_last_good = True  # never keep a green "verified" label on old data
            return False
        finally:
            self.busy = False
        self.last_error = None
        self._set_snapshot(snapshot)
        log.info("serving snapshot %s (%s)", snapshot.snapshot_id, snapshot.mode)
        return True

    def bind(self) -> None:
        """Start the loopback server at once (a loading page) so a second launch can find us."""

        loading = self.home / "loading"
        loading.mkdir(parents=True, exist_ok=True)
        (loading / "index.html").write_text(LOADING_HTML, encoding="utf-8")
        self.server = bind_loopback(make_desktop_handler(self, loading), self.preferred_port)
        with self._lock:
            if self._closed:
                self.server.server_close()
                raise DesktopAppError("closing")
            self._serving = True
        self._spawn(self.server.serve_forever, "http")
        log.info("listening on %s", self.url)

    def load(self) -> None:
        """Prepare data and start watching. Raises DesktopAppError with an Owner-facing message."""

        if not (self.root / "canonical" / "lifecycle" / "current.json").is_file():
            raise DesktopAppError(f"找不到交易資料資料夾：{self.root}\n（缺少 canonical/lifecycle/current.json）")
        ok = self.refresh(wait_for_agent=False)
        if not ok:
            last = self.store.last_good()
            if last is None:
                raise DesktopAppError(self.last_error or "無法載入交易資料。")
            self._set_snapshot(last, last_good=True)
        if not self._stop.is_set():
            self._spawn(self._watch, "watch")
        log.info("serving %s from %s", self.url, self.root)

    def start(self) -> None:
        self.bind()
        self.load()

    @property
    def closing(self) -> bool:
        return self._stop.is_set()

    def _spawn(self, target: Callable[[], None], name: str) -> None:
        thread = threading.Thread(target=target, name=f"desktop-{name}", daemon=True)
        thread.start()
        self._threads.append(thread)

    def _watch(self) -> None:
        seen = fingerprint(self.root)
        last_check = time.monotonic()
        while not self._stop.wait(self.poll_seconds):
            current = fingerprint(self.root)
            due = time.monotonic() - last_check >= self.recheck_seconds
            if current == seen and not self.serving_last_good and not due:
                continue
            # Wait until the inputs stop changing so a write in progress is not read half-done.
            while not self._stop.wait(self.quiet_seconds):
                settled = fingerprint(self.root)
                if settled == current:
                    break
                current = settled
            if self._stop.is_set():
                return
            log.info("watched inputs changed; refreshing")
            last_check = time.monotonic()
            ok = self.refresh(wait_for_agent=True)
            # Fingerprint after the refresh: the settle wait may have seen later changes already
            # included in this snapshot; using the earlier value would rebuild and reload twice.
            seen = fingerprint(self.root)
            if not ok:
                self._stop.wait(FAILURE_BACKOFF_SECONDS)  # the status bar shows the error meanwhile

    def shutdown(self) -> None:
        """Idempotent; safe while bind/load still run on another thread."""

        self._stop.set()
        with self._lock:
            if self._closed:
                return
            self._closed = True
            serving = self._serving
        if self.server:
            if serving:
                self.server.shutdown()  # only valid once serve_forever was started
            self.server.server_close()
        for thread in self._threads:
            thread.join(timeout=5)
        log.info("stopped")


# --------------------------------------------------------------------------------------------
# Single instance (Windows named mutex) and instance hand-off


class SingleInstance:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.handle = None
        self.info_path = home / "instance.json"

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        self.handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS

    def publish(self, port: int, token: str) -> None:
        tmp = self.info_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"pid": os.getpid(), "port": port, "token": token}), encoding="utf-8")
        os.replace(tmp, self.info_path)

    def focus_existing(self, timeout: float = 20.0) -> bool:
        """Ask the running instance to show its window (it may still be starting)."""

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                info = json.loads(self.info_path.read_text(encoding="utf-8"))
                url = f"http://127.0.0.1:{int(info['port'])}/__desktop/focus?token={info['token']}"
                with opener.open(url, timeout=3) as response:
                    if response.status == 200:
                        return True
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.5)
        return False

    def release(self) -> None:
        try:
            info = json.loads(self.info_path.read_text(encoding="utf-8"))
            if info.get("pid") == os.getpid():
                self.info_path.unlink()
        except (OSError, ValueError):
            pass
        if self.handle and os.name == "nt":
            import ctypes
            ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(self.handle))
            self.handle = None


# --------------------------------------------------------------------------------------------
# Window


LOADING_HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;background:#0f172a;color:#e2e8f0;
font:15px 'Segoe UI','Microsoft JhengHei',sans-serif}.b{text-align:center}.s{width:28px;height:28px;margin:0 auto 14px;
border:3px solid #334155;border-top-color:#38bdf8;border-radius:50%;animation:r 1s linear infinite}
@keyframes r{to{transform:rotate(360deg)}}</style></head><body><div class="b"><div class="s"></div>
正在載入交易紀錄…<br><small style="color:#64748b">檢查資料是否為最新版本</small></div></body></html>"""


def error_html(message: str, log_path: Path) -> str:
    import html
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
body{{margin:0;padding:48px;background:#0f172a;color:#e2e8f0;font:15px/1.6 'Segoe UI','Microsoft JhengHei',sans-serif}}
h1{{font-size:20px;color:#fca5a5}}pre{{white-space:pre-wrap;background:#1e293b;padding:14px;border-radius:8px}}</style></head>
<body><h1>Trading Record 無法啟動</h1><pre>{html.escape(message)}</pre>
<p>交易資料沒有被修改。請把這個畫面告訴 Agent，Agent 會依紀錄檔處理：</p><pre>{html.escape(str(log_path))}</pre></body></html>"""


def message_box(text: str, title: str = APP_NAME) -> None:
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)
    else:
        print(f"{title}: {text}", file=sys.stderr)


def confirm_box(text: str, title: str = APP_NAME) -> bool:
    if os.name != "nt":
        return True
    import ctypes
    return ctypes.windll.user32.MessageBoxW(None, text, title, 0x4 | 0x30 | 0x100) == 6  # Yes/No, default No


def may_close(app: "DesktopApp") -> bool:
    """Closing does not stop a registration; it only hides whether it succeeded."""

    return not app.desk.publishing() or confirm_box(
        "這筆交易還在登記，通常一到三分鐘會完成。\n\n現在關掉，登記會在背景繼續，但你不會看到有沒有成功。\n確定要關閉嗎？")


def _hide_child_consoles() -> None:
    """Under pythonw every console child (git) would flash a terminal window; suppress them."""

    if os.name != "nt":
        return
    original = subprocess.Popen.__init__

    def init(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        # Only this pythonw process; analytics' own `git rev-parse` calls take no flags. creationflags
        # is Popen's 14th positional parameter: leave a positional value alone.
        if len(args) < 14:
            kwargs["creationflags"] = kwargs.get("creationflags", 0) | CREATE_NO_WINDOW
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = init  # type: ignore[method-assign]


def setup_logging(home: Path) -> Path:
    log_dir = home / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "desktop.log"
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s"))
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.INFO)
    if sys.stderr is None:  # pythonw: keep tracebacks
        sys.stderr = open(log_dir / "stderr.log", "a", encoding="utf-8")  # noqa: SIM115
    return path


def run(root: Path, *, port: int = DEFAULT_PORT, start_path: str = "") -> int:
    home = app_home()
    home.mkdir(parents=True, exist_ok=True)
    log_path = setup_logging(home)
    _hide_child_consoles()
    log.info("starting; root=%s pid=%s", root, os.getpid())
    instance = SingleInstance(home)
    if not instance.acquire():
        log.info("another instance is running; asking it to come to the front")
        if instance.focus_existing():
            return 0
        message_box("Trading Record 已經在執行，但沒有回應。\n請稍等幾秒再開一次；若仍無法開啟，請告訴 Agent。")
        return 1
    try:
        try:
            import webview
        except ImportError:
            message_box("缺少桌面視窗元件（pywebview）。請請 Agent 重新執行一次安裝。\n\n紀錄檔：" + str(log_path))
            return 1
        app = DesktopApp(root, home, port=port)
        icon = home / "trading-record.ico"
        window = webview.create_window(
            APP_NAME, html=LOADING_HTML, width=1440, height=920, min_size=(960, 640), background_color="#0F172A",
        )

        window.events.closing += lambda: may_close(app)  # returning False keeps the window open

        def focus() -> None:
            try:
                window.restore()
                window.show()
            except Exception:  # noqa: BLE001
                log.exception("focus failed")

        app.focus_callback = focus

        def boot() -> None:
            # A page swap issued before the loading page finished is lost (blank window in the
            # 2026-12-16 failure-path test), so wait for the first load before any swap.
            window.events.loaded.wait(15)  # upper bound only; source: TIMING_SOURCE
            try:
                app.bind()
                instance.publish(app.port, app.token)  # before the slow load: a 2nd launch can focus us
                app.load()
            except DesktopAppError as exc:
                if app.closing:
                    return
                log.error("startup failed: %s", exc)
                window.load_html(error_html(str(exc), log_path))
                return
            except Exception as exc:  # noqa: BLE001
                if app.closing:
                    return
                log.exception("startup crashed")
                window.load_html(error_html(f"未預期的錯誤：{exc}", log_path))
                return
            if app.closing:  # the Owner closed the window while data was loading
                return
            # pywebview drops a URL fragment in load_url; desktop.js turns ?start= into the hash.
            target = app.url + ("?start=" + quote(start_path, safe="") if start_path else "")
            window.load_url(target)
            log.info("window loading %s", target)

        try:
            webview.start(
                boot, gui="edgechromium", private_mode=False, storage_path=str(home / "webview"),
                icon=str(icon) if icon.is_file() else None,
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("window failed")
            message_box(f"無法開啟桌面視窗（WebView2）：{exc}\n\n紀錄檔：{log_path}")
            return 1
        finally:
            app.shutdown()
        return 0
    finally:
        instance.release()


# --------------------------------------------------------------------------------------------
# Icon (pure Python PNG-in-ICO; no image library needed) and install


def _png(width: int, height: int, rgba: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + rgba[y * width * 4:(y + 1) * width * 4] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _render_icon(size: int) -> bytes:
    """Rounded dark tile with three rising candles, supersampled 4x."""

    ss = 4
    big = size * ss
    # (x0, x1, body_y0, body_y1, wick_y0, wick_y1, colour) in a 0..1 unit square
    candles = [
        (0.20, 0.34, 0.52, 0.72, 0.44, 0.80, (239, 68, 68)),
        (0.43, 0.57, 0.38, 0.62, 0.30, 0.70, (34, 197, 94)),
        (0.66, 0.80, 0.22, 0.48, 0.14, 0.56, (34, 197, 94)),
    ]
    bg, radius = (15, 23, 42), 0.2
    out = bytearray(size * size * 4)
    for y in range(size):
        for x in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    u = (x * ss + sx + 0.5) / big
                    v = (y * ss + sy + 0.5) / big
                    cu, cv = min(max(u, radius), 1 - radius), min(max(v, radius), 1 - radius)
                    if (u - cu) ** 2 + (v - cv) ** 2 > radius ** 2:
                        continue
                    colour = bg
                    for x0, x1, b0, b1, w0, w1, c in candles:
                        mid = (x0 + x1) / 2
                        if (x0 <= u <= x1 and b0 <= v <= b1) or (abs(u - mid) <= 0.012 and w0 <= v <= w1):
                            colour = c
                    acc[0] += colour[0]; acc[1] += colour[1]; acc[2] += colour[2]; acc[3] += 255
            n = ss * ss
            covered = acc[3] // 255
            i = (y * size + x) * 4
            if covered:
                out[i:i + 4] = bytes((acc[0] // covered, acc[1] // covered, acc[2] // covered, acc[3] // n))
    return _png(size, size, bytes(out))


def write_icon(path: Path, sizes: tuple[int, ...] = (256, 48, 32, 16)) -> Path:
    images = [_render_icon(size) for size in sizes]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    for size, data in zip(sizes, images):
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + entries + b"".join(images))
    return path


RUNTIME_REQUIREMENTS = ("pywebview==6.2.1", "PyYAML>=6.0")


_CSIDL = {"Desktop": 0x0010, "Programs": 0x0002}  # CSIDL_DESKTOPDIRECTORY, CSIDL_PROGRAMS


def _special_folder(name: str) -> Path:
    """Shell folder through the Unicode API: the Desktop may be a synced folder with a non-ASCII name (no code page)."""

    import ctypes
    buffer = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.shell32.SHGetFolderPathW(None, _CSIDL[name], None, 0, buffer) != 0:
        raise DesktopAppError(f"cannot resolve the {name} folder")
    return Path(buffer.value)


def create_shortcut(link: Path, target: Path, arguments: str, workdir: Path, icon: Path) -> None:
    def q(value: object) -> str:
        return "'" + str(value).replace("'", "''") + "'"
    script = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(" + q(link) + ");"
        f"$s.TargetPath={q(target)};$s.Arguments={q(arguments)};$s.WorkingDirectory={q(workdir)};"
        f"$s.IconLocation={q(str(icon) + ',0')};$s.Description={q('Trading Record 交易紀錄')};$s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)


def install(root: Path, *, desktop: Path | None = None, start_menu: Path | None = None) -> dict[str, Any]:
    """One-time setup by an Agent: runtime venv, icon, shortcuts. Safe to re-run."""

    if os.name != "nt":
        raise DesktopAppError("the desktop app installer supports Windows only")
    root = root.resolve()
    home = app_home()
    runtime = home / "runtime"
    python = runtime / "Scripts" / "python.exe"
    if not python.is_file():
        subprocess.run([sys.executable, "-m", "venv", str(runtime)], check=True)
    subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "-q", *RUNTIME_REQUIREMENTS], check=True)
    site = Path(subprocess.run([str(python), "-c", "import sysconfig;print(sysconfig.get_paths()['purelib'])"],
                               capture_output=True, text=True, check=True).stdout.strip())
    (site / "trading_record_root.pth").write_text(str(root) + "\n", encoding="utf-8")
    subprocess.run([str(python), "-c", "import webview, trading_os.desktop_app"], check=True, cwd=str(home))
    icon = write_icon(home / "trading-record.ico")
    pythonw = runtime / "Scripts" / "pythonw.exe"
    arguments = f'-m trading_os.desktop_app run --root "{root}"'
    desktop = desktop or _special_folder("Desktop")
    start_menu = start_menu or (_special_folder("Programs"))
    links = []
    for folder in (desktop, start_menu):
        link = folder / f"{APP_NAME}.lnk"
        create_shortcut(link, pythonw, arguments, root, icon)
        links.append(str(link))
    return {"home": str(home), "runtime_python": str(pythonw), "icon": str(icon), "shortcuts": links, "root": str(root)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m trading_os.desktop_app", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "install", "snapshot"):
        p = sub.add_parser(name)
        p.add_argument("--root", type=Path, default=default_root())
        if name == "run":
            p.add_argument("--port", type=int, default=DEFAULT_PORT)
            p.add_argument("--start-path", default="", help="open this page first, e.g. '#/insights' (acceptance screenshots)")
    args = parser.parse_args(argv)
    if args.command == "run":
        return run(args.root, port=args.port, start_path=args.start_path)
    if args.command == "install":
        print(json.dumps(install(args.root), ensure_ascii=False, indent=2))
        return 0
    store = SnapshotStore(app_home())
    snapshot = prepare_snapshot(args.root.resolve(), store)
    print(json.dumps(snapshot.to_json(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
