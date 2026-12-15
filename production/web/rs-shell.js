/* ReScene Studio · unified window chrome.
   Spec §06 layout A (36 px title bar), B (48 px workspace nav) and G (28 px status bar).
   Loaded synchronously as the first element of <body> so the chrome paints with the page.
   Every number shown here comes from /api/monitor, /api/doctor or /api/mediaflow/jobs;
   anything the workstation does not report is shown as unknown, never estimated. */
"use strict";
(() => {
  if (window.RS && window.RS.shell) return;
  const body = document.body;
  if (!body) return;
  body.classList.add("rs-app");
  // Brand mark as the tab icon; without it every page load requests a missing /favicon.ico.
  if (!document.querySelector('link[rel~="icon"]')) {
    const fav = document.createElement("link");
    fav.rel = "icon";
    fav.type = "image/svg+xml";
    fav.href = "/favicon.svg";
    document.head.appendChild(fav);
  }

  const path = location.pathname;
  const q = new URLSearchParams(location.search);
  const kind = q.get("kind") || "";
  const MF = {"stereo-video":1, "stereo-photo":1, "panorama-photo":1, "gaussian":1};

  const NS = "http://www.w3.org/2000/svg";
  // One line-icon family (spec §3.3): film, image, sphere, scan, aperture.
  const ICONS = {
    project: '<rect x="3.5" y="5" width="17" height="14" rx="2"/><path d="M3.5 9h17M8 5v4"/>',
    stereo: '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M7 6v12M17 6v12M3 10h4M3 14h4M17 10h4M17 14h4"/>',
    photo: '<rect x="3.5" y="5" width="17" height="14" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="m4 17 5-4.5 3.5 3 2.5-2 5 4"/>',
    pano: '<circle cx="12" cy="12" r="8.5"/><ellipse cx="12" cy="12" rx="3.6" ry="8.5"/><path d="M3.5 12h17"/>',
    rebuild: '<path d="M4 8V5.5A1.5 1.5 0 0 1 5.5 4H8M16 4h2.5A1.5 1.5 0 0 1 20 5.5V8M20 16v2.5a1.5 1.5 0 0 1-1.5 1.5H16M8 20H5.5A1.5 1.5 0 0 1 4 18.5V16"/><path d="m12 7.5 4 2.3v4.4L12 16.5l-4-2.3V9.8Z"/><path d="M8 9.8 12 12l4-2.2M12 12v4.5"/>',
    beyond: '<circle cx="12" cy="12" r="8.5"/><path d="m12 3.5 3.2 6.2M20.2 9.6l-6.9.4M17.9 18.2 13.6 12.8M9.4 20.1l2.2-6.6M3.9 14.6l5.3-4.4M6.4 5.6l3.6 5.9"/>',
    pulse: '<path d="M3 12h4l2.5-5.5 5 11L17 12h4"/>',
    deliver: '<path d="M12 3.5v11M7.5 10 12 14.5 16.5 10"/><path d="M4.5 15.5v3a1.5 1.5 0 0 0 1.5 1.5h12a1.5 1.5 0 0 0 1.5-1.5v-3"/>'
  };
  function icon(name) {
    const s = document.createElementNS(NS, "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("aria-hidden", "true");
    s.innerHTML = ICONS[name] || "";
    return s;
  }
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  // ---- Which workspace is this page? --------------------------------------------------
  let current = "project";
  if (path === "/mediaflow.html") current = MF[kind] ? kind : "stereo-photo";
  else if (path === "/theatre.html" || path === "/production.html" || path === "/index.html") current = "beyond";
  else if (path === "/" && kind) current = kind === "theatre" ? "beyond" : (MF[kind] ? kind : "project");
  if (path === "/production.html" && q.get("view") === "monitor") current = "processing";

  const tabs = [
    {id:"project", label:"项目", en:"PROJECTS", href:"/", icon:"project", tone:"var(--rs-accent)"},
    {sep:true},
    {id:"stereo-video", label:"立体视频", href:"/mediaflow.html?kind=stereo-video", icon:"stereo", tone:"var(--tone-stereo)"},
    {id:"stereo-photo", label:"空间照片", href:"/mediaflow.html?kind=stereo-photo", icon:"photo", tone:"var(--tone-photo)"},
    {id:"panorama-photo", label:"全景照片", href:"/mediaflow.html?kind=panorama-photo", icon:"pano", tone:"var(--tone-pano)"},
    {id:"gaussian", label:"三维重建", href:"/mediaflow.html?kind=gaussian", icon:"rebuild", tone:"var(--tone-rebuild)"},
    {id:"beyond", label:"Beyond Frame", en:"FLAGSHIP", href:"/production.html", icon:"beyond", tone:"var(--tone-beyond)"},
    {gap:true},
    {id:"processing", label:"处理中心", href:"/production.html?view=monitor", icon:"pulse", tone:"var(--rs-accent)"},
    {id:"deliver", label:"交付", href:null, icon:"deliver", tone:"var(--rs-accent)", disabled:"Deliver 交付中心尚未接入：当前在各工作流内导出成果"}
  ];
  const toneOf = id => (tabs.find(t => t.id === id) || {}).tone || "var(--rs-accent)";
  document.documentElement.style.setProperty("--rs-tone", toneOf(current));
  body.dataset.rsWorkspace = current;

  // ---- A · title bar -------------------------------------------------------------------
  const chrome = el("div", "rs-chrome");
  const bar = el("div", "rs-titlebar");
  bar.setAttribute("role", "banner");
  const brand = el("a", "rs-brand");
  brand.href = "/";
  brand.setAttribute("aria-label", "ReScene Studio 项目管理器");
  brand.innerHTML = '<svg class="rs-mark" viewBox="0 0 24 24" aria-hidden="true"><defs><linearGradient id="rs-mk" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#dce8f2"/><stop offset="1" stop-color="#587fae"/></linearGradient></defs>' +
    '<path d="M4 9V5.5A1.5 1.5 0 0 1 5.5 4H9M15 4h3.5A1.5 1.5 0 0 1 20 5.5V9M20 15v3.5a1.5 1.5 0 0 1-1.5 1.5H15M9 20H5.5A1.5 1.5 0 0 1 4 18.5V15" fill="none" stroke="url(#rs-mk)" stroke-width="1.7" stroke-linecap="round"/>' +
    '<path d="m8.2 14.6 3.8-6.4 3.8 6.4Z" fill="#86a9c7" opacity=".9"/><path d="m11 14.6 2.4-3.9 2.4 3.9Z" fill="#c7a37d"/></svg>' +
    "<b>ReScene</b><span>Studio</span>";
  const ctx = el("div", "rs-context");
  const pageName = (document.title || "").split("·")[0].trim();
  const ctxTab = tabs.find(t => t.id === current);
  if (ctxTab && ctxTab.id !== "project") {
    ctx.append(el("i", null, ctxTab.label));
    if (pageName && pageName !== ctxTab.label && !/ReScene/.test(pageName)) { ctx.append(el("i", null, "/")); ctx.append(el("b", null, pageName)); }
  } else {
    ctx.append(el("b", null, "项目管理器"));
  }
  const chips = el("div", "rs-chips");
  const pico = el("span", "rs-chip");
  pico.title = "PICO 配对与同步尚未接入此版本。采集包可在全景照片或三维重建工作流中导入。";
  const picoDot = el("i", "rs-dot");
  picoDot.dataset.state = "off";
  pico.append(picoDot, document.createTextNode("PICO 未配对"));
  const local = el("span", "rs-chip");
  local.title = "Studio 只监听本机 127.0.0.1，不向网络开放端口。";
  const localDot = el("i", "rs-dot");
  localDot.dataset.state = "busy";
  const localText = document.createTextNode("连接本机…");
  local.append(localDot, localText);
  chips.append(pico, local);
  bar.append(brand, el("span", "rs-sep"), el("span", "rs-maker", "LINYANOS"), ctx, chips);

  // ---- B · workspace nav -------------------------------------------------------------
  const nav = el("nav", "rs-wsnav");
  nav.setAttribute("aria-label", "Studio 工作区");
  for (const t of tabs) {
    if (t.sep) { nav.append(el("span", "rs-tab-sep")); continue; }
    if (t.gap) { nav.append(el("span", "rs-wsnav-gap")); continue; }
    const a = el(t.href ? "a" : "span", "rs-tab");
    a.style.setProperty("--tab-tone", t.tone);
    if (t.href) a.href = t.href;
    if (t.disabled) { a.setAttribute("aria-disabled", "true"); a.title = t.disabled; a.tabIndex = 0; }
    if (t.id === current) a.setAttribute("aria-current", "page");
    if (t.id !== "project" && t.id !== "processing" && t.id !== "deliver") a.append(el("i", "rs-tab-dot"));
    a.append(icon(t.icon), el("span", null, t.label));
    if (t.en) a.append(el("small", null, t.en));
    nav.append(a);
  }
  chrome.append(bar, nav);
  body.prepend(chrome);

  // ---- G · status bar -------------------------------------------------------------------
  const status = el("div", "rs-statusbar");
  status.setAttribute("role", "contentinfo");
  status.setAttribute("aria-label", "工作站状态");
  function stat(cls, href) {
    const n = el(href ? "a" : "span", "rs-stat" + (cls ? " " + cls : ""));
    if (href) n.href = href;
    return n;
  }
  const sEngine = stat("", "/production.html?view=monitor");
  const sEngineDot = el("i", "rs-dot"); sEngineDot.dataset.state = "busy";
  const sEngineText = el("span", null, "检查本机引擎…");
  sEngine.append(sEngineDot, sEngineText);
  const sGpu = stat("", "/production.html?view=monitor");
  const sGpuText = el("span", null, "GPU —");
  const sGpuMeter = el("span", "rs-meter"); const sGpuFill = el("i"); sGpuMeter.append(sGpuFill);
  sGpu.append(sGpuText, sGpuMeter);
  const sCpu = stat("rs-stat-hide-sm"); const sCpuText = el("span", null, "CPU —"); sCpu.append(sCpuText);
  const sRam = stat("rs-stat-hide-sm"); const sRamText = el("span", null, "内存 —"); sRam.append(sRamText);
  const sTasks = stat("", "/production.html?view=monitor"); const sTaskDot = el("i", "rs-dot"); const sTaskText = el("span", null, "任务 —"); sTasks.append(sTaskDot, sTaskText);
  const sDisk = stat("rs-stat-hide-sm"); const sDiskText = el("span", null, "工作盘 —"); sDisk.append(sDiskText);
  const sFill = stat("rs-stat-fill");
  const sEnd = stat("rs-stat-end"); sEnd.textContent = "ReScene Studio 0.1 · 本机工作站";
  status.append(sEngine, sGpu, sCpu, sRam, sTasks, sDisk, sFill, sEnd);
  const toasts = el("div", "rs-toasts");
  toasts.setAttribute("role", "status");
  toasts.setAttribute("aria-live", "polite");
  function mountTail() { body.append(status, toasts); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mountTail, {once:true});
  else mountTail();

  const GiB = 1073741824;
  const gib = b => (b / GiB).toFixed(b >= 100 * GiB ? 0 : 1);
  const shortGpu = n => String(n || "").replace(/^NVIDIA\s+/i, "").replace(/GeForce\s+/i, "").replace(/\s+GPU$/i, "");

  async function getJson(url, ms) {
    const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), ms || 12000);
    try {
      const r = await fetch(url, {cache: "no-store", signal: ctl.signal});
      if (!r.ok) throw new Error(String(r.status));
      return await r.json();
    } finally { clearTimeout(timer); }
  }

  let lastOk = 0;
  function setLocal(ok) {
    localDot.dataset.state = ok ? "ok" : "err";
    localText.textContent = ok ? "本机工作站" : "工作站未响应";
  }

  async function engine() {
    // The doctor probes binaries; share one result across pages for five minutes.
    let d = null;
    try {
      const cached = JSON.parse(sessionStorage.getItem("rs.doctor") || "null");
      if (cached && Date.now() - cached.at < 300000) d = cached.d;
    } catch (_) { /* storage unavailable */ }
    try {
      if (!d) {
        const full = await getJson("/api/doctor", 30000);
        d = {ready: !!full.ready, tools: (full.tools || []).map(t => ({label: t.label, status: t.status})), gpu: (full.hardware?.gpus || [])[0]?.name || ""};
        try { sessionStorage.setItem("rs.doctor", JSON.stringify({at: Date.now(), d})); } catch (_) { /* ignore */ }
      }
      const ready = (d.tools || []).filter(t => t.status === "ready").length;
      sEngineDot.dataset.state = d.ready ? "ok" : "warn";
      sEngineText.textContent = d.ready ? "本机引擎就绪" : "本机引擎未就绪";
      sEngine.title = (d.tools || []).map(t => t.label + "：" + ({ready:"就绪", installed:"已安装", not_wired:"未接入", not_installed:"未安装"}[t.status] || t.status)).join("\n") + (ready ? "" : "");
      window.RS.engine = d;
      document.dispatchEvent(new CustomEvent("rs:engine", {detail: d}));
    } catch (_) {
      sEngineDot.dataset.state = "err";
      sEngineText.textContent = "引擎状态不可读";
    }
  }

  async function monitor() {
    try {
      const m = await getJson("/api/monitor", 15000);
      lastOk = Date.now(); setLocal(true);
      const u = m.usage || {};
      const g = (u.gpus || [])[0];
      if (g && g.vramBytes) {
        const used = Number(g.vramUsedBytes), total = Number(g.vramBytes);
        sGpuText.innerHTML = "";
        sGpuText.append(document.createTextNode(shortGpu(g.name) + "  "), el("b", null, Number.isFinite(used) ? gib(used) + " / " + gib(total) + " GB" : "— / " + gib(total) + " GB"));
        sGpuFill.style.width = Number.isFinite(used) ? Math.min(100, 100 * used / total).toFixed(1) + "%" : "0";
        sGpu.title = "显存（整卡）" + (Number.isFinite(g.utilPercent) ? " · 利用率 " + g.utilPercent + "%" : "");
      } else { sGpuText.textContent = "GPU 未报告"; sGpuFill.style.width = "0"; }
      sCpuText.textContent = Number.isFinite(u.cpuPercent) ? "CPU " + Math.round(u.cpuPercent) + "%" : "CPU —";
      sRamText.textContent = u.ramTotalBytes ? "内存 " + gib(u.ramUsedBytes) + " / " + gib(u.ramTotalBytes) + " GB" : "内存 —";
      const free = m.storage?.workVolume?.freeBytes;
      sDiskText.textContent = Number.isFinite(free) ? "工作盘剩余 " + gib(free) + " GB" : "工作盘 —";
      window.RS.monitor = m;
      document.dispatchEvent(new CustomEvent("rs:monitor", {detail: m}));
    } catch (_) {
      if (Date.now() - lastOk > 12000) setLocal(false);
    }
  }

  async function tasks() {
    try {
      const j = await getJson("/api/mediaflow/jobs", 10000);
      const jobs = Array.isArray(j.jobs) ? j.jobs : [];
      const running = jobs.filter(x => x.status === "running").length;
      const queued = jobs.filter(x => x.status === "queued").length;
      const prod = window.RS.monitor && window.RS.monitor.active ? 1 : 0;
      const busy = running + prod;
      sTaskDot.dataset.state = busy ? "busy" : "off";
      sTaskText.textContent = busy ? "任务 运行中 " + busy + (queued ? " · 排队 " + queued : "") : queued ? "任务 排队 " + queued : "任务 空闲";
      window.RS.jobs = jobs;
      document.dispatchEvent(new CustomEvent("rs:jobs", {detail: jobs}));
    } catch (_) { sTaskText.textContent = "任务 —"; }
  }

  function toast(text, kind, ms) {
    const t = el("div", "rs-toast", text);
    if (kind) t.dataset.kind = kind;
    toasts.append(t);
    setTimeout(() => { t.classList.add("rs-out"); setTimeout(() => t.remove(), 200); }, ms || 3200);
  }

  function setWorkspace(id) {
    if (!tabs.some(t => t.id === id)) return;
    current = id;
    body.dataset.rsWorkspace = id;
    document.documentElement.style.setProperty("--rs-tone", toneOf(id));
    for (const a of nav.querySelectorAll(".rs-tab")) a.removeAttribute("aria-current");
    const i = tabs.filter(t => !t.sep && !t.gap).findIndex(t => t.id === id);
    const node = nav.querySelectorAll(".rs-tab")[i];
    const apply = () => node && node.setAttribute("aria-current", "page");
    if (document.startViewTransition && !matchMedia("(prefers-reduced-motion: reduce)").matches) document.startViewTransition(apply);
    else apply();
    const t = tabs.find(x => x.id === id);
    ctx.replaceChildren(el("i", null, t.label));
  }
  // Media workflows switch in-page with replaceState; keep the workspace tab in step with the URL.
  if (path === "/mediaflow.html") {
    const original = history.replaceState.bind(history);
    history.replaceState = function (state, title, url) {
      original(state, title, url);
      try {
        const k = new URL(url, location.href).searchParams.get("kind");
        if (MF[k] && k !== current) setWorkspace(k);
      } catch (_) { /* ignore malformed URLs */ }
    };
  }

  window.RS = Object.assign(window.RS || {}, {shell: true, toast, workspace: current, icon, getJson, setWorkspace});

  // ---- Page enhancers: read what the page already renders; never invent state. ------------
  const WS_NAME = {"stereo-video":"立体视频", "stereo-photo":"空间照片", "panorama-photo":"全景照片", "gaussian":"三维重建"};
  const WS_ICON = {"stereo-video":"stereo", "stereo-photo":"photo", "panorama-photo":"pano", "gaussian":"rebuild"};
  function enhanceMediaflow() {
    const h1 = document.querySelector(".mf-heading h1");
    const wsIcon = document.getElementById("mf-ws-icon");
    const hist = document.getElementById("mf-history-link");
    const steps = document.getElementById("rs-steps");
    const paint = () => {
      const k = MF[current] ? current : "stereo-photo";
      if (h1 && h1.textContent !== WS_NAME[k]) h1.textContent = WS_NAME[k];
      if (wsIcon && wsIcon.dataset.k !== k) { wsIcon.dataset.k = k; wsIcon.replaceChildren(icon(WS_ICON[k])); }
      if (hist) hist.href = "/?" + new URLSearchParams({kind: k});
      if (!steps) return;
      // Step from visible facts: sources listed → configure; selected job running → process;
      // a rendered preview → review; downloadable files → deliver.
      const job = document.querySelector(".mf-job[aria-pressed=true]");
      const jobText = job ? job.textContent : "";
      const hasSources = !!document.querySelector("#mf-sources .mf-source");
      const running = /排队中|计算中/.test(jobText);
      const done = /已完成|仅预览/.test(jobText);
      const preview = !!document.querySelector("#mf-view img, #mf-view video, #mf-view canvas");
      const files = !!document.querySelector("#mf-artifacts a, #mf-artifacts button");
      let at = 0;
      if (hasSources || job) at = 1;
      if (running) at = 2;
      if (done || preview) at = 3;
      if (files && done) at = 4;
      steps.querySelectorAll("li").forEach((li, i) => { li.dataset.state = i < at ? "done" : i === at ? "current" : ""; });
    };
    let queued = false;
    const schedule = () => { if (queued) return; queued = true; requestAnimationFrame(() => { queued = false; paint(); }); };
    const mo = new MutationObserver(schedule);
    for (const id of ["mf-jobs", "mf-sources", "mf-view", "mf-artifacts", "mf-mode-title"]) {
      const n = document.getElementById(id);
      if (n) mo.observe(n, {childList: true, subtree: true, attributes: true, attributeFilter: ["aria-pressed"], characterData: true});
    }
    const prior = setWorkspace;
    window.RS.setWorkspace = id => { prior(id); schedule(); };
    paint();
  }
  function enhanceTheatre() {
    // Keep the page's contextual links (审片台 / 节点工作台) but move them out of the replaced header.
    const right = document.querySelector("header.appbar .right");
    const hero = document.querySelector("main .hero");
    if (right && hero) { right.classList.add("rs-hero-links"); hero.append(right); }
  }
  function enhanceProduction() {
    // The shared nav already covers 工作流首页 / 媒体工作流; keep the page's own view switcher.
    document.querySelectorAll(".topnav a.navlink").forEach(a => a.classList.add("rs-dup"));
  }
  const pageInit = () => {
    if (path === "/mediaflow.html") enhanceMediaflow();
    else if (path === "/theatre.html") enhanceTheatre();
    else if (path === "/production.html" || path === "/index.html") enhanceProduction();
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", pageInit, {once:true});
  else pageInit();

  function tick() {
    if (document.hidden) return;
    void monitor().then(tasks);
  }
  const start = () => {
    void engine();
    tick();
    setInterval(tick, 6000);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, {once:true});
  else start();
})();
