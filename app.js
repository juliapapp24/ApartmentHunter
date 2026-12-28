"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const safeUrl = (u) => (/^https?:\/\//i.test(String(u || "")) ? esc(u) : "#");
const money = (n) => (n == null || n === "" ? "" : "$" + Math.round(n).toLocaleString());
const PRICE_FLOOR = 500, PRICE_CEIL = 10000;

const EXAMPLES = [
  ["1BR with den/office/dining room OR any 2BR, with laundry + dishwasher",
    '((beds == 1 AND has(den, office, "dining room", "junior 4")) OR beds == 2)\nAND has(in_unit_laundry, building_laundry)\nAND has(dishwasher)'],
  ["Same thing, built from saved filters", "(@one_bed_plus OR @two_bed) AND @laundry AND has(dishwasher)"],
  ["Your original wording (works as typed)",
    "((bedroom # == 1 AND has (den, office, dining room) OR (bedroom # == 2) ) AND (has in-unit_laundry OR has in-house_laundry) AND (has dishwasher)"],
  ["Exactly one kind of laundry (XOR)", "has(in_unit_laundry) XOR has(building_laundry)"],
  ["2BR under $3,500 with outdoor space", "beds == 2 AND price <= 3500 AND has(outdoor_space)"],
  ["Within a 40-minute transit commute (set your address first)",
    '((beds == 1 AND has(den, office, "dining room")) OR beds == 2)\nAND commute <= 40'],
  ["Only certain neighborhoods", 'beds >= 1 AND neighborhood in ("Astoria", "Long Island City", "Greenpoint", "Williamsburg")'],
  ["Elevator + dishwasher, but no doorman", "has(elevator) AND has(dishwasher) AND NOT has(doorman)"],
  ["Lots of photos and a floor plan", "photos >= 10 AND has_floorplan"],
  ["Listed in the last 7 days, no fee", "days <= 7 AND no_fee"],
];

const state = {
  settings: null, filters: [], help: null, labels: {}, boroughs: [],
  results: null, shown: 0, pageSize: 60,
  detail: null, gallery: { tab: "photos", idx: 0 }, detailGen: 0,
  polling: null, wasRunning: false, editingFilter: null, lastReload: 0,
  commute: null, commutePoll: null, commuteEpoch: 0, route: null, routeKey: "",
};

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {} };
  if (opts.json !== undefined) {
    init.method = opts.method || "POST";
    init.headers["content-type"] = "application/json";
    init.body = JSON.stringify(opts.json);
  }
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), opts.timeout || 30000);
  init.signal = ctrl.signal;
  let r;
  try {
    r = await fetch(path, init);
  } catch (e) {
    const offline = e.name !== "AbortError";
    setOffline(offline);
    throw new Error(offline ? "Can't reach the Apartment Hunter app — is it still running?" : "The request timed out.");
  } finally {
    clearTimeout(timer);
  }
  setOffline(false);
  let data = null;
  try { data = await r.json(); } catch (_) { /* not JSON */ }
  if (!r.ok && !(data && typeof data === "object")) throw new Error(`HTTP ${r.status}`);
  return data;
}

function setOffline(offline) {
  let b = $("#offline");
  if (!b) {
    document.body.insertAdjacentHTML("afterbegin",
      '<div id="offline" class="banner warn hidden">Can\'t reach the Apartment Hunter app. If you closed its window, start it again (start.command), then reload this page.</div>');
    b = $("#offline");
  }
  b.classList.toggle("hidden", !offline);
}

let toastTimer = null;
function toast(msg, ms = 4000) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), ms);
}

function ago(iso) {
  const s = (Date.now() - Date.parse(iso)) / 1000;
  if (!isFinite(s)) return "";
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

/* ------------------------------------------------------------------ settings */
let pendingPatch = {}, saveTimer = null;
function saveSettings(patch, { reload = true, delay = 350 } = {}) {
  Object.assign(state.settings, patch);
  Object.assign(pendingPatch, patch);
  clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    const p = pendingPatch;
    pendingPatch = {};
    await api("/api/settings", { json: p });
    if (reload) loadResults();
  }, delay);
}

function renderControls() {
  const s = state.settings;
  setPrice(s.price_min, s.price_max);
  $("#boroughChecks").innerHTML = state.boroughs.map((b) => pill("borough", b, b, s.boroughs.includes(b))).join("");
  $("#sourceChecks").innerHTML = Object.entries(state.labels).map(([k, label]) => pill("source", k, label, s.sources.includes(k))).join("");
  $("#query").value = s.query || "";
  $("#sort").value = s.sort || "newest";
  $("#includePending").checked = !!s.include_pending;
  $("#favoritesOnly").checked = !!s.favorites_only;
  $("#showHidden").checked = !!s.show_hidden;
  setCommuteMax(s.commute_max);
  $("#examples").innerHTML = '<option value="">Examples…</option>' +
    EXAMPLES.map(([label], i) => `<option value="${i}">${esc(label)}</option>`).join("");
}

function pill(kind, value, label, on) {
  return `<label class="pill ${on ? "on" : ""}"><input type="checkbox" data-${kind}="${esc(value)}" ${on ? "checked" : ""}> ${esc(label)}</label>`;
}

function setPrice(min, max) {
  min = Math.max(0, Math.round(+min || 0));
  max = Math.max(min, Math.round(+max || 0));
  $("#priceMin").value = min;
  $("#priceMax").value = max;
  $("#rangeMin").value = Math.min(Math.max(min, PRICE_FLOOR), PRICE_CEIL);
  $("#rangeMax").value = Math.min(Math.max(max, PRICE_FLOOR), PRICE_CEIL);
  const span = PRICE_CEIL - PRICE_FLOOR;
  const a = (Math.min(Math.max(min, PRICE_FLOOR), PRICE_CEIL) - PRICE_FLOOR) / span * 100;
  const b = (Math.min(Math.max(max, PRICE_FLOOR), PRICE_CEIL) - PRICE_FLOOR) / span * 100;
  const fill = $("#rangeFill");
  fill.style.left = a + "%";
  fill.style.width = Math.max(0, b - a) + "%";
}

function onRange(which) {
  let lo = +$("#rangeMin").value, hi = +$("#rangeMax").value;
  if (lo > hi - 50) {
    if (which === "min") lo = hi - 50; else hi = lo + 50;
  }
  setPrice(lo, hi);
  saveSettings({ price_min: lo, price_max: hi }, { delay: 450 });
}

function onPriceInput() {
  const lo = +$("#priceMin").value || 0, hi = +$("#priceMax").value || 0;
  if (hi && hi < lo) return;
  setPrice(lo, hi);
  saveSettings({ price_min: lo, price_max: hi }, { delay: 700 });
}

/* ------------------------------------------------------------------ query */
let validateTimer = null;
function errorContext(q, pos, end) {
  if (pos == null) return "";
  const stop = Math.max(end ?? pos + 1, pos + 1);
  const a = Math.max(0, pos - 32), b = Math.min(q.length, stop + 32);
  return `<span class="ctx">${a > 0 ? "…" : ""}${esc(q.slice(a, pos))}<mark>${esc(q.slice(pos, stop) || " ")}</mark>${esc(q.slice(stop, b))}${b < q.length ? "…" : ""}</span>`;
}

async function validateQuery() {
  const q = $("#query").value;
  const r = await api("/api/validate", { json: { query: q } });
  const el = $("#queryMsg");
  if (!r.ok) {
    el.innerHTML = `<span class="err">⚠ ${esc(r.error.message)}</span>${errorContext(q, r.error.pos, r.error.end)}`;
  } else {
    el.innerHTML = (r.warnings || []).map((w) => `<div class="warnline">ℹ ${esc(w)}</div>`).join("") +
      `<div class="okline">✓ Looks good — searches ${esc(r.scope)}</div>`;
  }
  return r;
}

async function applyQuery() {
  const q = $("#query").value;
  const r = await validateQuery();
  if (!r.ok) {
    const ta = $("#query");
    ta.focus();
    ta.setSelectionRange(r.error.pos ?? 0, Math.max(r.error.end ?? 0, r.error.pos ?? 0));
    return;
  }
  state.settings.query = q;
  await api("/api/settings", { json: { query: q } });
  await loadResults();
}

/* ------------------------------------------------------------------ saved filters */
function renderFilters() {
  const list = $("#filterList");
  if (!state.filters.length) {
    list.innerHTML = '<li class="muted">No saved filters yet.</li>';
    return;
  }
  list.innerHTML = state.filters.map((f) => `
    <li>
      <div class="fname">@${esc(f.name)}</div>
      <div class="fexpr">${esc(f.expression)}</div>
      ${f.error ? `<div class="ferr">⚠ ${esc(f.error)}</div>` : ""}
      <div class="fbtns">
        <button class="btn tiny" data-insert="${esc(f.name)}" title="Insert @${esc(f.name)} into the query">Insert</button>
        <button class="btn tiny ghost" data-edit="${esc(f.name)}">Edit</button>
        <button class="btn tiny ghost danger" data-del="${esc(f.name)}">Delete</button>
      </div>
    </li>`).join("");
}

function openFilterForm(name) {
  const f = state.filters.find((x) => x.name === name);
  state.editingFilter = f ? f.name : null;
  $("#filterName").value = f ? f.name : "";
  $("#filterExpr").value = f ? f.expression : ($("#query").value || "");
  $("#filterErr").innerHTML = "";
  $("#filterForm").classList.remove("hidden");
  $("#filterName").focus();
}

async function saveFilter(ev) {
  ev.preventDefault();
  const name = $("#filterName").value.trim(), expression = $("#filterExpr").value.trim();
  const r = await api("/api/filters", { json: { name, expression, old_name: state.editingFilter } });
  if (!r.ok) {
    $("#filterErr").innerHTML = `<span class="err">⚠ ${esc(r.error.message)}</span>${errorContext(expression, r.error.pos, r.error.end)}`;
    return;
  }
  state.filters = r.filters;
  $("#filterForm").classList.add("hidden");
  renderFilters();
  validateQuery();
  loadResults();
  toast(`Saved @${name}`);
}

function insertAtCursor(text) {
  const ta = $("#query");
  const s = ta.selectionStart ?? ta.value.length, e = ta.selectionEnd ?? s;
  const before = ta.value.slice(0, s), after = ta.value.slice(e);
  const pad1 = before && !/[\s(]$/.test(before) ? " " : "", pad2 = after && !/^[\s)]/.test(after) ? " " : "";
  ta.value = before + pad1 + text + pad2 + after;
  const pos = (before + pad1 + text).length;
  ta.focus();
  ta.setSelectionRange(pos, pos);
  clearTimeout(validateTimer);
  validateTimer = setTimeout(validateQuery, 200);
}

/* ------------------------------------------------------------------ commute */
const COMMUTE_ANY = 105;  // the slider's last stop means "no limit"

function setCommuteMax(v) {
  v = Math.max(0, Math.round(+v || 0));
  if (document.activeElement !== $("#commuteMax")) $("#commuteMax").value = v || "";
  $("#commuteRange").value = v ? Math.min(Math.max(v, 10), 100) : COMMUTE_ANY;
}

function renderCommute(st) {
  state.commute = st;
  const on = !!(st && st.configured);
  $("#commuteClear").classList.toggle("hidden", !on);
  $("#commuteLimit").classList.toggle("hidden", !on);
  if (on && document.activeElement !== $("#commuteAddr")) $("#commuteAddr").value = st.address || "";
  if (on && document.activeElement !== $("#commuteArrive")) $("#commuteArrive").value = st.arrive || "09:00";
  let html;
  if (!on) {
    html = '<p class="hint">Enter where you commute to and every listing shows its door-to-door time by subway, bus, train or ferry. You can then filter or sort by it.</p>';
  } else if (st.state === "working") {
    html = `<div class="commute-working"><div class="spinner"></div><span>${esc(st.message || "Calculating…")}</span></div>
      <p class="hint">The first time takes about a minute while it downloads the MTA and NYC Ferry timetables.</p>`;
  } else if (st.state === "error") {
    html = `<div class="commute-error">${esc(st.message || "Couldn't calculate commute times.")}</div>
      <button type="button" class="btn tiny" data-commute-retry>Try again</button>`;
  } else {
    html = `<div class="commute-dest" title="${esc(st.address)}">📍 ${esc(st.label || st.address)}</div>
      <p class="hint">Weekday timetables · door to door, including walking and waiting.</p>`;
  }
  if (on && st.state !== "error" && (st.warnings || []).length) {
    html += `<details class="commute-warn"><summary>${st.warnings.length} timetable note${st.warnings.length === 1 ? "" : "s"}</summary>
      <ul>${st.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></details>`;
  }
  $("#commuteStatus").innerHTML = html;
  if (state.settings) setCommuteMax(state.settings.commute_max);
}

async function submitCommute() {
  const address = $("#commuteAddr").value.trim();
  const arrive = $("#commuteArrive").value || "09:00";
  if (!address) {
    toast("Enter an address first.");
    $("#commuteAddr").focus();
    return;
  }
  const btn = $("#commuteSet");
  btn.disabled = true;
  btn.textContent = "Finding…";
  stopCommutePolling();
  let r;
  try {
    r = await api("/api/commute", { json: { address, arrive }, timeout: 60000 });
  } catch (e) {
    toast(e.message);
    if (state.commute && state.commute.state === "working") startCommutePolling();
    return;
  } finally {
    btn.disabled = false;
    btn.textContent = "Set";
  }
  renderCommute(r.status);
  if (r.status.state === "working") startCommutePolling();
  if (!r.ok) {
    $("#commuteStatus").insertAdjacentHTML("afterbegin", `<div class="commute-error">${esc(r.error)}</div>`);
    return;
  }
  loadResults(true);
}

async function clearCommute() {
  stopCommutePolling();
  let r;
  try { r = await api("/api/commute", { method: "DELETE" }); } catch (e) { toast(e.message); return; }
  $("#commuteAddr").value = "";
  renderCommute(r.status);
  loadResults(true);
}

// One status request at a time; Set and Remove start a new epoch so late answers from before are ignored.
function startCommutePolling() {
  if (state.commutePoll) return;
  const epoch = state.commuteEpoch;
  const tick = async () => {
    let st = null;
    try { st = await api("/api/commute"); } catch (_) { /* offline for a moment: keep trying */ }
    if (epoch !== state.commuteEpoch) return;
    if (st) {
      renderCommute(st);
      if (st.state !== "working") {
        state.commutePoll = null;
        if (st.state === "ready") {
          toast("Commute times are ready.");
          loadResults(true);
          refreshOpenDetail();
        }
        return;
      }
    }
    state.commutePoll = setTimeout(tick, 1500);
  };
  state.commutePoll = setTimeout(tick, 1500);
}
function stopCommutePolling() {
  clearTimeout(state.commutePoll);
  state.commutePoll = null;
  state.commuteEpoch++;
}

function commuteLine(c) {
  if (c.commute != null) {
    const walk = c.commute_via === "walk";
    const via = c.commute_via ? ` <span class="via">· ${esc(c.commute_via)}</span>` : "";
    return `<div class="commute-line" title="Door to door by public transit">${walk ? "🚶" : "🚇"} <strong>${c.commute} min</strong>${via}</div>`;
  }
  if (c.commute_over) return `<div class="commute-line far" title="Longer than ${c.commute_over} minutes">🚇 ${c.commute_over}+ min</div>`;
  if (state.commute && state.commute.state === "ready") {
    return '<div class="commute-line far" title="This listing has no map location">🚇 commute unknown</div>';
  }
  return "";
}

function badgeStyle(hex) {
  const h = /^[0-9a-f]{6}$/i.test(hex || "") ? hex : "6b7385";
  const n = parseInt(h, 16);
  const light = 0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255) > 165;
  return `background:#${h};color:${light ? "#1d2433" : "#fff"}`;
}

// Google Maps transit directions from this apartment to the commute address (a plain link: free, no API key).
// Maps links can't set an arrival time, so Google opens with "leave now"; you can switch to "Arrive by" there.
function mapsLink(d) {
  const st = state.commute;
  let origin = d.lat != null && d.lng != null ? `${d.lat},${d.lng}` : "";
  if (!origin && d.address && !/undisclosed/i.test(d.address)) {
    origin = [d.address, d.neighborhood || d.borough, "NY", d.zip].filter(Boolean).join(", ");
  }
  if (!origin) return "";
  const url = "https://www.google.com/maps/dir/?" + new URLSearchParams({
    api: "1", origin, destination: st.address || `${st.lat},${st.lng}`, travelmode: "transit",
  });
  return `<div class="row"><a class="btn small ghost" href="${safeUrl(url)}" target="_blank" rel="noopener noreferrer"
    title="Opens Google's transit directions (for leaving now; switch to “Arrive by” in Google Maps)">Check in Google Maps ↗</a></div>`;
}

function commuteSection(d) {
  const st = state.commute;
  if (!st || !st.configured) return "";
  const known = d.commute != null || d.commute_over;
  const head = d.commute != null ? ` · ${d.commute} min` : d.commute_over ? ` · ${d.commute_over}+ min` : "";
  const body = known ? `<div id="routeBox">${routeHtml()}</div>`
    : `<p class="muted">${st.state === "ready" ? "This listing has no map location, so its commute is unknown."
      : st.state === "error" ? "Commute times couldn't be calculated (see the sidebar)." : "Commute times are still being calculated…"}</p>`;
  return `<h4>Commute${head} <span class="muted dest">to ${esc(st.label || st.address)} by ${esc(st.arrive_label)}</span></h4>${body}${mapsLink(d)}`;
}

// A route belongs to one opening of one listing with one commute value; anything else is fetched again.
function routeKey() {
  const d = state.detail;
  return d ? `${state.detailGen}|${d.key}|${d.commute}|${d.commute_over}` : "";
}

function ensureRoute() {
  const d = state.detail;
  if (!d || (d.commute == null && !d.commute_over) || state.routeKey === routeKey()) return;
  state.routeKey = routeKey();
  loadRoute(d.key, state.routeKey);
}

function routeHtml() {
  const r = state.route;
  if (!r || r.key !== routeKey()) return '<div class="row"><div class="spinner"></div> Finding the route…</div>';
  const j = r.data;
  if (!j.ok) return `<p class="muted">${esc(j.error)}</p>`;
  if (!j.legs.length) return `<p class="muted">No public transit route within ${state.commute.horizon} minutes.</p>`;
  const legs = j.legs.map((l) => {
    if (l.kind === "walk") {
      const to = l.to_name === "destination" ? "your destination" : l.to_name;
      return `<li class="leg"><span class="leg-ico">🚶</span><span>Walk ${l.minutes} min${to ? ` to ${esc(to)}` : ""}</span></li>`;
    }
    return `<li class="leg"><span class="route-badge" style="${badgeStyle(l.color)}">${esc(l.route)}</span>
      <span>${esc(l.depart)} <strong>${esc(l.from_name)}</strong> → ${esc(l.arrive)} <strong>${esc(l.to_name)}</strong>
      <span class="muted">· ${l.minutes} min, ${l.stops} stop${l.stops === 1 ? "" : "s"}${l.headsign ? `, toward ${esc(l.headsign)}` : ""}</span></span></li>`;
  }).join("");
  return `<ol class="legs">${legs}</ol>`;
}

async function loadRoute(listingKey, key) {
  let data;
  try {
    data = await api("/api/commute/route?key=" + encodeURIComponent(listingKey), { timeout: 60000 });
  } catch (e) {
    data = { ok: false, error: e.message };
  }
  if (key !== routeKey()) return;  // closed, or now a different listing or commute
  state.route = { key, data };
  const box = $("#routeBox");
  if (box) box.innerHTML = routeHtml();
  if (!data.ok && data.retry) {  // the server is rebuilding its timetables: follow along and try again
    startCommutePolling();
    setTimeout(() => {
      if (key === routeKey() && state.route && state.route.key === key) {
        state.routeKey = "";
        ensureRoute();
      }
    }, 4000);
  }
}

// When commute times become ready, an open listing picks them up without being reopened.
async function refreshOpenDetail() {
  const d = state.detail, gen = state.detailGen;
  if (!d || $("#modal").classList.contains("hidden")) return;
  let r;
  try { r = await api("/api/listing?key=" + encodeURIComponent(d.key)); } catch (_) { return; }
  if (gen !== state.detailGen || !state.detail || !r || r.error || r.replaced) return;
  state.detail = r;
  renderDetail();
  ensureRoute();
}

/* ------------------------------------------------------------------ results */
let loadSeq = 0;
async function loadResults(keep = false) {
  const seq = ++loadSeq;
  let r;
  try {
    r = await api("/api/listings");
  } catch (e) {
    if (seq === loadSeq) toast(e.message);
    return;
  }
  if (seq !== loadSeq) return;
  state.results = r;
  state.shown = keep ? Math.max(state.shown, state.pageSize) : state.pageSize;
  renderResults();
}

function factsText(c) {
  return [c.beds, c.baths ? `${c.baths} ba` : "", c.sqft ? `${Number(c.sqft).toLocaleString()} ft²` : ""].filter(Boolean).join(" · ");
}

function cardHtml(c) {
  const thumb = c.thumb
    ? `<img loading="lazy" referrerpolicy="no-referrer" src="${safeUrl(c.thumb)}" alt="" onerror="this.remove()">`
    : "";
  const others = c.sites.filter((s) => s.source !== c.source).map((s) => s.label);
  const chips = (c.matched || []).map((m) => `<span class="chip">${esc(m)}</span>`).join("");
  const hood = [c.neighborhood, c.borough].filter(Boolean).join(", ") +
    (c.kind === "building" ? ` · building${c.units_available ? `, ${c.units_available} units` : ""}` : "");
  return `<article class="card ${c.mark === "hide" ? "hidden-mark" : ""}" data-key="${esc(c.key)}">
    <div class="thumb"><div class="noimg">No photo</div>${thumb}
      <span class="badge src ${esc(c.source)}">${esc(c.source_label)}</span>
      ${c.is_new ? '<span class="badge new">NEW</span>' : ""}
      <span class="badge photos">📷 ${c.photo_count}</span>
      ${c.floorplan_count ? '<span class="badge fp">▦ Floor plan</span>' : ""}
    </div>
    <button class="fav ${c.mark === "fav" ? "on" : ""}" data-fav="${esc(c.group_key)}" data-mark="${esc(c.mark)}" title="Favorite">${c.mark === "fav" ? "★" : "☆"}</button>
    <div class="body">
      <div class="price">${esc(c.price)}${c.no_fee ? '<span class="nofee">NO FEE</span>' : ""}</div>
      <div class="facts">${esc(factsText(c))}</div>
      <div class="addr" title="${esc(c.address)}">${esc(c.address || "Address not listed")}</div>
      <div class="hood">${esc(hood)}</div>
      ${commuteLine(c)}
      ${chips ? `<div class="chips">${chips}</div>` : ""}
      ${others.length ? `<div class="also">Also on ${esc(others.join(", "))}</div>` : ""}
    </div>
  </article>`;
}

function renderResults() {
  const r = state.results;
  const sum = $("#summary"), grid = $("#grid"), empty = $("#empty");
  if (!r) return;
  if (r.error) {
    sum.innerHTML = `<span class="big">Query error</span> <span class="sub">${esc(r.error.message)}</span>`;
    grid.innerHTML = "";
    $("#pendingWrap").classList.add("hidden");
    $("#moreWrap").classList.add("hidden");
    empty.classList.add("hidden");
    return;
  }
  const st = r.stats || {};
  const warn = (r.warnings || []).map((w) => `<span class="warnline">ℹ ${esc(w)}</span>`).join(" ");
  sum.innerHTML = `<span class="big">${(st.matches || 0).toLocaleString()} match${st.matches === 1 ? "" : "es"}</span>
    <span class="sub">${st.pending ? `· ${st.pending.toLocaleString()} possible (details pending) ` : ""}· ${money(state.settings.price_min)}–${money(state.settings.price_max)}
    · ${(st.apartments || 0).toLocaleString()} apartments on file${st.hidden ? ` · ${st.hidden} hidden` : ""}${st.over_commute ? ` · ${st.over_commute.toLocaleString()} over ${state.settings.commute_max} min away` : ""}</span> ${warn}`;

  if (!st.listings) {
    empty.innerHTML = `<strong>No listings yet.</strong><br><br>Click <strong>↻ Refresh listings</strong> to search StreetEasy, Zillow and Redfin.
      A Chrome window opens and visits the sites the way you would. If a site asks you to prove you're human, complete it in that window.
      The first refresh takes a while because each listing's description is downloaded one at a time; results appear as they come in.`;
    empty.classList.remove("hidden");
  } else if (!r.matches.length && !r.pending.length) {
    empty.innerHTML = "<strong>Nothing matches.</strong><br>Try widening the price range, enabling more sites/boroughs, or loosening the query.";
    empty.classList.remove("hidden");
  } else {
    empty.classList.add("hidden");
  }
  grid.innerHTML = r.matches.slice(0, state.shown).map(cardHtml).join("");
  $("#moreWrap").classList.toggle("hidden", r.matches.length <= state.shown);
  const pend = r.pending || [];
  $("#pendingWrap").classList.toggle("hidden", !pend.length);
  $("#pendingGrid").innerHTML = pend.map(cardHtml).join("");
}

async function toggleMark(groupKey, mark) {
  await api("/api/mark", { json: { group_key: groupKey, mark } });
  const update = (c) => { if (c.group_key === groupKey) c.mark = mark; };
  if (state.results) {
    state.results.matches.forEach(update);
    (state.results.pending || []).forEach(update);
  }
  if (state.detail && state.detail.group_key === groupKey) {
    state.detail.mark = mark;
    renderDetail();
  }
  if (mark === "hide" || state.settings.favorites_only) loadResults(true); else renderResults();
}

/* ------------------------------------------------------------------ detail */
function showModal(sel) { $(sel).classList.remove("hidden"); document.body.style.overflow = "hidden"; }
function hideModal(sel) {
  $(sel).classList.add("hidden");
  if ($$(".modal:not(.hidden)").length === 0) document.body.style.overflow = "";
}

async function openDetail(key) {
  const gen = ++state.detailGen;
  state.route = null;
  showModal("#modal");
  $("#detailBody").innerHTML = '<div class="row"><div class="spinner"></div> Loading…</div>';
  let d;
  try {
    d = await api("/api/listing?key=" + encodeURIComponent(key));
  } catch (e) {
    if (gen !== state.detailGen) return;
    $("#detailBody").innerHTML = `<div class="notice">${esc(e.message)}</div>
      <div class="row"><button class="btn small" data-retry="${esc(key)}">Try again</button></div>`;
    return;
  }
  if (gen !== state.detailGen) return;  // the user closed this or opened another listing meanwhile
  if (!d || d.error) {
    $("#detailBody").innerHTML = '<p>This listing is no longer available.</p>';
    return;
  }
  if (d.replaced) {
    hideModal("#modal");
    toast(`This building's ${d.unit_count || ""} available units are now listed individually.`);
    loadResults(true);
    return;
  }
  state.detail = d;
  state.gallery = { tab: d.photos.length || !d.floorplans.length ? "photos" : "plans", idx: 0 };
  renderDetail();
  ensureRoute();
  if (d.needs_details) loadDetailNow();
}

function highlight(text, spans) {
  const chars = Array.from(text || "");  // server offsets count code points
  const merged = [];
  for (const [s, e] of spans || []) {
    const last = merged[merged.length - 1];
    if (last && s <= last[1]) last[1] = Math.max(last[1], e); else merged.push([s, e]);
  }
  let out = "", pos = 0;
  for (const [s, e] of merged) {
    if (s < pos) continue;
    out += esc(chars.slice(pos, s).join("")) + "<mark>" + esc(chars.slice(s, e).join("")) + "</mark>";
    pos = e;
  }
  return out + esc(chars.slice(pos).join(""));
}

function galleryList() {
  const d = state.detail;
  return state.gallery.tab === "plans" ? d.floorplans : d.photos;
}

function renderDetail() {
  const d = state.detail, g = state.gallery;
  const list = galleryList();
  if (g.idx >= list.length) g.idx = 0;
  const img = list[g.idx];
  const tabs = `<div class="tabs">
      <button class="tab ${g.tab === "photos" ? "active" : ""}" data-tab="photos">Photos (${d.photos.length})</button>
      <button class="tab ${g.tab === "plans" ? "active" : ""}" data-tab="plans">Floor plan${d.floorplans.length === 1 ? "" : "s"} (${d.floorplans.length})</button>
    </div>`;
  const stage = `<div class="stage ${g.tab === "plans" ? "plan" : ""}">
      ${img ? `<img id="stageImg" src="${safeUrl(img.url)}" referrerpolicy="no-referrer" alt="">`
            : `<div class="noimg">${g.tab === "plans" ? (d.needs_details ? "Floor plans load with the full listing…" : "No floor plan on any site") : "No photos"}</div>`}
      ${list.length > 1 ? '<button class="nav prev" data-nav="-1">‹</button><button class="nav next" data-nav="1">›</button>' : ""}
      ${img ? `<div class="counter">${g.idx + 1} / ${list.length}</div>` : ""}
      ${img && img.caption ? `<div class="caption">${esc(img.caption)}</div>` : ""}
    </div>`;
  const thumbs = list.length > 1 ? `<div class="thumbs">${list.map((p, i) =>
    `<img loading="lazy" referrerpolicy="no-referrer" src="${safeUrl(p.thumb || p.url)}" data-idx="${i}" class="${i === g.idx ? "active" : ""}" alt="">`).join("")}</div>` : "";

  const facts = [d.beds, d.baths ? `${d.baths} ba` : "", d.sqft ? `${Number(d.sqft).toLocaleString()} ft²` : ""].filter(Boolean).join(" · ");
  const meta = [
    d.no_fee ? '<span class="chip">No fee</span>' : "",
    d.available ? `<span class="chip gray">${/^avail/i.test(d.available) ? "" : "Available "}${esc(d.available)}</span>` : "",
    d.listed_at ? `<span class="chip gray">Listed ${esc(ago(d.listed_at))}</span>` : "",
    d.kind === "building" ? '<span class="chip gray">Building with several units</span>' : "",
  ].join("");
  const links = d.members.map((m) => `<a class="btn small site ${esc(m.source)} ${m.winner ? "winner" : ""}" href="${safeUrl(m.url)}" target="_blank" rel="noopener noreferrer">
      ${m.winner ? "Open on " : ""}${esc(m.label)} ↗ <span style="opacity:.75">· ${m.photo_count} photos</span></a>`).join("");
  const explain = (d.explain || []).map((a) => {
    const cls = a.value === true ? "yes" : a.value === false ? "no" : "unk";
    const ico = a.value === true ? "✓" : a.value === false ? "✗" : "?";
    const ev = (a.evidence || []).slice(0, 2).map((e) =>
      `${esc(e.term)}: “${esc(e.snippet)}”${e.source ? ` <span class="muted">(${esc(state.labels[e.source] || e.source)})</span>` : ""}`).join("<br>");
    return `<li class="${cls}"><span class="ico">${ico}</span><div>${a.origin ? `<span class="origin">@${esc(a.origin)}</span> ` : ""}<span class="t">${esc(a.text)}</span>${ev ? `<div class="ev">${ev}</div>` : ""}</div></li>`;
  }).join("");
  const fav = d.mark === "fav", hid = d.mark === "hide";

  $("#detailBody").innerHTML = `<div class="detail-grid">
    <div class="gallery">${tabs}${stage}${thumbs}</div>
    <div class="info">
      <div class="price-lg">${esc(d.price)}</div>
      <div class="facts">${esc(facts)}</div>
      <div class="addr">${esc(d.address || "Address not listed")}${d.title && d.title !== d.address ? ` <span class="muted">· ${esc(d.title)}</span>` : ""}</div>
      <div class="hood">${esc([d.neighborhood, d.borough, d.zip].filter(Boolean).join(" · "))}</div>
      <div class="meta-line">${meta}</div>
      <div class="links">${links}</div>
      <div class="row">
        <button class="btn small ${fav ? "primary" : ""}" data-setmark="${fav ? "" : "fav"}">${fav ? "★ Favorited" : "☆ Favorite"}</button>
        <button class="btn small ghost" data-setmark="${hid ? "" : "hide"}">${hid ? "Unhide" : "Hide this listing"}</button>
      </div>
      ${commuteSection(d)}
      <div id="loadNotice">${d.needs_details ? `<div class="notice"><span class="spinner" style="display:inline-block;vertical-align:-3px"></span>
        Loading the full listing from ${esc(d.source_label)}… A browser window may open to fetch it; please leave it open.</div>` : ""}</div>
      ${explain ? `<h4>How it compares to your query</h4><ul class="explain">${explain}</ul>` : ""}
      <h4>Description ${d.description ? `<span class="muted">· from ${esc(d.description_source)}${d.description_full ? "" : " (preview)"}</span>` : ""}</h4>
      <div class="desc">${d.description ? highlight(d.description, d.highlights) : '<span class="muted">No description yet.</span>'}</div>
      ${d.amenities.length ? `<h4>Amenities</h4><div class="chips">${d.amenities.map((a) => `<span class="chip gray">${esc(a)}</span>`).join("")}</div>` : ""}
    </div>
  </div>`;
}

async function loadDetailNow() {
  const d = state.detail;
  const key = d.key, gen = state.detailGen;
  let r;
  try {
    r = await api("/api/listing/load", { json: { key }, timeout: 180000 });
  } catch (e) {
    r = { error: e.message };
  }
  if (gen !== state.detailGen || !state.detail || state.detail.key !== key) return;  // user moved on
  if (r.replaced) {
    hideModal("#modal");
    toast(`This was a building — its ${r.unit_count || ""} available units are now listed individually.`);
    loadResults(true);
    return;
  }
  if (r.error) {
    $("#loadNotice").innerHTML = `<div class="notice">Couldn't load the full listing: ${esc(r.error)}</div>`;
    return;
  }
  state.detail = r;
  renderDetail();
  ensureRoute();
  if (r.errors && r.errors.length) {
    $("#loadNotice").innerHTML = `<div class="notice">Couldn't load everything: ${esc(r.errors.join("; "))}</div>`;
  }
  loadResults(true);
}

function moveGallery(delta) {
  const list = galleryList();
  if (!list.length) return;
  state.gallery.idx = (state.gallery.idx + delta + list.length) % list.length;
  renderDetail();
}

/* lightbox */
const lb = { list: [], idx: 0 };
function openLightbox() {
  lb.list = galleryList();
  lb.idx = state.gallery.idx;
  if (!lb.list.length) return;
  $("#lightbox").classList.remove("hidden");
  showLightbox();
}
function showLightbox() {
  const p = lb.list[lb.idx];
  $("#lbImg").src = /^https?:\/\//i.test(p.url || "") ? p.url : "";
  $("#lbCount").textContent = `${lb.idx + 1} / ${lb.list.length}${p.caption ? " · " + p.caption : ""}`;
}
function moveLightbox(delta) {
  lb.idx = (lb.idx + delta + lb.list.length) % lb.list.length;
  showLightbox();
}

/* ------------------------------------------------------------------ refresh */
function renderLastRefresh(last, counts) {
  const vals = Object.values(counts || {});
  const total = vals.reduce((a, c) => a + c.listings, 0), det = vals.reduce((a, c) => a + c.details, 0);
  let txt = total ? `${total.toLocaleString()} listings on file (${det.toLocaleString()} with full details)` : "No listings yet";
  if (last && last.finished_at) txt += ` · last refresh ${ago(last.finished_at)}${last.status && last.status !== "completed" ? ` (${last.status})` : ""}`;
  $("#lastRefresh").textContent = txt;
}

function handleStatus(s) {
  $("#progress").classList.toggle("hidden", !s.running);
  const btn = $("#refreshBtn");
  btn.disabled = s.running;
  btn.textContent = s.running ? "Refreshing…" : "↻ Refresh listings";
  if (s.running) {
    $("#progPhase").textContent = { starting: "Starting…", searching: "Searching the sites", details: "Downloading listing details" }[s.phase] || s.phase;
    $("#progMsg").textContent = s.message ? "— " + s.message : "";
    $("#progCounts").textContent = Object.entries(s.counts || {}).map(([k, v]) =>
      `${state.labels[k] || k}: ${v.found}${v.details ? ` (+${v.details} details)` : ""}`).join(" · ");
    const pct = s.phase === "details" && s.details_total ? 20 + Math.round(80 * s.details_done / s.details_total) : (s.phase === "searching" ? 12 : 3);
    $("#progBar").style.width = pct + "%";
    const log = $("#progLog");
    const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
    log.textContent = (s.log || []).join("\n");
    if (atBottom) log.scrollTop = log.scrollHeight;
  }
  const cap = $("#captcha");
  if (s.waiting_for) {
    cap.innerHTML = `🔒 ${esc(s.waiting_for_label)} wants to make sure you're human. Switch to the browser window Apartment Hunter opened
      and complete the check there — the refresh continues automatically.`;
    cap.classList.remove("hidden");
  } else {
    cap.classList.add("hidden");
  }
}

async function startRefresh() {
  const r = await api("/api/refresh/start", { method: "POST" });
  handleStatus(r.status);
  state.wasRunning = true;
  startPolling();
}

function startPolling() {
  if (state.polling) return;
  state.polling = setInterval(pollStatus, 1500);
  pollStatus();
}

async function pollStatus() {
  let r;
  try { r = await api("/api/refresh/status"); } catch (_) { return; }
  const s = r.status;
  handleStatus(s);
  renderLastRefresh(r.last_refresh, r.counts);
  if (s.running) {
    if (Date.now() - state.lastReload > 12000) {
      state.lastReload = Date.now();
      loadResults(true);
    }
  } else {
    clearInterval(state.polling);
    state.polling = null;
    if (state.wasRunning) {
      loadResults(true);
      toast(...refreshOutcome(s));
    }
  }
  state.wasRunning = s.running;
}

function refreshOutcome(s) {
  const errs = s.errors || [];
  if (s.outcome === "stopped") return [s.message || "Refresh stopped.", 12000];
  if (s.outcome === "failed") return [errs[errs.length - 1] || "Refresh failed.", 12000];
  if (errs.length) return [`Refresh finished with ${errs.length} warning(s): ${errs[0]}`, 12000];
  return ["Refresh finished.", 4000];
}

/* ------------------------------------------------------------------ help & settings */
function renderHelp() {
  const h = state.help;
  const type = { num: "number", str: "text", bool: "yes / no" };
  const fields = h.fields.map((f) => `<tr><td><code>${esc(f.name)}</code></td><td>${type[f.type]}</td><td>${esc(f.description)}${f.aliases.length ? `<br><span class="muted">also: ${f.aliases.slice(0, 6).map(esc).join(", ")}</span>` : ""}</td></tr>`).join("");
  const feats = h.features.map((f) => `<span class="feat" title="${esc(f.label)}${f.aliases.length ? " — also: " + esc(f.aliases.join(", ")) : ""}"><code>${esc(f.name)}</code></span>`).join("");
  $("#helpBody").innerHTML = `
    <h2>Query syntax</h2>
    <div class="help-cols">
      <div>
        <h3>Combine conditions</h3>
        <table>
          <tr><td><code>A AND B</code></td><td>both (<code>&amp;&amp;</code> works too)</td></tr>
          <tr><td><code>A OR B</code></td><td>either one, or both (<code>||</code>)</td></tr>
          <tr><td><code>A XOR B</code></td><td>exactly one of them (<code>^</code>)</td></tr>
          <tr><td><code>NOT A</code></td><td>the opposite (<code>!</code>)</td></tr>
          <tr><td><code>( … )</code></td><td>grouping</td></tr>
          <tr><td><code>@name</code></td><td>a saved filter</td></tr>
        </table>
        <p class="hint">NOT binds tightest, then AND, then XOR, then OR — so <code>beds == 1 AND has(den) OR beds == 2</code>
          means <code>(beds == 1 AND has(den)) OR beds == 2</code>. Use parentheses when in doubt; missing <code>)</code> at the end are added for you.</p>
        <h3>Keywords and amenities</h3>
        <table>
          <tr><td><code>has(a, b, c)</code></td><td>mentions <em>any</em> of them</td></tr>
          <tr><td><code>has_all(a, b)</code></td><td>mentions all of them</td></tr>
          <tr><td><code>lacks(a, b)</code></td><td>mentions none of them</td></tr>
          <tr><td><code>has dishwasher</code></td><td>single keyword, no parentheses needed</td></tr>
          <tr><td><code>mentions("office")</code></td><td>literal text only (no smart matching)</td></tr>
        </table>
        <p class="hint">Known amenity/room names (list on the right) use smart matching against the description, the
          site's amenity list and structured data — e.g. <code>in_unit_laundry</code> understands “W/D in unit”, and
          <code>dishwasher</code> ignores “no dishwasher”. Anything else, like <code>has("junior 4", sunroom)</code>,
          is searched as a phrase. Quotes are optional unless a phrase has a comma.</p>
        <h3>Comparisons</h3>
        <pre>beds == 1          beds >= 2          beds != studio
price <= 3500      price < 3.5k       price between 2800 and 3600
borough == Queens  neighborhood ~ "heights"   (~ means contains)
neighborhood in ("Astoria", "Greenpoint")     zip == 11222
photos >= 10       has_floorplan      no_fee      days <= 7
commute <= 40      (minutes by public transit — set your address under “Commute by transit” first)</pre>
        <h3>Example</h3>
        <pre>((beds == 1 AND has(den, office, "dining room")) OR beds == 2)
AND (has in-unit_laundry OR has in-house_laundry)
AND has(dishwasher)</pre>
        <p class="hint">A listing whose full description hasn't been downloaded yet can't be checked for keywords; it shows
          under “Possible matches” until a refresh (or opening it) loads the details.</p>
      </div>
      <div>
        <h3>Fields</h3>
        <table><tr><th>Field</th><th>Type</th><th>Meaning</th></tr>${fields}</table>
        <h3>Smart amenity / room names</h3>
        <div>${feats}</div>
        <p class="hint">Hover a name to see its aliases (e.g. <code>in-house_laundry</code> = <code>building_laundry</code>).</p>
      </div>
    </div>`;
}

function openSettings() {
  const s = state.settings;
  $("#autoRefresh").value = String(s.auto_refresh_hours || 0);
  $("#maxDetails").value = s.max_details_per_run;
  $("#showBrowser").checked = !!s.show_browser;
  showModal("#settingsModal");
}

/* ------------------------------------------------------------------ events */
function bindEvents() {
  $("#rangeMin").addEventListener("input", () => onRange("min"));
  $("#rangeMax").addEventListener("input", () => onRange("max"));
  $("#priceMin").addEventListener("input", onPriceInput);
  $("#priceMax").addEventListener("input", onPriceInput);

  $("#boroughChecks").addEventListener("change", () => {
    const sel = $$("#boroughChecks input:checked").map((i) => i.dataset.borough);
    $$("#boroughChecks .pill").forEach((p) => p.classList.toggle("on", $("input", p).checked));
    saveSettings({ boroughs: sel });
  });
  $("#sourceChecks").addEventListener("change", () => {
    const sel = $$("#sourceChecks input:checked").map((i) => i.dataset.source);
    $$("#sourceChecks .pill").forEach((p) => p.classList.toggle("on", $("input", p).checked));
    saveSettings({ sources: sel });
  });

  $("#query").addEventListener("input", () => {
    clearTimeout(validateTimer);
    validateTimer = setTimeout(validateQuery, 350);
  });
  $("#query").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      applyQuery();
    }
  });
  $("#applyBtn").addEventListener("click", applyQuery);
  $("#examples").addEventListener("change", (e) => {
    const ex = EXAMPLES[+e.target.value];
    if (ex) {
      $("#query").value = ex[1];
      applyQuery();
    }
    e.target.value = "";
  });

  $("#sort").addEventListener("change", (e) => saveSettings({ sort: e.target.value }, { delay: 0 }));
  $("#includePending").addEventListener("change", (e) => saveSettings({ include_pending: e.target.checked }, { delay: 0 }));
  $("#favoritesOnly").addEventListener("change", (e) => saveSettings({ favorites_only: e.target.checked }, { delay: 0 }));
  $("#showHidden").addEventListener("change", (e) => saveSettings({ show_hidden: e.target.checked }, { delay: 0 }));

  $("#commuteForm").addEventListener("submit", (e) => {
    e.preventDefault();
    submitCommute();
  });
  $("#commuteClear").addEventListener("click", clearCommute);
  $("#commuteStatus").addEventListener("click", (e) => {
    if (e.target.dataset.commuteRetry !== undefined) submitCommute();
  });
  $("#commuteRange").addEventListener("input", (e) => {
    const v = +e.target.value >= COMMUTE_ANY ? 0 : +e.target.value;
    $("#commuteMax").value = v || "";
    saveSettings({ commute_max: v });
  });
  $("#commuteMax").addEventListener("input", (e) => {
    const v = Math.max(0, Math.min(300, Math.round(+e.target.value || 0)));
    $("#commuteRange").value = v ? Math.min(Math.max(v, 10), 100) : COMMUTE_ANY;
    saveSettings({ commute_max: v });
  });

  $("#newFilterBtn").addEventListener("click", () => openFilterForm(null));
  $("#filterCancel").addEventListener("click", () => $("#filterForm").classList.add("hidden"));
  $("#filterForm").addEventListener("submit", saveFilter);
  $("#filterList").addEventListener("click", async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.insert) insertAtCursor("@" + b.dataset.insert);
    if (b.dataset.edit) openFilterForm(b.dataset.edit);
    if (b.dataset.del && confirm(`Delete saved filter @${b.dataset.del}?`)) {
      const r = await api("/api/filters/" + encodeURIComponent(b.dataset.del), { method: "DELETE" });
      state.filters = r.filters;
      renderFilters();
      validateQuery();
      loadResults();
    }
  });

  const onGridClick = (e) => {
    const fav = e.target.closest(".fav");
    if (fav) {
      e.stopPropagation();
      toggleMark(fav.dataset.fav, fav.dataset.mark === "fav" ? "" : "fav");
      return;
    }
    const card = e.target.closest(".card");
    if (card) openDetail(card.dataset.key);
  };
  $("#grid").addEventListener("click", onGridClick);
  $("#pendingGrid").addEventListener("click", onGridClick);
  $("#moreBtn").addEventListener("click", () => {
    state.shown += state.pageSize;
    renderResults();
  });

  $("#detailBody").addEventListener("click", (e) => {
    const t = e.target;
    if (t.dataset.retry) {
      openDetail(t.dataset.retry);
    } else if (t.dataset.tab) {
      state.gallery = { tab: t.dataset.tab, idx: 0 };
      renderDetail();
    } else if (t.dataset.nav) {
      moveGallery(+t.dataset.nav);
    } else if (t.dataset.idx !== undefined && t.closest(".thumbs")) {
      state.gallery.idx = +t.dataset.idx;
      renderDetail();
    } else if (t.id === "stageImg") {
      openLightbox();
    } else if (t.dataset.setmark !== undefined) {
      toggleMark(state.detail.group_key, t.dataset.setmark);
    }
  });

  document.addEventListener("click", (e) => {
    if (e.target.matches("[data-close]")) {
      const m = e.target.closest(".modal");
      if (m) {
        hideModal("#" + m.id);
        if (m.id === "modal") {
          state.detail = null;
          state.detailGen++;
        }
      }
    }
  });
  document.addEventListener("keydown", (e) => {
    const lbOpen = !$("#lightbox").classList.contains("hidden");
    if (lbOpen) {
      if (e.key === "Escape") $("#lightbox").classList.add("hidden");
      if (e.key === "ArrowLeft") moveLightbox(-1);
      if (e.key === "ArrowRight") moveLightbox(1);
      return;
    }
    if (e.key === "Escape") {
      for (const id of ["#settingsModal", "#helpModal", "#modal"]) {
        if (!$(id).classList.contains("hidden")) {
          hideModal(id);
          if (id === "#modal") {
            state.detail = null;
            state.detailGen++;
          }
          break;
        }
      }
    }
    if (state.detail && !$("#modal").classList.contains("hidden") && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) {
      if (e.key === "ArrowLeft") moveGallery(-1);
      if (e.key === "ArrowRight") moveGallery(1);
    }
  });

  $("#lightbox").addEventListener("click", (e) => {
    if (e.target.classList.contains("prev")) moveLightbox(-1);
    else if (e.target.classList.contains("next")) moveLightbox(1);
    else if (e.target.id !== "lbImg") $("#lightbox").classList.add("hidden");
  });

  $("#refreshBtn").addEventListener("click", startRefresh);
  $("#stopBtn").addEventListener("click", () => api("/api/refresh/stop", { method: "POST" }));
  $("#logToggle").addEventListener("click", () => $("#progLog").classList.toggle("hidden"));
  $("#helpBtn").addEventListener("click", () => {
    renderHelp();
    showModal("#helpModal");
  });
  $("#settingsBtn").addEventListener("click", openSettings);
  $("#autoRefresh").addEventListener("change", (e) => saveSettings({ auto_refresh_hours: +e.target.value }, { reload: false, delay: 0 }));
  $("#maxDetails").addEventListener("change", (e) => saveSettings({ max_details_per_run: +e.target.value }, { reload: false, delay: 0 }));
  $("#showBrowser").addEventListener("change", (e) => saveSettings({ show_browser: e.target.checked }, { reload: false, delay: 0 }));
  $("#closeBrowserBtn").addEventListener("click", async () => {
    await api("/api/browser/close", { method: "POST" });
    toast("The browser window will close (unless a refresh is running).");
  });
}

async function init() {
  const s = await api("/api/state");
  Object.assign(state, { settings: s.settings, filters: s.filters, help: s.help, labels: s.labels, boroughs: s.boroughs });
  renderControls();
  renderCommute(s.commute);
  renderFilters();
  renderLastRefresh(s.last_refresh, s.counts);
  handleStatus(s.refresh);
  bindEvents();
  validateQuery();
  await loadResults();
  if (s.commute && s.commute.state === "working") startCommutePolling();
  if (s.refresh.running) {
    state.wasRunning = true;
    startPolling();
  }
}

init().catch((e) => {
  document.body.insertAdjacentHTML("afterbegin", `<div class="banner warn">Couldn't reach the Apartment Hunter server (${esc(e.message)}). Is it still running?</div>`);
});
