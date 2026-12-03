/* MEZA & SALT — web client (vanilla JS, no build step).
 * Talks only to the FastAPI backend; every price/status shown here is server truth.
 */
const API = "/api";
const ORDER_FLOW = ["placed", "accepted", "preparing", "ready", "out_for_delivery", "delivered"];
const PICKUP_FLOW = ["placed", "accepted", "preparing", "ready", "delivered"];

const S = {
  auth: JSON.parse(localStorage.getItem("ms_auth") || "null"),
  branches: [],
  branchId: Number(localStorage.getItem("ms_branch") || 0) || null,
  cart: { items: [], subtotal_ugx: 0 },
  ws: null,
  wsRooms: [],
  lastSeqs: {},
  wsRetry: 0,
  onWsMessage: null,
  timers: [],
  watchId: null,
  lastFix: null,
  navSim: null,
  navHooks: null,
  riderPay: null,
  ringTimer: null,
  offerTick: null,
  offerMuted: false,
  fleet: null,
};

/* ---------- theme ---------- */
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem("ms_theme", theme);
  const btn = $("#themeIcon");
  if (btn) btn.textContent = theme === "dark" ? "☀" : "☾";
  if (S.maps) Object.values(S.maps).forEach((m) => m && m.invalidateSize && m.invalidateSize());
}

function initTheme() {
  const saved = localStorage.getItem("ms_theme");
  const theme = saved || (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  applyTheme(theme);
  $("#themeBtn").addEventListener("click", () => {
    applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
  });
}

/* ---------- maps ---------- */
const MAP_TILES = "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png";
const OSRM = "https://router.project-osrm.org/route/v1/driving";
/* Meza & Salt is a Kampala business: every map is fenced to the metro area so
 * nobody pans to another continent by accident. Kisimenti, Kyanja and Kansanga
 * all sit well inside this box. */
const KAMPALA_BOUNDS = [[0.185, 32.35], [0.495, 32.80]];

/* Leaflet is ~150 KB of JS plus 15 KB of CSS. Load it the first time a page
 * actually needs a map, then reuse the same promise for every later map. */
const LEAFLET_JS = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
const LEAFLET_CSS = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
let leafletLoading = null;
function ensureLeaflet() {
  if (typeof window.L !== "undefined") return Promise.resolve(window.L);
  if (leafletLoading) return leafletLoading;
  leafletLoading = new Promise((resolve, reject) => {
    if (!document.querySelector("link[data-leaflet]")) {
      const css = document.createElement("link");
      css.rel = "stylesheet";
      css.href = LEAFLET_CSS;
      css.dataset.leaflet = "1";
      document.head.appendChild(css);
    }
    const script = document.createElement("script");
    script.src = LEAFLET_JS;
    script.async = true;
    script.onload = () => resolve(window.L);
    script.onerror = () => {
      leafletLoading = null;
      reject(new Error("map library unavailable"));
    };
    document.head.appendChild(script);
  });
  return leafletLoading;
}

function makeMap(elId, center, zoom = 13) {
  const el = document.getElementById(elId);
  if (!el || typeof L === "undefined") {
    if (el) el.innerHTML = '<div class="empty" style="padding:18px">Map library failed to load (offline?)</div>';
    return null;
  }
  const map = L.map(el, {
    zoomControl: true,
    scrollWheelZoom: false,
    minZoom: 11,
    maxBounds: L.latLngBounds(KAMPALA_BOUNDS),
    maxBoundsViscosity: 0.9,
  }).setView(center, zoom);
  L.tileLayer(MAP_TILES, {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  }).addTo(map);
  S.maps = S.maps || {};
  S.maps[elId] = map;
  return map;
}

function marker(map, latlng, kind, label, popup) {
  if (!map) return null;
  const icon = L.divIcon({
    className: "",
    html: `<div class="map-pin ${kind}">${esc(label)}</div>`,
    iconSize: [30, 30],
    iconAnchor: [15, 15],
  });
  const m = L.marker(latlng, { icon, title: popup || "" }).addTo(map);
  if (popup) m.bindPopup(esc(popup));
  return m;
}

/** OSRM driving route; falls back to a dashed straight line when offline. */
async function drawRoute(map, from, to) {
  try {
    const url = `${OSRM}/${from[1]},${from[0]};${to[1]},${to[0]}?overview=full&geometries=geojson`;
    const res = await fetch(url, { signal: AbortSignal.timeout(6000) });
    const data = await res.json();
    const coords = data.routes[0].geometry.coordinates.map(([lon, lat]) => [lat, lon]);
    L.polyline(coords, { color: "#ff4500", weight: 4, opacity: 0.9 }).addTo(map);
    return { distance_m: data.routes[0].distance, duration_s: data.routes[0].duration, real: true };
  } catch {
    L.polyline([from, to], { color: "#ff4500", weight: 3, dashArray: "6 8", opacity: 0.7 }).addTo(map);
    return { distance_m: null, duration_s: null, real: false };
  }
}

const km = (m) => (m == null ? null : (m / 1000).toFixed(1) + " km");
const mins = (s) => (s == null ? null : Math.max(1, Math.round(s / 60)) + " min");

function geolocationAvailable() {
  return !!(navigator.geolocation && window.isSecureContext);
}

/* ---------- utilities ---------- */
const $ = (sel, root = document) => root.querySelector(sel);
const view = () => $("#view");
const esc = (v) =>
  String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const ugx = (n) => "UGX " + Number(n || 0).toLocaleString("en-UG");
const title = (s) => String(s || "").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
const timeOf = (iso) => (iso ? new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }) : "");
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const dateOf = (iso) => (iso ? new Date(iso).toLocaleString("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "");

/* Line icons, drawn inline so the rider screens don't depend on emoji fonts. */
const ICON = {
  check: '<svg viewBox="0 0 24 24"><path d="M4 12.5l5 5L20 6.5"/></svg>',
  clock: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/></svg>',
  trophy: '<svg viewBox="0 0 24 24"><path d="M8 4h8v5a4 4 0 0 1-8 0z"/><path d="M8 5H5v2a3 3 0 0 0 3 3M16 5h3v2a3 3 0 0 1-3 3"/><path d="M12 13v4M9 21h6"/></svg>',
  wallet: '<svg viewBox="0 0 24 24"><rect x="3" y="6" width="18" height="12" rx="2.5"/><path d="M16 12h2"/></svg>',
  flag: '<svg viewBox="0 0 24 24"><path d="M6 21V4"/><path d="M6 4.5h9l-1.2 3.2H20l-2.2 4.6L20 16H6"/></svg>',
  home: '<svg viewBox="0 0 24 24"><path d="M4 10.5L12 4l8 6.5V20a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z"/></svg>',
  phone: '<svg viewBox="0 0 24 24"><path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a1 1 0 0 1-1 1A16 16 0 0 1 4 5a1 1 0 0 1 1-1z"/></svg>',
  user: '<svg viewBox="0 0 24 24"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 4-6.5 8-6.5s8 2.5 8 6.5"/></svg>',
  coin: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5v9M9.5 10h3.2a1.8 1.8 0 0 1 0 3.6H9.5h3.6"/></svg>',
};

function toast(msg, bad = false) {
  const t = document.createElement("div");
  t.className = "toast" + (bad ? " bad" : "");
  t.textContent = msg;
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), 3800);
}

/** Plate icon for a dish that has no photo yet — SVG so it never renders as tofu. */
const DISH_ICON =
  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="8.6"/><circle cx="12" cy="12" r="4.4"/></svg>';

/* ---------- api ---------- */
async function api(path, opts = {}) {
  const { method = "GET", body, headers = {}, retry = true } = opts;
  const h = { ...headers };
  if (body !== undefined) h["Content-Type"] = "application/json";
  if (S.auth?.access_token) h["Authorization"] = `Bearer ${S.auth.access_token}`;

  const res = await fetch(API + path, {
    method,
    headers: h,
    body: body === undefined ? undefined : JSON.stringify(body),
  });

  if (res.status === 401 && retry && S.auth?.refresh_token) {
    const ok = await refreshSession();
    if (ok) return api(path, { ...opts, retry: false });
  }

  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }

  if (!res.ok) {
    const err = new Error(data?.error?.message || `Request failed (${res.status})`);
    err.code = data?.error?.code;
    err.details = data?.error?.details || {};
    err.status = res.status;
    throw err;
  }
  return data;
}

async function refreshSession() {
  try {
    const r = await fetch(`${API}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: S.auth.refresh_token }),
    });
    if (!r.ok) throw new Error("refresh failed");
    setSession(await r.json());
    return true;
  } catch {
    clearSession();
    return false;
  }
}

function setSession(payload) {
  S.auth = payload;
  localStorage.setItem("ms_auth", JSON.stringify(payload));
  paintChrome();
}

function clearSession() {
  S.auth = null;
  localStorage.removeItem("ms_auth");
  disconnectWS();
  // Signing out must stop the rider's GPS watch: it would otherwise keep posting
  // fixes (and 401s) with a token that is gone.
  if (S.watchId != null && navigator.geolocation) {
    navigator.geolocation.clearWatch(S.watchId);
  }
  S.watchId = null;
  S.lastFix = null;
  stopNavMode();
  paintChrome();
}

const me = () => S.auth?.user || null;
const role = () => me()?.role || "guest";

/* ---------- chrome ---------- */
function paintChrome() {
  const b = S.branches.find((x) => x.id === S.branchId) || S.branches[0] || null;
  if (b && S.branchId !== b.id) S.branchId = b.id;

  $("#branchSelect").innerHTML = S.branches
    .map((x) => `<option value="${x.id}" ${x.id === S.branchId ? "selected" : ""}>${esc(x.name)}</option>`)
    .join("");

  const links = [];
  if (role() === "rider") {
    // Riders work from the delivery console only — the customer menu is not theirs,
    // and their four sections live in the bottom tab bar instead of this row.
    links.length = 0;
  } else {
    links.push(["#/", "Menu", ""]);
    if (role() === "customer") links.push(["#/orders", "My orders", ""]);
    if (["branch_staff", "branch_manager", "owner"].includes(role())) links.push(["#/staff", "Kitchen board", ""]);
    if (role() === "owner") links.push(["#/admin", "Owner", ""]);
  }

  const current = location.hash || "#/";
  $("#nav").innerHTML = links
    .map(([href, label]) => `<a href="${href}" class="${current === href || (href !== "#/" && current.startsWith(href)) ? "active" : ""}">${label}</a>`)
    .join("");

  // --- account menu -------------------------------------------------------
  const btn = $("#authBtn");
  const accountMenu = $("#accountMenu");
  const who = me();
  if (who) {
    $("#accountAva").textContent = initials(who.full_name);
    $("#accountName").textContent = who.full_name.split(" ")[0];
    btn.dataset.menuToggle = "accountMenu";
    const links = [];
    if (role() === "customer") links.push(["#/orders", "My orders"], ["#/", "Menu"]);
    if (role() === "rider") {
      links.push(["#/rider", "Home"], ["#/courses", "Jobs"],
                 ["#/earnings", "Earnings"], ["#/profile", "Profile"]);
    }
    if (["branch_staff", "branch_manager", "owner"].includes(role())) links.push(["#/staff", "Kitchen board"]);
    if (role() === "owner") links.push(["#/admin", "Owner console"]);
    accountMenu.innerHTML = `
      <div class="who"><strong>${esc(who.full_name)}</strong>
        <small>${esc(title(role()))} · ${esc(who.email)}</small></div>
      <div class="sep"></div>
      ${links.map(([href, label]) => `<a href="${href}" role="menuitem">${label}</a>`).join("")}
      <div class="sep"></div>
      <button role="menuitem" data-account="details">Account details</button>
      <button role="menuitem" class="danger" data-account="signout">Sign out</button>`;
  } else {
    $("#accountAva").textContent = "?";
    $("#accountName").textContent = "Sign in";
    delete btn.dataset.menuToggle;
    accountMenu.hidden = true;
    accountMenu.innerHTML = "";
  }

  // --- branch menu --------------------------------------------------------
  // Riders are pinned to their branch by the owner; branch staff are pinned by
  // their account. Only customers, guests and the owner actually switch branches.
  const pinned = role() === "rider" || ["branch_staff", "branch_manager"].includes(role());
  $("#branchBtn").hidden = pinned;
  $("#branchSelect").hidden = pinned;
  $("#branchLabel").textContent = b ? b.name : "Branch";
  const branchMenu = $("#branchMenu");
  branchMenu.innerHTML = S.branches
    .map(
      (x) => `<button role="menuitem" data-branch="${x.id}">
        <span>${esc(x.name)}</span>${x.id === S.branchId ? '<span class="tick">✓</span>' : ""}
      </button>`
    )
    .join("");

  const searchBtn = $("#searchBtn");
  if (searchBtn) searchBtn.hidden = !["owner", "branch_manager", "branch_staff"].includes(role());
  const canOrder = role() === "customer" || role() === "guest";
  $("#cartBtn").hidden = !(me() && role() === "customer");

  const banner = $("#branchBanner");
  if (b && !b.orderable) {
    banner.hidden = false;
    const why = b.effective_state === "closed"
      ? ` is outside its opening hours${b.next_open_at ? " and opens " + esc(timeOf(b.next_open_at)) : ""}`
      : ` is ${esc(title(b.effective_state))}${b.operating_reason ? " — " + esc(b.operating_reason) : ""}`;
    banner.innerHTML = `<strong>${esc(b.name)}</strong>${why}. New orders are paused; orders already accepted keep moving.`;
  } else {
    banner.hidden = true;
  }
  void canOrder;
  const bell = $("#bellBtn");
  if (bell) bell.hidden = !me();
  if (me()) loadNotifications(false);
}

/* ---------- menus + live activity ---------- */
function closeMenus() {
  document.querySelectorAll(".menu").forEach((m) => { m.hidden = true; });
}

function setLive(on) {
  const dot = document.getElementById("liveDot");
  if (dot) dot.classList.toggle("off", !on);
}

/* ---------- realtime ---------- */
function connectWS(rooms) {
  disconnectWS();
  if (!me()) return;
  S.wsRooms = rooms;
  const url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`;
  const ws = new WebSocket(url);
  S.ws = ws;

  ws.onopen = () => {
    S.wsRetry = 0;
    setLive(true);
    ws.send(JSON.stringify({ type: "auth", token: S.auth.access_token, rooms, last_seqs: S.lastSeqs }));
  };

  ws.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }
    if (msg.type === "ready") return;
    if (msg.type === "pong") return;
    if (msg.room && msg.seq) S.lastSeqs[msg.room] = msg.seq;
    if (msg.event === "notification") {
      // Bell first: an order that arrived while the tab was in the background
      // must show a count even if the view itself has nothing to redraw.
      S.notifAt = 0;
      loadNotifications(true);
    }
    if (typeof S.onWsMessage === "function") S.onWsMessage(msg);
  };

  ws.onclose = () => {
    S.ws = null;
    setLive(false);
    if (!S.auth) return;
    const delay = Math.min(15000, 800 * 2 ** S.wsRetry++);
    setTimeout(() => {
      if (S.auth && location.hash === location.hash) connectWS(S.wsRooms);
    }, delay);
  };
}

function disconnectWS() {
  if (S.ws) {
    S.ws.onclose = null;
    S.ws.close();
    S.ws = null;
  }
}

/* ---------- notifications ------------------------------------------------ */
const NOTIF_SEEN_KEY = "ms_notif_seen";

function notifSeenIds() {
  try {
    return new Set(JSON.parse(localStorage.getItem(NOTIF_SEEN_KEY) || "[]"));
  } catch {
    return new Set();
  }
}

function rememberSeenNotifs(ids) {
  const seen = notifSeenIds();
  ids.forEach((id) => seen.add(String(id)));
  localStorage.setItem(NOTIF_SEEN_KEY, JSON.stringify([...seen].slice(-300)));
}

/** The first load records where "now" starts for this person, so a fresh login
 *  is not greeted by a hundred old agent alerts. New arrivals count. */
function notifBaseline() {
  try {
    return Number(localStorage.getItem(`ms_notif_baseline_${me()?.id}`) || 0);
  } catch {
    return 0;
  }
}

function unreadNotifications() {
  const seen = notifSeenIds();
  const baseline = notifBaseline();
  return (S.notifications || []).filter(
    (n) => !n.read && n.id > baseline && !(n.broadcast && seen.has(String(n.id)))
  );
}

/** The sweeper re-alerts the same order every few minutes; one line per title
 *  is what a person reads, the database keeps every row. */
function dedupeNotifications(rows) {
  const seen = new Set();
  return rows.filter((n) => {
    const key = `${n.topic}|${n.title}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function paintNotifBadge() {
  const badge = $("#notifBadge");
  const btn = $("#bellBtn");
  if (!badge || !btn) return;
  const count = unreadNotifications().length;
  badge.hidden = count === 0;
  badge.textContent = count > 9 ? "9+" : String(count);
  btn.setAttribute(
    "aria-label",
    count ? `Notifications (${count} unread)` : "Notifications"
  );
  btn.classList.toggle("ring", count > 0);
}

function notifItemHtml(n) {
  const seen = notifSeenIds();
  const unread = !n.read && !(n.broadcast && seen.has(String(n.id)));
  const route = n.data && n.data.order_id ? `#/order/${n.data.order_id}` : "";
  return `<button class="notif-item ${unread ? "unread" : ""}" role="menuitem"
            data-notif-id="${n.id}" ${route ? `data-notif-route="${route}"` : ""}>
    <span class="notif-dot ${esc(n.topic || "general")}" aria-hidden="true"></span>
    <span class="notif-main">
      <strong>${esc(n.title)}</strong>
      <small>${esc(n.body || "")}</small>
      <small class="notif-time">${timeOf(n.created_at)}${n.broadcast ? " · branch" : ""}</small>
    </span>
  </button>`;
}

function paintNotifMenu() {
  const menu = $("#notifMenu");
  if (!menu) return;
  const rows = dedupeNotifications(S.notifications || []).slice(0, 8);
  menu.innerHTML = `
    <div class="notif-head">
      <strong>Notifications</strong>
      <button class="link-btn" data-notif-read>Mark all read</button>
    </div>
    ${rows.length ? rows.map(notifItemHtml).join("") : `<div class="notif-empty">Nothing yet — new orders, offers and updates land here.</div>`}
    <button class="notif-all" data-notif-all>View all notifications</button>`;
}

async function loadNotifications(force) {
  if (!me()) return;
  const now = Date.now();
  if (!force && S.notifAt && now - S.notifAt < 5000) {
    paintNotifBadge();
    return;
  }
  S.notifAt = now;
  try {
    S.notifications = await api("/notifications");
  } catch {
    return; // offline: keep the last list the page already had
  }
  const baselineKey = `ms_notif_baseline_${me().id}`;
  if (!localStorage.getItem(baselineKey) && S.notifications.length) {
    localStorage.setItem(baselineKey, String(S.notifications[0].id));
  }
  paintNotifBadge();
  const menu = $("#notifMenu");
  if (menu && !menu.hidden) paintNotifMenu();
}

function openNotificationsSheet() {
  const rows = dedupeNotifications(S.notifications || []);
  openSheet(`
    <div class="sheet-title"><h2>Notifications</h2>
      <button class="link-btn" id="sheetReadAll">Mark all read</button></div>
    <div class="notif-sheet">
      ${rows.length ? rows.map(notifItemHtml).join("") : `<div class="empty">Nothing yet.</div>`}
    </div>`);
  const sheet = $("#drawer");
  sheet.querySelectorAll("[data-notif-id]").forEach((btn) => {
    btn.addEventListener("click", () => handleNotifOpen(btn));
  });
  const readAll = $("#sheetReadAll");
  if (readAll) readAll.addEventListener("click", async () => {
    try {
      await api("/notifications/read-all", { method: "POST" });
      await loadNotifications(true);
      closeSheet();
      toast("All caught up");
    } catch (e) {
      toast(e.message, true);
    }
  });
}

function handleNotifOpen(btn) {
  const id = btn.dataset.notifId;
  const n = (S.notifications || []).find((x) => String(x.id) === String(id));
  if (n) {
    if (n.broadcast) rememberSeenNotifs([n.id]);
    else api(`/notifications/${n.id}/read`, { method: "POST" }).catch(() => {});
  }
  S.notifAt = 0;
  loadNotifications(true);
  closeMenus();
  closeSheet();
  const route = btn.dataset.notifRoute;
  if (route) location.hash = route;
}

function wireNotifications() {
  const menu = $("#notifMenu");
  if (!menu) return;
  const bell = $("#bellBtn");
  if (bell) {
    bell.addEventListener("click", () => {
      paintNotifMenu();
      loadNotifications(true);
    });
  }
  menu.addEventListener("click", (ev) => {
    if (ev.target.closest("[data-notif-read]")) {
      api("/notifications/read-all", { method: "POST" })
        .then(() => loadNotifications(true))
        .then(() => toast("All caught up"))
        .catch((e) => toast(e.message, true));
      return;
    }
    if (ev.target.closest("[data-notif-all]")) {
      closeMenus();
      openNotificationsSheet();
      return;
    }
    const item = ev.target.closest("[data-notif-id]");
    if (item) handleNotifOpen(item);
  });
}

/* ---------- offline ------------------------------------------------------- */
function paintOffline() {
  const bar = $("#offlineBar");
  if (bar) bar.hidden = navigator.onLine;
}

function wireOffline() {
  paintOffline();
  window.addEventListener("offline", paintOffline);
  window.addEventListener("online", () => {
    paintOffline();
    toast("Back online");
    S.notifAt = 0;
    loadNotifications(true);
    route();
  });
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
}

/* ---------- global search palette (owner, manager, staff) ---------------- */
const PALETTE_RECENT_KEY = "ms_search_recent";

function paletteRecents() {
  try {
    return JSON.parse(localStorage.getItem(PALETTE_RECENT_KEY) || "[]").slice(0, 6);
  } catch {
    return [];
  }
}

function rememberPaletteSearch(q) {
  const clean = (q || "").trim();
  if (clean.length < 2) return;
  const next = [clean, ...paletteRecents().filter((r) => r.toLowerCase() !== clean.toLowerCase())].slice(0, 6);
  localStorage.setItem(PALETTE_RECENT_KEY, JSON.stringify(next));
}

function mountPalette() {
  if ($("#palette")) return;
  document.body.insertAdjacentHTML(
    "beforeend",
    `<div class="palette-scrim" id="paletteScrim" hidden></div>
     <div class="palette" id="palette" role="dialog" aria-modal="true" aria-label="Search" hidden>
       <div class="palette-bar">
         <span class="mag" aria-hidden="true">${SEARCH_ICON}</span>
         <input id="paletteInput" type="search" autocomplete="off" role="combobox"
                aria-expanded="true" aria-controls="paletteResults" aria-autocomplete="list"
                placeholder="Search orders, dishes, riders, people…" />
         <kbd>Esc</kbd>
       </div>
       <div class="palette-body" id="paletteResults" role="listbox" aria-label="Search results"></div>
       <div class="palette-foot">
         <span>↑ ↓ move · ↵ open</span>
         <button class="btn ghost small" id="paletteScopeBtn" hidden></button>
       </div>
     </div>`
  );

  const input = $("#paletteInput");
  let index = -1;

  const resultsEl = () => $("#paletteResults");
  const items = () => [...resultsEl().querySelectorAll(".pal-item")];

  const setActive = (next) => {
    const list = items();
    if (!list.length) return;
    index = (next + list.length) % list.length;
    list.forEach((el, i) => {
      el.classList.toggle("active", i === index);
      el.setAttribute("aria-selected", i === index ? "true" : "false");
    });
    list[index].scrollIntoView({ block: "nearest" });
  };

  const go = (route) => {
    rememberPaletteSearch(input.value);
    closePalette();
    if (route) location.hash = route;
  };

  const paintRecents = () => {
    const recents = paletteRecents();
    resultsEl().innerHTML = recents.length
      ? `<div class="palette-group">
           <div class="palette-label">Recent searches</div>
           <div class="palette-recents">${recents
             .map((r) => `<button class="palette-recent" data-recent="${esc(r)}">${esc(r)}</button>`)
             .join("")}</div>
         </div>`
      : `<div class="palette-hint">Search order numbers, dishes, riders, customers and stock.</div>`;
    index = -1;
  };

  const paintResults = (data) => {
    const groups = (data.groups || []).filter((g) => g.items.length);
    if (!groups.length) {
      resultsEl().innerHTML = emptyState({
        title: "No matches",
        body: `Nothing in your access matches “${data.query}”. Try an order number or a dish name.`,
      });
      index = -1;
      return;
    }
    resultsEl().innerHTML = groups
      .map(
        (g) => `<div class="palette-group">
          <div class="palette-label">${esc(g.label)}</div>
          ${g.items
            .map(
              (it) => `<button class="pal-item" role="option" aria-selected="false" data-route="${esc(it.route)}">
                <span class="pal-main"><strong>${esc(it.title)}</strong>
                  <small>${esc(it.subtitle || "")}</small></span>
                <span class="pal-tag">${esc(title(it.tag || ""))}</span>
              </button>`
            )
            .join("")}
        </div>`
      )
      .join("");
    index = -1;
  };

  let controller = null;
  let timer = null;

  const runSearch = async (q) => {
    const query = q.trim();
    if (query.length < 2) {
      paintRecents();
      return;
    }
    resultsEl().innerHTML = `<div class="palette-loading">${skeletonRows(2)}</div>`;
    if (controller) controller.abort();
    controller = new AbortController();
    const params = new URLSearchParams({ q: query });
    const allBranches = role() === "owner" && S.paletteAllBranches;
    if (!allBranches) {
      const scopeId = role() === "owner" ? S.branchId : me()?.branch_id;
      if (scopeId) params.set("branch_id", String(scopeId));
    }
    try {
      const res = await fetch(`${API}/search?${params.toString()}`, {
        headers: S.auth?.access_token ? { Authorization: `Bearer ${S.auth.access_token}` } : {},
        signal: controller.signal,
      });
      const body = await res.json().catch(() => null);
      if (!res.ok) throw new Error(body?.error?.message || "Search failed");
      paintResults(body);
    } catch (e) {
      if (e.name === "AbortError") return;
      resultsEl().innerHTML = errorState(e.message);
    }
  };

  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => runSearch(input.value), 180);
  });

  input.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowDown") { ev.preventDefault(); setActive(index + 1); }
    else if (ev.key === "ArrowUp") { ev.preventDefault(); setActive(index - 1); }
    else if (ev.key === "Enter") {
      const list = items();
      if (index >= 0 && list[index]) { ev.preventDefault(); go(list[index].dataset.route); }
      else if (input.value.trim().length >= 2) { rememberPaletteSearch(input.value); }
    } else if (ev.key === "Escape") {
      ev.preventDefault();
      closePalette();
    }
  });

  resultsEl().addEventListener("click", (ev) => {
    const recent = ev.target.closest("[data-recent]");
    if (recent) {
      input.value = recent.dataset.recent;
      input.focus();
      runSearch(input.value);
      return;
    }
    const item = ev.target.closest(".pal-item");
    if (item) go(item.dataset.route);
  });

  $("#paletteScrim").addEventListener("click", closePalette);
  $("#paletteScopeBtn").addEventListener("click", () => {
    S.paletteAllBranches = !S.paletteAllBranches;
    paintPaletteScope();
    if (input.value.trim().length >= 2) runSearch(input.value);
  });

  // keep Tab inside the dialog, and give focus back to whoever opened it
  panelTabGuard();
  S.paletteRun = runSearch;
}

function panelTabGuard() {
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Tab") return;
    const panel = $("#palette");
    if (!panel || panel.hidden) return;
    const focusables = [...panel.querySelectorAll("button:not([disabled]), input")].filter(
      (el) => el.offsetParent !== null
    );
    if (!focusables.length) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (ev.shiftKey && document.activeElement === first) {
      ev.preventDefault();
      last.focus();
    } else if (!ev.shiftKey && document.activeElement === last) {
      ev.preventDefault();
      first.focus();
    }
  });
}

function paintPaletteScope() {
  const btn = $("#paletteScopeBtn");
  if (!btn) return;
  if (role() !== "owner") {
    const branch = S.branches.find((b) => b.id === me()?.branch_id);
    btn.hidden = false;
    btn.disabled = true;
    btn.textContent = branch ? branch.name : "Your branch";
    return;
  }
  btn.hidden = false;
  btn.disabled = false;
  const current = S.branches.find((b) => b.id === S.branchId);
  btn.textContent = S.paletteAllBranches ? "All branches" : current ? current.name : "This branch";
  btn.title = "Toggle between every branch and the selected one";
}

function openPalette() {
  mountPalette();
  const scrim = $("#paletteScrim");
  const panel = $("#palette");
  if (!panel || !scrim) return;
  S.paletteAllBranches = S.paletteAllBranches ?? role() === "owner";
  S.paletteOpener = document.activeElement;
  scrim.hidden = false;
  panel.hidden = false;
  document.body.classList.add("palette-open");
  paintPaletteScope();
  const input = $("#paletteInput");
  input.value = "";
  input.focus();
  if (S.paletteRun) S.paletteRun("");
}

function closePalette() {
  const scrim = $("#paletteScrim");
  const panel = $("#palette");
  const wasOpen = !!(panel && !panel.hidden);
  if (scrim) scrim.hidden = true;
  if (panel) panel.hidden = true;
  document.body.classList.remove("palette-open");
  if (wasOpen) {
    if (S.paletteOpener && S.paletteOpener.isConnected) S.paletteOpener.focus();
    S.paletteOpener = null;
  }
}

/* ---------- boot ---------- */
async function boot() {
  paintBootCache();
  try {
    S.branches = await api("/branches");
  } catch {
    view().innerHTML = `<div class="empty">Cannot reach the API. Is the server running?</div>`;
    return;
  }
  if (!S.branchId) S.branchId = S.branches[0]?.id ?? null;
  try { sessionStorage.setItem("ms_branches", JSON.stringify(S.branches)); } catch { /* private mode */ }
  dismissSplash();

  $("#branchSelect").addEventListener("change", (e) => {
    S.branchId = Number(e.target.value);
    localStorage.setItem("ms_branch", String(S.branchId));
    if (me() && role() === "customer") loadCart().catch(() => {});
    paintChrome();
    route();
  });

  $("#authBtn").addEventListener("click", (ev) => {
    if (!me()) { ev.stopPropagation(); location.hash = "#/login"; }
  });

  // One delegated handler for every dropdown: open one, close the rest.
  document.addEventListener("click", (ev) => {
    const toggle = ev.target.closest("[data-menu-toggle]");
    if (toggle) {
      const menu = document.getElementById(toggle.dataset.menuToggle);
      const willOpen = menu ? menu.hidden : false;
      closeMenus();
      if (menu) {
        menu.hidden = !willOpen;
        if (willOpen) {
          // keep the panel inside the viewport on narrow screens
          menu.style.left = "";
          menu.style.right = "";
          const box = menu.getBoundingClientRect();
          if (box.left < 8) { menu.style.right = "auto"; menu.style.left = "0"; }
          if (box.right > window.innerWidth - 8) { menu.style.left = "auto"; menu.style.right = "0"; }
        }
      }
      return;
    }
    if (ev.target.closest(".menu")) {
      if (ev.target.closest("a, button")) closeMenus();
      return;
    }
    closeMenus();
  });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeMenus(); });
  document.addEventListener("click", (ev) => {
    const pick = ev.target.closest("[data-branch]");
    if (pick) {
      const sel = $("#branchSelect");
      sel.value = pick.dataset.branch;
      sel.dispatchEvent(new Event("change"));
      return;
    }
    const act = ev.target.closest("[data-account]");
    if (act) {
      if (act.dataset.account === "details") openAccountSheet();
      if (act.dataset.account === "signout") {
        clearSession();
        location.hash = "#/login";
      }
    }
  });

  $("#cartBtn").addEventListener("click", () => openCartSheet());
  wireNotifications();
  wireOffline();

  // search: header button + Ctrl/Cmd K, only for the roles the API allows
  const searchBtn = $("#searchBtn");
  if (searchBtn) {
    searchBtn.hidden = !["owner", "branch_manager", "branch_staff"].includes(role());
    searchBtn.addEventListener("click", openPalette);
  }
  document.addEventListener("keydown", (ev) => {
    if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
      if (!["owner", "branch_manager", "branch_staff"].includes(role())) return;
      ev.preventDefault();
      const panel = $("#palette");
      if (panel && !panel.hidden) closePalette();
      else openPalette();
    }
  });

  // dropdowns: let the pointer travel from the trigger into the panel
  // without the menu snapping shut mid-journey
  let menuCloseTimer = null;
  document.querySelectorAll(".menu-wrap").forEach((wrap) => {
    wrap.addEventListener("pointerenter", () => clearTimeout(menuCloseTimer));
    wrap.addEventListener("pointerleave", () => {
      if (!matchMedia("(hover: hover)").matches) return;
      clearTimeout(menuCloseTimer);
      menuCloseTimer = setTimeout(closeMenus, 220);
    });
  });
  initTheme();
  pickNearestBranch();
  syncHeaderHeight();

  // call through the binding, not the function value captured at boot: the
  // router is wrapped with progress + page-entrance handling after this line.
  window.addEventListener("hashchange", () => route());
  paintChrome();
  route();
}

/* ---------- location ---------- */
/** Preselect the closest branch when the browser will share a location.
 *  Never blocks the page: the choice stays manual and is remembered. */
function pickNearestBranch(force = false) {
  if (!navigator.geolocation) return;
  if (S.manualBranchSelection && !force) return;

  navigator.geolocation.getCurrentPosition(
    async (pos) => {
      try {
        const lat = pos.coords.latitude;
        const lon = pos.coords.longitude;
        S.userLat = lat;
        S.userLon = lon;

        const near = await api(`/nearest-branch?lat=${lat}&lon=${lon}`);
        if (!near) return;

        if (near.branch_id !== S.branchId) {
          S.branchId = near.branch_id;
          localStorage.setItem("ms_branch", String(near.branch_id));
          paintChrome();
          if (location.hash === "" || location.hash === "#/" || location.hash.startsWith("#/menu")) {
            renderMenu();
          }
          toast(`Auto-located nearest kitchen: ${near.name} (${km(near.distance_m)})`);
        }

        try {
          const geoRes = await fetch(`https://nominatim.openstreetmap.org/reverse?format=json&lat=${lat}&lon=${lon}&zoom=18&addressdetails=1`, {
            headers: { "User-Agent": "MezaAndSaltApp/1.0" }
          });
          if (geoRes.ok) {
            const geoData = await geoRes.json();
            if (geoData && geoData.display_name) {
              const shortAddr = geoData.display_name.split(",").slice(0, 3).join(",").trim();
              S.userAddress = shortAddr;
            }
          }
        } catch (e) {}
      } catch (e) {
        /* geocoding is a convenience */
      }
    },
    () => {},
    { timeout: 8000, maximumAge: 60000, enableHighAccuracy: true }
  );
}

/* ---------- live bits ---------- */
function startCountdowns() {
  document.querySelectorAll("[data-eta]").forEach((el) => {
    const target = new Date(el.dataset.eta).getTime();
    const tick = () => {
      const left = Math.round((target - Date.now()) / 1000);
      if (Number.isNaN(target)) return;
      if (left <= 0) {
        el.textContent = el.dataset.late || "any moment now";
        el.classList.add("warned");
        return;
      }
      const m = Math.floor(left / 60);
      const sec = left % 60;
      el.textContent = m > 0 ? `~${m} min` : `~${sec}s`;
    };
    tick();
    const id = setInterval(tick, 15000);
    S.timers.push(id);
  });
}

let audioCtx = null;
function chime() {
  try {
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    const o = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    o.type = "sine";
    o.frequency.value = 880;
    g.gain.value = 0.06;
    o.connect(g).connect(audioCtx.destination);
    o.start();
    o.stop(audioCtx.currentTime + 0.18);
  } catch {
    /* browsers need a user gesture first — silent fallback */
  }
}

/* ---------- router ---------- */
function route() {
  stopTimers();
  S.onWsMessage = null;
  const hash = location.hash.replace(/^#\/?/, "");
  const [head, arg] = hash.split("/");
  stopNavMode();
  stopOfferOverlay();
  // Riders cannot browse the customer menu or the business consoles.
  if (me() && role() === "rider" && ["", "orders", "order", "staff", "admin"].includes(head)) {
    location.hash = "#/rider";
    return;
  }
  paintChrome();

  if (!me()) { if (role() === "guest") connectWS([]) ; }

  switch (head) {
    case "":
      return renderMenu();
    case "login":
      return renderLogin();
    case "orders":
      return renderMyOrders();
    case "order":
      return renderOrder(Number(arg));
    case "staff":
      return renderStaff();
    case "rider":
      return renderRider();
    case "courses":
      return renderCourses();
    case "profile":
      return renderProfile();
    case "earnings":
      return renderEarnings();
    case "admin":
      return renderAdmin();
    default:
      view().innerHTML = `<div class="empty">Page not found. <a href="#/">Back to the menu</a></div>`;
  }
}

function stopTimers() {
  S.timers.forEach(clearInterval);
  S.timers = [];
  if (S.ws && S.wsRooms.length) disconnectWS();
}

/** 540 -> "9 am", 1320 -> "10 pm" — opening hours are stored as minutes. */
function clockOf(minute) {
  if (minute == null) return "";
  const h = Math.floor(minute / 60) % 24;
  const m = minute % 60;
  const ap = h >= 12 ? "pm" : "am";
  const h12 = h % 12 === 0 ? 12 : h % 12;
  return `${h12}${m ? ":" + String(m).padStart(2, "0") : ""} ${ap}`;
}

/** What a customer should know before filling a cart: fee, minimum, prep, hours. */
function branchStripHtml(branch) {
  if (!branch) return "";
  const chips = [];
  if (branch.delivery_fee_from_ugx != null) {
    chips.push(`<span class="chip">Delivery from ${ugx(branch.delivery_fee_from_ugx)}</span>`);
  }
  if (branch.min_order_ugx) chips.push(`<span class="chip">Min order ${ugx(branch.min_order_ugx)}</span>`);
  if (branch.prep_minutes) chips.push(`<span class="chip">Kitchen ~${branch.prep_minutes} min</span>`);

  if (branch.has_hours) {
    if (branch.orderable) {
      chips.push(`<span class="chip open-now">Open now${
        branch.hours_today ? " · until " + clockOf(branch.hours_today.closes_minute) : ""
      }</span>`);
    } else if (branch.next_open_at) {
      chips.push(`<span class="chip closed-now">Closed · opens ${timeOf(branch.next_open_at)}</span>`);
    } else {
      chips.push(`<span class="chip closed-now">Closed</span>`);
    }
  } else {
    chips.push(`<span class="chip ${branch.orderable ? "open-now" : "closed-now"}">${title(branch.effective_state)}</span>`);
  }
  return `<div class="branch-strip" style="margin-top:12px">${chips.join("")}</div>`;
}

/** One-line opening-hours summary for the owner's branch rows. */
function hoursSummary(branch) {
  if (!branch.has_hours) return "no opening hours set";
  if (branch.orderable && branch.hours_today) {
    return `today ${clockOf(branch.hours_today.opens_minute)}–${clockOf(branch.hours_today.closes_minute)}`;
  }
  if (branch.next_open_at) return `closed · opens ${timeOf(branch.next_open_at)}`;
  return "closed";
}

/** Owner/manager: the weekly schedule that opens and closes the kitchen by itself. */
async function openHoursSheet(branchId) {
  const branch = S.branches.find((b) => b.id === Number(branchId));
  if (!branch) return;
  let data;
  try {
    data = await api(`/branches/${branch.id}/hours`);
  } catch (e) {
    toast(e.message, true);
    return;
  }
  // a branch with no schedule yet should open at sensible default hours, never
  // present a wall of "Closed" that one accidental Save would then apply
  const days = (data.days || []).map((d) =>
    data.has_hours ? d : { ...d, opens: d.opens || "09:00", closes: d.closes || "22:00", is_closed: false }
  );
  openSheet(`
    <h2>Opening hours</h2>
    <p class="hint">${esc(branch.name)} · ${esc(data.timezone)}. Outside these windows the
      storefront shows closed and new orders are refused — nobody has to press Open.</p>
    <form id="hoursForm" style="margin-top:12px">
      <div class="hours-grid">
        ${days
          .map(
            (d) => `<div class="hour-row" data-day="${d.weekday}">
              <strong>${d.label}</strong>
              <input type="time" name="opens-${d.weekday}" value="${d.opens || "09:00"}" ${
                d.is_closed ? "disabled" : ""
              } />
              <span class="hint">to</span>
              <input type="time" name="closes-${d.weekday}" value="${
                d.closes && d.closes !== "24:00" ? d.closes : "22:00"
              }" ${d.is_closed ? "disabled" : ""} />
              <label class="check"><input type="checkbox" name="closed-${d.weekday}" ${
                d.is_closed ? "checked" : ""
              } /> Closed</label>
            </div>`
          )
          .join("")}
      </div>
      <button class="btn ember wide" type="submit" style="margin-top:14px">Save hours</button>
      <button class="btn ghost wide" type="button" id="hoursClear" style="margin-top:8px">
        Clear schedule (back to manual Open / Pause)
      </button>
    </form>`);

  const form = $("#hoursForm");
  form.addEventListener("change", (ev) => {
    const box = ev.target.closest("input[type=checkbox]");
    if (!box) return;
    const row = box.closest(".hour-row");
    row.querySelectorAll("input[type=time]").forEach((i) => {
      i.disabled = box.checked;
    });
  });

  const save = async (schedule) => {
    try {
      await api(`/branches/${branch.id}/hours`, { method: "PUT", body: { schedule } });
      closeSheet();
      toast("Opening hours saved");
      S.branches = await api("/branches");
      paintChrome();
      renderAdmin();
    } catch (e) {
      toast(e.message, true);
    }
  };

  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const schedule = days.map((d) => ({
      weekday: d.weekday,
      opens: form.querySelector(`[name="opens-${d.weekday}"]`).value || "09:00",
      closes: form.querySelector(`[name="closes-${d.weekday}"]`).value || "22:00",
      is_closed: form.querySelector(`[name="closed-${d.weekday}"]`).checked,
    }));
    save(schedule);
  });

  $("#hoursClear").addEventListener("click", () => save([]));
}
window.openHoursSheet = openHoursSheet;

/* ---------- menu ---------- */
/** Single delegated handler for every Add button on the storefront.
 *  Attached once to <main>, so carousel slides and menu cards both work and
 *  repeated renders can never stack duplicate listeners. */
function mountMenuDelegate() {
  if (S.menuDelegate) return;
  S.menuDelegate = true;
  view().addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-add]");
    if (!btn) return;
    const pid = Number(btn.dataset.add);
    const product = (S.menuProducts || []).find((p) => p.id === pid);
    if (!product) return;
    const groups = product.option_groups || [];
    if (groups.length) openOptionsSheet(product);
    else addToCart(product, []);
  });
}

/** One dish card — the first paint and every search re-render use it. */
function productCard(p) {
  return `<article class="menu-item ${p.available ? "" : "sold-out"}">
    <div class="thumb ${p.image_url ? "" : "no-photo"}">${
      p.image_url
        ? `<img alt="${esc(p.name)}" src="${esc(p.image_url)}" loading="lazy" decoding="async" onload="this.classList.add('loaded')" onerror="this.classList.add('loaded')" style="width:100%;height:100%;object-fit:cover">`
        : DISH_ICON
    }</div>
    <div class="name">${esc(p.name)}</div>
    <div class="desc">${esc(p.description || "")}</div>
    ${p.rating_count ? `<div class="rating-line" title="${p.rating_count} customer ratings">${ratingStars(p.rating_avg)} <small>${Number(p.rating_avg).toFixed(1)} (${p.rating_count})</small></div>` : ""}
    <div class="row">
      ${
        p.discount_percent
          ? `<span class="price sale">${ugx(p.price_ugx)}</span><s class="was">${ugx(p.list_price_ugx)}</s><span class="tag sale">-${p.discount_percent}%</span>`
          : `<span class="price">${ugx(p.price_ugx)}</span>`
      }
      ${
        p.available
          ? `<button class="btn small ember" data-add="${p.id}">Add</button>`
          : `<span class="tag closed">Sold out${p.available_until ? " · back " + timeOf(p.available_until) : ""}</span>`
      }
    </div>
  </article>`;
}

async function renderMenu() {
  const branch = S.branches.find((b) => b.id === S.branchId);
  if (S.menuObserver) { S.menuObserver.disconnect(); S.menuObserver = null; }

  view().innerHTML = `
    <section class="store-hero">
      <div>
        <p class="eyebrow">${branch ? esc(branch.name) : "Kisimenti · Kyanja · Kansanga"}</p>
        <h1>Fire-grilled chicken,<br><em>straight to your door.</em></h1>
        <p class="lede">Three kitchens across Kampala. Order for delivery or collect it hot —
          we fire the grill when your order lands, not before.</p>
        <div class="hero-cta">
          <button class="btn ember" type="button" onclick="scrollToMenu()">Browse the menu</button>
          <a class="btn ghost" href="#/orders">Track an order</a>
        </div>
        ${branchStripHtml(branch)}
      </div>
      <aside class="hero-aside">
        <h2>How it works</h2>
        <ul>
          <li>Pick your branch — every kitchen has its own menu and stock</li>
          <li>Pay with MTN MoMo, Airtel Money or cash on delivery</li>
          <li>Track the order live; the rider needs your handover code</li>
        </ul>
      </aside>
    </section>
    <section class="slider" id="heroSlider" hidden></section>

    <div class="shop-tools">
      <div class="shop-search">
        <span class="mag">${SEARCH_ICON}</span>
        <input id="menuSearch" type="search" placeholder="Search the menu — shawarma, pizza, juice…"
               autocomplete="off" aria-label="Search the menu" />
        <button class="clear-q" id="menuSearchClear" hidden aria-label="Clear search">✕</button>
        <div class="menu-suggest" id="menuSuggest" role="listbox" aria-label="Dish suggestions" hidden></div>
      </div>
      <div class="chipbar" id="catChips" role="tablist" aria-label="Menu categories"></div>
    </div>

    <div id="menuBody">${skeletonCards(6)}</div>`;

  let data;
  try {
    data = await api(`/branches/${S.branchId}/menu`);
  } catch (e) {
    $("#menuBody").innerHTML = errorState(e.message, `<p style="margin-top:10px"><a href="#/">Reload the menu</a></p>`);
    return;
  }

  mountHeroSlider();
  const cats = (data.categories || []).filter((c) => (c.products || []).length);
  if (!cats.length) {
    $("#menuBody").innerHTML = emptyState({
      title: "This kitchen has no menu yet",
      body: "Try another branch — each kitchen publishes its own dishes.",
    });
    return;
  }

  $("#catChips").innerHTML = cats
    .map(
      (c) => `<button class="chipbar-btn" data-cat="${c.id}" role="tab" aria-selected="false">
        ${esc(c.name)}<span class="count">${c.products.length}</span></button>`
    )
    .join("");

  $("#menuBody").innerHTML = cats
    .map(
      (c) => `<section class="menu-section" id="cat-${c.id}" data-cat-section="${c.id}">
        <div class="cat-head">
          <h2>${esc(c.name)}</h2>
          <span class="hint">${plural(c.products.length, "dish", "dishes")}</span>
        </div>
        <div class="grid cols-3">${c.products.map(productCard).join("")}</div>
      </section>`
    )
    .join("");

  // --- search + category navigation ---------------------------------------
  const searchInput = $("#menuSearch");
  const clearBtn = $("#menuSearchClear");
  const chips = $("#catChips");

  const applyFilter = () => {
    const q = (searchInput.value || "").trim().toLowerCase();
    let hits = 0;
    cats.forEach((c) => {
      const section = $(`#cat-${c.id}`);
      // the category name is part of the search: "pizza" should find the pizzas
      const matches = c.products.filter((p) =>
        !q || `${c.name} ${p.name} ${p.description || ""}`.toLowerCase().includes(q)
      );
      section.hidden = matches.length === 0;
      // only rebuild a grid when its match set actually changed: typing re-renders
      // nothing on categories the query does not touch
      const grid = section.querySelector(".grid");
      const key = matches.map((p) => p.id).join(",");
      if (grid.dataset.key !== key) {
        grid.innerHTML = matches.map(productCard).join("");
        grid.dataset.key = key;
        grid.classList.remove("filter-pop");
        void grid.offsetWidth;
        grid.classList.add("filter-pop");
      }
      const chip = chips.querySelector(`[data-cat="${c.id}"]`);
      if (chip) chip.hidden = matches.length === 0;
      hits += matches.length;
    });
    clearBtn.hidden = !q;
    let none = $("#menuNoResults");
    if (!hits) {
      if (!none) {
        none = document.createElement("div");
        none.id = "menuNoResults";
        none.innerHTML = emptyState({
          title: "No dish matches that",
          body: `Nothing on this menu matches “${searchInput.value.trim()}”. Try a shorter word.`,
        });
        $("#menuBody").appendChild(none);
      }
    } else if (none) {
      none.remove();
    }
  };

  // --- suggestions: jump straight to a dish, or repeat a recent search ------
  const suggest = $("#menuSuggest");
  const allDishes = cats.flatMap((c) => c.products.map((p) => ({ ...p, catName: c.name })));
  const MENU_RECENT_KEY = "ms_search_recent_menu";

  const menuRecents = () => {
    try {
      return JSON.parse(localStorage.getItem(MENU_RECENT_KEY) || "[]").slice(0, 5);
    } catch {
      return [];
    }
  };
  const rememberMenuSearch = (q) => {
    const clean = (q || "").trim();
    if (clean.length < 2) return;
    const next = [clean, ...menuRecents().filter((r) => r.toLowerCase() !== clean.toLowerCase())].slice(0, 5);
    localStorage.setItem(MENU_RECENT_KEY, JSON.stringify(next));
  };

  const renderSuggest = () => {
    const q = searchInput.value.trim().toLowerCase();
    if (!q) {
      const recents = menuRecents();
      if (!recents.length) {
        suggest.hidden = true;
        return;
      }
      suggest.innerHTML = `<div class="suggest-head">Recent searches</div>
        <div class="suggest-recents">${recents
          .map((r) => `<button class="suggest-recent" data-recent="${esc(r)}">${esc(r)}</button>`)
          .join("")}</div>`;
      suggest.hidden = false;
      return;
    }
    const hits = allDishes
      .filter((p) => `${p.name} ${p.description || ""} ${p.catName}`.toLowerCase().includes(q))
      .slice(0, 6);
    if (!hits.length) {
      suggest.hidden = true;
      return;
    }
    suggest.innerHTML = `<div class="suggest-head">Suggestions</div>${hits
      .map(
        (p) => `<button class="suggest-item" role="option" aria-selected="false" data-suggest="${p.id}">
          <span class="s-thumb">${
            p.image_url ? `<img alt="" src="${esc(p.image_url)}" loading="lazy">` : DISH_ICON
          }</span>
          <span class="s-main"><strong>${esc(p.name)}</strong>
            <small>${esc(p.catName)} · ${ugx(p.price_ugx)}</small></span>
          <span class="s-avail ${p.available ? "open" : "closed"}">${p.available ? "Available" : "Sold out"}</span>
        </button>`
      )
      .join("")}`;
    suggest.hidden = false;
  };

  const jumpToDish = (id) => {
    const dish = allDishes.find((p) => p.id === Number(id));
    if (!dish) return;
    searchInput.value = dish.name;
    applyFilter();
    rememberMenuSearch(dish.name);
    suggest.hidden = true;
    const card = document.querySelector(`.menu-section [data-add="${dish.id}"]`)?.closest(".menu-item");
    if (card) {
      card.scrollIntoView({ behavior: "smooth", block: "center" });
      card.classList.add("flash");
      setTimeout(() => card.classList.remove("flash"), 1700);
    }
  };

  let searchTimer = null;
  searchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      applyFilter();
      renderSuggest();
    }, 130);
  });
  searchInput.addEventListener("focus", renderSuggest);
  searchInput.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowDown") {
      const first = suggest.querySelector(".suggest-item");
      if (first) { ev.preventDefault(); first.focus(); }
    } else if (ev.key === "Enter") {
      const first = suggest.querySelector(".suggest-item");
      if (!suggest.hidden && first) { ev.preventDefault(); jumpToDish(first.dataset.suggest); }
      else rememberMenuSearch(searchInput.value);
    } else if (ev.key === "Escape") {
      suggest.hidden = true;
    }
  });

  suggest.addEventListener("keydown", (ev) => {
    const current = ev.target.closest(".suggest-item");
    if (!current) return;
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      (current.nextElementSibling || suggest.querySelector(".suggest-item"))?.focus();
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      (current.previousElementSibling || searchInput)?.focus();
    } else if (ev.key === "Escape") {
      // focus first: the focus handler repaints suggestions, then hide
      searchInput.focus();
      suggest.hidden = true;
    }
  });

  suggest.addEventListener("click", (ev) => {
    const item = ev.target.closest("[data-suggest]");
    if (item) { jumpToDish(item.dataset.suggest); return; }
    const recent = ev.target.closest("[data-recent]");
    if (recent) {
      searchInput.value = recent.dataset.recent;
      applyFilter();
      renderSuggest();
    }
  });

  document.addEventListener("click", (ev) => {
    if (!ev.target.closest(".shop-search")) suggest.hidden = true;
  });

  clearBtn.addEventListener("click", () => {
    searchInput.value = "";
    applyFilter();
    renderSuggest();
    searchInput.focus();
  });

  chips.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-cat]");
    if (!btn) return;
    const section = $(`#cat-${btn.dataset.cat}`);
    if (section) section.scrollIntoView({ behavior: "smooth", block: "start" });
    setActiveChip(btn.dataset.cat);
  });

  const setActiveChip = (id) => {
    chips.querySelectorAll("[data-cat]").forEach((b) => {
      const on = b.dataset.cat === String(id);
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
  };

  // highlight the category you are actually looking at
  if ("IntersectionObserver" in window) {
    S.menuObserver = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top)[0];
        if (visible) setActiveChip(visible.target.dataset.catSection);
      },
      { rootMargin: "-40% 0px -55% 0px", threshold: 0 }
    );
    cats.forEach((c) => {
      const section = $(`#cat-${c.id}`);
      if (section) S.menuObserver.observe(section);
    });
  }

  S.menuProducts = cats.flatMap((c) => c.products);
  mountMenuDelegate();
}

function openOptionsSheet(product) {
  const groups = product.option_groups || [];
  openSheet(`
    <h2>${esc(product.name)}</h2>
    <p class="hint">${esc(product.description || "")}</p>
    <form id="optForm">
      ${groups
        .map(
          (g) => `
        <div class="field" style="margin-top:16px">
          <label>${esc(g.name)}${g.required ? " · required" : ""}${g.max_select > 1 ? ` · up to ${g.max_select}` : ""}</label>
          ${g.options
            .map(
              (o) => `
            <label style="display:flex;gap:8px;align-items:center;padding:5px 0;font-size:13.5px">
              <input type="checkbox" style="width:auto" name="g${g.id}" value="${o.id}" data-delta="${o.price_delta_ugx}" />
              <span>${esc(o.name)}</span>
              <span style="margin-left:auto;color:#4a3f38">${o.price_delta_ugx ? "+" + ugx(o.price_delta_ugx) : "free"}</span>
            </label>`
            )
            .join("")}
        </div>`
        )
        .join("")}
      <button class="btn ember wide" type="submit" style="margin-top:16px">Add to cart · ${ugx(product.price_ugx)}</button>
    </form>`);

  $("#optForm").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const ids = [...ev.target.querySelectorAll("input:checked")].map((i) => Number(i.value));
    const missing = groups.filter((g) => g.required && !ev.target.querySelector(`input[name="g${g.id}"]:checked`));
    if (missing.length) return toast(`Choose ${missing[0].name}`, true);
    for (const g of groups) {
      const picked = ev.target.querySelectorAll(`input[name="g${g.id}"]:checked`).length;
      if (picked > g.max_select) return toast(`${g.name}: pick at most ${g.max_select}`, true);
    }
    addToCart(product, ids);
    closeSheet();
  });
}

/* ---------- storefront slider ---------- */
/** Owner-curated carousel. Auto-advances left→right, pauses on hover/touch, and
 * collapses to nothing (not an empty box) when the owner has no slides. */
async function mountHeroSlider() {
  const host = $("#heroSlider");
  if (!host) return;
  let slides = [];
  try {
    slides = await api(`/hero-slides?branch_id=${S.branchId}`);
  } catch { return; }
  if (!slides.length || !$("#heroSlider")) { if (host) host.hidden = true; return; }

  const bg = (sl) => {
    const img = sl.image_url || (sl.product && sl.product.image_url);
    if (!img) return "";
    return ` style="background-image:linear-gradient(120deg,rgba(0,0,0,.66),rgba(0,0,0,.22)),url('${esc(img)}')"`;
  };

  host.hidden = false;
  host.innerHTML = `
    <div class="slider-track" id="sliderTrack">
      ${slides
        .map(
          (sl) => `<article class="slide"${bg(sl)}>
            ${sl.badge ? `<span class="slide-badge">${esc(sl.badge)}</span>` : ""}
            <h3>${esc(sl.title)}</h3>
            ${sl.blurb ? `<p>${esc(sl.blurb)}</p>` : ""}
            <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
              ${sl.product ? `<span class="price">${ugx(sl.product.price_ugx)}</span>` : ""}
              ${
                sl.product && sl.product.is_active
                  ? `<button class="btn ember small slide-cta" data-add="${sl.product.id}">Add to cart</button>`
                  : `<a class="btn ghost small slide-cta" href="#/"
                        style="background:rgba(255,255,255,.16);border-color:rgba(255,255,255,.4);color:#fff">See the menu</a>`
              }
            </div>
          </article>`
        )
        .join("")}
    </div>
    <div class="slider-dots">
      ${slides.map((_, i) => `<button data-slide="${i}" class="${i === 0 ? "on" : ""}" aria-label="Slide ${i + 1}"></button>`).join("")}
    </div>`;

  const track = $("#sliderTrack");
  let index = 0;
  let timer = null;
  const go = (i) => {
    index = (i + slides.length) % slides.length;
    track.style.transform = `translateX(-${index * 100}%)`;
    host.querySelectorAll(".slider-dots button").forEach((b, n) =>
      b.classList.toggle("on", n === index)
    );
  };
  const stop = () => { if (timer) { clearInterval(timer); timer = null; } };
  const start = () => {
    stop();
    timer = setInterval(() => go(index + 1), 4500);
    S.timers.push(timer);
  };

  host.querySelectorAll("[data-slide]").forEach((b) =>
    b.addEventListener("click", () => { go(Number(b.dataset.slide)); start(); })
  );
  host.addEventListener("pointerenter", stop);
  host.addEventListener("pointerleave", start);
  host.addEventListener("touchstart", stop, { passive: true });
  host.addEventListener("touchend", start, { passive: true });
  if (slides.length > 1) start();
}

/* ---------- offer takeover (rider) ---------- */
function stopRinging() {
  if (S.ringTimer) { clearInterval(S.ringTimer); S.ringTimer = null; }
  if (S.offerTick) { clearInterval(S.offerTick); S.offerTick = null; }
}

/** Full-screen, impossible-to-miss offer. Rings, counts down, and offers exactly
 * two ways out: accept or decline. If it expires the server re-offers the order
 * to the next free rider — the order never stops looking. */
/* A short two-tone chime + vibration for a new offer. Browsers only allow audio
 * after a user gesture, so this is best-effort — the takeover is the guarantee. */
function riderChime() {
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    const now = ctx.currentTime;
    [880, 1180].forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      osc.connect(gain);
      gain.connect(ctx.destination);
      const t = now + i * 0.16;
      gain.gain.setValueAtTime(0.0001, t);
      gain.gain.exponentialRampToValueAtTime(0.22, t + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.22);
      osc.start(t);
      osc.stop(t + 0.24);
    });
    setTimeout(() => ctx.close().catch(() => {}), 700);
  } catch { /* audio is a nicety, never a requirement */ }
  if (navigator.vibrate) navigator.vibrate([120, 60, 120]);
}

const offerSecsLeft = (iso) => {
  const t = new Date(iso).getTime();
  return Number.isNaN(t) ? null : Math.max(0, Math.round((t - Date.now()) / 1000));
};

function liveOffers(offers) {
  return (offers || []).filter((o) => {
    const left = offerSecsLeft(o.expires_at);
    return left == null || left > 1;
  });
}

function mountOfferTakeover(offers) {
  if (!offers || !offers.length) { stopRinging(); S.takeoverActive = false; return; }
  const offer = offers[0];
  const offerId = String(offer.offer_id ?? offer.id ?? "");
  const existing = document.getElementById("offerTakeover");
  // The home screen refreshes on every dispatch event. If this same request is
  // already ringing, leave the card alone — re-creating it would restart its
  // entrance animation, so the card would never finish fading in.
  if (existing && existing.dataset.offerId === offerId) { S.takeoverActive = true; return; }
  stopRinging();
  S.takeoverActive = false;
  if (existing) existing.remove();
  const total = Math.max(offerSecsLeft(offer.expires_at) || 20, 1);
  const C = 276.46;

  S.takeoverActive = true;
  const wrap = document.createElement("div");
  wrap.className = "offer-takeover";
  wrap.id = "offerTakeover";
  wrap.dataset.offerId = offerId;
  wrap.setAttribute("role", "dialog");
  wrap.setAttribute("aria-modal", "true");
  wrap.innerHTML = `
    <div class="ot-card">
      <div class="ot-top">
        <span class="ot-live"><span class="pulse-dot"></span> New order${offers.length > 1 ? ` · 1 of ${offers.length}` : ""}</span>
        <button class="btn ghost small" id="otMute" title="Mute the ring">🔔 Ringing</button>
      </div>
      <div class="ot-ring">
        <svg viewBox="0 0 100 100">
          <circle class="track" cx="50" cy="50" r="44" fill="none" stroke-width="7"></circle>
          <circle class="bar" id="otBar" cx="50" cy="50" r="44" fill="none" stroke-width="7"
                  stroke-linecap="round" stroke-dasharray="${C}" stroke-dashoffset="0"></circle>
        </svg>
        <span id="otSecs">${total}</span>
      </div>
      <h2 class="ot-h2">${esc(offer.order_number)}</h2>
      <p class="ot-sub">${esc(offer.delivery_address || "Delivery")}</p>
      <div class="ot-figure">
        <div><small>You earn</small><strong>${ugx(offer.pay_ugx || riderPayFor(offer))}</strong></div>
        <div class="ot-km"><small>Trip</small><strong>${km(offer.distance_m) || "—"}</strong></div>
      </div>
      <p class="hint" style="margin:2px 0 0;text-align:center">Order total ${ugx(offer.total_ugx)}</p>
      <div class="ot-actions">
        <button class="btn ghost ot-pass" id="otPass">Decline</button>
        <button class="btn ok ot-accept" id="otAccept">Accept</button>
      </div>
      <p class="hint" style="margin:10px 0 0;text-align:center">
        No answer after ${total}s and it moves to the next free rider — the order never stops looking.
      </p>
    </div>`;
  document.body.appendChild(wrap);

  riderChime();
  S.ringTimer = setInterval(riderChime, 1700);

  const muteBtn = wrap.querySelector("#otMute");
  if (muteBtn) {
    muteBtn.textContent = S.offerMuted ? "🔕 Muted" : "🔔 Ringing";
    if (S.offerMuted) { clearInterval(S.ringTimer); S.ringTimer = null; }
    muteBtn.addEventListener("click", () => {
      S.offerMuted = !S.offerMuted;
      if (S.offerMuted) {
        if (S.ringTimer) { clearInterval(S.ringTimer); S.ringTimer = null; }
      } else {
        S.ringTimer = setInterval(riderChime, 1700);
      }
      muteBtn.textContent = S.offerMuted ? "🔕 Muted" : "🔔 Ringing";
    });
  }

  const finish = () => { stopRinging(); wrap.remove(); S.takeoverActive = false; };
  const bar = wrap.querySelector("#otBar");

  const tick = () => {
    const left = offerSecsLeft(offer.expires_at);
    if (left == null) return;
    const secs = Math.max(0, left);
    const secsEl = wrap.querySelector("#otSecs");
    if (secsEl) secsEl.textContent = String(secs);
    if (bar) bar.style.strokeDashoffset = String(C * (1 - Math.min(secs / total, 1)));
    if (secs <= 0) {
      finish();
      // One notice per order, however many rounds it takes.
      S.expiredNotices = S.expiredNotices || {};
      if (!S.expiredNotices[offer.order_id]) {
        S.expiredNotices[offer.order_id] = Date.now();
        toast("Offer expired — it is being offered to the next free rider", true);
      }
      setTimeout(() => renderRider(), 900);
    }
  };
  tick();
  S.offerTick = setInterval(tick, 250);

  const acceptBtn = wrap.querySelector("#otAccept");
  const passBtn = wrap.querySelector("#otPass");
  if (!acceptBtn || !passBtn) return;

  acceptBtn.addEventListener("click", async () => {
    finish();
    try {
      await api(`/rider/offers/${offer.offer_id}/accept`, { method: "POST" });
      toast("Job accepted — navigate to the store");
      renderRider();
    } catch (e) {
      toast(e.message, true);
      renderRider();
    }
  });

  passBtn.addEventListener("click", async () => {
    finish();
    try {
      await api(`/rider/offers/${offer.offer_id}/reject`, { method: "POST" });
      toast("Declined — it goes straight to the next free rider");
      renderRider();
    } catch (e) {
      toast(e.message, true);
      renderRider();
    }
  });
}

/* ---------- cart ---------- */
async function loadCart() {
  if (!me() || role() !== "customer" || !S.branchId) return;
  S.cart = await api(`/cart?branch_id=${S.branchId}`);
  updateCartBadge();
}

function updateCartBadge() {
  const count = (S.cart.items || []).reduce((n, i) => n + i.quantity, 0);
  $("#cartCount").textContent = count;
  $("#cartCount").hidden = count === 0;
}

async function addToCart(product, optionIds) {
  if (!me()) {
    toast("Sign in to start an order");
    location.hash = "#/login";
    return;
  }
  if (role() !== "customer") return toast("Only customer accounts can order", true);
  try {
    await api("/cart/items", {
      method: "POST",
      body: { branch_id: S.branchId, product_id: product.id, quantity: 1, option_ids: optionIds },
    });
    await loadCart();
    toast(`${product.name} added`);
  } catch (e) {
    toast(e.message, true);
  }
}

async function openCartSheet() {
  await loadCart().catch(() => {});
  const items = S.cart.items || [];
  if (!items.length) {
    openSheet(`<h2>Your cart</h2><div class="empty">Nothing here yet. <a href="#/" onclick="closeSheet()">Browse the menu</a></div>`);
    return;
  }
  const zones = await api(`/branches/${S.branchId}/zones`).catch(() => []);
  openSheet(`
    <h2>Your cart</h2>
    <div id="cartLines">
      ${items
        .map(
          (i) => `
        <div class="cart-line">
          <div style="flex:1">
            <div style="font-weight:600;font-size:14px">${esc(i.name)}</div>
            ${(i.selected_options || []).length ? `<div class="hint">${i.selected_options.map((o) => esc(o.name)).join(", ")}</div>` : ""}
            <div class="qty" style="margin-top:6px">
              <button data-qty="${i.id}" data-delta="-1">−</button>
              <span>${i.quantity}</span>
              <button data-qty="${i.id}" data-delta="1">+</button>
              <button data-remove="${i.id}" style="width:auto;padding:0 6px;font-size:11.5px;color:#c8452a;border:none;background:none">remove</button>
            </div>
          </div>
          <div style="font-size:13.5px;white-space:nowrap">${ugx(i.unit_price_ugx * i.quantity)}</div>
        </div>`
        )
        .join("")}
    </div>

    <div class="field" style="margin-top:18px">
      <label>Fulfilment</label>
      <select id="fulfil">
        <option value="delivery">Delivery</option>
        <option value="pickup">Pickup at branch</option>
      </select>
    </div>
    <div id="deliveryFields">
      <div class="field" id="savedAddrField" hidden>
        <label>Saved address</label>
        <select id="savedAddr"></select>
      </div>
      <div class="field">
        <label>Delivery zone</label>
        <select id="zone">${zones.map((z) => `<option value="${z.id}">${esc(z.name)} · ${ugx(z.fee_ugx)} (min ${ugx(z.min_order_ugx)})</option>`).join("")}</select>
      </div>
      <div class="field">
        <label>Delivery address</label>
        <input id="addr" placeholder="e.g. Plot 12, Kira Road, Kamwokya" />
      </div>
      <label class="check" id="saveAddrWrap" hidden>
        <input type="checkbox" id="saveAddr" /> Save this address for next time
      </label>
      <div class="field" id="saveAddrLabel" hidden>
        <label>Call it</label>
        <input id="addrLabel" placeholder="Home, Office, Mum's place…" />
      </div>
      <div class="field">
        <label>Drop the pin where we should deliver</label>
        <div class="map-wrap" style="margin-top:4px"><div id="pickMap" class="map thumb-map"></div></div>
        <p class="hint" id="pickHint">Tap the map to set the exact spot — riders find doors faster.</p>
      </div>
    </div>
    <div class="field">
      <label>Note for the kitchen (optional)</label>
      <input id="note" placeholder="Extra chilli, no onions…" />
    </div>
    <div class="field">
      <label>Promo code (optional)</label>
      <input id="promo" placeholder="e.g. WELCOME" />
    </div>
    <div class="field">
      <label>Payment</label>
      <select id="pay">
        <option value="mtn_momo">MTN MoMo</option>
        <option value="airtel_money">Airtel Money</option>
        <option value="cash">Cash on delivery</option>
      </select>
    </div>

    <div id="quoteBox" style="margin:14px 0"></div>
    <button class="btn ember wide" id="placeBtn">Place order</button>
    <p class="hint" style="margin-top:10px">Totals are computed by the server. Nothing is marked paid until the provider confirms it.</p>`);

  // --- delivery pin picker (real coordinates, sent with the order) -----------
  let pin = null;
  const branchForPin = S.branches.find((b) => b.id === S.branchId);
  await ensureLeaflet().catch(() => {});
  const pickMap = branchForPin ? makeMap("pickMap", [branchForPin.latitude, branchForPin.longitude], 13) : null;
  let pinMarker = null;
  if (pickMap) {
    pickMap.on("click", async (ev) => {
      pin = { lat: ev.latlng.lat, lon: ev.latlng.lng };
      if (pinMarker) pinMarker.remove();
      pinMarker = marker(pickMap, [pin.lat, pin.lon], "", "•", "Delivery point");
      $("#pickHint").textContent = `Pinned ${pin.lat.toFixed(5)}, ${pin.lon.toFixed(5)}`;
      // best-effort reverse geocode to prefill the address (never required)
      try {
        const r = await fetch(
          `https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat=${pin.lat}&lon=${pin.lon}`,
          { headers: { Accept: "application/json" }, signal: AbortSignal.timeout(6000) }
        );
        const j = await r.json();
        if (j && j.display_name && !$("#addr").value.trim()) {
          $("#addr").value = j.display_name.split(",").slice(0, 4).join(",");
        }
      } catch { /* offline: the typed address still stands */ }
    });
  }

  const promoProblemText = (code) =>
    ({
      promo_not_found: "That promo code doesn't exist",
      promo_inactive: "That promo code is no longer active",
      promo_other_branch: "That code is for a different branch",
      promo_not_started: "That promo has not started yet",
      promo_expired: "That promo code has expired",
      promo_min_not_met: "Your order is below this promo's minimum spend",
      promo_exhausted: "That promo code has been fully redeemed",
      promo_user_limit: "You have already used this promo code",
    })[code] || code;

  const refreshQuote = async () => {
    const box = $("#quoteBox");
    const delivery = $("#fulfil").value === "delivery";
    box.innerHTML = `<div class="hint">Calculating…</div>`;
    try {
      const q = await api("/cart/quote", {
        method: "POST",
        body: {
          branch_id: S.branchId,
          delivery_type: delivery ? "delivery" : "pickup",
          zone_id: delivery ? Number($("#zone")?.value || 0) || null : null,
          promo_code: $("#promo").value.trim() || null,
        },
      });
      box.innerHTML = `
        <div class="total-row"><span>Subtotal</span><span>${ugx(q.subtotal_ugx)}</span></div>
        ${q.delivery_fee_ugx ? `<div class="total-row"><span>Delivery</span><span>${ugx(q.delivery_fee_ugx)}</span></div>` : ""}
        ${q.discount_ugx ? `<div class="total-row discount"><span>Discount</span><span>−${ugx(q.discount_ugx)}</span></div>` : ""}
        <div class="total-row grand"><span>Total</span><span>${ugx(q.total_ugx)}</span></div>
        ${
          q.to_minimum_ugx
            ? `<div class="min-note">Add ${ugx(q.to_minimum_ugx)} more to reach this zone's ${ugx(q.min_order_ugx)} minimum</div>`
            : ""
        }
        <div class="hint" style="margin-top:6px">You earn ${q.loyalty_to_earn} loyalty points</div>
        ${
          q.promo_code
            ? `<div class="hint" style="color:var(--ok);margin-top:6px">Promo ${esc(q.promo_code)} applied${
                q.promo_kind === "free_delivery" ? " — delivery is free" : ""
              }</div>`
            : ""
        }
        ${
          (q.problems || []).length
            ? `<div class="hint" style="color:#a3341d;margin-top:6px">${q.problems
                .map((x) => esc(promoProblemText(x)))
                .join(" · ")}</div>`
            : ""
        }`;
      $("#placeBtn").disabled = !q.orderable;
    } catch (e) {
      box.innerHTML = `<div class="hint" style="color:#a3341d">${esc(e.message)}</div>`;
      $("#placeBtn").disabled = true;
    }
  };

  $("#fulfil").addEventListener("change", (e) => {
    $("#deliveryFields").hidden = e.target.value !== "delivery";
    refreshQuote();
  });
  ["#zone", "#promo"].forEach((sel) => $(sel).addEventListener("change", refreshQuote));
  $("#promo").addEventListener("blur", refreshQuote);

  // --- saved addresses: one pick fills the street, the zone and the pin ------
  const savedAddrs = role() === "customer" ? await api("/me/addresses").catch(() => []) : [];
  const addrSel = $("#savedAddr");
  const applyAddress = (addr) => {
    const saveWrap = $("#saveAddrWrap");
    const saveLabel = $("#saveAddrLabel");
    if (!addr) {
      $("#addr").value = "";
      if (saveWrap) saveWrap.hidden = false;
      if (saveLabel) saveLabel.hidden = false;
      refreshQuote();
      return;
    }
    $("#addr").value = addr.line_text;
    if (addr.zone_id) $("#zone").value = String(addr.zone_id);
    if (addr.latitude != null && addr.longitude != null && pickMap) {
      pin = { lat: addr.latitude, lon: addr.longitude };
      if (pinMarker) pinMarker.remove();
      pinMarker = marker(pickMap, [pin.lat, pin.lon], "", "•", "Delivery point");
      pickMap.setView([pin.lat, pin.lon], 14);
      $("#pickHint").textContent = `Saved pin · ${pin.lat.toFixed(5)}, ${pin.lon.toFixed(5)}`;
    }
    if (saveWrap) saveWrap.hidden = true;
    if (saveLabel) saveLabel.hidden = true;
    refreshQuote();
  };
  if (savedAddrs.length && addrSel) {
    $("#savedAddrField").hidden = false;
    addrSel.innerHTML =
      savedAddrs
        .map((a) => `<option value="${a.id}">${esc(a.label)} · ${esc(a.line_text)}</option>`)
        .join("") + `<option value="">New address…</option>`;
    addrSel.addEventListener("change", () =>
      applyAddress(savedAddrs.find((a) => a.id === Number(addrSel.value)) || null)
    );
    applyAddress(savedAddrs.find((a) => a.is_default) || savedAddrs[0]);
  } else {
    if ($("#saveAddrWrap")) $("#saveAddrWrap").hidden = false;
    if ($("#saveAddrLabel")) $("#saveAddrLabel").hidden = false;
  }

  view().querySelectorAll?.("#cartLines [data-qty]");
  $("#cartLines").addEventListener("click", async (ev) => {
    const q = ev.target.closest("[data-qty]");
    const rm = ev.target.closest("[data-remove]");
    try {
      if (q) {
        const line = items.find((i) => i.id === Number(q.dataset.qty));
        if (!line) return;
        const next = line.quantity + Number(q.dataset.delta);
        if (next <= 0) await api(`/cart/items/${line.id}`, { method: "DELETE" });
        else await api(`/cart/items/${line.id}`, { method: "PATCH", body: { quantity: next } });
        await loadCart();
        openCartSheet();
      } else if (rm) {
        await api(`/cart/items/${rm.dataset.remove}`, { method: "DELETE" });
        await loadCart();
        if (!(S.cart.items || []).length) closeSheet();
        else openCartSheet();
      }
    } catch (e) {
      toast(e.message, true);
    }
  });

  $("#placeBtn").addEventListener("click", async () => {
    const delivery = $("#fulfil").value === "delivery";
    if (delivery && !$("#addr").value.trim()) return toast("Add a delivery address", true);
    $("\#placeBtn").disabled = true;
    try {
      if (delivery && $("#saveAddr")?.checked && $("#addr").value.trim()) {
        await api("/me/addresses", {
          method: "POST",
          body: {
            label: ($("#addrLabel")?.value || "Home").trim() || "Home",
            line_text: $("#addr").value.trim(),
            latitude: pin ? pin.lat : null,
            longitude: pin ? pin.lon : null,
            zone_id: Number($("#zone")?.value || 0) || null,
          },
        }).catch(() => {});
      }
      const order = await api("/checkout", {
        method: "POST",
        headers: { "Idempotency-Key": crypto.randomUUID() },
        body: {
          branch_id: S.branchId,
          delivery_type: delivery ? "delivery" : "pickup",
          zone_id: delivery ? Number($("#zone")?.value || 0) || null : null,
          delivery_address: delivery ? $("#addr").value.trim() : null,
          delivery_lat: delivery && pin ? pin.lat : null,
          delivery_lon: delivery && pin ? pin.lon : null,
          customer_note: $("#note").value.trim() || null,
          promo_code: $("#promo").value.trim() || null,
          payment_method: $("#pay").value,
        },
      });
      S.cart = { items: [], subtotal_ugx: 0 };
      updateCartBadge();
      closeSheet();
      toast(`Order ${order.order_number} placed`);
      location.hash = `#/order/${order.id}`;
    } catch (e) {
      const problems = e.details?.problems?.join(" · ");
      toast(problems || e.message, true);
      $("#placeBtn").disabled = false;
    }
  });

  refreshQuote();
  loadCart().catch(() => {});
}

/* ---------- orders (customer) ---------- */
/* ---------- my orders (customer) ------------------------------------------ */
/** Orders in three tabs instead of one endless feed: Active, Delivered, Cancelled.
 *  Active orders show where the food is and whether a rider has taken it;
 *  history is grouped by day/week/month with a "show older" step. */
async function renderMyOrders() {
  const tab = ["active", "delivered", "cancelled"].includes(S.myOrdersTab) ? S.myOrdersTab : "active";
  view().innerHTML = `
    <div class="page-head">
      <div>
        <h1>My orders</h1>
        <p class="sub">Live status straight from the kitchen — nothing here is estimated.</p>
      </div>
      <div class="page-actions">
        <a class="btn ghost small" href="#/">Browse the menu</a>
      </div>
    </div>
    <div id="myOrdersBody">${skeletonRows(3)}</div>`;

  let rows;
  try {
    rows = await api("/orders");
  } catch (e) {
    $("#myOrdersBody").innerHTML = errorState(e.message, `<p style="margin-top:10px"><a class="btn ghost small" href="#/login">Sign in</a></p>`);
    return;
  }

  const draw = () => {
    // filter on every paint: live events replace `rows`, so the counts must follow
    rows.sort((a, b) => new Date(b.placed_at || 0) - new Date(a.placed_at || 0));
    const active = rows.filter((o) => !["delivered", "cancelled", "rejected"].includes(o.status));
    const delivered = rows.filter((o) => o.status === "delivered");
    const cancelled = rows.filter((o) => ["cancelled", "rejected"].includes(o.status));
    const work = S.myOrdersTab === "delivered" ? delivered : S.myOrdersTab === "cancelled" ? cancelled : active;
    $("#myOrdersBody").innerHTML = `
      ${segHtml(
        "myOrderTabs",
        [
          { key: "active", label: "Active", count: active.length },
          { key: "delivered", label: "Delivered", count: delivered.length },
          { key: "cancelled", label: "Cancelled", count: cancelled.length },
        ],
        S.myOrdersTab
      )}
      <div class="seg-panel panel-in" id="myOrderPanel">
        ${
          work.length
            ? S.myOrdersTab === "active"
              ? `<div class="order-cards">${work.map(activeOrderCard).join("")}</div>`
              : historyGroups(
                  work,
                  S.myOrdersTab === "delivered" ? "No delivered orders yet" : "Nothing was cancelled",
                  S.myOrdersTab === "delivered"
                    ? "Your first completed order will show up here with its total."
                    : "Cancelled and rejected orders are kept here for the record."
                )
            : emptyState({
                title: S.myOrdersTab === "active" ? "No active orders" : "Nothing here yet",
                body:
                  S.myOrdersTab === "active"
                    ? "Order something hot — it will appear here and update live as the kitchen works."
                    : "Older orders are grouped by day and month as they arrive.",
                action: `<p style="margin-top:12px"><a class="btn ember" href="#/">Browse the menu</a></p>`,
              })
        }
      </div>`;

    $("#myOrderTabs").addEventListener("click", (ev) => {
      const b = ev.target.closest("[data-tab]");
      if (!b || b.dataset.tab === S.myOrdersTab) return;
      S.myOrdersTab = b.dataset.tab;
      S.historyGroups = 2;
      draw();
    });

    $("#myOrderPanel").addEventListener("click", (ev) => {
      const more = ev.target.closest("[data-hist-more]");
      if (more) {
        S.historyGroups = (S.historyGroups || 2) + 2;
        draw();
        return;
      }
      const open = ev.target.closest("[data-open]");
      if (open) location.hash = `#/order/${open.dataset.open}`;
      const again = ev.target.closest("[data-reorder]");
      if (again) reorder(again);
    });
    startCountdowns();
  };

  S.myOrdersTab = tab;
  draw();
  connectWS([`user:${me()?.id}`]);
  S.onWsMessage = (msg) => {
    if (!String(msg.room || "").startsWith("user:")) return;
    clearTimeout(S.myOrdersTick);
    // a status change invalidates the fetched rows, so pull them again before painting
    S.myOrdersTick = setTimeout(async () => {
      try {
        const fresh = await api("/orders");
        rows.length = 0;
        rows.push(...fresh);
      } catch {
        /* keep the rows we already have; the next event will retry */
      }
      draw();
    }, 350);
  };
}

/** The one sentence a customer needs about where their order actually is. */
function orderHint(o) {
  if (o.status === "placed") return "Waiting for the kitchen to accept";
  if (o.status === "accepted") return "In the kitchen";
  if (o.status === "preparing") return "Cooking now";
  if (o.status === "ready") return o.delivery_type === "pickup" ? "Collect from the counter" : "Packed and waiting";
  return title(o.status);
}

/** One active order: status trail, ETA, rider state and the next thing to expect. */
function activeOrderCard(o) {
  const flow = o.delivery_type === "pickup" ? PICKUP_FLOW : ORDER_FLOW;
  const idx = flow.indexOf(o.status);
  const branch = S.branches.find((b) => b.id === o.branch_id) || null;
  const late = overdueInfo(o, branch);
  const needsRider = o.delivery_type === "delivery" && !o.assigned_rider_id && ["accepted", "preparing", "ready"].includes(o.status);
  const steps = flow.slice(0, 5).map((s, i) => `<span class="step ${i < idx ? "done" : i === idx ? "now" : ""}">${title(s)}</span>`).join("");

  return `<article class="order-card ${late.late ? "is-late" : ""}">
    <header>
      <button class="ticket-no" data-open="${o.id}">${esc(o.order_number)}</button>
      <span class="tag ${o.status === "delivered" ? "open" : "warn"}">${title(o.status)}</span>
    </header>
    <div class="oc-meta">
      ${title(o.delivery_type)} · ${title(o.payment_method)} · ${ugx(o.total_ugx)}
      ${o.ready_eta && ["accepted", "preparing"].includes(o.status)
        ? `<span class="eta-live">ready <strong data-eta="${o.ready_eta}" data-late="now">…</strong></span>`
        : ""}
      ${late.late ? `<span class="tag closed">${lateText(late.minutes)}</span>` : ""}
    </div>
    <div class="steps">${steps}</div>
    <div class="oc-foot">
      ${
        needsRider
          ? `<span class="tag warn">Waiting for a rider</span>`
          : o.assigned_rider_id
            ? `<span class="tag open">Rider assigned</span>`
            : `<span class="hint">${orderHint(o)}</span>`
      }
      <div class="oc-actions">
        <button class="btn ghost small" data-open="${o.id}">Track order</button>
        <button class="btn ghost small" data-reorder="${o.id}">Order again</button>
      </div>
    </div>
  </article>`;
}

/** Delivered / cancelled history: grouped, newest first, opened a few groups at a time. */
function historyGroups(rows, emptyTitle, emptyBody) {
  const groups = groupByPeriod(rows);
  const limit = S.historyGroups || 2;
  const shown = groups.slice(0, limit);
  return `${shown
    .map(
      ([label, list]) => `<section class="hist-group">
        <div class="hist-label">${esc(label)} <span class="count-pill">${list.length}</span></div>
        ${list
          .map(
            (o) => `<button class="hist-row" data-open="${o.id}">
              <span class="hist-no">${esc(o.order_number)}</span>
              <span class="hist-meta">${dateOf(o.placed_at)} · ${title(o.delivery_type)} · ${title(o.status)}</span>
              <span class="hist-amt">${ugx(o.total_ugx)}</span>
            </button>`
          )
          .join("")}
      </section>`
    )
    .join("")}
    ${
      groups.length > shown.length
        ? `<button class="btn ghost small wide" data-hist-more>Show older orders</button>`
        : ""
    }`;
}

async function reorder(btn) {
  btn.disabled = true;
  try {
    const res = await api(`/orders/${btn.dataset.reorder}/reorder`, { method: "POST" });
    if (res.branch_id && res.branch_id !== S.branchId) {
      S.branchId = res.branch_id;
      localStorage.setItem("ms_branch", String(res.branch_id));
      paintChrome();
    }
    await loadCart();
    updateCartBadge();
    toast(
      res.skipped.length
        ? `${res.added} added · ${res.skipped.join(", ")} unavailable right now`
        : `${res.added} item${res.added === 1 ? "" : "s"} back in your cart`
    );
    openCartSheet();
  } catch (e) {
    toast(e.message, true);
    btn.disabled = false;
  }
}

async function renderOrder(orderId) {
  const stage = view();
  stage.innerHTML = `<div class="skel skel-hero"></div><div class="skel skel-row"></div><div class="skel skel-row"></div><div class="skel skel-row"></div>`;
  let o;
  try {
    o = await api(`/orders/${orderId}`);
  } catch (e) {
    stage.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }

  const isMine = role() === "customer";
  const flow = o.delivery_type === "pickup" ? PICKUP_FLOW : ORDER_FLOW;
  const idx = flow.indexOf(o.status);
  const terminal = ["delivered", "cancelled", "rejected"].includes(o.status);

  stage.innerHTML = `
    <p class="hint"><a href="#/orders">← All orders</a></p>
    <h1>${esc(o.order_number)}</h1>
    <p class="sub">
      <span class="tag ${o.status === "delivered" ? "open" : terminal ? "closed" : "warn"}">${title(o.status)}</span>
      &nbsp;<span class="tag">${title(o.payment_method)} · ${title(o.payment_status)}</span>
      ${
        o.ready_eta && ["accepted", "preparing"].includes(o.status)
          ? `&nbsp;<span class="tag warn">Food ready <span data-eta="${o.ready_eta}" data-late="now">…</span></span>`
          : ""
      }
    </p>

    <div class="board" style="grid-template-columns:repeat(auto-fit,minmax(280px,1fr))">
      <div class="card">
        <h3>Progress</h3>
        <ul class="timeline">
          ${flow
            .map((s, i) => {
              const ev = (o.events || []).find((e) => e.to === s);
              const cls = terminal && i > 0 ? "" : i < idx ? "done" : i === idx ? "current" : "";
              return `<li class="${cls}">${title(s)}<small>${ev ? timeOf(ev.at) : ""}</small></li>`;
            })
            .join("")}
          ${terminal && o.status !== "delivered" ? `<li class="current">${title(o.status)}<small>${dateOf((o.events || []).slice(-1)[0]?.at)}</small></li>` : ""}
        </ul>
        ${
          o.delivery_otp && o.delivery_type === "delivery"
            ? `<div class="otp-box" style="margin-top:10px">Handover code — give it to the rider on arrival<strong class="mono">${esc(o.delivery_otp)}</strong></div>`
            : ""
        }
      </div>

      <div class="card">
        <h3>Order</h3>
        ${(o.items || [])
          .map(
            (i) => `
          <div class="total-row"><span>${i.quantity} × ${esc(i.name)}${
              (i.options || []).length ? `<br><small class="hint">${i.options.map((x) => esc(x.name)).join(", ")}</small>` : ""
            }</span><span>${ugx(i.unit_price_ugx * i.quantity)}</span></div>`
          )
          .join("")}
        <div class="total-row"><span>Subtotal</span><span>${ugx(o.subtotal_ugx)}</span></div>
        ${o.delivery_fee_ugx ? `<div class="total-row"><span>Delivery</span><span>${ugx(o.delivery_fee_ugx)}</span></div>` : ""}
        ${o.discount_ugx ? `<div class="total-row discount"><span>Discount</span><span>−${ugx(o.discount_ugx)}</span></div>` : ""}
        <div class="total-row grand"><span>Total</span><span>${ugx(o.total_ugx)}</span></div>

        <div id="orderActions" style="margin-top:14px;display:flex;gap:8px;flex-wrap:wrap"></div>
      </div>
    </div>

    <div class="card" style="margin-top:16px">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
        <h3 style="margin:0">Live map</h3>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          ${
            o.distance_m != null
              ? `<span class="tag" id="tripDistance">${km(o.distance_m)} direct from the kitchen</span>`
              : ""
          }
          <span class="hint" id="trackMeta">Loading…</span>
        </div>
      </div>
      <div class="map-wrap" style="margin-top:10px"><div id="trackMap" class="map"></div></div>
      <p class="hint" id="trackNote" style="margin:8px 0 0"></p>
    </div>

    <div class="grid cols-2" style="margin-top:16px">
      <div class="card">
        <h3>Details</h3>
        <dl class="kv">
          <dt>Branch</dt><dd>${esc(S.branches.find((b) => b.id === o.branch_id)?.name || "—")}</dd>
          <dt>Fulfilment</dt><dd>${title(o.delivery_type)}</dd>
          ${o.delivery_address ? `<dt>Address</dt><dd>${esc(o.delivery_address)}</dd>` : ""}
          ${o.customer_note ? `<dt>Note</dt><dd>${esc(o.customer_note)}</dd>` : ""}
          <dt>Placed</dt><dd>${dateOf(o.placed_at)}</dd>
          <dt>Rider</dt><dd>${o.assigned_rider_id ? "Assigned" : "Not yet assigned"}</dd>
        </dl>
      </div>
      <div class="card">
        <h3>Activity</h3>
        <ul class="timeline">
          ${(o.events || [])
            .map((e) => `<li class="done">${title(e.to)}<small>${dateOf(e.at)} · ${title(e.actor_role)}${e.note ? " · " + esc(e.note) : ""}</small></li>`)
            .join("") || `<li>No events yet</li>`}
        </ul>
      </div>
    </div>`;

  const actions = $("#orderActions");
  const unpaid = o.payment_status !== "paid";

  if (isMine && unpaid && !terminal && ["mtn_momo", "airtel_money"].includes(o.payment_method)) {
    actions.innerHTML += `<button class="btn ember small" id="payNow">Pay with ${title(o.payment_method)}</button>`;
    $("#payNow").addEventListener("click", async () => {
      try {
        const p = await api(`/orders/${o.id}/payment`, {
          method: "POST",
          body: { provider: o.payment_method, msisdn: me().phone || null },
        });
        toast(p.state === "paid" ? "Payment confirmed" : "Awaiting provider confirmation — do not close this page");
        renderOrder(orderId);
      } catch (e) {
        toast(e.message, true);
      }
    });
  }

  if (isMine && !terminal && ["placed", "accepted"].includes(o.status)) {
    actions.innerHTML += `<button class="btn ghost small" id="cancelOrder">Cancel order</button>`;
    $("#cancelOrder").addEventListener("click", async () => {
      try {
        await api(`/orders/${o.id}/cancel`, { method: "POST", body: { reason: "changed my mind" } });
        toast("Order cancelled");
        renderOrder(orderId);
      } catch (e) {
        toast(e.message, true);
      }
    });
  }

  if (isMine && o.status === "delivered") {
    const dishes = (o.items || []).filter((i) => i.product_id);
    actions.innerHTML += `
      <div style="width:100%">
        <label class="hint">Rate your dishes — every customer sees these stars on the menu</label>
        <div class="rate-dishes">
          ${dishes
            .map(
              (i) => `<div class="rate-dish" data-product="${i.product_id}">
                <strong>${esc(i.name)}</strong>
                <div class="star-row">
                  ${[1, 2, 3, 4, 5]
                    .map((n) => `<button type="button" class="star-btn" data-dish-rate="${n}" aria-label="${n} star">★</button>`)
                    .join("")}
                </div>
              </div>`
            )
            .join("") || `<span class="hint">No dishes to rate on this order.</span>`}
        </div>
        <div class="field" style="margin-top:10px">
          <label>Comment (optional)</label>
          <textarea id="reviewComment" rows="2" maxlength="1000" placeholder="How was the food and the delivery?"></textarea>
        </div>
        <button class="btn ember small" id="reviewOrder">Send review</button>
      </div>`;

    const picked = {};
    actions.querySelectorAll(".rate-dish").forEach((row) => {
      const pid = Number(row.dataset.product);
      row.querySelectorAll("[data-dish-rate]").forEach((btn) =>
        btn.addEventListener("click", () => {
          const n = Number(btn.dataset.dishRate);
          picked[pid] = n;
          row.querySelectorAll("[data-dish-rate]").forEach((s) =>
            s.classList.toggle("on", Number(s.dataset.dishRate) <= n)
          );
        })
      );
    });
    $("#reviewOrder")?.addEventListener("click", async () => {
      const ids = Object.keys(picked);
      if (!ids.length) {
        toast("Tap the stars for at least one dish", true);
        return;
      }
      try {
        for (const pid of ids) {
          await api(`/orders/${o.id}/items/${pid}/rating`, {
            method: "POST",
            body: { product_id: Number(pid), rating: picked[pid], comment: null },
          });
        }
        const comment = (($("#reviewComment") || {}).value || "").trim();
        if (comment) {
          const avg = Math.round(Object.values(picked).reduce((a, b) => a + b, 0) / ids.length);
          await api(`/orders/${o.id}/review`, { method: "POST", body: { rating: avg, comment } }).catch(() => {});
        }
        toast("Thanks — your rating is live on the menu");
        renderOrder(orderId);
      } catch (e) {
        toast(e.message, true);
      }
    });
  }

  if (!actions.innerHTML) actions.remove();

  startCountdowns();

  // --- tracking map ---------------------------------------------------------
  (async () => {
    let t;
    try {
      t = await api(`/orders/${o.id}/track`);
    } catch {
      $("#trackMeta").textContent = "Tracking unavailable";
      return;
    }
    if (!t.branch) return;
    await ensureLeaflet();
    const map = makeMap("trackMap", [t.branch.latitude, t.branch.longitude], 13);
    if (!map) return;

    marker(map, [t.branch.latitude, t.branch.longitude], "branch", "S", `${t.branch.name} — kitchen`);
    const points = [[t.branch.latitude, t.branch.longitude]];

    if (t.dropoff && t.dropoff.latitude != null && t.dropoff.longitude != null) {
      const drop = [t.dropoff.latitude, t.dropoff.longitude];
      marker(map, drop, "drop", "D", t.dropoff.address || "Delivery address");
      points.push(drop);
      const route = await drawRoute(map, points[0], drop);
      $("#trackMeta").textContent = route.real
        ? `${km(route.distance_m)} · ${mins(route.duration_s)} by road`
        : "Distance unavailable offline — showing direct line";
    }

    if (t.rider_location) {
      const loc = [t.rider_location.latitude, t.rider_location.longitude];
      marker(map, loc, "rider", "R", t.rider ? `${t.rider.name} (rider)` : "Rider");
      points.push(loc);
      const simulated = t.rider_location.source === "simulated";
      const age = t.rider_location.age_seconds;
      $("#trackNote").textContent = simulated
        ? `Rider position is SIMULATED (last update ${age}s ago) — not a live GPS fix.`
        : `Rider GPS fix ${age}s ago.`;
    } else {
      $("#trackNote").textContent = t.rider
        ? `${t.rider.name} is assigned but has not sent a GPS fix yet.`
        : "No rider assigned yet — the kitchen is still preparing.";
    }

    map.fitBounds(L.latLngBounds(points).pad(0.35));
  })();

  // Re-render on live events without re-opening the socket every time (that
  // would reconnect on each refresh and spin). Also collapse bursts.
  const rooms = [`user:${me()?.id}`, `order:${o.id}`];
  if (!S.ws || S.wsRooms.join(",") !== rooms.join(",")) connectWS(rooms);
  let pending = null;
  S.onWsMessage = (msg) => {
    if (msg.room !== `order:${o.id}` && String(msg.data?.order_id) !== String(o.id)) return;
    clearTimeout(pending);
    pending = setTimeout(() => renderOrder(orderId), 300);
  };
}

/* ---------- staff board ---------- */
/** Today's operating numbers, straight from /reports/summary (branch-scoped). */
async function loadKpis(branchId) {
  const host = $("#kpiRow");
  if (!host) return;
  try {
    const s1 = await api(`/reports/summary?days=1&branch_id=${branchId}`);
    const byStatus = s1.by_status || {};
    const open = ["placed", "accepted", "preparing", "ready", "assigned", "out_for_delivery"]
      .reduce((n, k) => n + (byStatus[k] || 0), 0);
    host.innerHTML = `
      <div class="kpi accent"><small>Revenue · today</small><strong>${ugx(s1.revenue_ugx)}</strong>
        <span>${ugx(s1.paid_revenue_ugx)} verified</span></div>
      <div class="kpi"><small>Orders · today</small><strong>${s1.orders}</strong>
        <span>${byStatus.delivered || 0} completed</span></div>
      <div class="kpi"><small>In the kitchen</small><strong>${open}</strong>
        <span>placed → out for delivery</span></div>
      <div class="kpi"><small>Prep estimate</small><strong>~${(S.settings && S.settings.prep_minutes) || 20} min</strong>
        <span>per accepted order</span></div>`;
  } catch (e) {
    host.innerHTML = errorState(e.message);
  }
}

/* ---------- shared console pieces ------------------------------------------ */

/** Segmented section tabs used by the kitchen board and My orders. */
function segHtml(id, tabs, active) {
  return `<div class="seg" id="${id}" role="tablist" aria-label="Sections">
    ${tabs
      .map(
        (t) => `<button class="seg-btn ${t.key === active ? "on" : ""}" role="tab"
          aria-selected="${t.key === active}" data-tab="${t.key}">
          <span class="seg-label">${esc(t.label)}</span>
          ${t.count != null && t.count !== "" ? `<span class="seg-count">${t.count}</span>` : ""}
        </button>`
      )
      .join("")}
  </div>`;
}

/** "Today / Yesterday / This week / Last week / March 2026" — never a raw list. */
function periodLabel(iso) {
  if (!iso) return "Earlier";
  const d = new Date(iso);
  const startOfDay = (x) => {
    const y = new Date(x);
    y.setHours(0, 0, 0, 0);
    return y.getTime();
  };
  const days = Math.floor((startOfDay(new Date()) - startOfDay(d)) / 86400000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 7) return "Earlier this week";
  if (days < 14) return "Last week";
  return d.toLocaleDateString("en-GB", { month: "long", year: "numeric" });
}

function groupByPeriod(rows) {
  const groups = new Map();
  rows.forEach((r) => {
    const key = periodLabel(r.placed_at);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(r);
  });
  return [...groups.entries()];
}

/** When this order should have moved on. Drives the Overdue flag everywhere. */
function orderTargetMs(o, branch) {
  const prep = ((branch && branch.prep_minutes) || 20) * 60000;
  const placed = o.placed_at ? new Date(o.placed_at).getTime() : Date.now();
  if (o.ready_eta) return new Date(o.ready_eta).getTime();
  if (o.status === "ready") return placed + prep + 10 * 60000;
  if (o.status === "out_for_delivery") return placed + prep + 30 * 60000;
  return placed + prep;
}

function overdueInfo(o, branch) {
  if (!o.placed_at || ["delivered", "cancelled", "rejected"].includes(o.status)) return { late: false, minutes: 0 };
  const lateMs = Date.now() - orderTargetMs(o, branch);
  return { late: lateMs > 0, minutes: Math.max(0, Math.round(lateMs / 60000)) };
}

function lateText(minutes) {
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min late`;
  const h = Math.floor(minutes / 60);
  return `${h}h ${minutes % 60}m late`;
}

/* ---------- kitchen board ---------- */
/* One console, four sections instead of one endless page:
 *   Orders · Menu availability · Riders & cash · Live fleet
 * Orders are grouped by what the kitchen actually does next, and history is
 * grouped by day/week/month so the board never becomes an infinite list. */
async function renderStaff() {
  const branchId = role() === "owner" ? S.branchId : me().branch_id;
  if (!branchId) {
    view().innerHTML = `<div class="empty">Your account is not attached to a branch.</div>`;
    return;
  }
  const branch = S.branches.find((b) => b.id === branchId);
  const tab = ["orders", "menu", "riders", "fleet"].includes(S.staffTab) ? S.staffTab : "orders";
  S.staffTab = tab;

  view().innerHTML = `
    <div class="page-head">
      <div>
        <h1>Kitchen board</h1>
        <p class="sub">${esc(branch?.name || "Branch")} ·
          <span class="tag ${branch?.orderable ? "open" : "closed"}">${title(branch?.effective_state)}</span>
          · pausing stops <em>new</em> checkouts only</p>
      </div>
      <div class="page-actions">
        <button class="btn ghost small" data-state="open">Resume</button>
        <button class="btn ghost small" data-state="paused">Pause new orders</button>
        <button class="btn ghost small" data-state="emergency_closed">Emergency close</button>
      </div>
    </div>

    <div class="kpi-row" id="kpiRow">${'<div class="skel skel-row" style="height:96px"></div>'.repeat(4)}</div>

    ${segHtml(
      "staffTabs",
      [
        { key: "orders", label: "Orders", count: "" },
        { key: "menu", label: "Menu availability" },
        { key: "riders", label: "Riders & cash" },
        { key: "fleet", label: "Live fleet" },
      ],
      tab
    )}

    <div class="seg-panel" id="staffPanel"></div>`;

  // --- branch state ---------------------------------------------------------
  view().addEventListener("click", async (ev) => {
    const st = ev.target.closest("[data-state]");
    if (!st) return;
    try {
      await api(`/branches/${branchId}/state`, {
        method: "POST",
        body: {
          state: st.dataset.state,
          reason: st.dataset.state === "open" ? null : "Set from kitchen board",
        },
      });
      toast("Branch state updated");
      S.branches = await api("/branches");
      paintChrome();
      renderStaff();
    } catch (e) {
      toast(e.message, true);
    }
  });

  // --- section switching ----------------------------------------------------
  $("#staffTabs").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-tab]");
    if (!btn || btn.dataset.tab === S.staffTab) return;
    S.staffTab = btn.dataset.tab;
    $("#staffTabs").querySelectorAll("[data-tab]").forEach((b) => {
      const on = b.dataset.tab === S.staffTab;
      b.classList.toggle("on", on);
      b.setAttribute("aria-selected", String(on));
    });
    paintStaffPanel(branchId, branch);
  });

  loadKpis(branchId);
  paintStaffPanel(branchId, branch);
  paintFleetBadge(branchId);
  connectWS([`branch:${branchId}`, `user:${me().id}`]);

  let pending = null;
  S.onWsMessage = (msg) => {
    if (msg.event === "order.new") {
      chime();
      toast(`New order ${msg.data?.order_number || ""} — ${ugx(msg.data?.total_ugx)}`);
    }
    if (msg.event === "dispatch.escalated") {
      toast("No rider yet — the search continues (assign manually if urgent)", true);
    }
    if (msg.event === "rider.location" && S.fleet && msg.data && msg.data.rider_id) {
      const m = S.fleet.riders[msg.data.rider_id];
      if (m) m.setLatLng([msg.data.lat, msg.data.lon]);
      else paintFleet(branchId);
    }
    // GPS pings only move a marker; rebuilding the board for them made the
    // whole kitchen screen flicker every few seconds.
    if (msg.event === "rider.location") return;
    clearTimeout(pending);
    pending = setTimeout(() => {
      if (S.staffTab === "orders") paintStaffPanel(branchId, branch);
    }, 400);
  };
}

function paintStaffPanel(branchId, branch) {
  const host = $("#staffPanel");
  if (!host) return;
  (S.panelTimers || []).forEach(clearInterval);
  S.panelTimers = [];
  host.classList.remove("panel-in");
  void host.offsetWidth;
  host.classList.add("panel-in");
  if (S.staffTab === "menu") return paintStaffMenu(branchId);
  if (S.staffTab === "riders") {
    // the free-rider set comes from the fleet snapshot; load it before painting
    return paintFleet(branchId).catch(() => {}).then(() => paintStaffRiders(branchId));
  }
  if (S.staffTab === "fleet") return paintStaffFleet(branchId, branch);
  return paintStaffOrders(branchId, branch);
}

/* ---- orders -------------------------------------------------------------- */
const ORDER_COLUMNS = [
  { key: "new", label: "New", statuses: ["placed"], hint: "waiting for the kitchen to accept" },
  { key: "kitchen", label: "In the kitchen", statuses: ["accepted", "preparing"], hint: "accepted and cooking" },
  { key: "ready", label: "Ready", statuses: ["ready"], hint: "packed, waiting for a rider or the customer" },
  { key: "riding", label: "With rider", statuses: ["out_for_delivery"], hint: "on the way to the customer" },
];

async function paintStaffOrders(branchId, branch) {
  const host = $("#staffPanel");
  host.innerHTML = `
    <div class="ops-strip" id="opsStrip"></div>
    <div class="filters" id="orderFilters" role="tablist" aria-label="Filter orders"></div>
    <div id="board" class="board">${skeletonCards(3)}</div>
    <div id="historyBlock" class="history-block"></div>`;

  let rows = [];
  try {
    rows = await api(`/orders?branch_id=${branchId}`);
  } catch (e) {
    $("#board").innerHTML = errorState(e.message, `<p style="margin-top:10px"><a href="#/staff" class="btn ghost small">Reload</a></p>`);
    return;
  }

  rows.sort((a, b) => new Date(b.placed_at || 0) - new Date(a.placed_at || 0));
  const active = rows.filter((o) => ORDER_COLUMNS.some((c) => c.statuses.includes(o.status)));
  const done = rows.filter((o) => ["delivered", "cancelled", "rejected"].includes(o.status));

  const late = active.filter((o) => overdueInfo(o, branch).late);
  const waitingRider = active.filter(
    (o) => o.delivery_type === "delivery" && !o.assigned_rider_id && ["preparing", "ready"].includes(o.status)
  );

  // summary + filters are rebuilt with the board, so a live refresh keeps both honest
  const filters = [
    { key: "all", label: "All active", count: active.length },
    { key: "new", label: "New", count: active.filter((o) => o.status === "placed").length },
    { key: "kitchen", label: "In the kitchen", count: active.filter((o) => ["accepted", "preparing"].includes(o.status)).length },
    { key: "ready", label: "Ready", count: active.filter((o) => o.status === "ready").length },
    { key: "rider", label: "Waiting for rider", count: waitingRider.length },
    { key: "late", label: "Overdue", count: late.length, danger: true },
  ];

  host.classList.remove("panel-in");

  $("#opsStrip").innerHTML = `
    <div class="ops-pill ${late.length ? "bad" : "ok"}">
      <strong>${late.length}</strong><span>overdue</span>
    </div>
    <div class="ops-pill ${waitingRider.length ? "warn" : "ok"}">
      <strong>${waitingRider.length}</strong><span>waiting for a rider</span>
    </div>
    <div class="ops-pill">
      <strong>${active.length}</strong><span>active orders</span>
    </div>
    <div class="ops-pill">
      <strong>${rows.filter((o) => o.status === "delivered" && periodLabel(o.placed_at) === "Today").length}</strong>
      <span>delivered today</span>
    </div>`;

  const filterKey = S.orderFilter || "all";
  $("#orderFilters").innerHTML = filters
    .map(
      (f) => `<button class="filter-chip ${f.key === filterKey ? "on" : ""} ${f.danger ? "danger" : ""}"
        role="tab" aria-selected="${f.key === filterKey}" data-filter="${f.key}">
        ${esc(f.label)} <span>${f.count}</span></button>`
    )
    .join("");

  const visible = (o) => {
    if (filterKey === "all") return true;
    if (filterKey === "new") return o.status === "placed";
    if (filterKey === "kitchen") return ["accepted", "preparing"].includes(o.status);
    if (filterKey === "ready") return o.status === "ready";
    if (filterKey === "rider") return waitingRider.includes(o);
    if (filterKey === "late") return late.includes(o);
    return true;
  };

  const shown = active.filter(visible);
  $("#board").innerHTML = ORDER_COLUMNS.map((col) => {
    const list = shown.filter((o) => col.statuses.includes(o.status));
    if (filterKey !== "all" && !list.length) return "";
    return `<section class="board-col" data-col="${col.key}">
      <header class="col-head">
        <div><h3>${col.label}</h3><small class="hint">${col.hint}</small></div>
        <span class="count-pill">${list.length}</span>
      </header>
      <div class="col-body">
        ${list.map((o) => ticket(o)).join("") || `<div class="col-empty">Nothing here</div>`}
      </div>
    </section>`;
  }).join("");

  if (!shown.length) {
    $("#board").innerHTML = emptyState({
      title: filterKey === "late" ? "Nothing overdue" : "No active orders",
      body: filterKey === "late"
        ? "Every order is inside its promised time."
        : "New orders appear here the moment a customer checks out.",
    });
  }

  startCountdowns();
  paintHistory(done, branch);
  // the tiles are a separate report: keep them in step with the board they sit above
  loadKpis(branchId);

  $("#orderFilters").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-filter]");
    if (!b) return;
    S.orderFilter = b.dataset.filter;
    paintStaffOrders(branchId, branch);
  });

  // --- ticket actions -------------------------------------------------------
  const board = $("#board");
  board.addEventListener("click", async (ev) => {
    const assignBtn = ev.target.closest("[data-assign]");
    if (assignBtn) return openAssign(branchId, assignBtn.dataset.assign);
    const mv = ev.target.closest("[data-move]");
    const ch = ev.target.closest("[data-charge]");
    const cash = ev.target.closest("[data-cash]");
    const open = ev.target.closest("[data-open]");
    if (open) {
      location.hash = `#/order/${open.dataset.open}`;
      return;
    }
    try {
      if (mv) {
        const [id, to] = mv.dataset.move.split(":");
        let otp = null;
        if (to === "delivered" || to === "out_for_delivery") {
          const detail = await api(`/orders/${id}`);
          otp = detail.delivery_otp || detail.pickup_otp || null;
        }
        await api(`/orders/${id}/transition`, { method: "POST", body: { to_status: to, otp } });
        toast("Order updated");
        paintStaffOrders(branchId, branch);
      } else if (ch) {
        const [id, method] = ch.dataset.charge.split(":");
        const payment = await api(`/orders/${id}/payment`, { method: "POST", body: { provider: method } });
        const done = await api(`/payments/${payment.id}/stub-confirm`, { method: "POST", body: { success: true } });
        toast(done.state === "paid" ? "Payment confirmed (sandbox)" : `Payment ${done.state}`, done.state !== "paid");
        paintStaffOrders(branchId, branch);
      } else if (cash) {
        await api(`/pos/orders/${cash.dataset.cash}/collect-cash`, { method: "POST" });
        toast("Cash collected");
        paintStaffOrders(branchId, branch);
      }
    } catch (e) {
      toast(e.message, true);
    }
  });
}

function ticket(o) {
  const late = overdueInfo(o, S.branches.find((b) => b.id === o.branch_id) || null);
  const acts = [];
  const move = (to, label, cls = "ghost") =>
    acts.push(`<button class="btn ${cls} small" data-move="${o.id}:${to}">${label}</button>`);

  if (o.status === "placed") { move("accepted", "Accept", "ember"); move("rejected", "Reject"); }
  if (o.status === "accepted") move("preparing", "Start cooking");
  if (o.status === "preparing") move("ready", "Mark ready");
  if (o.status === "ready" && o.delivery_type === "pickup") move("delivered", "Handed over", "ember");
  if (o.status === "ready" && o.delivery_type === "delivery") move("out_for_delivery", "Hand to rider");
  if (o.status === "out_for_delivery") move("delivered", "Delivered", "ember");

  if (o.payment_status !== "paid" && ["mtn_momo", "airtel_money"].includes(o.payment_method) && !["delivered", "cancelled"].includes(o.status)) {
    acts.push(`<button class="btn ghost small" data-charge="${o.id}:${o.payment_method}" title="Sandbox: initiate + approve a mobile-money payment">Charge MoMo</button>`);
  }
  if (o.payment_status !== "paid" && o.payment_method === "cash" && o.status !== "cancelled") {
    acts.push(`<button class="btn ghost small" data-cash="${o.id}">Collect cash</button>`);
  }

  const needsRider = o.delivery_type === "delivery" && ["accepted", "preparing", "ready"].includes(o.status);
  const dispatchTag = o.assigned_rider_id
    ? `<span class="tag open">Rider assigned</span>`
    : needsRider
      ? `<span class="tag warn">Waiting for rider</span>`
      : "";
  const eta = o.ready_eta && ["accepted", "preparing"].includes(o.status)
    ? `<span class="eta-live">ready <strong data-eta="${o.ready_eta}" data-late="now">…</strong></span>`
    : "";

  if (needsRider && !o.assigned_rider_id) {
    acts.push(`<button class="btn ghost small" data-assign="${o.id}">Assign rider</button>`);
  }

  return `<article class="ticket status-${esc(o.status)} ${late.late ? "is-late" : ""}">
    <header>
      <button class="ticket-no" data-open="${o.id}" title="Open the order">${esc(o.order_number)}</button>
      <span>${ugx(o.total_ugx)}</span>
    </header>
    <div class="meta">
      <span class="tag ${o.status === "placed" ? "warn" : o.status === "ready" ? "open" : ""}">${title(o.status)}</span>
      ${title(o.delivery_type)} · ${title(o.payment_method)}
      <span class="tag ${o.payment_status === "paid" ? "open" : "warn"}">${title(o.payment_status)}</span>
      ${dispatchTag}
      ${late.late ? `<span class="tag closed">Overdue · ${lateText(late.minutes)}</span>` : ""}
      ${eta}
      ${o.customer_note ? `<div class="note">“${esc(o.customer_note)}”</div>` : ""}
    </div>
    <div class="acts">${acts.join("")}</div>
  </article>`;
}

/** Delivered / cancelled history, grouped by day and week, a few groups at a time. */
function paintHistory(done, branch) {
  const host = $("#historyBlock");
  if (!host) return;
  if (!done.length) {
    host.innerHTML = `<div class="history-empty hint">No finished orders yet — delivered and cancelled orders land here.</div>`;
    return;
  }
  const groups = groupByPeriod(done);
  const limit = S.historyGroups || 4;
  const shown = groups.slice(0, limit);

  host.innerHTML = `
    <div class="history-head">
      <h2>Order history <span class="hint">${plural(done.length, "finished order", "finished orders")}</span></h2>
      <button class="link-btn" id="histToggle">${S.historyOpen ? "Hide" : "Show"}</button>
    </div>
    <div class="history-body" ${S.historyOpen ? "" : "hidden"}>
      ${shown
        .map(
          ([label, rows]) => `<div class="hist-group">
            <div class="hist-label">${esc(label)} <span class="count-pill">${rows.length}</span></div>
            ${rows
              .map(
                (o) => `<button class="hist-row" data-open="${o.id}">
                  <span class="hist-no">${esc(o.order_number)}</span>
                  <span class="hist-meta">${timeOf(o.placed_at)} · ${title(o.delivery_type)} · ${title(o.status)}</span>
                  <span class="hist-amt">${ugx(o.total_ugx)}</span>
                </button>`
              )
              .join("")}
          </div>`
        )
        .join("")}
      ${
        groups.length > shown.length
          ? `<button class="btn ghost small wide" id="histMore">Show ${Math.min(4, groups.length - shown.length)} older periods</button>`
          : ""
      }
    </div>`;

  $("#histToggle").addEventListener("click", () => {
    S.historyOpen = !S.historyOpen;
    paintHistory(done, branch);
  });
  const more = $("#histMore");
  if (more) {
    more.addEventListener("click", () => {
      S.historyGroups = (S.historyGroups || 4) + 4;
      paintHistory(done, branch);
    });
  }
  host.querySelectorAll("[data-open]").forEach((b) =>
    b.addEventListener("click", () => { location.hash = `#/order/${b.dataset.open}`; })
  );
}

/* ---- menu availability --------------------------------------------------- */
async function paintStaffMenu(branchId) {
  const host = $("#staffPanel");
  host.innerHTML = `
    <div class="toolbar">
      <div class="shop-search" style="flex:1">
        <span class="mag">${SEARCH_ICON}</span>
        <input id="availSearch" type="search" placeholder="Find a dish on this branch's menu…"
               autocomplete="off" aria-label="Search the menu" />
      </div>
      <button class="btn ghost small" id="availOnlyOut">Sold out only</button>
    </div>
    <div id="avail">${skeletonRows(3)}</div>`;

  let products = [];
  let categories = [];
  try {
    const menu = await api(`/branches/${branchId}/menu`);
    categories = menu.categories || [];
    products = categories.flatMap((c) => (c.products || []).map((p) => ({ ...p, category: c.name })));
  } catch (e) {
    $("#avail").innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  if (!products.length) {
    $("#avail").innerHTML = emptyState({
      title: "This branch has no dishes yet",
      body: "Add dishes from the owner console, then flip them on and off here during service.",
    });
    return;
  }

  const draw = () => {
    const q = ($("#availSearch")?.value || "").trim().toLowerCase();
    const onlyOut = !!S.availOnlyOut;
    const visible = products.filter((p) => {
      if (onlyOut && p.available) return false;
      if (!q) return true;
      return `${p.name} ${p.category} ${p.description || ""}`.toLowerCase().includes(q);
    });
    const outCount = products.filter((p) => !p.available).length;
    $("#avail").innerHTML = `
      <div class="avail-summary">
        <span class="tag ${outCount ? "warn" : "open"}">${outCount} sold out</span>
        <span class="hint">${products.length} dishes on this menu</span>
      </div>
      ${
        visible.length
          ? `<div class="avail-grid">${visible
              .map(
                (p) => `<div class="avail-card ${p.available ? "" : "is-out"}">
                  <div class="avail-thumb">${DISH_ICON}${
                    p.image_url
                      ? `<img alt="" src="${esc(p.image_url)}" loading="lazy" decoding="async" onerror="this.remove()">`
                      : ""
                  }</div>
                  <div class="avail-main">
                    <strong>${esc(p.name)}</strong>
                    <small>${esc(p.category)} · ${ugx(p.price_ugx)}</small>
                    <span class="tag ${p.available ? "open" : "closed"}">${p.available ? "Available" : "Sold out"}</span>
                  </div>
                  <button class="btn ghost small" data-avail="${p.id}:${p.available ? "unavailable" : "available"}">
                    ${p.available ? "Mark sold out" : "Restock"}
                  </button>
                </div>`
              )
              .join("")}</div>`
          : emptyState({ title: "No dish matches", body: "Clear the search or the sold-out filter." })
      }`;
  };

  draw();
  $("#availSearch").addEventListener("input", draw);
  $("#availOnlyOut").addEventListener("click", (ev) => {
    S.availOnlyOut = !S.availOnlyOut;
    ev.currentTarget.classList.toggle("ember", S.availOnlyOut);
    draw();
  });

  $("#avail").addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-avail]");
    if (!b) return;
    const [pid, state] = b.dataset.avail.split(":");
    b.disabled = true;
    b.classList.add("is-loading");
    try {
      await api(`/branches/${branchId}/products/${pid}/availability`, {
        method: "POST",
        body: { state, reason: state === "unavailable" ? "Sold out (kitchen board)" : null },
      });
      const p = products.find((x) => String(x.id) === String(pid));
      if (p) p.available = state === "available";
      toast(`${p ? p.name : "Dish"} ${state === "available" ? "back on the menu" : "marked sold out"}`);
      draw();
    } catch (e) {
      toast(e.message, true);
      b.disabled = false;
      b.classList.remove("is-loading");
    }
  });
}

/* ---- riders & cash ------------------------------------------------------- */
async function paintStaffRiders(branchId) {
  const host = $("#staffPanel");
  host.innerHTML = `<div id="riderCash">${skeletonRows(3)}</div>`;
  let riders = [];
  try {
    riders = await api(`/branches/${branchId}/riders`);
  } catch (e) {
    $("#riderCash").innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }

  const free = (S.fleet?.freeIds || new Set());
  const holding = riders.reduce((sum, r) => sum + (r.cash_on_hand_ugx || 0), 0);

  $("#riderCash").innerHTML = `
    <div class="ops-strip">
      <div class="ops-pill"><strong>${riders.filter((r) => r.is_on_duty).length}</strong><span>on duty</span></div>
      <div class="ops-pill ok"><strong data-free-count>${[...free].length}</strong><span>free right now</span></div>
      <div class="ops-pill ${holding ? "warn" : ""}"><strong>${ugx(holding)}</strong><span>cash out with riders</span></div>
    </div>
    ${
      riders.length
        ? `<div class="rows">${riders
            .map((r) => {
              const isFree = free.has(r.user_id);
              return `<div class="row-card" data-rider="${r.user_id}" data-duty="${r.is_on_duty ? 1 : 0}">
                <div class="row-main">
                  <strong>${esc(r.name)}</strong>
                  <small>
                    <span class="dot ${r.is_on_duty ? (isFree ? "ok" : "busy") : "off"}"></span>
                    <span data-duty-label>${r.is_on_duty ? (isFree ? "free now" : "on a delivery") : "off duty"}</span>
                    · ${r.total_deliveries} deliveries${r.phone ? " · " + esc(r.phone) : ""}
                  </small>
                </div>
                <div class="row-actions">
                  <span class="tag ${r.cash_on_hand_ugx > 0 ? "warn" : ""}">Holding ${ugx(r.cash_on_hand_ugx)}</span>
                  ${
                    r.cash_on_hand_ugx > 0
                      ? `<button class="btn small" data-settle="${r.user_id}:${r.cash_on_hand_ugx}">Receive cash</button>`
                      : ""
                  }
                </div>
              </div>`;
            })
            .join("")}</div>`
        : `<div class="empty">No riders registered to this branch yet.</div>`
    }`;

  $("#riderCash").addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-settle]");
    if (!b) return;
    const [riderId, owed] = b.dataset.settle.split(":");
    openPromptSheet({
      title: "Receive cash",
      hint: `Rider is holding ${ugx(owed)}. Enter what you physically received — the balance stays on their account.`,
      label: "Amount received (UGX)",
      value: owed,
      submit: "Record hand-over",
      numeric: true,
      onsubmit: async (amount) => {
        await api(`/branches/${branchId}/riders/${riderId}/cash/settle`, {
          method: "POST",
          body: { amount_ugx: amount, note: "Handed over at counter" },
        });
        toast("Settlement recorded");
        paintStaffRiders(branchId);
      },
    });
  });

  // Free/busy is the only thing that moves while this tab is open, so refresh it
  // in place: re-rendering the list here is what made the panel blink.
  S.panelTimers = S.panelTimers || [];
  S.panelTimers.push(setInterval(async () => {
    if (S.staffTab !== "riders" || !$("#riderCash")) return;
    await paintFleet(branchId).catch(() => {});
    refreshRiderStatuses();
  }, 20000));
}

/** Update the riders list in place — never rebuild it while it is on screen. */
function refreshRiderStatuses() {
  const free = S.fleet?.freeIds || new Set();
  document.querySelectorAll("#riderCash [data-rider]").forEach((row) => {
    const onDuty = row.dataset.duty === "1";
    const isFree = free.has(Number(row.dataset.rider));
    const dot = row.querySelector(".dot");
    const label = row.querySelector("[data-duty-label]");
    if (dot) dot.className = `dot ${onDuty ? (isFree ? "ok" : "busy") : "off"}`;
    if (label) label.textContent = onDuty ? (isFree ? "free now" : "on a delivery") : "off duty";
  });
  const count = document.querySelector("[data-free-count]");
  if (count) count.textContent = String([...free].length);
}

/* ---- live fleet ---------------------------------------------------------- */
async function paintStaffFleet(branchId, branch) {
  const host = $("#staffPanel");
  host.innerHTML = `
    <section class="panel fleet-panel">
      <div class="panel-head">
        <h2>Live fleet</h2>
        <div class="fleet-legend">
          <span><i class="dot ok"></i> free</span>
          <span><i class="dot busy"></i> on a delivery</span>
          <span><i class="dot off"></i> off / no GPS</span>
        </div>
      </div>
      <div id="fleetMap" class="map fleet-map"></div>
      <div id="fleetList" class="fleet-list">${skeletonRows(2)}</div>
      <div id="fleetDrops" class="fleet-list"></div>
    </section>`;
  await paintFleet(branchId);
  if (S.staffTab === "fleet") {
    S.timers.push(setInterval(() => { if (S.staffTab === "fleet") paintFleet(branchId); }, 20000));
  }
}

function paintFleetBadge(branchId) { paintFleet(branchId).catch(() => {}); }

/* ---- manual dispatch ----------------------------------------------------- */
/** Live rider pool: free riders first, then busy ones with the reason, refreshed
 *  every 8s while the sheet is open so dispatch never works from a stale list. */
async function openAssign(branchId, orderId) {
  openSheet(`
    <div class="sheet-title">
      <h2>Assign a rider</h2>
      <button class="link-btn" id="poolRefresh">Refresh</button>
    </div>
    <p class="hint" id="poolMeta">Checking who is free at this branch…</p>
    <div id="poolRound"></div>
    <div id="poolList">${skeletonRows(3)}</div>
    <div class="pool-foot">
      <button class="btn ghost wide" id="poolAuto">Start auto-dispatch</button>
      <p class="hint">Auto-dispatch offers the order to the best free rider in rounds.
        Manual assignment skips the rounds and locks this rider in immediately.</p>
    </div>`);

  let timer = null;
  const stop = () => {
    clearInterval(timer);
    timer = null;
  };

  const draw = async (silent) => {
    if ($("#drawer").hidden) return stop();
    let pool = [];
    let round = null;
    try {
      [pool, round] = await Promise.all([
        api(`/branches/${branchId}/dispatch/available-riders`),
        api(`/orders/${orderId}/dispatch`).catch(() => null),
      ]);
    } catch (e) {
      const meta = $("#poolMeta");
      if (meta) meta.textContent = `Could not load riders — ${e.message}`;
      if (!silent) $("#poolList").innerHTML = `<div class="empty">${esc(e.message)}</div>`;
      return;
    }
    const meta = $("#poolMeta");
    if (meta) {
      meta.textContent = pool.length
        ? `${plural(pool.length, "rider is", "riders are")} online and free right now — best match first.`
        : "No free rider at this moment. The list refreshes by itself every few seconds.";
    }
    const roundHost = $("#poolRound");
    if (roundHost) {
      roundHost.innerHTML =
        round && round.offers && round.offers.length
          ? `<div class="round-note">
              <strong>Auto-search round ${round.offers.length}</strong>
              <span class="hint">${round.active_assignment ? "A rider accepted already." : "Offers are out to nearby riders and expire in 20s."}</span>
            </div>`
          : "";
    }
    $("#poolList").innerHTML = pool.length
      ? `<div class="rows pool-rows">${pool
          .map(
            (r) => `<button class="row-card pool-row" data-pick="${orderId}:${r.user_id}">
              <span class="pool-avatar">${initials(r.name)}</span>
              <span class="row-main">
                <strong>${esc(r.name)}</strong>
                <small>
                  ${r.distance_m != null ? km(r.distance_m) + " from the kitchen" : "no GPS fix"}
                  · ${Math.round(Math.min(1, r.acceptance_rate || 0) * 100)}% accepted
                  · ${r.deliveries} deliveries
                </small>
              </span>
              <span class="tag ${r.distance_m == null ? "warn" : "open"}">${r.distance_m == null ? (r.gps_stale ? "stale GPS" : "no GPS") : "free"}</span>
            </button>`
          )
          .join("")}</div>`
      : emptyState({
          title: "No free riders yet",
          body: "Everyone on duty is mid-delivery or off. Auto-dispatch keeps trying and offers it the moment someone frees up.",
        });
  };

  await draw(false);
  timer = setInterval(() => draw(true), 8000);
  // a closed sheet must stop the polling, whatever closed it
  const guard = setInterval(() => {
    if ($("#drawer").hidden) { stop(); clearInterval(guard); }
  }, 1000);

  $("#poolRefresh").addEventListener("click", () => draw(false));

  $("#poolList").addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-pick]");
    if (!b) return;
    const [oid, rid] = b.dataset.pick.split(":");
    b.disabled = true;
    b.classList.add("is-loading");
    try {
      await api(`/orders/${oid}/dispatch/manual`, { method: "POST", body: { rider_id: Number(rid) } });
      toast("Rider assigned");
      stop();
      closeSheet();
      if (S.staffTab === "orders") paintStaffPanel(role() === "owner" ? S.branchId : me().branch_id);
    } catch (e) {
      toast(e.message, true);
      b.disabled = false;
      b.classList.remove("is-loading");
    }
  });

  $("#poolAuto").addEventListener("click", async () => {
    const btn = $("#poolAuto");
    btn.classList.add("is-loading");
    try {
      await api(`/orders/${orderId}/dispatch/start`, { method: "POST" });
      toast("Auto-dispatch started — nearby riders are being offered this order");
      draw(true);
    } catch (e) {
      toast(e.message, true);
      btn.classList.remove("is-loading");
    }
  });
}

/* ---------- rider ---------- */
/* Rider app shell: orange hero, white cards, bottom tabs — the same shape as the
 * reference kit (home map, job sheet, gains, profile). Every number comes from
 * /rider/stats, /rider/active and /rider/cash; nothing is invented here. */

const RIDER_TABS = [
  ["#/rider", "Home", '<path d="M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/>'],
  ["#/courses", "Jobs", '<path d="M4 6h16M4 12h16M4 18h10"/>'],
  ["#/earnings", "Earnings", '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M8 12h8"/>'],
  ["#/profile", "Profile", '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 4-6 8-6s8 2 8 6"/>'],
];

function riderTabsHtml() {
  const here = location.hash || "#/rider";
  return `<nav class="rider-tabs" aria-label="Rider sections">
    ${RIDER_TABS.map(
      ([href, label, path]) => `<a href="${href}" class="${here.startsWith(href) ? "on" : ""}">
        <span class="ic"><svg viewBox="0 0 24 24" width="20" height="20" fill="none"
          stroke="currentColor" stroke-width="1.8" stroke-linecap="round"
          stroke-linejoin="round" aria-hidden="true">${path}</svg></span>${label}</a>`
    ).join("")}
  </nav>`;
}

const initials = (name) =>
  String(name || "R").trim().split(/\s+/).slice(0, 2).map((w) => w[0].toUpperCase()).join("");

function riderHead(name, onDuty, branch, todayUgx) {
  return `<div class="rider-head">
    <div class="who">
      <div class="avatar">${esc(initials(name))}</div>
      <div style="min-width:0">
        <h1>${esc(name)}</h1>
        <small>${onDuty ? "Online" : "Offline"}${branch ? " · " + esc(branch.name) : ""}</small>
      </div>
    </div>
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;justify-content:flex-end">
      <div class="money"><small>Today</small><strong>${ugx(todayUgx)}</strong></div>
      <button class="duty-switch ${onDuty ? "on" : ""}" id="dutyToggle">
        <span class="dot"></span>${onDuty ? "Online" : "Offline"}
      </button>
    </div>
  </div>`;
}

async function renderRider() {
  const stage = view();
  stage.classList.remove("flush");
  stage.innerHTML = `<div class="empty">Loading your run…</div>`;

  let active = { assignment: null };
  let offers = [];
  let cash = { cash_on_hand_ugx: 0, entries: [] };
  let stats = null;
  try {
    const [a, o, c, s] = await Promise.all([
      api("/rider/active"),
      api("/rider/offers").catch(() => []),
      api("/rider/cash"),
      api("/rider/stats").catch(() => ({
        deliveries_today: 0, deliveries_week: 0, earnings_today_ugx: 0, earnings_week_ugx: 0,
        history: [], daily: [], acceptance_rate: 0, offers_accepted: 0, offers_received: 0,
        offers_declined: 0, on_time_rate: null, cash_on_hand_ugx: 0,
        pay_rule: { share: 0.75, min_ugx: 2500 },
      })),
    ]);
    active = a; offers = o || []; cash = c; stats = s;
    S.riderPay = stats.pay_rule;
    S.riderOnDuty = !!a.is_on_duty;
    if (!S.lastFix && a.last_fix) {
      S.lastFix = { lat: a.last_fix.latitude, lon: a.last_fix.longitude, source: a.last_fix.source };
    }
  } catch (e) {
    stage.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }

  const branchId = cash.branch_id || active.branch_id || stats.branch_id;
  const branch = S.branches.find((b) => b.id === branchId) || null;
  const order = active.order || null;
  const onDuty = S.riderOnDuty ?? false;
  const hasFix = S.lastFix || null;
  const live = liveOffers(offers);
  const meName = me().full_name;

  stage.innerHTML = `
    <div class="rider-app">
      ${riderHead(meName, onDuty, branch, stats.earnings_today_ugx)}

      <div class="map-wrap" style="margin-top:12px;border-radius:20px">
        <div id="riderMap" class="map" style="height:300px"></div>
      </div>

      <div class="rcard" style="margin-top:12px">
        ${
          order
            ? `<div class="sheet-title">
                 <div>
                   <div class="eyebrow">${title(order.status)}${
                     order.distance_m != null ? " · " + km(order.distance_m) + " trip" : ""
                   }</div>
                   <h2>${esc(order.order_number)}</h2>
                 </div>
                 <div style="text-align:right">
                   <div class="price">${ugx(riderPayFor(order))}</div>
                   <span class="tag ${order.payment_status === "paid" ? "open" : "warn"}">${
                     order.payment_status === "paid" ? "Paid" : "Collect cash"
                   }</span>
                 </div>
               </div>
               ${legRow("pickup", branch ? branch.name : "Branch", branch ? branch.address : "",
                 order.status === "ready"
                   ? `Code ${esc(active.pickup_otp || "—")}`
                   : `Preparing <strong data-eta="${order.ready_eta || ""}" data-late="any moment">…</strong>`)}
               ${legRow("drop", order.delivery_address || "Customer address", "",
                 order.delivery_type === "pickup" ? "Customer pickup" : "Handover code needed")}
               <div class="rider-actions">
                 <button class="btn ember wide" id="navGo">
                   ${order.status === "out_for_delivery" ? "Navigate to customer" : "Navigate to store"}
                 </button>
               </div>
               <div class="rider-actions">
                 ${
                   order.status === "ready"
                     ? `<button class="btn ok" style="flex:1" data-pickup="${order.id}">Confirm pickup</button>`
                     : ""
                 }
                 ${
                   order.status === "out_for_delivery"
                     ? `<button class="btn ok" style="flex:1" data-complete="${order.id}">Confirm drop-off</button>`
                     : ""
                 }
                 ${
                   ["accepted", "preparing"].includes(order.status)
                     ? `<button class="btn ghost" style="flex:1" disabled>Confirm pickup · when ready</button>`
                     : ""
                 }
                 <button class="btn ghost small" data-release="${active.assignment.id}">Release</button>
               </div>`
            : live.length && !S.takeoverActive
            ? `<div class="sheet-title">
                 <div><div class="eyebrow">New request</div><h2>${esc(live[0].order_number)}</h2></div>
                 <span class="tag warn">${offerSecsLeft(live[0].expires_at) ?? "—"}s</span>
               </div>
               <p class="hint" style="margin:6px 0 0">${esc(live[0].delivery_address || "Delivery")} · ${
                 live[0].distance_m != null ? km(live[0].distance_m) + " · " : ""
               }you earn <strong>${ugx(live[0].pay_ugx || riderPayFor(live[0]))}</strong></p>
               <div class="rider-actions">
                 <button class="btn ghost" style="flex:1" data-reject="${live[0].offer_id}">Decline</button>
                 <button class="btn ok" style="flex:1" data-accept="${live[0].offer_id}">Accept</button>
               </div>`
            : live.length
            ? `<div class="sheet-title"><h2>Ringing…</h2><span class="tag warn">answer the card</span></div>
               <p class="hint" style="margin:8px 0 0">A request is on your screen with a ${OFFER_WINDOW}s window.</p>`
            : `<div class="sheet-title">
                 <h2>You're free</h2>
                 <span class="tag ${onDuty ? "open" : ""}">${onDuty ? "Waiting for orders" : "Off duty"}</span>
               </div>
               <p class="hint" style="margin:8px 0 0">
                 ${
                   onDuty
                     ? `Offers for ${esc(branch ? branch.name : "your branch")} ring here. Go offline any time with the switch above.`
                     : "Go online to start receiving delivery offers for your branch."
                 }
               </p>
               ${
                 branch
                   ? ""
                   : `<button class="btn ember small" id="claimBranch" style="margin-top:10px">Choose your branch</button>`
               }`
        }
      </div>

      <div class="rcard">
        <div class="stat-strip" style="margin-bottom:0">
          <div class="stat">
            <small>Today</small>
            <strong>${stats.deliveries_today}</strong>
            <span>${plural(stats.deliveries_today, "delivery", "deliveries")}</span>
          </div>
          <div class="stat">
            <small>This week</small>
            <strong>${ugx(stats.earnings_week_ugx)}</strong>
            <span>${stats.deliveries_week} trips</span>
          </div>
          <button class="stat as-btn" id="cashBtn">
            <small>Cash on hand</small>
            <strong>${ugx(cash.cash_on_hand_ugx)}</strong>
            <span>tap to hand over</span>
          </button>
        </div>
        <p class="hint" id="locNote" style="margin:12px 0 0">
          ${
            hasFix
              ? hasFix.source === "simulated"
                ? "Position shown is SIMULATED — not live GPS."
                : "Sharing live device GPS."
              : "No location shared yet."
          }
          ${
            geolocationAvailable()
              ? ""
              : ' · This browser cannot share GPS (needs HTTPS). <button class="linkish" id="simLoc">Simulate a fix</button>'
          }
        </p>
      </div>
    </div>
    ${riderTabsHtml()}`;

  // ---- map -----------------------------------------------------------------
  const center = hasFix ? [hasFix.lat, hasFix.lon] : branch ? [branch.latitude, branch.longitude] : [0.3476, 32.5825];
  await ensureLeaflet().catch(() => {});
  const map = makeMap("riderMap", center, 14);
  const points = [center];
  if (map) {
    if (branch) marker(map, [branch.latitude, branch.longitude], "branch", "S", branch.name);
    if (order && order.delivery_lat != null && order.delivery_lon != null) {
      const drop = [order.delivery_lat, order.delivery_lon];
      marker(map, drop, "drop", "D", order.delivery_address || "Drop-off");
      points.push(drop);
    }
    if (hasFix) {
      const loc = [hasFix.lat, hasFix.lon];
      marker(map, loc, "rider", "R", hasFix.source === "simulated" ? "You (simulated)" : "You");
      points.push(loc);
    }
    if (points.length > 1) map.fitBounds(L.latLngBounds(points).pad(0.35));
  }
  S.riderMapCtx = { map, branch, order };

  startCountdowns();
  startOfferTimer(live);

  const refresh = () => renderRider();
  const act = async (fn, okMsg) => {
    try {
      await fn();
      if (okMsg) toast(okMsg);
      refresh();
    } catch (e) {
      toast(e.message, true);
    }
  };

  const dutyBtn = $("#dutyToggle");
  if (dutyBtn)
    dutyBtn.addEventListener("click", () =>
      act(async () => {
        await api("/rider/duty", { method: "POST", body: { on_duty: !onDuty } });
        S.riderOnDuty = !onDuty;
        if (!onDuty) beginLocationWatch();
      }, !onDuty ? "You're online — offers will ring here" : "You're offline")
    );

  const cashBtn = $("#cashBtn");
  if (cashBtn) cashBtn.addEventListener("click", () => openCashSheet(cash));

  const claim = $("#claimBranch");
  if (claim)
    claim.addEventListener("click", () =>
      openBranchSheet(async (bid) => {
        await api("/rider/branch", { method: "PUT", body: { branch_id: bid } });
        toast("Branch set");
        renderRider();
      })
    );

  const sim = $("#simLoc");
  if (sim)
    sim.addEventListener("click", () =>
      act(async () => {
        const base = branch ? [branch.latitude, branch.longitude] : [0.3476, 32.5825];
        const lat = base[0] + (Math.random() - 0.5) * 0.01;
        const lon = base[1] + (Math.random() - 0.5) * 0.01;
        await api("/rider/location", { method: "POST", body: { latitude: lat, longitude: lon, source: "simulated" } });
        S.lastFix = { lat, lon, source: "simulated" };
      }, "Position shared (labelled simulated)")
    );

  const navGo = $("#navGo");
  if (navGo) navGo.addEventListener("click", () => openNavMode(order, branch, active));

  stage.querySelectorAll("[data-accept]").forEach((b) =>
    b.addEventListener("click", () =>
      act(() => api(`/rider/offers/${b.dataset.accept}/accept`, { method: "POST" }), "Job accepted — navigate to the store")
    )
  );
  stage.querySelectorAll("[data-reject]").forEach((b) =>
    b.addEventListener("click", () =>
      act(() => api(`/rider/offers/${b.dataset.reject}/reject`, { method: "POST" }),
          "Passed — the system keeps searching for a free rider")
    )
  );

  const pickup = stage.querySelector("[data-pickup]");
  if (pickup)
    pickup.addEventListener("click", () =>
      act(() => api(`/orders/${pickup.dataset.pickup}/transition`, {
        method: "POST",
        body: { to_status: "out_for_delivery", otp: active.pickup_otp },
      }), "Pickup confirmed — on the way to the customer")
    );

  const complete = stage.querySelector("[data-complete]");
  if (complete)
    complete.addEventListener("click", () =>
      askDropOff(complete.dataset.complete, {
        pay: riderPayFor(order),
        acceptedAt: active.assignment.accepted_at,
        orderNumber: order.order_number,
      })
    );

  const release = stage.querySelector("[data-release]");
  if (release)
    release.addEventListener("click", () =>
      act(() => api(`/rider/assignments/${release.dataset.release}/release`, {
        method: "POST", body: { reason: "rider released" },
      }), "Job released — it goes straight back to the search")
    );

  if (!order && live.length) mountOfferTakeover(live);

  connectWS([`rider:${me().id}`, `user:${me().id}`]);
  S.onWsMessage = (msg) => {
    if (!msg.event) return;
    if (msg.event === "dispatch.offer") {
      riderChime();
      const n = (msg.data && msg.data.order_number) || "a new order";
      toast(`New delivery offer · ${n}`);
    }
    if (msg.event.startsWith("dispatch.") || msg.event.startsWith("order.")) {
      clearTimeout(S._riderTimer);
      S._riderTimer = setTimeout(refresh, 1200);
    }
  };
}

/* ---------- jobs ---------- */
async function renderCourses() {
  const stage = view();
  stage.innerHTML = `<div class="empty">Loading your jobs…</div>`;
  let stats, active;
  try {
    [stats, active] = await Promise.all([api("/rider/stats"), api("/rider/active")]);
  } catch (e) {
    stage.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  const order = active.order || null;

  stage.innerHTML = `
    <div class="rider-app">
      ${riderHead(me().full_name, !!stats.is_on_duty, S.branches.find((b) => b.id === stats.branch_id), stats.earnings_today_ugx)}

      <div class="job-search">
        <span class="mag" aria-hidden="true">${SEARCH_ICON}</span>
        <input id="jobSearch" type="search" placeholder="Search your jobs — order no. or address"
               aria-label="Search your deliveries" autocomplete="off" />
      </div>

      <div class="rcard" id="currentJob" style="margin-top:12px">
        <div class="sheet-title"><h2>Current job</h2>
          <span class="tag ${order ? "warn" : ""}">${order ? title(order.status) : "none"}</span></div>
        ${
          order
            ? `<p class="hint" style="margin:8px 0 0">${esc(order.order_number)} · ${esc(order.delivery_address || "")}</p>
               <div class="rider-actions">
                 <a class="btn ember wide" href="#/rider">Open the job</a>
               </div>`
            : `<p class="hint" style="margin:8px 0 0">Nothing assigned right now — the next offer rings on Home.</p>`
        }
      </div>

      <div class="rcard">
        <div class="sheet-title"><h2>Completed</h2><span class="tag">${stats.deliveries_total} total</span></div>
        ${
          stats.history.length
            ? `<div id="jobHistory">` + stats.history
                .map(
                  (h) => `<div class="gain-row" data-job="${esc(h.order_number)} ${esc(h.address || "")}">
                    <span class="ico">${ICON.check}</span>
                    <div style="min-width:0">
                      <strong style="font-weight:600">${esc(h.order_number)}</strong>
                      <small class="hint" style="display:block">${dateOf(h.completed_at)} · ${esc(h.address || "—")}</small>
                    </div>
                    <strong style="margin-left:auto;color:var(--ok)">+${ugx(h.pay_ugx)}</strong>
                  </div>`
                )
                .join("") + `</div>`
            : `<div class="empty">No completed deliveries yet.</div>`
        }
        <div class="empty" id="jobNoMatch" hidden>No job matches that search.</div>
      </div>
    </div>
    ${riderTabsHtml()}`;

  // rider search reads only what /rider/active and /rider/stats already gave us
  const jobSearch = $("#jobSearch");
  if (jobSearch) {
    jobSearch.addEventListener("input", () => {
      const q = jobSearch.value.trim().toLowerCase();
      let hits = 0;
      view().querySelectorAll("[data-job]").forEach((row) => {
        const match = !q || row.dataset.job.toLowerCase().includes(q);
        row.hidden = !match;
        if (match) hits++;
      });
      const current = $("#currentJob");
      const currentText = current ? current.textContent.toLowerCase() : "";
      const keepCurrent = !q || currentText.includes(q);
      if (current) current.hidden = !keepCurrent;
      const note = $("#jobNoMatch");
      if (note) note.hidden = !(q && !hits && !keepCurrent);
    });
  }

  connectWS([`rider:${me().id}`]);
  S.onWsMessage = (msg) => {
    if (msg.event && msg.event.startsWith("order.")) {
      clearTimeout(S._coursesTimer);
      S._coursesTimer = setTimeout(renderCourses, 1200);
    }
  };
}

/* ---------- profile ---------- */
async function renderProfile() {
  const stage = view();
  stage.innerHTML = `<div class="empty">Loading your profile…</div>`;
  let stats, cash, notes = [];
  try {
    [stats, cash, notes] = await Promise.all([
      api("/rider/stats"),
      api("/rider/cash"),
      api("/notifications").catch(() => []),
    ]);
  } catch (e) {
    stage.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  const branch = S.branches.find((b) => b.id === stats.branch_id);

  stage.innerHTML = `
    <div class="rider-app">
      <div class="rcard" style="margin-top:4px">
        <div class="prof-head">
          <div class="avatar">${esc(initials(me().full_name))}</div>
          <div>
            <h2 style="margin:0">${esc(me().full_name)}</h2>
            <small class="hint">${esc(me().email)}</small>
          </div>
          <span class="tag ${stats.rank && stats.rank <= 3 ? "open" : ""}" style="margin-left:auto">
            ${stats.rank ? `#${stats.rank} of ${stats.fleet_size}` : "unranked"}
          </span>
        </div>
      </div>

      <div class="rcard">
        <h2 style="font-size:15px;margin-bottom:4px">Account</h2>
        <div class="prof-row"><span class="ico">${ICON.home}</span>Branch<strong>${esc(branch ? branch.name : "not set")}</strong></div>
        <div class="prof-row"><span class="ico">${ICON.phone}</span>Phone<strong>${esc(me().phone || "not on file")}</strong></div>
        <div class="prof-row"><span class="ico">${ICON.check}</span>Acceptance<strong>${Math.round(stats.acceptance_rate * 100)}%</strong></div>
        <div class="prof-row"><span class="ico">${ICON.clock}</span>On time<strong>${stats.on_time_rate != null ? Math.round(stats.on_time_rate * 100) + "%" : "—"}</strong></div>
        <div class="prof-row"><span class="ico">${ICON.coin}</span>Cash on hand<strong>${ugx(cash.cash_on_hand_ugx)}</strong></div>
      </div>

      <div class="rcard">
        <div class="sheet-title"><h2 style="font-size:15px">Notifications</h2><span class="tag">${notes.length}</span></div>
        ${
          notes.length
            ? notes
                .slice(0, 8)
                .map(
                  (n) => `<div class="notif"><span class="dot" style="${n.read ? "background:var(--line)" : ""}"></span>
                    <div><strong style="font-weight:600">${esc(n.title)}</strong>
                      <small>${esc(n.body || "")} · ${dateOf(n.created_at)}</small></div></div>`
                )
                .join("")
            : `<div class="empty" style="margin-top:8px">No notifications yet — offers and delivery updates appear here.</div>`
        }
      </div>

      <div class="rcard">
        <button class="btn ghost wide" id="signOut">Sign out</button>
        <p class="hint" style="margin:10px 0 0;text-align:center">Meza &amp; Salt rider app · Kampala</p>
      </div>
    </div>
    ${riderTabsHtml()}`;

  const btn = $("#signOut");
  if (btn)
    btn.addEventListener("click", () => {
      clearSession();
      location.hash = "#/login";
    });
}


const OFFER_WINDOW = 20;

function riderPayFor(o) {
  if (o && o.pay_ugx != null) return o.pay_ugx;
  const fee = o.delivery_fee_ugx || 0;
  const share = (S.riderPay && S.riderPay.share) || 0.75;
  const floor = (S.riderPay && S.riderPay.min_ugx) || 2500;
  return Math.max(floor, Math.round(fee * share));
}

/** Per-offer expiry countdown; the server owns the deadline. */
function startOfferTimer(offers) {
  if (!offers || !offers.length) return;
  const el = $("#offerCountdown");
  if (!el) return;
  const tick = () => {
    const left = offerSecsLeft(offers[0].expires_at);
    if (left == null) { el.textContent = "Accept now"; return; }
    if (left <= 0) { el.textContent = "expired"; el.classList.add("bad"); return; }
    el.textContent = `${left}s to accept`;
  };
  tick();
  const id = setInterval(tick, 1000);
  S.timers.push(id);
}

/** Drop-off confirmation. The customer's 6-digit code is the primary proof; if the
 * customer cannot provide it, the rider must record why — the server rejects a
 * silent delivery, and the reason stays on the order's event history. */
function askDropOff(orderId, info = {}) {
  openSheet(`
    <h2>Confirm drop-off</h2>
    <p class="hint">Ask the customer for the 6-digit code in their app. If they cannot
      provide it, say why below — the delivery is still confirmed and the reason is
      kept on the order.</p>
    <form id="dropForm" style="margin-top:14px">
      <div class="field">
        <label>Customer code</label>
        <input id="dropCode" inputmode="numeric" autocomplete="off" placeholder="6-digit code"
               style="letter-spacing:.18em;font-size:18px" />
      </div>
      <div class="field">
        <label>Or — why is there no code?</label>
        <input id="dropReason" placeholder="e.g. customer's phone was off" maxlength="200" />
      </div>
      <button class="btn ok wide" type="submit">Confirm drop-off</button>
    </form>`);

  $("#dropForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const code = $("#dropCode").value.trim();
    const reason = $("#dropReason").value.trim();
    if (!code && reason.length < 5) {
      toast("Enter the code, or a short reason (at least 5 characters)", true);
      return;
    }
    try {
      await api(`/orders/${orderId}/transition`, {
        method: "POST",
        body: {
          to_status: "delivered",
          otp: code || null,
          note: code ? null : `rider_confirmed_without_code: ${reason}`,
        },
      });
      closeSheet();
      stopNavMode();
      showDeliveryDone(info);
    } catch (e) {
      toast(e.message, true);
    }
  });
}

/** The end-of-drop card: what the ride paid and how long it took. */
function showDeliveryDone(info = {}) {
  const mins = info.acceptedAt
    ? Math.max(1, Math.round((Date.now() - new Date(info.acceptedAt).getTime()) / 60000))
    : null;
  openSheet(`
    <div style="text-align:center;padding:6px 0 2px">
      <div class="avatar" style="margin:0 auto;width:64px;height:64px;font-size:26px;
           background:var(--accent-soft);color:var(--accent)">✓</div>
      <h2 style="margin:12px 0 4px">Delivery complete</h2>
      <p class="hint">Handed over and recorded. The customer has their order.</p>
      <div class="gain-hero" style="margin-top:10px">
        <small>You earned</small>
        <strong>${ugx(info.pay || 0)}</strong>
        <small>${info.orderNumber ? esc(info.orderNumber) : ""}${mins ? " · " + mins + " min" : ""}</small>
      </div>
    </div>
    <div class="rider-actions" style="margin-top:12px">
      <button class="btn ember wide" id="doneRecap">See earnings</button>
    </div>
    <button class="btn ghost wide" id="doneClose" style="margin-top:8px">Back to the map</button>`);
  const recap = $("#doneRecap");
  if (recap) recap.addEventListener("click", () => { closeSheet(); location.hash = "#/earnings"; });
  const back = $("#doneClose");
  if (back) back.addEventListener("click", () => { closeSheet(); renderRider(); });
}

/* ---------- live location ---------- */
function beginLocationWatch() {
  if (S.watchId != null || !geolocationAvailable()) return;
  try {
    S.watchId = navigator.geolocation.watchPosition(
      async (pos) => {
        const { latitude, longitude } = pos.coords;
        S.lastFix = { lat: latitude, lon: longitude, source: "device" };
        S.lastFixAt = Date.now();
        try {
          await api("/rider/location", { method: "POST", body: { latitude, longitude, source: "device" } });
        } catch { /* transient */ }
        if (S.navHooks && S.navHooks.onFix) S.navHooks.onFix([latitude, longitude], "device");
        const note = $("#locNote");
        if (note) note.textContent = `Sharing live device GPS · ${latitude.toFixed(5)}, ${longitude.toFixed(5)}`;
      },
      (err) => {
        const note = $("#locNote");
        if (note) note.textContent = `Location unavailable (${err.message}). Use Simulate a fix for a demo.`;
        S.watchId = null;
      },
      { enableHighAccuracy: true, maximumAge: 4000, timeout: 15000 }
    );
  } catch {
    S.watchId = null;
  }
}

/* ---------- navigation mode ---------- */
function describeStep(step) {
  if (!step) return { arrow: "↑", text: "Follow the route", distance_m: null };
  const m = step.maneuver || {};
  const road = step.name ? ` onto ${step.name}` : "";
  const arrows = {
    left: "←", right: "→", "slight left": "↖", "slight right": "↗",
    "sharp left": "⟲", "sharp right": "⟳", straight: "↑", uturn: "⤺",
  };
  const arrow = arrows[m.modifier] || "↑";
  let text;
  switch (m.type) {
    case "depart": text = `Head out${road}`; break;
    case "arrive": text = "Arrive at the destination"; break;
    case "roundabout": case "rotary": text = `Take the roundabout${road}`; break;
    case "merge": text = `Merge${road}`; break;
    case "fork": text = `Keep ${m.modifier || "straight"}${road}`; break;
    case "end of road": text = `Turn ${m.modifier || "left"}${road}`; break;
    case "new name": case "continue": text = `Continue${road}`; break;
    default: text = `${title(m.type || "turn")}${m.modifier ? " " + m.modifier : ""}${road}`;
  }
  return { arrow, text, distance_m: step.distance };
}

/** Straight-line metres between two [lat, lon] points. */
function metresBetween(a, b) {
  const R = 6371000, rad = Math.PI / 180;
  const dLat = (b[0] - a[0]) * rad, dLon = (b[1] - a[1]) * rad;
  const h = Math.sin(dLat / 2) ** 2 +
    Math.cos(a[0] * rad) * Math.cos(b[0] * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}

/** Point `m` metres along a polyline (route vertices can be far apart, so
 * snapping to vertices makes a simulated ride jump whole blocks at a time). */
function pointAlong(coords, m) {
  if (!coords || coords.length < 2) return coords ? coords[0] : null;
  const haversine = (a, b) => {
    const R = 6371000, rad = Math.PI / 180;
    const dLat = (b[0] - a[0]) * rad, dLon = (b[1] - a[1]) * rad;
    const h = Math.sin(dLat / 2) ** 2 +
      Math.cos(a[0] * rad) * Math.cos(b[0] * rad) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  };
  let left = m;
  for (let i = 0; i < coords.length - 1; i++) {
    const seg = haversine(coords[i], coords[i + 1]);
    if (seg <= 0) continue;
    if (left <= seg) {
      const t = left / seg;
      return [
        coords[i][0] + (coords[i + 1][0] - coords[i][0]) * t,
        coords[i][1] + (coords[i + 1][1] - coords[i][1]) * t,
      ];
    }
    left -= seg;
  }
  return coords[coords.length - 1];
}

async function fetchNavRoute(from, to) {
  const url = `${OSRM}/${from[1]},${from[0]};${to[1]},${to[0]}?overview=full&geometries=geojson&steps=true`;
  const res = await fetch(url, { signal: AbortSignal.timeout(7000) });
  if (!res.ok) throw new Error("router unavailable");
  const data = await res.json();
  const r = data.routes && data.routes[0];
  if (!r) throw new Error("no route");
  const steps = (r.legs || []).flatMap((l) => l.steps || []);
  // steps[0] is "depart"; steps[1] is the next real manoeuvre from here
  const next = steps.length > 1 ? steps[1] : steps[0];
  return {
    coords: r.geometry.coordinates.map(([lon, lat]) => [lat, lon]),
    distance_m: r.distance,
    duration_s: r.duration,
    step: describeStep(next),
  };
}

function stopOfferOverlay() { S.takeoverActive = false;
  stopRinging();
  const el = document.getElementById("offerTakeover");
  if (el) el.remove();
}

function stopNavMode() {
  if (S.navSim) { clearInterval(S.navSim); S.navSim = null; }
  if (S.navTimer) { clearInterval(S.navTimer); S.navTimer = null; }
  S.navHooks = null;
  const el = document.getElementById("navMode");
  if (el) el.remove();
}

async function openNavMode(order, branch, active) {
  stopNavMode();
  if (!order) return;
  const toStore = order.status !== "out_for_delivery";
  const target = toStore
    ? branch ? [branch.latitude, branch.longitude] : null
    : order.delivery_lat != null ? [order.delivery_lat, order.delivery_lon] : null;
  if (!target) { toast("This order has no address on file", true); return; }

  // Without a real GPS fix there is no "from" to route from. Falling back to the
  // branch itself would show a 0 m trip, and reusing an old *simulated* fix that
  // happens to sit on the target is worse — so start from an openly SIMULATED
  // spot about 900 m away and label it as simulated everywhere it is shown.
  const simStart = () => {
    const p = [target[0] + 0.008, target[1] - 0.004];
    S.lastFix = { lat: p[0], lon: p[1], source: "simulated" };
    api("/rider/location", {
      method: "POST",
      body: { latitude: p[0], longitude: p[1], source: "simulated" },
    }).catch(() => {});
    return p;
  };
  let origin;
  if (S.lastFix) {
    const here = [S.lastFix.lat, S.lastFix.lon];
    const stale = S.lastFix.source === "simulated" && metresBetween(here, target) < 80;
    origin = stale ? simStart() : here;
  } else {
    origin = simStart();
  }
  const wrap = document.createElement("div");
  wrap.className = "navmode";
  wrap.id = "navMode";
  wrap.innerHTML = `
    <div id="navMap" class="navmap"></div>
    <div class="nav-hud">
      <button class="icon-btn" id="navClose" aria-label="Close navigation">✕</button>
      <div class="nav-turn">
        <span class="nav-arrow" id="navArrow">↑</span>
        <div>
          <strong id="navTurn">Finding the best road…</strong>
          <small id="navRoad"></small>
        </div>
      </div>
    </div>
    <div class="nav-sheet">
      <div class="nav-eta">
        <strong id="navDist">…</strong>
        <span id="navTime"></span>
      </div>
      <div class="nav-dest">
        <span class="dot ${toStore ? "pickup" : "drop"}"></span>
        <div class="grow">
          <strong>${esc(toStore ? branch ? branch.name : "Store" : order.delivery_address || "Customer")}</strong>
          <small>${toStore ? "Pick up the order" : "Hand it over — code needed"}</small>
        </div>
      </div>
      <div class="rider-actions">
        <button class="btn ghost small" id="navSim">Simulate ride</button>
        <button class="btn ember" style="flex:1" id="navArrive">${
          toStore
            ? order.status === "ready" ? "Confirm pickup" : "Waiting for the kitchen"
            : "Confirm drop-off"
        }</button>
      </div>
      <p class="hint" id="navGpsNote"></p>
    </div>`;
  document.body.appendChild(wrap);

  await ensureLeaflet().catch(() => {});
  const map = makeMap("navMap", origin, 16);
  if (!map) {
    toast("The map could not load — follow the address instead", true);
    return;
  }
  const riderMark = marker(map, origin, "rider", "R", "You");
  marker(map, target, toStore ? "branch" : "drop", toStore ? "S" : "D",
    toStore ? branch ? branch.name : "Store" : order.delivery_address || "Customer");
  let line = null;
  let lastOrigin = origin;
  let lastRoute = null;

  const setGpsNote = () => {
    const n = $("#navGpsNote");
    if (!n) return;
    n.textContent = S.lastFix
      ? S.lastFix.source === "simulated"
        ? "SIMULATED position — not live GPS. Turn on device location for real guidance; the customer's tracker also shows this as simulated."
        : "Live device GPS. The route recalculates as you move."
      : "No GPS fix yet — allow location for live guidance.";
  };
  setGpsNote();

  const metres = (a, b) => {
    const R = 6371000;
    const dLat = ((b[0] - a[0]) * Math.PI) / 180;
    const dLon = ((b[1] - a[1]) * Math.PI) / 180;
    const la1 = (a[0] * Math.PI) / 180, la2 = (b[0] * Math.PI) / 180;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(la1) * Math.cos(la2) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  };

  const render = (route) => {
    if (!route) return;
    if (line) map.removeLayer(line);
    line = L.polyline(route.coords, { color: "#ff4500", weight: 6, opacity: 0.92 }).addTo(map);
    $("#navDist").textContent = route.distance_m < 1000
      ? `${Math.round(route.distance_m / 10) * 10} m`
      : `${(route.distance_m / 1000).toFixed(1)} km`;
    const stepDist = route.step.distance_m
      ? route.step.distance_m < 1000
        ? `${Math.round(route.step.distance_m / 10) * 10} m`
        : `${(route.step.distance_m / 1000).toFixed(1)} km`
      : null;
    $("#navTime").textContent = `${Math.max(1, Math.round(route.duration_s / 60))} min${
      stepDist ? ` · ${route.step.arrow} ${stepDist}` : ""
    }`;
    $("#navArrow").textContent = route.step.arrow;
    $("#navTurn").textContent = route.step.text;
    $("#navRoad").textContent = route.distance_m < 1000
      ? "Short hop — follow the line"
      : "Route updates as you move";
  };

  const recalc = async (from, force = false) => {
    if (!force && lastRoute && metres(from, lastOrigin) < 60) return;
    lastOrigin = from;
    try {
      const route = await fetchNavRoute(from, target);
      lastRoute = route;
      render(route);
    } catch {
      if (!lastRoute) {
        $("#navTurn").textContent = "No live route — follow the line to the pin";
        L.polyline([from, target], { color: "#ff4500", weight: 4, dashArray: "6 8" }).addTo(map);
      }
    }
  };

  const moveTo = (pos, source) => {
    riderMark.setLatLng(pos);
    S.lastFix = { lat: pos[0], lon: pos[1], source };
    setGpsNote();
    map.panTo(pos, { animate: true });
    recalc(pos);
  };

  S.navHooks = { onFix: (pos, source) => moveTo(pos, source) };
  await recalc(origin, true);

  if (map && lastRoute) map.fitBounds(L.latLngBounds(lastRoute.coords).pad(0.2));

  beginLocationWatch();

  $("#navClose").addEventListener("click", () => { stopNavMode(); });
  $("#navArrive").addEventListener("click", async () => {
    try {
      if (toStore) {
        if (order.status !== "ready") {
          toast("The kitchen is still preparing — you'll be told when it's ready", true);
          return;
        }
        await api(`/orders/${order.id}/transition`, {
          method: "POST", body: { to_status: "out_for_delivery", otp: active.pickup_otp },
        });
        toast("Pickup confirmed — navigating to the customer");
        stopNavMode();
        await renderRider();
        const fresh = S.riderMapCtx;
        if (fresh && fresh.order) openNavMode(fresh.order, fresh.branch, active);
      } else {
        askDropOff(order.id);
      }
    } catch (e) { toast(e.message, true); }
  });

  // Demo aid: walk the rider along the road so live re-routing can be seen
  // without a phone in hand. Every fix is pushed as `simulated`, never as live.
  $("#navSim").addEventListener("click", () => {
    if (S.navSim) {
      clearInterval(S.navSim);
      S.navSim = null;
      $("#navSim").textContent = "Simulate ride";
      return;
    }
    $("#navSim").textContent = "Stop simulation";
    let along = 0;
    let pushes = 0;
    let routeRef = null;
    S.navSim = setInterval(() => {
      const route = lastRoute;
      if (!route) return;
      // A re-route replaces the polyline (it now starts where we are), so
      // progress along the road restarts from zero.
      if (route !== routeRef) { routeRef = route; along = 0; }
      along += 40; // ~40 m per tick along the road, not per polyline vertex
      const done = along >= route.distance_m - 5;
      const pos = pointAlong(route.coords, Math.min(along, Math.max(route.distance_m - 2, 0)));
      moveTo(pos, "simulated");
      if (pushes++ % 3 === 0 || done) {
        api("/rider/location", {
          method: "POST",
          body: { latitude: pos[0], longitude: pos[1], source: "simulated" },
        }).catch(() => {});
      }
      if (done) {
        clearInterval(S.navSim);
        S.navSim = null;
        const btn = $("#navSim");
        if (btn) btn.textContent = "You've arrived";
      }
    }, 2000);
  });
}

/* ---------- earnings ---------- */
/* Gains screen: one number, one week of bars, the rows that explain it. */
async function renderEarnings() {
  const stage = view();
  stage.innerHTML = `<div class="empty">Loading your earnings…</div>`;
  let stats, cash;
  try {
    [stats, cash] = await Promise.all([api("/rider/stats"), api("/rider/cash")]);
  } catch (e) {
    stage.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  const daily = stats.daily && stats.daily.length ? stats.daily : [];
  const peak = Math.max(1, ...daily.map((d) => d.earnings_ugx));
  const todayIso = daily.length ? daily[daily.length - 1].date : "";

  stage.innerHTML = `
    <div class="rider-app">
      <div class="rcard" style="margin-top:4px">
        <div class="gain-hero">
          <small>This week</small>
          <strong>${ugx(stats.earnings_week_ugx)}</strong>
          <small>${plural(stats.deliveries_week, "delivery", "deliveries")} · ${
            stats.deliveries_week ? ugx(Math.round(stats.earnings_week_ugx / stats.deliveries_week)) + " average" : "no trips yet"
          }</small>
        </div>
        <p class="hint" style="margin:16px 0 -8px;font-size:11px;letter-spacing:.08em;text-transform:uppercase">Last 7 days</p>
        <div class="gain-chart" role="img" aria-label="Earnings for the last seven days">
          ${daily
            .map(
              (d) => `<div class="col ${d.date === todayIso ? "on" : ""}" title="${d.date}: ${ugx(d.earnings_ugx)}">
                <div class="bar" style="height:${Math.max(4, Math.round((d.earnings_ugx / peak) * 100))}%">
                  <span style="height:${d.earnings_ugx ? 100 : 0}%"></span>
                </div>
                <div class="lbl">${esc(d.label.slice(0, 2))}</div>
              </div>`
            )
            .join("")}
        </div>
      </div>

      <div class="rcard">
        <div class="gain-row"><span class="ico">${ICON.flag}</span>Deliveries completed<strong>${stats.deliveries_total}</strong></div>
        <div class="gain-row"><span class="ico">${ICON.clock}</span>On-time rate<strong>${
          stats.on_time_rate != null ? Math.round(stats.on_time_rate * 100) + "%" : "—"
        }</strong></div>
        <div class="gain-row"><span class="ico">${ICON.check}</span>Acceptance<strong>${Math.round(stats.acceptance_rate * 100)}%</strong></div>
        <div class="gain-row"><span class="ico">${ICON.trophy}</span>Standing<strong>${
          stats.rank ? `#${stats.rank} of ${stats.fleet_size}` : "unranked"
        }</strong></div>
        <div class="gain-row"><span class="ico">${ICON.wallet}</span>All time<strong>${ugx(stats.earnings_total_ugx)}</strong></div>
      </div>

      <div class="rcard">
        <div class="sheet-title"><h2 style="font-size:15px">Cash on hand</h2>
          <span class="tag ${cash.cash_on_hand_ugx ? "warn" : "open"}">${ugx(cash.cash_on_hand_ugx)}</span></div>
        <p class="hint" style="margin:8px 0 10px">Cash you collected from customers. Hand it to the branch and it clears here.</p>
        <button class="btn ghost wide" id="cashBtn">Hand over cash</button>
      </div>

      <div class="rcard">
        <div class="sheet-title"><h2 style="font-size:15px">Payout rule</h2>
          <span class="tag">${Math.round((stats.pay_rule.share || 0.75) * 100)}%</span></div>
        <p class="hint" style="margin:8px 0 0">You keep ${Math.round((stats.pay_rule.share || 0.75) * 100)}% of the delivery fee,
          with a floor of ${ugx(stats.pay_rule.min_ugx || 2500)} per drop.</p>
      </div>

      <div class="rcard">
        <div class="sheet-title"><h2 style="font-size:15px">Recent</h2><span class="tag">${stats.history.length}</span></div>
        ${
          stats.history.length
            ? stats.history
                .slice(0, 10)
                .map(
                  (h) => `<div class="gain-row">
                    <span class="ico">${ICON.check}</span>
                    <div style="min-width:0">
                      <strong style="font-weight:600">${esc(h.order_number)}</strong>
                      <small class="hint" style="display:block">${dateOf(h.completed_at)}${
                        h.distance_m ? " · " + (h.distance_m / 1000).toFixed(1) + " km" : ""
                      }</small>
                    </div>
                    <strong style="margin-left:auto;color:var(--ok)">+${ugx(h.pay_ugx)}</strong>
                  </div>`
                )
                .join("")
            : `<div class="empty" style="margin-top:8px">No completed deliveries yet.</div>`
        }
      </div>
    </div>
    ${riderTabsHtml()}`;

  const btn = $("#cashBtn");
  if (btn) btn.addEventListener("click", () => openCashSheet(cash));
  connectWS([`rider:${me().id}`]);
  S.onWsMessage = (msg) => {
    if (msg.event && (msg.event.startsWith("order.") || msg.event.startsWith("cash."))) {
      clearTimeout(S._earnTimer);
      S._earnTimer = setTimeout(renderEarnings, 1500);
    }
  };
}


function legRow(kind, titleText, sub, right) {
  return `<div class="leg">
    <span class="dot ${kind}"></span>
    <div class="grow">
      <strong>${esc(titleText)}</strong>
      ${sub ? `<small>${esc(sub)}</small>` : ""}
    </div>
    ${right ? `<span class="hint" style="text-align:right">${right}</span>` : ""}
  </div>`;
}

function openCashSheet(cash) {
  const entries = cash.entries || [];
  openSheet(`
    <h2>Cash on hand</h2>
    <p class="hint">Cash you collected on delivery. Hand it to the branch and a staff member
      records the settlement — your balance only clears when they confirm.</p>
    <div class="cash-balance" style="margin:14px 0 6px">${ugx(cash.cash_on_hand_ugx)}</div>
    <h3 style="margin-top:20px">History</h3>
    ${
      entries.length
        ? entries
            .map(
              (e) => `<div class="cash-row">
                <span>${e.kind === "collected" ? "Collected" : "Settled"}${
                  e.order_id ? ` · order #${e.order_id}` : ""
                }<br><small class="hint">${dateOf(e.at)}${e.note ? " · " + esc(e.note) : ""}</small></span>
                <strong style="color:${e.kind === "collected" ? "var(--accent)" : "var(--ok)"}">
                  ${e.kind === "collected" ? "+" : "−"}${ugx(e.amount_ugx)}
                </strong>
              </div>`
            )
            .join("")
        : `<div class="empty">No cash movements yet.</div>`
    }`);
}

/** Reverse-geocode a dropped pin into an address suggestion the owner can edit.
 * Only fills the field while it is empty or still holds a suggestion. */
async function geocodeBranchAddress(lat, lon) {
  const form = $("#branchForm");
  if (!form || !form.address) return;
  const field = form.address;
  if (field.value && !field.dataset.auto) return;
  try {
    const res = await fetch(
      `https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat=${lat}&lon=${lon}&zoom=17`,
      { signal: AbortSignal.timeout(6000), headers: { Accept: "application/json" } }
    );
    const data = await res.json();
    if (data && data.display_name) {
      field.value = data.display_name.split(",").slice(0, 3).join(",").trim();
      field.dataset.auto = "1";
    }
  } catch { /* offline: the owner types the address */ }
}

/* ---------- branch live fleet ---------- */
/** Live map of the branch: each rider's last GPS fix and every drop in flight.
 * `rider.location` events move the markers without reloading the board. */
async function paintFleet(branchId) {
  const el = document.getElementById("fleetMap");
  try {
    const data = await api(`/branches/${branchId}/fleet-map`);
    // The map element only exists on the fleet tab. The rider list and the
    // free-rider set are still refreshed for the riders tab and dispatch pool.
    if (el && !document.getElementById("fleetMap")) return;

    if (!S.fleet || S.fleet.branchId !== branchId) {
      const b = S.branches.find((x) => x.id === branchId);
      const center = data.branch.latitude != null
        ? [data.branch.latitude, data.branch.longitude]
        : b ? [b.latitude, b.longitude] : [0.3476, 32.5825];
      S.fleet = { branchId, map: null, riders: {}, drops: {}, branchMark: null };
      if (el) {
        await ensureLeaflet().catch(() => {});
        const map = makeMap("fleetMap", center, 13);
        S.fleet.map = map;
        if (map && data.branch.latitude != null) {
          S.fleet.branchMark = marker(map, [data.branch.latitude, data.branch.longitude],
            "branch", "S", data.branch.name || "Branch");
        }
      }
    }
    const fleet = S.fleet;
    fleet.last = data;
    // who is free right now — the riders tab and dispatch pool read this
    fleet.freeIds = new Set(data.riders.filter((r) => r.is_on_duty && !r.busy).map((r) => r.user_id));
    fleet.ridersList = data.riders;

    // riders
    const seen = new Set();
    data.riders.forEach((r) => {
      if (r.latitude == null) return;
      seen.add(r.user_id);
      const pos = [r.latitude, r.longitude];
      const label = (r.name || "R").trim().charAt(0).toUpperCase();
      if (fleet.riders[r.user_id]) {
        fleet.riders[r.user_id].setLatLng(pos);
      } else if (fleet.map) {
        fleet.riders[r.user_id] = marker(fleet.map, pos, "rider", label,
          `${r.name}${r.busy ? " · on a delivery" : " · free"}${r.stale ? " · GPS stale" : ""}`);
      }
    });
    Object.keys(fleet.riders).forEach((id) => {
      if (!seen.has(Number(id)) && fleet.map) {
        fleet.map.removeLayer(fleet.riders[id]);
        delete fleet.riders[id];
      }
    });

    // drops
    data.drops.forEach((d) => {
      if (d.latitude == null) return;
      const pos = [d.latitude, d.longitude];
      if (fleet.drops[d.order_id]) fleet.drops[d.order_id].setLatLng(pos);
      else if (fleet.map) {
        fleet.drops[d.order_id] = marker(fleet.map, pos, "drop", "D",
          `${d.order_number} · ${d.address || ""}`);
      }
    });

    const byOrder = {};
    data.drops.forEach((d) => { byOrder[d.order_id] = d; });

    const list = document.getElementById("fleetList");
    if (list) {
      list.innerHTML = data.riders.length
        ? data.riders
            .map((r) => {
              const cls = !r.is_on_duty ? "" : r.busy ? "busy" : "live";
              const where = r.latitude == null
                ? "no GPS fix"
                : r.stale
                  ? `GPS ${r.age_seconds == null ? "missing" : r.age_seconds + "s old"}`
                  : `GPS ${r.age_seconds}s ago`;
              const drop = r.order_id != null ? byOrder[r.order_id] : null;
              const left = drop && drop.remaining_m != null
                ? ` · ${km(drop.remaining_m)} to go` : "";
              return `<div class="fleet-row">
                <span class="dot ${cls}"></span>
                <div class="grow">
                  <strong>${esc(r.name)}</strong>
                  <small>${r.busy ? "on a delivery" + left : r.is_on_duty ? "free" : "off duty"} · ${where}</small>
                </div>
                <span class="tag ${r.is_on_duty ? (r.busy ? "warn" : "open") : ""}">${
                  r.is_on_duty ? (r.busy ? "on delivery" : "free") : "off duty"
                }</span>
              </div>`;
            })
            .join("")
        : `<div class="empty">No riders registered to this branch yet.</div>`;
    }

    // drops still in flight, with the distance left from the rider's last fix
    const dropsEl = document.getElementById("fleetDrops");
    if (dropsEl) {
      dropsEl.innerHTML = data.drops.length
        ? data.drops
            .map((d) => {
              const left = d.remaining_m != null
                ? `<strong>${km(d.remaining_m)} left</strong>`
                : `<strong>distance unknown</strong>`;
              const total = d.distance_m != null ? ` of ${km(d.distance_m)}` : "";
              return `<div class="fleet-row">
                <span class="dot ${d.status === "out_for_delivery" ? "busy" : "busy"}"></span>
                <div class="grow">
                  <strong>${esc(d.order_number)} · ${esc(title(d.status))}</strong>
                  <small>${esc(d.address || "Drop-off")} · ${left}${total}</small>
                </div>
              </div>`;
            })
            .join("")
        : `<div class="empty">No drops in flight.</div>`;
    }
  } catch (e) {
    const list = document.getElementById("fleetList");
    if (list) list.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

/* ---------- owner: menu editor ---------- */
/** Everything the owner needs to run a menu: categories, dishes, photos, prices. */
async function drawMenuEditor() {
  const host = $("#menuEditor");
  if (!host || !S.branchId) return;
  const branch = S.branches.find((b) => b.id === S.branchId);
  const title = $("#menuEditorTitle");
  if (title) title.textContent = branch ? branch.name : "Menu";

  let data;
  try {
    data = await api(`/branches/${S.branchId}/menu`);
  } catch (e) {
    host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  S.menuCats = data.categories || [];
  const total = S.menuCats.reduce((n, c) => n + c.products.length, 0);

  host.innerHTML = total
    ? S.menuCats
        .map(
          (c) => `<div class="menu-cat">
            <div class="menu-cat-head">
              <strong>${esc(c.name)}</strong>
              <small>${c.products.length} ${c.products.length === 1 ? "dish" : "dishes"}</small>
              <button class="btn ghost small" data-cat-rename="${c.id}">Rename</button>
            </div>
            <div class="dish-grid">
              ${
                c.products
                  .map(
                    (p) => `<div class="dish-card">
                      <div class="dish-thumb">${
                        p.image_url
                          ? `<img src="${esc(p.image_url)}" alt="${esc(p.name)}" loading="lazy">`
                          : DISH_ICON
                      }</div>
                      <div class="dish-body">
                        <strong>${esc(p.name)} ${p.discount_percent ? `<span class="tag sale">-${p.discount_percent}%</span>` : ""}</strong>
                        <small>${
                          p.discount_percent
                            ? `<s>${ugx(p.list_price_ugx)}</s> ${ugx(p.price_ugx)}${p.available ? "" : " · sold out"}`
                            : `${ugx(p.price_ugx)}${p.available ? "" : " · sold out"}`
                        }</small>
                      </div>
                      <div class="dish-actions">
                        <button class="btn ghost small" data-dish-edit="${p.id}">Edit</button>
                        <button class="btn ghost small" data-dish-del="${p.id}">Remove</button>
                      </div>
                    </div>`
                  )
                  .join("") || `<div class="empty">Nothing in this category yet.</div>`
              }
            </div>
          </div>`
        )
        .join("")
    : `<div class="empty">This branch has no dishes yet — add a category, then a dish.</div>`;

  host.querySelectorAll("[data-dish-edit]").forEach((b) =>
    b.addEventListener("click", () => {
      const id = Number(b.dataset.dishEdit);
      const product = S.menuCats.flatMap((c) => c.products).find((p) => p.id === id);
      openDishSheet(product || null);
    })
  );
  host.querySelectorAll("[data-dish-del]").forEach((b) =>
    b.addEventListener("click", async () => {
      const card = b.closest(".dish-card");
      const name = card?.querySelector("strong")?.textContent || "this dish";
      const ok = await confirmDialog({
        title: "Remove this dish?",
        body: `${name} stops being listed at this branch right away. Past orders keep their history.`,
        confirm: "Remove dish",
        danger: true,
      });
      if (!ok) return;
      b.disabled = true;
      try {
        await api(`/branches/${S.branchId}/products/${b.dataset.dishDel}`, { method: "DELETE" });
        toast("Dish removed from the menu");
        drawMenuEditor();
      } catch (e) {
        toast(e.message, true);
        b.disabled = false;
      }
    })
  );
  host.querySelectorAll("[data-cat-rename]").forEach((b) =>
    b.addEventListener("click", () => {
      const cat = S.menuCats.find((c) => c.id === Number(b.dataset.catRename));
      openCategorySheet(cat || null);
    })
  );
}

/** Photo picker: uploads immediately, then the form carries the returned URL. */
function wireDishUpload(currentUrl) {
  const input = $("#dishFile");
  const box = $("#dishPreview");
  const clearBtn = $("#dishPhotoClear");
  let url = currentUrl || null;
  const showClear = (on) => { if (clearBtn) clearBtn.style.display = on ? "inline-flex" : "none"; };
  if (box && url) box.innerHTML = `<img src="${esc(url)}" alt="dish photo" />`;
  showClear(!!url);
  if (!input) return () => url;

  input.addEventListener("change", async () => {
    const file = input.files && input.files[0];
    if (!file) return;
    box.innerHTML = `<span class="uploading">Uploading…</span>`;
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await fetch(`${API}/uploads`, {
        method: "POST",
        headers: S.auth?.access_token ? { Authorization: `Bearer ${S.auth.access_token}` } : {},
        body: fd,
      });
      const body = await res.json().catch(() => null);
      if (!res.ok) throw new Error(body?.error?.message || "Upload failed");
      url = body.url;
      box.innerHTML = `<img src="${esc(url)}" alt="dish photo" />`;
      showClear(true);
      toast("Photo uploaded");
    } catch (e) {
      box.innerHTML = `<span class="hint">No photo</span>`;
      toast(e.message, true);
    }
  });

  if (clearBtn) clearBtn.addEventListener("click", () => {
    url = null;
    box.innerHTML = `<span class="hint">No photo</span>`;
    input.value = "";
    showClear(false);
  });
  return () => url;
}

function openDishSheet(product) {
  const cats = S.menuCats || [];
  const editing = !!product;
  openSheet(`
    <h2>${editing ? "Edit dish" : "New dish"}</h2>
    <div style="display:flex;gap:4px;margin:12px 0;border-bottom:1px solid var(--line);padding-bottom:8px">
      <button class="btn small ghost active-tab" type="button" id="tabBasic" style="background:var(--accent-soft);color:var(--accent)">1. Basic &amp; Media</button>
      <button class="btn small ghost" type="button" id="tabPrice">2. Pricing &amp; Stock</button>
      <button class="btn small ghost" type="button" id="tabAdvanced">3. Options &amp; Settings</button>
    </div>
    <form id="dishForm">
      <div id="secBasic">
        <label class="uploader" for="dishFile">
          <div class="dish-preview" id="dishPreview">${
            product && product.image_url
              ? `<img src="${esc(product.image_url)}" alt="dish photo" />`
              : `<span class="hint">No photo</span>`
          }</div>
          <span class="uploader-hint">Tap to upload a photo · JPG, PNG or WEBP · max 5 MB</span>
          <input type="file" id="dishFile" accept="image/*" hidden />
        </label>
        <button class="btn ghost small" type="button" id="dishPhotoClear"
          style="display:${product && product.image_url ? "inline-flex" : "none"};margin-bottom:10px">Remove photo</button>
        <div class="field"><label>Dish Name *</label>
          <input name="name" value="${esc(product?.name || "")}" placeholder="Chicken Shawarma" required /></div>
        <div class="field"><label>Category *</label>
          <select name="category_id">
            ${cats
              .map(
                (c) => `<option value="${c.id}" ${
                  product && product.category_id === c.id ? "selected" : ""
                }>${esc(c.name)}</option>`
              )
              .join("")}
          </select></div>
        <div class="field"><label>Description</label>
          <textarea name="description" rows="2" placeholder="What makes this dish special?">${esc(
            product?.description || ""
          )}</textarea></div>
      </div>

      <div id="secPrice" hidden>
        <div class="field"><label>Selling Price (UGX) *</label>
          <input name="price_ugx" type="number" min="100" step="100" value="${
            product ? (product.list_price_ugx ?? product.price_ugx) : ""
          }" placeholder="25000" required /></div>
        <div class="field"><label>Discount % off this dish</label>
          <input name="discount_percent" type="number" min="0" max="90" step="1" value="${
            product?.discount_percent || 0
          }" placeholder="0" />
          <p class="hint" style="margin-top:4px">0 = no sale. The customer sees the old price struck through and the new price on the menu.</p></div>
        <div class="field"><label>Discount ends (optional)</label>
          <input name="discount_ends_at" type="date" value="${
            product?.discount_ends_at ? String(product.discount_ends_at).slice(0, 10) : ""
          }" /></div>
        <div class="field"><label>Display Position Order</label>
          <input name="position" type="number" value="${product?.position || 0}" placeholder="0" /></div>
        <label class="check" style="margin-top:14px"><input type="checkbox" name="available" ${
          !product || product.available ? "checked" : ""
        } /> Available for ordering now</label>
      </div>

      <div id="secAdvanced" hidden>
        <div class="card tight" style="margin-bottom:12px">
          <div style="font-size:13px;font-weight:700;margin-bottom:4px">Customization &amp; Option Groups</div>
          <div style="font-size:12px;color:var(--muted)">Option groups (sides, toppings, drink options) are configured under the main menu editor for this product.</div>
        </div>
        <label class="check"><input type="checkbox" name="is_active" ${
          !product || product.is_active !== false ? "checked" : ""
        } /> Product active in catalog</label>
      </div>

      <button class="btn ember wide" type="submit" style="margin-top:16px">${
        editing ? "Save changes" : "Add to menu"
      }</button>
    </form>`);

  const tBasic = $("#tabBasic");
  const tPrice = $("#tabPrice");
  const tAdv = $("#tabAdvanced");
  const sBasic = $("#secBasic");
  const sPrice = $("#secPrice");
  const sAdv = $("#secAdvanced");

  const switchTab = (activeTab, activeSec) => {
    [tBasic, tPrice, tAdv].forEach((t) => { t.style.background = ""; t.style.color = ""; });
    [sBasic, sPrice, sAdv].forEach((s) => { s.hidden = true; });
    activeTab.style.background = "var(--accent-soft)";
    activeTab.style.color = "var(--accent)";
    activeSec.hidden = false;
  };

  tBasic.onclick = () => switchTab(tBasic, sBasic);
  tPrice.onclick = () => switchTab(tPrice, sPrice);
  tAdv.onclick = () => switchTab(tAdv, sAdv);

  const getUrl = wireDishUpload(product?.image_url || null);

  $("#dishForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = new FormData(ev.target);
    const discountPct = Math.max(0, Math.min(90, Number(f.get("discount_percent") || 0)));
    const discountEnd = String(f.get("discount_ends_at") || "");
    const body = {
      name: String(f.get("name") || "").trim(),
      description: String(f.get("description") || "").trim() || null,
      price_ugx: Number(f.get("price_ugx")),
      category_id: f.get("category_id") ? Number(f.get("category_id")) : null,
      image_url: getUrl(),
      position: product?.position || 0,
      is_active: true,
      discount_percent: discountPct,
      discount_ends_at: discountPct && discountEnd ? new Date(discountEnd + "T23:59:59").toISOString() : null,
    };
    // inline validation: the field that needs attention is marked, not just a toast
    const form = ev.target;
    const mark = (name, bad, message) => {
      const field = form.querySelector(`[name=${name}]`)?.closest(".field");
      if (!field) return;
      field.classList.toggle("has-error", bad);
      let note = field.querySelector(".error-text");
      if (bad && !note) {
        note = document.createElement("div");
        note.className = "error-text";
        field.appendChild(note);
      }
      if (note) note.textContent = bad ? message : "";
      if (!bad && note) note.remove();
    };
    mark("name", !body.name, "Give the dish a name");
    mark("price_ugx", !body.price_ugx || body.price_ugx <= 0, "Enter a price above zero");
    if (!body.name || !body.price_ugx || body.price_ugx <= 0) {
      form.querySelector(".has-error input")?.focus();
      toast("Check the highlighted fields", true);
      return;
    }
    try {
      let savedId = editing ? product.id : null;
      if (editing) {
        await api(`/branches/${S.branchId}/products/${product.id}`, { method: "PATCH", body });
      } else {
        const created = await api(`/branches/${S.branchId}/products`, { method: "POST", body });
        savedId = created.id;
      }
      // the checkbox is the branch-level availability, a separate table
      await api(`/branches/${S.branchId}/products/${savedId}/availability`, {
        method: "POST",
        body: { state: f.get("available") !== null ? "available" : "unavailable" },
      }).catch(() => {});
      closeSheet();
      toast(editing ? "Dish saved" : "Dish added to the menu");
      drawMenuEditor();
      drawDiscounts();
    } catch (e) { toast(e.message, true); }
  });
}

function openCategorySheet(category) {
  const editing = !!category;
  openSheet(`
    <h2>${editing ? "Rename category" : "New category"}</h2>
    <form id="catForm" style="margin-top:12px">
      <div class="field"><label>Name</label>
        <input name="name" value="${esc(category?.name || "")}" placeholder="Shawarma" required /></div>
      <button class="btn ember wide" type="submit">${editing ? "Save" : "Create category"}</button>
    </form>`);
  $("#catForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const name = String(new FormData(ev.target).get("name") || "").trim();
    if (!name) return;
    try {
      if (editing) {
        await api(`/branches/${S.branchId}/categories/${category.id}`, { method: "PATCH", body: { name } });
      } else {
        await api(`/branches/${S.branchId}/categories`, { method: "POST", body: { name } });
      }
      closeSheet();
      toast(editing ? "Category renamed" : "Category created");
      drawMenuEditor();
    } catch (e) { toast(e.message, true); }
  });
}

/* ---------- owner: storefront carousel ---------- */
async function drawSlides() {
  const host = $("#slideList");
  if (!host) return;
  let slides = [];
  try {
    slides = await api("/hero-slides/all");
  } catch (e) {
    host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  S.slides = slides;
  host.innerHTML = slides.length
    ? `<div class="rows">${slides
        .map(
          (sl) => `<div class="row-card">
            <div class="row-main">
              <strong>${esc(sl.title)} ${sl.badge ? `<span class="tag warn">${esc(sl.badge)}</span>` : ""}
                ${sl.is_active ? "" : '<span class="tag">hidden</span>'}</strong>
              <small>${sl.product ? esc(sl.product.name) + " · " + ugx(sl.product.price_ugx) : "no product linked"}
                · ${sl.branch_id ? esc((S.branches.find((b) => b.id === sl.branch_id) || {}).name || "one branch") : "all branches"}
                · position ${sl.sort}</small>
            </div>
            <div style="display:flex;gap:6px">
              <button class="btn ghost small" data-slide-toggle="${sl.id}">${sl.is_active ? "Hide" : "Show"}</button>
              <button class="btn ghost small" data-slide-del="${sl.id}">Delete</button>
            </div>
          </div>`
        )
        .join("")}</div>`
    : `<div class="empty">No slides yet — the storefront shows no carousel until you add one.</div>`;

  host.querySelectorAll("[data-slide-toggle]").forEach((b) =>
    b.addEventListener("click", async () => {
      const sl = S.slides.find((x) => x.id === Number(b.dataset.slideToggle));
      try {
        await api(`/hero-slides/${sl.id}`, { method: "PATCH", body: { is_active: !sl.is_active } });
        drawSlides();
      } catch (e) { toast(e.message, true); }
    })
  );
  host.querySelectorAll("[data-slide-del]").forEach((b) =>
    b.addEventListener("click", async () => {
      const ok = await confirmDialog({
        title: "Delete this slide?",
        body: "It disappears from the storefront carousel immediately.",
        confirm: "Delete slide",
        danger: true,
      });
      if (!ok) return;
      try {
        await api(`/hero-slides/${b.dataset.slideDel}`, { method: "DELETE" });
        toast("Slide removed");
        drawSlides();
      } catch (e) { toast(e.message, true); }
    })
  );
}

async function openSlideSheet() {
  let products = [];
  try {
    const menu = await api(`/branches/${S.branchId}/menu`);
    products = (menu.categories || []).flatMap((c) => c.products);
  } catch { /* the select just stays empty */ }

  openSheet(`
    <h2>New carousel slide</h2>
    <p class="hint">Slides greet customers on the home page. Link a product so the price and
      photo stay truthful, and write the line you want them to read.</p>
    <form id="slideForm" style="margin-top:14px">
      <div class="field"><label>Headline</label><input name="title" required maxlength="120" placeholder="Chicken Shawarma" /></div>
      <div class="field"><label>One line</label><input name="blurb" maxlength="240" placeholder="Charcoal-grilled, wrapped to order." /></div>
      <div class="field"><label>Badge</label><input name="badge" maxlength="40" placeholder="Bestseller / 20% off" /></div>
      <div class="field"><label>Product (optional)</label>
        <select name="product_id">
          <option value="">— no product —</option>
          ${products.map((p) => `<option value="${p.id}">${esc(p.name)} · ${ugx(p.price_ugx)}</option>`).join("")}
        </select>
      </div>
      <div class="field"><label>Show on</label>
        <select name="branch_id">
          <option value="">All branches</option>
          ${S.branches.map((b) => `<option value="${b.id}" ${b.id === S.branchId ? "selected" : ""}>${esc(b.name)}</option>`).join("")}
        </select>
      </div>
      <div class="field"><label>Position</label><input name="sort" type="number" value="0" /></div>
      <button class="btn ember wide" type="submit">Add slide</button>
    </form>`);

  $("#slideForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = new FormData(ev.target);
    try {
      await api("/hero-slides", {
        method: "POST",
        body: {
          title: f.get("title"),
          blurb: f.get("blurb") || null,
          badge: f.get("badge") || null,
          product_id: f.get("product_id") ? Number(f.get("product_id")) : null,
          branch_id: f.get("branch_id") ? Number(f.get("branch_id")) : null,
          sort: Number(f.get("sort") || 0),
        },
      });
      closeSheet();
      toast("Slide added");
      drawSlides();
    } catch (e) { toast(e.message, true); }
  });
}

/* ---------- owner ---------- */
/** Owner-only: the accountability trail written by orders, dispatch and admin. */
async function loadOwnerAudit() {
  const host = $("#auditLog");
  if (!host) return;
  const branch = $("#auditBranch") ? $("#auditBranch").value : "";
  const params = new URLSearchParams({ limit: "50" });
  if (branch) params.set("branch_id", branch);
  try {
    const rows = await api(`/admin/audit?${params.toString()}`);
    if (!rows.length) {
      host.innerHTML = `<div class="empty">No recorded actions yet.</div>`;
      return;
    }
    host.innerHTML = `<div class="audit-list">${rows
      .map((a) => {
        const branchName = S.branches.find((b) => b.id === a.branch_id)?.name || "all branches";
        const detail = a.detail
          ? Object.entries(a.detail)
              .filter(([, v]) => v !== null && v !== undefined && v !== "")
              .map(([k, v]) => `${k}: ${v}`)
              .join(" · ")
          : "";
        return `<div class="audit-row">
          <div class="audit-who">
            <strong>${esc(a.actor_name || a.actor_role)}</strong>
            <small>${esc(title(a.actor_role))}</small>
          </div>
          <div class="audit-what">
            <code>${esc(a.action)}</code>
            <small>${esc(a.entity)}${a.entity_id ? " #" + esc(a.entity_id) : ""} · ${esc(branchName)}${detail ? " · " + esc(detail) : ""}</small>
          </div>
          <div class="audit-when">${timeOf(a.at)}</div>
        </div>`;
      })
      .join("")}</div>`;
  } catch (e) {
    host.innerHTML = errorState(e.message);
  }
}

/* ---------- owner console ---------- */
/** Six workspaces instead of one long wall of cards, so nothing collides. */
const OWNER_TABS = [
  { key: "overview", label: "Overview" },
  { key: "branches", label: "Branches" },
  { key: "menu", label: "Menu" },
  { key: "promos", label: "Promos" },
  { key: "riders", label: "Riders" },
  { key: "support", label: "Customer care" },
  { key: "reports", label: "Reports" },
];

/** 4.6 → ★★★★★-style glyphs, used on dish cards and review rows. */
function ratingStars(avg) {
  const n = Math.max(0, Math.min(5, Math.round(Number(avg) || 0)));
  return "★★★★★".slice(0, n) + "☆☆☆☆☆".slice(0, 5 - n);
}

async function renderAdmin() {
  const stage = view();
  stage.className = "view";
  const tab = OWNER_TABS.some((t) => t.key === S.ownerTab) ? S.ownerTab : "overview";
  S.ownerTab = tab;

  stage.innerHTML = `
    <div class="page-head">
      <div>
        <h1>Owner console</h1>
        <p class="sub">${esc(me()?.full_name || "Owner")} · every part of the business has its own section.</p>
      </div>
      <div class="page-actions">
        <button class="btn ghost small" id="ownerRefresh">Refresh</button>
      </div>
    </div>
    ${segHtml("ownerTabs", OWNER_TABS, tab)}
    <div class="seg-panel panel-in" id="ownerBody">${skeletonCards(3)}</div>`;

  $("#ownerTabs").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-tab]");
    if (!btn || btn.dataset.tab === S.ownerTab) return;
    S.ownerTab = btn.dataset.tab;
    $("#ownerTabs").querySelectorAll("[data-tab]").forEach((b) => {
      const on = b.dataset.tab === S.ownerTab;
      b.classList.toggle("on", on);
      b.setAttribute("aria-selected", String(on));
    });
    paintOwner();
  });
  $("#ownerRefresh").addEventListener("click", () => paintOwner());

  try {
    S.branches = await api("/branches");
    paintChrome();
  } catch {
    /* keep the cached branch list; the section will show the error */
  }

  paintOwner();
  connectWS([...S.branches.map((b) => `branch:${b.id}`), `user:${me()?.id}`]);
  let pending = null;
  S.onWsMessage = (msg) => {
    if (msg.event === "support.opened" || msg.event === "support.message") toast("New customer-care message");
    clearTimeout(pending);
    pending = setTimeout(paintOwner, 900);
  };
}

async function paintOwner() {
  const host = $("#ownerBody");
  if (!host) return;
  host.classList.remove("panel-in");
  void host.offsetWidth;
  host.classList.add("panel-in");
  host.innerHTML = skeletonRows(3);
  const paint = {
    overview: ownerOverview,
    branches: ownerBranches,
    menu: ownerMenu,
    promos: ownerPromos,
    riders: ownerRiders,
    support: ownerSupport,
    reports: ownerReports,
  }[S.ownerTab] || ownerOverview;
  try {
    await paint(host);
  } catch (e) {
    host.innerHTML = errorState(e.message, `<p style="margin-top:10px"><button class="btn ghost small" onclick="paintOwner()">Retry</button></p>`);
  }
}
window.paintOwner = paintOwner;

/* ---- overview ------------------------------------------------------------ */
async function ownerOverview(host) {
  const [summary, orders, tickets] = await Promise.all([
    api("/reports/summary?days=30"),
    api("/orders").catch(() => []),
    api("/support/tickets/all").catch(() => []),
  ]);
  const active = orders.filter((o) => ["placed", "accepted", "preparing", "ready", "out_for_delivery"].includes(o.status));
  const late = active.filter((o) => o.status !== "out_for_delivery" && Date.now() - new Date(o.placed_at || 0) > 45 * 60000);
  const openTickets = tickets.filter((t) => !["resolved", "closed"].includes(t.state));
  const branchName = (id) => S.branches.find((b) => b.id === id)?.name || `Branch ${id}`;

  host.innerHTML = `
    <div class="ops-strip">
      <div class="ops-pill ok"><strong>${ugx(summary.paid_revenue_ugx)}</strong><span>verified revenue · 30d</span></div>
      <div class="ops-pill"><strong>${summary.orders}</strong><span>orders · 30d</span></div>
      <div class="ops-pill ${active.length ? "warn" : "ok"}"><strong>${active.length}</strong><span>orders in flight</span></div>
      <div class="ops-pill ${late.length ? "bad" : "ok"}"><strong>${late.length}</strong><span>running late</span></div>
      <div class="ops-pill ${openTickets.length ? "warn" : "ok"}"><strong>${openTickets.length}</strong><span>open care tickets</span></div>
    </div>

    <div class="owner-split">
      <div class="panel">
        <div class="panel-head">
          <h2 style="font-size:15px">Needs attention</h2>
          <a class="btn ghost small" href="#/staff">Open kitchen board</a>
        </div>
        <div class="rows">
          ${
            active.slice(0, 6)
              .map(
                (o) => `<div class="row-card">
                  <div class="row-main">
                    <strong>${esc(o.order_number)} · ${esc(branchName(o.branch_id))}</strong>
                    <small>${title(o.status)} · ${ugx(o.total_ugx)} · ${dateOf(o.placed_at)}</small>
                  </div>
                  <span class="tag ${o.status === "placed" ? "warn" : "open"}">${title(o.status)}</span>
                </div>`
              )
              .join("") || emptyState({ title: "Nothing in flight", body: "New orders land here the moment they are placed." })
          }
        </div>
      </div>

      <div class="panel">
        <div class="panel-head">
          <h2 style="font-size:15px">Top sellers · 30d</h2>
          <a class="btn ghost small" href="#/admin" onclick="S.ownerTab='reports';paintOwner();return false">All reports</a>
        </div>
        <div class="rows">
          ${
            Object.entries(summary.top_products || {})
              .slice(0, 7)
              .map(
                ([name, qty]) => `<div class="row-card tight">
                  <div class="row-main"><strong>${esc(name)}</strong></div>
                  <span>${qty} sold</span>
                </div>`
              )
              .join("") || `<div class="empty">No sales in this window yet.</div>`
          }
        </div>
      </div>
    </div>

    <div class="panel" style="margin-top:18px">
      <div class="panel-head">
        <h2 style="font-size:15px">Recent actions</h2>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <select id="auditBranch" class="input" style="max-width:210px" aria-label="Filter activity by branch">
            <option value="">All branches</option>
            ${S.branches.map((b) => `<option value="${b.id}">${esc(b.name)}</option>`).join("")}
          </select>
          <button class="btn ghost small" id="auditRefresh">Refresh</button>
        </div>
      </div>
      <div id="auditLog">${skeletonRows(3)}</div>
    </div>`;

  loadOwnerAudit();
  const auditBranch = $("#auditBranch");
  if (auditBranch) auditBranch.addEventListener("change", loadOwnerAudit);
  const auditRefresh = $("#auditRefresh");
  if (auditRefresh) auditRefresh.addEventListener("click", loadOwnerAudit);
}

/* ---- branches ------------------------------------------------------------ */
async function ownerBranches(host) {
  host.innerHTML = `
    <div class="panel">
      <div class="panel-head"><h2 style="font-size:15px">Branches</h2><span class="hint">${S.branches.length} kitchens</span></div>
      <div class="rows">
        ${S.branches
          .map(
            (b) => `<div class="row-card">
              <div class="row-main">
                <strong>${esc(b.name)}</strong>
                <small>${esc(b.address)} · ${b.latitude.toFixed(4)}, ${b.longitude.toFixed(4)} (${title(b.coordinate_source)})
                  · ${esc(hoursSummary(b))}</small>
              </div>
              <div class="row-actions">
                <span class="tag ${b.orderable ? "open" : "closed"}">${title(b.effective_state)}</span>
                <button class="btn ghost small" data-bstate="${b.id}:open">Open</button>
                <button class="btn ghost small" data-bstate="${b.id}:paused">Pause</button>
                <button class="btn ghost small" data-bstate="${b.id}:emergency_closed">Close</button>
                <button class="btn ghost small" onclick="openHoursSheet(${b.id})">Hours</button>
              </div>
            </div>`
          )
          .join("")}
      </div>
    </div>

    <div class="owner-split" style="margin-top:18px">
      <form class="card" id="branchForm">
        <h2 style="font-size:16px;margin-top:0">Add a branch</h2>
        <div class="field"><label>Code</label><input name="code" placeholder="ntinda" required /></div>
        <div class="field"><label>Name</label><input name="name" placeholder="Meza &amp; Salt Ntinda" required /></div>
        <div class="field"><label>Phone</label><input name="phone" placeholder="07xxxxxxxx" /></div>
        <div class="field"><label>Address</label><input name="address" placeholder="Ntinda Complex, Kampala" required /></div>
        <div class="field">
          <label>Location — drag the pin (or tap the map)</label>
          <div id="branchPickMap" class="map thumb-map" style="height:240px"></div>
          <input type="hidden" name="latitude" value="0.3476" />
          <input type="hidden" name="longitude" value="32.5825" />
          <p class="hint" id="pickCoords" style="margin-top:6px">0.34760, 32.58250</p>
        </div>
        <button class="btn ember" type="submit">Create branch</button>
      </form>

      <form class="card" id="userForm">
        <h2 style="font-size:16px;margin-top:0">Add a team member</h2>
        <p class="hint">Cashiers and managers only see their own branch. Riders are added in the Riders section.</p>
        <div class="field"><label>Full name</label><input name="full_name" required /></div>
        <div class="field"><label>Email</label><input name="email" type="email" required /></div>
        <div class="field"><label>Temp password</label><input name="password" value="Password1!" required /></div>
        <div class="field"><label>Role</label>
          <select name="role">
            <option value="branch_staff">Cashier</option>
            <option value="branch_manager">Branch manager</option>
          </select>
        </div>
        <div class="field"><label>Branch</label>
          <select name="branch_id">${S.branches.map((b) => `<option value="${b.id}">${esc(b.name)}</option>`).join("")}</select>
        </div>
        <button class="btn ember wide" type="submit">Create account</button>
      </form>
    </div>`;

  host.querySelectorAll("[data-bstate]").forEach((b) =>
    b.addEventListener("click", async () => {
      const [id, st] = b.dataset.bstate.split(":");
      try {
        await api(`/branches/${id}/state`, {
          method: "POST",
          body: { state: st, reason: st === "open" ? null : "Set by owner" },
        });
        toast("Branch updated");
        S.branches = await api("/branches");
        paintChrome();
        paintOwner();
      } catch (e) {
        toast(e.message, true);
      }
    })
  );

  // Drag-and-pin branch location. The hidden inputs keep the form contract.
  if ($("#branchPickMap")) {
    const start = [0.3476, 32.5825];
    await ensureLeaflet().catch(() => {});
    const pMap = makeMap("branchPickMap", start, 14);
    const pin = pMap ? marker(pMap, start, "branch", "S", "New branch") : null;
    const setPin = (lat, lon, geocode) => {
      if (pin) pin.setLatLng([lat, lon]);
      const f = $("#branchForm");
      if (!f) return;
      f.latitude.value = lat.toFixed(6);
      f.longitude.value = lon.toFixed(6);
      $("#pickCoords").textContent = `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
      if (geocode) geocodeBranchAddress(lat, lon);
    };
    if (pMap) {
      pMap.on("click", (ev) => setPin(ev.latlng.lat, ev.latlng.lng, true));
      if (pin) {
        pin.dragging.enable();
        pin.on("dragend", () => {
          const p = pin.getLatLng();
          setPin(p.lat, p.lng, true);
        });
      }
    }
    const addr = $("#branchForm")?.address;
    if (addr) addr.addEventListener("input", () => { delete addr.dataset.auto; });
  }

  const branchForm = $("#branchForm");
  if (branchForm)
    branchForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const f = new FormData(ev.target);
      try {
        const b = await api("/branches", {
          method: "POST",
          body: {
            code: String(f.get("code")).toLowerCase().replace(/\s+/g, "-"),
            name: f.get("name"), address: f.get("address"), phone: f.get("phone") || null,
            latitude: Number(f.get("latitude")), longitude: Number(f.get("longitude")),
            coordinate_source: "field_verified",
          },
        });
        toast(`${b.name} created`);
        S.branches = await api("/branches");
        paintChrome();
        paintOwner();
      } catch (e) {
        toast(e.message, true);
      }
    });

  const userForm = $("#userForm");
  if (userForm)
    userForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const f = new FormData(ev.target);
      try {
        await api("/admin/users", {
          method: "POST",
          body: {
            email: f.get("email"), full_name: f.get("full_name"),
            password: f.get("password"), role: String(f.get("role")),
            branch_id: Number(f.get("branch_id")),
          },
        });
        toast(`${f.get("full_name")} can now sign in`);
        ev.target.reset();
      } catch (e) {
        toast(e.message, true);
      }
    });
}

/* ---- menu ---------------------------------------------------------------- */
async function ownerMenu(host) {
  const branch = S.branches.find((b) => b.id === S.branchId) || S.branches[0] || null;
  host.innerHTML = `
    <div class="panel">
      <div class="panel-head">
        <div>
          <h2 style="font-size:15px">Menu editor</h2>
          <p class="hint" style="margin:4px 0 0">Dishes, photos and prices for
            <strong>${esc(branch?.name || "the selected branch")}</strong> — switch the branch in the header to edit another kitchen.</p>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn ghost small" id="catAdd">+ Category</button>
          <button class="btn ember small" id="dishAdd">+ Dish</button>
        </div>
      </div>
      <div id="menuEditor">${skeletonCards(3)}</div>
    </div>

    <div class="panel" style="margin-top:18px">
      <div class="panel-head">
        <div>
          <h2 style="font-size:15px">Discounts</h2>
          <p class="hint" style="margin:4px 0 0">Dishes on sale right now. Set or change a discount from any dish's
            <strong>Pricing &amp; Stock</strong> tab — customers see the old price struck through.</p>
        </div>
        <button class="btn ghost small" id="discountAdd">+ New discount</button>
      </div>
      <div id="discountList">${skeletonRows(2)}</div>
    </div>

    <div class="panel" style="margin-top:18px">
      <div class="panel-head">
        <div>
          <h2 style="font-size:15px">Storefront carousel</h2>
          <p class="hint" style="margin:4px 0 0">The first thing a customer sees. Slides rotate left to right.</p>
        </div>
        <button class="btn ember small" id="slideAdd">+ New slide</button>
      </div>
      <div id="slideList">${skeletonRows(2)}</div>
    </div>`;

  const dishAdd = $("#dishAdd");
  if (dishAdd) dishAdd.addEventListener("click", () => openDishSheet(null));
  const catAdd = $("#catAdd");
  if (catAdd) catAdd.addEventListener("click", openCategorySheet);
  const slideAdd = $("#slideAdd");
  if (slideAdd) slideAdd.addEventListener("click", openSlideSheet);
  const discountAdd = $("#discountAdd");
  if (discountAdd)
    discountAdd.addEventListener("click", () => {
      const first = (S.menuCats || []).flatMap((c) => c.products)[0];
      if (!first) return toast("Add a dish to the menu first", true);
      openDishSheet(first);
    });
  drawMenuEditor();
  drawDiscounts();
  drawSlides();
}

/** Every dish currently on sale at this branch, with a one-tap way to end it. */
async function drawDiscounts() {
  const host = $("#discountList");
  if (!host || !S.branchId) return;
  let sale = [];
  try {
    const data = await api(`/branches/${S.branchId}/menu`);
    sale = (data.categories || []).flatMap((c) => c.products).filter((p) => p.discount_percent > 0);
  } catch (e) {
    host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  host.innerHTML = sale.length
    ? `<div class="rows">${sale
        .map(
          (p) => `<div class="row-card">
            <div class="row-main">
              <strong>${esc(p.name)} <span class="tag sale">-${p.discount_percent}%</span></strong>
              <small><s>${ugx(p.list_price_ugx)}</s> → ${ugx(p.price_ugx)}
                ${p.discount_ends_at ? ` · ends ${dateOf(p.discount_ends_at)}` : " · no end date"}</small>
            </div>
            <div class="row-actions">
              <button class="btn ghost small" data-sale-edit="${p.id}">Change</button>
              <button class="btn ghost small" data-sale-end="${p.id}">End sale</button>
            </div>
          </div>`
        )
        .join("")}</div>`
    : `<div class="empty">No dishes on sale. Open a dish and set a discount under Pricing &amp; Stock.</div>`;

  host.querySelectorAll("[data-sale-edit]").forEach((b) =>
    b.addEventListener("click", () => {
      const p = sale.find((x) => x.id === Number(b.dataset.saleEdit));
      if (p) openDishSheet(p);
    })
  );
  host.querySelectorAll("[data-sale-end]").forEach((b) =>
    b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        await api(`/branches/${S.branchId}/products/${b.dataset.saleEnd}/discount`, {
          method: "PATCH",
          body: { percent: 0 },
        });
        toast("Sale ended — the dish is back at full price");
        drawDiscounts();
        drawMenuEditor();
      } catch (e) {
        toast(e.message, true);
        b.disabled = false;
      }
    })
  );
}
window.drawDiscounts = drawDiscounts;

/* ---- promo codes --------------------------------------------------------- */
function promoValueText(p) {
  if (p.kind === "percent") return `${p.value}% off`;
  if (p.kind === "fixed") return `${ugx(p.value)} off`;
  return "Free delivery";
}

async function ownerPromos(host) {
  let promos = [];
  try {
    promos = await api("/promotions");
  } catch (e) {
    host.innerHTML = errorState(e.message);
    return;
  }
  const now = Date.now();
  const branchName = (id) => S.branches.find((b) => b.id === id)?.name || "All branches";
  const live = promos.filter(
    (p) => p.is_active && (!p.active_to || new Date(p.active_to).getTime() > now)
  ).length;

  host.innerHTML = `
    <div class="ops-strip">
      <div class="ops-pill ok"><strong>${live}</strong><span>codes live right now</span></div>
      <div class="ops-pill"><strong>${promos.length}</strong><span>codes in total</span></div>
      <div class="ops-pill"><strong>${promos.reduce((n, p) => n + (p.redemptions || 0), 0)}</strong><span>redemptions</span></div>
    </div>

    <div class="panel">
      <div class="panel-head">
        <div>
          <h2 style="font-size:15px">Create a promo code</h2>
          <p class="hint" style="margin:4px 0 0">Customers type the code in the cart. Percentage, fixed amount and
            free delivery all price on the server before the order is placed.</p>
        </div>
      </div>
      <form id="promoForm">
        <div class="grid cols-3">
          <div class="field"><label>Code *</label>
            <input name="code" placeholder="WELCOME10" maxlength="32" required style="text-transform:uppercase" /></div>
          <div class="field"><label>Name *</label>
            <input name="name" placeholder="Welcome offer" maxlength="120" required /></div>
          <div class="field"><label>Type</label>
            <select name="kind">
              <option value="percent">Percentage off</option>
              <option value="fixed">Fixed amount off</option>
              <option value="free_delivery">Free delivery</option>
            </select></div>
          <div class="field" id="promoValueField"><label>Value *</label>
            <input name="value" type="number" min="1" step="1" placeholder="10" />
            <p class="hint" style="margin-top:4px">Percent for percentage off, UGX for fixed.</p></div>
          <div class="field"><label>Minimum spend (UGX)</label>
            <input name="min_subtotal_ugx" type="number" min="0" step="100" value="0" /></div>
          <div class="field"><label>Branch</label>
            <select name="branch_id">
              <option value="">All branches</option>
              ${S.branches.map((b) => `<option value="${b.id}">${esc(b.name)}</option>`).join("")}
            </select></div>
          <div class="field"><label>Valid for (days)</label>
            <input name="active_days" type="number" min="1" max="365" value="30" /></div>
          <div class="field"><label>Max redemptions</label>
            <input name="max_redemptions" type="number" min="1" placeholder="unlimited" /></div>
          <div class="field"><label>Uses per customer</label>
            <input name="per_user_limit" type="number" min="1" value="1" /></div>
        </div>
        <button class="btn ember" type="submit">Create promo code</button>
      </form>
    </div>

    <div class="panel" style="margin-top:18px">
      <div class="panel-head">
        <h2 style="font-size:15px">Your codes</h2>
        <span class="hint">pausing keeps the code and its history</span>
      </div>
      <div class="rows">
        ${promos
          .map(
            (p) => `<div class="row-card">
              <div class="row-main">
                <strong><span class="promo-code">${esc(p.code)}</span> ${esc(p.name)}
                  <span class="tag ${p.is_active ? "open" : "closed"}">${p.is_active ? "Active" : "Paused"}</span></strong>
                <small>${promoValueText(p)} · ${esc(branchName(p.branch_id))}
                  ${p.min_subtotal_ugx ? ` · min ${ugx(p.min_subtotal_ugx)}` : ""}
                  · ${p.redemptions || 0} used${p.max_redemptions ? ` / ${p.max_redemptions}` : ""}
                  ${p.active_to ? ` · ends ${dateOf(p.active_to)}` : " · no end date"}</small>
              </div>
              <div class="row-actions">
                <button class="btn ghost small" data-promo-toggle="${p.id}">${p.is_active ? "Pause" : "Activate"}</button>
              </div>
            </div>`
          )
          .join("") || emptyState({ title: "No promo codes yet", body: "Create one above and it works in the cart immediately." })}
      </div>
    </div>`;

  const kind = $("#promoForm").kind;
  const valueField = $("#promoValueField");
  const syncKind = () => {
    const free = kind.value === "free_delivery";
    valueField.hidden = free;
    valueField.querySelector("input").required = !free;
  };
  kind.addEventListener("change", syncKind);
  syncKind();

  $("#promoForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = new FormData(ev.target);
    const kindValue = String(f.get("kind"));
    const body = {
      code: String(f.get("code") || "").trim().toUpperCase(),
      name: String(f.get("name") || "").trim(),
      kind: kindValue,
      value: kindValue === "free_delivery" ? 0 : Number(f.get("value") || 0),
      min_subtotal_ugx: Number(f.get("min_subtotal_ugx") || 0),
      branch_id: f.get("branch_id") ? Number(f.get("branch_id")) : null,
      active_days: f.get("active_days") ? Number(f.get("active_days")) : null,
      max_redemptions: f.get("max_redemptions") ? Number(f.get("max_redemptions")) : null,
      per_user_limit: f.get("per_user_limit") ? Number(f.get("per_user_limit")) : null,
    };
    if (!body.code || !body.name) return toast("Give the code and a name", true);
    if (kindValue !== "free_delivery" && body.value <= 0)
      return toast(kindValue === "percent" ? "Enter a percentage between 1 and 100" : "Enter the amount off", true);
    try {
      const created = await api("/promotions", { method: "POST", body });
      toast(`Promo ${created.code} is live`);
      paintOwner();
    } catch (e) {
      toast(e.message, true);
    }
  });

  host.querySelectorAll("[data-promo-toggle]").forEach((b) =>
    b.addEventListener("click", async () => {
      const promo = promos.find((p) => p.id === Number(b.dataset.promoToggle));
      if (!promo) return;
      b.disabled = true;
      try {
        await api(`/promotions/${promo.id}`, { method: "PATCH", body: { is_active: !promo.is_active } });
        toast(promo.is_active ? `${promo.code} paused` : `${promo.code} is live again`);
        paintOwner();
      } catch (e) {
        toast(e.message, true);
        b.disabled = false;
      }
    })
  );
}

/* ---- riders -------------------------------------------------------------- */
function riderStatusTag(r) {
  if (r.approval_status === "suspended") return `<span class="tag closed">Suspended</span>`;
  if (!r.is_active) return `<span class="tag closed">Inactive</span>`;
  if (r.approval_status === "pending") return `<span class="tag warn">Pending</span>`;
  return `<span class="tag open">Approved</span>`;
}

async function ownerRiders(host) {
  const riders = await api("/admin/riders");
  const onDuty = riders.filter((r) => r.is_on_duty && r.is_active && r.approval_status === "approved").length;
  const branchName = (id) => S.branches.find((b) => b.id === id)?.name || "Unassigned";

  host.innerHTML = `
    <div class="ops-strip">
      <div class="ops-pill ok"><strong>${riders.length}</strong><span>riders in the fleet</span></div>
      <div class="ops-pill"><strong>${onDuty}</strong><span>on duty right now</span></div>
      <div class="ops-pill"><strong>${riders.reduce((n, r) => n + (r.total_deliveries || 0), 0)}</strong><span>lifetime deliveries</span></div>
      <div class="ops-pill"><strong>${ugx(riders.reduce((n, r) => n + (r.cash_on_hand_ugx || 0), 0))}</strong><span>cash held by riders</span></div>
    </div>

    <div class="panel">
      <div class="panel-head">
        <div>
          <h2 style="font-size:15px">Rider fleet</h2>
          <p class="hint" style="margin:4px 0 0">Add, edit, suspend or remove a rider. Removing one returns any live
            delivery to dispatch and keeps their history.</p>
        </div>
        <button class="btn ember small" id="riderAdd">+ Add rider</button>
      </div>
      <div class="rows">
        ${riders
          .map(
            (r) => `<div class="row-card">
              <div class="row-main">
                <strong>${esc(r.name)} ${riderStatusTag(r)}
                  ${r.is_on_duty ? '<span class="tag warn">on duty</span>' : ""}</strong>
                <small>${esc(branchName(r.branch_id))} · ${title(r.vehicle_type)} · ${r.total_deliveries} deliveries
                  · ★ ${Number(r.rating_avg || 5).toFixed(1)} · ${esc(r.phone || r.email || "no contact")}
                  · cash ${ugx(r.cash_on_hand_ugx)}</small>
              </div>
              <div class="row-actions">
                <button class="btn ghost small" data-rider-edit="${r.user_id}">Edit</button>
                ${
                  r.approval_status === "suspended" || !r.is_active
                    ? `<button class="btn ghost small" data-rider-restore="${r.user_id}">Restore</button>`
                    : `<button class="btn ghost small" data-rider-suspend="${r.user_id}">Suspend</button>`
                }
                <button class="btn ghost small" data-rider-remove="${r.user_id}">Remove</button>
              </div>
            </div>`
          )
          .join("") || emptyState({ title: "No riders yet", body: "Add the first rider and they can sign in right away." })}
      </div>
    </div>

    <div class="panel" style="margin-top:18px">
      <div class="panel-head">
        <div>
          <h2 style="font-size:15px">Rider performance</h2>
          <p class="hint" style="margin:4px 0 0">Ranking for
            <span id="lbBranchName">${esc(branchName(S.branchId))}</span></p>
        </div>
        <button class="btn ghost small" id="lbRefresh">Refresh</button>
      </div>
      <div id="leaderboard" style="margin-top:8px">${skeletonRows(2)}</div>
    </div>`;

  const drawLeaderboard = async () => {
    try {
      const branchId = S.branchId || S.branches[0]?.id;
      const rows = await api(`/branches/${branchId}/riders/leaderboard`);
      $("#leaderboard").innerHTML = rows.length
        ? `<div class="rows">${rows
            .map(
              (r) => `<div class="row-card">
                <div class="row-main">
                  <strong>#${r.rank} ${esc(r.name)} ${r.is_on_duty ? "" : '<span class="tag">off duty</span>'}</strong>
                  <small>${r.deliveries_completed} deliveries · ${Math.round(r.acceptance_rate * 100)}% accepted
                    (${r.offers_accepted}/${r.offers_received}) · ${r.offers_declined} declined
                    ${r.on_time_rate != null ? `· ${Math.round(r.on_time_rate * 100)}% on time` : ""}</small>
                </div>
                <div style="text-align:right">
                  <div class="price">${(r.score * 100).toFixed(0)}</div>
                  <small class="hint">score</small>
                </div>
              </div>`
            )
            .join("")}</div>`
        : `<div class="empty">No riders registered to this branch yet.</div>`;
    } catch (e) {
      $("#leaderboard").innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  };
  drawLeaderboard();
  $("#lbRefresh")?.addEventListener("click", drawLeaderboard);

  $("#riderAdd")?.addEventListener("click", () => openRiderSheet(null));

  host.querySelectorAll("[data-rider-edit]").forEach((b) =>
    b.addEventListener("click", () => {
      const rider = riders.find((r) => r.user_id === Number(b.dataset.riderEdit));
      if (rider) openRiderSheet(rider);
    })
  );
  host.querySelectorAll("[data-rider-suspend]").forEach((b) =>
    b.addEventListener("click", async () => {
      try {
        await api(`/admin/riders/${b.dataset.riderSuspend}`, {
          method: "PATCH",
          body: { approval_status: "suspended" },
        });
        toast("Rider suspended — they stop receiving offers");
        paintOwner();
      } catch (e) { toast(e.message, true); }
    })
  );
  host.querySelectorAll("[data-rider-restore]").forEach((b) =>
    b.addEventListener("click", async () => {
      try {
        await api(`/admin/riders/${b.dataset.riderRestore}`, {
          method: "PATCH",
          body: { approval_status: "approved", is_active: true },
        });
        toast("Rider restored");
        paintOwner();
      } catch (e) { toast(e.message, true); }
    })
  );
  host.querySelectorAll("[data-rider-remove]").forEach((b) =>
    b.addEventListener("click", async () => {
      const rider = riders.find((r) => r.user_id === Number(b.dataset.riderRemove));
      const ok = await confirmDialog({
        title: `Remove ${rider?.name || "this rider"}?`,
        body: "They stop receiving offers immediately. A live delivery goes back to dispatch; past deliveries and cash records stay.",
        confirm: "Remove rider",
        danger: true,
      });
      if (!ok) return;
      b.disabled = true;
      try {
        const res = await api(`/admin/riders/${b.dataset.riderRemove}`, { method: "DELETE" });
        toast(res.active_delivery_released ? "Rider removed — their delivery went back to dispatch" : "Rider removed");
        paintOwner();
      } catch (e) {
        toast(e.message, true);
        b.disabled = false;
      }
    })
  );
}

/** Add or edit one rider without leaving the fleet list. */
function openRiderSheet(rider) {
  const isNew = !rider;
  openSheet(`
    <h2>${isNew ? "Add a rider" : esc(rider.name)}</h2>
    <p class="hint">${isNew ? "They can sign in immediately and receive offers for the branch you pick." : "Changes apply on their next offer; suspending takes them off duty."}</p>
    <form id="riderForm" style="margin-top:14px">
      <div class="field"><label>Full name</label><input name="full_name" required value="${isNew ? "" : esc(rider.name)}" /></div>
      ${
        isNew
          ? `<div class="field"><label>Email</label><input name="email" type="email" required /></div>
             <div class="field"><label>Temp password</label><input name="password" value="Password1!" required /></div>`
          : `<div class="field"><label>Email</label><input value="${esc(rider.email || "")}" disabled /></div>`
      }
      <div class="field"><label>Phone</label><input name="phone" value="${isNew ? "" : esc(rider.phone || "")}" placeholder="07xxxxxxxx" /></div>
      <div class="field"><label>Branch</label>
        <select name="branch_id">
          <option value="">Unassigned</option>
          ${S.branches.map((b) => `<option value="${b.id}" ${rider?.branch_id === b.id ? "selected" : ""}>${esc(b.name)}</option>`).join("")}
        </select>
      </div>
      <div class="field"><label>Vehicle</label>
        <select name="vehicle_type">
          ${["motorcycle", "bicycle", "car"].map((v) => `<option value="${v}" ${rider?.vehicle_type === v ? "selected" : ""}>${title(v)}</option>`).join("")}
        </select>
      </div>
      ${
        isNew
          ? ""
          : `<div class="field"><label>Status</label>
               <select name="approval_status">
                 ${["approved", "pending", "suspended"].map((s) => `<option value="${s}" ${rider.approval_status === s ? "selected" : ""}>${title(s)}</option>`).join("")}
               </select>
             </div>`
      }
      <button class="btn ember wide" type="submit">${isNew ? "Create rider" : "Save changes"}</button>
    </form>`);

  $("#riderForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = new FormData(ev.target);
    const branch = String(f.get("branch_id") || "");
    const body = {
      full_name: String(f.get("full_name") || "").trim(),
      phone: String(f.get("phone") || "").trim() || null,
      branch_id: branch ? Number(branch) : null,
      vehicle_type: String(f.get("vehicle_type")),
    };
    if (!isNew) body.approval_status = String(f.get("approval_status"));
    try {
      if (isNew) {
        await api("/admin/riders", {
          method: "POST",
          body: {
            ...body,
            email: f.get("email"),
            password: f.get("password"),
          },
        });
        toast("Rider created — they can sign in now");
      } else {
        await api(`/admin/riders/${rider.user_id}`, { method: "PATCH", body });
        toast("Rider updated");
      }
      closeSheet();
      paintOwner();
    } catch (e) {
      toast(e.message, true);
    }
  });
}

/* ---- customer care ------------------------------------------------------- */
async function ownerSupport(host) {
  const [tickets, reviews] = await Promise.all([
    api("/support/tickets/all").catch(() => []),
    api("/admin/reviews").catch(() => []),
  ]);
  const open = tickets.filter((t) => !["resolved", "closed"].includes(t.state));
  const avg = reviews.length ? (reviews.reduce((n, r) => n + r.rating, 0) / reviews.length).toFixed(1) : "—";
  const branchName = (id) => S.branches.find((b) => b.id === id)?.name || "All branches";

  host.innerHTML = `
    <div class="ops-strip">
      <div class="ops-pill ${open.length ? "warn" : "ok"}"><strong>${open.length}</strong><span>open tickets</span></div>
      <div class="ops-pill"><strong>${tickets.length}</strong><span>tickets in total</span></div>
      <div class="ops-pill ok"><strong>${avg} ★</strong><span>average dish/order rating</span></div>
      <div class="ops-pill"><strong>${reviews.length}</strong><span>reviews from customers</span></div>
    </div>

    <div class="panel">
      <div class="panel-head"><h2 style="font-size:15px">Support tickets</h2><span class="hint">every branch, newest first</span></div>
      <div class="rows">
        ${tickets
          .slice(0, 30)
          .map(
            (t) => `<div class="row-card">
              <div class="row-main">
                <strong>${esc(t.ticket_number)} · ${title(t.category)} <span class="tag ${["resolved", "closed"].includes(t.state) ? "closed" : "warn"}">${title(t.state)}</span></strong>
                <small>${esc(t.opened_by_name)} · ${esc(branchName(t.branch_id))}${t.order_id ? " · order #" + t.order_id : ""} · ${dateOf(t.created_at)}</small>
                <small style="margin-top:4px;color:var(--ink-soft)">${esc(t.message)}</small>
              </div>
              <div class="row-actions">
                ${["resolved", "closed"].includes(t.state)
                  ? `<button class="btn ghost small" data-ticket-reopen="${t.id}">Reopen</button>`
                  : `<button class="btn ghost small" data-ticket-resolve="${t.id}">Resolve</button>
                     <button class="btn ghost small" data-ticket-close="${t.id}">Close</button>`}
              </div>
            </div>`
          )
          .join("") || emptyState({ title: "No support tickets", body: "Customer-care requests appear here the moment a customer sends one." })}
      </div>
    </div>

    <div class="panel" style="margin-top:18px">
      <div class="panel-head"><h2 style="font-size:15px">Customer ratings</h2><span class="hint">visible to every customer on the menu</span></div>
      <div class="rows">
        ${reviews
          .slice(0, 40)
          .map(
            (r) => `<div class="row-card">
              <div class="row-main">
                <strong>${ratingStars(r.rating)} <span class="hint">${r.rating}/5</span>
                  ${r.product_name ? "· " + esc(r.product_name) : "· whole order"}</strong>
                <small>${esc(r.customer_name)} · ${esc(branchName(r.branch_id))}${r.order_number ? " · " + esc(r.order_number) : ""} · ${dateOf(r.created_at)}</small>
                ${r.comment ? `<small style="margin-top:4px;color:var(--ink-soft)">“${esc(r.comment)}”</small>` : ""}
              </div>
            </div>`
          )
          .join("") || `<div class="empty">No ratings yet — they show up here and on the menu after a delivery is rated.</div>`}
      </div>
    </div>`;

  const setTicket = async (id, state) => {
    try {
      await api(`/admin/tickets/${id}`, { method: "PATCH", body: { state } });
      toast(`Ticket ${state}`);
      paintOwner();
    } catch (e) { toast(e.message, true); }
  };
  host.querySelectorAll("[data-ticket-resolve]").forEach((b) =>
    b.addEventListener("click", () => setTicket(b.dataset.ticketResolve, "resolved"))
  );
  host.querySelectorAll("[data-ticket-close]").forEach((b) =>
    b.addEventListener("click", () => setTicket(b.dataset.ticketClose, "closed"))
  );
  host.querySelectorAll("[data-ticket-reopen]").forEach((b) =>
    b.addEventListener("click", () => setTicket(b.dataset.ticketReopen, "open"))
  );
}

/* ---- reports ------------------------------------------------------------- */
async function ownerReports(host) {
  const [summary, orders, reviews] = await Promise.all([
    api("/reports/summary?days=30"),
    api("/orders").catch(() => []),
    api("/admin/reviews").catch(() => []),
  ]);
  const byBranch = S.branches.map((b) => {
    const mine = orders.filter((o) => o.branch_id === b.id);
    const done = mine.filter((o) => o.status === "delivered");
    const revenue = done.reduce((n, o) => n + (o.total_ugx || 0), 0);
    const rated = reviews.filter((r) => r.branch_id === b.id);
    const rating = rated.length ? (rated.reduce((n, r) => n + r.rating, 0) / rated.length).toFixed(1) : "—";
    return { b, orders: mine.length, delivered: done.length, revenue, rating, rated: rated.length };
  });
  const avg = reviews.length ? (reviews.reduce((n, r) => n + r.rating, 0) / reviews.length).toFixed(1) : "—";

  host.innerHTML = `
    <div class="ops-strip">
      <div class="ops-pill"><strong>${summary.orders}</strong><span>orders · 30 days</span></div>
      <div class="ops-pill"><strong>${ugx(summary.revenue_ugx)}</strong><span>gross (includes unpaid)</span></div>
      <div class="ops-pill ok"><strong>${ugx(summary.paid_revenue_ugx)}</strong><span>verified revenue</span></div>
      <div class="ops-pill ok"><strong>${avg} ★</strong><span>average rating (${reviews.length})</span></div>
    </div>

    <div class="panel">
      <div class="panel-head"><h2 style="font-size:15px">By branch</h2><span class="hint">last 200 orders loaded + 30-day totals</span></div>
      <div class="table-wrap">
        <table class="table">
          <thead><tr><th>Branch</th><th>Orders</th><th>Delivered</th><th>Revenue</th><th>Rating</th><th>State</th></tr></thead>
          <tbody>
            ${byBranch
              .map(
                (r) => `<tr>
                  <td><strong>${esc(r.b.name)}</strong><br><small class="hint">${esc(r.b.address)}</small></td>
                  <td>${r.orders}</td>
                  <td>${r.delivered}</td>
                  <td>${ugx(r.revenue)}</td>
                  <td>${r.rating} ${r.rated ? `<small class="hint">(${r.rated})</small>` : ""}</td>
                  <td><span class="tag ${r.b.orderable ? "open" : "closed"}">${title(r.b.effective_state)}</span></td>
                </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>

    <div class="owner-split" style="margin-top:18px">
      <div class="panel">
        <div class="panel-head"><h2 style="font-size:15px">Top sellers · 30d</h2></div>
        <div class="rows">
          ${
            Object.entries(summary.top_products || {})
              .map(([name, qty]) => `<div class="row-card tight"><div class="row-main"><strong>${esc(name)}</strong></div><span>${qty} sold</span></div>`)
              .join("") || `<div class="empty">No sales in this window yet.</div>`
          }
        </div>
      </div>
      <div class="panel">
        <div class="panel-head"><h2 style="font-size:15px">Status mix · 30d</h2></div>
        <div class="rows">
          ${
            Object.entries(summary.by_status || {})
              .map(([st, n]) => `<div class="row-card tight"><div class="row-main"><strong>${title(st)}</strong></div><span>${n}</span></div>`)
              .join("") || `<div class="empty">—</div>`
          }
        </div>
      </div>
    </div>`;
}

/* ---------- login ---------- */
function renderLogin() {
  view().innerHTML = `
    <div class="auth-wrap">
      <div class="card">
        <h1 style="font-size:26px">Sign in</h1>
        <p class="hint" style="margin-bottom:16px">Customers order here; staff and riders use the same account.</p>
        <form id="loginForm">
          <div class="field"><label>Email</label><input name="email" type="email" required autocomplete="username" /></div>
          <div class="field"><label>Password</label><input name="password" type="password" required autocomplete="current-password" /></div>
          <button class="btn ember wide" type="submit">Sign in</button>
        </form>
        <div class="hint" style="margin-top:14px">New customer? <a href="#/register">Create an account</a></div>
        <div class="demo-list">
          ${[
            ["owner@meza.test", "Owner"],
            ["manager@kisementi.test", "Manager"],
            ["staff@kisementi.test", "Staff"],
            ["rider@meza.test", "Rider"],
            ["cust@meza.test", "Customer"],
          ]
            .map(([email, label]) => `<button class="btn ghost small" data-demo="${email}">${label}</button>`)
            .join("")}
        </div>
        <p class="hint" style="margin-top:10px">Demo password: <span class="mono">Password1!</span></p>
      </div>
    </div>`;

  $("#loginForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.target);
    try {
      const payload = await api("/auth/login", {
        method: "POST",
        body: { email: fd.get("email"), password: fd.get("password") },
      });
      setSession(payload);
      toast(`Welcome back, ${payload.user.full_name.split(" ")[0]}`);
      location.hash = payload.user.role === "rider" ? "#/rider" : ["branch_staff", "branch_manager"].includes(payload.user.role) ? "#/staff" : payload.user.role === "owner" ? "#/admin" : "#/";
      if (payload.user.role === "customer") loadCart().catch(() => {});
    } catch (e) {
      toast(e.message, true);
    }
  });

  view().querySelectorAll("[data-demo]").forEach((b) =>
    b.addEventListener("click", () => {
      $("#loginForm").email.value = b.dataset.demo;
      $("#loginForm").password.value = "Password1!";
    })
  );
}

/* ---------- sheets ---------- */
function openSheet(html) {
  const d = $("#drawer");
  if (!d.hidden) d.innerHTML = ""; // never leave stale listeners from a previous sheet
  S.drawerReturnFocus = document.activeElement;
  d.innerHTML = html + `<button class="btn ghost small" onclick="closeSheet()" style="position:absolute;top:14px;right:14px" aria-label="Close panel">✕</button>`;
  d.hidden = false;
  $("#scrim").hidden = false;
  // focus the first meaningful control so keyboard users land inside the panel
  setTimeout(() => {
    const target = d.querySelector("input:not([type=hidden]), select, textarea, button.ember, [data-confirm=yes]");
    if (target) target.focus({ preventScroll: true });
  }, 30);
}
function closeSheet() {
  const d = $("#drawer");
  d.hidden = true;
  $("#scrim").hidden = true;
  d.innerHTML = "";
  const back = S.drawerReturnFocus;
  S.drawerReturnFocus = null;
  if (back && back.isConnected && back.focus) back.focus({ preventScroll: true });
}
window.closeSheet = closeSheet;

/* ---------- shared UI states ------------------------------------------------ */
/** Shimmer placeholders: a loading screen should look like the page, not a word. */
/* ---------- boot splash, route progress, page entrance -------------------- */
const BOOT_AT = performance.now();
/** Keep the splash up long enough to read, even when the API answers instantly. */
function dismissSplash() {
  const boot = document.getElementById("boot");
  if (!boot || boot.classList.contains("off") || boot.dataset.closing) return;
  boot.dataset.closing = "1";
  const wait = Math.max(0, 850 - (performance.now() - BOOT_AT));
  setTimeout(() => {
    boot.classList.add("off");
    window.__msBooted = true;
    setTimeout(() => boot.remove(), 420);
  }, wait);
}
// A failed boot must never trap the user behind a splash screen.
setTimeout(dismissSplash, 5000);

/** Paint the header/nav from the last branch list while /api/branches loads. */
function paintBootCache() {
  try {
    const cached = JSON.parse(sessionStorage.getItem("ms_branches") || "[]");
    if (!Array.isArray(cached) || !cached.length) return;
    S.branches = cached;
    if (!S.branchId) S.branchId = cached[0]?.id ?? null;
    paintChrome();
    dismissSplash();
  } catch {
    /* private mode or a corrupt cache: the API call still fills it */
  }
}

function routeBar() {
  let bar = document.getElementById("routeBar");
  if (!bar) {
    bar = document.createElement("div");
    bar.id = "routeBar";
    bar.setAttribute("aria-hidden", "true");
    document.body.appendChild(bar);
  }
  return bar;
}

function startRouteProgress() {
  const bar = routeBar();
  bar.classList.remove("done");
  bar.classList.add("on");
}

function endRouteProgress() {
  const bar = routeBar();
  bar.classList.add("done");
  bar.classList.remove("on");
}

/** One entrance per navigation — re-renders on live events stay still. */
/* The header wraps on narrow screens; every sticky offset follows its real height. */
function syncHeaderHeight() {
  const bar = document.querySelector(".topbar");
  if (!bar) return;
  const set = () =>
    document.documentElement.style.setProperty(
      "--header-h",
      Math.round(bar.getBoundingClientRect().height) + "px"
    );
  set();
  if ("ResizeObserver" in window) new ResizeObserver(set).observe(bar);
  window.addEventListener("resize", set);
}

function playViewEntrance() {
  const stage = view();
  if (!stage) return;
  stage.classList.remove("page-enter");
  void stage.offsetWidth;
  stage.classList.add("page-enter");
  clearTimeout(S.pageEnterTimer);
  S.pageEnterTimer = setTimeout(() => stage.classList.remove("page-enter"), 900);
}

function skeletonCards(n = 6) {
  return `<div class="grid cols-3">${Array.from({ length: n })
    .map(() => `<div class="skel skel-card"></div>`)
    .join("")}</div>`;
}

function skeletonRows(n = 3) {
  return Array.from({ length: n }).map(() => `<div class="skel skel-row"></div>`).join("");
}

/** Empty and error states always say what happened and what to do next. */
function emptyState({ title = "Nothing here yet", body = "", action = "", icon = "" } = {}) {
  return `<div class="empty">
    ${icon ? `<div class="empty-icon">${icon}</div>` : ""}
    <strong style="display:block;color:var(--ink);margin-bottom:4px">${esc(title)}</strong>
    ${body ? `<span>${esc(body)}</span>` : ""}
    ${action}
  </div>`;
}

function errorState(message, retry = "") {
  return `<div class="empty" style="border-color:color-mix(in srgb,var(--bad) 40%,var(--line))">
    <strong style="display:block;color:var(--ink);margin-bottom:4px">Something went wrong</strong>
    <span>${esc(message)}</span>${retry}
  </div>`;
}

/** Promise-based confirmation for anything destructive. Never used for decoration. */
function confirmDialog({ title, body = "", confirm = "Confirm", cancel = "Cancel", danger = false }) {
  return new Promise((resolve) => {
    const previous = document.activeElement;
    openSheet(`
      <h2>${esc(title)}</h2>
      <p class="confirm-body">${esc(body)}</p>
      <div class="confirm-actions">
        <button class="btn ghost" data-confirm="no">${esc(cancel)}</button>
        <button class="btn ${danger ? "danger" : "ember"}" data-confirm="yes">${esc(confirm)}</button>
      </div>`);
    const done = (value) => {
      closeSheet();
      if (previous && previous.focus) previous.focus();
      resolve(value);
    };
    $("#drawer").querySelectorAll("[data-confirm]").forEach((b) =>
      b.addEventListener("click", () => done(b.dataset.confirm === "yes"))
    );
    $("#drawer").querySelector('[data-confirm="yes"]')?.focus();
  });
}

/** Jump to the menu without touching the router hash. */
function scrollToMenu() {
  const target = document.getElementById("menuBody");
  if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
}
window.scrollToMenu = scrollToMenu;

/* The router wrapped once: every entry point (hashchange, boot, offline
 * recovery, branch switch) gets the same progress bar and page entrance. */
const routeCore = route;
route = function () {
  const hash = location.hash || "#/";
  const changed = hash !== S.lastRouteHash;
  S.lastRouteHash = hash;
  if (changed) window.scrollTo({ top: 0, behavior: "auto" });
  startRouteProgress();
  view().setAttribute("aria-busy", "true");
  // the owner console asks for a full-width view; every other page gets the boxed one
  if (changed) view().className = "view";
  const started = performance.now();
  const result = routeCore();
  Promise.resolve(result)
    .catch(() => {})
    .finally(() => {
      // a bar that blinks for one frame reads as a glitch: keep it up briefly
      const wait = Math.max(0, 180 - (performance.now() - started));
      setTimeout(endRouteProgress, wait);
      view().setAttribute("aria-busy", "false");
      if (changed) playViewEntrance();
    });
  return result;
};

/** Search glyph for the storefront field. */
const SEARCH_ICON =
  '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/></svg>';


/** Small focused form inside the drawer — replaces blocked/unfriendly prompt(). */
function openPromptSheet({ title, label, hint, value = "", submit = "Confirm", numeric = false, onsubmit }) {
  openSheet(`
    <h2>${esc(title)}</h2>
    ${hint ? `<p class="hint">${esc(hint)}</p>` : ""}
    <form id="promptForm" style="margin-top:14px">
      <div class="field">
        <label>${esc(label)}</label>
        <input id="promptValue" value="${esc(value)}" ${numeric ? 'inputmode="numeric" autocomplete="off"' : ""} />
      </div>
      <button class="btn ember wide" type="submit">${esc(submit)}</button>
    </form>`);
  const input = $("#promptValue");
  input.focus();
  input.select();
  $("#promptForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const raw = input.value.trim();
    if (!raw) return;
    try {
      await onsubmit(numeric ? Number(raw) : raw);
      closeSheet();
    } catch (e) {
      toast(e.message, true);
    }
  });
}

/** Pick one of the branches (rider's home branch). */
function openBranchSheet(onPick) {
  openSheet(`
    <h2>Which branch do you work for?</h2>
    <p class="hint">You will only receive delivery offers for this branch. A manager can change it later.</p>
    <div class="rows" style="margin-top:14px">
      ${S.branches
        .map(
          (b) => `<button class="row-card" data-branch="${b.id}" style="text-align:left;cursor:pointer">
            <div class="row-main"><strong>${esc(b.name)}</strong><small>${esc(b.address)}</small></div>
            <span class="tag ${b.orderable ? "open" : ""}">${title(b.effective_state)}</span>
          </button>`
        )
        .join("")}
    </div>`);
  $("#drawer").querySelectorAll("[data-branch]").forEach((b) =>
    b.addEventListener("click", async () => {
      try {
        await onPick(Number(b.dataset.branch));
        closeSheet();
      } catch (e) {
        toast(e.message, true);
      }
    })
  );
}

function openAccountSheet() {
  openSheet(`
    <h2>${esc(me().full_name)}</h2>
    <p class="hint">${esc(me().email)} · ${title(role())}</p>
    <dl class="kv" style="margin-top:16px">
      <dt>Branch</dt><dd>${esc(S.branches.find((b) => b.id === me().branch_id)?.name || "All branches")}</dd>
    </dl>
    <button class="btn ghost wide" id="signOut" style="margin-top:18px">Sign out</button>`);
  $("#signOut").addEventListener("click", () => {
    clearSession();
    closeSheet();
    location.hash = "#/";
    route();
  });
}

function playChimeSound() {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(587.33, ctx.currentTime);
    osc.frequency.exponentialRampToValueAtTime(880, ctx.currentTime + 0.15);
    gain.gain.setValueAtTime(0.25, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + 0.4);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.4);
  } catch (e) {}
}
window.playChimeSound = playChimeSound;

function openSupportSheet(orderId = null) {
  openSheet(`
    <h2>Customer Care &amp; Support</h2>
    <p class="sub">How can we help you today? Submit an inquiry or order complaint.</p>
    <div class="field">
      <label>Complaint Category</label>
      <select id="suppCat">
        <option value="missing_item">Missing Item</option>
        <option value="wrong_order">Wrong Order</option>
        <option value="food_quality">Food Quality Issue</option>
        <option value="delivery_delay">Delivery Delay</option>
        <option value="rider_issue">Rider Issue</option>
        <option value="payment_issue">Payment Issue</option>
        <option value="refund_request">Refund Request</option>
        <option value="cancellation">Order Cancellation</option>
        <option value="other" selected>Other / General Inquiry</option>
      </select>
    </div>
    <div class="field">
      <label>Priority</label>
      <select id="suppPrio">
        <option value="low">Low</option>
        <option value="medium" selected>Medium</option>
        <option value="high">High</option>
        <option value="urgent">Urgent</option>
      </select>
    </div>
    <div class="field">
      <label>Describe your issue</label>
      <textarea id="suppMsg" rows="4" placeholder="Please describe your issue in detail..."></textarea>
    </div>
    <button class="btn ember wide" id="submitSupportBtn">Submit Support Ticket</button>
  `);

  $("#submitSupportBtn").onclick = async () => {
    const cat = $("#suppCat").value;
    const prio = $("#suppPrio").value;
    const msg = $("#suppMsg").value.trim();
    if (!msg) {
      toast("Please describe your issue", true);
      return;
    }
    try {
      const res = await api("/support/tickets", {
        method: "POST",
        body: { order_id: orderId, category: cat, priority: prio, message: msg },
      });
      toast(`Support ticket ${res.ticket_number} created`);
      closeSheet();
    } catch (e) {
      toast(e.message, true);
    }
  };
}
window.openSupportSheet = openSupportSheet;

async function openOrderChatSheet(orderId) {
  openSheet(`
    <h2>Order #${orderId} Chat</h2>
    <p class="sub">Direct real-time chat between customer, rider and kitchen.</p>
    <div id="chatMessages" style="max-height:280px;overflow-y:auto;margin-bottom:12px;padding-right:4px" class="rows">Loading chat history…</div>
    <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px">
      <button class="tag" data-quick="I'm on my way.">I'm on my way</button>
      <button class="tag" data-quick="I've arrived.">I've arrived</button>
      <button class="tag" data-quick="I'm coming outside.">I'm coming outside</button>
      <button class="tag" data-quick="Please call me.">Please call me</button>
      <button class="tag" data-quick="At the gate.">At the gate</button>
    </div>
    <div class="field">
      <textarea id="chatInput" rows="2" placeholder="Type a message…"></textarea>
    </div>
    <button class="btn ember wide" id="sendChatBtn">Send Message</button>
  `);

  const refreshChat = async () => {
    try {
      const msgs = await api(`/orders/${orderId}/chat`);
      const container = $("#chatMessages");
      if (!container) return;
      if (!msgs.length) {
        container.innerHTML = `<div class="empty">No chat messages yet.</div>`;
        return;
      }
      container.innerHTML = msgs
        .map(
          (m) => `
        <div class="card tight" style="margin-bottom:6px">
          <div style="display:flex;justify-content:space-between;font-size:11.5px;color:var(--muted)">
            <strong>${esc(m.sender_name)} (${title(m.sender_role)})</strong>
            <span>${timeOf(m.created_at)}</span>
          </div>
          <div style="margin-top:4px;font-size:13.5px">${esc(m.message)}</div>
        </div>`
        )
        .join("");
      container.scrollTop = container.scrollHeight;
    } catch (e) {
      if ($("#chatMessages")) $("#chatMessages").innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  };

  await refreshChat();

  const d = $("#drawer");
  d.onclick = async (ev) => {
    const q = ev.target.closest("[data-quick]");
    if (q) {
      const txt = q.dataset.quick;
      try {
        await api(`/orders/${orderId}/chat`, { method: "POST", body: { message: txt, is_quick_msg: true } });
        refreshChat();
      } catch (e) {
        toast(e.message, true);
      }
    }
  };

  $("#sendChatBtn").onclick = async () => {
    const txt = $("#chatInput").value.trim();
    if (!txt) return;
    try {
      await api(`/orders/${orderId}/chat`, { method: "POST", body: { message: txt } });
      $("#chatInput").value = "";
      refreshChat();
    } catch (e) {
      toast(e.message, true);
    }
  };
}
window.openOrderChatSheet = openOrderChatSheet;

$("#scrim").addEventListener("click", closeSheet);
document.addEventListener("keydown", (e) => e.key === "Escape" && closeSheet());

boot();

