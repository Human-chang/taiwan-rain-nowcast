"use strict";
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const clock = iso => iso ? iso.slice(11, 16) : "--:--";
const phone = window.RainPhone;                 // 手機 App 才有；電腦版是 undefined
const post = async (url, body) => {
  const text = JSON.stringify(body || {});
  if (!phone) return fetch(url, { method: "POST", body: text,
    headers: { "X-App": "WingLightRain", "Content-Type": "application/json" } });
  const r = JSON.parse(phone.post(url, text));   // 手機的網頁元件攔不到 POST 的內容，改走程式介面
  return { ok: r.status === 200, json: async () => JSON.parse(r.body) };
};
if (phone) document.documentElement.classList.add("phone");
const setIcon = (el, name) => el.style.setProperty("--src", `url(icons/${name}.svg)`);
document.querySelectorAll(".ic[data-i]").forEach(el => setIcon(el, el.dataset.i));

let config, state = { frames: [], arrows: [] };
let picked = null;          // {id?, name, lat, lon}
let pickSeq = 0;

/* ---------- 設定 ---------- */
let saveTimer, pending = {};
function remember(changes) {
  Object.assign(config, changes);
  Object.assign(pending, changes);
  clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    const body = pending; pending = {};
    try {
      const r = await post("/api/config", body);
      if (!r.ok) notice((await r.json()).error || "設定存不進去");
    } catch { notice("設定存不進去，程式可能已經關閉。"); }
  }, 250);
}

function applyTheme() {
  const dark = config.theme ? config.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  setIcon($("theme").querySelector(".ic"), dark ? "moon" : "sun");
  $("theme").querySelector("span").textContent = dark ? "深色" : "淺色";
  if (phone) phone.dark(dark);
}

/* ---------- 對話框 ---------- */
function ask({ title, html = "", input = null, ok = "確定", cancel = true, long = false }) {
  const d = $("dialog");
  $("dlg-title").textContent = title;
  $("dlg-body").innerHTML = html;
  $("dlg-input").hidden = input === null;
  $("dlg-input").maxLength = long ? 400 : 40;
  $("dlg-input").value = input || "";
  $("dlg-ok").textContent = ok;
  $("dlg-cancel").hidden = !cancel;
  d.returnValue = "cancel";
  d.showModal();
  if (input !== null) $("dlg-input").select();
  return new Promise(done => d.addEventListener("close", () =>
    done(d.returnValue === "ok" ? (input === null ? true : $("dlg-input").value.trim()) : null), { once: true }));
}
$("dlg-cancel").onclick = () => $("dialog").close("cancel");
const notice = text => ask({ title: "提醒", html: `<p>${esc(text)}</p>`, ok: "知道了", cancel: false });

/* ---------- 地圖 ---------- */
const map = L.map("map", { zoomSnap: 0.5, minZoom: 5, maxZoom: 18 }).setView([23.7, 120.95], 7.5);
const nlsc = '圖資：<a href="https://maps.nlsc.gov.tw/" target="_blank" rel="noopener">內政部國土測繪中心</a>';
const wmts = n => `https://wmts.nlsc.gov.tw/wmts/${n}/default/GoogleMapsCompatible/{z}/{y}/{x}`;
const bases = {
  osm: L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18,
    attribution: '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> 貢獻者' }),
  emap: L.tileLayer(wmts("EMAP"), { maxZoom: 18, attribution: nlsc }),
  photo: L.tileLayer(wmts("PHOTO2"), { maxZoom: 18, attribution: nlsc }),
};
for (const layer of Object.values(bases)) {
  // 圖磚偶爾連線逾時，Leaflet 不會自己重試
  layer.on("tileerror", ({ tile }) => {
    const n = (+tile.dataset.retry || 0) + 1;
    if (n > 4) return;
    tile.dataset.retry = n;
    setTimeout(() => { if (tile.isConnected) tile.src = tile.src; }, 1500 * n);
  });
}
const baseNames = { osm: "開放街圖（OSM）", emap: "臺灣通用電子地圖", photo: "正射影像" };
map.attributionControl.setPrefix('<a href="https://leafletjs.com" target="_blank" rel="noopener">Leaflet</a>')
  .addAttribution("雷達：中央氣象署");
L.control.layers(Object.fromEntries(Object.entries(bases).map(([k, v]) => [baseNames[k], v])), null, { position: "topright" }).addTo(map);
map.on("baselayerchange", e => remember({ base: Object.keys(bases).find(k => bases[k] === e.layer) }));
for (const [name, z] of [["radar", 300], ["arrows", 420], ["path", 430]]) {
  map.createPane(name).style.zIndex = z;
  map.getPane(name).style.pointerEvents = "none";
}

const pinIcon = L.divIcon({ className: "pin", iconSize: [30, 38], iconAnchor: [15, 36], html:
  '<svg viewBox="0 0 30 38" width="30" height="38"><path d="M15 36S28 24 28 14.500A13 13 0 0 0 2 14.500C2 24 15 36 15 36z" fill="#C2362F" stroke="#fff" stroke-width="2"/><circle cx="15" cy="14.500" r="4.500" fill="#fff"/></svg>' });
const pin = L.marker([0, 0], { icon: pinIcon, interactive: false, zIndexOffset: 1000 });
const accuracy = L.circle([0, 0], { radius: 0, weight: 1, color: "#2B55D4", fillOpacity: .08, interactive: false });
const pathLayer = L.layerGroup().addTo(map), arrowLayer = L.layerGroup(), savedLayer = L.layerGroup().addTo(map);

map.on("click", e => {
  accuracy.remove();
  const p = e.latlng.wrap();
  pick({ name: "", lat: p.lat, lon: p.lng });
});

/* ---------- 雷達動畫 ---------- */
const overlays = new Map();
const edges = L.layerGroup().addTo(map);
function drawEdges() {
  edges.clearLayers();
  if (!state.partial || !state.bounds) return;
  const [s, w, n, e] = state.bounds;
  for (const lat of [s, n]) L.polyline([[lat, w], [lat, e]], { color: "#5F5B55", weight: 2, dashArray: "2 6", interactive: false }).addTo(edges);
}
let shown = -1, playing = false, timer;

function syncFrames() {
  const { frames, bounds } = state;
  const ids = new Set(frames.map(f => f.id));
  const current = shownId;
  for (const [id, o] of overlays) if (!ids.has(id)) { o.remove(); overlays.delete(id); }
  for (const f of frames) {
    if (overlays.has(f.id)) continue;
    overlays.set(f.id, L.imageOverlay(`/frame/${f.id}.png`, [[bounds[0], bounds[1]], [bounds[2], bounds[3]]],
      { opacity: 0, pane: "radar", className: "radar" }).addTo(map));
  }
  const box = $("timeline");
  box.replaceChildren(...frames.map((f, i) => {
    const b = document.createElement("button");
    b.className = "tick " + f.kind;
    b.title = `${clock(f.time)} ${f.kind === "obs" ? "實測" : "預測"}`;
    if (i % 3 === 0) b.innerHTML = `<span>${clock(f.time)}</span>`;
    b.onclick = e => { if (e.detail === 0) { stop(); show(i); } };       // 鍵盤；滑鼠和手指由 scrub 處理
    return b;
  }));
  let i = frames.findIndex(f => f.id === current);
  if (i < 0 || !playing && followLatest) i = frames.findLastIndex(f => f.kind === "obs");
  show(i, true);
}

let shownId = null, followLatest = true;
function show(i, auto = false) {
  const f = state.frames[i];
  if (!f) { shown = -1; shownId = null; return; }
  shown = i; shownId = f.id;
  if (!auto) followLatest = i === state.frames.findLastIndex(x => x.kind === "obs");
  for (const [id, o] of overlays) o.setOpacity(id === f.id ? config.opacity : 0);
  $("timeline").querySelectorAll(".tick").forEach((b, k) => b.classList.toggle("on", k === i));
  $("stamp-time").textContent = clock(f.time);
  $("stamp-kind").textContent = f.kind === "obs" ? "雷達實測" : "預測";
}
function tick() {
  const n = state.frames.length;
  if (n) show((shown + 1) % n);
  timer = setTimeout(tick, shown === n - 1 ? 1400 : 420);
}
function start() {
  playing = true; clearTimeout(timer); timer = setTimeout(tick, 200);
  $("play").querySelector("span").textContent = "暫停"; setIcon($("play").querySelector(".ic"), "pause");
}
function stop() {
  playing = false; clearTimeout(timer);
  $("play").querySelector("span").textContent = "播放"; setIcon($("play").querySelector(".ic"), "play");
}
const scrub = e => {
  if (e.type === "pointerdown") { stop(); $("timeline").setPointerCapture(e.pointerId); }
  else if (!$("timeline").hasPointerCapture(e.pointerId)) return;
  const box = $("timeline").getBoundingClientRect(), n = state.frames.length;
  if (n) show(Math.max(0, Math.min(n - 1, Math.floor((e.clientX - box.left - 8) / (box.width - 16) * n))));
};
$("timeline").onpointerdown = $("timeline").onpointermove = scrub;
const step = d => { stop(); const n = state.frames.length; if (n) show((shown + d + n) % n); };
$("play").onclick = () => playing ? stop() : start();
$("prev").onclick = () => step(-1);
$("next").onclick = () => step(1);
addEventListener("keydown", e => {
  if ($("dialog").open || /INPUT|SELECT|TEXTAREA|BUTTON|SUMMARY/.test(e.target.tagName) || e.target.id === "map") return;
  if (e.key === " ") { e.preventDefault(); $("play").click(); }
  if (e.key === "ArrowLeft") step(-1);
  if (e.key === "ArrowRight") step(1);
});

function drawArrows() {
  arrowLayer.clearLayers();
  if (!config.arrows) { arrowLayer.remove(); return; }
  arrowLayer.addTo(map);
  const skip = map.getZoom() < 7 ? 3 : map.getZoom() < 8 ? 2 : 1;
  const xs = [...new Set(state.arrows.map(a => a.lon))].sort((a, b) => a - b);
  const ys = [...new Set(state.arrows.map(a => a.lat))].sort((a, b) => a - b);
  for (const a of state.arrows) {
    if (xs.indexOf(a.lon) % skip || ys.indexOf(a.lat) % skip) continue;
    const s = Math.max(8, Math.min(24, a.kmh / 3));
    const d = `M0 ${s / 2}V${-s / 2}M${-s / 4} ${-s / 4}L0 ${-s / 2}L${s / 4} ${-s / 4}`;
    L.marker([a.lat, a.lon], { pane: "arrows", interactive: false, icon: L.divIcon({ className: "arrow", iconSize: [32, 32],
      html: `<svg viewBox="-16 -16 32 32" width="32" height="32"><g transform="rotate(${a.deg})"><path class="halo" d="${d}"/><path class="ink" d="${d}"/></g></svg><span>${Math.round(a.kmh)}</span>` }) }).addTo(arrowLayer);
  }
}
map.on("zoomend", () => { drawArrows(); if (forecast) drawForecast(forecast); });

/* ---------- 選位置與預測 ---------- */
const sameSpot = (a, b) => a && b && Math.abs(a.lat - b.lat) < 1e-5 && Math.abs(a.lon - b.lon) < 1e-5;

async function pick(p, { zoom = null } = {}) {
  const seq = ++pickSeq;
  picked = { ...p };
  const saved = config.places.find(s => sameSpot(s, p));
  if (saved) Object.assign(picked, saved);
  pin.setLatLng([p.lat, p.lon]).addTo(map);
  if (zoom) map.setView([p.lat, p.lon], Math.max(map.getZoom(), zoom));
  if (phone) $("inspector").scrollTop = 0;
  drawPlace();
  remember({ last: { id: picked.id || "", name: picked.name || "", lat: p.lat, lon: p.lon } });
  loadForecast();
  if (!picked.name) {
    try {
      const { name } = await (await fetch(`/api/name?lat=${p.lat}&lon=${p.lon}`)).json();
      if (seq !== pickSeq || picked.name) return;
      picked.name = name || "選取的位置";
      drawPlace();
      remember({ last: { id: "", name: picked.name, lat: p.lat, lon: p.lon } });
    } catch { /* 查不到地名不影響預測 */ }
  }
}

function drawPlace() {
  $("place-name").textContent = picked.name || "選取的位置";
  $("place-coord").textContent = `${picked.lat.toFixed(5)}, ${picked.lon.toFixed(5)}`;
  $("place-buttons").hidden = false;
  $("save").hidden = !!picked.id;
  $("alert-row").hidden = !phone || !picked.id;
  $("alert-on").checked = !!picked.id && !!config.alert && config.alert.ids.includes(picked.id);
  $("rename").hidden = $("remove").hidden = !picked.id;
  drawPlaces();
}

let forecastSeq = 0, forecast = null;
async function loadForecast() {
  if (!picked) return;
  const seq = ++forecastSeq;
  let f;
  try { f = await (await fetch(`/api/point?lat=${picked.lat}&lon=${picked.lon}`)).json(); }
  catch { return; }
  if (seq === forecastSeq) drawForecast(forecast = f);
}

function drawForecast(f) {
  pathLayer.clearLayers();
  const ready = f.level !== "wait";
  $("headline").textContent = ready ? f.title : state.error ? "還不能預測" : "正在讀取雷達圖";
  $("detail").textContent = ready ? f.detail : state.error || (phone ? "第一次開啟要多下載幾張，需要一點時間。" : "第一次開啟要下載約 70 MB，需要一點時間。");
  const known = ready && f.p60 != null;
  $("forecast-body").hidden = !known;
  $("card-motion").hidden = !ready || f.speed == null;
  $("card-official").hidden = !ready || !f.official;
  if (!ready) return;

  if (known) {
    $("p60").textContent = `${Math.round(f.p60 * 100)}%`;
    drawChart(f.window);
    $("say-now").textContent = f.say.now;
    $("say-start").textContent = f.say.start;
    $("say-stop").textContent = f.say.stop || "";
    $("row-stop").hidden = !f.say.stop;
    $("later").hidden = !f.slots.length;
    $("slots").innerHTML = f.slots.map(s => `<div${s.p >= .3 ? ' class="on"' : ""} title="${clock(s.time)}～${clock(s.end)}"><span>${clock(s.time)} 起</span><b>${Math.round(s.p * 100)}%</b></div>`).join("");
  }
  if (f.speed != null) {
    const calm = f.speed < 3;
    $("motion-arrow").style.transform = `rotate(${f.bearing}deg)`;
    $("motion-arrow").style.visibility = calm || !f.motion_ok ? "hidden" : "";
    $("motion-text").textContent = !f.motion_ok ? "附近回波太少，看不出移動方向。"
      : calm ? "幾乎沒有移動。" : `往${f.heading}移動，每小時約 ${Math.round(f.speed)} 公里`;
    $("near-text").textContent = f.nearest_km == null ? (f.range_km ? `${Math.floor(f.range_km / 10) * 10} 公里內沒有雨區。` : "雷達範圍內沒有雨區。")
      : f.nearest_km < 1.5 ? "雨區就在這個位置上。" : `最近的雨區在${f.nearest_dir}方 ${Math.round(f.nearest_km)} 公里。`;
    const pts = known && f.motion_ok && !calm ? f.path : [];
    $("path-text").hidden = !pts.length;
    if (pts.length) {
      const line = [[picked.lat, picked.lon], ...pts.map(p => [p.lat, p.lon])];
      L.polyline(line, { pane: "path", color: "#fff", weight: 5, opacity: .9, interactive: false }).addTo(pathLayer);
      L.polyline(line, { pane: "path", color: "#1F1E1C", weight: 2, dashArray: "5 5", interactive: false }).addTo(pathLayer);
      let last = null;                       // 縮小時標籤會擠在一起，太近的就不標；最遠的一定標
      pts.slice().reverse().forEach(p => {
        const m = L.circleMarker([p.lat, p.lon], { pane: "path", radius: 4, color: "#fff", weight: 2, fillColor: "#1F1E1C", fillOpacity: 1, interactive: false }).addTo(pathLayer);
        const at = map.latLngToLayerPoint([p.lat, p.lon]);
        if (last && at.distanceTo(last) < 24) return;
        last = at;
        m.bindTooltip(clock(p.time), { permanent: true, direction: "right", offset: [6, 0], className: "time" });
      });
    }
  }
  if (f.official) {
    const { past, next } = f.official, g = f.gauge, mm = v => v == null ? "沒有資料" : `${v} mm`;
    $("row-m10").hidden = $("row-h1").hidden = !g;
    $("gauge-text").textContent = g
      ? `最近的雨量站：${g.name}，${g.km} 公里。` + (g.cloudy ? `30 公里內上空有雨雲的 ${g.cloudy} 站，有 ${g.wet} 站量到雨。` : "30 公里內的雨量站上空都沒有雨雲。")
      : "15 公里內沒有雨量站，或雨量站資料中斷。機率主要靠雷達推估，比較不準。";
    if (g) { $("g-m10").textContent = mm(g.m10); $("g-h1").textContent = mm(g.h1); }
    $("off-past").textContent = !past ? "沒有資料" : past.mm == null ? "沒有資料" : `${past.mm} mm`;
    $("off-next").textContent = !next ? "沒有資料" : next.mm == null ? "沒有預報降雨" : `${next.mm} mm`;
    const t = (g && { time: g.time }) || next || past;
    $("off-time").textContent = t ? `${g ? "雨量站" : "資料"}時間 ${clock(t.time)}` : "";
  }
}

function drawChart(rows) {
  const W = 314, H = 128, left = 34, top = 8, bottom = 104, w = (W - left - 10) / rows.length;
  const y = p => bottom - (bottom - top) * p;
  let s = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="未來一小時每 5 分鐘，雨雲到上空的機率">`;
  for (const g of [0, .5, 1]) s += `<line class="grid" x1="${left}" x2="${W - 10}" y1="${y(g)}" y2="${y(g)}"/><text x="${left - 5}" y="${y(g) + 4}" text-anchor="end">${g * 100}%</text>`;
  rows.forEach((r, i) => {
    const x = left + i * w, h = Math.max(bottom - y(r.p), r.p > 0.005 ? 1.5 : 0), rad = Math.min(4, h), bw = Math.min(w - 2, 18), bx = x + (w - bw) / 2;
    if (h) s += `<path class="bar" d="M${bx} ${bottom}v${-(h - rad)}q0 ${-rad} ${rad} ${-rad}h${bw - 2 * rad}q${rad} 0 ${rad} ${rad}v${h - rad}z"/>`;
    if (+r.time.slice(14, 16) % 15 === 0) s += `<text x="${x + w / 2}" y="${bottom + 16}" text-anchor="middle">${clock(r.time)}</text>`;
    s += `<rect class="hit" data-i="${i}" x="${x}" y="${top}" width="${w}" height="${bottom - top}"/>`;
  });
  $("chart").innerHTML = s + "</svg>";
  const say = r => `雨雲到上空 ${Math.round(r.p * 100)}%${r.rate ? `，強度約每小時 ${r.rate.toFixed(1)} mm` : ""}`;
  $("chart").querySelectorAll(".hit").forEach(el => {
    const r = rows[el.dataset.i], tip = $("tip");
    el.onmousemove = e => {
      tip.innerHTML = `<b>${clock(r.time)}</b><br>${esc(say(r))}`; tip.hidden = false;
      tip.style.left = Math.min(e.clientX + 12, innerWidth - tip.offsetWidth - 8) + "px";
      tip.style.top = e.clientY - tip.offsetHeight - 10 + "px";
    };
    el.onmouseleave = () => { tip.hidden = true; };
  });
  $("chart-table").innerHTML = "<tr><th>時間</th><th>雨雲到上空</th><th>強度（mm／時）</th></tr>" +
    rows.map(r => `<tr><td>${clock(r.time)}</td><td>${Math.round(r.p * 100)}%</td><td>${r.rate ? r.rate.toFixed(1) : "無"}</td></tr>`).join("");
}

/* ---------- 記住的位置 ---------- */
let placeInfo = {};
function drawPlaces() {
  $("places-empty").hidden = config.places.length > 0;
  $("places").replaceChildren(...config.places.map(p => {
    const b = document.createElement("button"), info = placeInfo[p.id];
    b.className = "place" + (picked && picked.id === p.id ? " on" : "");
    b.innerHTML = `<i class="ic"></i><span class="name">${esc(p.name)}</span><span class="p">${info && info.p60 != null ? Math.round(info.p60 * 100) + "%" : ""}</span>`;
    setIcon(b.querySelector(".ic"), "pin");
    b.title = p.name + (info && info.title ? `\n${info.title}` : "") + "\n右邊的數字是一小時內地面下雨的機率";
    b.onclick = () => { accuracy.remove(); pick(p, { zoom: 9 }); };
    return b;
  }));
  savedLayer.clearLayers();
  for (const p of config.places) {
    if (picked && picked.id === p.id) continue;
    L.circleMarker([p.lat, p.lon], { radius: 6, color: "#fff", weight: 2, fillColor: "#C2362F", fillOpacity: 1, bubblingMouseEvents: false })
      .bindTooltip(p.name, { className: "saved", direction: "top" }).on("click", () => pick(p)).addTo(savedLayer);
  }
}
async function loadPlaces() {
  if (!config.places.length) return;
  try {
    placeInfo = Object.fromEntries((await (await fetch("/api/places")).json()).map(r => [r.id, r]));
    drawPlaces();
  } catch { /* 下次更新再試 */ }
}
function changePlaces(places) { remember({ places }); drawPlace(); setTimeout(loadPlaces, 600); }

$("save").onclick = async () => {
  const target = picked;
  const name = await ask({ title: "儲存位置", html: "<p>取一個好認的名字：</p>", input: target.name || "", ok: "儲存" });
  if (name === null) return;
  const p = { id: "p" + Date.now().toString(36), name: name || target.name || "選取的位置", lat: target.lat, lon: target.lon };
  if (sameSpot(picked, target)) Object.assign(picked, p);
  changePlaces([...config.places, p]);
};
$("rename").onclick = async () => {
  const id = picked.id, name = await ask({ title: "改名", input: picked.name });
  if (!name) return;
  if (picked.id === id) picked.name = name;
  changePlaces(config.places.map(p => p.id === id ? { ...p, name } : p));
};
$("remove").onclick = async () => {
  const id = picked.id;
  if (!await ask({ title: "刪除位置", html: `<p>要把「${esc(picked.name)}」從我的位置移除嗎？</p>`, ok: "刪除" })) return;
  if (picked.id === id) delete picked.id;
  changePlaces(config.places.filter(p => p.id !== id));
};

function located(lat, lon, radius) {
  accuracy.setLatLng([lat, lon]).setRadius(radius).addTo(map);
  pick({ name: "", lat, lon }, { zoom: 9 });
  if (radius > 3000) notice(`偵測到的位置誤差約 ${Math.round(radius / 1000)} 公里（${phone ? "只允許大概位置時會這樣" : "電腦沒有 GPS 時常這樣"}）。位置不對的話，請直接點地圖。`);
}
$("locate").onclick = () => {
  const b = $("locate");
  if (phone) { b.disabled = true; phone.locate(); return; }
  if (!navigator.geolocation) return notice("這個視窗不支援偵測位置，請直接點地圖。");
  b.disabled = true;
  navigator.geolocation.getCurrentPosition(({ coords: c }) => {
    b.disabled = false;
    located(c.latitude, c.longitude, c.accuracy);
  }, e => {
    b.disabled = false;
    notice(e.code === 1 ? "沒有取得位置權限。請到 Windows「設定 → 隱私權與安全性 → 位置」開啟，並允許這個視窗使用位置；或直接點地圖。"
      : "偵測不到目前位置，請直接點地圖。");
  }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
};

/* ---------- 手機：授權碼、提醒、返回鍵 ---------- */
async function askKey(first) {
  const text = await ask({ title: "氣象署授權碼", input: "", ok: "儲存", cancel: !first, long: true, html:
    `<p>貼上你的授權碼（CWA- 開頭）。只存在這支手機，不會放進備份，也不會傳到氣象署以外的地方。</p>
     <p>電腦上的「授權碼.txt」裡就有；也可以登入<a href="https://opendata.cwa.gov.tw/user/authkey" target="_blank">氣象資料開放平臺</a>複製。</p>` });
  if (text === null) { if (first) return askKey(first); return; }
  if (phone.setKey(text)) return;
  await notice("這不像氣象署的授權碼。內容應該是 CWA- 開頭，後面接 36 個英數字和減號。");
  return askKey(first);
}

const hour = h => `${String(h).padStart(2, "0")}:00`;
function drawAlert() {
  const a = config.alert, s = JSON.parse(phone.status()), on = a.ids.some(id => config.places.some(p => p.id === id));
  $("card-alert").hidden = !on;
  $("alert-min").value = [30, 50, 70].reduce((x, y) => Math.abs(y - a.min) < Math.abs(x - a.min) ? y : x);
  $("alert-from").value = a.from; $("alert-to").value = a.to;
  const bad = [!s.notify && "手機還沒允許這個程式發通知，所以不會提醒。",
    !s.battery && "手機的省電功能可能會延後檢查，建議允許在背景執行。"].filter(Boolean);
  $("alert-problem").hidden = $("alert-fix").hidden = !bad.length;
  $("alert-problem").textContent = bad.join("");
  const t = s.last;
  $("alert-last").textContent = !t ? "還沒檢查過。" : `上次檢查 ${t.time.slice(5, 10).replace("-", "/")} ${clock(t.time)}：` +
    (t.error || t.rows.map(r => `${r.name} ${r.p60 == null ? "無法預測" : Math.round(r.p60 * 100) + "%"}`).join("、"));
}
function changeAlert(changes) { remember({ alert: { ...config.alert, ...changes } }); setTimeout(drawAlert, 400); }

function setupPhone() {
  $("places-empty").textContent = "點地圖選一個地方，再按「儲存位置」，就能設定下雨提醒。";
  $("detail").textContent = "也可以按右上角「偵測目前位置」。";
  map.fitBounds([[21.8, 119.4], [25.4, 122.1]], { animate: false });
  for (let h = 0; h <= 24; h++) {
    if (h < 24) $("alert-from").add(new Option(hour(h), h));
    if (h > 0) $("alert-to").add(new Option(hour(h), h));
  }
  $("inspector").append($("card-legend"), $("refresh"), $("theme"), $("key"), $("about"));
  $("card-legend").append($("legend"));
  $("alert-on").onchange = e => {
    const ids = config.alert.ids.filter(id => id !== picked.id && config.places.some(p => p.id === id));
    changeAlert({ ids: e.target.checked ? [...ids, picked.id] : ids });
    if (e.target.checked) phone.allowAlerts();
  };
  $("alert-min").onchange = e => changeAlert({ min: +e.target.value });
  $("alert-from").onchange = e => changeAlert({ from: +e.target.value });
  $("alert-to").onchange = e => changeAlert({ to: +e.target.value });
  $("alert-fix").onclick = () => phone.allowAlerts();
  $("alert-test").onclick = () => phone.testAlert();
  $("key").hidden = false;
  $("key").onclick = () => askKey(false);
  drawAlert();
}
// 下面這幾個由手機程式呼叫
window.phoneState = s => onState(s);
window.phoneResume = () => { drawAlert(); loadForecast(); loadPlaces(); };
window.phoneOpen = id => { const p = config && config.places.find(x => x.id === id); if (p) pick(p, { zoom: 9 }); };
window.phoneLocation = r => {
  $("locate").disabled = false;
  if (r.error) notice(r.error); else located(r.lat, r.lon, r.accuracy);
};
window.phoneBack = () => { const d = $("dialog"); if (!d.open) return false; if (!$("dlg-cancel").hidden) d.close("cancel"); return true; };

/* ---------- 其他按鈕 ---------- */
$("theme").onclick = () => {
  remember({ theme: document.documentElement.dataset.theme === "dark" ? "light" : "dark" });
  applyTheme();
};
$("refresh").onclick = () => { post("/api/refresh").catch(() => {}); loadForecast(); };
$("opacity").oninput = e => { remember({ opacity: e.target.value / 100 }); show(shown, true); };
$("arrows").onchange = e => { remember({ arrows: e.target.checked }); drawArrows(); };
$("about").onclick = () => ask({ title: "資料來源與限制", ok: "知道了", cancel: false, html:
  `<p>雷達回波、雨量站、雨量估計都來自中央氣象署開放資料，每 10 分鐘更新，觀測後約 7 分鐘發布。</p>
   <p>機率是「一小時內，雨量站會不會量到 0.5 mm 以上」。雷達看到的雨常常沒落到地面，所以用附近雨量站的實況修正；毛毛雨可能算不進去。</p>
   <p>預測是把現有的雨區沿著移動方向往前推。它算不出突然長出來的雷陣雨，也算不出雨區增強或消散；越後面的時間越不準。</p>
   <p>開始和停止的時間是目前資料下最好的推估，每 10 分鐘會用新資料重算，越接近越準。用歷史資料檢驗：一小時內真的有下的，開始時間約三分之二落在前後 10 分鐘內；停止時間約一半落在前後 20 分鐘內。</p>
   <p>目前只用 2026 年 12 月的冬季天氣檢驗過，夏天午後雷陣雨和颱風還沒有。</p>
   <p>重要決定請以氣象署發布的預報和警特報為準。</p>` });

/* ---------- 狀態 ---------- */
function drawStatus() {
  const el = $("status"), t = state.obs_time;
  el.className = "caption";
  if (state.busy) el.innerHTML = `<i class="dot"></i><span class="text">${esc(state.busy)}</span>`;
  else if (state.error) {
    el.classList.add("bad");
    el.innerHTML = `<i class="ic"></i><span class="text">${esc(state.error)}</span>`; setIcon(el.firstChild, "warning");
  } else if (state.hint) el.innerHTML = `<span class="text">${esc(state.hint)}</span>`;
  else if (t) {
    const next = new Date(new Date(t).getTime() + 17 * 60000);
    el.classList.add("ok");
    el.innerHTML = `<i class="ic"></i><span class="text">雷達 ${clock(t)}${state.partial ? "｜行動網路，只載入附近" : ""}｜下次約 ${next.toLocaleTimeString("zh-TW", { hour: "2-digit", minute: "2-digit", hour12: false })}</span>`;
    setIcon(el.firstChild, "check");
  }
  el.title = el.textContent;
}

function onState(s) {
  const old = state;
  state = s;
  if (s.frames.map(f => f.id).join() !== old.frames.map(f => f.id).join()) syncFrames();
  if (String(s.bounds) !== String(old.bounds) || s.partial !== old.partial) drawEdges();
  if (s.obs_time !== old.obs_time) {
    drawArrows();
    if (s.obs_time && !old.obs_time && !matchMedia("(prefers-reduced-motion: reduce)").matches) start();
  }
  drawStatus();
  if (s.obs_time !== old.obs_time || !s.busy) { loadForecast(); loadPlaces(); }
}

// Edge 已經開著時會忽略指定的視窗大小，太小就自己放大 (設計規範的最小尺寸是 1100 × 680)
if (!phone && !matchMedia("(display-mode: browser)").matches && (outerWidth < 1100 || outerHeight < 680) && screen.availWidth >= 1100) {
  resizeTo(Math.min(1320, screen.availWidth), Math.min(860, screen.availHeight));
}

(async () => {
  config = await (await fetch("/api/config")).json();
  applyTheme();
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyTheme);
  $("opacity").value = config.opacity * 100;
  $("arrows").checked = config.arrows;
  bases[config.base].addTo(map);
  const ctx = $("scale").getContext("2d");
  const { colors } = await (await fetch("/api/scale")).json();
  colors.forEach((c, i) => { ctx.fillStyle = "#" + c; ctx.fillRect(i * 260 / 66, 0, 260 / 66 + 1, 8); });
  drawPlaces();
  if (phone) setupPhone();
  if (config.last) pick(config.last, { zoom: 9 });
  setInterval(() => { loadForecast(); loadPlaces(); }, 60000);
  if (phone) {
    phone.ready();
    if (!JSON.parse(phone.status()).key) askKey(true);
    return;
  }
  const events = new EventSource("/api/events");
  events.onmessage = e => onState(JSON.parse(e.data));
  events.onerror = () => {
    const el = $("status");
    el.className = "caption bad"; el.textContent = "程式已經關閉，請重新開啟。";
  };
})();
