#!/usr/bin/env python3
"""
Builds the 4 Liquid Glass 12x6 landscape dashboard sections for PhoneBox:
  1. System Usage
  2. AI Usage (live credits inside this server only)
  3. Projects (local server projects only, zero GitHub)
  4. Digital Clock (Liquid Glass chronometer + time/uptime graphs)
Exports phonebox-pages.json and applies Liquid Glass pages live to PhoneBox.
"""

from __future__ import annotations

import json
from pathlib import Path
import urllib.request

LIQUID_GLASS_CSS = """
  :root {
    --bg: #030612;
    --txt: #f8fafc;
    --muted: rgba(226, 232, 240, 0.68);
    --dim: rgba(148, 163, 184, 0.45);
    --cyan: #38bdf8;
    --aqua: #22d3ee;
    --emerald: #34d399;
    --amber: #fbbf24;
    --red: #fb7185;
    --violet: #a78bfa;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 100%; height: 100%; background: var(--bg); color: var(--txt);
    font-family: Inter, "SF Pro Display", Roboto, system-ui, sans-serif;
    font-variant-numeric: tabular-nums; overflow: hidden; user-select: none;
  }
  /* Ambient refracted aurora orbs behind Liquid Glass */
  .ambient {
    position: fixed; inset: 0; pointer-events: none; z-index: 0; overflow: hidden;
    background:
      radial-gradient(46vw 46vh at 14% 18%, rgba(34, 211, 238, 0.22), transparent 70%),
      radial-gradient(44vw 48vh at 86% 22%, rgba(139, 92, 246, 0.22), transparent 72%),
      radial-gradient(50vw 44vh at 52% 92%, rgba(16, 185, 129, 0.15), transparent 72%),
      linear-gradient(180deg, #05091a 0%, #02040c 100%);
  }
  .orb {
    position: absolute; border-radius: 50%; opacity: 0.35;
  }
  .orb.o1 { width: 34vw; height: 34vw; left: -6vw; top: -10vh; background: radial-gradient(circle, rgba(56,189,248,0.26) 0%, transparent 70%); }
  .orb.o2 { width: 30vw; height: 30vw; right: -5vw; bottom: -12vh; background: radial-gradient(circle, rgba(167,139,250,0.24) 0%, transparent 70%); }

  .shell {
    position: relative; z-index: 1;
    width: 100%; height: 100%; display: flex; flex-direction: column;
    padding: 1.3vh 1.3vw 3.8vh 1.3vw; gap: 1.2vh;
  }
  /* Liquid Glass Alert Banner */
  .alert-bar {
    display: none; align-items: center; justify-content: space-between;
    background: linear-gradient(135deg, rgba(225, 29, 72, 0.72), rgba(159, 18, 57, 0.62));
    backdrop-filter: blur(24px) saturate(190%); -webkit-backdrop-filter: blur(24px) saturate(190%);
    border: 1px solid rgba(253, 164, 175, 0.55);
    box-shadow: inset 0 1px 0.5px rgba(255,255,255,0.45), 0 8px 24px rgba(225,29,72,0.45);
    border-radius: 1.6vh; padding: 0.8vh 1.4vw; color: #fff; font-weight: 700; font-size: 2.2vh;
  }
  .alert-bar.on { display: flex; }

  .grid { flex: 1; min-height: 0; display: grid; gap: 1.3vh 1.1vw; }

  /* Low-Power Translucent Liquid Glass Card (zero per-frame blur GPU overhead) */
  .glass {
    position: relative; overflow: hidden;
    background: linear-gradient(145deg, rgba(255,255,255,0.11) 0%, rgba(15,23,42,0.52) 52%, rgba(255,255,255,0.065) 100%);
    border: 1px solid rgba(255, 255, 255, 0.20);
    border-radius: 2.2vh;
    box-shadow:
      inset 0 1px 0.5px rgba(255, 255, 255, 0.38),
      inset 0 -1px 1px rgba(255, 255, 255, 0.06),
      0 10px 24px rgba(0, 0, 0, 0.42);
    padding: 1.4vh 1.2vw;
    display: flex; flex-direction: column; justify-content: space-between;
    min-width: 0; min-height: 0;
  }
  .glass::before {
    content: ""; position: absolute; left: 10%; right: 10%; top: 0; height: 1px;
    background: linear-gradient(90deg, transparent, rgba(255,255,255,0.55), transparent);
    pointer-events: none;
  }

  .hdr {
    display: flex; align-items: center; justify-content: space-between; gap: 0.6vw;
    font-size: 1.85vh; font-weight: 700; letter-spacing: 0.08em;
    text-transform: uppercase; color: var(--muted); min-width: 0;
  }
  .hdr > span:first-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .big {
    font-size: 5.0vh; font-weight: 800; line-height: 1.02; letter-spacing: -0.025em;
    text-shadow: 0 2px 12px rgba(0,0,0,0.35);
  }
  .mid { font-size: 3.3vh; font-weight: 800; line-height: 1.05; }
  .sub { font-size: 1.85vh; color: var(--muted); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  .pill {
    flex-shrink: 0; white-space: nowrap;
    padding: 0.35vh 0.8vw; border-radius: 99px; font-size: 1.65vh; font-weight: 700;
    background: rgba(255, 255, 255, 0.10);
    border: 1px solid rgba(255, 255, 255, 0.20);
    box-shadow: inset 0 1px 0.5px rgba(255,255,255,0.30);
    color: #e0f2fe;
  }
  .pill.ok { background: rgba(16, 185, 129, 0.18); border-color: rgba(52, 211, 153, 0.42); color: #6ee7b7; }
  .pill.warn { background: rgba(245, 158, 11, 0.20); border-color: rgba(251, 191, 36, 0.45); color: #fde68a; }
  .pill.err { background: rgba(244, 63, 94, 0.24); border-color: rgba(251, 113, 133, 0.50); color: #fda4af; }

  svg { width: 100%; height: 100%; display: block; overflow: visible; }
  .bars { display: flex; flex-direction: column; gap: 0.85vh; justify-content: center; flex: 1; }
  .brow { display: grid; grid-template-columns: 30% 1fr 18%; align-items: center; gap: 0.7vw; font-size: 1.95vh; }
  .bname { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: #f1f5f9; font-weight: 600; }
  .btrack {
    height: 1.7vh; background: rgba(255, 255, 255, 0.08);
    border: 1px solid rgba(255, 255, 255, 0.12);
    box-shadow: inset 0 1px 2px rgba(0,0,0,0.35);
    border-radius: 99px; overflow: hidden; position: relative;
  }
  .bfill {
    height: 100%; border-radius: 99px; transition: width .15s ease;
    box-shadow: inset 0 1px 0.5px rgba(255,255,255,0.45);
  }
  .bval { text-align: right; font-weight: 700; color: #fff; }
"""

SHARED_JS = """
  function pickPush(pushObj, key) {
    if (!pushObj) return null;
    var raw = (pushObj.items && pushObj.items[key]) || pushObj[key];
    if (!raw) return null;
    return raw.data ? raw.data : raw;
  }
  function levelColor(pct, warn, crit) {
    if (pct >= crit) return '#fb7185';
    if (pct >= warn) return '#fbbf24';
    return '#34d399';
  }
  function arcSvg(pct, color, label, subtext) {
    var p = Math.max(0, Math.min(100, Number(pct) || 0));
    var r = 36, c = 2 * Math.PI * r;
    var dash = (p / 100) * c;
    return '<svg viewBox="0 0 92 92">' +
      '<circle cx="46" cy="46" r="' + r + '" fill="rgba(255,255,255,0.03)" stroke="rgba(255,255,255,0.12)" stroke-width="8"/>' +
      '<circle cx="46" cy="46" r="' + r + '" fill="none" stroke="' + color + '" stroke-width="8" stroke-linecap="round" ' +
      'style="filter:drop-shadow(0 0 5px ' + color + ')" ' +
      'stroke-dasharray="' + dash.toFixed(1) + ' ' + c.toFixed(1) + '" transform="rotate(-90 46 46)"/>' +
      '<text x="46" y="45" text-anchor="middle" fill="#ffffff" font-size="17.5" font-weight="800">' + label + '</text>' +
      '<text x="46" y="60" text-anchor="middle" fill="rgba(226,232,240,0.72)" font-size="9.5" font-weight="700">' + (subtext || '') + '</text>' +
    '</svg>';
  }
  function areaSvg(arr, maxVal, stroke, fillId, threshPct) {
    var pts = (arr && arr.length ? arr : [0, 0]).slice(-50);
    if (pts.length === 1) pts = [pts[0], pts[0]];
    var w = 240, h = 66, max = Math.max(1, maxVal || Math.max.apply(null, pts) || 100);
    var coords = pts.map(function(v, i) {
      var x = (i / (pts.length - 1)) * w;
      var y = h - Math.max(0, Math.min(1, (Number(v) || 0) / max)) * (h - 10) - 5;
      return x.toFixed(1) + ',' + y.toFixed(1);
    });
    var line = 'M ' + coords.join(' L ');
    var area = line + ' L ' + w + ',' + h + ' L 0,' + h + ' Z';
    var thLine = '';
    if (threshPct) {
      var ty = (h - (threshPct / max) * (h - 10) - 5).toFixed(1);
      thLine = '<line x1="0" y1="' + ty + '" x2="' + w + '" y2="' + ty + '" stroke="#fb7185" stroke-width="1" stroke-dasharray="4 3" opacity="0.7"/>';
    }
    return '<svg viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none">' +
      '<defs><linearGradient id="' + fillId + '" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0%" stop-color="' + stroke + '" stop-opacity="0.45"/>' +
      '<stop offset="100%" stop-color="' + stroke + '" stop-opacity="0.02"/>' +
      '</linearGradient></defs>' + thLine +
      '<path d="' + area + '" fill="url(#' + fillId + ')"/>' +
      '<path d="' + line + '" fill="none" stroke="' + stroke + '" stroke-width="2.4" stroke-linejoin="round" style="filter:drop-shadow(0 0 4px ' + stroke + ')"/>' +
    '</svg>';
  }
  function renderAlertBanner(pushData) {
    var ab = document.getElementById('alertBar');
    if (!ab) return;
    var al = pickPush(pushData, 'pb_alerts');
    if (al && al.count > 0 && al.alerts && al.alerts.length) {
      ab.className = 'alert-bar on';
      var names = al.alerts.slice(0, 2).map(function(a){ return a.title + ' (' + a.summary + ')'; }).join('  •  ');
      ab.innerHTML = '<span>⚠ ' + names + '</span><span>MAIL SENT</span>';
    } else {
      ab.className = 'alert-bar';
      ab.textContent = '';
    }
  }
"""

AMBIENT_HTML = '<div class="ambient"><div class="orb o1"></div><div class="orb o2"></div></div>'


def build_system_usage_html() -> str:
    return f"""<style>{LIQUID_GLASS_CSS}
  .sys-grid {{ grid-template-columns: repeat(12, 1fr); grid-template-rows: 1.05fr 0.95fr; }}
  .c4 {{ grid-column: span 4; }}
  .row-top {{ display: flex; align-items: center; justify-content: space-between; gap: 0.8vw; }}
  .gauge-box {{ width: 9.4vh; height: 9.4vh; flex-shrink: 0; }}
  .spark {{ flex: 1; min-height: 0; margin-top: 0.5vh; }}
  .cores {{ display: grid; grid-template-columns: repeat(8, 1fr); gap: 0.4vw; height: 3.4vh; align-items: end; margin-top: 0.5vh; }}
  .core-col {{ background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.12); height: 100%; border-radius: 4px; display: flex; align-items: flex-end; overflow: hidden; }}
  .core-fill {{ width: 100%; border-radius: 3px; transition: height .3s; }}
</style>
{AMBIENT_HTML}
<div class="shell">
  <div id="alertBar" class="alert-bar"></div>
  <div class="grid sys-grid">
    <div class="glass c4">
      <div class="hdr"><span>CPU · 8 CORES</span><span id="cpuPill" class="pill ok">NOMINAL</span></div>
      <div class="row-top">
        <div><div id="cpuBig" class="big">0.0%</div><div class="sub">Core i7-6700</div></div>
        <div id="cpuArc" class="gauge-box"></div>
      </div>
      <div id="cpuSpark" class="spark"></div>
      <div id="cpuCores" class="cores"></div>
    </div>

    <div class="glass c4">
      <div class="hdr"><span>MEMORY & SWAP</span><span class="pill">7.0 GB</span></div>
      <div class="row-top">
        <div><div id="ramBig" class="big">0.0%</div><div id="ramSub" class="sub">0.0 / 7.0 GB</div></div>
        <div id="ramArc" class="gauge-box"></div>
      </div>
      <div id="ramSpark" class="spark"></div>
      <div class="brow" style="grid-template-columns:22% 1fr 22%;margin-top:0.4vh">
        <span class="bname">SWAP</span>
        <div class="btrack"><div id="swapFill" class="bfill" style="width:0%;background:linear-gradient(90deg,#818cf8,#c084fc)"></div></div>
        <span id="swapVal" class="bval">0.0G</span>
      </div>
    </div>

    <div class="glass c4">
      <div class="hdr"><span>iGPU & THERMALS</span><span id="gpuClockPill" class="pill">350 MHz</span></div>
      <div class="row-top">
        <div><div id="tempBig" class="big">30°C</div><div class="sub">Intel HD 530</div></div>
        <div id="tempArc" class="gauge-box"></div>
      </div>
      <div id="tempSpark" class="spark"></div>
      <div class="brow" style="grid-template-columns:24% 1fr 22%;margin-top:0.4vh">
        <span class="bname">CLOCK</span>
        <div class="btrack"><div id="gpuClkFill" class="bfill" style="width:30%;background:linear-gradient(90deg,#22d3ee,#38bdf8)"></div></div>
        <span id="gpuClkVal" class="bval">350M</span>
      </div>
    </div>

    <div class="glass c4">
      <div class="hdr"><span>SERVER STORAGE</span><span id="dskPctPill" class="pill ok">HEALTHY</span></div>
      <div class="row-top">
        <div><div id="dskFreeBig" class="big">207G</div><div id="dskSub" class="sub">FREE ON / (233G)</div></div>
        <div id="dskArc" class="gauge-box"></div>
      </div>
      <div id="dskBars" class="bars"></div>
    </div>

    <div class="glass c4">
      <div class="hdr"><span>NETWORK FLOW &amp; DOWNLOADS</span><span id="pingPill" class="pill ok">9 ms</span></div>
      <div class="row-top">
        <div id="rxBig" class="mid" style="color:#38bdf8">↓ 0.0 KB/s</div>
        <div id="txBig" class="mid" style="color:#a78bfa">↑ 0.0 KB/s</div>
      </div>
      <div id="netSpark" class="spark"></div>
      <div id="dlBox" class="bars" style="flex:0 0 auto;margin-top:0.5vh;gap:0.45vh"></div>
    </div>

    <div class="glass c4">
      <div class="hdr"><span>TOP PROCESSES</span><span class="pill">LIVE</span></div>
      <div id="procBars" class="bars" style="margin-top:0.5vh"></div>
    </div>
  </div>
</div>
<script>
{SHARED_JS}
  var liveCpu = [], liveRam = [], liveTemp = [], liveRx = [];
  var tele = null, st = null;
  function pushArr(a, v) {{ a.push(v); if (a.length > 50) a.shift(); }}

  function draw() {{
    var pc = (st && st.pc) || {{}};
    var cpu = pc.cpu != null ? pc.cpu : (tele ? tele.cpu_pct : 0);
    var ramTotal = pc.ramTotalGb || (tele && tele.ram_total_gb) || 7;
    var ramUsed = pc.ramUsedGb != null ? pc.ramUsedGb : ((tele && tele.ram_used_gb) || 0);
    var ramPct = tele && tele.ram_pct != null && pc.ramUsedGb == null ? tele.ram_pct : (ramTotal > 0 ? (100 * ramUsed / ramTotal) : 0);
    var temp = pc.cpuTemp != null ? pc.cpuTemp : ((tele && tele.cpu_temp_c) || 30);
    var gpuClk = (pc.gpu && pc.gpu.clock) || (tele && tele.gpu && tele.gpu.clock_mhz) || 350;
    var gpuMax = (tele && tele.gpu && tele.gpu.max_clock_mhz) || 1150;

    document.getElementById('cpuBig').textContent = cpu.toFixed(1) + '%';
    document.getElementById('cpuArc').innerHTML = arcSvg(cpu, levelColor(cpu, 75, 90), Math.round(cpu) + '%', 'CPU');
    var cp = document.getElementById('cpuPill');
    cp.textContent = cpu >= 90 ? 'CRITICAL' : (cpu >= 75 ? 'HIGH' : 'NOMINAL');
    cp.className = 'pill ' + (cpu >= 90 ? 'err' : (cpu >= 75 ? 'warn' : 'ok'));

    var cSeries = (tele && tele.history && tele.history.cpu && tele.history.cpu.length > 2) ? tele.history.cpu.concat(liveCpu.slice(-5)) : liveCpu;
    document.getElementById('cpuSpark').innerHTML = areaSvg(cSeries, 100, '#38bdf8', 'gCpu', 90);

    var cores = (tele && tele.cpu_cores && tele.cpu_cores.length) ? tele.cpu_cores : [cpu,cpu,cpu,cpu,cpu,cpu,cpu,cpu];
    document.getElementById('cpuCores').innerHTML = cores.slice(0, 8).map(function(v) {{
      return '<div class="core-col"><div class="core-fill" style="height:' + Math.max(8, v) + '%;background:' + levelColor(v, 75, 90) + '"></div></div>';
    }}).join('');

    document.getElementById('ramBig').textContent = ramPct.toFixed(1) + '%';
    document.getElementById('ramSub').textContent = ramUsed.toFixed(1) + ' / ' + ramTotal.toFixed(1) + ' GB';
    document.getElementById('ramArc').innerHTML = arcSvg(ramPct, levelColor(ramPct, 75, 90), Math.round(ramPct) + '%', 'RAM');
    var rSeries = (tele && tele.history && tele.history.ram && tele.history.ram.length > 2) ? tele.history.ram.concat(liveRam.slice(-5)) : liveRam;
    document.getElementById('ramSpark').innerHTML = areaSvg(rSeries, 100, '#a78bfa', 'gRam', 90);

    var swTot = pc.swapTotalGb || (tele && tele.swap_total_gb) || 4;
    var swUsd = pc.swapUsedGb != null ? pc.swapUsedGb : ((tele && tele.swap_used_gb) || 0);
    document.getElementById('swapFill').style.width = (swTot > 0 ? Math.min(100, 100 * swUsd / swTot) : 0).toFixed(1) + '%';
    document.getElementById('swapVal').textContent = swUsd.toFixed(1) + 'G';

    document.getElementById('tempBig').textContent = Math.round(temp) + '°C';
    document.getElementById('tempArc').innerHTML = arcSvg(temp, levelColor(temp, 72, 85), Math.round(temp) + '°', 'TEMP');
    document.getElementById('gpuClockPill').textContent = gpuClk + ' MHz';
    var tSeries = (tele && tele.history && tele.history.temp && tele.history.temp.length > 2) ? tele.history.temp.concat(liveTemp.slice(-5)) : liveTemp;
    document.getElementById('tempSpark').innerHTML = areaSvg(tSeries, 100, '#fbbf24', 'gTmp', 85);
    document.getElementById('gpuClkFill').style.width = Math.min(100, 100 * gpuClk / gpuMax).toFixed(1) + '%';
    document.getElementById('gpuClkVal').textContent = gpuClk + 'M';

    var disks = (tele && tele.disks && tele.disks.length) ? tele.disks : [{{ mount: '/', used_pct: 6.2, free_gb: 207, total_gb: 233 }}];
    var d0 = disks[0];
    document.getElementById('dskFreeBig').textContent = Math.round(d0.free_gb) + 'G';
    document.getElementById('dskSub').textContent = 'FREE ON ' + d0.mount + ' (' + Math.round(d0.total_gb) + 'G)';
    document.getElementById('dskArc').innerHTML = arcSvg(d0.used_pct, levelColor(d0.used_pct, 75, 85), Math.round(d0.used_pct) + '%', 'USED');
    var dp = document.getElementById('dskPctPill');
    dp.textContent = d0.used_pct >= 85 ? 'LOW SPACE' : 'HEALTHY';
    dp.className = 'pill ' + (d0.used_pct >= 85 ? 'err' : 'ok');
    document.getElementById('dskBars').innerHTML = disks.slice(0, 2).map(function(d){{
      return '<div class="brow"><span class="bname">' + d.mount + '</span>' +
        '<div class="btrack"><div class="bfill" style="width:' + Math.max(4, d.used_pct) + '%;background:linear-gradient(90deg,#34d399,#22d3ee)"></div></div>' +
        '<span class="bval">' + d.used_pct.toFixed(1) + '%</span></div>';
    }}).join('');

    var rxK = pc.netDownBps != null ? (pc.netDownBps / 1024) : ((tele && tele.network && tele.network.rx_kbps) || 0);
    var txK = pc.netUpBps != null ? (pc.netUpBps / 1024) : ((tele && tele.network && tele.network.tx_kbps) || 0);
    document.getElementById('rxBig').textContent = '↓ ' + (rxK >= 1024 ? (rxK/1024).toFixed(1) + ' MB/s' : rxK.toFixed(1) + ' KB/s');
    document.getElementById('txBig').textContent = '↑ ' + (txK >= 1024 ? (txK/1024).toFixed(1) + ' MB/s' : txK.toFixed(1) + ' KB/s');
    if (st && st.ping && st.ping.ms != null) document.getElementById('pingPill').textContent = st.ping.ms + ' ms';
    var nSeries = (tele && tele.history && tele.history.net_rx_kbps && tele.history.net_rx_kbps.length > 2) ? tele.history.net_rx_kbps.concat(liveRx.slice(-5)) : liveRx;
    document.getElementById('netSpark').innerHTML = areaSvg(nSeries, Math.max(50, Math.max.apply(null, nSeries.concat([50]))), '#22d3ee', 'gNet', 0);

    var dls = (tele && tele.active_downloads) || [];
    var dlEl = document.getElementById('dlBox');
    if (dlEl) {{
      if (dls.length) {{
        var esc = function(s) {{ return String(s || '').replace(/[&<>"]/g, function(c) {{ return ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}})[c]; }}); }};
        dlEl.innerHTML = dls.slice(0, 2).map(function(dl) {{
          var sz = dl.size_mb >= 1024 ? ((dl.size_mb / 1024).toFixed(2) + 'G') : (dl.size_mb.toFixed(0) + 'M');
          var sp = dl.speed_mbps > 0 ? (dl.speed_mbps.toFixed(1) + ' MB/s') : (dl.status || 'ACTIVE');
          var loc = dl.dest ? String(dl.dest).replace(/^\\/(?:home|Users)\\/[^\\/]+/, '~') : 'server';
          return '<div style="display:flex;flex-direction:column;gap:0.15vh">' +
            '<div class="brow" style="grid-template-columns:46% 1fr 26%">' +
              '<span class="bname" style="color:#6ee7b7">⬇ ' + esc(dl.name) + '</span>' +
              '<div class="btrack"><div class="bfill" style="width:100%;background:linear-gradient(90deg,#10b981,#22d3ee)"></div></div>' +
              '<span class="bval" style="color:#7dd3fc">' + sz + ' · ' + sp + '</span>' +
            '</div>' +
            '<div class="sub" style="font-size:1.35vh;color:rgba(167,243,208,0.85);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">↳ ' + esc(loc) + '</div>' +
          '</div>';
        }}).join('');
      }} else {{
        dlEl.innerHTML = '<div class="sub" style="font-size:1.65vh">⬇ 0 active downloads · Idle</div>';
      }}
    }}

    var procs = (tele && tele.top_processes) || [];
    document.getElementById('procBars').innerHTML = (procs.length ? procs.slice(0, 5) : [{{name:'PhoneBoxAgent',cpu_pct:0.8}}]).map(function(p){{
      return '<div class="brow"><span class="bname">' + p.name + '</span>' +
        '<div class="btrack"><div class="bfill" style="width:' + Math.max(5, Math.min(100, p.cpu_pct)) + '%;background:linear-gradient(90deg,#38bdf8,#818cf8)"></div></div>' +
        '<span class="bval">' + p.cpu_pct.toFixed(1) + '%</span></div>';
    }}).join('');
  }}

  phonebox.on('state', function(d) {{
    st = d;
    if (d && d.pc) {{
      pushArr(liveCpu, d.pc.cpu || 0);
      pushArr(liveRam, d.pc.ramTotalGb ? (100 * d.pc.ramUsedGb / d.pc.ramTotalGb) : 0);
      pushArr(liveTemp, d.pc.cpuTemp || 30);
      pushArr(liveRx, (d.pc.netDownBps || 0) / 1024);
    }}
    draw();
  }});
  phonebox.on('push', function(d) {{
    renderAlertBanner(d);
    var t = pickPush(d, 'pb_telemetry');
    if (t) {{ tele = t; draw(); }}
  }});
  draw();
</script>"""


def build_ai_usage_html() -> str:
    return f"""<style>{LIQUID_GLASS_CSS}
  .ai-grid {{ grid-template-columns: repeat(12, 1fr); grid-template-rows: 0.96fr 1.04fr; }}
  .q-card {{ grid-column: span 3; cursor: pointer; }}
  .q-card:active {{ transform: scale(0.985); }}
  .lim-card {{ grid-column: span 3; }}
  .eng-card {{ grid-column: span 3; }}
  .lim-leg {{ display: flex; flex-wrap: wrap; gap: 0.4vw; margin-top: 0.4vh; }}
  .lim-tag {{
    display: inline-flex; align-items: center; gap: 0.3vw;
    font-size: 1.45vh; font-weight: 700; color: #e2e8f0;
    background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.12);
    border-radius: 99px; padding: 0.2vh 0.55vw; white-space: nowrap;
  }}
  .lim-dot {{ width: 0.85vh; height: 0.85vh; border-radius: 50%; flex-shrink: 0; }}
  .q-body {{ display: flex; align-items: center; justify-content: space-between; gap: 0.6vw; flex: 1; }}
  .q-ring {{ width: 10.6vh; height: 10.6vh; flex-shrink: 0; }}
  .acct-modal {{
    position: fixed; inset: 0; z-index: 40; display: none; align-items: center; justify-content: center;
    background: rgba(2, 4, 12, 0.78); backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
    padding: 4vh 6vw;
  }}
  .acct-modal.open {{ display: flex; }}
  .acct-box {{
    width: 100%; max-width: 78vw; max-height: 82vh;
    background: linear-gradient(155deg, rgba(255,255,255,0.14), rgba(15,23,42,0.92));
    border: 1px solid rgba(255,255,255,0.22); border-radius: 2.4vh;
    box-shadow: 0 24px 60px rgba(0,0,0,0.65); padding: 2.2vh 2vw;
    display: flex; flex-direction: column; gap: 1.4vh; overflow: hidden;
  }}
  .acct-list {{ display: flex; flex-direction: column; gap: 1vh; overflow-y: auto; min-height: 0; }}
  .acct-row {{
    display: flex; align-items: center; justify-content: space-between; gap: 1vw;
    padding: 1.4vh 1.4vw; border-radius: 1.6vh;
    background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.12);
    color: inherit; font: inherit; text-align: left; cursor: pointer;
  }}
  .acct-row.active {{ border-color: rgba(52, 211, 153, 0.65); background: rgba(16, 185, 129, 0.12); }}
  .acct-close {{
    background: rgba(255,255,255,0.10); border: 1px solid rgba(255,255,255,0.20);
    color: #fff; border-radius: 99px; padding: 0.5vh 1.2vw; font-size: 2vh; font-weight: 700; cursor: pointer;
  }}
</style>
{AMBIENT_HTML}
<div class="shell">
  <div id="alertBar" class="alert-bar"></div>
  <div class="grid ai-grid">
    <div id="q0" class="glass q-card"></div>
    <div id="q1" class="glass q-card"></div>
    <div id="q2" class="glass q-card"></div>
    <div id="q3" class="glass q-card"></div>

    <div class="glass lim-card">
      <div class="hdr"><span>5-HOUR LIMIT</span><span id="pill5h" class="pill">--</span></div>
      <div id="chart5h" style="flex:1;min-height:0;margin-top:0.4vh"></div>
      <div id="leg5h" class="lim-leg"></div>
    </div>

    <div class="glass lim-card">
      <div class="hdr"><span>WEEKLY LIMIT</span><span id="pillWeekly" class="pill">--</span></div>
      <div id="chartWeekly" style="flex:1;min-height:0;margin-top:0.4vh"></div>
      <div id="legWeekly" class="lim-leg"></div>
    </div>

    <div class="glass lim-card">
      <div class="hdr"><span>MONTHLY LIMIT</span><span id="pillMonthly" class="pill">--</span></div>
      <div id="chartMonthly" style="flex:1;min-height:0;margin-top:0.4vh"></div>
      <div id="legMonthly" class="lim-leg"></div>
    </div>

    <div class="glass eng-card">
      <div class="hdr"><span>LOCAL SERVER AI ENGINE</span><span id="agySessPill" class="pill ok">ACTIVE</span></div>
      <div class="row-top" style="margin:0.5vh 0">
        <div><div id="agyProcBig" class="big">0</div><div id="agyMetaSub" class="sub">LIVE AGY SESSIONS</div></div>
        <div id="agyCpuArc" style="width:9vh;height:9vh"></div>
      </div>
      <div id="agyBars" class="bars"></div>
    </div>
  </div>
</div>
<div id="acctModal" class="acct-modal">
  <div class="acct-box">
    <div class="hdr">
      <span id="acctModalTitle" style="font-size:2.4vh;color:#fff">ACCOUNTS</span>
      <button type="button" id="acctCloseBtn" class="acct-close">✕ CLOSE</button>
    </div>
    <div id="acctModalSub" class="sub">Tap an account to switch active CLI credentials on server</div>
    <div id="acctModalList" class="acct-list"></div>
  </div>
</div>
<script>
{SHARED_JS}
  var tele = null;
  var openAcctId = null;
  var lastAccts = [];
  var switchHoldUntil = 0;
  var switchHoldProv = null;
  var switchHoldSlot = null;
  var PAL = ['#38bdf8', '#fbbf24', '#34d399', '#a78bfa'];
  var MONTHS_S = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];

  function fmtResetExact(resetIso, hrsLeft) {{
    var dt = null;
    if (resetIso) {{
      var parsed = new Date(resetIso);
      if (!isNaN(parsed.getTime())) dt = parsed;
    }}
    if (!dt && hrsLeft != null && !isNaN(Number(hrsLeft))) {{
      dt = new Date(Date.now() + Number(hrsLeft) * 3600000);
    }}
    if (!dt) return 'WATCHING';
    var h = dt.getHours(), m = dt.getMinutes();
    var h12 = (h % 12) || 12;
    var ampm = h >= 12 ? 'PM' : 'AM';
    var pad = function(n) {{ return n < 10 ? '0' + n : String(n); }};
    var timeStr = h12 + ':' + pad(m) + ' ' + ampm;
    var now = new Date();
    var d0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var d1 = new Date(dt.getFullYear(), dt.getMonth(), dt.getDate());
    var dayDiff = Math.round((d1 - d0) / 86400000);
    if (dayDiff <= 0) return 'RESETS ' + timeStr;
    if (dayDiff === 1) return 'RESETS TMRW ' + timeStr;
    return 'RESETS ' + MONTHS_S[dt.getMonth()] + ' ' + dt.getDate() + ', ' + timeStr;
  }}

  function renderAcctModal() {{
    var modal = document.getElementById('acctModal');
    if (!modal) return;
    if (!openAcctId) {{ modal.className = 'acct-modal'; return; }}
    var a = lastAccts.find(function(x) {{ return x.id === openAcctId; }});
    if (!a) {{ modal.className = 'acct-modal'; return; }}
    modal.className = 'acct-modal open';
    document.getElementById('acctModalTitle').textContent = a.name + ' · LOGGED ACCOUNTS';
    document.getElementById('acctModalSub').textContent = a.id === 'antigravity'
      ? 'Tap an account to switch agy credentials (CLI: agy-switch)'
      : 'Tap an account to switch active CLI credentials on server';
    var rows = a.logged_accounts || [];
    var listEl = document.getElementById('acctModalList');
    if (!rows.length) {{
      listEl.innerHTML =
        '<div class="acct-row" style="cursor:default">' +
          '<div><div class="mid" style="font-size:2.4vh;color:rgba(226,232,240,0.8)">No logged-in accounts recorded yet</div>' +
          '<div class="sub">Log in to ' + a.name + ' on the server and it will be recorded automatically within 30s.</div></div>' +
          '<span class="pill warn">NOT CONNECTED</span>' +
        '</div>';
      return;
    }}
    var bestInactiveSlot = null, bestInactivePct = -1;
    rows.forEach(function(r) {{
      if (!r.active && r.remaining_pct != null && Number(r.remaining_pct) > bestInactivePct) {{
        bestInactivePct = Number(r.remaining_pct);
        bestInactiveSlot = r.slot;
      }}
    }});
    listEl.innerHTML = rows.map(function(acc) {{
      var rem = acc.remaining_pct != null ? (Number(acc.remaining_pct).toFixed(1) + '% LEFT') : 'READY';
      var rst = fmtResetExact(acc.reset_time, acc.reset_in_hours);
      var isAct = !!acc.active;
      var cls = 'acct-row' + (isAct ? ' active' : '');
      var pill = isAct
        ? '<span class="pill ok">ACTIVE</span>'
        : ((acc.slot === bestInactiveSlot && bestInactivePct >= 15)
            ? '<span class="pill ok">★ ' + bestInactivePct.toFixed(0) + '% · USE #' + acc.slot + '</span>'
            : '<span class="pill">USE SLOT #' + acc.slot + '</span>');
      return '<button type="button" class="' + cls + '" data-prov="' + a.id + '" data-slot="' + acc.slot + '">' +
        '<div style="min-width:0">' +
          '<div class="mid" style="font-size:2.5vh">' + (acc.label || ('Account #' + acc.slot)) + '</div>' +
          '<div class="sub">' + (acc.plan ? (acc.plan + ' · ') : '') + rem + ' · ' + rst + '</div>' +
        '</div>' + pill +
      '</button>';
    }}).join('');
    Array.prototype.forEach.call(listEl.querySelectorAll('button[data-slot]'), function(btn) {{
      btn.addEventListener('click', function() {{
        var prov = btn.getAttribute('data-prov');
        var slot = Number(btn.getAttribute('data-slot'));
        switchHoldProv = prov;
        switchHoldSlot = slot;
        switchHoldUntil = Date.now() + 5000;
        var target = lastAccts.find(function(x) {{ return x.id === prov; }});
        if (target && target.logged_accounts) {{
          var chosen = null;
          target.logged_accounts.forEach(function(acc) {{
            acc.active = (Number(acc.slot) === slot);
            if (acc.active) chosen = acc;
          }});
          if (chosen) {{
            target.account_label = chosen.label || target.account_label;
            if (chosen.remaining_pct != null) target.remaining_pct = chosen.remaining_pct;
            if (chosen.reset_time !== undefined) target.reset_time = chosen.reset_time;
            if (chosen.reset_in_hours !== undefined) target.reset_in_hours = chosen.reset_in_hours;
            if (chosen.status) target.status = chosen.status;
          }}
        }}
        if (tele && tele.accounts) tele.accounts = lastAccts;
        renderAcctModal();
        drawAi();
        document.getElementById('acctModalSub').textContent = 'Switched ' + prov + ' → #' + slot + ' · ACTIVE';
        try {{
          if (window.phonebox && typeof phonebox.run === 'function') {{
            phonebox.run('switch-ai-' + prov, slot);
          }}
        }} catch (_) {{}}
      }});
    }});
  }}

  document.getElementById('acctCloseBtn').addEventListener('click', function(e) {{
    e.stopPropagation();
    openAcctId = null;
    renderAcctModal();
  }});
  document.getElementById('acctModal').addEventListener('click', function(e) {{
    if (e.target === this) {{ openAcctId = null; renderAcctModal(); }}
  }});

  function drawAi() {{
    var list = (tele && tele.quotas) || [];
    if (!list.length) {{
      list = [
        {{ provider: 'Gemini · 5H', remaining_pct: 82.8, used_pct: 17.2, reset_in_hours: 4.4, burn_pct_per_hr: 0 }},
        {{ provider: 'Gemini · WEEKLY', remaining_pct: 9.5, used_pct: 90.5, reset_in_hours: 72.8, burn_pct_per_hr: 0 }},
        {{ provider: 'Claude & GPT · 5H', remaining_pct: 100.0, used_pct: 0.0, reset_in_hours: 5.0, burn_pct_per_hr: 0 }},
        {{ provider: 'Claude & GPT · WEEKLY', remaining_pct: 100.0, used_pct: 0.0, reset_in_hours: 168.0, burn_pct_per_hr: 0 }}
      ];
    }}

    var lowCount = 0;
    var accts = (tele && tele.accounts) || [];
    if (!accts.length) {{
      accts = [
        {{ id: 'antigravity', name: 'Gemini · Antigravity', connected: false, status: 'NOT CONNECTED', account_label: 'Checking...', logged_accounts: [] }},
        {{ id: 'codex', name: 'Codex · OpenAI', connected: false, status: 'NOT CONNECTED', account_label: 'Checking...', logged_accounts: [] }},
        {{ id: 'claude', name: 'Claude · Anthropic', connected: false, status: 'NOT CONNECTED', account_label: 'Not logged in', logged_accounts: [] }},
        {{ id: 'kimi', name: 'Kimi · Moonshot', connected: false, status: 'NOT CONNECTED', account_label: 'Checking...', logged_accounts: [] }}
      ];
    }}
    lastAccts = accts;

    for (var i = 0; i < 4; i++) {{
      var a = accts[i] || accts[0];
      var el = document.getElementById('q' + i);
      if (!el) continue;
      (function(acctObj) {{
        el.onclick = function() {{
          openAcctId = acctObj.id;
          renderAcctModal();
        }};
      }})(a);
      var cnt = (a.logged_accounts && a.logged_accounts.length) || a.account_count || 0;
      var cntTag = cnt > 0 ? (' · ' + cnt + (cnt === 1 ? ' ACCT' : ' ACCTS')) : '';
      if (a.connected) {{
        var rem = a.remaining_pct;
        var hasPct = rem != null;
        var pctVal = hasPct ? Number(rem) : 100;
        var col = hasPct ? (pctVal < 15 ? '#fb7185' : (pctVal < 35 ? '#fbbf24' : PAL[i % 4])) : '#34d399';
        if (hasPct && pctVal < 15) lowCount++;
        var rst = fmtResetExact(a.reset_time, a.reset_in_hours);
        var pillCls = (hasPct && pctVal < 15) ? 'err' : ((hasPct && pctVal < 35) ? 'warn' : 'ok');
        var pillTxt = (hasPct && pctVal < 15) ? 'LOW CREDIT' : 'CONNECTED';
        var acctSub = a.account_label ? (a.account_label + (a.plan ? (' · ' + a.plan) : '')) : 'Account Connected';
        el.style.opacity = '1';
        el.innerHTML =
          '<div class="hdr"><span>' + a.name + '</span><span class="pill ' + pillCls + '">' + pillTxt + '</span></div>' +
          '<div class="q-body">' +
            '<div style="min-width:0"><div class="big">' + (hasPct ? (pctVal.toFixed(1) + '%') : 'LIVE') + '</div><div class="sub">' + acctSub + '</div><div class="sub" style="font-size:1.65vh;color:rgba(226,232,240,0.52)">' + rst + cntTag + ' · Tap</div></div>' +
            '<div class="q-ring">' + arcSvg(pctVal, col, hasPct ? (Math.round(pctVal) + '%') : 'ON', hasPct ? 'LEFT' : 'SYNC') + '</div>' +
          '</div>';
      }} else {{
        el.style.opacity = '0.72';
        el.innerHTML =
          '<div class="hdr"><span>' + a.name + '</span><span class="pill warn">NOT CONNECTED</span></div>' +
          '<div class="q-body">' +
            '<div style="min-width:0"><div class="mid" style="color:rgba(226,232,240,0.55)">Not Logged In</div><div class="sub">Account not signed in</div><div class="sub" style="font-size:1.65vh;color:rgba(226,232,240,0.45)">Tap to view' + cntTag + '</div></div>' +
            '<div class="q-ring">' + arcSvg(0, '#64748b', 'OFF', 'NO AUTH') + '</div>' +
          '</div>';
      }}
    }}
    if (openAcctId) renderAcctModal();

    var MODEL_COL = {{ gemini: '#38bdf8', codex: '#fbbf24', claude: '#34d399', kimi: '#a78bfa' }};
    function colorOfBucket(q, idx) {{
      var p = String(q.provider || q.group || '').toLowerCase();
      for (var k in MODEL_COL) if (p.indexOf(k) >= 0) return MODEL_COL[k];
      return PAL[idx % 4];
    }}
    function classifyWindow(q) {{
      var w = String(q.window || q.provider || q.id || '').toUpperCase();
      if (w.indexOf('MONTH') >= 0 || w.indexOf('30D') >= 0 || w.indexOf('30-DAY') >= 0) return 'monthly';
      if (w.indexOf('WEEK') >= 0 || w.indexOf('7D') >= 0) return 'weekly';
      if (w.indexOf('5H') >= 0 || w.indexOf('HOUR') >= 0 || /\\b\\d+H\\b/.test(w)) return '5h';
      var rh = q.reset_in_hours;
      if (rh != null) {{
        if (rh > 24 * 10) return 'monthly';
        if (rh > 24) return 'weekly';
        return '5h';
      }}
      return 'weekly';
    }}
    function renderWindowChart(chartId, pillId, legId, buckets, emptyText) {{
      var chartEl = document.getElementById(chartId);
      var pillEl = document.getElementById(pillId);
      var legEl = document.getElementById(legId);
      if (!chartEl || !pillEl || !legEl) return;

      if (!buckets.length) {{
        pillEl.textContent = 'NONE';
        pillEl.className = 'pill';
        chartEl.innerHTML = '<div style="height:100%;display:flex;align-items:center;justify-content:center" class="sub">' + emptyText + '</div>';
        legEl.innerHTML = '';
        return;
      }}

      var minRem = 100;
      buckets.forEach(function(q) {{
        var r = q.remaining_pct != null ? Number(q.remaining_pct) : 100;
        if (r < minRem) minRem = r;
      }});
      pillEl.textContent = minRem < 15 ? (minRem.toFixed(0) + '% LOW') : (minRem.toFixed(0) + '% MIN');
      pillEl.className = 'pill ' + (minRem < 15 ? 'err' : (minRem < 35 ? 'warn' : 'ok'));

      var W = 260, H = 132, padL = 28, padR = 10, padT = 8, padB = 18;
      var gw = W - padL - padR, gh = H - padT - padB;
      var yOf = function(remPct) {{ return padT + gh - Math.max(0, Math.min(100, remPct)) / 100 * gh; }};
      var svg = '<svg viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none">';
      svg += '<rect x="' + padL + '" y="' + yOf(15).toFixed(1) + '" width="' + gw + '" height="' + (padT + gh - yOf(15)).toFixed(1) + '" fill="rgba(251,113,133,0.14)"/>';
      [0, 15, 50, 100].forEach(function(g) {{
        var y = yOf(g).toFixed(1);
        var isLow = g === 15;
        svg += '<line x1="' + padL + '" y1="' + y + '" x2="' + (W - padR) + '" y2="' + y + '" stroke="' + (isLow ? '#fb7185' : 'rgba(255,255,255,0.12)') + '" stroke-width="1" ' + (isLow ? 'stroke-dasharray="4 3"' : '') + '/>';
        svg += '<text x="' + (padL - 4) + '" y="' + (Number(y) + 3) + '" text-anchor="end" fill="' + (isLow ? '#fda4af' : 'rgba(226,232,240,0.6)') + '" font-size="8.5">' + g + '%</text>';
      }});
      var splitX = padL + gw * 0.66;
      svg += '<line x1="' + splitX + '" y1="' + padT + '" x2="' + splitX + '" y2="' + (H - padB) + '" stroke="rgba(56,189,248,0.55)" stroke-width="1" stroke-dasharray="3 3"/>';
      svg += '<text x="' + (splitX - 4) + '" y="' + (H - 4) + '" text-anchor="end" fill="rgba(226,232,240,0.55)" font-size="7.5">LIVE</text>';
      svg += '<text x="' + (splitX + 4) + '" y="' + (H - 4) + '" fill="#38bdf8" font-size="7.5">PROJ</text>';

      buckets.slice(0, 4).forEach(function(q, idx) {{
        var remNow = q.remaining_pct != null ? Number(q.remaining_pct) : 100;
        var col = remNow < 15 ? '#fb7185' : colorOfBucket(q, idx);
        var usedSer = (q.series && q.series.length > 1) ? q.series : [100 - remNow, 100 - remNow];
        var remSer = usedSer.map(function(u){{ return Math.max(0, 100 - u); }});
        var pts = remSer.map(function(v, j) {{
          var x = padL + (j / (remSer.length - 1)) * (splitX - padL);
          return x.toFixed(1) + ',' + yOf(v).toFixed(1);
        }});
        var lineD = 'M ' + pts.join(' L ');
        var areaD = lineD + ' L ' + splitX.toFixed(1) + ',' + yOf(0).toFixed(1) + ' L ' + padL + ',' + yOf(0).toFixed(1) + ' Z';
        svg += '<path d="' + areaD + '" fill="' + col + '" opacity="0.12"/>';
        svg += '<path d="' + lineD + '" fill="none" stroke="' + col + '" stroke-width="2.4" style="filter:drop-shadow(0 0 4px ' + col + ')"/>';
        var projRem = Math.max(0, remNow - (q.burn_pct_per_hr || 0) * Math.min(8, q.reset_in_hours || 5));
        svg += '<line x1="' + splitX.toFixed(1) + '" y1="' + yOf(remNow).toFixed(1) + '" x2="' + (W - padR) + '" y2="' + yOf(projRem).toFixed(1) + '" stroke="' + col + '" stroke-width="1.8" stroke-dasharray="4 3"/>';
        svg += '<circle cx="' + splitX.toFixed(1) + '" cy="' + yOf(remNow).toFixed(1) + '" r="3.2" fill="' + col + '"/>';
      }});
      svg += '</svg>';
      chartEl.innerHTML = svg;

      legEl.innerHTML = buckets.slice(0, 3).map(function(q, idx) {{
        var remNow = q.remaining_pct != null ? Number(q.remaining_pct) : 100;
        var col = remNow < 15 ? '#fb7185' : colorOfBucket(q, idx);
        var nm = String(q.group || q.provider || 'AI').split('·')[0].trim();
        return '<span class="lim-tag"><span class="lim-dot" style="background:' + col + '"></span>' + nm + ' ' + remNow.toFixed(0) + '%</span>';
      }}).join('');
    }}

    var b5h = [], bWk = [], bMo = [];
    list.forEach(function(q) {{
      var cls = classifyWindow(q);
      if (cls === '5h') b5h.push(q);
      else if (cls === 'monthly') bMo.push(q);
      else bWk.push(q);
    }});
    renderWindowChart('chart5h', 'pill5h', 'leg5h', b5h, 'No active 5H limit');
    renderWindowChart('chartWeekly', 'pillWeekly', 'legWeekly', bWk, 'No active weekly limit');
    renderWindowChart('chartMonthly', 'pillMonthly', 'legMonthly', bMo, 'No active monthly limit');

    // Local Server AI Engine stats & local downloaded models
    var procs = (tele && tele.ai_processes) || [];
    var stats = (tele && tele.ai_local_stats) || {{ conversations_count: 1, installed_skills: 48 }};
    var lm = (tele && tele.local_models) || {{}};
    var ollModels = lm.ollama_models || [];
    var imgM = lm.image_model || {{}};
    var totCpu = procs.reduce(function(a, p){{ return a + (p.cpu_pct || 0); }}, 0);
    document.getElementById('agyProcBig').textContent = String(procs.length);
    var localTag = (ollModels.length ? 'LLM 4.4G' : 'NO LLM') + ' · ' + (imgM.ready ? 'IMG 4.0G' : 'NO IMG');
    document.getElementById('agyMetaSub').textContent = localTag + ' · ' + (stats.installed_skills || 48) + ' SKILLS';
    document.getElementById('agyCpuArc').innerHTML = arcSvg(Math.min(100, totCpu), '#38bdf8', totCpu.toFixed(0) + '%', 'AI CPU');
    var pRows = procs.slice(0, 3).map(function(p) {{
      return '<div class="brow"><span class="bname">' + p.tool + ' #' + p.pid + '</span>' +
        '<div class="btrack"><div class="bfill" style="width:' + Math.max(10, Math.min(100, p.mem_pct * 8 + p.cpu_pct)) + '%;background:linear-gradient(90deg,#38bdf8,#a78bfa)"></div></div>' +
        '<span class="bval">' + Math.round(p.uptime_min) + 'm</span></div>';
    }});
    if (!pRows.length) pRows = ['<div class="sub">Server AI idle (0 active sessions)</div>'];
    document.getElementById('agyBars').innerHTML = pRows.join('');
  }}

  phonebox.on('push', function(d) {{
    renderAlertBanner(d);
    var t = pickPush(d, 'pb_telemetry');
    if (t) {{
      if (switchHoldProv && Date.now() < switchHoldUntil && t.accounts) {{
        var incoming = t.accounts.find(function(x) {{ return x.id === switchHoldProv; }});
        var confirmed = incoming && (incoming.logged_accounts || []).some(function(acc) {{
          return acc.active && Number(acc.slot) === switchHoldSlot;
        }});
        if (confirmed) {{
          switchHoldUntil = 0;
        }} else {{
          var held = lastAccts.find(function(x) {{ return x.id === switchHoldProv; }});
          if (held) {{
            t.accounts = t.accounts.map(function(x) {{ return x.id === switchHoldProv ? held : x; }});
          }}
        }}
      }}
      tele = t;
      drawAi();
    }}
  }});
  drawAi();
</script>"""


def build_local_projects_html() -> str:
    return f"""<style>{LIQUID_GLASS_CSS}
  .proj-grid {{ grid-template-columns: 7fr 5fr; grid-template-rows: 1.1fr 0.9fr; }}
  .p-main {{ grid-row: 1 / -1; }}
  .p-item {{
    background: rgba(255,255,255,0.055); border: 1px solid rgba(255,255,255,0.14);
    border-radius: 1.5vh; padding: 1.1vh 1vw; display: flex; flex-direction: column; gap: 0.7vh;
  }}
  .mod-bar {{ display: flex; height: 1.5vh; border-radius: 99px; overflow: hidden; gap: 2px; background: rgba(255,255,255,0.07); }}
</style>
{AMBIENT_HTML}
<div class="shell">
  <div id="alertBar" class="alert-bar"></div>
  <div class="grid proj-grid">
    <div class="glass p-main">
      <div class="hdr"><span>LOCAL SERVER PROJECTS (~ &amp; /var/www)</span><span id="projCountPill" class="pill ok">LOCAL ONLY</span></div>
      <div id="projCards" style="display:flex;flex-direction:column;gap:1.1vh;flex:1;justify-content:center;margin-top:0.6vh"></div>
    </div>

    <div class="glass">
      <div class="hdr"><span>STORAGE FOOTPRINT GRAPH (MB)</span><span id="totSizePill" class="pill">0 MB</span></div>
      <div id="sizeBars" class="bars" style="margin-top:0.6vh"></div>
    </div>

    <div class="glass">
      <div class="hdr"><span>LOCAL SERVICE LATENCY GRAPH</span><span id="svcPill" class="pill ok">ONLINE</span></div>
      <div id="svcSparkBox" style="flex:1;display:flex;flex-direction:column;justify-content:space-between;min-height:0;margin-top:0.5vh"></div>
    </div>
  </div>
</div>
<script>
{SHARED_JS}
  var tele = null;
  var MPAL = ['#38bdf8', '#a78bfa', '#34d399', '#fbbf24'];

  function fmtMb(mb) {{
    return mb >= 1024 ? ((mb / 1024).toFixed(2) + ' GB') : (Math.round(mb) + ' MB');
  }}

  function drawProjects() {{
    var projs = (tele && tele.local_projects) || [
      {{ name: 'phonebox-monitor', path: '~/phonebox-monitor', size_mb: 1, file_count: 12, branch: 'local', modified_files: 0, running_procs: 1, status: 'ACTIVE', modules: [] }}
    ];

    document.getElementById('projCountPill').textContent = projs.length + ' ON SERVER';

    document.getElementById('projCards').innerHTML = projs.slice(0, 3).map(function(p) {{
      var mods = p.modules || [];
      var mTot = mods.reduce(function(a, m){{ return a + Math.max(1, m.size_mb); }}, 0) || 1;
      var segs = mods.length
        ? mods.map(function(m, idx) {{
            var w = Math.max(8, 100 * Math.max(1, m.size_mb) / mTot);
            return '<div style="width:' + w.toFixed(1) + '%;background:' + MPAL[idx % 4] + '" title="' + m.name + '"></div>';
          }}).join('')
        : '<div style="width:100%;background:#38bdf8"></div>';
      var modLegend = mods.slice(0, 3).map(function(m, idx) {{
        return '<span style="color:' + MPAL[idx % 4] + ';font-weight:700">● ' + m.name + '</span> (' + fmtMb(m.size_mb) + ')';
      }}).join('  ');

      return '<div class="p-item">' +
        '<div style="display:flex;justify-content:space-between;align-items:center">' +
          '<div><span style="font-size:2.5vh;font-weight:800;color:#fff">' + p.name + '</span> ' +
          '<span class="sub" style="font-size:1.75vh">· ' + p.branch + ' · ' + p.file_count + ' files</span></div>' +
          '<span class="pill ' + (p.status === 'ACTIVE' ? 'ok' : '') + '">' + p.status + ' · ' + fmtMb(p.size_mb) + '</span>' +
        '</div>' +
        '<div class="mod-bar">' + segs + '</div>' +
        '<div class="sub" style="font-size:1.7vh;display:flex;justify-content:space-between">' +
          '<span>' + (modLegend || p.path) + '</span>' +
          '<span>' + (p.modified_files ? (p.modified_files + ' modified') : 'clean tree') + '</span>' +
        '</div>' +
      '</div>';
    }}).join('');

    var maxMb = Math.max.apply(null, projs.map(function(p){{ return Math.sqrt(Math.max(1, p.size_mb)); }}).concat([1]));
    var sumMb = projs.reduce(function(a, p){{ return a + (p.size_mb || 0); }}, 0);
    document.getElementById('totSizePill').textContent = fmtMb(sumMb);
    document.getElementById('sizeBars').innerHTML = projs.slice(0, 4).map(function(p, idx) {{
      var w = Math.max(8, 100 * Math.sqrt(Math.max(1, p.size_mb)) / maxMb);
      return '<div class="brow"><span class="bname">' + p.name + '</span>' +
        '<div class="btrack"><div class="bfill" style="width:' + w.toFixed(1) + '%;background:' + MPAL[idx % 4] + '"></div></div>' +
        '<span class="bval">' + fmtMb(p.size_mb) + '</span></div>';
    }}).join('');

    var sites = (tele && tele.sites) || [{{ name: 'PhoneBox Agent', up: true, latency_ms: 2, history_ms: [2,2,3,2,2] }}];
    var s0 = sites[0] || {{ name: 'Local Agent', up: true, latency_ms: 2, history_ms: [2,2] }};
    var sp = document.getElementById('svcPill');
    sp.textContent = s0.up ? (s0.latency_ms + ' ms') : 'DOWN';
    sp.className = 'pill ' + (s0.up ? 'ok' : 'err');
    document.getElementById('svcSparkBox').innerHTML =
      '<div class="sub">' + s0.name + ' (127.0.0.1)</div>' +
      '<div style="flex:1;min-height:0;margin-top:0.5vh">' + areaSvg(s0.history_ms || [2,2], 50, s0.up ? '#34d399' : '#fb7185', 'gLocalSvc', 0) + '</div>';
  }}

  phonebox.on('push', function(d) {{
    renderAlertBanner(d);
    var t = pickPush(d, 'pb_telemetry');
    if (t) {{ tele = t; drawProjects(); }}
  }});
  drawProjects();
</script>"""


def build_digital_clock_html() -> str:
    return f"""<style>{LIQUID_GLASS_CSS}
  .clk-grid {{ grid-template-columns: repeat(12, 1fr); grid-template-rows: 1.28fr 0.72fr; }}
  .hero-clk {{ grid-column: 1 / -1; display: flex; flex-direction: row; align-items: center; justify-content: space-between; padding: 1.8vh 3vw; }}
  .c4 {{ grid-column: span 4; }}
  .time-wrap {{ display: flex; align-items: baseline; gap: 1vw; }}
  .hhmm {{
    font-size: 17.5vh; font-weight: 900; line-height: 0.92; letter-spacing: -0.04em;
    background: linear-gradient(180deg, #ffffff 15%, rgba(186, 230, 253, 0.78) 100%);
    -webkit-background-clip: text; -webkit-text-fill-color: transparent;
    filter: drop-shadow(0 8px 26px rgba(56, 189, 248, 0.25));
  }}
  .secs {{ font-size: 6.8vh; font-weight: 800; color: var(--cyan); text-shadow: 0 0 18px rgba(56,189,248,0.55); }}
  .date-line {{ font-size: 2.9vh; font-weight: 600; color: rgba(241,245,249,0.85); letter-spacing: 0.04em; margin-top: 0.8vh; }}
  .sec-ring {{ width: 19vh; height: 19vh; flex-shrink: 0; }}
  .hero-rings {{ display: flex; align-items: center; gap: 1.6vw; flex-shrink: 0; }}
  @keyframes battPulse {{
    0%, 100% {{ filter: drop-shadow(0 0 6px rgba(52,211,153,0.45)); transform: scale(1); }}
    50% {{ filter: drop-shadow(0 0 16px rgba(52,211,153,0.85)); transform: scale(1.03); }}
  }}
  .batt-charging {{ animation: battPulse 1.8s ease-in-out infinite; }}
  .wk-bars {{ display: grid; grid-template-columns: repeat(7, 1fr); gap: 0.6vw; flex: 1; min-height: 0; align-items: end; padding-top: 1vh; }}
  .wk-col {{ display: flex; flex-direction: column; align-items: center; gap: 0.4vh; height: 100%; justify-content: flex-end; font-size: 1.55vh; font-weight: 700; color: var(--muted); }}
  .wk-bar {{ width: 100%; border-radius: 6px; background: rgba(255,255,255,0.12); min-height: 12%; }}
</style>
{AMBIENT_HTML}
<div class="shell">
  <div id="alertBar" class="alert-bar"></div>
  <div class="grid clk-grid">
    <div class="glass hero-clk">
      <div>
        <div class="hdr" style="margin-bottom:0.6vh"><span id="hostBadge">ARGES SERVER CHRONOMETER</span><span id="tzPill" class="pill ok">LIVE</span></div>
        <div class="time-wrap">
          <div id="hhmm" class="hhmm">12:00</div>
          <div id="secs" class="secs">:00</div>
          <div id="ampm" class="pill ok" style="font-size:2.4vh;padding:0.45vh 1vw;align-self:center;margin-left:0.4vw">AM</div>
        </div>
        <div id="dateLine" class="date-line">Thursday · 10 December 2026</div>
      </div>
      <div class="hero-rings">
        <div id="battRing" class="sec-ring"></div>
        <div id="secRing" class="sec-ring"></div>
      </div>
    </div>

    <div class="glass c4">
      <div class="hdr"><span>DAY PROGRESS GRAPH</span><span id="dayPctPill" class="pill">0%</span></div>
      <div id="dayWave" style="flex:1;min-height:0;margin-top:0.5vh"></div>
    </div>

    <div class="glass c4">
      <div class="hdr"><span>WEEK TIMELINE</span><span id="wkPill" class="pill">DAY 4/7</span></div>
      <div id="wkBars" class="wk-bars"></div>
    </div>

    <div class="glass c4">
      <div class="hdr"><span>SERVER UPTIME & PULSE</span><span id="upPill" class="pill ok">UP 0.0h</span></div>
      <div id="pulseWave" style="flex:1;min-height:0;margin-top:0.5vh"></div>
    </div>
  </div>
</div>
<script>
{SHARED_JS}
  var tele = null, st = null, cpuPulse = [4,5,4,6,4,5];
  var DAYS = ['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
  var MONTHS = ['January','February','March','April','May','June','July','August','September','October','November','December'];
  var WK = ['M','T','W','T','F','S','S'];

  function tickClock() {{
    var now = new Date();
    var h = now.getHours(), m = now.getMinutes(), s = now.getSeconds();
    var h12 = (h % 12) || 12;
    var ampm = h >= 12 ? 'PM' : 'AM';
    var pad = function(n){{ return n < 10 ? '0' + n : String(n); }};
    document.getElementById('hhmm').textContent = h12 + ':' + pad(m);
    document.getElementById('secs').textContent = ':' + pad(s);
    var apEl = document.getElementById('ampm');
    if (apEl) apEl.textContent = ampm;
    document.getElementById('dateLine').textContent = DAYS[now.getDay()] + '  ·  ' + now.getDate() + ' ' + MONTHS[now.getMonth()] + ' ' + now.getFullYear();

    var tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'LOCAL';
    document.getElementById('tzPill').textContent = tz;
    if (st && st.host) document.getElementById('hostBadge').textContent = st.host.toUpperCase() + ' · LIQUID CHRONOMETER';

    var secPct = (s / 60) * 100;
    document.getElementById('secRing').innerHTML = arcSvg(secPct, '#38bdf8', pad(s) + 's', 'SECONDS');

    var pb = (tele && tele.phone_battery) || null;
    if (!pb) {{
      try {{ if (window.parent && window.parent.phoneboxBattery) pb = window.parent.phoneboxBattery(); }} catch (_) {{}}
    }}
    var brEl = document.getElementById('battRing');
    if (brEl) {{
      if (pb && pb.level != null) {{
        var blvl = Math.max(0, Math.min(100, Math.round(pb.level)));
        var bchg = !!(pb.charging || pb.plugged);
        var bcol = bchg ? '#34d399' : (blvl < 20 ? '#fb7185' : (blvl < 50 ? '#fbbf24' : '#34d399'));
        brEl.className = 'sec-ring' + (bchg ? ' batt-charging' : '');
        brEl.innerHTML = arcSvg(blvl, bcol, blvl + '%', bchg ? '⚡ CHARGING' : 'BATTERY');
      }} else {{
        brEl.className = 'sec-ring';
        brEl.innerHTML = arcSvg(0, '#64748b', '--%', 'PHONE');
      }}
    }}

    var daySec = h * 3600 + m * 60 + s;
    var dayPct = (daySec / 86400) * 100;
    document.getElementById('dayPctPill').textContent = dayPct.toFixed(1) + '%';

    // Solar sine curve across 24h with current position dot
    var W = 240, H = 56;
    var pts = [];
    for (var i = 0; i <= 24; i++) {{
      var x = (i / 24) * W;
      var y = H - 8 - Math.sin((i / 24) * Math.PI) * (H - 16);
      pts.push(x.toFixed(1) + ',' + y.toFixed(1));
    }}
    var curX = (dayPct / 100) * W;
    var curY = H - 8 - Math.sin((dayPct / 100) * Math.PI) * (H - 16);
    document.getElementById('dayWave').innerHTML =
      '<svg viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none">' +
        '<path d="M ' + pts.join(' L ') + ' L ' + W + ',' + H + ' L 0,' + H + ' Z" fill="rgba(56,189,248,0.16)"/>' +
        '<path d="M ' + pts.join(' L ') + '" fill="none" stroke="#38bdf8" stroke-width="2.2"/>' +
        '<circle cx="' + curX.toFixed(1) + '" cy="' + curY.toFixed(1) + '" r="4.5" fill="#fbbf24" style="filter:drop-shadow(0 0 6px #fbbf24)"/>' +
      '</svg>';

    var isoDay = ((now.getDay() + 6) % 7); // 0=Mon..6=Sun
    document.getElementById('wkPill').textContent = 'DAY ' + (isoDay + 1) + ' / 7';
    document.getElementById('wkBars').innerHTML = WK.map(function(lbl, idx) {{
      var fill = idx < isoDay ? 100 : (idx === isoDay ? Math.max(25, dayPct) : 18);
      var col = idx === isoDay ? 'linear-gradient(180deg,#38bdf8,#818cf8)' : (idx < isoDay ? 'rgba(52,211,153,0.65)' : 'rgba(255,255,255,0.10)');
      return '<div class="wk-col"><div class="wk-bar" style="height:' + fill.toFixed(0) + '%;background:' + col + '"></div><span>' + lbl + '</span></div>';
    }}).join('');

    var upSec = (st && st.pc && st.pc.uptimeSec) || (tele && tele.uptime_sec) || 0;
    var upH = (upSec / 3600).toFixed(1);
    document.getElementById('upPill').textContent = 'UP ' + upH + 'h';
    document.getElementById('pulseWave').innerHTML = areaSvg(cpuPulse, 100, '#34d399', 'gPulse', 0);
  }}

  phonebox.on('state', function(d) {{
    st = d;
    if (d && d.pc && d.pc.cpu != null) {{
      cpuPulse.push(d.pc.cpu);
      if (cpuPulse.length > 40) cpuPulse.shift();
    }}
  }});
  phonebox.on('push', function(d) {{
    renderAlertBanner(d);
    var t = pickPush(d, 'pb_telemetry');
    if (t) {{
      tele = t;
      if (t.history && t.history.cpu && t.history.cpu.length > 3) cpuPulse = t.history.cpu.slice(-40);
    }}
  }});
  setInterval(tickClock, 1000);
  tickClock();
</script>"""


def build_pages_list() -> list[dict]:
    return [
        {
            "id": "system-usage",
            "title": "System Usage",
            "icon": "📊",
            "enabled": True,
            "widgets": [
                {
                    "id": "lg-system",
                    "type": "html",
                    "x": 0,
                    "y": 0,
                    "w": 12,
                    "h": 6,
                    "options": {"html": build_system_usage_html(), "url": "", "transparent": True},
                }
            ],
        },
        {
            "id": "ai-usage",
            "title": "AI Usage",
            "icon": "⚡",
            "enabled": True,
            "widgets": [
                {
                    "id": "lg-ai",
                    "type": "html",
                    "x": 0,
                    "y": 0,
                    "w": 12,
                    "h": 6,
                    "options": {"html": build_ai_usage_html(), "url": "", "transparent": True},
                }
            ],
        },
        {
            "id": "projects",
            "title": "Projects",
            "icon": "🚀",
            "enabled": True,
            "widgets": [
                {
                    "id": "lg-projects",
                    "type": "html",
                    "x": 0,
                    "y": 0,
                    "w": 12,
                    "h": 6,
                    "options": {"html": build_local_projects_html(), "url": "", "transparent": True},
                }
            ],
        },
        {
            "id": "digital-clock",
            "title": "Digital Clock",
            "icon": "🕒",
            "enabled": True,
            "widgets": [
                {
                    "id": "lg-clock",
                    "type": "html",
                    "x": 0,
                    "y": 0,
                    "w": 12,
                    "h": 6,
                    "options": {"html": build_digital_clock_html(), "url": "", "transparent": True},
                }
            ],
        },
    ]


def main() -> None:
    pages = build_pages_list()
    out_dir = Path(__file__).resolve().parent
    export_path = out_dir / "phonebox-pages.json"
    export_path.write_text(json.dumps({"phonebox": "pages", "version": 1, "pages": pages}, indent=2), encoding="utf-8")
    print(f"Exported {len(pages)} Liquid Glass sections -> {export_path}")

    req_get = urllib.request.Request(
        "http://127.0.0.1:8765/api/settings",
        headers={"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765"},
    )
    with urllib.request.urlopen(req_get, timeout=5) as resp:
        settings = json.loads(resp.read().decode("utf-8"))

    settings["pages"] = pages
    settings["nvidiaSmi"] = False
    settings["antigravity"] = {"sessions": True, "shareSessionTitles": True}
    settings.setdefault("claude", {}).update({"shareConversation": True, "shareSessionTitles": True})
    settings.setdefault("codexBar", {}).update({"providers": ["claude", "codex", "antigravity", "vibe"], "codexLiveQuota": True})
    shortcuts = [s for s in (settings.get("shortcuts") or []) if not str(s.get("id", "")).startswith("switch-ai-")]
    for pid, lbl, col in (
        ("antigravity", "Switch Antigravity", "#38bdf8"),
        ("codex", "Switch Codex", "#fbbf24"),
        ("claude", "Switch Claude", "#34d399"),
        ("kimi", "Switch Kimi", "#a78bfa"),
    ):
        shortcuts.append(
            {
                "id": f"switch-ai-{pid}",
                "label": lbl,
                "icon": "🔄",
                "color": col,
                "cmd": "/usr/bin/python3",
                "args": f"{out_dir / 'switch_account.py'} {pid}",
                "toggle": False,
                "value": {"min": 1, "max": 20, "step": 1},
            }
        )
    settings["shortcuts"] = shortcuts
    settings["night"]["enabled"] = False
    disp = settings.setdefault("display", {})
    disp.update(
        {
            "hour12": True,
            "orientation": "landscape",
            "keepAwake": True,
            "openOnConnect": True,
            "pin": True,
            "pixelShift": True,
            "pixelShiftDistance": 4,
            "rotationEnabled": True,
            "rotationSec": 18,
            "idleDimMin": 2,
            "notifySound": True,
            "vibrate": True,
        }
    )

    req_put = urllib.request.Request(
        "http://127.0.0.1:8765/api/settings",
        data=json.dumps(settings).encode("utf-8"),
        method="PUT",
        headers={
            "Content-Type": "application/json",
            "Host": "127.0.0.1:8765",
            "Origin": "http://127.0.0.1:8765",
        },
    )
    with urllib.request.urlopen(req_put, timeout=5) as resp:
        print("Applied live Liquid Glass pages:", resp.status, resp.read().decode("utf-8")[:160])

    req_ref = urllib.request.Request(
        "http://127.0.0.1:8765/api/refresh?reload=true",
        data=b"",
        method="POST",
        headers={"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765"},
    )
    with urllib.request.urlopen(req_ref, timeout=5) as resp:
        print("Reloaded phone panel:", resp.status)


if __name__ == "__main__":
    main()
