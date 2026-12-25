"""Register one trade from the desktop app, without an Agent.

Source: Allen, 2026-12-25 - "if I only want to log one record, let me do it in the app and ask an
Agent later for the review". Before that the app was read-only.

This module adds no second writer. It turns a short form into the intake the existing paths
already accept and calls them:

* BACKTEST: ``backtest_registration`` preview, then ``backtest_publish``;
* LIVE: ``registration_packet`` preview, then ``registration_executor.execute_registration``;
  a new Vest fill is first added with ``vest_ledger`` (Vest has no API; Allen, 2026-11-24).

The flow is always form -> read-only preview -> Owner confirms -> publish and read back from
origin/main. The review is never written here: a registered trade stays in the review queue.

Two halves:

* ``RegistrationDesk`` runs inside the app. It keeps a private worktree under the app home at
  origin/main, so the Owner's checkout is never written to while another agent uses it.
* ``python -m trading_os.desktop_registration`` is the worker. It runs from that worktree with the
  base Python, because the registration test lane needs pytest, which the app runtime lacks.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Mapping

from .oslock import os_file_lock

SOURCE = "Allen, 2026-12-25: register directly in the app"
AGENT_ID = "trading-record-desktop-app"
KINDS = {"backtest", "live_pending", "live_vest"}
IMAGE_SIGNATURES = {".png": b"\x89PNG\r\n\x1a\n", ".jpg": b"\xff\xd8\xff", ".webp": b"RIFF"}
# Author's defaults for this feature (Claude, 2026-12-25), not external limits; change them freely.
MAX_IMAGES = 8
MAX_BODY_BYTES = 60 * 1024 * 1024
WORKER_TIMEOUT_SECONDS = 1200
SAME_FILL_SECONDS = 300  # same instrument and direction entered this close together: ask first
SAME_PRICE_SECONDS = 24 * 3600  # same entry price and size within a day: maybe the wrong time zone
CREATE_NO_WINDOW = 0x08000000

log = logging.getLogger("trading_os.desktop_app")


class DeskError(ValueError):
    """A problem explained to the Owner in plain words."""


# --------------------------------------------------------------------------------------------
# Form -> intake


def _text(form: Mapping[str, Any], key: str, label: str, *, required: bool = True) -> str:
    value = str(form.get(key) or "").strip()
    if required and not value:
        raise DeskError(f"請填「{label}」。")
    return value


def _number(form: Mapping[str, Any], key: str, label: str, *, required: bool = True,
            positive: bool = True) -> Decimal | None:
    raw = str(form.get(key) if form.get(key) is not None else "").replace(",", "").strip()
    if not raw:
        if required:
            raise DeskError(f"請填「{label}」。")
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise DeskError(f"「{label}」要填數字，現在是「{raw}」。") from exc
    if not value.is_finite() or (positive and value <= 0):
        raise DeskError(f"「{label}」要大於 0。")
    return value


def _fee(form: Mapping[str, Any], key: str, label: str) -> Decimal:
    value = _number(form, key, label, positive=False)
    if value < 0:
        raise DeskError(f"「{label}」不用加負號，請填 0 或正數。")
    return value


def _offset(form: Mapping[str, Any]) -> float:
    value = float(_number(form, "utc_offset", "時區", positive=False))
    if not -12 <= value <= 14:
        raise DeskError("時區要在 UTC-12 到 UTC+14 之間。")
    return value


def _local_time(form: Mapping[str, Any], key: str, label: str, *, required: bool = True) -> datetime | None:
    raw = _text(form, key, label, required=required)
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise DeskError(f"「{label}」的時間格式不對。") from exc
    if value.tzinfo is not None:
        raise DeskError(f"「{label}」請填圖上顯示的時間，時區另外選。")
    return value.replace(tzinfo=timezone(timedelta(hours=_offset(form))))


def _direction(form: Mapping[str, Any]) -> str:
    value = _text(form, "direction", "方向")
    if value not in {"long", "short"}:
        raise DeskError("方向只能是做多或做空。")
    return value


def _plan(direction: str, entry: Decimal, stop: Decimal | None, target: Decimal | None) -> None:
    sign = 1 if direction == "long" else -1
    side = "做多" if sign > 0 else "做空"
    if stop is not None and (entry - stop) * sign <= 0:
        raise DeskError(f"{side}的停損應該在進場價的{'下方' if sign > 0 else '上方'}，請檢查方向或價格。")
    if target is not None and (target - entry) * sign <= 0:
        raise DeskError(f"{side}的目標應該在進場價的{'上方' if sign > 0 else '下方'}，請檢查方向或價格。")


def active_strategies(root: Path) -> list[dict[str, str]]:
    from .registry import load_registry, usable_rule_versions

    rows = []
    for item in load_registry(root).get("strategies", []):
        versions = usable_rule_versions(root, item) if item.get("status") == "active" else []
        if versions:
            rows.append({"strategy_id": item["strategy_id"], "name": item.get("display_name") or item["strategy_id"],
                         "rule_version": versions[-1]})
    return rows


def _strategy(root: Path, form: Mapping[str, Any]) -> dict[str, str] | None:
    wanted = _text(form, "strategy_id", "策略", required=False)
    if not wanted:
        return None
    found = next((item for item in active_strategies(root) if item["strategy_id"] == wanted), None)
    if found is None:
        raise DeskError("這個策略目前不能用，請重新選一個。")
    return found


def backtest_intake(root: Path, form: Mapping[str, Any], images: list[Mapping[str, str]]) -> dict[str, Any]:
    direction = _direction(form)
    entry = _number(form, "entry", "進場價")
    stop = _number(form, "stop", "停損價", required=False)
    target = _number(form, "target", "目標價", required=False)
    _plan(direction, entry, stop, target)
    strategy = _strategy(root, form)
    entry_at = _local_time(form, "entry_at", "進場時間", required=False)
    roles = [item["role"] for item in images]
    if roles.count("entry_chart") != 1:
        raise DeskError("請放一張進場圖。")

    def price(value: Decimal | None) -> dict[str, Any]:
        return {"value": None if value is None else str(value),
                "provenance": "unknown" if value is None else "owner_explicit", "evidence_ref": None}

    intake: dict[str, Any] = {
        "schema_version": "backtest-chart-intake.v1", "mode": "BACKTEST", "source_method": "tradingview_replay",
        "strategy": ({"strategy_id": strategy["strategy_id"], "rule_version": strategy["rule_version"]} if strategy
                     else {"strategy_id": None, "rule_version": None, "unattributed": True}),
        "direction": direction,
        "owner_verbatim": _text(form, "note", "一句話說明"),
        "instrument": _text(form, "instrument", "商品").upper(),
        "simulated_entry_at": entry_at.isoformat() if entry_at else None,
        "images": [{"role": item["role"], "ref": item["ref"]} for item in images],
        "prices": {"entry": price(entry), "stop": price(stop), "target": price(target)},
    }
    for key in ("timeframe_context", "timeframe_trigger"):
        value = _text(form, key, key, required=False)
        if value:
            intake[key] = value
    exit_price = _number(form, "exit_price", "出場價", required=False)
    if exit_price is not None:
        if "exit_chart" not in roles:
            raise DeskError("有填出場價就要放一張出場圖，這筆才會計入勝率。")
        closed = _local_time(form, "exit_at", "出場時間")
        if entry_at and closed <= entry_at:
            raise DeskError("出場時間要晚於進場時間。")
        intake["exit"] = {"price": str(exit_price), "closed_at": closed.isoformat()}
        if stop is None:
            intake["exit"]["realized_r"] = str(_number(form, "realized_r", "實際 R（沒有停損價時要自己填）", positive=False))
    elif "exit_chart" in roles or _text(form, "exit_at", "出場時間", required=False):
        raise DeskError("有出場圖或出場時間，但沒有填出場價。")
    if form.get("distinct_from"):
        intake["distinct_from"] = [str(item) for item in form["distinct_from"]]
    return intake


def vest_row(form: Mapping[str, Any], shas: list[str]) -> dict[str, Any]:
    from .vest_ledger import build_row

    if not shas:
        raise DeskError("Vest 的成交要放至少一張成交截圖當證據（Allen 2026-11-24 定的規則）。")
    direction = _direction(form)
    entry_at, exit_at = _local_time(form, "entry_at", "進場時間"), _local_time(form, "exit_at", "出場時間")
    if exit_at <= entry_at:
        raise DeskError("出場時間要晚於進場時間。")
    return build_row(
        account=_text(form, "account", "帳戶"), instrument=_text(form, "instrument", "商品"), direction=direction,
        entry_price=_number(form, "entry", "成交進場價"), size=_number(form, "size", "數量"),
        entry_time_local=entry_at.strftime("%Y-%m-%d %H:%M:%S"), utc_offset_hours=_offset(form),
        open_fee=_fee(form, "open_fee", "開倉手續費"), leverage=_number(form, "leverage", "槓桿"),
        evidence_sha256=shas, exit_price=_number(form, "exit_price", "成交出場價"),
        exit_time_local=exit_at.strftime("%Y-%m-%d %H:%M:%S"),
        close_fee=_fee(form, "close_fee", "平倉手續費"),
        net_profit=_number(form, "net_profit", "已實現損益", positive=False),
        initial_stop_loss=_number(form, "stop", "原始停損", required=False),
        initial_take_profit=_number(form, "target", "目標價", required=False),
    )


def live_intake(root: Path, form: Mapping[str, Any], images: list[Mapping[str, str]],
                provider: str, lifecycle: Mapping[str, Any]) -> dict[str, Any]:
    from .live_chart_plan import measure_r

    direction = str(lifecycle["direction"]).lower()
    entry = Decimal(str(lifecycle["entry_price"]))
    stop = _number(form, "stop", "原始停損", required=False)
    target = _number(form, "target", "目標價", required=False)
    closed = bool(lifecycle.get("is_closed"))
    if stop is None and form.get("stop_unknown") is not True:
        raise DeskError("請填進場時的原始停損；真的不記得就勾「不記得」。")
    _plan(direction, entry, stop, target)
    note = _text(form, "note", "一句話說明")
    measured = (measure_r(direction, entry, stop, target, lifecycle.get("weighted_exit_price") if closed else None)
                if stop is not None else {})
    planned = measured.get("planned_rr") if target is not None else None
    environment = _text(form, "environment", "帳戶類型", required=False) or "unknown"
    if environment not in {"prop_challenge", "real_account", "unknown"}:
        raise DeskError("帳戶類型不對，請重新選。")

    def known(value: Decimal | None) -> float | str:
        return "unknown" if value is None else float(value)

    capture: dict[str, Any] = {
        "intended_entry": known(_number(form, "planned_entry", "計畫進場價", required=False)),
        "stop_loss": known(stop), "take_profit": known(target),
        "planned_rr": "unknown" if planned is None else round(float(planned), 3),
        "timeframe_context": _text(form, "timeframe_context", "大週期", required=False) or "unknown",
        "timeframe_trigger": _text(form, "timeframe_trigger", "進場週期", required=False) or "unknown",
        "market_context": "unknown", "thesis": note, "execution_environment": environment,
        "outcome_known_at_recording": "true" if closed else "false",
        "setup_tags": [], "confirmation_tags": [], "chart_refs": [],
    }
    if closed:
        if stop is not None:
            capture.update(realized_r=round(float(measured["realized_r"]), 3),
                           realized_r_authority="deterministic_execution_calculation")
        else:
            capture.update(realized_r=float(_number(form, "realized_r", "實際 R（沒有停損價時要自己填）", positive=False)),
                           realized_r_authority="owner_attestation")
    strategy = _strategy(root, form)
    refs = [f"image:shot{index}" for index in range(len(images))]
    resolver: dict[str, Any] = {}
    if strategy:
        resolver["owner_attestation"] = {
            "timing": "retrospective", "setup_status": "HAS_SETUP", "primary_strategy_id": strategy["strategy_id"],
            "rationale": note, "evidence_refs": refs, "confluences": [], "entry_triggers": [],
        }
    return {
        "schema": "registration-intake.v1", "provider": provider,
        "provider_lifecycle_id": str(lifecycle["open_id"]), "transport_mode": "same_agent",
        "canonical_capture": capture, "owner_recollection": {"verbatim_text": note},
        "owner_judgment": {"original_sl_unavailable_confirmed": True} if stop is None else {},
        "agent_observation": {}, "agent_assessment": {},
        "agreed_facts": ["Owner entered and confirmed these values in the desktop app."], "unresolved_facts": [],
        "resolver_input": resolver,
        "images": [{
            "alias": f"shot{index}", "path": item["path"], "category": "review", "timing": "post_trade",
            "type": "provider_execution_artifact" if item["role"] == "fill" else "chart_snapshot",
            "provenance": {"capture_mode": "original_capture"},
        } for index, item in enumerate(images)],
    }


# --------------------------------------------------------------------------------------------
# Worker (runs in the private worktree, always at origin/main)


def _git(root: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if check and done.returncode:
        raise DeskError(f"git {args[0]} 失敗：{(done.stderr or done.stdout).strip()[-600:]}")
    return done.stdout.strip()


def _fmt(value: Any, suffix: str = "") -> str:
    if value is None or value == "unknown":
        return "不知道"
    return format(Decimal(str(value)).normalize(), "f") + suffix


def _preview_backtest(root: Path, request: Mapping[str, Any]) -> dict[str, Any]:
    from .backtest_registration import preview_backtest_registration

    form = request["form"]
    intake = backtest_intake(root, form, request["images"])
    preview = preview_backtest_registration(root, intake, image_base=root)
    if preview["status"] == "ALREADY_REGISTERED":
        raise DeskError(f"這組圖已經登記過了，編號 {preview['existing_trade_no']}。")
    result = preview["content"].get("exit")
    prices = preview["content"]["intake"]["prices"]
    strategy = _strategy(root, form)
    planned = preview.get("planned_rr_from_chart")
    if planned is None and prices["stop"]["value"] and prices["target"]["value"]:
        entry, stop, target = (Decimal(str(prices[k]["value"])) for k in ("entry", "stop", "target"))
        planned = round(abs(target - entry) / abs(entry - stop), 3)
    return {
        "digest": preview["preview_digest"], "duplicates": preview["possible_duplicates"]
        if preview["status"] == "POSSIBLE_DUPLICATE" else [],
        "headline_r": result["realized_r"] if result else None,
        "summary": [
            ["類型", "回測"], ["編號", preview["expected_trade_no"]], ["商品", intake["instrument"]],
            ["方向", "做多" if intake["direction"] == "long" else "做空"],
            ["策略", strategy["name"] if strategy else "先不歸類"],
            ["進場／停損／目標", " / ".join(_fmt(prices[k]["value"]) for k in ("entry", "stop", "target"))],
            ["計畫 RR", _fmt(planned)],
            ["出場", _fmt(result["exit_price"]) if result else "還沒出場（先不計入勝率）"],
            ["實際結果", _fmt(result["realized_r"], " R") if result else "尚無"],
            ["你的說明", intake["owner_verbatim"]], ["圖片", f"{len(request['images'])} 張"],
        ],
    }


def _load_lifecycle(root: Path, provider: str, open_id: str) -> dict[str, Any]:
    from .registration_packet import _load_provider_lifecycle

    return {**_load_provider_lifecycle(root, provider, open_id), "open_id": open_id}


def _vest_rows(root: Path) -> list[dict[str, Any]]:
    from .vest_ledger import LEDGER

    ledger = root / LEDGER
    lines = ledger.read_text(encoding="utf-8").splitlines() if ledger.is_file() else []
    return [json.loads(line) for line in lines if line.strip()]


def similar_vest_fills(rows: list[Mapping[str, Any]], fill: Mapping[str, Any]) -> list[str]:
    """Other fills that may be this one typed differently: the ledger id only catches exact repeats."""

    def at(item: Mapping[str, Any]) -> datetime:
        return datetime.fromisoformat(str(item["entry_time"]).replace("Z", "+00:00"))

    found = []
    for row in rows:
        other = row["lifecycle"]
        if row["open_id"] == fill["open_id"] or any(other[k] != fill[k] for k in ("instrument", "direction")):
            continue
        apart = abs((at(other) - at(fill)).total_seconds())
        same_price = all(Decimal(str(other[k])) == Decimal(str(fill[k])) for k in ("entry_price", "open_size"))
        if apart <= SAME_FILL_SECONDS or (same_price and apart <= SAME_PRICE_SECONDS):
            found.append(f"Vest {other['instrument']} {other['entry_time']} 進場 {other['entry_price']}")
    return sorted(found)


def _open_vest_duplicates(root: Path, request: Mapping[str, Any]) -> list[str]:
    """Similar fills the Owner has not yet said are different trades."""

    if request["kind"] != "live_vest":
        return []
    found = similar_vest_fills(_vest_rows(root), _vest_fill(root, request)[0]["lifecycle"])
    return [] if sorted(request["form"].get("distinct_from") or []) == found else found


def _vest_fill(root: Path, request: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """The ledger row for this form, and whether it still has to be added."""

    # Only the execution screenshot proves a fill; a chart does not (Allen, 2026-11-24).
    row = vest_row(request["form"], [item["sha256"] for item in request["images"] if item["role"] == "fill"])
    existing = next((r for r in _vest_rows(root) if r.get("open_id") == row["open_id"]), None)
    if existing and existing["lifecycle"].get("provider_lifecycle_phase") == "CLOSED":
        if existing != row:
            raise DeskError("這筆 Vest 成交已經在帳本裡，但數字或截圖和現在填的不一樣。請改從「待登記的成交」選它。")
        return row, False  # an earlier attempt stored the fill but did not finish the registration
    return row, True


def _live_target(root: Path, request: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    if request["kind"] == "live_vest":
        from .vest_ledger import upsert_row

        row, missing = _vest_fill(root, request)
        if missing:
            upsert_row(root, row)  # preview: the worktree is reset before the next job, nothing is committed
        return "vest", _load_lifecycle(root, "vest", row["open_id"])
    provider, _, open_id = _text(request["form"], "fill", "要登記的成交").partition(":")
    if provider not in {"propw", "vest"} or not open_id:
        raise DeskError("請選一筆要登記的成交。")
    return provider, _load_lifecycle(root, provider, open_id)


def _live_preview(root: Path, request: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    from .registration_packet import build_registration_intake, prepare_confirmation_preview

    provider, lifecycle = _live_target(root, request)
    intake = live_intake(root, request["form"], request["images"], provider, lifecycle)
    packet, files = build_registration_intake(root, intake, image_base=root)
    preview = prepare_confirmation_preview(root, packet, source_main_sha=_git(root, "rev-parse", "HEAD"), image_files=files)
    return preview, intake, lifecycle


def _preview_live(root: Path, request: Mapping[str, Any]) -> dict[str, Any]:
    preview, intake, fill = _live_preview(root, request)
    capture = intake["canonical_capture"]
    strategy = _strategy(root, request["form"])
    closed = bool(fill.get("is_closed"))
    warnings = []
    if request["kind"] == "live_vest":
        sign = 1 if fill["direction"] == "long" else -1
        moved = (Decimal(fill["weighted_exit_price"]) - Decimal(fill["entry_price"])) * sign * Decimal(fill["open_size"])
        if abs(moved - Decimal(fill["net_profit_sum"])) > max(Decimal("0.5"), abs(moved) * Decimal("0.02")):
            warnings.append(f"用價格和數量算出來的損益是 {moved:.2f}，和你填的 {fill['net_profit_sum']} 差很多，請再對一次截圖。")
    return {
        "digest": preview["preview_digest"], "duplicates": _open_vest_duplicates(root, request), "warnings": warnings,
        "headline_r": capture.get("realized_r"), "headline_pnl": fill.get("net_profit_sum") if closed else None,
        "summary": [
            ["類型", "實盤 · " + ("Vest" if fill.get("provider") == "vest" else "PropW")], ["商品", fill["instrument"]],
            ["方向", "做多" if str(fill["direction"]).lower() == "long" else "做空"],
            ["策略", strategy["name"] if strategy else "先不歸類"],
            ["成交進場", f"{_fmt(fill['entry_price'])}（{fill['entry_time']}）"],
            ["成交出場", f"{_fmt(fill['weighted_exit_price'])}（{fill['exit_time']}）" if closed else "還沒出場"],
            ["原始停損／目標", f"{_fmt(capture['stop_loss'])} / {_fmt(capture['take_profit'])}"],
            ["計畫 RR", _fmt(capture["planned_rr"])],
            ["實際結果", _fmt(capture["realized_r"], " R") if closed else "尚無"],
            ["已實現損益", _fmt(fill["net_profit_sum"]) if closed else "尚無"],
            ["你的說明", capture["thesis"]], ["圖片", f"{len(request['images'])} 張"],
        ],
    }


def _publish_vest_fill(root: Path, request: Mapping[str, Any]) -> None:
    """The executor registers fills that are already on origin/main, so a new fill goes first.

    The projections go into the same commit: they pin the Vest ledger, so main stays consistent
    even if the registration that follows fails."""

    from .projections import refresh_projections
    from .registration_census import write_census
    from .vest_ledger import LEDGER, upsert_row

    row, missing = _vest_fill(root, request)
    if not missing:
        return
    upsert_row(root, row)
    write_census(root, "vest")
    refresh_projections(root)
    _git(root, "add", "-A", "--", LEDGER.as_posix(), "provider-ledgers", "exports")
    lifecycle = row["lifecycle"]
    _git(root, "commit", "-m", f"Record Vest {lifecycle['instrument']} {lifecycle['direction']} fill")
    _git(root, "push", "origin", "HEAD:refs/heads/main")  # no --force: a moved main is rejected
    _git(root, "fetch", "--no-tags", "origin", "main")
    if _git(root, "rev-parse", "origin/main") != _git(root, "rev-parse", "HEAD"):
        raise DeskError("成交已送出，但從 GitHub 讀回來對不上，先不要重試，請找 Agent 看。")


CHANGED = "預覽之後資料有變動，所以沒有登記。請重新按一次預覽再確認。"


def _publish(root: Path, request: Mapping[str, Any]) -> dict[str, Any]:
    form, digest, confirmed_at = request["form"], request["digest"], request["confirmed_at"]
    if request["kind"] == "backtest":
        from .backtest_publish import publish_backtest_registration

        if _preview_backtest(root, request)["digest"] != digest:
            raise DeskError(CHANGED)
        approval = {"confirmed_in_app": True, "confirmed_at": confirmed_at, "agent_id": AGENT_ID,
                    "owner_statement": f"App 內按下確認登記。說明：{form['note']}"}
        if form.get("distinct_from"):
            approval["distinct_from_confirmed"] = list(form["distinct_from"])
        done = publish_backtest_registration(root, backtest_intake(root, form, request["images"]),
                                             preview_digest=digest, approval=approval)
        return {"trade_no": done["trade_no"], "trade_id": done["trade_id"], "commit": done["git_commit"]}

    if _live_preview(root, request)[0]["preview_digest"] != digest or _open_vest_duplicates(root, request):
        raise DeskError(CHANGED)
    _git(root, "checkout", "--", "provider-ledgers")  # drop the preview copy of the fill
    if request["kind"] == "live_vest":
        _publish_vest_fill(root, request)
        try:
            return _publish_live(root, request)
        except Exception as exc:
            logging.exception("registration failed after the fill was stored")
            raise DeskError("成交已經存進帳本，但登記還沒完成。可以直接再按一次預覽重試，"
                            f"或之後從「待登記的成交」選它，不會重複記。原因：{str(exc)[-700:]}") from exc
    return _publish_live(root, request)


def _publish_live(root: Path, request: Mapping[str, Any]) -> dict[str, Any]:
    from .registration_executor import execute_registration

    digest, confirmed_at = request["digest"], request["confirmed_at"]
    _, intake, _ = _live_preview(root, request)
    path = Path(request["case_dir"]) / "registration-executor-input.v2.json"
    path.write_text(json.dumps({
        "schema_version": "registration-executor-input.v2", "registration_intake": intake,
        "owner_confirmation": {"status": "confirmed", "confirmed_at": confirmed_at, "preview_digest": digest},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    done = execute_registration(root, path)
    return {"trade_no": done.get("trade_no"), "trade_id": done.get("trade_id"), "commit": _git(root, "rev-parse", "origin/main")}


def run_worker(root: Path, action: str, request: Mapping[str, Any]) -> dict[str, Any]:
    if action == "publish":
        return _publish(root, request)
    return (_preview_backtest if request["kind"] == "backtest" else _preview_live)(root, request)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"Desktop registration worker ({SOURCE})")
    parser.add_argument("action", choices=("preview", "publish"))
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        request = json.loads(args.request.read_text(encoding="utf-8"))
        # Held for the worker's whole life, so a reopened app sees that this worker still runs.
        with os_file_lock(args.result.parent / WORKER_LOCK, STILL_RUNNING, error=DeskError, attempts=20):
            payload = {"ok": True, "result": run_worker(Path.cwd(), args.action, request)}
    except DeskError as exc:
        payload = {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - reported to the Owner; the full text is in the log
        logging.exception("registration worker failed")
        payload = {"ok": False, "error": f"系統檢查沒有通過，所以沒有完成登記。原因：{str(exc)[-900:]}"}
    args.result.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return 0 if payload["ok"] else 1


# --------------------------------------------------------------------------------------------
# App side


WORKER_LOCK = "worker.lock"
STILL_RUNNING = "上一次的登記還在背景進行，請等幾分鐘再試。"


def _kill_tree(process: subprocess.Popen) -> None:
    """Stop our own worker and the git/pytest children it started; a lone kill leaves those running."""

    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False,
                       creationflags=CREATE_NO_WINDOW)
    process.kill()
    process.wait()


def worker_python() -> Path:
    """The base interpreter behind the app's venv; it is the one the Agents' test lane uses."""

    base = Path(getattr(sys, "_base_executable", "") or sys.executable)
    return base.with_name("python.exe") if os.name == "nt" else base


def pending_fills(root: Path) -> list[dict[str, Any]]:
    from .registration_census import build_census, select_candidates

    rows = []
    for provider in ("propw", "vest"):
        if not (root / "provider-ledgers" / provider / "normalized" / "trade-lifecycles.jsonl").is_file():
            continue
        for item in select_candidates(build_census(root, provider)):
            fill = _load_lifecycle(root, provider, item["open_id"])
            if fill.get("normalization_status") != "ok":  # e.g. an open Vest fill: not registrable yet
                continue
            rows.append({
                "id": f"{provider}:{item['open_id']}", "provider": provider, "closed": bool(fill.get("is_closed")),
                **{key: fill.get(key) for key in ("instrument", "direction", "entry_time", "exit_time", "entry_price",
                                                  "weighted_exit_price", "net_profit_sum")},
                "stop": fill.get("initial_stop_loss"), "target": fill.get("initial_take_profit"),
            })
    return sorted(rows, key=lambda row: str(row["entry_time"]), reverse=True)


class RegistrationDesk:
    def __init__(self, root: Path, home: Path) -> None:
        self.root = Path(root)
        self.worktree = Path(home) / "registration"
        self.jobs_dir = Path(home) / "registration-jobs"
        self._lock = threading.Lock()
        self._job: dict[str, Any] = {"state": "idle"}
        self._request: dict[str, Any] | None = None

    # -- read side
    def options(self) -> dict[str, Any]:
        return {"strategies": active_strategies(self.root), "fills": pending_fills(self.root)}

    def job(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._job)

    # -- commands
    def preview(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        kind, form, images = payload.get("kind"), payload.get("form"), payload.get("images") or []
        if kind not in KINDS or not isinstance(form, Mapping) or not isinstance(images, list):
            raise DeskError("表單內容不完整，請重新整理後再試。")
        files = decode_images(images)
        return self._start("preview", lambda job_id: self._run_preview(job_id, kind, dict(form), files))

    def publish(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            ready = self._job.get("state") == "previewed" and self._job.get("id") == payload.get("preview_id")
            if not ready or self._request is None:
                raise DeskError("這份預覽已經失效，請重新預覽。")
            if self._job["result"].get("duplicates"):
                raise DeskError("請先確認這筆和相似的紀錄不是同一筆。")
            request = {**self._request, "digest": self._job["result"]["digest"],
                       "confirmed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        return self._start("publish", lambda job_id: self._run_publish(job_id, request))

    def discard(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """The Owner went back to edit or closed a finished result: do not show it again."""

        with self._lock:
            if self._job.get("state") == "running":
                raise DeskError("上一個動作還在進行，請等它完成。")
            self._job = {"state": "idle"}
        return self.job()

    def publishing(self) -> bool:
        job = self.job()
        return job.get("state") == "running" and job.get("action") == "publish"

    # -- jobs
    def _start(self, action: str, run: Callable[[str], None]) -> dict[str, Any]:
        with self._lock:
            if self._job.get("state") == "running":
                raise DeskError("上一個動作還在進行，請等它完成。")
            job_id = uuid.uuid4().hex
            self._job = {"state": "running", "action": action, "id": job_id, "stage": "準備最新資料"}
        threading.Thread(target=self._guard, args=(job_id, run), name=f"desktop-registration-{action}", daemon=True).start()
        return self.job()

    def _set(self, job_id: str, **changes: Any) -> None:
        with self._lock:
            if self._job.get("id") == job_id:
                self._job.update(changes)

    def _guard(self, job_id: str, run: Callable[[str], None]) -> None:
        try:
            run(job_id)
        except DeskError as exc:
            self._set(job_id, state="failed", error=str(exc))
        except Exception as exc:  # noqa: BLE001 - shown to the Owner, logged in full
            log.exception("registration job failed")
            self._set(job_id, state="failed", error=f"登記沒有完成：{exc}")

    def _run_preview(self, job_id: str, kind: str, form: dict[str, Any], files: list[dict[str, Any]]) -> None:
        self._prepare_worktree(job_id)
        intake_root = self.worktree / "registration-intake"
        if self._request:  # the previous, never confirmed preview of this window
            shutil.rmtree(self._request["case_dir"], ignore_errors=True)
        case = intake_root / f"app-{datetime.now():%Y%m%d-%H%M%S}-{job_id[:6]}"
        case.mkdir(parents=True)
        images = []
        for index, item in enumerate(files):
            path = case / f"{index + 1}-{item['role']}{item['suffix']}"
            path.write_bytes(item["data"])
            images.append({"role": item["role"], "ref": path.relative_to(self.worktree).as_posix(), "path": str(path),
                           "sha256": hashlib.sha256(item["data"]).hexdigest()})
        self._request = {"kind": kind, "form": form, "images": images, "case_dir": str(case)}
        self._set(job_id, stage="檢查資料並計算 RR")
        self._set(job_id, result=self._worker("preview", self._request), state="previewed", stage="等你確認")

    def _run_publish(self, job_id: str, request: dict[str, Any]) -> None:
        self._prepare_worktree(job_id)
        self._set(job_id, stage="寫入、測試並上傳")
        try:
            result = self._worker("publish", request)
        except DeskError:
            self._update_checkout()  # a Vest fill may be stored already: list it as pending
            raise
        result["shown_here"], result["note"] = self._update_checkout()
        shutil.rmtree(request["case_dir"], ignore_errors=True)  # originals now live in the canonical evidence store
        self._request = None
        self._set(job_id, result=result, state="done", stage="完成")

    def _worker(self, action: str, request: Mapping[str, Any]) -> dict[str, Any]:
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        request_path, result_path = self.jobs_dir / "request.json", self.jobs_dir / "result.json"
        request_path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        result_path.unlink(missing_ok=True)
        env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"}}
        env.update(PYTHONUTF8="1", GIT_TERMINAL_PROMPT="0")
        with (self.jobs_dir / f"{action}.log").open("w", encoding="utf-8") as output:
            process = subprocess.Popen(
                [str(worker_python()), "-m", "trading_os.desktop_registration", action,
                 "--request", str(request_path), "--result", str(result_path)],
                cwd=self.worktree, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            try:
                process.wait(WORKER_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired as exc:
                _kill_tree(process)
                raise DeskError("超過 20 分鐘還沒完成，已停止。請找 Agent 確認這筆有沒有登記成功，先不要重試。") from exc
        try:
            payload = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DeskError(f"登記程式沒有回應，細節在 {self.jobs_dir / (action + '.log')}") from exc
        if not payload["ok"]:
            raise DeskError(payload["error"])
        return payload["result"]

    def _prepare_worktree(self, job_id: str) -> None:
        """A checkout only this app uses, reset to origin/main before every job."""

        with os_file_lock(self.jobs_dir / WORKER_LOCK, STILL_RUNNING, error=DeskError, attempts=20):
            pass  # a worker from an earlier window may still be writing there
        try:
            _git(self.root, "fetch", "--no-tags", "origin", "main")
        except DeskError as exc:
            raise DeskError(f"連不到 GitHub，所以還不能登記。{exc}") from exc
        if not (self.worktree / ".git").is_file():
            self._set(job_id, stage="第一次使用，建立登記用的資料夾（約一分鐘）")
            if self.worktree.exists():
                raise DeskError(f"{self.worktree} 已經存在但不是登記用的資料夾，請找 Agent 看。")
            # --force only covers our own path being registered but deleted from disk.
            _git(self.root, "worktree", "add", "--force", "--detach", str(self.worktree), "origin/main")
            return
        # Safe to discard: only the worker writes here, and anything it finished is on origin/main.
        _git(self.worktree, "checkout", "--detach", "--force", "origin/main")
        _git(self.worktree, "clean", "-fd")  # keeps ignored registration-intake/ uploads

    def _update_checkout(self) -> tuple[bool, str]:
        """Bring the shown data up to date, but only when nobody's work can be affected."""

        if _git(self.root, "branch", "--show-current", check=False) != "main":
            return False, "已登記成功。本機資料夾目前在別的工作分支，等它回到主線，這筆才會出現在 App。"
        if _git(self.root, "status", "--porcelain", "--untracked-files=no", check=False):
            return False, "已登記成功。本機資料夾有其他還沒存的修改，等它處理完，這筆才會出現在 App。"
        try:
            _git(self.root, "merge", "--ff-only", "origin/main")
        except DeskError:
            return False, "已登記成功，但本機資料夾沒辦法自動更新，請找 Agent 更新後才會出現在 App。"
        return True, "已登記成功，大約半分鐘後會出現在 App。"


def decode_images(images: list[Any]) -> list[dict[str, Any]]:
    if len(images) > MAX_IMAGES:
        raise DeskError(f"一次最多 {MAX_IMAGES} 張圖。")
    files, seen = [], set()
    for item in images:
        role = item.get("role") if isinstance(item, Mapping) else None
        if role not in {"entry_chart", "exit_chart", "chart", "fill"}:
            raise DeskError("圖片用途不對，請重新選圖。")
        try:
            data = base64.b64decode(str(item.get("data", "")), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise DeskError("有一張圖讀不出來，請重新選。") from exc
        suffix = next((s for s, magic in IMAGE_SIGNATURES.items() if data.startswith(magic)), None)
        if suffix is None or (suffix == ".webp" and data[8:12] != b"WEBP"):
            raise DeskError("圖片只支援 PNG、JPG、WebP。")
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen:
            raise DeskError("同一張圖放了兩次，請換掉其中一張。")
        seen.add(digest)
        files.append({"role": role, "suffix": suffix, "data": data})
    return files


if __name__ == "__main__":
    raise SystemExit(main())
