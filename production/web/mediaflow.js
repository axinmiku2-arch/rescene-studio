"use strict";
(() => {
 const el = id => document.getElementById(id);
 const node = (tag, cls="", label="") => { const n=document.createElement(tag); if(cls)n.className=cls;if(label)n.textContent=label;return n;};
 const modes = [
  {id:"stereo-photo", name:"2D 转 3D 照片", sub:"STEREO PHOTO", intro:"普通照片生成左右眼视图，比对原图并导出并排图。", note:"选择一张原始照片。若模型或深度推理环境不可用，不会复制双眼来冒充立体。"},
  {id:"stereo-video", name:"2D 转 3D 视频", sub:"STEREO VIDEO", intro:"普通视频生成真实视差的双目视频，不是 360° 全景。", note:"选择一段原始视频；大文件建议复制到任务工作目录。"},
  {id:"gaussian", name:"高斯泼溅", sub:"GAUSSIAN SPLAT", intro:"计算采集素材，或载入已有高斯模型，从不同视角审查并导出。", note:"可导入 Quest 原生双目扫描、全景或含原生深度的短片 ZIP、RoomLab 采集 ZIP、高斯 PLY。已解算 COLMAP 数据可按 images/ 和 sparse/ 原结构复制到任务工作目录；PLY 导入不重新训练。"},
  {id:"panorama-photo", name:"全景照片", sub:"PANORAMA PHOTO", intro:"从标定位姿的照片或扫描包拼接球面全景，可检查覆盖和接缝。", note:"导入 Quest 双目全景源包或 RoomVision 手机采集 ZIP；带标定的关键帧资料应按原目录结构复制。也可导入已有 ERP 图做校验和预览。"}
 ];
 const url=new URL(location.href);
 const requestedKind=url.searchParams.get("kind");
 const requestedJob=url.searchParams.get("job");
 const wantNew=url.searchParams.get("new")==="1"&&!requestedJob;
 const validKind=modes.some(m=>m.id===requestedKind);
 const jobIdPattern=/^m-[a-f0-9]{32}$/;
 const routeError=(requestedKind&&!validKind)?"无法识别此工作流。可以从左侧重新选择。":
     (requestedJob&&(!validKind||!jobIdPattern.test(requestedJob)))?"项目链接无效。请从工作流历史重新打开。":"";
 const defaultKind=validKind?requestedKind:modes[0].id;
 const deliberateEmpty=new Set((wantNew||requestedJob||routeError)?[defaultKind]:[]);
 let deepLink=(!routeError&&requestedJob)?{kind:defaultKind,id:requestedJob}:null;
 let stickyRouteError=routeError;
 const state={mode:defaultKind,cap:null,jobs:[],selected:{},options:{},optionStamp:"",previewKey:"",tab:"",dispose:null,reset:null,poll:null,pending:false,refreshing:false,focusRequest:0};
 function updateLocation(kind,job,wantsNew=false){
  const qs=new URLSearchParams({kind});
  if(job)qs.set("job",job);
  else if(wantsNew)qs.set("new","1");
  history.replaceState(null,"","/mediaflow.html?"+qs.toString());
 }
 const current=()=>modes.find(x=>x.id===state.mode), cap=()=>state.cap?.find(x=>(x.kind||x.id)===state.mode);
 const focused=()=>state.jobs.find(j=>j.id===state.selected[state.mode]&&j.kind===state.mode);
 const running=j=>j&&["queued","running"].includes(j.status);
 const displayStatus=j=>j.status==="complete"&&j.metrics?.status==="preview-only"?"仅预览 · 未通过导出门槛":(status[j.status]||j.status);
 const pct=x=>Math.round(100*Math.max(0,Math.min(1,Number(x)||0)));
 const status={draft:"等候素材",queued:"排队中",running:"计算中",complete:"已完成",failed:"失败",cancelled:"已取消",blocked:"未就绪"};
 const global=(s,bad=false)=>{el("mf-global").textContent=s;el("mf-global").hidden=!s;el("mf-global").classList.toggle("is-error",bad);};
 const geterror=x=>typeof x==="string"?x:(x?.message||"操作失败");
 const artifactLabels={"source":"原素材","original":"原素材","source-preview":"原素材","left":"左眼","right":"右眼","sbs":"双目 SBS","stereo-sbs":"双目 SBS","preview_sbs":"双目 SBS 预览","report":"验收报告","splat-preview":"交互模型预览（精简）","model":"完整模型","panorama":"全景成品","panorama_preview":"覆盖预览（未验收）"};
 const bytes=b=>{b=Number(b);return !Number.isFinite(b)||b<0?"":b>=1073741824?(b/1073741824).toFixed(2)+" GB":b>=1048576?(b/1048576).toFixed(1)+" MB":b>=1024?Math.round(b/1024)+" KB":b+" B";};
 const stamp=j=>j.updatedAt||j.updated_at||j.createdAt||j.created_at||"";
 const iso=s=>{if(!s)return "";const d=new Date(s);return isNaN(d.valueOf())?"":d.toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"});};
 async function call(path, init={}) {
  const response=await fetch("/api/mediaflow/"+path,{credentials:"same-origin",cache:"no-store",...init});
  let data;try{data=await response.json();}catch(_e){throw Error("Studio 返回非 JSON 响应（"+response.status+"）。请确认打开的是新版 Studio。");}
  if(!response.ok||data.error)throw Error(geterror(data.error)||"请求失败");
  return data;
 }
 const post=(path,body)=>call(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
 function upsert(job) {
  if(!job||!job.id)return;
  const old=state.jobs.find(x=>x.id===job.id);
  const stampOld=old?.revision??old?.updated_at??old?.updatedAt, stampNew=job.revision??job.updated_at??job.updatedAt;
  if(stampOld!=null&&stampNew!=null&&typeof stampOld===typeof stampNew&&stampOld>stampNew)return;
  state.jobs=[{...old,...job},...state.jobs.filter(j=>j.id!==job.id)];
 }
 const choicesFor=f=>Array.isArray(f.choices)?f.choices:(Array.isArray(f.values)?f.values:Object.entries(f.choices||{}).map(([value,label])=>({value,label})));
 function buildOptions(force=false){
  const box=el("mf-options"),opts=cap()?.options||[], job=focused();
  const signature=state.mode+"/"+(job?.id||"")+"/"+JSON.stringify(opts);
  if(!force&&signature===state.optionStamp)return;
  state.optionStamp=signature;box.replaceChildren();
  if(!opts.length){box.append(node("p","mf-fine","使用该工作流的默认计算设置。"));return;}
  for(const f of opts){
   if(!f.key)continue;
   const lab=node("label","",f.label||f.key);
   let input;
   const choices=choicesFor(f);
   if(choices.length){
    input=node("select");if(f.default===null){const auto=node("option","","自动识别");auto.value="";input.append(auto);}
    for(const ch of choices){const v=typeof ch==="object"?ch.value:ch;const op=node("option","",String(typeof ch==="object"?ch.label??v:v));op.value=String(v);if(typeof v==="number")op.dataset.numeric="true";input.append(op);}
   }else{
    input=node("input");input.type=["bool","boolean","checkbox"].includes(f.type)?"checkbox":["number","float","integer","int"].includes(f.type)?"number":"text";
    for(const k of ["min","max","step"])if(f[k]!=null)input[k]=f[k];
    if(input.type==="number"&&!input.step)input.step=f.type==="int"||f.type==="integer"?"1":"any";
   }
   input.dataset.key=f.key;
   const v=(state.options[job?.id||state.mode]||{})[f.key]??job?.options?.[f.key]??f.default;
   if(input.type==="checkbox")input.checked=!!v;else if(v!=null)input.value=String(v);
   if(f.detail)lab.title=String(f.detail);
   input.addEventListener("change",()=>{state.options[job?.id||state.mode]=readOptions();});
   lab.append(input);box.append(lab);
  }
 }
 function readOptions(){
  const vals={};for(const f of el("mf-options").querySelectorAll("[data-key]")){
   if(f.type==="checkbox")vals[f.dataset.key]=f.checked;
   else if(f.value!=="")vals[f.dataset.key]=f.type==="number"||f.selectedOptions?.[0]?.dataset.numeric==="true"?Number(f.value):f.value;
  }return vals;
 }
 function drawModes(){
  const n=el("mf-modes");n.replaceChildren();
  modes.forEach((m,i)=>{
   const b=node("button","mf-mode");b.type="button";b.dataset.mode=m.id;b.setAttribute("aria-pressed",m.id===state.mode?"true":"false");
   const text=node("span");text.append(node("strong","",m.name),node("small","",m.sub));b.append(node("span","mf-num",String(i+1).padStart(2,"0")),text);
   b.addEventListener("click",()=>changeMode(m.id));n.append(b);
  });
 }
 function renderMode(){
  const m=current(),env=el("mf-env"), c=cap();
  el("mf-mode-index").textContent=m.sub;el("mf-mode-title").textContent=m.name;el("mf-mode-intro").textContent=m.intro;
  el("mf-workflow-history").href="/?"+new URLSearchParams({kind:m.id}).toString();
  env.dataset.state=c?.ready===true?"ready":c?"blocked":"loading";
  env.textContent=c?.ready===true?"环境就绪":c?"环境待配置":"读取计算环境…";
  el("mf-src-note").textContent=m.note;
  el("mf-env-detail").textContent=typeof c?.detail==="string"?c.detail:Array.isArray(c?.detail)?c.detail.join("；"):"";
  el("mf-env-detail").hidden=!el("mf-env-detail").textContent;
 }
 function renderSources(){
  const j=focused(), box=el("mf-sources"), dir=el("mf-src-directory");
  box.replaceChildren();dir.textContent="";
  const draft=j?.status==="draft";
  dir.hidden=!draft||!j.sourceDir;
  if(!dir.hidden){
   dir.append(node("div","","复制素材到此目录后，点「扫描工作目录」"),node("code","",j.sourceDir));
   const cp=node("button","mf-button mf-quiet","复制目录路径");cp.type="button";dir.append(cp);
   cp.addEventListener("click",async()=>{try{await navigator.clipboard.writeText(j.sourceDir);cp.textContent="已复制";}catch(_e){const selection=window.getSelection(),range=document.createRange();range.selectNodeContents(dir.querySelector("code"));selection.removeAllRanges();selection.addRange(range);cp.textContent="路径已选中 · Ctrl+C";}});
  }
  el("mf-prepare").textContent=j?"另建一个项目":"新建项目";
  el("mf-entry-intent").hidden=!!j||!deliberateEmpty.has(state.mode)||!!stickyRouteError;
  el("mf-prepare").disabled=state.pending||!cap();
  el("mf-rescan").hidden=!draft;el("mf-rescan").disabled=state.pending;
  el("mf-upload").hidden=!draft;el("mf-upload").querySelector("button").disabled=state.pending||!el("mf-files").files.length;
  if(!j)return;
  if(!j.sources?.length){box.append(node("div","mf-fine","此任务尚未发现素材。"));return;}
  for(const s of j.sources){
   const line=node("div","mf-source");line.append(node("span","",String(s.name||s.file||"素材")));const sz=bytes(s.bytes??s.size);
   if(sz)line.append(node("small","",sz));box.append(line);
  }
 }
 function renderQueue(){
  const target=el("mf-jobs"),detail=el("mf-job-detail"),j=focused(), modeJobs=state.jobs.filter(k=>k.kind===state.mode).sort((a,b)=>String(stamp(b)).localeCompare(String(stamp(a))));
  target.replaceChildren();detail.replaceChildren();detail.hidden=!j;
  if(!modeJobs.length){target.append(node("p","mf-fine","此工作流暂无任务。"));return;}
  for(const k of modeJobs){
   const b=node("button","mf-job");b.type="button";b.dataset.id=k.id;b.setAttribute("aria-pressed",k.id===j?.id?"true":"false");
   const name=k.sources?.[0]?.name||k.title||("任务 "+k.id.slice(-7));
   b.append(node("strong","",String(name)),node("small","", [displayStatus(k), running(k)?pct(k.progress)+"%":"",iso(stamp(k))].filter(Boolean).join(" · ")));
   b.addEventListener("click",()=>selectJob(k.id));target.append(b);
  }
  if(!j)return;
  detail.append(node("strong","",displayStatus(j)));
  if(running(j)){const p=node("progress");p.max=1;p.value=Math.max(0,Math.min(1,Number(j.progress)||0));p.setAttribute("aria-label","当前计算进度");detail.append(p);}
  if(j.message)detail.append(node("p","mf-fine "+(j.status==="failed"?"mf-error":""),String(j.message)));
  const result=typeof j.summary==="string"?j.summary:"";
  if(result&&result!==j.message)detail.append(node("p","mf-fine",result));
  const m=j.metrics||{};const lines=[];
  if(m.coverageDegrees)lines.push(m.coverageDegrees+"° 输出范围");
  if(typeof m.coverage==="number")lines.push("有效覆盖 "+(m.coverage<=1?pct(m.coverage):Math.round(m.coverage))+"%");
  if(m.frameCount)lines.push(m.frameCount+" 帧");
  if(m.width&&m.height)lines.push(m.width+" × "+m.height); else if(Array.isArray(m.pixelSize)&&m.pixelSize.length===2)lines.push(m.pixelSize.join(" × "));
  if(m.metricPreview)lines.push((m.trainedThisRun?"3DGS 已训练":"几何速览 · 未训练")+" · "+m.vertices+" 颗 · 头显 "+m.metricPreview.meshSplats+" 颗");
  if(m.rigAdjustment?.testAfter?.length)lines.push("复核边 P95 "+m.rigAdjustment.testAfter[2].toFixed(2)+" px");
  if(m.lrDepth)lines.push("双目估深 · 稀疏锚点 "+(m.sparseDepth?.inputPoints||0));
  if(m.stereo?.overlap)lines.push("双眼覆盖 "+(m.stereo.overlap.coveredFraction*100).toFixed(3)+"%");
  if(Number.isFinite(m.stereo?.disparity?.verticalP95Px))lines.push("垂直视差 P95 "+m.stereo.disparity.verticalP95Px.toFixed(2)+" px");
  if(m.gaussians||m.splatCount||m.previewGaussians)lines.push((m.gaussians||m.splatCount||m.previewGaussians)+" 个高斯");
  if(lines.length)detail.append(node("p","mf-fine",lines.join(" · ")));
 }
 function routeSafe(raw){
  try{const u=new URL(raw,location.origin);return raw&&u.origin===location.origin&&u.pathname.startsWith("/api/mediaflow/")?u.pathname+u.search:null;}catch(_e){return null;}
 }
 function category(a){
  const p=String(a.role||"").toLowerCase().replaceAll("_","-"), r=String(a.file||"").toLowerCase();
  if(p==="splat-preview"||r.endsWith(".rgs"))return "gaussian";
  if((p==="panorama"||p==="panorama-preview"||p.includes("erp"))&&/\.(?:jpe?g|png|webp)$/i.test(r))return "sphere";
  if(/\.(?:jpe?g|png|webp|gif)$/i.test(r))return "image";
  if(p==="sbs"&&/\.(?:mp4|m4v)$/i.test(r))return ""; if(/\.(?:mp4|webm|m4v)$/i.test(r))return "video";
  return "";
 }
 const title=a=>a.label||artifactLabels[a.role]||a.file;
 function viewEmpty(head,body){
  const b=node("div","mf-empty");b.append(node("b","",head),node("span","",body));return b;
 }
 function renderPreview(force=false){
  const j=focused(), tabs=el("mf-preview-tabs"), downloads=el("mf-artifacts"), view=el("mf-view"), reset=el("mf-reset-view");
  const all=(j?.artifacts||[]).filter(a=>routeSafe(a.url)), shows=all.filter(a=>category(a));
  const pref=shows.find(a=>a.role==="metric-splats")||shows.find(a=>["sphere","gaussian"].includes(category(a)))||shows.find(a=>String(a.role).toLowerCase().includes("sbs"))||shows[0];

   const byRole=r=>shows.find(a=>String(a.role).toLowerCase().replaceAll("_","-")===r);
   const left=byRole("left")||byRole("left-eye")||byRole("source-preview")||byRole("original"), right=byRole("right")||byRole("right-eye");
   const canCompare=Boolean(left&&right&&category(left)===category(right)&&["image","video"].includes(category(left)));
   const compare=canCompare&&state.tab==="@eyes";
  const active=shows.find(a=>a.file===state.tab)||pref;if(!compare)state.tab=active?.file||"";
  const key=String(j?.id)+"/"+JSON.stringify(all.map(a=>[a.file,a.role,a.url]))+"/"+state.tab;
  // The file identity is stable across status polling so video and orbit state are not reset.
  if(!force&&state.previewKey===key)return;
  state.previewKey=key;state.dispose?.();state.dispose=null;state.reset=null;reset.hidden=true;
  tabs.replaceChildren();downloads.replaceChildren();view.replaceChildren();
  for(const a of shows){
   const b=node("button","mf-button mf-quiet",String(title(a)));b.type="button";b.setAttribute("aria-pressed",!compare&&a===active?"true":"false");
   b.addEventListener("click",()=>{state.tab=a.file;renderPreview();});tabs.append(b);
  }

   if(canCompare){
    const b=node("button","mf-button mf-quiet","左右眼对照");b.type="button";b.setAttribute("aria-pressed",compare?"true":"false");
    b.addEventListener("click",()=>{state.tab="@eyes";renderPreview();});tabs.prepend(b);
   }
  for(const a of all){const l=node("a","mf-download",String(title(a))+" ↓");l.href=routeSafe(a.url)+(a.url.includes("?")?"&":"?")+"download=1";l.download=String(a.file).split(/[\\/]/).pop();downloads.append(l);}

   if(compare){
    const grid=node("div","mf-compare");
    const style=category(left), items=[];
    for(const [a, lab] of [[left,"左眼 · 原始视角"],[right,"右眼 · 生成视角"]]){
     const cell=node("section");cell.append(node("h3","",lab));
     const item=node(style==="video"?"video":"img");
     if(style==="video"){item.preload="metadata";item.playsInline=true;item.muted=true;item.controls=a===left;}
     else item.alt=lab;
     item.addEventListener("error",()=>{if(item.isConnected)cell.replaceChildren(viewEmpty("浏览器无法解码"+lab,"可下载成果检查。"));});
     item.src=routeSafe(a.url);cell.append(item);grid.append(cell);items.push(item);
    }
    if(style==="video"){
     const [l,r]=items;
     const sync=()=>{if(!Number.isFinite(r.duration))return;if(Math.abs(l.currentTime-r.currentTime)>.07)r.currentTime=l.currentTime;};
     for(const event of ["loadedmetadata","seeking","seeked","timeupdate"])l.addEventListener(event,sync);
     r.addEventListener("loadedmetadata",()=>{sync();if(!l.paused)r.play().catch(()=>{});});
     l.addEventListener("play",()=>{sync();r.play().catch(()=>{});});l.addEventListener("pause",()=>{r.pause();sync();});l.addEventListener("ended",()=>r.pause());
     l.addEventListener("ratechange",()=>{r.playbackRate=l.playbackRate;});
     state.dispose=()=>{l.pause();r.pause();};
    }
    el("mf-preview-note").textContent=style==="video"?"左侧播放、暂停或跳转时，右侧跟随。此对照无声；完整导出的音轨保留情况见验收报告。":"双眼画面并排，便于看清视差和遮挡边缘。";
    view.append(grid);return;
   }
  if(!active){el("mf-preview-note").textContent="选择一个有预览成果的任务。";view.append(viewEmpty("暂无预览","真实计算成果会显示在这里。"));return;}
  const style=category(active), url=routeSafe(active.url);
  el("mf-preview-note").textContent=(style==="sphere"?"拖拽环视，滚轮调整视野。":style==="gaussian"?(active.role==="metric-splats"?"按采集点进入 · 拖拽转头，滚轮每格前后 4.5 cm，Home 回中。头显代理仅保留 DC 颜色。":"归一化预览 · 拖拽旋转，滚轮拉近或拉远。"):"可在预览标签切换输出。")+(j?.metrics?.status==="preview-only"?" 当前只供检查，不是验收成品。":"");
  const addVisual=(tag)=>{
   const x=node(tag);x.addEventListener("error",()=>{if(x.isConnected)view.replaceChildren(viewEmpty("浏览器无法解码预览","可下载相应文件检查。"));});return x;
  };
  if(style==="image"){const im=addVisual("img");im.alt=String(title(active));im.src=url;view.append(im);}
  if(style==="video"){const video=addVisual("video");video.controls=true;video.preload="metadata";video.playsInline=true;video.src=url;view.append(video);}
  if(style==="sphere"||style==="gaussian"){
   const report=err=>{if(state.previewKey!==key)return;let msg="";try{msg=geterror(err);}catch(_e){};view.replaceChildren(viewEmpty("交互预览未打开",msg||"可下载相应文件检查。"));reset.hidden=true;if(style==="sphere"){const flat=addVisual("img");flat.alt=String(title(active));flat.src=url;view.append(flat);}};
   if(!window.ReSceneMediaViewers){report("预览模块尚未加载");return;}
   try{
    const viewer=style==="sphere"?window.ReSceneMediaViewers.panorama(view,url,{coverage: Number(j.metrics?.coverageDegrees)||360},report):window.ReSceneMediaViewers.gaussian(view,url,{},report);
    state.dispose=viewer.dispose;state.reset=viewer.reset;reset.hidden=false;
   }catch(e){report(e);}
  }
 }
 function render(force=false){
  renderMode();buildOptions(force);renderSources();renderQueue();renderPreview();
  const c=cap(), j=focused(), draft=j?.status==="draft", btn=el("mf-launch"), note=el("mf-launch-note");
  for(const inp of el("mf-options").querySelectorAll("input,select"))inp.disabled=state.pending||!!j&&!draft;
  btn.disabled=state.pending||!draft||!j?.sources?.length||c?.ready!==true;
  note.textContent=j?.status==="draft"&&!j.sources?.length?"导入素材后才能开始。":!j?"先建立任务，或在左侧任务记录中选择。":!draft?"这个任务设置已固定；如需改参，另建任务。":c?.ready!==true?"计算环境未就绪。":"只处理此任务的素材。";
 }
 async function loadJob(id,kind){
  const result=await call("job?id="+encodeURIComponent(id)),job=result.job||result;
  if(job?.id!==id||(kind&&job.kind!==kind))throw Error("此项目不属于当前工作流，未打开。");
  upsert(job);
  return job;
 }
 async function selectJob(id){
  const kind=state.mode;
  if(!state.jobs.some(j=>j.id===id&&j.kind===kind))return;
  const serial=++state.focusRequest;
  deepLink=null;stickyRouteError="";deliberateEmpty.delete(kind);
  state.selected[kind]=id;state.tab="";updateLocation(kind,id);
  el("mf-files").value="";el("mf-upload-state").textContent="";global("");render();
  try{await loadJob(id,kind);if(state.focusRequest===serial)render();}catch(e){if(state.focusRequest===serial)global(geterror(e),true);}
 }
 function changeMode(id){
  if(id===state.mode)return;
  deepLink=null;stickyRouteError="";state.focusRequest++;
  state.mode=id;state.tab="";global("");drawModes();
  const j=focused()||(!deliberateEmpty.has(id)&&state.jobs.find(k=>k.kind===id));
  if(j)void selectJob(j.id);else{updateLocation(id,null,deliberateEmpty.has(id));render(true);}
 }
 async function refresh(all=false){
  if(state.refreshing)return;
  state.refreshing=true;
  const errors=[];
  if(all){
   try{const data=await call("capabilities");state.cap=Array.isArray(data.workflows)?data.workflows:[];}catch(e){errors.push(geterror(e));}
  }
  try{
   const data=await call("jobs");const list=Array.isArray(data.jobs)?data.jobs:[];
   for(const item of list)upsert(item);
   if(deepLink){
    const request=deepLink,serial=state.focusRequest;
    deepLink=null;
    try{
     // The collection has a recent history limit. Resolve explicit links from the real job API.
     const job=await loadJob(request.id,request.kind);
     if(serial===state.focusRequest&&state.mode===request.kind){
      state.selected[request.kind]=job.id;deliberateEmpty.delete(request.kind);
     }
    }catch(_e){
     if(serial===state.focusRequest&&state.mode===request.kind)stickyRouteError="项目不存在或不属于此工作流。请从项目历史重新打开。";
    }
   }else{
    if(!focused()&&!state.pending&&!deliberateEmpty.has(state.mode)){const x=state.jobs.find(j=>j.kind===state.mode);if(x)state.selected[state.mode]=x.id;}
    const j=focused();if(j&&!state.pending)await loadJob(j.id,j.kind);
   }
  }catch(e){errors.push(geterror(e));}
  state.refreshing=false;
  if(errors.length||stickyRouteError)global(errors[0]||stickyRouteError,true);else if(all)global("");
  render();
 }
 async function perform(fn){
  if(state.pending)return;state.pending=true;global("");render();
  try{await fn();}catch(e){global(geterror(e),true);}finally{state.pending=false;render();}
 }
 el("mf-refresh").addEventListener("click",()=>refresh(true));
 el("mf-reset-view").addEventListener("click",()=>state.reset?.());
 el("mf-prepare").addEventListener("click",()=>perform(async()=>{
  const kind=state.mode, options=readOptions();
  if(!el("mf-run").reportValidity())return;
  const r=await post("create",{kind,options});upsert(r.job||r);
  const j=r.job||r;state.options[j.id]={...options};if(kind===state.mode)await selectJob(j.id);
 }));
 el("mf-rescan").addEventListener("click",()=>perform(async()=>{const id=focused()?.id;if(id)await loadJob(id);}));
 el("mf-files").addEventListener("change",renderSources);
 el("mf-upload").addEventListener("submit",e=>{
  e.preventDefault();
  const selected=Array.from(el("mf-files").files),id=focused()?.id;
  if(!selected.length||!id)return;
  void perform(async()=>{

   await loadJob(id);
   const key=x=>String(x).normalize("NFC").toUpperCase();
   const draft=state.jobs.find(j=>j.id===id);
   const known=new Set((draft?.sources||[]).map(s=>key(s.name||s.file)));
   const duplicates=[];
   for(const f of selected){const k=key(f.name);if(known.has(k))duplicates.push(f.name);known.add(k);}
   if(duplicates.length)throw Error("不会覆盖同名素材："+duplicates.join("、")+"。请取消重复项、改名，或另建任务。");
   const info=el("mf-upload-state");let uploaded=0;
   try{for(const f of selected){
    info.textContent="正在导入 "+(uploaded+1)+"/"+selected.length+" · "+f.name;
    await call("source?id="+encodeURIComponent(id)+"&name="+encodeURIComponent(f.name),{method:"PUT",headers:{"Content-Type":"application/octet-stream"},body:f});uploaded++;
   }}finally{info.textContent="已导入 "+uploaded+"/"+selected.length+" 个文件。";await loadJob(id);}
   el("mf-files").value="";
  });
 });
 el("mf-run").addEventListener("submit",e=>{
  e.preventDefault();const id=focused()?.id,options=readOptions();if(!id)return;
  void perform(async()=>{const r=await post("start",{id,options});if(r.job)upsert(r.job);await loadJob(id);});
 });
 drawModes();render();if(stickyRouteError)global(stickyRouteError,true);void refresh(true);state.poll=setInterval(()=>{if(!document.hidden&&!state.pending)void refresh(false);},2800);
})();
