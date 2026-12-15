"use strict";
(() => {
  // Five workflows share one production system (Studio spec §01). Tones follow §3.1.
  const flows = [
    {id:"theatre", name:"Beyond Frame", cn:"无界剧场制片", sub:"BEYOND FRAME", icon:"beyond", tone:"var(--tone-beyond)",
     desc:"导入原片、审片拆分镜头，在节点图中安排全景制片。", template:"沉浸式影片", tdesc:"原片 → 审片 → 节点制片 → 全景候选"},
    {id:"stereo-video", name:"立体视频", cn:"2D 转 3D 视频", sub:"STEREO VIDEO", icon:"stereo", tone:"var(--tone-stereo)",
     desc:"时序深度生成真实视差的双目视频，左右眼同步检查。", template:"立体影像 · 视频", tdesc:"VDA 时序深度 · 双目重投影 · SBS 输出"},
    {id:"stereo-photo", name:"空间照片", cn:"2D 转 3D 照片", sub:"SPATIAL PHOTO", icon:"photo", tone:"var(--tone-photo)",
     desc:"从单张照片估计深度，生成左右眼与 SBS 空间照片。", template:"立体影像 · 照片", tdesc:"DA3 深度 · 左右目 · 深度图与遮挡掩码"},
    {id:"panorama-photo", name:"全景照片", cn:"全景照片", sub:"PANORAMA PHOTO", icon:"pano", tone:"var(--tone-pano)",
     desc:"拼接带标定的扫描包，检查球面覆盖与接缝后导出。", template:"全景", tdesc:"采集包拼接 · 覆盖诊断 · ERP 输出"},
    {id:"gaussian", name:"三维重建", cn:"高斯泼溅", sub:"RECONSTRUCTION", icon:"rebuild", tone:"var(--tone-rebuild)",
     desc:"解算采集素材或载入已有模型，交互检查后导出 PLY。", template:"三维重建", tdesc:"COLMAP / Brush 训练 · PLY 预览与导出"}
  ];
  const $ = id => document.getElementById(id);
  const query = new URLSearchParams(location.search);
  const active = flows.find(f => f.id === query.get("kind"));
  const ns = "http://www.w3.org/2000/svg";
  const flowOf = kind => flows.find(f => f.id === kind) || flows[0];
  function icon(name) {
    const s = document.createElementNS(ns, "svg"), u = document.createElementNS(ns, "use");
    s.setAttribute("aria-hidden", "true"); u.setAttribute("href", "#i-" + name); s.append(u); return s;
  }
  function el(tag, cls, text) {
    const a = document.createElement(tag); if (cls) a.className = cls; if (text !== undefined) a.textContent = text; return a;
  }
  function dest(kind, id) {
    return (kind === "theatre" ? "/theatre.html?" : "/mediaflow.html?") + new URLSearchParams(
      kind === "theatre" ? (id ? {project:id} : {new:"1"}) : (id ? {kind, job:id} : {kind, new:"1"}));
  }
  const stateLabel = {draft:"草稿", queued:"排队中", running:"处理中", complete:"已完成", failed:"失败", cancelled:"已取消", blocked:"未就绪"};
  const stateTone = {complete:"ok", failed:"err", running:"busy", queued:"busy", blocked:"warn"};
  const stamp = t => String(t.updatedAt ?? t.completedAt ?? t.createdAt ?? "");
  const rel = s => {
    const d = new Date(s); if (Number.isNaN(d.getTime())) return "";
    const m = Math.round((Date.now() - d.getTime()) / 60000);
    if (m < 1) return "刚刚"; if (m < 60) return m + " 分钟前";
    const h = Math.round(m / 60); if (h < 24) return h + " 小时前";
    const days = Math.round(h / 24); if (days < 8) return days + " 天前";
    return new Intl.DateTimeFormat("zh-CN", {month:"2-digit", day:"2-digit"}).format(d);
  };
  const theatreId = /^p-[0-9a-f]{24}$/, jobId = /^m-[0-9a-f]{32}$/;
  function title(j, isTheatre) {
    const name = j.title || j.name || j.sources?.[0]?.name || j.sources?.[0]?.file;
    return typeof name === "string" && name.trim() ? name : (isTheatre ? "未命名剧场项目" : "未命名项目");
  }
  async function json(url, signal) {
    const res = await fetch(url, {cache:"no-store", signal});
    if (!res.ok) throw Error("本机接口返回 " + res.status + "，请重试。");
    return res.json();
  }
  const toast = (m, k) => window.RS?.toast?.(m, k);

  // ---------- Shared project index (theatre projects + media jobs) ----------
  let all = [], loading = false, loadError = "";
  function normalise(theatre, jobs) {
    const rows = [];
    for (const p of theatre) if (p && typeof p.id === "string" && theatreId.test(p.id)) rows.push({
      kind:"theatre", id:p.id, title:title(p, true), at:stamp(p),
      status: p.source ? "imported" : "draft", statusText: p.source ? "已导入原片" : "待导入原片", tone: p.source ? "ok" : "",
      meta: [p.source?.width && p.source?.height ? p.source.width + "×" + p.source.height : "", p.layout === "erp-tb" ? "ERP 上下双目" : p.layout === "erp-mono" ? "ERP 单目" : p.layout === "planar" ? "平面原片" : "", Number.isInteger(p.nodeCount) && p.nodeCount ? p.nodeCount + " 个节点" : ""].filter(Boolean).join(" · "),
      thumb: p.source ? "/api/frame?" + new URLSearchParams({id:p.id, frame:"1"}) : ""
    });
    for (const j of jobs) if (j && typeof j.id === "string" && jobId.test(j.id) && flows.some(f => f.id === j.kind)) {
      const img = (j.artifacts || []).find(a => /\.(png|jpe?g|webp)$/i.test(a.file || "") && /sbs|left|panorama|preview|source/i.test((a.kind || a.role || a.file || "")));
      rows.push({
        kind:j.kind, id:j.id, title:title(j, false), at:stamp(j),
        status:j.status || "draft", statusText: stateLabel[j.status] || "已保存", tone: stateTone[j.status] || "",
        meta: j.sources?.length ? j.sources.length + " 项素材" : "未放入素材",
        thumb: img && typeof img.url === "string" && img.url.startsWith("/api/mediaflow/artifact?") ? img.url : ""
      });
    }
    rows.sort((a, b) => b.at.localeCompare(a.at));
    return rows;
  }
  async function loadAll() {
    if (loading) return;
    loading = true; loadError = ""; drawRecent();
    const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), 10000);
    try {
      const [p, m] = await Promise.allSettled([json("/api/projects", ctl.signal), json("/api/mediaflow/jobs", ctl.signal)]);
      if (p.status === "rejected" && m.status === "rejected") throw p.reason;
      all = normalise(p.status === "fulfilled" && Array.isArray(p.value.projects) ? p.value.projects : [],
                      m.status === "fulfilled" && Array.isArray(m.value.jobs) ? m.value.jobs : []);
      if (p.status === "rejected" || m.status === "rejected") loadError = "部分项目列表未能读取。";
    } catch (e) {
      loadError = e.name === "AbortError" ? "读取超时，请检查本机 Studio 是否运行。" : (e.message || "请确认工作站已启动。");
    } finally { clearTimeout(timer); loading = false; drawRecent(); drawFlows(); }
  }

  // ---------- Recent project cards ----------
  function thumbFor(row) {
    const f = flowOf(row.kind);
    const t = el("span", "pm-thumb");
    t.style.setProperty("--tone", f.tone);
    const art = el("span", "pm-thumb-art"); art.append(icon(f.icon)); t.append(art);
    if (row.thumb) {
      const img = new Image();
      img.alt = ""; img.loading = "lazy"; img.decoding = "async";
      img.onload = () => t.classList.add("has-img");
      img.onerror = () => img.remove();
      img.src = row.thumb; t.append(img);
    }
    t.append(el("span", "pm-thumb-kind", f.sub));
    return t;
  }
  function drawRecent() {
    const box = $("pm-cards"); if (!box) return;
    box.replaceChildren(); box.setAttribute("aria-busy", loading ? "true" : "false");
    const key = $("pm-search").value.trim().toLocaleLowerCase();
    const rows = all.filter(r => !key || (r.title + " " + r.id + " " + flowOf(r.kind).name + " " + flowOf(r.kind).cn).toLocaleLowerCase().includes(key));
    $("pm-recent-count").textContent = loading && !all.length ? "" : key ? rows.length + " 个匹配" : all.length + " 个项目";
    if (loading && !all.length) { for (let i = 0; i < 3; i++) box.append(el("div", "pm-card pm-skeleton")); return; }
    if (!rows.length) {
      const e = el("div", "pm-empty");
      e.append(icon("folder"), el("b", null, key ? "没有匹配的项目" : loadError ? "未能读取项目" : "还没有项目"),
        el("p", null, key ? "试试项目名称、素材文件名或工作流名称。" : loadError || "点「新建项目」选择模板开始。"));
      box.append(e); return;
    }
    for (const r of rows.slice(0, key ? 24 : 9)) {
      const f = flowOf(r.kind);
      const a = el("a", "pm-card"); a.href = dest(r.kind, r.id); a.style.setProperty("--tone", f.tone);
      const info = el("span", "pm-card-info");
      const top = el("span", "pm-card-top");
      const name = el("strong", null, r.title); name.title = r.title;
      const tag = el("span", "rs-tag", r.statusText); if (r.tone) tag.dataset.state = r.tone;
      top.append(name, tag);
      info.append(top, el("small", null, [f.name, r.meta, rel(r.at)].filter(Boolean).join(" · ")));
      a.append(thumbFor(r), info);
      box.append(a);
    }
    if (loadError) box.append(el("p", "pm-notice", loadError));
  }

  // ---------- Workflow list with live readiness ----------
  let caps = null;
  function drawFlows() {
    const box = $("pm-flow-list"); if (!box) return;
    box.replaceChildren();
    for (const f of flows) {
      const row = el("div", "pm-flow"); row.style.setProperty("--tone", f.tone);
      const main = el("a", "pm-flow-main"); main.href = "/?" + new URLSearchParams({kind:f.id});
      const tile = el("span", "pm-tile"); tile.append(icon(f.icon));
      const copy = el("span", "pm-flow-copy");
      const head = el("span", "pm-flow-head"); head.append(el("b", null, f.name));
      if (f.id === "theatre") head.append(el("span", "pm-flag", "旗舰"));
      copy.append(head, el("small", null, f.desc));
      const n = all.filter(r => r.kind === f.id).length;
      const meta = el("span", "pm-flow-meta");
      let state = "", text = "";
      if (f.id === "theatre") { text = n ? n + " 个项目" : "无项目"; }
      else if (caps) {
        const c = caps.find(w => w.kind === f.id);
        state = c ? (c.ready ? "ok" : "warn") : "";
        text = c ? (c.ready ? "就绪" : "未就绪") : "未知";
        if (c && typeof c.detail === "string") main.title = c.detail;
      } else text = "…";
      const tag = el("span", "rs-tag", text); if (state) tag.dataset.state = state;
      meta.append(tag);
      if (f.id !== "theatre" && n) meta.append(el("span", "pm-flow-n", n + " 个项目"));
      main.append(tile, copy, meta);
      const add = el("a", "pm-flow-add"); add.href = dest(f.id); add.title = "新建 " + f.name + " 项目"; add.setAttribute("aria-label", add.title); add.append(icon("plus"));
      row.append(main, add); box.append(row);
    }
  }
  async function loadCaps() {
    const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), 8000);
    try { const d = await json("/api/mediaflow/capabilities", ctl.signal); caps = Array.isArray(d.workflows) ? d.workflows : []; }
    catch { caps = []; } finally { clearTimeout(timer); drawFlows(); }
  }

  // ---------- Engine panel (fed by the shared status bar polling) ----------
  const GiB = 1073741824;
  function drawEngine(d) {
    if (!$("pm-engine-state")) return;
    const s = $("pm-engine-state");
    s.dataset.state = d.ready ? "ok" : "warn"; s.textContent = d.ready ? "就绪" : "未就绪";
    const list = $("pm-tools"); list.replaceChildren();
    const word = {ready:"就绪", installed:"已安装", not_wired:"未接入", not_installed:"未安装"};
    for (const t of d.tools || []) {
      const li = el("li"); const dot = el("i", "rs-dot"); dot.dataset.state = t.status === "ready" ? "ok" : t.status === "installed" ? "warn" : "off";
      li.append(dot, el("span", null, t.label), el("small", null, word[t.status] || t.status)); list.append(li);
    }
  }
  function drawMonitor(m) {
    const g = (m.usage?.gpus || [])[0] || (m.hardware?.gpus || [])[0];
    if (!g || !$("pm-engine-gpu")) return;
    $("pm-engine-gpu").textContent = String(g.name || "GPU").replace(/^NVIDIA\s+/i, "") + " · " + (g.vramBytes / GiB).toFixed(0) + " GB 显存";
    const used = Number(g.vramUsedBytes);
    if (Number.isFinite(used) && g.vramBytes) {
      $("pm-vram-fill").style.width = Math.min(100, 100 * used / g.vramBytes).toFixed(1) + "%";
      $("pm-vram-text").textContent = "显存占用 " + (used / GiB).toFixed(1) + " / " + (g.vramBytes / GiB).toFixed(1) + " GB" + (Number.isFinite(g.utilPercent) ? " · GPU " + Math.round(g.utilPercent) + "%" : "");
    }
  }
  document.addEventListener("rs:engine", e => drawEngine(e.detail));
  document.addEventListener("rs:monitor", e => drawMonitor(e.detail));
  if (window.RS?.engine) drawEngine(window.RS.engine);
  if (window.RS?.monitor) drawMonitor(window.RS.monitor);

  // ---------- New project dialog ----------
  let chosen = flows[1].id;
  function drawTemplates() {
    const box = $("pm-templates"); box.replaceChildren();
    for (const f of [flows[1], flows[2], flows[3], flows[4], flows[0]]) {
      const b = el("button", "pm-template"); b.type = "button"; b.style.setProperty("--tone", f.tone);
      b.setAttribute("role", "radio"); b.setAttribute("aria-checked", String(f.id === chosen)); b.dataset.kind = f.id;
      const tile = el("span", "pm-tile"); tile.append(icon(f.icon));
      b.append(tile, el("b", null, f.template), el("small", null, f.tdesc));
      if (f.id === "theatre") b.append(el("span", "pm-flag", "旗舰"));
      b.addEventListener("click", () => { chosen = f.id; drawTemplates(); box.querySelector("[aria-checked=true]")?.focus(); });
      b.addEventListener("dblclick", () => { chosen = f.id; go(); });
      box.append(b);
    }
    const f = flowOf(chosen);
    $("pm-template-note").textContent = f.id === "theatre" ? "将打开剧场制片向导：命名项目、选择原片格式与目标宽度。" : "将打开「" + f.name + "」工作区并建立新任务目录。";
  }
  function go() { location.href = dest(chosen); }
  function openNew() { drawTemplates(); $("pm-new-dialog").showModal(); $("pm-templates").querySelector("[aria-checked=true]")?.focus(); }
  $("pm-new-dialog")?.addEventListener("close", () => { if ($("pm-new-dialog").returnValue === "create") go(); });
  $("pm-templates")?.addEventListener("keydown", e => {
    const order = [flows[1], flows[2], flows[3], flows[4], flows[0]].map(f => f.id);
    const i = order.indexOf(chosen);
    if (e.key === "ArrowRight" || e.key === "ArrowDown") { chosen = order[(i + 1) % order.length]; drawTemplates(); $("pm-templates").querySelector("[aria-checked=true]").focus(); e.preventDefault(); }
    if (e.key === "ArrowLeft" || e.key === "ArrowUp") { chosen = order[(i + order.length - 1) % order.length]; drawTemplates(); $("pm-templates").querySelector("[aria-checked=true]").focus(); e.preventDefault(); }
    if (e.key === "Enter") { e.preventDefault(); go(); }
  });

  // ---------- Landing ----------
  function renderLanding() {
    $("pm-new").addEventListener("click", openNew);
    $("pm-open").addEventListener("click", () => { $("pm-search").focus(); $("pm-recent-title").scrollIntoView({block:"nearest", behavior:"smooth"}); });
    const intake = () => $("pm-intake-dialog").showModal();
    $("pm-intake").addEventListener("click", intake);
    $("pm-device-intake").addEventListener("click", intake);
    $("pm-search").addEventListener("input", drawRecent);
    $("pm-search").addEventListener("keydown", e => { if (e.key === "Escape") { e.target.value = ""; drawRecent(); e.target.blur(); } });
    $("pm-refresh").addEventListener("click", () => { void loadAll(); toast("已重新读取本机项目"); });
    document.addEventListener("keydown", e => {
      const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || "") || document.querySelector("dialog[open]");
      if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "n" || e.key === "N") { e.preventDefault(); openNew(); }
      if (e.key === "/") { e.preventDefault(); $("pm-search").focus(); }
    });
    drawFlows(); void loadAll(); void loadCaps();
  }

  if (!active) { renderLanding(); return; }

  // ---------- Workflow history view (/?kind=…) ----------
  const theatre = active.id === "theatre";
  $("landing").hidden = true; $("history-view").hidden = false;
  $("history-hero").style.setProperty("--tone", active.tone);
  $("large-icon").append(icon(active.icon)); $("workflow-sub").textContent = active.sub;
  $("workflow-title").textContent = active.name + (active.cn !== active.name ? " · " + active.cn : "");
  $("workflow-description").textContent = active.desc;
  $("history-review").hidden = !theatre;
  $("new-project").href = dest(active.id); document.title = active.name + " · ReScene Studio";
  const results = $("history-results"), search = $("history-search"), availability = $("availability");
  let rows = [], hLoading = false, err = "";
  function draw() {
    results.replaceChildren(); results.setAttribute("aria-busy", hLoading ? "true" : "false");
    const key = search.value.trim().toLocaleLowerCase();
    const matches = rows.filter(r => !key || (r.title + " " + r.id).toLocaleLowerCase().includes(key));
    $("history-count").textContent = hLoading ? "" : matches.length + (key ? " 个匹配" : " 个");
    const message = (h, detail) => { const d = el("div", "pm-empty"); d.append(icon("folder"), el("b", null, h), el("p", null, detail)); results.append(d); };
    if (hLoading && !rows.length) { message("正在读取历史项目", "只从本机 Studio 中读取。"); return; }
    if (err && !rows.length) { message("未能读取项目", err); return; }
    if (!matches.length) { message(key ? "没有匹配的历史项目" : "还没有历史项目", key ? "试试项目名称或素材文件名。" : "点「新建项目」开始。"); return; }
    for (const r of matches) {
      const a = el("a", "pm-row"); a.href = dest(active.id, r.id); a.style.setProperty("--tone", active.tone);
      a.append(thumbFor(r));
      const c = el("span", "pm-row-copy"); const t = el("strong", null, r.title); t.title = r.title;
      c.append(t, el("small", null, [r.meta, rel(r.at)].filter(Boolean).join(" · ")));
      const tag = el("span", "rs-tag", r.statusText); if (r.tone) tag.dataset.state = r.tone;
      const go = el("span", "pm-go"); go.append(icon("right"));
      a.append(c, tag, go); results.append(a);
    }
    if (err) results.append(el("p", "pm-notice", "未能更新历史列表：保留上次读取结果。"));
  }
  async function refresh() {
    if (hLoading) return;
    hLoading = true; err = ""; $("history-refresh").disabled = true; draw();
    const token = new AbortController(), timer = setTimeout(() => token.abort(), 10000);
    try {
      const data = await json(theatre ? "/api/projects" : "/api/mediaflow/jobs", token.signal);
      const received = theatre ? data.projects : data.jobs;
      if (!Array.isArray(received)) throw Error("本机项目列表格式异常。");
      rows = normalise(theatre ? received : [], theatre ? [] : received).filter(r => r.kind === active.id);
    } catch (e) {
      err = e.name === "AbortError" ? "读取超时，请检查本机 Studio 是否运行。" : e.message || "请确认工作站已启动。";
    } finally { clearTimeout(timer); hLoading = false; $("history-refresh").disabled = false; draw(); }
  }
  async function checkAdapter() {
    if (theatre) return;
    const token = new AbortController(), timer = setTimeout(() => token.abort(), 8000);
    try {
      const d = await json("/api/mediaflow/capabilities", token.signal);
      const cap = d.workflows?.find(w => w.kind === active.id);
      if (cap && cap.ready === false) {
        availability.textContent = "暂不可启动计算：" + (typeof cap.detail === "string" ? cap.detail : "未配置处理组件") + "。仍可查看历史项目和已生成的成果。";
        availability.hidden = false;
      } else availability.hidden = true;
    } catch { /* A capability check must not block reading local projects. */ }
    finally { clearTimeout(timer); }
  }
  search.addEventListener("input", draw);
  $("history-refresh").addEventListener("click", () => { void refresh(); void checkAdapter(); });
  document.addEventListener("keydown", e => {
    if (e.key === "/" && document.activeElement !== search && !e.ctrlKey) { e.preventDefault(); search.focus(); }
  });
  void refresh(); void checkAdapter();
})();
