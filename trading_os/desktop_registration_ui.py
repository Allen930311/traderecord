"""The desktop app's registration page (Allen, 2026-12-25: register directly in the app).

Appended to ``desktop.js``, so the public/committed Trade View never shows a form it cannot submit.
Presentation only: RR and R come back from the Python preview, they are not computed here.
"""

REGISTER_JS = r"""
(function () {
  "use strict";
  var view = window.TradingRecordView;
  if (!view) return;
  var esc = view.esc;
  var form = { kind: "backtest", values: { utc_offset: "8" }, images: {} };
  var options = null, optionsError = "", job = { state: "idle" }, timer = null, root = null;
  var KINDS = [["backtest", "回測"], ["live_pending", "實盤：已同步的成交"], ["live_vest", "實盤：Vest 新成交"]];
  var STEPS = { preview: ["準備最新資料", "檢查資料並計算 RR"], publish: ["準備最新資料", "寫入、測試並上傳"] };

  function here() { return location.hash.indexOf("#/register") === 0 && root && root.isConnected; }
  function val(name) { var v = form.values[name]; return v === undefined || v === null ? "" : v; }
  function field(name, label, o) {
    o = o || {};
    var id = "reg-" + name, attrs = ' id="' + id + '" data-field="' + name + '"', control;
    if (o.choices) control = '<select' + attrs + '>' + o.choices.map(function (c) { return '<option value="' + esc(c[0]).replace("—", "") + '"' + (String(val(name)) === String(c[0]) ? " selected" : "") + '>' + esc(c[1]) + '</option>'; }).join("") + '</select>';
    else if (o.area) control = '<textarea' + attrs + ' placeholder="' + (o.placeholder || "") + '">' + (val(name) ? esc(val(name)) : "") + '</textarea>';
    else control = '<input' + attrs + ' type="' + (o.type || "text") + '"' + (o.type === "datetime-local" ? ' step="1"' : '') + (o.number ? ' inputmode="decimal"' : '') + ' autocomplete="off" placeholder="' + (o.placeholder || "") + '" value="' + (val(name) ? esc(val(name)) : "") + '">';
    return '<div class="field' + (o.wide ? " wide" : "") + '"><label for="' + id + '">' + label + (o.optional ? '<span class="hint">　可不填</span>' : '') + '</label>' + control + (o.hint ? '<span class="hint">' + o.hint + '</span>' : '') + '</div>';
  }
  function strategies() { return [["", "先不歸類"]].concat(options.strategies.map(function (s) { return [s.strategy_id, s.name]; })); }
  var DIRECTIONS = [["", "請選"], ["long", "做多"], ["short", "做空"]];
  function zones() { return [["8", "台北時間 UTC+8"], ["0", "UTC"], ["-4", "紐約夏令 UTC-4"], ["-5", "紐約冬令 UTC-5"]]; }
  function drop(role, label) {
    var list = form.images[role] || [];
    return '<div class="field"><span class="label">' + label + '</span><div class="drop" data-drop="' + role + '" tabindex="0" role="button" aria-label="' + label + '">' +
      (list.length ? '<div class="drop-list">' + list.map(function (i, n) { return '<figure><img src="' + i.url + '" alt="' + esc(i.name) + '"><button type="button" class="drop-remove" data-remove="' + role + ':' + n + '" aria-label="移除這張圖">移除</button></figure>'; }).join("") + '</div>' : '點一下選圖，或拖進來<br>也可以點一下框再按 Ctrl+V 貼上') + '</div></div>';
  }
  function card(title, body, note) { return '<section class="section"><div class="card"><div class="section-heading"><div><h2>' + title + '</h2>' + (note ? '<p>' + note + '</p>' : '') + '</div></div>' + body + '</div></section>'; }
  function grid(items) { return '<div class="form-grid">' + items.join("") + '</div>'; }
  function noteField() { return field("note", "一句話說明", { area: true, wide: true, placeholder: "例如：依計畫進場，後來打到停損", hint: "會照原文保存，之後復盤時 Agent 會看到。" }); }
  function pickedFill() { return options.fills.filter(function (f) { return f.id === val("fill"); })[0] || null; }

  function backtestForm() {
    return card("這筆交易", grid([
      field("instrument", "商品", { placeholder: "NAS100" }), field("direction", "方向", { choices: DIRECTIONS }), field("strategy_id", "策略", { choices: strategies() }),
      field("entry", "進場價", { number: true }), field("stop", "停損價", { number: true, optional: true }), field("target", "目標價", { number: true, optional: true }),
      field("entry_at", "進場時間", { type: "datetime-local", optional: true }), field("utc_offset", "圖上的時區", { choices: zones() }), noteField(), drop("entry_chart", "進場圖")])) +
      card("結果", grid([field("exit_price", "出場價", { number: true, optional: true }), field("exit_at", "出場時間", { type: "datetime-local", optional: true }),
        field("realized_r", "實際 R", { number: true, optional: true, hint: "有停損價時會自動算，不用填。" }), drop("exit_chart", "出場圖")]), "還沒出場可以整區不填，這筆就先不計入勝率。");
  }
  function planFields(vest) {
    return [field("stop", "進場時的原始停損", { number: true, hint: "不是後來移動過的停損。" }), field("target", "目標價", { number: true, optional: true }), field("planned_entry", "計畫進場價", { number: true, optional: true }),
      '<div class="field"><span class="label">停損真的不記得</span><label class="check"><input type="checkbox" data-field="stop_unknown"' + (form.values.stop_unknown ? " checked" : "") + '> 不記得，我自己填 R</label></div>',
      field("realized_r", "實際 R", { number: true, optional: true, hint: "有停損價時會自動算，不用填。" }), field("strategy_id", "策略", { choices: strategies() }),
      field("environment", "帳戶類型", { choices: [["prop_challenge", "考試／挑戰帳戶"], ["real_account", "真實資金"], ["unknown", "不確定"]] }), noteField(), drop("chart", "圖表" + (vest ? "" : "（可不放）"))];
  }
  function pendingForm() {
    if (!options.fills.length) return card("沒有待登記的成交", '<p class="hero-note">已同步的實盤成交都登記完了。如果是 Vest 的新交易，請改選上面的「實盤：Vest 新成交」。</p>');
    var list = [["", "請選一筆"]].concat(options.fills.map(function (f) { return [f.id, (f.provider === "vest" ? "Vest" : "PropW") + " · " + f.instrument + " " + (String(f.direction).toLowerCase() === "long" ? "做多" : "做空") + " · " + String(f.entry_time).replace("T", " ").replace("Z", " UTC") + (f.closed ? " · 損益 " + f.net_profit_sum : " · 持倉中")]; }));
    return card("選一筆成交", grid([field("fill", "待登記的成交", { choices: list, wide: true, hint: "成交價、時間和損益會直接用交易所的紀錄，不用重打。" })])) + (pickedFill() ? card("你的計畫", grid(planFields(false))) : "");
  }
  function vestForm() {
    return card("成交紀錄", grid([field("instrument", "商品", { placeholder: "NQ" }), field("direction", "方向", { choices: DIRECTIONS }), field("size", "數量", { number: true }),
      field("entry", "成交進場價", { number: true }), field("entry_at", "進場時間", { type: "datetime-local" }), field("open_fee", "開倉手續費", { number: true }),
      field("exit_price", "成交出場價", { number: true }), field("exit_at", "出場時間", { type: "datetime-local" }), field("close_fee", "平倉手續費", { number: true }),
      field("net_profit", "已實現損益", { number: true, hint: "照 Vest 頁面填，賠錢加負號。" }), field("leverage", "槓桿", { number: true }), field("account", "帳戶"), field("utc_offset", "頁面時區", { choices: zones() }),
      drop("fill", "Vest 成交截圖（必放）")]), "照 Vest 成交頁面上的數字填。只能登記已經平倉的交易。") + card("你的計畫", grid(planFields(true)));
  }
  function previewCard() {
    var r = job.result, value = r.headline_pnl !== null && r.headline_pnl !== undefined ? r.headline_pnl : r.headline_r;
    var tone = value === null || value === undefined ? "" : Number(value) > 0 ? "profit" : Number(value) < 0 ? "loss" : "";
    var sign = Number(value) > 0 ? "+" : "";
    var head = value === null || value === undefined ? '' : '<div class="hero-value ' + tone + '">' + sign + esc(Number(value)) + '<span class="unit">' + (value === r.headline_pnl ? "已實現損益" : "R") + '</span></div>';
    var facts = '<dl class="facts" style="margin-top:18px">' + r.summary.map(function (x) { return '<div' + (String(x[1]).length > 60 ? ' class="long"' : '') + '><dt>' + esc(x[0]) + '</dt><dd>' + esc(x[1]) + '</dd></div>'; }).join("") + '</dl>';
    var warn = (r.warnings || []).map(function (w) { return '<div class="notice" style="margin-top:16px">' + esc(w) + '</div>'; }).join("");
    var twice = (r.duplicates || []).length;
    if (twice) warn += '<div class="notice" style="margin-top:16px">和已登記的 ' + esc(r.duplicates.join("、")) + ' 很像（商品和方向相同，價位或時間接近）。如果是同一筆就不要再登記。</div>';
    return card("確認內容", head + facts + warn + '<div class="form-actions">' + (twice ? '<button type="button" class="btn primary" data-act="distinct">不是同一筆，繼續</button>' : '<button type="button" class="btn primary" data-act="publish">確認登記</button>') + '<button type="button" class="btn" data-act="back">回去改</button></div>', "還沒有存。按下確認才會正式登記。");
  }
  function runningCard() {
    var steps = STEPS[job.action], at = steps.indexOf(job.stage); if (at < 0) at = 0;
    return card(job.action === "publish" ? "登記中" : "檢查中", '<ol class="steps" aria-live="polite">' + steps.map(function (s, i) { return '<li class="' + (i < at ? "done" : i === at ? "now" : "") + '">' + (i < at ? "完成　" : i === at ? "進行中　" : "") + esc(i === at ? job.stage : s) + '</li>'; }).join("") + '</ol>', job.action === "publish" ? "通常要一到三分鐘。可以先去看別的頁面，但不要關掉 App。" : "");
  }
  function doneCard() {
    var r = job.result, ask = "請幫我復盤 " + r.trade_no;
    return card(esc(r.trade_no) + " 登記完成", '<p>' + esc(r.note) + '</p><p class="hero-note">復盤還沒做。要復盤時，把這句話貼給 Agent：「' + esc(ask) + '」</p><div class="form-actions"><button type="button" class="btn primary" data-act="copy" data-text="' + esc(ask) + '">複製這句話</button><button type="button" class="btn" data-act="again">再登記一筆</button></div>');
  }
  function draw() {
    if (!here()) return;
    var html = '<header class="page-header"><div><h1 class="page-title">登記交易</h1><p class="page-subtitle">只記錄這筆交易。復盤之後再找 Agent 做。</p></div></header>';
    if (optionsError) html += '<div class="notice">' + esc(optionsError) + '</div>';
    else if (!options) html += '<p class="hero-note">讀取策略和待登記的成交…</p>';
    else if (job.state === "running") html += runningCard();
    else if (job.state === "previewed") html += previewCard();
    else if (job.state === "done") html += doneCard();
    else {
      html += '<div class="segmented" role="group" aria-label="登記種類">' + KINDS.map(function (k) { return '<button type="button" data-kind="' + k[0] + '" aria-pressed="' + (form.kind === k[0]) + '" class="' + (form.kind === k[0] ? "active" : "") + '">' + k[1] + (k[0] === "live_pending" ? " " + options.fills.length : "") + '</button>'; }).join("") + '</div>';
      html += form.kind === "backtest" ? backtestForm() : form.kind === "live_vest" ? vestForm() : pendingForm();
      html += '<div class="form-actions">' + (form.kind !== "live_pending" || pickedFill() ? '<button type="button" class="btn primary" data-act="preview">預覽</button>' : '') + '<span class="form-error" role="alert">' + (job.state === "failed" ? esc(job.error) : "") + '</span></div>';
    }
    root.innerHTML = html;
  }
  function post(path, payload) {
    return fetch("/__desktop/registration/" + path, { method: "POST", headers: { "Content-Type": "application/json", "X-Desktop-Token": options.token }, body: JSON.stringify(payload) }).then(function (r) {
      return r.json().catch(function () { return { error: "App 沒有接受這次送出，請重新開啟 App。" }; });
    }).catch(function () { return { error: "App 沒有回應，請重新開啟 App。" }; }).then(apply);
  }
  // The app keeps the last preview/result; without this it would come back on the next visit.
  function dismiss() { job = { state: "idle" }; draw(); return post("discard", {}); }
  function apply(next) {
    var before = JSON.stringify(job);
    job = next.error && !next.state ? { state: "failed", error: next.error } : next;
    if (JSON.stringify(job) !== before) { draw(); if (job.state === "failed" && here()) { var e = root.querySelector(".form-error"); if (e) e.scrollIntoView({ block: "center" }); } else if (job.state !== "running" && here()) window.scrollTo(0, 0); }
    clearTimeout(timer);
    if (job.state === "running") timer = setTimeout(watch, 1000);
  }
  function watch() { fetch("/__desktop/registration/job", { cache: "no-store" }).then(function (r) { return r.json(); }).then(apply).catch(function () { timer = setTimeout(watch, 3000); }); }
  function load() {
    fetch("/__desktop/registration/options", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (o) {
      if (o.error) { optionsError = o.error; draw(); return; }
      optionsError = ""; options = o; draw(); if (o.job.state !== "idle") apply(o.job);
    }).catch(function () { optionsError = "讀不到登記需要的資料，請重新開啟 App。"; draw(); });
  }
  var ROLES = { backtest: ["entry_chart", "exit_chart"], live_pending: ["chart"], live_vest: ["fill", "chart"] };
  function addFiles(role, files) {
    Array.prototype.forEach.call(files, function (file) {
      if (!/^image\/(png|jpeg|webp)$/.test(file.type)) { apply({ error: "圖片只支援 PNG、JPG、WebP。" }); return; }
      var reader = new FileReader();
      reader.onload = function () {
        var item = { name: file.name || "貼上的圖片", url: reader.result, data: String(reader.result).split(",")[1] };
        form.images[role] = form.kind === "backtest" ? [item] : (form.images[role] || []).concat(item); draw();
      };
      reader.readAsDataURL(file);
    });
  }
  function submit() {
    var images = [];
    ROLES[form.kind].forEach(function (role) { (form.images[role] || []).forEach(function (i) { images.push({ role: role, data: i.data }); }); });
    post("preview", { kind: form.kind, form: form.values, images: images });
  }
  document.addEventListener("input", function (e) {
    var name = here() && e.target.getAttribute && e.target.getAttribute("data-field"); if (!name) return;
    form.values[name] = e.target.type === "checkbox" ? e.target.checked : e.target.value;
    delete form.values.distinct_from;
    if (name === "fill") { var f = pickedFill(); form.values.stop = f && f.stop || ""; form.values.target = f && f.target || ""; draw(); }
  });
  document.addEventListener("click", function (e) {
    if (!here()) return;
    var t = e.target.closest("[data-kind],[data-act],[data-remove],[data-drop]"); if (!t || !root.contains(t)) return;
    if (t.hasAttribute("data-kind")) { var next = t.getAttribute("data-kind"); if (next !== form.kind) { form.kind = next; form.images = {}; form.values = { utc_offset: "8" }; if (next !== "backtest") form.values.environment = "prop_challenge"; if (next === "live_vest") { form.values.account = "Account 01"; form.values.leverage = "50"; } dismiss(); } return; }
    if (t.hasAttribute("data-remove")) { var p = t.getAttribute("data-remove").split(":"); form.images[p[0]].splice(Number(p[1]), 1); draw(); return; }
    if (t.hasAttribute("data-drop")) { t.focus(); pick(t.getAttribute("data-drop")); return; }
    var act = t.getAttribute("data-act");
    if (act === "preview") submit();
    else if (act === "publish") { t.disabled = true; post("publish", { preview_id: job.id }); }
    else if (act === "distinct") { form.values.distinct_from = job.result.duplicates; submit(); }
    else if (act === "back") dismiss();
    else if (act === "again") { form.images = {}; form.values = { utc_offset: "8" }; form.kind = "backtest"; dismiss().then(load); }
    else if (act === "copy" && navigator.clipboard) navigator.clipboard.writeText(t.getAttribute("data-text")).then(function () { t.textContent = "已複製"; });
  });
  function pick(role) { var input = document.createElement("input"); input.type = "file"; input.accept = "image/png,image/jpeg,image/webp"; input.multiple = form.kind !== "backtest"; input.onchange = function () { addFiles(role, input.files); }; input.click(); }
  document.addEventListener("keydown", function (e) { var d = here() && e.target.getAttribute && e.target.getAttribute("data-drop"); if (d && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); pick(d); } });
  document.addEventListener("paste", function (e) {
    if (!here() || !options || !e.clipboardData || !e.clipboardData.files.length) return;
    var active = document.activeElement && document.activeElement.getAttribute("data-drop"), roles = ROLES[form.kind];
    addFiles(active || roles.filter(function (r) { return !(form.images[r] || []).length; })[0] || roles[roles.length - 1], e.clipboardData.files); e.preventDefault();
  });
  ["dragover", "dragleave", "drop"].forEach(function (type) { document.addEventListener(type, function (e) {
    if (!here()) return; e.preventDefault(); var d = e.target.closest && e.target.closest("[data-drop]"); if (!d) return;
    d.classList.toggle("over", type === "dragover"); if (type === "drop") addFiles(d.getAttribute("data-drop"), e.dataTransfer.files);
  }); });
  view.register("register", { label: "登記交易", render: function (element) { root = element; if (!options || job.state === "idle" || job.state === "failed") load(); draw(); } });
})();
"""
