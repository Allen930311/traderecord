"""Registering one trade from the desktop app: form checks, job rules and the POST guard."""

from __future__ import annotations

import base64
import http.client
import json
import os
import subprocess
import sys
import time
from decimal import Decimal

import pytest

from trading_os import desktop_app, desktop_registration as desk
from trading_os.desktop_app import DesktopApp
from trading_os.desktop_registration import DeskError, RegistrationDesk
from test_desktop_app import _fake_root

PNG = b"\x89PNG\r\n\x1a\n"


@pytest.fixture(autouse=True)
def strategies(monkeypatch):
    monkeypatch.setattr(desk, "active_strategies",
                        lambda root: [{"strategy_id": "s1", "name": "S1", "rule_version": "v2"}])


def _image(role="entry_chart", body=b"x"):
    return {"role": role, "data": base64.b64encode(PNG + body).decode()}


def _backtest(**changes):
    return {"direction": "long", "instrument": "nq", "entry": "100", "stop": "90", "target": "130", "note": "retest",
            "strategy_id": "s1", "utc_offset": "8", "entry_at": "2026-12-01T10:00", "exit_at": "2026-12-01T12:00",
            "exit_price": "120", **changes}


CHARTS = [{"role": "entry_chart", "ref": "a.png"}, {"role": "exit_chart", "ref": "b.png"}]


def test_backtest_form_becomes_the_existing_intake(tmp_path):
    intake = desk.backtest_intake(tmp_path, _backtest(), CHARTS)
    assert intake["mode"] == "BACKTEST" and intake["instrument"] == "NQ"
    assert intake["strategy"] == {"strategy_id": "s1", "rule_version": "v2"}
    assert intake["prices"]["stop"] == {"value": "90", "provenance": "owner_explicit", "evidence_ref": None}
    assert intake["exit"] == {"price": "120", "closed_at": "2026-12-01T12:00:00+08:00"}


def test_an_unknown_price_stays_unknown(tmp_path):
    form = _backtest(stop="", target="", realized_r="1.5", strategy_id="")
    intake = desk.backtest_intake(tmp_path, form, CHARTS)
    assert intake["prices"]["stop"] == {"value": None, "provenance": "unknown", "evidence_ref": None}
    assert intake["exit"]["realized_r"] == "1.5"
    assert intake["strategy"]["unattributed"] is True


@pytest.mark.parametrize("changes, message", [
    ({"stop": "110"}, "停損應該在進場價的下方"),
    ({"direction": "short"}, "停損應該在進場價的上方"),
    ({"entry": "abc"}, "要填數字"),
    ({"note": " "}, "一句話說明"),
    ({"exit_at": "2026-12-01T09:00"}, "晚於進場時間"),
    ({"exit_price": ""}, "沒有填出場價"),
    ({"strategy_id": "retired"}, "策略目前不能用"),
])
def test_backtest_form_mistakes_are_explained(tmp_path, changes, message):
    with pytest.raises(DeskError, match=message):
        desk.backtest_intake(tmp_path, _backtest(**changes), CHARTS)


LIFECYCLE = {"open_id": "v1", "direction": "short", "entry_price": "100", "weighted_exit_price": "80", "is_closed": True}


def test_live_r_is_computed_from_the_fill_and_the_original_stop(tmp_path):
    form = {"stop": "110", "target": "70", "note": "n", "strategy_id": "s1"}
    intake = desk.live_intake(tmp_path, form, [{"role": "fill", "path": "x.png"}], "vest", LIFECYCLE)
    capture = intake["canonical_capture"]
    assert (capture["planned_rr"], capture["realized_r"]) == (3.0, 2.0)
    assert capture["realized_r_authority"] == "deterministic_execution_calculation"
    assert intake["resolver_input"]["owner_attestation"]["timing"] == "retrospective"


def test_live_without_a_stop_needs_an_explicit_unknown(tmp_path):
    form = {"note": "n", "realized_r": "-1"}
    with pytest.raises(DeskError, match="原始停損"):
        desk.live_intake(tmp_path, form, [], "propw", LIFECYCLE)
    intake = desk.live_intake(tmp_path, {**form, "stop_unknown": True}, [], "propw", LIFECYCLE)
    assert intake["canonical_capture"]["stop_loss"] == "unknown"
    assert intake["canonical_capture"]["realized_r_authority"] == "owner_attestation"
    assert intake["owner_judgment"] == {"original_sl_unavailable_confirmed": True}


def test_a_vest_fill_needs_a_screenshot():
    with pytest.raises(DeskError, match="成交截圖"):
        desk.vest_row({}, [])


@pytest.mark.parametrize("images, message", [
    ([{"role": "entry_chart", "data": base64.b64encode(b"GIF89a").decode()}], "只支援"),
    ([{"role": "entry_chart", "data": "%%"}], "讀不出來"),
    ([{"role": "../x", "data": ""}], "圖片用途不對"),
    ([_image(), _image("exit_chart")], "同一張圖"),
    ([_image(body=bytes([n])) for n in range(desk.MAX_IMAGES + 1)], "一次最多"),
])
def test_bad_images_are_rejected(images, message):
    with pytest.raises(DeskError, match=message):
        desk.decode_images(images)


def test_publish_needs_the_current_preview_without_open_duplicates(tmp_path):
    register = RegistrationDesk(tmp_path, tmp_path / "home")
    with pytest.raises(DeskError, match="預覽已經失效"):
        register.publish({"preview_id": "x"})
    register._request = {"kind": "backtest"}
    register._job = {"state": "previewed", "id": "p1", "result": {"digest": "d", "duplicates": ["BT1"]}}
    with pytest.raises(DeskError, match="預覽已經失效"):
        register.publish({"preview_id": "other"})
    with pytest.raises(DeskError, match="不是同一筆"):
        register.publish({"preview_id": "p1"})


def test_publish_stops_when_the_data_changed_after_the_preview(tmp_path, monkeypatch):
    monkeypatch.setattr(desk, "_preview_backtest", lambda root, request: {"digest": "new"})
    with pytest.raises(DeskError, match="沒有登記"):
        desk._publish(tmp_path, {"kind": "backtest", "form": {}, "digest": "old", "confirmed_at": "t"})


@pytest.mark.parametrize("branch, status, merged", [("main", "", True), ("codex/x", "", False), ("main", " M a", False)])
def test_the_checkout_is_only_updated_on_a_clean_main(tmp_path, monkeypatch, branch, status, merged):
    calls = []

    def git(root, *args, check=True):
        calls.append(args[0])
        return {"branch": branch, "status": status}.get(args[0], "")

    monkeypatch.setattr(desk, "_git", git)
    assert RegistrationDesk(tmp_path, tmp_path / "home")._update_checkout()[0] is merged
    assert ("merge" in calls) is merged


def test_post_is_refused_without_our_origin_and_token(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_app, "git_state", lambda root: {"head": "abc", "branch": "main"})
    monkeypatch.setattr(desktop_app, "stale_reasons", lambda root: [])
    app = DesktopApp(_fake_root(tmp_path), tmp_path / "home", port=0)
    seen = []
    app.desk.preview = lambda payload: seen.append(payload) or {"state": "running"}
    app.start()
    host = app.url.split("/")[2]

    def post(path="preview", body=b"{}", **headers):
        connection = http.client.HTTPConnection(host, timeout=5)
        sent = {"Origin": f"http://{host}", "X-Desktop-Token": app.form_token, "Content-Length": str(len(body)), **headers}
        connection.request("POST", f"/__desktop/registration/{path}", body=body,
                           headers={k: v for k, v in sent.items() if v is not None})
        status = connection.getresponse().status
        connection.close()
        return status

    try:
        assert post(**{"X-Desktop-Token": "wrong"}) == 403
        assert post(**{"X-Desktop-Token": None}) == 403
        assert post(Origin="http://attacker.example") == 403
        assert post(Origin=None) == 403
        assert post(Host="attacker.example") == 403
        assert post(path="other") == 404
        assert post(body=b"", **{"Content-Length": str(desk.MAX_BODY_BYTES + 1)}) == 413
        assert post(body=b"[1]") == 400
        assert seen == []
        assert post(body=json.dumps({"kind": "backtest"}).encode()) == 200
        assert seen == [{"kind": "backtest"}]
    finally:
        app.shutdown()


def test_the_page_is_not_reloaded_while_a_form_is_open():
    assert 'location.hash.indexOf("#/register") === 0' in desktop_app.DESKTOP_JS
    assert "&& !filling" in desktop_app.DESKTOP_JS


VEST = {"direction": "long", "instrument": "NQ", "size": "2", "entry": "100", "stop": "90", "utc_offset": "8",
        "entry_at": "2026-12-01T10:00:00", "exit_at": "2026-12-01T12:00:00", "exit_price": "120", "open_fee": "0",
        "close_fee": "1", "net_profit": "40", "leverage": "50", "account": "Account 01"}


def _vest_request(*roles, **changes):
    return {"kind": "live_vest", "form": {**VEST, **changes},
            "images": [{"role": role, "sha256": f"{n:064x}"} for n, role in enumerate(roles)]}


def test_only_the_fill_screenshot_is_fill_evidence(tmp_path):
    with pytest.raises(DeskError, match="成交截圖"):
        desk._vest_fill(tmp_path, _vest_request("chart"))
    row, missing = desk._vest_fill(tmp_path, _vest_request("chart", "fill"))
    assert missing and row["lifecycle"]["evidence_sha256"] == [f"{1:064x}"]


@pytest.mark.parametrize("fee", ["open_fee", "close_fee"])
def test_a_negative_fee_is_rejected(fee):
    with pytest.raises(DeskError, match="不用加負號"):
        desk.vest_row({**VEST, fee: "-1"}, ["0" * 64])


@pytest.mark.parametrize("changes, similar", [
    ({"entry_at": "2026-12-01T10:00:30", "entry": "100.5"}, True),
    ({"utc_offset": "0"}, True),
    ({"entry_at": "2026-12-01T10:30:00", "entry": "101"}, False),
    ({"entry_at": "2026-12-01T10:00:30", "direction": "short"}, False),
])
def test_a_similar_vest_fill_must_be_confirmed_as_another_trade(tmp_path, changes, similar):
    from trading_os.vest_ledger import upsert_row
    upsert_row(tmp_path, desk._vest_fill(tmp_path, _vest_request("fill"))[0])
    assert desk._open_vest_duplicates(tmp_path, _vest_request("fill")) == []  # a retry of the same fill
    found = desk._open_vest_duplicates(tmp_path, _vest_request("fill", **changes))
    assert bool(found) is similar
    assert desk._open_vest_duplicates(tmp_path, _vest_request("fill", **changes, distinct_from=found)) == []


def test_a_failure_after_the_fill_was_stored_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(desk, "_live_preview", lambda root, request: ({"preview_digest": "d"}, {}, {}))
    monkeypatch.setattr(desk, "_open_vest_duplicates", lambda root, request: [])
    monkeypatch.setattr(desk, "_git", lambda *args, **kwargs: "")
    monkeypatch.setattr(desk, "_publish_vest_fill", lambda root, request: None)

    def broken(root, request):
        raise RuntimeError("tests failed")

    monkeypatch.setattr(desk, "_publish_live", broken)
    with pytest.raises(DeskError, match="成交已經存進帳本.*tests failed"):
        desk._publish(tmp_path, {**_vest_request("fill"), "digest": "d", "confirmed_at": "t"})


def test_going_back_forgets_the_preview_but_not_a_running_job(tmp_path):
    register = RegistrationDesk(tmp_path, tmp_path / "home")
    register._job = {"state": "previewed", "id": "p1", "result": {}}
    assert register.discard({}) == {"state": "idle"}
    register._job = {"state": "running", "action": "publish", "id": "p2"}
    with pytest.raises(DeskError, match="還在進行"):
        register.discard({})


def test_a_new_window_waits_for_the_worker_of_the_old_one(tmp_path, monkeypatch):
    monkeypatch.setattr(desk, "_git", lambda *args, **kwargs: pytest.fail("the worktree was touched"))
    register = RegistrationDesk(tmp_path, tmp_path / "home")
    with desk.os_file_lock(register.jobs_dir / desk.WORKER_LOCK, "held"):
        with pytest.raises(DeskError, match="還在背景進行"):
            register._prepare_worktree("j")


def test_a_timeout_stops_the_worker_and_its_children(tmp_path):
    marker = tmp_path / "child.txt"
    child = f"import time; time.sleep(4); open({str(marker)!r}, 'w').close()"
    process = subprocess.Popen([sys.executable, "-c",
                                f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"])
    time.sleep(1.5)
    desk._kill_tree(process)
    time.sleep(4)
    assert process.returncode is not None
    if os.name == "nt":
        assert not marker.exists()


def test_closing_asks_only_while_a_trade_is_being_registered(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(desktop_app, "confirm_box", lambda text: asked.append(text) or False)
    app = DesktopApp(_fake_root(tmp_path), tmp_path / "home", port=0)
    app.desk._job = {"state": "running", "action": "preview"}
    assert desktop_app.may_close(app) and not asked
    app.desk._job = {"state": "running", "action": "publish"}
    assert not desktop_app.may_close(app) and asked


def test_numbers_accept_thousands_separators():
    assert desk._number({"x": "12,345.75"}, "x", "價") == Decimal("12345.75")
