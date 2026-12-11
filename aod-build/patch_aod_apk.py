#!/usr/bin/env python3
"""
Patches PhoneBox stock.apk:
1. iOS-style full-screen Always-On Display (huge thin clock, date above it,
   lock-screen widget pills with live server telemetry, torch / exit buttons
   in the bottom corners — no card, the whole screen is the AOD).
2. Global zoom so everything renders bigger on a small phone display
   (root-element zoom behaves like browser page zoom: uniform, no overflow).
3. "AI Usage" section: a floating ✦ button opens a full-screen panel with
   - a usage chart with a range selector: Day -> per hour, Week -> per day,
     Month -> per day (AI-active minutes recorded locally on the phone), and
   - a Chats tab listing the sessions of every model; tapping one shows its
     conversation (same /agent/api/work + /work/conversation feeds the
     built-in Sessions widget uses).
"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import zipfile

BUILD = Path(__file__).resolve().parent
STOCK = BUILD / "stock.apk"
ORIG = BUILD / "orig"
PATCHED_APK = BUILD / "unsigned.apk"
ALIGNED_APK = BUILD / "aligned.apk"
FINAL_APK = BUILD / "phonebox-liquid-aod.apk"
KEYSTORE = Path.home() / ".config" / "PhoneBox" / "liquid-aod.jks"

# Keep native 1.0 scale so 12x6 dashboard pages fit 100% without horizontal/vertical clipping
UI_ZOOM = "1.0"

OLD_HTML = (
    '<div id="night"><div id="nClock">--:--</div><div id="nDate"></div><div id="nWx" hidden></div>'
    '<button type="button" id="nAodExit" hidden data-i18n="panel.aodExit">Exit AOD</button>\n'
    '  <button type="button" id="nTorch" hidden aria-label="Flashlight" data-i18n-aria="panel.torch">'
    '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M18 6c0 2-2 2-2 4v10a2 2 0 0 1-2 2h-4a2 2 0 0 1-2-2V10c0-2-2-2-2-4V2h12zM6 6h12M12 12v.01"/></svg></button>\n'
    '</div>'
)

# iOS-style full-screen AOD. main.js drives #nClock, #nDate, #nWx, #nAodExit and
# #nTorch by id, so those ids stay exactly as the stock panel has them.
NEW_HTML = """<div id="night">
  <div class="ios-aod-bg"></div>
  <div class="ios-aod-wrap">
    <div id="nDate" class="ios-aod-date"></div>
    <div id="nClock">--:--</div>
    <div id="nWx" hidden></div>
    <div id="nServerPills" class="ios-aod-pills">
      <span class="ios-pill" id="aodCpu">CPU --%</span>
      <span class="ios-pill" id="aodRam">RAM --%</span>
      <span class="ios-pill" id="aodTmp">TEMP --°C</span>
      <span class="ios-pill batt" id="aodBatt"><span class="pb-batt-ico"><span class="pb-batt-fill" id="aodBattFill"></span></span><span id="aodBattBolt" class="pb-bolt" hidden>⚡</span><span id="aodBattTxt">--%</span></span>
      <span class="ios-pill ok" id="aodStatus">LIVE</span>
    </div>
    <div id="aodChargeBar" class="ios-aod-charge" hidden>
      <div class="ios-aod-charge-track"><div id="aodChargeFill" class="ios-aod-charge-fill"></div></div>
      <div id="aodChargeLabel" class="ios-aod-charge-lbl">⚡ CHARGING · --%</div>
    </div>
  </div>
  <div class="ios-aod-bottom">
    <button type="button" id="nTorch" hidden aria-label="Flashlight" data-i18n-aria="panel.torch"><svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6c0 2-2 2-2 4v10a2 2 0 0 1-2 2h-4a2 2 0 0 1-2-2V10c0-2-2-2-2-4V2h12zM6 6h12M12 12v.01"/></svg></button>
    <button type="button" id="nAodExit" hidden data-i18n="panel.aodExit">Exit AOD</button>
  </div>
</div>
<script>
(function(){
  // Desk-panel behavior: a tap anywhere on the AOD exits it immediately;
  // after 3 minutes without interaction the dark AOD returns to save USB power.
  var AUTO_AOD_MS = 3 * 60 * 1000;
  var lastActivity = Date.now();
  function activity(e) {
    lastActivity = Date.now();
    var nightEl = document.getElementById('night');
    if (document.body.classList.contains('aod') && nightEl &&
        !(e && e.target && e.target.closest && e.target.closest('button'))) {
      // Call the native panel toggle directly. The hidden button route is
      // unreliable on some Android WebViews while screen pinning is active.
      if (window.phoneboxSetAod) window.phoneboxSetAod(false);
      else {
        var exit = document.getElementById('nAodExit');
        if (exit) exit.click();
      }
    }
  }
  ['pointerdown', 'touchstart', 'keydown'].forEach(function(type) {
    document.addEventListener(type, activity, { passive: true, capture: true });
  });
  setInterval(function() {
    if (!document.body.classList.contains('aod') &&
        !document.body.classList.contains('night') &&
        Date.now() - lastActivity >= AUTO_AOD_MS &&
        window.phoneboxSetAod) {
      window.phoneboxSetAod(true);
      lastActivity = Date.now();
    }
  }, 1000);
  function pad2(n){ return n < 10 ? '0' + n : '' + n; }
  function tickAod(){
    var nightEl = document.getElementById('night');
    if (!nightEl || !document.body.classList.contains('night')) return;
    var now = new Date(), s = now.getSeconds();
    var sb = document.getElementById('nSecBadge');
    if (sb) sb.textContent = ':' + pad2(s);
  }
  function pollAodStats(){
    if (!document.body.classList.contains('night')) return;
    fetch('/agent/api/state', { cache: 'no-store', headers: { 'X-PhoneBox-Panel': '1' } })
      .then(function(r){ return r.ok ? r.json() : Promise.reject(); })
      .catch(function(){ return fetch('/api/state', { cache: 'no-store' }).then(function(r){ return r.ok ? r.json() : null; }); })
      .then(function(d){
        if (!d || !d.pc) return;
        var pc = d.pc;
        var ramPct = pc.ramTotalGb ? Math.round(100 * pc.ramUsedGb / pc.ramTotalGb) : 0;
        var cEl = document.getElementById('aodCpu'), rEl = document.getElementById('aodRam'), tEl = document.getElementById('aodTmp'), sEl = document.getElementById('aodStatus');
        if (cEl) cEl.textContent = 'CPU ' + (pc.cpu != null ? pc.cpu.toFixed(0) : '0') + '%';
        if (rEl) rEl.textContent = 'RAM ' + ramPct + '%';
        if (tEl) tEl.textContent = 'TEMP ' + (pc.cpuTemp != null ? Math.round(pc.cpuTemp) : 30) + '°C';
        if (sEl) sEl.textContent = (d.host ? d.host.toUpperCase() : 'SERVER') + ' · LIVE';
      }).catch(function(){});
  }
  function pollBatteryUi(){
    var b = null;
    try { if (window.phoneboxBattery) b = window.phoneboxBattery(); } catch (_) {}
    if (!b || b.level == null || b.level < 0) return;
    var lvl = Math.max(0, Math.min(100, Math.round(Number(b.level))));
    var chg = !!(b.plugged || b.charging);
    var src = b.source ? String(b.source).toUpperCase() : (chg ? 'USB' : 'BATTERY');
    var fillCol = chg ? 'linear-gradient(90deg, #10b981, #34d399, #22d3ee)'
      : (lvl < 20 ? '#fb7185' : (lvl < 50 ? '#fbbf24' : '#34d399'));

    // Dashboard bottom-left battery pill
    var dp = document.getElementById('phoneBattPill');
    var df = document.getElementById('dashBattFill');
    var db = document.getElementById('dashBattBolt');
    var dt = document.getElementById('dashBattTxt');
    if (dp) dp.classList.toggle('charging', chg);
    if (df) { df.style.width = lvl + '%'; df.style.background = fillCol; }
    if (db) db.hidden = !chg;
    if (dt) dt.textContent = lvl + '%' + (chg ? ' · CHG' : '');

    // AOD battery pill & animated charging bar
    var ap = document.getElementById('aodBatt');
    var af = document.getElementById('aodBattFill');
    var ab = document.getElementById('aodBattBolt');
    var at = document.getElementById('aodBattTxt');
    var cb = document.getElementById('aodChargeBar');
    var cf = document.getElementById('aodChargeFill');
    var cl = document.getElementById('aodChargeLabel');
    if (ap) ap.classList.toggle('charging', chg);
    if (af) { af.style.width = lvl + '%'; af.style.background = fillCol; }
    if (ab) ab.hidden = !chg;
    if (at) at.textContent = lvl + '%';
    if (cb) cb.hidden = !chg;
    if (cf) cf.style.width = lvl + '%';
    if (cl) cl.textContent = '⚡ ' + src + ' CHARGING · ' + lvl + '%';
  }
  function pollDownloadsUi(){
    if (document.body.classList.contains('night')) return;
    fetch('/agent/api/push', { cache: 'no-store', headers: { 'X-PhoneBox-Panel': '1' } })
      .then(function(r){ return r.ok ? r.json() : null; })
      .then(function(p){
        var el = document.getElementById('pbDlPill');
        var txt = document.getElementById('pbDlTxt');
        if (!el || !txt) return;
        var raw = (p && p.items && p.items.pb_telemetry) || (p && p.pb_telemetry) || null;
        var tele = raw && raw.data ? raw.data : raw;
        var dls = (tele && tele.active_downloads) || [];
        if (!dls.length) { el.hidden = true; return; }
        var d0 = dls[0];
        var sp = d0.speed_mbps > 0 ? (d0.speed_mbps.toFixed(1) + ' MB/s') : (d0.size_mb + ' MB');
        var nm = String(d0.name || 'Download').slice(0, 18);
        var loc = d0.dest ? (' → ' + String(d0.dest).replace(/^\\/(?:home|Users)\\/[^\\/]+/, '~').slice(0, 22)) : '';
        txt.textContent = (dls.length > 1 ? (dls.length + ' DL · ') : '') + nm + loc + ' · ' + sp;
        el.hidden = false;
      }).catch(function(){});
  }
  setInterval(tickAod, 1000);
  setInterval(pollAodStats, 4000);
  setInterval(pollBatteryUi, 2000);
  setInterval(pollDownloadsUi, 1500);
  setTimeout(pollBatteryUi, 400);
  setTimeout(pollDownloadsUi, 600);
})();
</script>"""

EXTRA_AOD_CSS = """
/* ===== iOS-style full-screen AOD ===== */
#night {
  background: #000 !important;
  color: #f5f5f7 !important;
  overflow: hidden;
  font-variant-numeric: tabular-nums;
  flex-direction: column; align-items: center; justify-content: space-between;
}
/* stock `#night{display:none}` / `body.night #night{display:flex}` decide visibility */
.ios-aod-bg {
  position: absolute; inset: 0; pointer-events: none;
  background:
    radial-gradient(120% 70% at 50% 0%, rgba(38, 52, 92, 0.55) 0%, rgba(10, 12, 24, 0.0) 60%),
    radial-gradient(90% 60% at 50% 110%, rgba(24, 30, 52, 0.5) 0%, rgba(0, 0, 0, 0) 55%),
    linear-gradient(180deg, #05060d 0%, #000 100%);
}
.ios-aod-wrap {
  position: relative; z-index: 2;
  width: 100%;
  margin-top: 9vh;
  display: flex; flex-direction: column; align-items: center; gap: 1.4vh;
}
/* iOS lock screen: medium date line directly above the huge thin clock */
.ios-aod-date {
  font-size: 3.1vh !important; font-weight: 500 !important;
  color: rgba(245, 245, 247, 0.92) !important; margin-top: 0 !important;
  letter-spacing: 0.01em;
}
#nClock {
  font-size: min(21vh, calc(108vw / var(--n, 5))) !important;
  font-weight: 200 !important;
  letter-spacing: -0.02em !important;
  line-height: 1 !important;
  color: #f5f5f7 !important;
  text-shadow: 0 2px 30px rgba(0, 0, 0, 0.6);
}
#nWx {
  margin-top: 0 !important; font-size: 2.6vh !important; font-weight: 500 !important;
  color: rgba(245, 245, 247, 0.85) !important;
}
/* lock-screen widget row */
.ios-aod-pills {
  display: flex; align-items: center; justify-content: center; gap: 2.2vw; flex-wrap: wrap;
  margin-top: 2.2vh; padding: 0 6vw;
}
.ios-pill {
  padding: 1.1vh 3.4vw; border-radius: 2.4vh;
  background: rgba(255, 255, 255, 0.10);
  -webkit-backdrop-filter: blur(18px); backdrop-filter: blur(18px);
  border: 1px solid rgba(255, 255, 255, 0.14);
  color: #f5f5f7; font-size: 2.1vh; font-weight: 600; letter-spacing: 0.02em;
}
.ios-pill.ok { color: #7ee2a8; }
.ios-pill.batt { display: inline-flex; align-items: center; gap: 8px; }
.ios-pill.batt.charging {
  border-color: rgba(52, 211, 153, 0.52);
  box-shadow: 0 0 18px rgba(16, 185, 129, 0.25);
  color: #a7f3d0;
}
.ios-aod-charge {
  margin-top: 2vh; width: min(56vw, 420px);
  display: flex; flex-direction: column; align-items: center; gap: 0.9vh;
}
.ios-aod-charge-track {
  width: 100%; height: 1.15vh; border-radius: 999px; overflow: hidden;
  background: rgba(255, 255, 255, 0.10);
  border: 1px solid rgba(52, 211, 153, 0.30);
}
.ios-aod-charge-fill {
  height: 100%; border-radius: 999px; position: relative;
  background: linear-gradient(90deg, #059669, #34d399, #22d3ee, #34d399);
  background-size: 200% 100%;
  animation: pbBattWave 2s linear infinite;
  box-shadow: 0 0 14px rgba(52, 211, 153, 0.65);
  transition: width 0.6s ease;
}
.ios-aod-charge-lbl {
  font-size: 1.9vh; font-weight: 700; letter-spacing: 0.08em;
  color: #6ee7b7; text-shadow: 0 0 12px rgba(52, 211, 153, 0.45);
  animation: pbBoltPulse 1.6s ease-in-out infinite;
}
@keyframes pbBattWave {
  0% { background-position: 0% 50%; }
  100% { background-position: 200% 50%; }
}
@keyframes pbBoltPulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.72; transform: scale(1.04); }
}
.ios-aod-bottom {
  position: relative; z-index: 2;
  width: 100%; display: flex; align-items: center; justify-content: space-between;
  padding: 0 8vw 5.5vh;
}
#nTorch {
  width: 7.4vh !important; height: 7.4vh !important; border-radius: 50% !important;
  display: grid !important; place-items: center;
  background: rgba(255, 255, 255, 0.14) !important;
  -webkit-backdrop-filter: blur(18px); backdrop-filter: blur(18px);
  color: #f5f5f7 !important; font-size: 3vh;
}
#nAodExit {
  margin-top: 0 !important;
  padding: 1.5vh 4.6vw !important;
  border-radius: 999px !important;
  background: rgba(255, 255, 255, 0.14) !important;
  -webkit-backdrop-filter: blur(18px); backdrop-filter: blur(18px);
  border: 1px solid rgba(255, 255, 255, 0.16) !important;
  color: #f5f5f7 !important; font-weight: 600 !important; font-size: 2.3vh !important;
}
"""

EXTRA_SCALE_CSS = ""

# ----- AI Usage section (markup + logic, appended before </body>) -----
AI_USAGE_HTML = """
<div id="phoneBattPill" class="pb-batt-pill" aria-label="Phone battery">
  <span class="pb-batt-ico"><span class="pb-batt-fill" id="dashBattFill"></span></span>
  <span id="dashBattBolt" class="pb-bolt" hidden>⚡</span>
  <span id="dashBattTxt">--%</span>
</div>
<div id="pbDlPill" class="pb-dl-pill" hidden aria-label="Active downloads">
  <span class="pb-dl-arrow">⬇</span>
  <span id="pbDlTxt">Downloading…</span>
</div>
<button type="button" id="aiUsageFab" aria-label="AI usage">✦ AI</button>
<div id="aiUsage" hidden>
  <div class="au-head">
    <b class="au-title">✦ AI Usage &amp; Chats</b>
    <div class="au-seg" id="auSeg">
      <button type="button" data-range="day" class="on">Day · hr</button>
      <button type="button" data-range="week">Week · day</button>
      <button type="button" data-range="month">Month · day</button>
    </div>
    <div class="au-tabs" id="auTabs">
      <button type="button" data-tab="usage" class="on">Usage</button>
      <button type="button" data-tab="chats">Chats</button>
    </div>
    <button type="button" id="auClose" aria-label="Close">✕</button>
  </div>
  <div class="au-body">
    <div id="auUsagePane">
      <div id="auSummary"></div>
      <div id="auChart"></div>
      <div id="auByModel"></div>
    </div>
    <div id="auChatsPane" hidden>
      <div id="auSessList"></div>
      <div id="auConv"></div>
    </div>
  </div>
</div>
<script>
(function () {
  var LS_KEY = 'ai-usage-v1';      // { 'YYYY-MM-DD-HH': { tool: minutes } }
  var POLL_MS = 30000;
  var range = 'day', tab = 'usage', openSess = null, convTimer = 0;

  function el(id) { return document.getElementById(id); }
  function h(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function pad2(n) { return n < 10 ? '0' + n : '' + n; }
  function dayKey(d) { return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()); }
  function hourKey(d) { return dayKey(d) + '-' + pad2(d.getHours()); }

  function load() {
    try { return JSON.parse(localStorage.getItem(LS_KEY)) || {}; } catch (_) { return {}; }
  }
  function save(b) {
    // keep ~45 days of hourly buckets
    var keys = Object.keys(b).sort(), cut = keys.length - 45 * 24;
    if (cut > 0) for (var i = 0; i < cut; i++) delete b[keys[i]];
    try { localStorage.setItem(LS_KEY, JSON.stringify(b)); } catch (_) {}
  }

  function apiGet(path) {
    return fetch('/agent/api' + path, { cache: 'no-store', headers: { 'X-PhoneBox-Panel': '1' } })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(new Error('HTTP ' + r.status)); });
  }
  var lastRenderedKey = '';
  function getPushAll() {
    return apiGet('/push').then(function (p) {
      return (p && p.items) || p || {};
    }).catch(function () { return {}; });
  }
  function unwrapPushItem(items, key) {
    var raw = items && items[key];
    return raw && raw.data ? raw.data : raw;
  }
  function getPushChats() {
    return getPushAll().then(function (items) {
      return unwrapPushItem(items, 'pb_chats') || null;
    });
  }

  // record AI-active minutes: every poll where a session is busy counts for that model
  var lastPoll = Date.now();
  function poll() {
    var now = Date.now();
    var mins = Math.min(5, Math.max(0.1, (now - lastPoll) / 60000));
    lastPoll = now;
    apiGet('/work').then(function (w) {
      var sessions = (w && w.sessions) || [];
      var active = sessions.filter(function (s) {
        return s.status === 'busy' || s.status === 'shell' || s.status === 'waiting';
      });
      if (!active.length) return;
      var b = load(), k = hourKey(new Date());
      if (!b[k]) b[k] = {};
      active.forEach(function (s) {
        var tool = s.tool || 'ai';
        b[k][tool] = (b[k][tool] || 0) + mins;
      });
      save(b);
      if (!el('aiUsage').hidden && tab === 'usage') renderUsage();
    }).catch(function () {});
  }

  var TOOL_COLORS = { claude: '#d97757', codex: '#e5e7eb', cursor: '#67e8f9', opencode: '#a78bfa',
    antigravity: '#38bdf8', grok: '#f8fafc', workbuddy: '#f59e0b', vibe: '#34d399', ollama: '#94a3b8' };
  function colorFor(tool) { return TOOL_COLORS[String(tool).toLowerCase()] || '#60a5fa'; }

  // Build the series for the selected range: Day -> 24 hourly buckets of today;
  // Week -> 7 daily buckets; Month -> 30 daily buckets.
  function series() {
    var b = load(), now = new Date(), buckets = [], i, d, k;
    if (range === 'day') {
      for (i = 0; i < 24; i++) {
        d = new Date(now.getFullYear(), now.getMonth(), now.getDate(), i);
        buckets.push({ label: pad2(i), data: b[hourKey(d)] || {} });
      }
    } else {
      var days = range === 'week' ? 7 : 30;
      for (i = days - 1; i >= 0; i--) {
        d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - i);
        var prefix = dayKey(d), agg = {};
        for (k in b) if (k.indexOf(prefix) === 0) {
          for (var t in b[k]) agg[t] = (agg[t] || 0) + b[k][t];
        }
        buckets.push({ label: pad2(d.getDate()), data: agg });
      }
    }
    return buckets;
  }

  function fmtMins(m) {
    if (m < 1) return Math.round(m * 60) + 's';
    if (m < 60) return Math.round(m) + 'm';
    return (m / 60).toFixed(1) + 'h';
  }

  function renderUsage() {
    var buckets = series(), chart = el('auChart'), byModel = el('auByModel'), summary = el('auSummary');
    chart.replaceChildren(); byModel.replaceChildren(); summary.replaceChildren();
    var max = 0, totals = {}, grand = 0;
    buckets.forEach(function (bk) {
      var sum = 0;
      for (var t in bk.data) { sum += bk.data[t]; totals[t] = (totals[t] || 0) + bk.data[t]; }
      bk.sum = sum; grand += sum; if (sum > max) max = sum;
    });
    var unit = range === 'day' ? 'today, per hour' : range === 'week' ? 'last 7 days, per day' : 'last 30 days, per day';
    summary.append(h('span', null, 'AI active time: '), h('b', null, fmtMins(grand)), h('span', 'au-dim', ' · ' + unit));
    buckets.forEach(function (bk) {
      var col = h('div', 'au-col');
      var bar = h('div', 'au-bar');
      var stack = h('div', 'au-stack');
      Object.keys(bk.data).forEach(function (t) {
        var seg = h('div', 'au-seg-fill');
        seg.style.height = max ? ((bk.data[t] / max) * 100).toFixed(2) + '%' : '0%';
        seg.style.background = colorFor(t);
        seg.title = t + ' ' + fmtMins(bk.data[t]);
        stack.append(seg);
      });
      bar.append(stack);
      col.append(bar, h('span', 'au-lbl', bk.label));
      chart.append(col);
    });
    var names = Object.keys(totals).sort(function (a, b2) { return totals[b2] - totals[a]; });
    if (!names.length) byModel.append(h('p', 'au-empty', 'No AI activity recorded yet — the phone records it while this panel is open.'));
    names.forEach(function (t) {
      var row = h('div', 'au-mrow');
      var dot = h('span', 'au-dot'); dot.style.background = colorFor(t);
      row.append(dot, h('span', 'au-mname', t), h('b', null, fmtMins(totals[t])));
      byModel.append(row);
    });
  }

  function renderSessions() {
    var list = el('auSessList');
    if (!list.children.length) list.replaceChildren(h('p', 'au-empty', 'Loading sessions…'));
    Promise.all([
      apiGet('/work').catch(function () { return { sessions: [] }; }),
      getPushChats()
    ]).then(function (res) {
      var workSess = (res[0] && res[0].sessions) || [];
      var pushChats = res[1] || {};
      var pushSess = pushChats.sessions || [];
      var merged = [], seen = {};
      var pushById = {};
      pushSess.forEach(function (s) { pushById[s.id] = s; });
      workSess.forEach(function (s) {
        var ps = pushById[s.id];
        seen[s.id] = true;
        merged.push({
          id: s.id,
          tool: s.tool || (ps && ps.tool) || 'ai',
          title: (ps && ps.title) || s.title || s.name || s.id,
          status: s.status || 'ready'
        });
      });
      pushSess.forEach(function (s) {
        if (!seen[s.id]) {
          seen[s.id] = true;
          merged.push(s);
        }
      });
      list.replaceChildren();
      if (!merged.length) { list.append(h('p', 'au-empty', 'No AI sessions right now.')); return; }
      if (!openSess || !seen[openSess]) {
        openSess = merged[0].id;
        loadConv();
      }
      merged.forEach(function (s) {
        var b = h('button', 'au-sess' + (openSess === s.id ? ' on' : ''));
        b.type = 'button';
        var dot = h('span', 'au-dot'); dot.style.background = colorFor(s.tool);
        b.append(
          dot,
          h('span', 'au-mname', (s.tool || 'ai').toUpperCase() + ' · ' + (s.title || s.name || s.id)),
          h('span', 'au-dim', s.status || '')
        );
        b.addEventListener('click', function () { openSess = s.id; renderSessions(); loadConv(); });
        list.append(b);
      });
    }).catch(function () { list.replaceChildren(h('p', 'au-empty', 'Could not reach the agent.')); });
  }

  function drawMessages(box, msgs, sessId) {
    var sig = sessId + ':' + (msgs ? msgs.length : 0) + ':' + (msgs && msgs.length ? (msgs[msgs.length - 1].text || '').length : 0);
    if (sig === lastRenderedKey && box.children.length) return;
    var atBottom = (box.scrollHeight - box.scrollTop - box.clientHeight) < 80;
    var isNewSess = lastRenderedKey.split(':')[0] !== sessId;
    lastRenderedKey = sig;
    box.replaceChildren();
    if (!msgs || !msgs.length) { box.append(h('p', 'au-empty', 'No messages yet in this session.')); return; }
    msgs.forEach(function (m) {
      var msg = h('div', 'au-msg ' + (m.role === 'assistant' ? 'a' : 'u'));
      msg.append(
        h('span', 'au-who', m.role === 'user' ? 'You' : (m.model || 'AI')),
        h('div', 'au-text', m.text || '')
      );
      box.append(msg);
    });
    if (isNewSess || atBottom) box.scrollTop = box.scrollHeight;
  }

  function loadChunkedFromPush(items, sessId) {
    var pc = unwrapPushItem(items, 'pb_chats');
    if (!pc) return null;
    var sess = (pc.sessions || []).find(function (s) { return s.id === sessId; });
    if (sess && sess.chunk_keys && sess.chunk_keys.length) {
      var full = [];
      sess.chunk_keys.forEach(function (k) {
        var ch = unwrapPushItem(items, k);
        if (ch && ch.messages) full = full.concat(ch.messages);
      });
      if (full.length) return full;
    }
    var legacy = pc.conversations && pc.conversations[sessId];
    return (legacy && legacy.messages) || null;
  }

  function loadConv() {
    clearInterval(convTimer);
    lastRenderedKey = '';
    var box = el('auConv');
    if (!openSess) { box.replaceChildren(h('p', 'au-empty', 'Select a session to view chat.')); return; }
    var targetSess = openSess;
    var fetchConv = function () {
      apiGet('/work/conversation?id=' + encodeURIComponent(targetSess))
        .then(function (d) {
          if (d && d.enabled !== false && d.messages && d.messages.length) {
            drawMessages(box, d.messages, targetSess);
            return null;
          }
          return getPushAll().then(function (items) {
            var msgs = loadChunkedFromPush(items, targetSess);
            if (msgs && msgs.length) {
              drawMessages(box, msgs, targetSess);
            } else if (d && d.enabled === false) {
              box.replaceChildren(h('p', 'au-empty', 'Waiting for transcript sync…'));
            } else {
              box.replaceChildren(h('p', 'au-empty', 'No messages yet.'));
            }
          });
        })
        .catch(function () {
          return getPushAll().then(function (items) {
            var msgs = loadChunkedFromPush(items, targetSess);
            if (msgs && msgs.length) drawMessages(box, msgs, targetSess);
            else box.replaceChildren(h('p', 'au-empty', 'Could not read the conversation.'));
          });
        });
    };
    fetchConv();
    convTimer = setInterval(fetchConv, 4500);
  }

  function render() { if (tab === 'usage') renderUsage(); else renderSessions(); }

  el('auSeg').addEventListener('click', function (e) {
    var b = e.target.closest('button[data-range]'); if (!b) return;
    range = b.dataset.range;
    this.querySelectorAll('button').forEach(function (x) { x.classList.toggle('on', x === b); });
    renderUsage();
  });
  el('auTabs').addEventListener('click', function (e) {
    var b = e.target.closest('button[data-tab]'); if (!b) return;
    tab = b.dataset.tab;
    this.querySelectorAll('button').forEach(function (x) { x.classList.toggle('on', x === b); });
    el('auSeg').style.display = tab === 'usage' ? 'flex' : 'none';
    el('auUsagePane').hidden = tab !== 'usage';
    el('auChatsPane').hidden = tab !== 'chats';
    if (tab === 'chats') { renderSessions(); if (openSess) loadConv(); } else clearInterval(convTimer);
  });
  el('aiUsageFab').addEventListener('click', function () {
    el('aiUsage').hidden = false;
    render();
  });
  el('auClose').addEventListener('click', function () {
    el('aiUsage').hidden = true;
    clearInterval(convTimer);
  });

  setInterval(poll, POLL_MS);
  poll();
})();
</script>
"""

EXTRA_AI_CSS = """
/* ===== Mobile battery pill & charging animation ===== */
.pb-batt-pill {
  position: fixed; left: 14px; bottom: 5px; z-index: 16;
  height: 24px; padding: 0 10px; border-radius: 999px;
  display: inline-flex; align-items: center; gap: 6px;
  background: rgba(15, 23, 42, 0.55);
  -webkit-backdrop-filter: blur(16px); backdrop-filter: blur(16px);
  border: 1px solid rgba(255, 255, 255, 0.18);
  color: #e2e8f0; font-size: 11.5px; font-weight: 700; letter-spacing: 0.03em;
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
}
.pb-batt-pill.charging {
  border-color: rgba(52, 211, 153, 0.55);
  background: rgba(6, 78, 59, 0.42);
  color: #a7f3d0;
  box-shadow: 0 0 14px rgba(16, 185, 129, 0.32);
}
body.night #phoneBattPill, body.night #pbDlPill { display: none; }
.pb-dl-pill {
  position: fixed; right: 84px; bottom: 5px; z-index: 16;
  height: 24px; padding: 0 10px; border-radius: 999px;
  display: inline-flex; align-items: center; gap: 5px;
  background: rgba(14, 116, 144, 0.45);
  border: 1px solid rgba(56, 189, 248, 0.50);
  color: #bae6fd; font-size: 10.5px; font-weight: 700; letter-spacing: 0.02em;
  box-shadow: 0 0 14px rgba(56, 189, 248, 0.28);
  max-width: 290px; overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
}
.pb-dl-arrow { color: #38bdf8; animation: pbBoltPulse 1.2s ease-in-out infinite; }
.pb-batt-ico {
  width: 22px; height: 11px; border-radius: 3px; position: relative;
  border: 1.5px solid rgba(248, 250, 252, 0.65); padding: 1.5px;
  display: inline-flex; align-items: center; flex-shrink: 0;
}
.pb-batt-ico::after {
  content: ""; position: absolute; right: -4px; top: 2.5px;
  width: 2.5px; height: 4px; border-radius: 0 1.5px 1.5px 0;
  background: rgba(248, 250, 252, 0.65);
}
.pb-batt-fill {
  height: 100%; width: 0%; border-radius: 1.5px;
  background: #34d399; transition: width 0.5s ease;
}
.charging .pb-batt-fill {
  background-size: 200% 100% !important;
  animation: pbBattWave 1.8s linear infinite;
}
.pb-bolt {
  color: #6ee7b7; font-size: 12px; line-height: 1;
  animation: pbBoltPulse 1.4s ease-in-out infinite;
}

/* ===== AI Usage section ===== */
#aiUsageFab {
  position: fixed; right: 14px; bottom: 5px; z-index: 16;
  height: 24px; padding: 0 11px; border-radius: 999px;
  display: inline-flex; align-items: center; justify-content: center; gap: 4px;
  background: rgba(99, 102, 241, 0.28);
  -webkit-backdrop-filter: blur(16px); backdrop-filter: blur(16px);
  color: #e0e7ff; font-size: 11.5px; font-weight: 700; letter-spacing: 0.04em;
  border: 1px solid rgba(165, 180, 252, 0.38);
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
}
body.night #aiUsageFab { display: none; }
#aiUsage {
  position: fixed; inset: 0; z-index: 24;
  display: flex; flex-direction: column;
  background: radial-gradient(80% 60% at 15% 10%, rgba(56,189,248,0.12), transparent 60%),
              radial-gradient(70% 60% at 90% 90%, rgba(168,85,247,0.14), transparent 60%),
              #050812;
  color: #eef2f6;
}
.au-head {
  display: flex; align-items: center; gap: 10px; flex-wrap: nowrap;
  padding: 10px 16px; border-bottom: 1px solid rgba(255,255,255,0.08);
  background: rgba(255,255,255,0.02);
}
.au-title { font-size: 16px; white-space: nowrap; }
#auClose {
  margin-inline-start: auto; font-size: 16px; color: #cbd5e1;
  padding: 5px 11px; border-radius: 9px; background: rgba(255,255,255,0.08);
}
.au-seg, .au-tabs { display: flex; background: rgba(255, 255, 255, 0.06); border-radius: 10px; padding: 3px; }
.au-seg button, .au-tabs button { font-size: 12px; font-weight: 600; padding: 5px 11px; border-radius: 7px; color: #94a3b8; white-space: nowrap; }
.au-seg button.on, .au-tabs button.on { background: rgba(255, 255, 255, 0.16); color: #f8fafc; }
.au-body { flex: 1; min-height: 0; overflow: hidden; padding: 12px 16px; display: flex; flex-direction: column; }
#auUsagePane { display: flex; flex-direction: column; height: 100%; overflow-y: auto; }
#auUsagePane[hidden] { display: none; }
#auSummary { font-size: 14px; margin: 2px 0 10px; }
.au-dim { color: #64748b; font-size: 12px; margin-inline-start: auto; flex-shrink: 0; }
#auChart { display: flex; align-items: flex-end; gap: 4px; height: 165px; padding: 8px 6px; border: 1px solid rgba(255,255,255,.10); border-radius: 12px; background: rgba(255,255,255,.035); }
.au-col { flex: 1; min-width: 0; display: flex; flex-direction: column; align-items: center; gap: 4px; height: 100%; }
.au-bar { flex: 1; width: 100%; display: flex; align-items: flex-end; }
.au-stack { width: 100%; display: flex; flex-direction: column-reverse; border-radius: 3px; overflow: hidden; height: 100%; justify-content: flex-start; background: transparent; }
.au-seg-fill { width: 100%; }
.au-lbl { font-size: 9px; color: #64748b; }
#auByModel { margin-top: 12px; display: flex; flex-direction: column; gap: 6px; }
.au-mrow { display: flex; align-items: center; gap: 10px; font-size: 13.5px; }
.au-mrow b { margin-inline-start: auto; }
.au-dot { width: 9px; height: 9px; border-radius: 50%; flex: none; }
.au-mname { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.au-empty { color: #94a3b8; font-size: 13px; padding: 12px 6px; }
#auChatsPane { display: grid; grid-template-columns: 35% 1fr; gap: 12px; height: 100%; min-height: 0; }
#auChatsPane[hidden] { display: none; }
#auSessList {
  display: flex; flex-direction: column; gap: 6px; overflow-y: auto; min-height: 0;
  padding-right: 4px; border-right: 1px solid rgba(255,255,255,0.08);
}
.au-sess {
  display: flex; align-items: center; gap: 8px; padding: 9px 11px; border-radius: 11px;
  background: rgba(255,255,255,.045); border: 1px solid rgba(255,255,255,0.06);
  color: inherit; font: inherit; font-size: 12.5px; text-align: start; min-width: 0;
}
.au-sess.on { background: rgba(99, 102, 241, 0.18); border-color: rgba(129, 140, 248, 0.65); }
#auConv {
  min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 8px;
  padding: 2px 4px;
}
.au-msg { padding: 9px 12px; border-radius: 12px; background: rgba(255,255,255,.06); border: 1px solid rgba(255,255,255,0.07); font-size: 12.5px; line-height: 1.45; }
.au-msg.a { background: rgba(56, 189, 248, 0.10); border-color: rgba(56, 189, 248, 0.22); }
.au-who { display: block; margin-bottom: 3px; color: #94a3b8; font-size: 10px; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; }
.au-text { white-space: pre-wrap; overflow-wrap: anywhere; }
"""


def main() -> None:
    idx_text = (ORIG / "assets/www/index.html").read_text(encoding="utf-8")
    css_text = (ORIG / "assets/www/style.css").read_text(encoding="utf-8")
    main_js_path = ORIG / "assets/www/main.js"
    main_js = main_js_path.read_text(encoding="utf-8")

    assert OLD_HTML in idx_text, "Expected #night markup not found in index.html"
    patched_idx = idx_text.replace(OLD_HTML, NEW_HTML, 1)
    assert "</body>" in patched_idx
    patched_idx = patched_idx.replace("</body>", AI_USAGE_HTML + "\n</body>", 1)
    patched_css = css_text + "\n" + EXTRA_AOD_CSS + EXTRA_SCALE_CSS + EXTRA_AI_CSS
    # The stock module keeps setAod private. Expose only this narrow bridge so
    # the injected inactivity timer can return to AOD after 15 minutes.
    marker = "export function alarmWake() {"
    assert marker in main_js, "setAod bridge anchor not found in main.js"
    bridge_code = (
        "window.phoneboxSetAod = setAod;\n"
        "window.phoneboxBattery = () => { try { return bridge?.battery ? JSON.parse(bridge.battery()) : null; } catch (_) { return null; } };\n\n"
    )
    patched_main_js = main_js.replace(marker, bridge_code + marker, 1)

    # Rebuild APK stripping META-INF signatures so apksigner signs cleanly
    with zipfile.ZipFile(STOCK, "r") as zin, zipfile.ZipFile(PATCHED_APK, "w") as zout:
        for item in zin.infolist():
            if item.filename.startswith("META-INF/") and (
                item.filename.endswith((".SF", ".RSA", ".DSA", ".EC")) or item.filename == "META-INF/MANIFEST.MF"
            ):
                continue
            if item.filename == "assets/www/index.html":
                zout.writestr(item, patched_idx.encode("utf-8"))
            elif item.filename == "assets/www/style.css":
                zout.writestr(item, patched_css.encode("utf-8"))
            elif item.filename == "assets/www/main.js":
                zout.writestr(item, patched_main_js.encode("utf-8"))
            else:
                zout.writestr(item, zin.read(item.filename))

    if ALIGNED_APK.exists():
        ALIGNED_APK.unlink()
    subprocess.run(["zipalign", "-p", "-f", "4", str(PATCHED_APK), str(ALIGNED_APK)], check=True)

    KEYSTORE.parent.mkdir(parents=True, exist_ok=True)
    if not KEYSTORE.exists():
        subprocess.run(
            [
                "keytool", "-genkeypair", "-v",
                "-keystore", str(KEYSTORE),
                "-storepass", "phoneboxaod",
                "-keypass", "phoneboxaod",
                "-alias", "liquidaod",
                "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
                "-dname", "CN=ARGES Liquid Glass AOD, O=ARGES, C=IN",
            ],
            check=True,
        )

    shutil.copy2(ALIGNED_APK, FINAL_APK)
    subprocess.run(
        [
            "apksigner", "sign",
            "--ks", str(KEYSTORE),
            "--ks-pass", "pass:phoneboxaod",
            "--key-pass", "pass:phoneboxaod",
            "--ks-key-alias", "liquidaod",
            str(FINAL_APK),
        ],
        check=True,
    )
    subprocess.run(["apksigner", "verify", "--verbose", str(FINAL_APK)], check=True)
    print("Signed APK ready ->", FINAL_APK)


if __name__ == "__main__":
    main()
