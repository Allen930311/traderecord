"""Desktop viewer (trading_os.desktop_app): headless tests, no GUI and no private data."""

from __future__ import annotations

import hashlib
import json
import socket
import struct
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from trading_os import desktop_app
from trading_os.desktop_app import (
    DesktopApp,
    IncompleteProjectionError,
    SnapshotStore,
    _copy_verified_view,
    bind_loopback,
    make_desktop_handler,
    prepare_snapshot,
    write_icon,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_view(directory: Path, *, data: dict | None = None) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    files = {
        "index.html": "<!doctype html><html><body><div id=app></div><script src=\"app.js\"></script></body></html>",
        "style.css": "body{}",
        "app.js": "console.log(1)",
        "trade-view-data.json": json.dumps(data or {"generated_at": "2026-12-16T00:00:00Z", "provider_sync_recency": {"status": "recorded"}}),
    }
    manifest = {"analytics_artifact_digest": "a" * 64}
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8")
        manifest[desktop_app.VIEW_FILES[name]] = hashlib.sha256((directory / name).read_bytes()).hexdigest()
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def _fake_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write_view(root / desktop_app.TRADE_VIEW_DIR)
    (root / "canonical" / "lifecycle").mkdir(parents=True)
    (root / "canonical" / "lifecycle" / "current.json").write_text("{}", encoding="utf-8")
    (root / "canonical" / "evidence" / "artifacts").mkdir(parents=True)
    return root


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def no_git(monkeypatch):
    monkeypatch.setattr(desktop_app, "git_state", lambda root: {"head": "abc", "branch": "main", "ahead_of_origin_main": 0, "behind_origin_main": 0})


def test_icon_is_a_valid_multi_size_ico(tmp_path):
    path = write_icon(tmp_path / "app.ico", sizes=(32, 16))
    data = path.read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind, count) == (0, 1, 2)
    width, _h, _c, _r, _planes, _bpp, size, offset = struct.unpack("<BBBBHHII", data[6:22])
    assert width == 32
    assert data[offset:offset + 8] == b"\x89PNG\r\n\x1a\n"
    assert offset + size <= len(data)


def test_copy_rejects_a_half_written_trade_view(tmp_path):
    source = tmp_path / "view"
    _write_view(source)
    _copy_verified_view(source, tmp_path / "ok")
    (source / "app.js").write_text("changed mid-refresh", encoding="utf-8")
    with pytest.raises(IncompleteProjectionError):
        _copy_verified_view(source, tmp_path / "bad")


def test_current_projection_is_copied_with_status_bar_and_repo_untouched(tmp_path, monkeypatch, no_git):
    root = _fake_root(tmp_path)
    before = _tree(root)
    monkeypatch.setattr(desktop_app, "stale_reasons", lambda root: [])
    snapshot = prepare_snapshot(root, SnapshotStore(tmp_path / "home"))
    assert snapshot.mode == "projection"
    assert snapshot.directory.parent == tmp_path / "home" / "snapshots"
    assert '<script src="desktop.js"></script>' in (snapshot.directory / "index.html").read_text(encoding="utf-8")
    assert json.dumps(snapshot.snapshot_id) in (snapshot.directory / "desktop.js").read_text(encoding="utf-8")
    assert _tree(root) == before
    assert SnapshotStore(tmp_path / "home").last_good().snapshot_id == snapshot.snapshot_id


def test_stale_projection_rebuilds_privately_never_in_the_repo(tmp_path, monkeypatch, no_git):
    root = _fake_root(tmp_path)
    before = _tree(root)
    home = tmp_path / "home"
    calls = {}
    monkeypatch.setattr(desktop_app, "stale_reasons", lambda root: ["trade_view.provider_sync_recency"])

    def analytics(root_arg, *, output_dir, performance_path, source_commit):
        calls["analytics"] = (output_dir, performance_path)

    def health(root_arg, *, output_dir, analytics_path):
        calls["health"] = (output_dir, analytics_path)

    def view(root_arg, *, output_dir, analytics_path, health_path):
        calls["view"] = (output_dir, analytics_path, health_path)
        _write_view(output_dir)

    monkeypatch.setattr(desktop_app, "refresh_analytics", analytics)
    monkeypatch.setattr(desktop_app, "refresh_health", health)
    monkeypatch.setattr(desktop_app, "build_trade_view", view)
    snapshot = prepare_snapshot(root, SnapshotStore(home))
    assert snapshot.mode == "local_rebuild"
    assert snapshot.stale_reasons == ["trade_view.provider_sync_recency"]
    for paths in calls.values():
        for path in paths:
            assert home in Path(path).parents, path
    assert _tree(root) == before
    assert not list((home / "rebuild").iterdir())  # work dir cleaned


def test_stale_waits_for_an_agent_refresh_before_rebuilding(tmp_path, monkeypatch, no_git):
    root = _fake_root(tmp_path)
    answers = iter([["analytics.canonical_lifecycle_events_sha256"], []])
    monkeypatch.setattr(desktop_app, "stale_reasons", lambda root: next(answers))
    monkeypatch.setattr(desktop_app.SnapshotStore, "from_private_rebuild", lambda *a, **k: pytest.fail("rebuilt too early"))
    settled = []
    snapshot = prepare_snapshot(root, SnapshotStore(tmp_path / "home"), settle=lambda: settled.append(1) or True)
    assert settled == [1]
    assert snapshot.mode == "projection"


def test_port_conflict_falls_back_to_a_free_loopback_port():
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen()
    taken = holder.getsockname()[1]
    try:
        from http.server import BaseHTTPRequestHandler
        server = bind_loopback(BaseHTTPRequestHandler, taken)
        try:
            host, port = server.server_address
            assert host == "127.0.0.1"
            assert port != taken
        finally:
            server.server_close()
    finally:
        holder.close()


def _get(url: str, host: str | None = None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, headers={"Host": host} if host else {})
    return opener.open(request, timeout=5)


def test_server_guards_host_token_and_evidence_path(tmp_path, monkeypatch, no_git):
    root = _fake_root(tmp_path)
    monkeypatch.setattr(desktop_app, "stale_reasons", lambda root: [])
    app = DesktopApp(root, tmp_path / "home", port=0)
    focused = []
    app.focus_callback = lambda: focused.append(1)
    app.start()
    try:
        base = app.url
        response = _get(base + "index.html")
        assert response.status == 200
        assert response.headers["Cache-Control"] == "no-store"
        status = json.load(_get(base + "__desktop/status"))
        assert status["snapshot"]["mode"] == "projection"
        assert status["source_label"].startswith("已驗證")
        for url, host, code in (
            (base + "__desktop/status", "attacker.example", 403),
            (base + "__desktop/focus?token=wrong", None, 403),
            (base + "evidence/..%2f..%2fcanonical%2flifecycle%2fcurrent.json", None, 404),
        ):
            with pytest.raises(urllib.error.HTTPError) as err:
                _get(url, host)
            assert err.value.code == code
        assert _get(base + f"__desktop/focus?token={app.token}").status == 200
    finally:
        app.shutdown()
    for _ in range(50):
        if focused:
            break
        import time
        time.sleep(0.02)
    assert focused == [1]
    with pytest.raises(OSError):
        _get(base + "index.html")


@pytest.mark.skipif(not (REPO_ROOT / "exports" / "operational" / "analytics" / "current.json").is_file(), reason="needs the private corpus")
def test_refresh_analytics_performance_path_keeps_repo_performance_md(tmp_path):
    from trading_os.operational_analytics import refresh_analytics

    before = (REPO_ROOT / "PERFORMANCE.md").read_bytes()
    refresh_analytics(REPO_ROOT, output_dir=tmp_path / "analytics", performance_path=tmp_path / "PERFORMANCE.md",
                      source_commit="test", generated_at="2026-01-01T00:00:00Z")
    assert (REPO_ROOT / "PERFORMANCE.md").read_bytes() == before
    assert (tmp_path / "PERFORMANCE.md").is_file()


def test_fingerprint_sees_a_new_provider_bill_file(tmp_path):
    root = _fake_root(tmp_path)
    bills = root / "provider-ledgers" / "propw" / "raw" / "bill-events"
    bills.mkdir(parents=True)
    before = desktop_app.fingerprint(root)
    (bills / "2026-12-16.json").write_text("{}", encoding="utf-8")
    assert desktop_app.fingerprint(root) != before


def test_failed_refresh_stops_claiming_verified(tmp_path, monkeypatch, no_git):
    root = _fake_root(tmp_path)
    monkeypatch.setattr(desktop_app, "stale_reasons", lambda root: [])
    app = DesktopApp(root, tmp_path / "home", port=0)
    assert app.refresh(wait_for_agent=False)
    assert app.status()["source_label"].startswith("已驗證")

    def boom(*a, **k):
        raise desktop_app.DesktopAppError("mid-write")

    monkeypatch.setattr(desktop_app, "prepare_snapshot", boom)
    assert not app.refresh(wait_for_agent=False)
    status = app.status()
    assert status["serving_last_good"] is True
    assert not status["source_label"].startswith("已驗證")
    assert "mid-write" in status["last_error"]


def test_shutdown_before_serving_does_not_hang_and_is_idempotent(tmp_path):
    app = DesktopApp(tmp_path, tmp_path / "home", port=0)
    app.shutdown()
    app.shutdown()
    with pytest.raises(desktop_app.DesktopAppError):
        app.bind()  # closed while starting: refuses to serve


def test_relative_home_override_is_resolved(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TRADING_RECORD_DESKTOP_HOME", "rel-home")
    assert desktop_app.app_home() == (tmp_path / "rel-home").resolve()
