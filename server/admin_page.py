"""Admin panel HTML (VPS-only via /panel, password-gated data).

Self-contained: no external JS/CSS. Hand-rolled SVG bar charts — zero
dependencies, works offline. The page itself carries no secrets: without
a valid session every data endpoint answers 401, so the page only shows
the login form.
"""

PANEL_PAGE = """<!DOCTYPE html>
<html lang="pl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="robots" content="noindex, nofollow">
<title>Panel — Za Ile Przejadę?</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif;
         background: #f4f6f8; color: #1a2a3a; padding: 24px; }
  h1 { font-size: 1.3rem; margin-bottom: 4px; }
  .sub { color: #667; font-size: .85rem; margin-bottom: 20px; }
  .wrap { max-width: 1100px; margin: 0 auto; }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
           gap: 12px; margin-bottom: 20px; }
  .card { background: #fff; border: 1px solid #e3e8ee; border-radius: 10px;
          padding: 14px 16px; }
  .card .v { font-size: 1.7rem; font-weight: 700; }
  .card .l { color: #667; font-size: .78rem; text-transform: uppercase;
             letter-spacing: .04em; margin-top: 2px; }
  .card .v.red { color: #e74c3c; } .card .v.orange { color: #f39c12; }
  .box { background: #fff; border: 1px solid #e3e8ee; border-radius: 10px;
         padding: 16px 18px; margin-bottom: 20px; }
  .box h2 { font-size: .95rem; margin-bottom: 12px; color: #445; }
  .box h3 { font-size: .82rem; margin: 0 0 8px; color: #556; }
  table { width: 100%; border-collapse: collapse; font-size: .85rem; }
  td, th { padding: 6px 8px; border-bottom: 1px solid #eef1f4; text-align: left; }
  th { color: #667; font-weight: 600; font-size: .75rem; text-transform: uppercase; }
  #login { max-width: 360px; margin: 12vh auto 0; text-align: center; }
  #login input { width: 100%; padding: 12px; font-size: 1rem; margin: 14px 0;
                 border: 1px solid #ccd; border-radius: 8px; }
  #login button, #logout { padding: 10px 22px; font-size: 1rem; border: 0;
                 border-radius: 8px; background: #2A5BD5; color: #fff;
                 cursor: pointer; }
  #login .err { color: #e74c3c; font-size: .85rem; min-height: 1.2em; }
  .viewbar { display: flex; align-items: center; gap: 8px; margin-bottom: 16px;
             flex-wrap: wrap; }
  .view-btn { padding: 7px 14px; border: 1px solid #ccd; border-radius: 8px;
              background: #fff; cursor: pointer; font-size: .85rem; }
  .view-btn.active { background: #2A5BD5; color: #fff; border-color: #2A5BD5; }
  .date-inp { padding: 6px 8px; border: 1px solid #ccd; border-radius: 8px;
              font-size: .85rem; }
  .hidden { display: none !important; }
  svg text { font-family: system-ui, sans-serif; }
  .legend { display: flex; gap: 16px; font-size: .78rem; color: #667;
            margin-bottom: 8px; flex-wrap: wrap; }
  .legend i { display: inline-block; width: 10px; height: 10px;
              border-radius: 2px; margin-right: 5px; vertical-align: -1px; }
  .legend i.line { width: 16px; height: 3px; border-radius: 1px;
                   vertical-align: 2px; }
  #ch-vis { position: relative; }
  .chart-tip { position: absolute; z-index: 20; pointer-events: none;
               max-width: 270px; background: #0d2137; color: #fff;
               border-radius: 8px; padding: 8px 10px; font-size: .78rem;
               line-height: 1.45; box-shadow: 0 4px 14px rgba(0,0,0,.25); }
  .chart-tip .mut { color: #b9c7d4; font-size: .74rem; }
  #dash { display: none; }
  .cols { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
  @media (max-width: 800px) { .cols { grid-template-columns: 1fr; } }
  .mut { color: #99a; font-size: .8rem; }
  .chip { display: inline-block; padding: 2px 9px; border-radius: 12px;
          font-size: .72rem; font-weight: 600; margin: 1px 3px 1px 0;
          white-space: nowrap; }
  .chip.red { background: #fdecea; color: #c0392b; }
  .chip.orange { background: #fef3e2; color: #b26a00; }
  .chip.blue { background: #e8f4fd; color: #1a5276; }
  .chip.gray { background: #eef1f4; color: #667; }
  .pill { display: inline-block; padding: 4px 12px; border-radius: 20px;
          font-size: .8rem; font-weight: 600; }
  .pill.green { background: #e6f7ec; color: #1e7e34; }
  .pill.amber { background: #fef3e2; color: #b26a00; }
  .pill.red { background: #fdecea; color: #c0392b; }
  .pill.gray { background: #eef1f4; color: #667; }
  .scrollbox { max-height: 260px; overflow: auto; }
  details { margin: 4px 0; }
  summary { cursor: pointer; color: #2A5BD5; font-size: .85rem;
            padding: 4px 0; user-select: none; }
  #logout, #refresh { background: none; border: 1px solid #ccd; color: #567;
            border-radius: 8px; padding: 6px 12px; cursor: pointer;
            font-size: .8rem; }
  .sub button { margin-left: 6px; }
  .sub-actions { display: inline-flex; gap: 6px; margin-left: 6px;
                 vertical-align: middle; }
  .sub-actions button { margin-left: 0; }
  a:focus-visible, button:focus-visible, input:focus-visible,
  summary:focus-visible { outline: 3px solid #2A5BD5; outline-offset: 2px; }
  button:disabled { opacity: .55; cursor: wait; }
  .error-banner { background: #fdecea; color: #c0392b; border: 1px solid #f5c6c0;
                  border-radius: 8px; padding: 10px 12px; margin-bottom: 16px;
                  font-size: .85rem; }
  #refresh-note { white-space: nowrap; }
  html { scroll-behavior: smooth; }
  .box { scroll-margin-top: 110px; }
  .section-nav { position: sticky; top: 0; z-index: 50;
                 background: #f4f6f8; padding: 10px 0;
                 display: flex; gap: 8px; flex-wrap: wrap; }
  .nav-pill { padding: 6px 14px; border: 1px solid #ccd; border-radius: 20px;
              background: #fff; cursor: pointer; font-size: .82rem;
              color: #1a2a3a; text-decoration: none; }
  .nav-pill.active { background: #2A5BD5; color: #fff; border-color: #2A5BD5; }
  .card.clickable { cursor: pointer; }
  .card.clickable:hover { border-color: #2A5BD5; }
  @media (max-width: 640px) {
    body { padding: 12px; }
    h1 { font-size: 1.15rem; }
    .cards { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
    .card { padding: 10px 12px; }
    .card .v { font-size: 1.35rem; }
    .box { padding: 12px; }
    .section-nav { gap: 6px; padding: 8px 0; }
    .nav-pill { padding: 5px 10px; font-size: .76rem; }
    table { font-size: .78rem; }
    th, td { padding: 5px 6px; }
    #login { margin-top: 8vh; }
  }
  @media (prefers-reduced-motion: reduce) {
    html { scroll-behavior: auto; }
  }
</style>
</head>
<body>
<div id="login" class="wrap">
  <h1>🔐 Panel operatora</h1>
  <div class="sub">zaileprzeja.de</div>
  <form id="login-form">
    <input type="password" id="pw" placeholder="Hasło"
           autocomplete="current-password" aria-label="Hasło">
    <div class="err" id="err" role="status" aria-live="polite"></div>
    <button type="submit" id="login-btn">Wejdź</button>
  </form>
</div>

<div id="dash" class="wrap" style="display:none">
  <h1>Statystyki <span id="ver" style="color:#2A5BD5"></span></h1>
  <div class="sub">Czas Europe/Warsaw · <span id="refresh-note">odświeżanie co 60 s</span>
      <span class="sub-actions">
        <button id="refresh" type="button">Odśwież</button>
        <button id="logout" type="button">Wyloguj</button>
      </span></div>
  <div id="dash-error" class="error-banner hidden" role="status" aria-live="polite"></div>

  <div class="viewbar">
    <button class="view-btn active" data-days="7">7 dni</button>
    <button class="view-btn" data-days="30">30 dni</button>
    <button class="view-btn" data-view="custom">Zakres</button>
    <input type="date" id="date-from" class="date-inp hidden">
    <input type="date" id="date-to" class="date-inp hidden">
    <button id="date-apply" class="view-btn hidden">Pokaż</button>
    <button class="view-btn" id="btn-op-toggle" title="Pokaż lub ukryj własny ruch operatora">Operator: ukryty</button>
  </div>

  <div class="cards" id="kpis"></div>

  <nav class="section-nav" id="section-nav" aria-label="Sekcje panelu">
    <a class="nav-pill" href="#sec-live" data-sec="sec-live">Na żywo</a>
    <a class="nav-pill" href="#sec-operator" data-sec="sec-operator">Operator</a>
    <a class="nav-pill" href="#sec-searches" data-sec="sec-searches">Wyszukiwania</a>
    <a class="nav-pill" href="#sec-rank" data-sec="sec-rank">Popularne</a>
    <a class="nav-pill" href="#sec-req" data-sec="sec-req">Wykresy</a>
    <a class="nav-pill" href="#sec-vis" data-sec="sec-vis">Unikalne IP</a>
    <a class="nav-pill" href="#sec-gtfs" data-sec="sec-gtfs">Dane</a>
    <a class="nav-pill" href="#sec-sys" data-sec="sec-sys">System</a>
  </nav>

  <div class="box" id="sec-live">
    <h2>Stan na żywo</h2>
    <div class="legend">
      <span><i style="background:#27ae60"></i>ok</span>
      <span><i style="background:#f39c12"></i>uwaga</span>
      <span><i style="background:#e74c3c"></i>krytyczne</span>
    </div>
    <div id="live-box"><span class="mut">…</span></div>
  </div>

  <div class="box" id="sec-operator">
    <h2>Operator (to urządzenie)</h2>
    <div id="operator-status"><span class="mut">…</span></div>
    <div class="viewbar" style="margin:10px 0 0">
      <button class="view-btn hidden" id="operator-btn-exclude">Oznacz to urządzenie</button>
      <button class="view-btn hidden" id="operator-btn-include">Odznacz to urządzenie</button>
    </div>
    <div class="mut" style="margin-top:6px">Ruch operatora jest zapisywany z oznaczeniem i domyślnie
      <b>ukryty</b> w statystykach (przełącznik „Operator" u góry). Przeglądarka
      z otwartym panelem oznacza się sama. Przycisk oznacza też inne
      przeglądarki / urządzenia (zapisuje tam ciasteczko
      <span style="font-family:monospace">operator=1</span>).</div>
  </div>

  <div class="box" id="sec-searches">
    <h2>Ostatnie wyszukiwania</h2>
    <div class="legend" id="anomaly-legend">
      <span><i style="background:#e74c3c"></i>timeout / tania droższa / wygodna z więcej przesiadek</span>
      <span><i style="background:#f39c12"></i>kolejka / wolne (&gt;15 s) / tryb timeout</span>
      <span><i style="background:#2A5BD5"></i>limit 20 zł / długa (&gt;15 km)</span>
      <span><i style="background:#99a"></i>ja (ruch operatora)</span>
    </div>
    <div class="viewbar">
      <button class="view-btn active" id="flt-all">Wszystkie</button>
      <button class="view-btn" id="flt-anom">Tylko anomalie</button>
      <span class="mut" id="searches-count"></span>
    </div>
    <div class="scrollbox" style="max-height:320px"><table>
      <tr><th scope="col">kiedy</th><th scope="col">trasa</th><th scope="col">czas</th>
          <th scope="col">tania</th><th scope="col">wygodna</th><th scope="col">wynik</th></tr>
      <tbody id="t-searches"></tbody>
    </table></div>
  </div>

  <div class="box" id="sec-rank">
    <h2>Popularne trasy i przystanki</h2>
    <p class="mut" style="margin:-4px 0 10px">Zbiorcze liczby wyszukiwań, bez danych osobowych. Licznik nie obejmuje ruchu właściciela.</p>
    <div class="cols">
      <div>
        <h3>Najczęstsze pary</h3>
        <div class="scrollbox"><table>
          <tr><th>#</th><th>trasa</th><th>wyszukiwania</th></tr>
          <tbody id="t-top-pairs"></tbody>
        </table></div>
      </div>
      <div>
        <h3>Najczęstsze przystanki</h3>
        <div class="scrollbox"><table>
          <tr><th>#</th><th>przystanek</th><th>wyszukiwania</th></tr>
          <tbody id="t-top-stops"></tbody>
        </table></div>
      </div>
    </div>
  </div>

  <div class="box" id="sec-req">
    <h2>Wyszukiwania tras / dzień</h2>
    <div class="legend">
      <span><i style="background:#27ae60"></i>ok</span>
      <span><i style="background:#e74c3c"></i>timeout</span>
      <span><i style="background:#f39c12"></i>odrzucone (kolejka)</span>
    </div>
    <div id="ch-req"></div>
  </div>

  <div class="box" id="sec-vis">
    <h2>Wejścia i unikalne IP / dzień</h2>
    <div class="legend">
      <span><i style="background:#27ae60"></i>ludzie</span>
      <span><i style="background:#f39c12"></i>boty / crawlery</span>
      <span><i style="background:#99a"></i>niesklasyfikowane</span>
      <span><i class="line" style="background:#2A5BD5"></i>unikalne IP</span>
    </div>
    <div id="ch-vis"></div>
  </div>

  <div class="box" id="sec-gtfs">
    <h2>Dane GTFS</h2>
    <div id="gtfs-pill" style="margin-bottom:10px"><span class="mut">…</span></div>
    <table>
      <tr><th style="width:220px">Wersja danych</th><td id="gtfs-cur-ver">…</td></tr>
      <tr><th>Ważność rozkładów</th><td id="gtfs-cur-valid">…</td></tr>
      <tr><th>Ostatnie sprawdzenie</th><td id="gtfs-check">…</td></tr>
    </table>
    <div class="viewbar" style="margin:10px 0 0">
      <button class="view-btn" id="gtfs-btn-check">Sprawdź teraz</button>
      <button class="view-btn hidden" id="gtfs-btn-update">Aktualizuj dane</button>
      <button class="view-btn hidden" id="gtfs-btn-cancel">Anuluj plan</button>
    </div>
    <div id="gtfs-sched" class="mut" style="margin-top:8px"></div>
    <div id="gtfs-update-box" class="hidden" style="margin-top:4px">
      <div id="gtfs-diff"></div>
    </div>
    <div id="gtfs-prog" class="hidden" style="margin-top:10px">
      <div id="gtfs-prog-label" class="mut"></div>
      <div style="height:8px;background:#eef1f4;border-radius:4px;margin-top:6px;overflow:hidden">
        <div id="gtfs-prog-fill" style="height:100%;width:0;background:#2A5BD5"></div>
      </div>
    </div>
    <div id="gtfs-result" class="mut" style="margin-top:8px"></div>
  </div>

  <div class="cols" id="sec-sys">
    <div class="box"><h2>Restarty serwera</h2><div id="t-restart"></div></div>
    <div class="box"><h2>Wdrożenia (autoupdate)</h2><div id="t-updates"></div></div>
  </div>
</div>

<script nonce="__CSP_NONCE__">
'use strict';
function esc(s){const d=document.createElement('i');d.textContent=s==null?'':s;return d.innerHTML;}
function fmtTs(ts){const d=new Date(ts*1000);return d.toLocaleString('pl-PL',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});}

function login(){
  const pw = document.getElementById('pw');
  const err = document.getElementById('err');
  const btn = document.getElementById('login-btn');
  if (btn.disabled) return;
  err.textContent = '';
  btn.disabled = true;
  const label = btn.textContent;
  btn.textContent = 'Logowanie…';
  fetch('/api/admin/login', {method:'POST', credentials:'same-origin',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({password:pw.value})})
  .then(r => {
    if (r.ok) { pw.value = ''; return showDash(); }
    err.textContent = 'Błędne hasło';
    pw.select();
  })
  .catch(()=>{ err.textContent = 'Błąd połączenia'; })
  .finally(()=>{ btn.disabled = false; btn.textContent = label; });
  return false;
}
function logout(){
  fetch('/api/admin/logout',{method:'POST',credentials:'same-origin'})
    .finally(()=>{ location.reload(); });
}

function barChart(el, series){
  // series: [{name, color, values:[..]}, ...] — stacked; labels z serii 0
  const W = el.clientWidth || 900, H = 220, padL = 34, padB = 22, padT = 8;
  const labels = series[0].labels;
  const n = labels.length;
  const bw = Math.max(2, Math.floor((W-padL-8)/n) - 2);
  const max = Math.max(1, ...series.map(s=>Math.max(...s.values)));
  let x = '<svg width="100%" viewBox="0 0 '+W+' '+H+'" preserveAspectRatio="xMidYMid meet">';
  for (let g = 0; g <= 2; g++){
    const y = padT + (H-padT-padB)*g/2;
    const v = Math.round(max*(2-g)/2*10)/10;
    x += '<line x1="'+padL+'" y1="'+y+'" x2="'+W+'" y2="'+y+'" stroke="#eef1f4"/>';
    x += '<text x="'+(padL-6)+'" y="'+(y+4)+'" font-size="10" fill="#99a" text-anchor="end">'+v+'</text>';
  }
  labels.forEach((_, i)=>{
    let acc = 0;
    series.forEach(s=>{
      const bh = (s.values[i]/max)*(H-padT-padB);
      if (bh > 0){
        x += '<rect x="'+(padL+i*((W-padL-8)/n))+'" y="'+(H-padB-acc-bh)+'" '
           + 'width="'+bw+'" height="'+Math.max(bh,1)+'" fill="'+s.color+'" rx="1">'
           + '<title>'+esc(s.name)+': '+s.values[i]+'</title></rect>';
      }
      acc += bh;
    });
  });
  const every = Math.max(1, Math.round(n/8));
  labels.forEach((lab, i)=>{
    if (i % every === 0)
      x += '<text x="'+(padL+i*((W-padL-8)/n)+bw/2)+'" y="'+(H-6)+'" font-size="10" fill="#99a" text-anchor="middle">'+esc(String(lab).slice(5))+'</text>';
  });
  x += '</svg>';
  const totals = series.map(function(s){
    return s.name + ': ' + s.values.reduce(function(a,b){ return a + b; }, 0);
  }).join(', ');
  el.setAttribute('role', 'img');
  el.setAttribute('aria-label', 'Wykres słupkowy. ' + totals);
  el.innerHTML = x;
}

function visitChart(el, days, daily){
  // Stacked human/bot visits + unique-IP line. Unique IPs are a subset
  // dimension, so they must not be stacked on top of visits.
  const W = el.clientWidth || 900, H = 240, padL = 34, padB = 24, padT = 8;
  const n = Math.max(1, days.length);
  const rows = days.map(function(day){ return daily[day] || {}; });
  const visits = rows.map(function(r){ return r.visits == null ? null : (r.visits || 0); });
  const humans = rows.map(function(r, i){ return visits[i] == null ? 0 : (r.human_visits || 0); });
  const bots = rows.map(function(r, i){ return visits[i] == null ? 0 : (r.bot_visits || 0); });
  const unknown = rows.map(function(r, i){ return visits[i] == null ? 0 : (r.unknown_visits || 0); });
  const uniques = rows.map(function(r){ return r.visitors == null ? null : (r.visitors || 0); });
  const knownVisits = visits.filter(function(v){ return v != null; });
  const knownUniques = uniques.filter(function(v){ return v != null; });
  const max = Math.max(1, ...knownVisits, ...knownUniques);
  const plotH = H - padT - padB;
  const slot = (W - padL - 8) / n;
  const bw = Math.max(3, Math.floor(slot * 0.55));
  let x = '<svg width="100%" viewBox="0 0 '+W+' '+H+'" preserveAspectRatio="xMidYMid meet">';
  for (let g = 0; g <= 2; g++){
    const y = padT + plotH * g / 2;
    const v = Math.round(max * (2 - g) / 2 * 10) / 10;
    x += '<line x1="'+padL+'" y1="'+y+'" x2="'+W+'" y2="'+y+'" stroke="#eef1f4"/>';
    x += '<text x="'+(padL-6)+'" y="'+(y+4)+'" font-size="10" fill="#99a" text-anchor="end">'+v+'</text>';
  }
  rows.forEach(function(r, i){
    const cx = padL + i * slot + slot / 2;
    if (visits[i] != null) {
      const hh = (humans[i] / max) * plotH;
      const bb = (bots[i] / max) * plotH;
      const uu = (unknown[i] / max) * plotH;
      const base = H - padB;
      const title = days[i] + ': wejścia ' + visits[i] +
        ', ludzie ' + humans[i] + ', boty ' + bots[i] +
        ', niesklasyfikowane ' + unknown[i];
      if (uu > 0) x += '<rect x="'+(cx-bw/2)+'" y="'+(base-uu)+'" width="'+bw+
        '" height="'+Math.max(uu,1)+'" fill="#99a" rx="1"><title>'+esc(title)+'</title></rect>';
      if (hh > 0) x += '<rect x="'+(cx-bw/2)+'" y="'+(base-uu-hh)+'" width="'+bw+
        '" height="'+Math.max(hh,1)+'" fill="#27ae60" rx="1"><title>'+esc(title)+'</title></rect>';
      if (bb > 0) x += '<rect x="'+(cx-bw/2)+'" y="'+(base-uu-hh-bb)+'" width="'+bw+
        '" height="'+Math.max(bb,1)+'" fill="#f39c12" rx="1"><title>'+esc(title)+'</title></rect>';
    }
    x += '<rect class="chart-hit" data-i="'+i+'" x="'+(padL+i*slot)+'" y="'+padT+
      '" width="'+slot+'" height="'+plotH+'" fill="transparent"></rect>';
  });
  let points = [];
  rows.forEach(function(r, i){
    if (uniques[i] == null) return;
    const cx = padL + i * slot + slot / 2;
    const cy = H - padB - (uniques[i] / max) * plotH;
    points.push([cx, cy, i]);
  });
  if (points.length > 1) {
    x += '<polyline fill="none" stroke="#2A5BD5" stroke-width="2" points="' +
      points.map(function(p){ return p[0] + ',' + p[1]; }).join(' ') + '"/>';
  }
  points.forEach(function(p){
    x += '<circle cx="'+p[0]+'" cy="'+p[1]+'" r="3" fill="#2A5BD5">' +
      '<title>'+esc(days[p[2]] + ': unikalne IP ' + uniques[p[2]])+'</title></circle>';
  });
  const every = Math.max(1, Math.round(n / 8));
  days.forEach(function(lab, i){
    if (i % every === 0)
      x += '<text x="'+(padL+i*slot+slot/2)+'" y="'+(H-6)+'" font-size="10" fill="#99a" text-anchor="middle">'+
        esc(String(lab).slice(5))+'</text>';
  });
  x += '</svg>';
  const totalVisits = knownVisits.reduce(function(a,b){ return a+b; }, 0);
  const totalBots = bots.reduce(function(a,b){ return a+b; }, 0);
  const totalUnknown = unknown.reduce(function(a,b){ return a+b; }, 0);
  el.setAttribute('role', 'img');
  el.setAttribute('aria-label',
    'Wykres wejść: ' + totalVisits + ' wszystkich, ' + totalBots +
    ' botów, ' + totalUnknown + ' niesklasyfikowanych, unikalne IP w zakresie.');
  el.innerHTML = x;

  const tip = document.createElement('div');
  tip.className = 'chart-tip hidden';
  el.appendChild(tip);
  const tipHtml = function(day, r){
    const parts = ['<b>'+esc(day)+'</b>'];
    if (r.visits == null) {
      parts.push('<span class="mut">wejścia: brak danych dla tego dnia</span>');
    } else {
      parts.push('wszystkie wejścia: ' + r.visits);
      parts.push('ludzie: ' + (r.human_visits || 0) + ' · boty: ' + (r.bot_visits || 0));
      if (r.unknown_visits) {
        parts.push('<span class="mut">niesklasyfikowane: ' + r.unknown_visits +
          ' (sprzed klasyfikacji)</span>');
      }
      const entries = Object.keys(r.bots || {}).sort(function(a,b){
        return (r.bots[b] || 0) - (r.bots[a] || 0);
      });
      if (entries.length) {
        parts.push('<span class="mut">boty: ' + esc(entries.slice(0, 8).map(function(k){
          return k + ' ' + r.bots[k];
        }).join(', ')) + (entries.length > 8 ? ', …' : '') + '</span>');
      } else if (r.bots_known) {
        parts.push('<span class="mut">boty: brak</span>');
      }
      if (!r.bots_known && !r.unknown_visits) {
        parts.push('<span class="mut">boty: brak pełnych danych (klasyfikacja od ' +
          esc(window.__botsSince || 'ostatniego wdrożenia') + ')</span>');
      }
    }
    parts.push('unikalne IP: ' + (r.visitors == null ? '—' : r.visitors));
    return parts.join('<br>');
  };
  const place = function(ev){
    const box = el.getBoundingClientRect();
    let left = ev.clientX - box.left + 12;
    let top = ev.clientY - box.top + 12;
    tip.classList.remove('hidden');
    if (left + tip.offsetWidth > el.clientWidth) left = Math.max(4, left - tip.offsetWidth - 24);
    if (top + tip.offsetHeight > el.clientHeight) top = Math.max(4, top - tip.offsetHeight - 20);
    tip.style.left = left + 'px';
    tip.style.top = top + 'px';
  };
  el.querySelectorAll('.chart-hit').forEach(function(hit){
    const i = Number(hit.dataset.i);
    const show = function(ev){ tip.innerHTML = tipHtml(days[i], rows[i]); place(ev); };
    hit.addEventListener('mouseenter', show);
    hit.addEventListener('mousemove', show);
    hit.addEventListener('mouseleave', function(){ tip.classList.add('hidden'); });
    hit.setAttribute('tabindex', '0');
    hit.addEventListener('focus', function(){
      const box = hit.getBoundingClientRect();
      const elBox = el.getBoundingClientRect();
      tip.innerHTML = tipHtml(days[i], rows[i]);
      tip.classList.remove('hidden');
      tip.style.left = Math.max(4, Math.min(box.left - elBox.left, el.clientWidth - 280)) + 'px';
      tip.style.top = Math.max(4, box.top - elBox.top + 8) + 'px';
    });
    hit.addEventListener('blur', function(){ tip.classList.add('hidden'); });
  });
}

let refreshTimer = null;
const view = { from: null, to: null };   // 'YYYY-MM-DD' × 2
function ymd(d){
  const p = n => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}
function shiftDays(days){
  const d = new Date();
  d.setDate(d.getDate() - (days - 1));
  return ymd(d);
}
async function showDash(){
  document.getElementById('login').style.display='none';
  document.getElementById('dash').style.display='block';
  if (!view.from){ setView(30); } else { await loadStats(); }
  loadGtfs();
  loadLive();
  loadOperator();
  clearInterval(refreshTimer);
  refreshTimer = setInterval(function(){
    if (document.hidden) return;  // nie budź serwera, gdy karta jest w tle
    loadStats(); loadGtfs(); loadLive();
  }, 60000);
}
function setView(days){
  view.from = shiftDays(days); view.to = shiftDays(1);
  syncInputs();
  setActiveBtn(String(days));
  loadStats();
}
function setCustom(){
  view.from = document.getElementById('date-from').value;
  view.to = document.getElementById('date-to').value;
  if (!view.from || !view.to) return;
  if (view.from > view.to) {
    const tmp = view.from; view.from = view.to; view.to = tmp;
    syncInputs();
  }
  setActiveBtn('custom');
  loadStats();
}
function syncInputs(){
  document.getElementById('date-from').value = view.from;
  document.getElementById('date-to').value = view.to;
}
function setActiveBtn(v){
  document.querySelectorAll('.view-btn').forEach(b=>{
    if (b.dataset.f) return;  // przyciski filtra wyszukiwań mają własny stan
    b.classList.toggle('active',
      b.dataset.days === v || b.dataset.view === v);
  });
  const custom = v === 'custom';
  document.getElementById('date-from').classList.toggle('hidden', !custom);
  document.getElementById('date-to').classList.toggle('hidden', !custom);
  document.getElementById('date-apply').classList.toggle('hidden', !custom);
}
function rangeLabel(){
  const today = shiftDays(1);
  if (view.to === today && view.from === shiftDays(7)) return '7 dni';
  if (view.to === today && view.from === shiftDays(30)) return '30 dni';
  return view.from + ' → ' + view.to;
}
let showOp = false;  // globalny przełącznik: pokazuj ruch operatora
function showDashError(msg){
  const el = document.getElementById('dash-error');
  el.textContent = msg;
  el.classList.remove('hidden');
}
function clearDashError(){
  document.getElementById('dash-error').classList.add('hidden');
}
function setRefreshNote(){
  const el = document.getElementById('refresh-note');
  const t = new Date().toLocaleTimeString('pl-PL',
    {hour:'2-digit', minute:'2-digit', second:'2-digit'});
  el.textContent = 'zaktualizowano ' + t + ' · odświeżanie co 60 s';
}
async function loadStats(){
  const q = '/api/admin/stats?from=' + encodeURIComponent(view.from)
          + '&to=' + encodeURIComponent(view.to)
          + (showOp ? '&op=1' : '');
  try {
    let r = await fetch(q, {credentials:'same-origin'});
    if (r.status === 401){ location.reload(); return; }
    if (!r.ok) throw new Error('HTTP ' + r.status);
    render(await r.json());
    setRefreshNote();
    clearDashError();
  } catch (e) {
    showDashError('Nie udało się odświeżyć statystyk. Kolejna próba za minutę.');
  }
}
document.getElementById('btn-op-toggle').addEventListener('click', function(){
  showOp = !showOp;
  loadStats();
});

// ---- Stan na żywo (/_app/status wewnętrzny, cookie zip_session z /panel) ----
function fmtUptimeS(sec){
  sec = Math.max(0, Math.round(sec || 0));
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600),
        m = Math.floor((sec % 3600) / 60);
  if (d > 0) return d + ' d ' + h + ' h';
  if (h > 0) return h + ' h ' + m + ' min';
  return m + ' min';
}
function levelColor(frac){
  // frac 0..1 względem limitu — progi jak w nakładce na mapie
  if (!(frac >= 0)) return '#888';
  return frac >= 0.85 ? '#e74c3c' : frac >= 0.6 ? '#f39c12' : '#27ae60';
}
async function loadLive(){
  let r;
  try {
    r = await fetch('/_app/status', {credentials:'same-origin'});
  } catch(e){ return; }
  if (!r.ok) return;
  renderLive(await r.json());
}
function renderLive(s){
  document.getElementById('ver').textContent = s.version ? 'v' + s.version : '';
  const fc = s.find_cache || {}, cheap = s.cheap || {};
  const rss = s.rss_mb || 0, lim = s.memory_limit_mb || 1;
  const req = s.route_requests || 0, tout = s.route_timeouts || 0;
  const rows = [
    ['Wersja / uptime', 'v' + (s.version || '?') + ' · ' + fmtUptimeS(s.uptime_seconds)],
    ['Pamięć', '<b style="color:' + levelColor(rss / lim) + '">' + rss + ' / ' + lim + ' MB</b>'],
    ['Żądania HTTP', 'aktywne ' + (s.active_requests || 0) + ' / ' + (s.max_concurrent || '?')],
    ['Cache tras', (fc.route_entries || 0) + ' w pamięci · ' + (s.routes_from_disk || 0) + ' z dysku · ' + (s.routes_computed || 0) + ' wyliczonych'],
    ['Cache odpowiedzi', ((s.route_json_cache || {}).entries || 0) + ' / ' +
      ((s.route_json_cache || {}).max || '?') + ' gotowych JSON-ów'],
    ['Wyszukiwania (od restartu)', req + ' · timeouty ' + tout +
      (req ? ' (' + Math.round(100 * tout / req) + '%)' : '')],
    ['Silnik', 'perony ' + (fc.find_entries || 0) + ' · sweeps ' + (s.sweep_lru || 0) +
      ' · exact ' + (cheap.searches || 0) + ' (timeouty ' + (cheap.timeouts || 0) + ')'],
  ];
  document.getElementById('live-box').innerHTML =
    '<table>' + rows.map(r=>'<tr><th style="width:220px">' + r[0] +
      '</th><td>' + r[1] + '</td></tr>').join('') + '</table>';
}

// ---- Ostatnie wyszukiwania z anomaliami ----
const ANOM = { SLOW_MS: 15000, LONG_KM: 15, CAP_REG: 20.0 };
let searchFilter = 'all';
let lastSearches = [];

function fmtMs(ms){
  if (ms == null) return '—';
  if (ms < 1000) return ms + ' ms';
  return (ms / 1000).toFixed(1).replace('.', ',') + ' s';
}
function fmtKm(km){
  if (km == null) return '—';
  return String(km).replace('.', ',') + ' km';
}
function fmtPrice(v){
  if (v == null) return '—';
  return v.toFixed(2).replace('.', ',') + ' zł';
}
function fmtTransfers(rides){
  if (rides == null) return '—';
  if (rides <= 0) return 'bez przejazdu';
  const t = rides - 1;
  return rides + ' prz.' + (t === 0 ? ' (bez przesiadek)'
    : t === 1 ? ' (1 przesiadka)' : ' (' + t + ' przesiadki)');
}
function fmtModeCell(m){
  // Compact per-mode cell: price N/U · dist · transfers ('—' when null).
  if (!m) return '—';
  return fmtPrice(m.reg) + ' / ' + fmtPrice(m.red) +
    ' · ' + fmtKm(m.dist) + ' · ' + fmtTransfers(m.rides);
}
function searchAnomalies(s){
  // Zwraca listę [klasa, etykieta]; pusto = wszystko w normie.
  // Dla wyniku 'ok' z jednym trybem brak drugiego oznaczamy chipem
  // (użytkownik widział wtedy toast o trybie).
  const d = s.detail || {};
  const modes = d.modes || {};
  const cheap = modes.cheap || null, conv = modes.convenient || null;
  const chips = [];
  if (s.op) chips.push(['gray', 'ja']);
  if (s.outcome === 'timeout') chips.push(['red', 'timeout']);
  else if (s.outcome === 'busy') chips.push(['orange', 'kolejka']);
  if (d.from && d.to && d.from === d.to) chips.push(['gray', 'ta sama stacja']);
  if (s.outcome === 'ok') {
    if (!cheap && conv) chips.push(['orange', 'tania: timeout']);
    else if (cheap && !conv) chips.push(['orange', 'wygodna: timeout']);
  }
  // Niezmienniki trybów (matematycznie zawsze prawdziwe — naruszenie
  // to bug silnika, nie wolne liczenie):
  //   tania musi być tańsza (fare optimum),
  //   wygodna musi mieć mniej przejazdów (dowód przez karę za wsiadanie).
  // Sprawdzane tylko, gdy oba tryby mają komplet danych (starsze wpisy
  // bez 'rides' są pomijane, nie flagowane).
  if (cheap && conv && cheap.reg != null && conv.reg != null &&
      cheap.rides != null && conv.rides != null) {
    if (cheap.reg > conv.reg + 1e-9)
      chips.push(['red', 'tania droższa!']);
    if (conv.rides > cheap.rides)
      chips.push(['red', 'wygodna: więcej przejazdów!']);
  }
  const shown = cheap || conv;
  if (shown) {
    if (shown.dist != null && shown.dist > ANOM.LONG_KM) chips.push(['blue', 'długa']);
    if (shown.reg != null && shown.reg >= ANOM.CAP_REG) chips.push(['blue', 'limit']);
  }
  if (s.outcome === 'ok' && d.ms != null && d.ms > ANOM.SLOW_MS)
    chips.push(['orange', 'wolne']);
  return chips;
}
function renderRanking(pairs, stops){
  const tbodyPairs = document.getElementById('t-top-pairs');
  const tbodyStops = document.getElementById('t-top-stops');
  if (!tbodyPairs || !tbodyStops) return;
  if (!pairs || !pairs.length) {
    tbodyPairs.innerHTML = '<tr><td colspan="3" class="mut">brak danych</td></tr>';
  } else {
    tbodyPairs.innerHTML = pairs.map(function(p, i){
      return '<tr><td>' + (i + 1) + '</td><td>' +
        esc((p.from_name || p.from || '?') + ' → ' + (p.to_name || p.to || '?')) +
        '</td><td>' + (p.count || 0) + '</td></tr>';
    }).join('');
  }
  if (!stops || !stops.length) {
    tbodyStops.innerHTML = '<tr><td colspan="3" class="mut">brak danych</td></tr>';
  } else {
    tbodyStops.innerHTML = stops.map(function(s, i){
      return '<tr><td>' + (i + 1) + '</td><td>' +
        esc(s.name || s.id || '?') + '</td><td>' + (s.count || 0) + '</td></tr>';
    }).join('');
  }
}

function renderSearches(list){
  lastSearches = list || [];
  const shown = searchFilter === 'anom'
    ? lastSearches.filter(s => searchAnomalies(s).length > 0)
    : lastSearches;
  let countTxt = 'pokazano ' + shown.length + ' z ' + lastSearches.length + ' (ostatnie 100 w zakresie)';
  if (!showOp && lastOpHidden && (lastOpHidden.requests > 0 || lastOpHidden.visits > 0)) {
    countTxt += ' · ukryto własne: ' + lastOpHidden.requests + ' wyszukiwań';
  }
  document.getElementById('searches-count').textContent = countTxt;
  document.getElementById('flt-all').classList.toggle('active', searchFilter === 'all');
  document.getElementById('flt-anom').classList.toggle('active', searchFilter === 'anom');
  const tb = document.getElementById('t-searches');
  if (!shown.length) {
    tb.innerHTML = '<tr><td colspan="6" class="mut">brak wyszukiwań</td></tr>';
    return;
  }
  tb.innerHTML = shown.map(s => {
    const d = s.detail || {};
    const modes = d.modes || {};
    const route = (d.from_name || d.from || '?') + ' → ' + (d.to_name || d.to || '?');
    const chips = searchAnomalies(s).map(c =>
      '<span class="chip ' + c[0] + '">' + esc(c[1]) + '</span>').join('');
    return '<tr><td>' + fmtTs(s.ts) + '</td><td>' + esc(route) +
      '</td><td>' + fmtMs(d.ms) +
      '</td><td>' + esc(fmtModeCell(modes.cheap)) +
      '</td><td>' + esc(fmtModeCell(modes.convenient)) +
      '</td><td>' + (chips || '<span class="mut">ok</span>') + '</td></tr>';
  }).join('');
}
document.getElementById('flt-all').addEventListener('click', function(){
  searchFilter = 'all'; renderSearches(lastSearches);
});
document.getElementById('flt-anom').addEventListener('click', function(){
  searchFilter = 'anom'; renderSearches(lastSearches);
});
document.querySelectorAll('.view-btn[data-days]').forEach(b=>{
  b.addEventListener('click', ()=>setView(Number(b.dataset.days)));
});
document.querySelector('.view-btn[data-view="custom"]')
  .addEventListener('click', ()=>{
    document.getElementById('date-from').classList.toggle('hidden');
    document.getElementById('date-to').classList.toggle('hidden');
    document.getElementById('date-apply').classList.toggle('hidden');
  });
document.getElementById('date-apply').addEventListener('click', setCustom);
let lastOpHidden = {requests: 0, visits: 0};
function render(s){
  lastOpHidden = s.op_hidden || {requests: 0, visits: 0};
  const opBtn = document.getElementById('btn-op-toggle');
  opBtn.textContent = showOp ? 'Operator: pokazany' : 'Operator: ukryty';
  opBtn.classList.toggle('active', showOp);
  const days = Object.keys(s.daily);
  window.__botsSince = s.bots_since
    ? s.bots_since.split('-').reverse().join('.') : '';
  visitChart(document.getElementById('ch-vis'), days, s.daily);
  barChart(document.getElementById('ch-req'), [
    {name:'ok', values:days.map(d=>s.daily[d].ok||0), color:'#27ae60', labels:days},
    {name:'timeout', values:days.map(d=>s.daily[d].timeout||0), color:'#e74c3c', labels:days},
    {name:'kolejka', values:days.map(d=>s.daily[d].busy||0), color:'#f39c12', labels:days}
  ]);

  const total = (k)=>days.reduce((x,d)=>x+(s.daily[d][k]||0),0);
  const rng = (s.range && s.range.from) ? s.range.from + ' → ' + s.range.to
                                        : 'ostatnie 30 dni';
  const shortRange = rangeLabel();
  // unique_total liczy rozróżnialne hashe z zachowanych surowych zdarzeń —
  // dla zakresów sięgających przed okno retencji (agregaty dobowe bez
  // identyfikatorów) pokazujemy, od kiedy liczenie jest dokładne.
  const usersLabel = 'unikalne IP · ' + shortRange
    + ((s.unique_exact === false && s.unique_since)
        ? ' (dokł. od ' + s.unique_since.split('-').reverse().join('.') + ')' : '');

  document.getElementById('kpis').innerHTML = [
    {l:'wyszukiwania · ' + shortRange, v:total('requests'), c:'', sec:'sec-searches', title:rng},
    {l:usersLabel, v:(s.unique_total||0), c:'', sec:'sec-vis', title:'Unikalne adresy IP, nie liczba osób. Jeden użytkownik może mieć kilka IP; boty i podglądy linków też się liczą.'},
    {l:'timeouty', v:total('timeout'), c:total('timeout')?'red':'', sec:'sec-searches', filter:'anom'},
    {l:'odrzucone', v:total('busy'), c:total('busy')?'orange':'', sec:'sec-searches', filter:'anom'}
  ].map(k=>'<div class="card clickable" role="button" tabindex="0" data-sec="'+k.sec+'"' +
    (k.filter ? ' data-filter="' + k.filter + '"' : '') +
    (k.title ? ' title="' + esc(k.title) + '"' : '') +
    ' aria-label="' + esc(k.l) + ': ' + k.v + '"><div class="v '+k.c+'">'+k.v+'</div><div class="l">'+esc(k.l)+'</div></div>').join('');
  document.querySelectorAll('#kpis .card.clickable').forEach(el=>{
    const open = function(){
      if (el.dataset.filter) {
        searchFilter = el.dataset.filter;
        renderSearches(lastSearches);
      }
      const reduceMotion = window.matchMedia &&
        window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      const target = document.getElementById(el.dataset.sec);
      if (target) target.scrollIntoView(
        {behavior: reduceMotion ? 'auto' : 'smooth', block:'start'});
    };
    el.onclick = open;
    el.onkeydown = function(e){
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        open();
      }
    };
  });

  document.getElementById('t-restart').innerHTML = s.restarts.length
    ? '<div class="scrollbox"><table><tr><th>kiedy</th><th>wersja</th><th>powód</th></tr>'
      + s.restarts.map(r=>{
          const reason = r.reason || '';
          const short = reason.length > 70 ? reason.slice(0,70)+'…' : reason;
          return '<tr><td>'+fmtTs(r.ts)+'</td><td>'+(esc(r.version)||'—')+'</td>'
               + '<td title="'+esc(reason)+'">'+(short?esc(short):'—')+'</td></tr>';
        }).join('')+'</table></div>'
    : '<span class="mut">brak zdarzeń w tym zakresie</span>';
  document.getElementById('t-updates').innerHTML = s.updates.length
    ? '<div class="scrollbox"><table><tr><th>kiedy</th><th>co</th></tr>'
      + s.updates.map(u=>'<tr><td>'+esc(u.ts)+'</td><td>'+esc(u.what)+'</td></tr>').join('')
      + '</table></div>'
    : '<span class="mut">brak wdrożeń w tym zakresie</span>';

  renderRanking(s.top_pairs || [], s.top_stops || []);
  renderSearches(s.searches || []);
}

// ---- Dane GTFS: freshness check runs 2x daily server-side; the panel
// only displays + (after explicit confirm) starts the update job. ----
let gtfsFastTimer = null;

function fmtGtfsTs(ts){
  if (!ts) return '—';
  const d = new Date(ts*1000);
  return d.toLocaleString('pl-PL',{day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit'});
}

async function loadGtfs(){
  let r;
  try {
    r = await fetch('/api/admin/gtfs-status', {credentials:'same-origin'});
  } catch(e){ return; }
  if (r.status === 401){ location.reload(); return; }
  if (!r.ok) return;
  renderGtfs(await r.json());
}

function fmtGtfsDate(yyyymmdd){
  const d = String(yyyymmdd || '');
  if (/^\\d{8}$/.test(d)) return d.slice(6, 8) + '.' + d.slice(4, 6) + '.' + d.slice(0, 4);
  return d || '—';
}

function renderGtfs(s){
  const cur = s.current || {};
  document.getElementById('gtfs-cur-ver').textContent = cur.version || '—';
  const vFrom = fmtGtfsDate(cur.start_date), vTo = fmtGtfsDate(cur.end_date);
  document.getElementById('gtfs-cur-valid').textContent =
    (vFrom === '—' && vTo === '—') ? '—' : vFrom + ' – ' + vTo;

  const lc = s.last_check || {};
  const checkEl = document.getElementById('gtfs-check');
  if (s.migration_pending) {
    checkEl.textContent = 'Dane GTFS są jeszcze w repozytorium — dokończ migrację (faza 2: git rm), aby odblokować aktualizacje.';
  } else if (lc.error) {
    checkEl.textContent = fmtGtfsTs(lc.at) + ' — nieudane: ' + lc.error;
  } else if (lc.at) {
    checkEl.textContent = fmtGtfsTs(lc.at);
  } else {
    checkEl.textContent = 'Jeszcze nie sprawdzono (kontrola 2× dziennie).';
  }

  const job = s.job || {};
  const active = job.state === 'checking' || job.state === 'updating' || job.state === 'restarting';
  const showUpdate = !!lc.newer && !active && job.state !== 'error' && !s.migration_pending;

  // Status badge: one glance tells whether action is needed.
  const pill = document.getElementById('gtfs-pill');
  let pillCls = 'gray', pillTxt = 'Nie sprawdzono';
  if (active) {
    pillCls = 'gray';
    pillTxt = (job.state === 'checking' ? 'Sprawdzanie…'
      : job.state === 'restarting' ? 'Restart serwera…'
      : 'Aktualizacja w toku…');
  } else if (job.state === 'error') {
    pillCls = 'red'; pillTxt = 'Błąd aktualizacji';
  } else if (s.migration_pending) {
    pillCls = 'gray'; pillTxt = 'Migracja w toku';
  } else if (showUpdate) {
    pillCls = 'amber'; pillTxt = 'Dostępna aktualizacja';
  } else if (lc.at && !lc.error) {
    pillCls = 'green'; pillTxt = 'Dane aktualne';
  }
  pill.innerHTML = '<span class="pill ' + pillCls + '">' + esc(pillTxt) + '</span>';

  document.getElementById('gtfs-btn-check').disabled = active;
  document.getElementById('gtfs-btn-update').classList.toggle('hidden', !showUpdate);
  const sched = s.scheduled;
  const showSched = !!sched && !active;
  const schedEl = document.getElementById('gtfs-sched');
  document.getElementById('gtfs-btn-cancel').classList.toggle('hidden', !showSched);
  if (showSched) {
    schedEl.textContent = 'Zaplanowano instalację na ' + fmtGtfsTs(sched.at) +
      ' (wersje: ' + (sched.versions || []).join(', ') + '). ' +
      'Aktualizuj dane = instaluj od razu.';
  } else {
    schedEl.textContent = '';
  }
  const updBox = document.getElementById('gtfs-update-box');
  updBox.classList.toggle('hidden', !showUpdate);
  if (showUpdate) {
    const fmtRoutes = (list)=> (list||[]).slice(0,12).map(x=>x[0]+' ('+x[1]+')').join(', ')
      + ((list||[]).length > 12 ? ', …' : '');
    const upVers = Object.values(lc.upstream||{}).map(u=>u.version).filter(Boolean).join(', ');
    const added = lc.added || [], removed = lc.removed || [];
    let diffHtml = '<table><tr><th style="width:220px">Nowe wersje feedów</th><td>' +
      esc(upVers || '—') + '</td></tr>';
    if (added.length === 0 && removed.length === 0) {
      diffHtml += '<tr><th>Siatka linii</th><td>bez zmian (tylko rozkłady jazdy)</td></tr>';
    } else {
      if (added.length) diffHtml += '<tr><th>Przybywa linii (' + added.length +
        ')</th><td>' + esc(fmtRoutes(added)) + '</td></tr>';
      if (removed.length) diffHtml += '<tr><th>Znika linii (' + removed.length +
        ')</th><td>' + esc(fmtRoutes(removed)) + '</td></tr>';
    }
    diffHtml += '</table><div class="mut" style="margin-top:6px">Aktualizacja trwa kilka minut. ' +
      'Wyszukiwanie tras będzie w tym czasie niedostępne, strona poza tym działa. ' +
      'Po zakończeniu serwer zrestartuje się sam.</div>';
    document.getElementById('gtfs-diff').innerHTML = diffHtml;
  }

  const prog = document.getElementById('gtfs-prog');
  prog.classList.toggle('hidden', !active);
  if (active) {
    document.getElementById('gtfs-prog-label').textContent =
      (job.phase || 'Praca…') + ' ' + (job.progress || 0) + '%';
    document.getElementById('gtfs-prog-fill').style.width = (job.progress || 0) + '%';
  }

  const res = document.getElementById('gtfs-result');
  if (job.state === 'error') {
    res.innerHTML = '<span style="color:#e74c3c">Błąd: ' + esc(job.detail || 'nieznany') + '</span>';
  } else if (s.last_done && s.last_done.at) {
    res.textContent = 'Ostatnia aktualizacja: ' + fmtGtfsTs(s.last_done.at) +
      ' (wersja ' + (s.last_done.version || '—') + ').';
  } else {
    res.textContent = '';
  }

  if (active && !gtfsFastTimer) {
    gtfsFastTimer = setInterval(loadGtfs, 3000);
  } else if (!active && gtfsFastTimer) {
    clearInterval(gtfsFastTimer);
    gtfsFastTimer = null;
  }
}

async function startGtfsUpdate(){
  if (!confirm('Rozpocząć aktualizację danych GTFS? Potrwa kilka minut, w tym czasie wyszukiwanie tras będzie niedostępne. Po zakończeniu serwer zrestartuje się automatycznie.')) return;
  let r;
  try {
    r = await fetch('/api/admin/gtfs-update', {method:'POST', credentials:'same-origin',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({confirm:true})});
  } catch(e){ return; }
  if (r.status === 401){ location.reload(); return; }
  if (r.status !== 202) {
    let msg = 'HTTP ' + r.status;
    try { msg = (await r.json()).error || msg; } catch(e){}
    document.getElementById('gtfs-result').innerHTML =
      '<span style="color:#e74c3c">' + esc(msg) + '</span>';
    return;
  }
  loadGtfs();
}
document.getElementById('gtfs-btn-update').addEventListener('click', startGtfsUpdate);

async function startGtfsCancel(){
  if (!confirm('Anulować zaplanowaną instalację? Ta wersja nie zostanie zainstalowana automatycznie.')) return;
  let r;
  try {
    r = await fetch('/api/admin/gtfs-cancel', {method:'POST', credentials:'same-origin'});
  } catch(e){ return; }
  if (r.status === 401){ location.reload(); return; }
  loadGtfs();
}
document.getElementById('gtfs-btn-cancel').addEventListener('click', startGtfsCancel);

// ---- Operator: wykluczanie własnego ruchu ze statystyk ----
async function loadOperator(){
  let r;
  try {
    r = await fetch('/api/admin/operator', {credentials:'same-origin'});
  } catch(e){ return; }
  if (r.status === 401){ location.reload(); return; }
  if (!r.ok) return;
  renderOperator(await r.json());
}
function renderOperator(s){
  const status = document.getElementById('operator-status');
  const btnEx = document.getElementById('operator-btn-exclude');
  const btnIn = document.getElementById('operator-btn-include');
  if (s.excluded) {
    const why = [];
    if (s.via_session) why.push('otwarty panel');
    if (s.via_cookie) why.push('ciasteczko operatora');
    status.innerHTML = '<span class="pill green">Oznaczone</span> ' +
      '<span class="mut">ruch stąd jest zapisywany jako operatorski i domyślnie ukryty (' +
      esc(why.join(' + ') || '—') + ')</span>';
    btnEx.classList.add('hidden');
    btnIn.classList.remove('hidden');
  } else {
    status.innerHTML = '<span class="pill gray">Zliczane</span> ' +
      '<span class="mut">ruch z tego urządzenia trafia do statystyk</span>';
    btnEx.classList.remove('hidden');
    btnIn.classList.add('hidden');
  }
}
async function setOperator(excluded){
  let r;
  try {
    r = await fetch('/api/admin/operator', {method:'POST', credentials:'same-origin',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({excluded:excluded})});
  } catch(e){ return; }
  if (r.status === 401){ location.reload(); return; }
  if (!r.ok) return;
  renderOperator(await r.json());
  loadStats();  // odśwież widok po zmianie
}
document.getElementById('operator-btn-exclude').addEventListener('click', function(){ setOperator(true); });
document.getElementById('operator-btn-include').addEventListener('click', function(){ setOperator(false); });

async function startGtfsCheck(){
  let r;
  try {
    r = await fetch('/api/admin/gtfs-check', {method:'POST', credentials:'same-origin'});
  } catch(e){ return; }
  if (r.status === 401){ location.reload(); return; }
  if (r.status !== 202) {
    let msg = 'HTTP ' + r.status;
    try { msg = (await r.json()).error || msg; } catch(e){}
    document.getElementById('gtfs-result').innerHTML =
      '<span style="color:#e74c3c">' + esc(msg) + '</span>';
    return;
  }
  loadGtfs();
}
document.getElementById('gtfs-btn-check').addEventListener('click', startGtfsCheck);

// ---- Nawigacja sekcji: przyklejany pasek + podświetlenie aktywnej ----
function initSectionNav(){
  const pills = Array.prototype.slice.call(
    document.querySelectorAll('#section-nav .nav-pill'));
  if (!pills.length || !('IntersectionObserver' in window)) return;
  const byId = {};
  pills.forEach(function(p){ byId[p.dataset.sec] = p; });
  const obs = new IntersectionObserver(function(entries){
    entries.forEach(function(e){
      if (e.isIntersecting && byId[e.target.id]) {
        pills.forEach(function(p){
          p.classList.toggle('active', p === byId[e.target.id]);
        });
      }
    });
  }, {rootMargin: '-30% 0px -60% 0px'});
  ['sec-live', 'sec-operator', 'sec-searches', 'sec-rank', 'sec-req',
   'sec-vis', 'sec-gtfs', 'sec-sys']
    .forEach(function(id){
      const el = document.getElementById(id);
      if (el) obs.observe(el);
    });
}

async function boot(){
  initSectionNav();
  try{
    const r = await fetch('/api/admin/session', {credentials:'same-origin'});
    if (r.ok) showDash(); else document.getElementById('login').style.display='block';
  }catch(e){ document.getElementById('err').textContent='Błąd połączenia'; }
}
document.getElementById('login-form').addEventListener('submit', function(e){
  e.preventDefault();
  login();
});
document.getElementById('logout').addEventListener('click', logout);
document.getElementById('refresh').addEventListener('click', function(){
  loadStats(); loadGtfs(); loadLive(); loadOperator();
});
document.addEventListener('visibilitychange', function(){
  if (!document.hidden) { loadStats(); loadGtfs(); loadLive(); }
});
boot();
</script>
</body>
</html>
"""
