'use strict';
const $=id=>document.getElementById(id);
const widths=[960,1920,3840,5760,7680];
const layouts={'unknown':'未知／先检测','planar':'普通平面视频','erp-mono':'360° 单目 ERP · 2:1','erp-tb':'360° 双目上下 ERP · 1:1'};
const states={new:'新建',draft:'草案',idle:'空闲',pending:'待处理',queued:'等待执行',running:'运行中',done:'已完成',completed:'已完成',failed:'失败',stale:'需复核',approved:'已确认',stopped:'已停止',blocked:'缺少条件',cancelled:'已取消',interrupted:'已中断',ready:'就绪',missing:'未安装',available:'已就绪',installed:'已安装',unknown:'未核对',scanning:'审片中',planning:'规划中',rendering:'渲染中',starting:'正在启动',indexing:'正在建立帧索引',paused:'已在安全边界暂停',complete:'执行已结束'};
const stages={analysis:'原片分析',index:'索引',storyboard:'分镜',plan:'制作计划','shot-plan':'镜头计划','shot-render':'镜头渲染',render:'镜头渲染',assemble:'合成',qc:'质量检查',deliver:'交付',export:'导出'};
const activeNames=new Set(['queued','running','processing','scanning','planning','rendering','starting','preparing','validating','stopping','cancelling']);
const defaultGrade={yaw:0,brightness:0,contrast:1,saturation:1};
let S={sync:0,list:[],project:null,nodeId:null,busy:null,task:null,poll:null,view:'production',inspectorKey:null,dirty:false,graphKey:null,modelData:null,models:new Set(),monitorBusy:false};
let noticeTimer=0,produceSnapshot=null;
function el(tag,value,cls){const n=document.createElement(tag);if(cls)n.className=cls;if(value!==undefined&&value!==null)n.textContent=value;return n;}
function icon(name){const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');const use=document.createElementNS('http://www.w3.org/2000/svg','use');use.setAttribute('href','#i-'+name);svg.append(use);svg.setAttribute('aria-hidden','true');return svg;}
function line(root,key,value){if(value===undefined||value===null||value==='')return;const n=el('div',null,'stat-row');n.append(el('span',key),el('strong',value));root.append(n);}
function status(v){const k=typeof v==='string'?v:(v?.status||v?.state);return states[k]||k||'未报告';}
function raw(v){return v?.status||v?.state||'';}
function text(v){return typeof v==='string'?v:'';}
function real(v){return typeof v==='number'&&Number.isFinite(v);}
function size(x){if(!real(x)||x<0)return '—';if(x<1024)return x+' B';return x<1024**2?(x/1024).toFixed(1)+' KiB':x<1024**3?(x/1024**2).toFixed(1)+' MiB':(x/1024**3).toFixed(2)+' GiB';}
function sec(x){if(!real(x)||x<0)return '';const m=Math.floor(x/60), s=(x-m*60).toFixed(1).padStart(4,'0');return m+':'+s;}
function pct(x){return real(x)&&x>=0?Math.round(x)+'%':'—';}
function fmt(v,l){if(!v)return '继承项目';const width=typeof v==='object'?v.width:parseInt(v,10),height=typeof v==='object'?v.height:((l==='erp-mono')?width/2:width);return width&&height?width+'×'+height:width?String(width):String(v);}
function validProject(p){return p&&typeof p.id==='string'&&p.id.length>0;}
function sourceGuide(){const p=S.project||{};return p.sourceGuide?.folder||p.sourceFolder||p.sourceDirectory||'';}
function nodes(p=S.project){return Array.isArray(p?.nodes)?p.nodes:Array.isArray(p?.graph?.nodes)?p.graph.nodes:[];}
function getNode(){return nodes().find(n=>n.id===S.nodeId)||null;}
function depends(n){return (Array.isArray(n?.dependsOn)?n.dependsOn:Array.isArray(n?.dependencies)?n.dependencies:[]).map(x=>typeof x==='string'?x:x?.id).filter(Boolean);}
function typeOf(n){return text(n?.stage)||text(n?.type)||'node';}
function isRender(n){return ['render','shot-render'].includes(typeOf(n));}
function active(){return activeNames.has(raw(S.task))||!!S.task?.running||!!S.project?.running;}
function availablePlan(){const p=S.project;return !!p&&(!!p.source||!!p.index||!!p.indexSummary||!!p.analysis||nodes(p).length>0);}
function canProduce(){const p=S.project;if(!p||!nodes(p).length)return false;if(typeof p.canProduce==='boolean')return p.canProduce;if(p.canRenderNative===false)return false;return /^erp-(?:mono|tb)$/.test(p.layout)&&nodes(p).some(isRender);}
function message(s,error=false){const n=$('notice');n.textContent=s;n.hidden=false;n.classList.toggle('error',error);clearTimeout(noticeTimer);noticeTimer=setTimeout(()=>{n.hidden=true;},error?10000:5000);}
function responseError(data,r){if(!data)return '本地服务没有返回结果（HTTP '+r.status+'）';return text(data.error)||text(data.message)||text(data.detail)||'本地操作失败（HTTP '+r.status+'）';}
async function api(path,body){
 const a=body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
 let r; try{r=await fetch(path,a);}catch(e){throw new Error('无法连接本地制片服务。请确认启动窗口仍在运行。');}
 let data;try{data=await r.json();}catch(e){throw new Error(responseError(null,r));}if(!r.ok||data?.ok===false)throw new Error(responseError(data,r));return data;
}
function options(target,pairs,value){const safe=String(value??'');target.replaceChildren(...pairs.map(([id,label])=>{const o=el('option',label);o.value=String(id);return o;}));if([...target.options].some(x=>x.value===safe))target.value=safe;}
function choices(l,inherit=false){return [...(inherit?[['','继承项目']]:[]),...widths.map(w=>[w,fmt(w,l)])];}
function folderNav(which){
 S.view=which;const ids={project:['project-nav','project-panel'],production:['production-nav','production-panel'],monitor:['monitor-nav','monitor-panel']};
 for(const key of Object.keys(ids))$(ids[key][0]).classList.toggle('selected',key===which);
 const inGraph=which==='production'&&String(productionScope()?.mode||'').startsWith('production');
 $('production-nav').classList.toggle('selected',which==='production'&&!inGraph);
 $('node-workspace-nav').classList.toggle('selected',inGraph);

 $(ids[which][1]).scrollIntoView({behavior:matchMedia('(prefers-reduced-motion:reduce)').matches?'auto':'smooth',block:'nearest'});
}
function controls(){
 const p=S.project,b=S.busy||active(), known=!!p, node=getNode();
 $('new-project').disabled=!!S.busy;
 $('scan').disabled=!known||!!b;
 $('plan').disabled=!availablePlan()||!!b;
 $('produce').disabled=!canProduce()||!!b;
 $('stop').disabled=!known||!active()||S.busy==='stop';
 $('global-resolution').disabled=!known||!!b;
 $('save-global').disabled=!known||!!b;
 $('copy-path').disabled=!known||!sourceGuide();
 const immutable=node&&['analysis','index'].includes(typeOf(node));
 for(const x of $('node-form').querySelectorAll('input, textarea, select, button'))x.disabled=!node||!!b||!!immutable;
 $('review-open').disabled=!revCandidate(node);
 if(immutable)$('node-notice').textContent='这项记录来自实际审片，不能手动改写。';
}
function projects(){
 const list=$('projects');list.replaceChildren();
 if(!S.list.length){list.append(el('p','尚无制片项目。','muted'));return;}
 for(const p of S.list) {
  if(!validProject(p))continue;
  const b=el('button',null,'project-row');b.type='button';b.dataset.project=p.id;b.setAttribute('aria-current',String(p.id===S.project?.id));
  const copy=el('div');copy.append(el('strong',p.title||p.id),el('small',layouts[p.layout]||'制片项目'));b.append(icon('folder'),copy);b.onclick=()=>openProject(p.id);list.append(b);
 }
}
function renderHeader(){
 const p=S.project;
 $('current-title').textContent=p?.title||'360° 制片工作站';
 $('project-code').textContent=p?'RE / '+p.id.toUpperCase():'RE / PRODUCTION';
 $('project-caption').textContent=p?'本地制片空间 · '+(layouts[p.layout]||'输入待确认'):'创建项目，开始从已核对的原片建立镜头计划。';
 const badge=$('project-badge');badge.hidden=!p;badge.textContent=p?'REV '+String(p.revision??'—'):'';
 const info=p?.indexSummary||p?.analysis?.summary||p?.index?.summary||p?.analysis||{};
 const src=p?.source||p?.sourceInput||{};
 const facts=$('facts'); facts.replaceChildren();
 const dim=info.width&&info.height?info.width+'×'+info.height:src.width&&src.height?src.width+'×'+src.height:'';
 const items=[['源片',src.name||p?.sourceGuide?.name],['源规格',dim],['时长',sec(info.durationSeconds??info.duration_s??info.duration??src.durationSeconds)],['索引帧',info.frameCount??info.frame_count??info.totalFrames??src.frameCount],['输出',p?.resolution&&fmt(p.resolution,p.layout)]];
 for(const [k,v] of items)if(v!==undefined&&v!==null&&v!==''){const it=el('div');it.append(el('span',k),el('strong',String(v)));facts.append(it);}
 $('source-path').textContent=sourceGuide()||'创建或选择项目后显示';
 $('source-status').textContent=text(p?.sourceGuide?.message)||text(p?.sourceIssue)||((p?.source?.name||p?.sourceInput?.name)?'已识别源片：'+(p.source?.name||p.sourceInput?.name):p?'把视频放入路径后，点击「启动审片」。':'');
 $('graph-revision').textContent=p?.revision!==undefined?(p.approvedRevision===p.revision?'已确认 / R'+p.revision:'R'+p.revision):'未生成';
 if($('global-resolution')!==document.activeElement){
  const key=JSON.stringify([p?.id,p?.resolution,p?.layout]);
  if($('global-resolution').dataset.key!==key){
   options($('global-resolution'),choices(p?.layout),typeof p?.resolution==='object'?p?.resolution?.width:p?.resolution||5760);
   $('global-resolution').dataset.key=key;
  }
 }
 $('global-note').textContent=p&&!/^erp-(?:mono|tb)$/.test(p.layout)?'平面或未知来源可以审片和规划；当前不能直接生成真 360 母版。':'未设置独立规格的渲染节点使用项目分辨率。';
 const issue=p?.productionBlocked||p?.produceBlockedReason;
 $('produce').title=text(issue)||(!p?'请先创建项目':!nodes(p).length?'请先完成审片并生成节点计划':!canProduce()?'尚无符合条件的真实 360 母版任务':'将确认当前计划，并运行可执行镜头');
}
function renderEvidence(){
 const p=S.project, n=getNode(), host=$('evidence-strip'), box=$('evidence-detail');
 const frames=Array.isArray(p?.previewFrames)?p.previewFrames.filter(f=>Number.isInteger(f?.frame)&&/^\/api\/frame\?id=[a-zA-Z0-9_-]+&frame=[0-9]+$/.test(f?.href||'')).slice(0,10):[];
 const ev=p?.planEvidence;
 const key=JSON.stringify([p?.id,frames,ev,n?.firstFrame,n?.lastFrame]);
 if(host.dataset.key===key)return;host.dataset.key=key;
 host.hidden=!frames.length&&!ev;box.replaceChildren();
 if(frames.length){
  const row=el('div',null,'evidence-frames');
  for(const f of frames){
   const b=el('button',null,'evidence-frame');b.type='button';b.title='查看实际源片抽帧 F'+f.frame;
   if(real(n?.firstFrame)&&f.frame>=n.firstFrame&&f.frame<=n.lastFrame)b.classList.add('in-range');
   const img=document.createElement('img');img.src=f.href;img.alt='真实源片抽帧 F'+f.frame;img.loading='lazy';
   b.append(img,el('span','F'+f.frame));b.onclick=()=>{
    const big=document.createElement('img');big.src=f.href;big.alt=img.alt;
    $('frame-content').replaceChildren(big);$('frame-title').textContent=img.alt;$('frame-dialog').showModal();
   };row.append(b);
  }
  box.append(row);
 }
 if(ev){
  const sub=el('details',null,'plan-evidence');sub.append(el('summary',ev.provider?'审片证据 · '+ev.provider+' 规划草案':'审片证据 · 基础节点框架'));
  for(const entry of [ev.vision,ev.overview,ev.scriptDraft,ev.reason])if(text(entry))sub.append(el('p',entry,'fineprint'));
  box.append(sub);
 }
}
function graphEmpty(){
 const node=el('div',null,'graph-empty');const i=icon('nodes');node.append(i,el('h3','等待真实审片资料'),el('p','先在左栏放入原片并启动审片。节点图只显示项目里实际生成的计划和依赖。'));return node;
}
const selectedRenderNodes=new Set();
const hierarchy=()=>window.StudioHierarchy;
function productionScope(){return hierarchy()?.getScope?.()||{};}
function refreshBranchControls(n=getNode()){
 const scope=productionScope();
 if($('selected-shot-count'))$('selected-shot-count').textContent=selectedRenderNodes.size+' 个待制片';
 if($('produce-selected'))$('produce-selected').disabled=!selectedRenderNodes.size||!canProduce()||active()||!!S.busy;
 if($('assemble-adopted'))$('assemble-adopted').disabled=active()||!!S.busy||!S.project?.approvedRevision||
    !nodes().filter(isRender).length||!nodes().filter(isRender).every(n=>n.adopted||n.artifact);
 if($('produce-shot')){
  const nSelected=renderForScope();
  $('produce-shot').disabled=!nSelected||!canProduce()||active()||!!S.busy;
 }
 const container=$('branch-adoption'), select=$('adopt-branch'), adopt=$('adopt-shot');
 if(container&&select&&adopt){
  const render=n&&(isRender(n)?n:findSiblingRender(n.id));
  const branches=Array.isArray(render?.branches)?render.branches:[];
  container.hidden=!render||!branches.length;
  const old=select.value;
  const eligible=branches.filter(b=>!b.isAdopted&&b.status==='available');
  const signature=JSON.stringify(eligible.map(b=>b.jobId));
  if(select.dataset.signature!==signature){
   options(select,eligible.map(b=>[b.jobId,'R'+b.revision+' · '+(b.resolution?.width||'')+'×'+(b.resolution?.height||'')+' · '+b.jobId.slice(-8)]),old);
   select.dataset.signature=signature;
  }
  $('branch-note').textContent=render?.adopted?'采用版本：'+(render.adopted.artifact||'已并入')+'。新产物不会自动替换。':'当前没有采用版本；请选择要并入的真实候选。';
  adopt.disabled=!select.value||!!S.busy||active();
 }
}
function findSiblingRender(id){
 const m=/^(shot-\d{4})-(plan|render)$/.exec(id||'');
 return m?nodes().find(n=>n.id===m[1]+'-render'):null;
}
function renderForScope(){
 const group=productionScope().group;
 return group?(findSiblingRender(group+'-render')||findSiblingRender(group)):findSiblingRender(getNode()?.id);
}
function graph(){
 const all=hierarchy()?.scopedNodes?.(nodes())??nodes();
 const scope=productionScope();const key=JSON.stringify([S.project?.id,S.nodeId,scope.mode,scope.group,[...selectedRenderNodes],all.map(n=>[n.id,n.title,raw(n),typeOf(n),depends(n),n.effectiveResolution,n.revision,n.generation,n.firstFrame,n.lastFrame])]);
 if(key===S.graphKey)return;S.graphKey=key;
 const host=$('graph'),scroll=host.scrollTop,scrollX=host.scrollLeft;
 host.replaceChildren();
 if(!all.length){host.append(graphEmpty());$('graph-summary').textContent='原片与验证后的候选保持分开';return;}
 const visible=all.slice(0,480),by=new Map(visible.map(n=>[n.id,n])),depth=new Map();
 function level(n,stack=new Set()){
  if(depth.has(n.id))return depth.get(n.id);
  if(stack.has(n.id)||stack.size>=24)return 0;
  stack.add(n.id);let d=0;
  for(const dep of depends(n))if(by.has(dep))d=Math.max(d,1+level(by.get(dep),stack));
  stack.delete(n.id);d=Math.min(d,24);depth.set(n.id,d);return d;
 }
 const cols=new Map();for(const n of visible){const d=level(n);if(!cols.has(d))cols.set(d,[]);cols.get(d).push(n);}
 const ordered=[...cols.entries()].sort((a,b)=>a[0]-b[0]), pos=new Map();let max=0;
 ordered.forEach(([level,group],c)=>{max=Math.max(max,group.length);group.forEach((n,r)=>pos.set(n.id,{x:22+c*195,y:38+r*97}));});
 const gw=ordered.length*195+22,gh=Math.max(330,max*97+38),scene=el('div',null,'graph-scene');
 scene.style.width=gw+'px';scene.style.height=gh+'px';
 const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
 svg.setAttribute('class','wires');svg.setAttribute('viewBox','0 0 '+gw+' '+gh);svg.setAttribute('width',String(gw));svg.setAttribute('height',String(gh));svg.setAttribute('aria-hidden','true');
 for(const n of visible)for(const dep of depends(n)){if(!pos.has(dep))continue;const a=pos.get(dep),b=pos.get(n.id),x=a.x+162,y=a.y+39,k=b.y+39,g=(x+b.x)/2;
  const path=document.createElementNS('http://www.w3.org/2000/svg','path');path.setAttribute('d','M'+x+' '+y+' C'+g+' '+y+' '+g+' '+k+' '+b.x+' '+k);if(dep===S.nodeId||n.id===S.nodeId)path.setAttribute('class','selected-wire');svg.append(path);}
 scene.append(svg);
 ordered.forEach(([stage,items],c)=>{const h=el('span',String(c+1).padStart(2,'0')+' / '+(stages[typeOf(items[0])]||'节点'), 'graph-col-label');h.style.left=22+c*195+'px';h.style.top='15px';scene.append(h);});
 for(const n of visible){
  const b=el('button',null,'node-card'+(n.id===S.nodeId?' node-current':''));b.type='button';b.dataset.nodeId=n.id;b.setAttribute('aria-pressed',String(n.id===S.nodeId));b.title=n.title||n.id;
  const a=pos.get(n.id);b.style.left=a.x+'px';b.style.top=a.y+'px';
  const tag=el('span',n.id.toUpperCase(),'node-type');const def=el('div',null,'node-detail');const rawState=raw(n);
  def.append(el('span',status(n),['done','completed'].includes(rawState)?'tone-ok':['blocked','stale'].includes(rawState)?'tone-warn':rawState==='failed'?'tone-error':''),el('span',n.firstFrame!==undefined?'F'+n.firstFrame+'–'+n.lastFrame:''));
  b.append(tag,el('strong',n.title||n.id,'node-card-title'),def);b.onclick=()=>{if(S.dirty&&n.id!==S.nodeId){message('请先保存当前节点的修改，或重新选择当前项目以放弃修改。',true);return;}S.nodeId=n.id;S.dirty=false;
   for(const item of host.querySelectorAll('.node-card')){const chosen=item.dataset.nodeId===n.id;item.classList.toggle('node-current',chosen);item.setAttribute('aria-pressed',String(chosen));}
   renderInspector(true);renderEvidence();};
  if(findSiblingRender(n.id)){
   b.ondblclick=()=>{if(!S.dirty)hierarchy()?.detail?.(n.id);};
  }
  scene.append(b);
  if(isRender(n)&&!scope.group&&String(scope.mode||'').startsWith('production')){
   const checked=selectedRenderNodes.has(n.id);
   const check=el('button',checked?'✓':'＋','node-pick button quiet');
   check.type='button';check.dataset.pickNode=n.id;check.setAttribute('aria-pressed',String(checked));
   check.setAttribute('aria-label',(checked?'取消勾选 ':'勾选 ')+n.id);
   check.style.position='absolute';check.style.left=(a.x+131)+'px';check.style.top=(a.y+5)+'px';
   check.onclick=()=>{if(checked)selectedRenderNodes.delete(n.id);else selectedRenderNodes.add(n.id);S.graphKey=null;graph();refreshBranchControls();};
   scene.append(check);
  }
 }
 host.append(scene);host.scrollTop=scroll;host.scrollLeft=scrollX;
 $('graph-summary').textContent=all.length+' 个实际节点 · '+(visible.length===all.length?'':('画布显示前 '+visible.length+' 个 · '))+all.filter(n=>['done','completed'].includes(raw(n))).length+' 已完成';
}
function detail(dl,k,v){if(v===undefined||v===null||v==='')return;dl.append(el('dt',k),el('dd',v));}
function renderNodeStoryboard(p,n){
 const anchor=$('node-meta');
 let panel=$('production-storyboard-evidence');
 if(!panel){
  panel=el('details',null,'plan-evidence');panel.id='production-storyboard-evidence';
  panel.append(el('summary','查看历史画面拆解（独立于制片提示词）'),el('div',null,'historical-node-notes'));
  if(anchor)anchor.after(panel);
 }
 const allowed=!!p&&Number.isInteger(n?.firstFrame)&&Number.isInteger(n?.lastFrame);
 panel.hidden=!allowed;if(!allowed)return;
 const body=panel.querySelector('.historical-node-notes'), id=p.id+'|'+n.id+'|'+p.revision;
 if(panel.dataset.nodeKey===id)return;
 panel.dataset.nodeKey=id;panel.open=false;body.replaceChildren();
 panel.ontoggle=async()=>{
  if(!panel.open||body.childNodes.length)return;
  body.append(el('p','正在核对源帧对应…','fineprint'));
  try{
   const v=await api('/api/project-storyboard?id='+encodeURIComponent(p.id)+'&nodeId='+encodeURIComponent(n.id));
   if(panel.dataset.nodeKey!==id)return;
   body.replaceChildren(el('p',v.note||'未找到历史拆片说明。','fineprint'));
   for(const x of v.overlaps||[]){
    const section=el('section',null,'plan-evidence');
    section.append(el('strong',x.shotId+' · '+x.title));
    section.append(el('p','原片重叠 F'+x.overlapFirstFrame+'–F'+x.overlapLastFrame+(x.boundaryOnly?'（仅切点一帧）':''),'fineprint'));
    const list=el('dl',null,'node-meta');
    for(const [key,label] of [['visual2d','原片画面'],['vrFront','VR 正前'],['vrSidesRear','VR 侧后'],['attentionAndDepth','视线与景深'],['shaderSpec','Shader 方案']]) detail(list,label,x[key]);
    section.append(list);body.append(section);
   }
  }catch(e){if(panel.dataset.nodeKey===id)body.replaceChildren(el('p',e.message,'fineprint'));}
 };
}
function renderInspector(force=false){
 const n=getNode(),p=S.project;$('node-empty').hidden=!!n;$('node-form').hidden=!n;renderNodeStoryboard(p,n);if(!n){S.inspectorKey=null;controls();return;}
 $('review-entry').hidden=!isRender(n);
 $('review-entry-note').textContent=revCandidate(n)?'同步看输入素材和已验证产物，可切换历史版本。':'完成首次渲染后，可在这里直接审片。';
 const key=p.id+'|'+n.id+'|'+p.revision;
 const keyNow=S.inspectorKey!==key;
 $('node-id').textContent=n.id.toUpperCase();$('node-title').textContent=n.title||n.id;$('node-state').textContent=status(n);
 $('node-desc').textContent=Array.isArray(n.instructions)?n.instructions.join('；'):text(n.instructions)||text(n.description)||'';
 const dl=$('node-meta');dl.replaceChildren();detail(dl,'阶段',stages[typeOf(n)]||typeOf(n));detail(dl,'依赖',depends(n).join(' · '));if(n.firstFrame!==undefined)detail(dl,'原片帧',n.firstFrame+'–'+n.lastFrame);
 detail(dl,'实际规格',fmt(n.effectiveResolution||n.resolution||p.resolution,p.layout));
 const artifact=n.artifact;detail(dl,'产物',typeof artifact==='string'?artifact:text(artifact?.path)||text(artifact?.relativePath)||text(artifact?.name));
 if(force||!S.dirty&&keyNow){
  const c=n.checklist;$('node-checklist').value=Array.isArray(c)?c.map(x=>typeof x==='string'?x:text(x?.text)||text(x?.title)).filter(Boolean).join('\n'):text(c);
  $('node-prompt').value=text(n.prompt);
  const res=n.resolutionOverride??n.override??null;
  options($('node-resolution'),choices(p.layout,true),typeof res==='object'?res?.width:res);
  $('grade-fields').hidden=!isRender(n);
  const grade=n.grade||n.parameters?.grade||defaultGrade;
  for(const k of Object.keys(defaultGrade))$('grade-'+k).value=grade[k]??defaultGrade[k];
  S.inspectorKey=key;S.dirty=false;$('node-notice').textContent='';
 }
 controls();
}
function setProject(p,force=false){
 if(!validProject(p))return;const changed=S.project?.id!==p.id;
 if(changed||force){S.inspectorKey=null;if(changed){selectedRenderNodes.clear();S.nodeId=null;S.dirty=false;S.graphKey=null;}}
 S.project=p;hierarchy()?.setProject?.(p);
 const ix=S.list.findIndex(x=>x.id===p.id);
 if(ix>=0)S.list[ix]={...S.list[ix],id:p.id,title:p.title,layout:p.layout};else S.list.push({id:p.id,title:p.title,layout:p.layout});
 if(!nodes(p).some(n=>n.id===S.nodeId))S.nodeId=null;
 if(!S.nodeId&&nodes(p).length>0)S.nodeId=nodes(p)[0].id;
 renderHeader();projects();graph();renderInspector(force);renderEvidence();controls();refreshBranchControls();
}
async function openProject(id){
 const nonce=++S.sync;S.task=null;S.dirty=false;S.nodeId=null;
 try{const res=await api('/api/project?id='+encodeURIComponent(id));if(nonce!==S.sync)return;setProject(res.project||res,true);hierarchy()?.showProduction?.(S.project);await updateMonitor(nonce);folderNav('production');}catch(e){if(nonce===S.sync)message(e.message,true);}
}
async function execute(label,route,body,onSuccess){
 if(S.busy)return;S.busy=label;controls();
 try{const res=await api(route,body);if(res.task!==undefined)S.task=res.task;if(res.project)setProject(res.project);controls();if(onSuccess)onSuccess(res);return res;}catch(e){message(e.message,true);return null;}finally{S.busy=null;controls();if(S.project)updateMonitor(S.sync);}
}
function showMonitor(res){
 const arr=Array.isArray(res?.active?.jobs)?res.active.jobs:Array.isArray(res?.jobs)?res.jobs:Array.isArray(S.project?.jobs)?S.project.jobs:[];
 const task=$('task-monitor');task.replaceChildren();const run=res?.task||(!arr.length?res?.active:null)||S.task;
 if(run&&typeof run==='object'&&Object.keys(run).length){
  line(task,text(run.label)||text(run.stage)||'当前任务',status(run));if(run.nodeId)line(task,'执行节点',run.nodeId);
  if(real(run.progress)&&run.progress>=0&&run.progress<=100){const p=document.createElement('progress');p.max=100;p.value=run.progress;task.append(p);}
  const msg=text(run.detail)||text(run.message)||text(run.error);if(msg)task.append(el('p',msg,'stat-note'));
 }
 if(arr.length){
  const picked=arr.filter(j=>activeNames.has(raw(j)));
  const view=(picked.length?picked:arr.slice(-4).reverse()).slice(0,5);
  for(const j of view){const artifact=j.artifact, n=nodes().find(n=>n.id===j.nodeId);line(task,n?.title||j.nodeId||j.title||'任务',status(j)+(artifact?' · 已记录产物':''));if(j.detail&&raw(j)==='failed')task.append(el('p',j.detail,'stat-note'));if(typeof artifact==='string')task.append(el('p',artifact,'artifact-path'));if(artifact&&n&&isRender(n)){const review=el('button','查看这个版本的对照','button monitor-review');review.type='button';review.onclick=()=>openReview(n,j.id);task.append(review);}}
  const ok=arr.filter(j=>['done','completed'].includes(raw(j))).length;
  line(task,'实际任务',ok+' / '+arr.length+' 完成');
 }
 if(!task.childElementCount)task.append(el('p','当前没有制片任务。','stat-note'));
 const u=res?.usage||res?.performance||{};const h=res?.hardware||{};const sys=$('resource-monitor');sys.replaceChildren();
 if(real(u.cpuPercent)||real(u.studioCpuPercent))line(sys,'CPU · 整机 / Studio',pct(u.cpuPercent)+' / '+pct(u.studioCpuPercent));
 if(real(u.ramUsedBytes)||real(u.studioRamBytes))line(sys,'内存 · 整机 / Studio',size(u.ramUsedBytes)+' / '+size(u.studioRamBytes));
 if(real(u.studioGpuBytes))line(sys,'Studio 显存',size(u.studioGpuBytes));
 const gpu=Array.isArray(u.gpus)&&u.gpus.length?u.gpus:Array.isArray(h.gpus)?h.gpus:[];
 for(const g of gpu.slice(0,3))line(sys,g.name||'GPU',[real(g.utilPercent)?pct(g.utilPercent):'',real(g.vramUsedBytes)?size(g.vramUsedBytes)+' / '+size(g.vramBytes):real(g.vramBytes)?size(g.vramBytes):''].filter(Boolean).join(' · ')||'未报告');
 if(!sys.childElementCount)sys.append(el('p','设备未返回可用占用读数。','stat-note'));
 const d=res?.storage||{};const disk=$('storage-monitor');disk.replaceChildren();
 const cats=Array.isArray(d.categories)?d.categories:[];for(const x of cats)if(x?.label)line(disk,x.label,(real(x.bytes)?size(x.bytes):'未报告')+(x.incomplete?' *':''));
 if(d.workVolume)line(disk,'工作盘剩余',size(d.workVolume.freeBytes));
 if(d.incomplete)disk.append(el('p','* 不完整统计，仅显示实际读到的文件。','stat-note'));
 if(!disk.childElementCount)disk.append(el('p','尚未收到分项统计。','stat-note'));
}
async function updateMonitor(nonce=S.sync,force=false){
 if(S.monitorBusy&&!force)return;S.monitorBusy=true;
 try{
  const id=S.project?.id, res=await api('/api/monitor'+(id?'?id='+encodeURIComponent(id):''));
  if(nonce!==S.sync)return;
  if('task' in res)S.task=res.task;else if(res.active&&('status' in res.active||'state' in res.active))S.task=res.active;
  if(res.project&&(!id||res.project.id===id))setProject(res.project);else controls();
  showMonitor(res);
  $('footer-status').textContent=active()?'实际任务运行中 · '+status(S.task):'本地工作站已连接';
 }catch(e){
  if(nonce===S.sync)$('footer-status').textContent='监控读数暂不可用';
 }finally{S.monitorBusy=false;}
}
function doctorList(parent,title,arr,model=false){
 const section=el('section');section.append(el('h3',title));const ul=el('ul',null,'doctor-list');
 for(const x of Array.isArray(arr)?arr:[]){
  const li=el('li');
  if(model&&x.id){const l=el('label',null,'model-option');const input=document.createElement('input');input.type='checkbox';input.value=x.id;input.checked=S.models.has(x.id);
   input.disabled=!S.project;input.onchange=()=>{if(input.checked)S.models.add(x.id);else S.models.delete(x.id);};
   l.append(input,el('span',(x.label||x.id)+' · '+status(x)));li.append(l);}
  else li.append(el('strong',(x.label||x.id||'组件')+' · '+status(x)));
  if(x.detail)li.append(el('small',x.detail));ul.append(li);
 }
 if(!ul.childElementCount)ul.append(el('li','没有可显示的实际检测结果。','muted'));section.append(ul);parent.append(section);
}
function doctor(res){
 const d=res?.doctor||res;S.modelData=d;
 const w=$('doctor-data');w.replaceChildren();
 const h=d?.hardware||{},top=el('div',null,'stat-block');
 line(top,'CPU 逻辑线程',h.cpuLogical);line(top,'内存',real(h.ramBytes)?size(h.ramBytes):'—');
 if(Array.isArray(h.gpus))for(const g of h.gpus)line(top,g.name||'GPU',size(g.vramBytes));
 w.append(top);
 const g=el('div',null,'doctor-grid');doctorList(g,'检测到的工具',d?.tools);doctorList(g,'模型候选（可多选）',d?.models,true);w.append(g);
 const recommended=d?.recommendations;const recArray=Array.isArray(recommended)?recommended:recommended&&typeof recommended==='object'?Object.entries(recommended).map(([role,v])=>({label:role==='planning'?'策划模型':role==='vision'?'视觉模型':role,reason:text(v?.recommended)||text(v?.reason)||(v?.usable===false?'没有本机已接通的模型':'')})):[];
 if(recArray.length){
  const r=el('div',null,'stat-block');for(const x of recArray){
   if(typeof x==='string')r.append(el('p',x,'stat-note'));
   else{const model=text(x.label)||text(x.model)||text(x.id)||'模型建议';const reason=text(x.reason)||text(x.detail);r.append(el('p',model+(reason?'：'+reason:''),'stat-note'));}
  }w.append(r);
 }
 if(Array.isArray(d?.notes))for(const n of d.notes)if(typeof n==='string')w.append(el('p',n,'stat-note'));
 if(S.project){const save=el('button','保存模型选择','button');save.type='button';save.style.marginTop='12px';save.onclick=async()=>{const ans=await execute('models','/api/models',{id:S.project.id,models:[...S.models]});if(ans)message('模型选择已保存。');};w.append(save);}
 $('hardware-profile').hidden=!S.project;
}
function gradeValues(){const g={};for(const k of Object.keys(defaultGrade)){const input=$('grade-'+k);if(!input.checkValidity()||input.value==='')throw new Error('母版画面参数超出允许范围。');g[k]=Number(input.value);}return g;}
$('new-project').onclick=()=>{$('create-form').reset();options($('project-layout'),Object.entries(layouts),'unknown');$('new-dialog').showModal();$('project-name').focus();};
$('create-form').onsubmit=async e=>{e.preventDefault();const title=$('project-name').value.trim();if(!title){message('请输入项目名称。',true);return;}const res=await execute('create','/api/projects',{title,layout:$('project-layout').value});if(res?.project){$('new-dialog').close();await openProject(res.project.id);message('已建立项目。下一步：把原片放入左侧目录。');}};
$('copy-path').onclick=async()=>{try{await navigator.clipboard.writeText(sourceGuide());message('已复制原片目录。');}catch(e){message('浏览器未允许复制，请手动选中路径文本。',true);}};
$('scan').onclick=()=>{if(S.project)execute('scan','/api/scan',{id:S.project.id},res=>message(res.task?'已收到审片请求，请在处理中心查看实际状态。':'已更新原片状态。'));};
$('plan').onclick=()=>{if(S.project)execute('plan','/api/plan',{id:S.project.id},res=>message(res.task?'已提交节点规划。':'已更新节点计划。'));};
$('save-global').onclick=()=>{if(S.project)execute('settings','/api/settings',{id:S.project.id,resolution:Number($('global-resolution').value)},()=>message('项目规格已保存。'));};
$('node-form').oninput=()=>{S.dirty=true;};
$('node-form').onsubmit=e=>{e.preventDefault();const n=getNode();if(!S.project||!n)return;
 const selection=$('node-resolution').value;const b={id:S.project.id,nodeId:n.id,prompt:$('node-prompt').value,checklist:$('node-checklist').value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean),resolution:selection?Number(selection):null};
 try{if(isRender(n))b.grade=gradeValues();}catch(err){message(err.message,true);return;}
 execute('node','/api/node',b,res=>{S.dirty=false;renderInspector(true);$('node-notice').textContent=text(res.message)||'已保存。请查看后续节点状态。';});};
function openProduce(nodeIds=null){
 const p=S.project;if(!p||!canProduce()||active())return;
 if(S.dirty){message('请先保存修改，再确认制片计划。',true);return;}
 const ordered=Array.isArray(nodeIds)?[...new Set(nodeIds)].filter(id=>nodes().some(n=>n.id===id&&isRender(n))):null;
 if(ordered&&!ordered.length){message('请先勾选要制片的镜头。',true);return;}
 produceSnapshot={id:p.id,revision:p.revision,...(ordered?{nodeIds:ordered}:{})};
 const count=ordered?ordered.length:nodes(p).filter(isRender).length;
 $('produce-summary').textContent=p.title+' · R'+String(p.revision)+' · '+count+' 个镜头，按片单顺序 · 新结果另存分支';
 $('produce-dialog').showModal();
}
$('produce').onclick=()=>{
 const sc=productionScope(),selected=renderForScope();
 if(sc.group&&selected)openProduce([selected.id]);
 else if(hierarchy()&&String(sc.mode||'').startsWith('production'))openProduce([...selectedRenderNodes]);
 else openProduce();
};
if($('produce-shot'))$('produce-shot').onclick=()=>{const n=renderForScope();if(n)openProduce([n.id]);};
if($('produce-selected'))$('produce-selected').onclick=()=>openProduce([...selectedRenderNodes]);
if($('adopt-shot'))$('adopt-shot').onclick=async()=>{
 const n=renderForScope(), p=S.project, jobId=$('adopt-branch').value;
 if(!n||!p||!jobId||!confirm('把选中的分支并入当前镜头？旧文件仍会保留。'))return;
 const r=await execute('adopt','/api/adopt',{id:p.id,nodeId:n.id,jobId,revision:p.revision});
 if(r){message('已并入选中的分支。其他镜头不变。');refreshBranchControls();}
};
if($('assemble-adopted'))$('assemble-adopted').onclick=()=>{
 const p=S.project;if(p&&confirm('按当前采用版本合成母版候选？'))execute('assemble','/api/assemble',{id:p.id,revision:p.revision});
};
window.addEventListener('studio:hierarchy-change',()=>{
 const scope=productionScope(), q=renderForScope();
 if(scope.group&&q&&!scope.group.includes(String(S.nodeId||'').replace(/-(plan|render)$/,'')))S.nodeId=q.id;
 S.graphKey=null;graph();renderInspector(false);refreshBranchControls();
});
$('produce-form').onsubmit=async e=>{e.preventDefault();if(!produceSnapshot||!S.project||produceSnapshot.id!==S.project.id||produceSnapshot.revision!==S.project.revision){$('produce-dialog').close();message('节点版本已变化，请重新检查并确认。',true);return;}
 const res=await execute('produce','/api/produce',produceSnapshot);
 if(res){$('produce-dialog').close();folderNav('monitor');message('已提交确认版本。监控台只显示实际运行和产物状态。');}
};
$('stop').onclick=()=>{if(S.project)execute('stop','/api/stop',{id:S.project.id},res=>message(text(res.message)||'已提交停止请求。'));};
$('project-nav').onclick=()=>{if(hierarchy()?.toggleProjects)hierarchy().toggleProjects();else folderNav('project');};
$('production-nav').onclick=()=>{
 if(S.dirty&&!confirm('当前节点有未保存的修改。要放弃本次修改并切到视频审片吗？'))return;
 if(S.dirty){S.dirty=false;S.inspectorKey=null;}
 if(hierarchy()?.showFilm)hierarchy().showFilm();else folderNav('production');
};
$('node-workspace-nav').onclick=()=>{
 if(S.project){hierarchy()?.showProduction?.(S.project);folderNav('production');}
 else if(S.list.length===1)openProject(S.list[0].id);
 else {$('project-library-panel').open=true;folderNav('project');message('从左侧项目库选择要查看节点图的项目。');}
};$('monitor-nav').onclick=()=>{folderNav('monitor');updateMonitor(S.sync,true);};$('refresh-monitor').onclick=()=>updateMonitor(S.sync,true);
for(const b of document.querySelectorAll('[data-close]'))b.onclick=()=>$(b.dataset.close).close();
$('doctor-open').onclick=async()=>{
 $('doctor-dialog').showModal();$('doctor-data').textContent='正在检查本机环境…';
 S.models=new Set(S.project?.models||S.project?.selectedModels||[]);
 try{const r=await api('/api/doctor'+(S.project?'?id='+encodeURIComponent(S.project.id):''));doctor(r);}catch(e){$('doctor-data').textContent=e.message;}
};
$('profile-form').onsubmit=async e=>{e.preventDefault();if(!S.project)return;
 const profile={cpuLogical:Number($('profile-cpu').value),ramGiB:Number($('profile-ram').value),vramGiB:Number($('profile-vram').value),gpuVendor:$('profile-vendor').value};
 const r=await execute('models','/api/models',{id:S.project.id,models:[...S.models],profile});
 if(r?.doctor)doctor(r);else if(r){try{doctor(await api('/api/doctor?id='+encodeURIComponent(S.project.id)));}catch(err){message(err.message,true);}}};
(async()=>{
 try{
  const res=await api('/api/projects');S.list=Array.isArray(res.projects)?res.projects.filter(validProject):[];$('connection').textContent='本地工作站 · 已连接';projects();renderHeader();controls();
  let hasCatalog=false;
  if(hierarchy()){
   try{const c=await api('/api/catalog');hierarchy().setCatalog(c);hasCatalog=!!c.available&&c.shots?.length>0;if(hasCatalog)hierarchy().showFilm();}
   catch(e){message(e.message,true);}
  }
  const query=new URLSearchParams(location.search),requested=query.get('project');
  const monitorFirst=query.get('view')==='monitor';
  if(requested && S.list.some(x=>x.id===requested))await openProject(requested);
  else if(requested){await updateMonitor();message('没有找到此历史项目，请从工作流首页重新选择。',true);}
  else if(!hasCatalog&&S.list.length)await openProject(S.list[0].id);else await updateMonitor();
  if(monitorFirst){folderNav('monitor');await updateMonitor(S.sync,true);}
  S.poll=setInterval(()=>{if(!document.hidden)updateMonitor(S.sync);},2750);
 }catch(e){$('connection').textContent='本地服务不可用';$('projects').textContent=e.message;$('footer-status').textContent='工作站连接失败';message(e.message,true);}
})();


/* Compare only two transport URLs verified by the local review endpoint. */
const R={id:null,nodeId:null,seq:0,versions:[],view:'front',version:null,pair:null,ready:false,index:0,starts:new Map(),playing:false,seeking:false,callbacks:0};
const REVIEWS=['front','left','right','rear'];
const reviewDialog=$('review-dialog');
const reviewPlayers=[$('review-source-video'),$('review-candidate-video')];
function reviewStatus(value,error=false){
 const label=$('review-message');label.textContent=value;label.classList.toggle('is-error',error);
}
function revOptions(){
 const yes=!!(R.version&&!R.busy),live=!!(R.pair&&R.ready&&!R.busy);
 $('review-version').disabled=R.busy||!R.versions.length;
 for(const button of document.querySelectorAll('[data-review-view]')){
  button.disabled=!yes;button.setAttribute('aria-pressed',String(button.dataset.reviewView===R.view));
 }
 $('review-play').disabled=!live;
 $('review-retry').disabled=!yes;
 $('review-seek').disabled=!live||!(R.pair?.count>1);
 $('review-prev-frame').disabled=!live||R.index<=0;
 $('review-next-frame').disabled=!live||R.index>=R.pair.count-1;
 $('review-prev-window').disabled=!yes||!R.pair||R.pair.first<=R.version.firstFrame;
 $('review-next-window').disabled=!yes||!R.pair||R.pair.last>=R.version.lastFrame;
}
function revPause(){
 R.playing=false;++R.callbacks;
 for(const v of reviewPlayers)v.pause();
 $('review-play').querySelector('span').textContent='播放';
}
function revClear(){
 revPause();R.pair=null;R.ready=false;R.index=0;
 for(const v of reviewPlayers){v.removeAttribute('src');v.load();}
 $('review-clock').textContent='—';$('review-caption').textContent='';
 const input=$('review-seek');input.min=0;input.max=0;input.value=0;input.removeAttribute('aria-valuetext');
 revOptions();
}
function revCandidate(n){
 return isRender(n)&&(!!n.artifact||!!n.reviewable||((Array.isArray(S.project?.jobs)?S.project.jobs:[]).some(j=>j.nodeId===n.id&&!!j.artifact)));
}
function versionLabel(v){
 const rev=String(v.revision??'—');
 return (v.isCurrent?'当前版本':'历史版本')+' · R'+rev+' · F'+v.firstFrame+'–'+v.lastFrame+(v.width&&v.height?' · '+v.width+'×'+v.height:'');
}
function safeReviewUrl(u){
 if(typeof u!=='string'||!u.startsWith('/'))throw new Error('审片代理未返回有效的本地地址。');
 let url;try{url=new URL(u,location.origin);}catch{throw new Error('审片代理地址无效。');}
 if(url.origin!==location.origin||url.pathname!=='/api/review-media'||url.hash||url.searchParams.get('id')!==R.id||!/^[-A-Za-z0-9_]{6,144}\.mp4$/.test(url.searchParams.get('name')||''))throw new Error('当前返回的地址不属于此项目的本地审片代理。');
 return url.pathname+url.search;
}
function reviewMediaUrl(v,key,value){
 const url=safeReviewUrl(value);
 if(v.getAttribute('src')!==url)v.src=url;
 v.setAttribute('data-review-load',String(key));
}
function fraction(tb){
 if(typeof tb!=='string')return null;const m=/^([1-9][0-9]{0,9})\/([1-9][0-9]{0,9})$/.exec(tb);
 return m?Number(m[1])/Number(m[2]):null;
}
function validatePair(response,expectedView){
 const a=response?.pair||response;
 const first=a?.startFrame,last=a?.endFrame,count=a?.frameCount??(last-first+1);
 if(!Number.isSafeInteger(first)||!Number.isSafeInteger(last)||!Number.isSafeInteger(count)||count<1||count!==last-first+1)
  throw new Error('审片代理没有提供有效的逐帧范围。');
 if(first<R.version.firstFrame||last>R.version.lastFrame)throw new Error('审片返回的帧段超出该候选的验证范围。');
 const rate=fraction(a.timeBase);
 const all=Array.isArray(a.framePts)?a.framePts.map(x=>x&&typeof x==='object'?x.pts:x).map(x=>Number(x)):[];
 const ticks=(rate!==null&&all.length===count&&all.every((s,i)=>Number.isSafeInteger(s)&&(!i||s>all[i-1])))?all:null;
 const startPts=Number(a.startPts);
 let offsets=ticks?ticks.map(t=>(t-ticks[0])*rate):null;
 if(offsets&&offsets.some(t=>!Number.isFinite(t)||t<0))offsets=null;
 if(a.view&&a.view!==expectedView)throw new Error('返回的视角与请求不符，未播放错误方向。');
 // Normalized proxy playback uses time zero even when the source PTS was nonzero.
 return {a,first,last,count,ticks,offsets,rate,startPts,source:safeReviewUrl(a.sourceUrl),candidate:safeReviewUrl(a.candidateUrl)};
}
function resetReviewControls(){
 R.ready=reviewPlayers.every(v=>v.readyState>=2&&v.videoWidth>0&&!v.error);
 if(R.ready){
  const p=R.pair;const inRange=p?Math.max(0,Math.min(p.count-1,R.anchor-p.first)):0;
  revSeek(Number.isFinite(inRange)?inRange:0,false);
  reviewStatus('本机双路审片已就绪。');
 }
 revOptions();
}
function elapsed(n){
 if(!real(n))return '—';
 const ms=Math.round(Math.abs(n)*1000);
 const frac=String(ms%1000).padStart(3,'0');
 const m=String(Math.floor(ms/60000)).padStart(2,'0');
 const s=String(Math.floor(ms/1000)%60).padStart(2,'0');
 return (n<0?'−':'')+m+':'+s+'.'+frac;
}
function repDuration(){
 const p=R.pair;if(real(p?.a.duration)&&p.a.duration>0)return p.a.duration;
 for(const v of reviewPlayers)if(real(v.duration)&&v.duration>0)return v.duration;
 return 0;
}
function revOffset(i){
 const p=R.pair;
 if(p.offsets)return p.offsets[i];
 const d=repDuration();return d>0?i*d/p.count:0;
}
function nodeAtTime(t){
 const p=R.pair;
 if(!p.offsets){const d=repDuration();return d>0?Math.max(0,Math.min(p.count-1,Math.floor(t*p.count/d+1e-6))):0;}
 let a=0,b=p.offsets.length-1;
 while(a<b){const m=Math.ceil((a+b)/2);if(p.offsets[m]<=t+0.0001)a=m;else b=m-1;}
 return a;
}
function revClock(index){
 const p=R.pair;if(!p)return;
 R.index=Math.max(0,Math.min(p.count-1,index));
 const i=R.index,slider=$('review-seek');slider.value=i;
 const tick=p.ticks?p.ticks[i]:null;
 const current=Number.isSafeInteger(tick)&&p.rate!==null?tick*p.rate:Number.isSafeInteger(p.startPts)&&p.rate!==null?p.startPts*p.rate+revOffset(i):null;
 const v=(p.ticks?'F':'约 F')+(p.first+i)+' / F'+p.last+(current===null?'':' · 输入 '+elapsed(current))+(Number.isSafeInteger(tick)?' · PTS '+tick:'');
 $('review-clock').textContent=v;slider.setAttribute('aria-valuetext',v);revOptions();
}
function revSeek(index,pause=true){
 if(!R.pair||!R.ready)return;
 if(pause)revPause();const i=Math.max(0,Math.min(R.pair.count-1,Number(index)||0));
 const offset=revOffset(i);
 R.seeking=true;R.anchor=R.pair.first+i;
 for(const v of reviewPlayers){
  let t=offset;
  if(real(v.duration)&&v.duration>0)t=Math.max(0,Math.min(v.duration-0.00001,t+0.000001));
  try{v.currentTime=t;}catch(e){reviewStatus('代理暂未就绪，稍后重试。',true);}
 }
 queueMicrotask(()=>{R.seeking=reviewPlayers.some(x=>x.seeking);});
 revClock(i);
}
function revTime(t){
 if(!reviewDialog.open||!R.pair||!R.ready||!R.playing||R.seeking||!real(t))return;
 revClock(nodeAtTime(t));
 const b=reviewPlayers[1];
 if(!b.seeking&&b.readyState>=2&&Math.abs(b.currentTime-reviewPlayers[0].currentTime)>.09){
  try{b.currentTime=reviewPlayers[0].currentTime;}catch{}
 }
}
function requestFrameLoop(){
 const v=reviewPlayers[0];if(!v.requestVideoFrameCallback)return;
 const token=++R.callbacks;
 const loop=(_,meta)=>{if(!R.playing||token!==R.callbacks)return;revTime(meta.mediaTime);v.requestVideoFrameCallback(loop);};
 v.requestVideoFrameCallback(loop);
}
function tickSourceFallback(){if(!reviewPlayers[0].requestVideoFrameCallback)revTime(reviewPlayers[0].currentTime);}
async function playReview(){
 if(R.playing){revPause();return;}
 if(!R.ready||!R.pair)return;
 if(reviewPlayers[0].ended||R.index===R.pair.count-1)revSeek(0,false);
 const token=R.seq;
 try{
  R.playing=true;$('review-play').querySelector('span').textContent='暂停';
  const promises=reviewPlayers.map(v=>v.play());
  await Promise.all(promises);
  if(token!==R.seq||!R.playing||!reviewDialog.open){revPause();return;}
  requestFrameLoop();
 }catch(e){if(token===R.seq){revPause();reviewStatus('浏览器没能同时播放两路代理，可以继续逐帧查看。',true);}}
}
async function fetchPair(frame,windowStart){
 if(!R.version)return;const token=++R.seq,v=R.version,view=R.view;
 const jump=Number.isSafeInteger(frame)?Math.max(v.firstFrame,Math.min(v.lastFrame,frame)):v.firstFrame;
 R.busy=true;R.anchor=jump;revClear();
 reviewStatus('正在准备并校验两路无声审片代理…');
 const start=Number.isSafeInteger(windowStart)?Math.max(v.firstFrame,Math.min(v.lastFrame,windowStart)):jump;
 R.requestStart=start;
 const request={id:R.id,nodeId:R.nodeId,jobId:v.jobId,view,startFrame:start};
 try{
  const ans=await api('/api/review-pair',request);
  if(token!==R.seq||!reviewDialog.open)return;
  const p=validatePair(ans,view);
  R.pair=p;R.seeking=false;R.starts.set(p.first,p.last);
  R.busy=false;
  const slider=$('review-seek');slider.min=0;slider.max=String(p.count-1);slider.value=0;
  const ca=p.a;
  const dims=ca.candidateWidth&&ca.candidateHeight?'候选 '+ca.candidateWidth+'×'+ca.candidateHeight+'；':'';
  const proxy=ca.proxyWidth&&ca.proxyHeight?'播放代理 '+ca.proxyWidth+'×'+ca.proxyHeight+'；':'';
  const span='当前窗口 F'+p.first+'–F'+p.last+' / 版本 F'+v.firstFrame+'–F'+v.lastFrame+'；';
  $('review-caption').textContent=span+dims+proxy+(p.ticks?'暂停时按输入素材 PTS 定位；':'逐帧 PTS 未返回，滑杆按代理时长近似定位；')+'画面为无声审片，不是直接播放母版文件。';
  reviewStatus('代理已生成，正在解码输入素材和候选…');
  reviewMediaUrl(reviewPlayers[0],token,p.source);reviewMediaUrl(reviewPlayers[1],token,p.candidate);
  revOptions();revClock(0);
 }catch(e){
  if(token!==R.seq||!reviewDialog.open)return;
  R.busy=false;revClear();reviewStatus(e.message,true);
 }
}
async function openReview(n,preferred){
 const p=S.project;if(!validProject(p)||!n?.id)return;
 const token=++R.seq;R.id=p.id;R.nodeId=n.id;R.versions=[];R.version=null;R.view='front';R.starts=new Map();R.busy=true;revClear();
 if(!reviewDialog.open)reviewDialog.showModal();
 $('review-title').textContent=(n.title||n.id)+' · 对照审片';$('review-subtitle').textContent='输入素材时钟 · 同步视口代理';
 options($('review-version'),[['','正在读取已验证版本…']],'');reviewStatus('正在读取已验证候选…');
 try{
  const response=await api('/api/review-versions?id='+encodeURIComponent(p.id)+'&nodeId='+encodeURIComponent(n.id));
  if(token!==R.seq||!reviewDialog.open)return;
  R.versions=(Array.isArray(response.versions)?response.versions:[]).filter(v=>v&&typeof v.jobId==='string'&&Number.isSafeInteger(v.firstFrame)&&Number.isSafeInteger(v.lastFrame)&&v.lastFrame>=v.firstFrame);
  R.version=R.versions.find(v=>v.jobId===preferred)||R.versions.find(v=>v.isCurrent)||R.versions[0]||null;
  R.busy=false;
  if(!R.version){options($('review-version'),[['','没有可审片版本']],'');revOptions();reviewStatus('此节点没有可核验的候选。请先确认制片并等待实际产物。');return;}
  options($('review-version'),R.versions.map(v=>[v.jobId,versionLabel(v)]),R.version.jobId);
  await fetchPair(R.version.firstFrame);
 }catch(e){if(token===R.seq&&reviewDialog.open){R.busy=false;revOptions();reviewStatus(e.message,true);}}
}
$('review-open').onclick=()=>{const n=getNode();if(n)openReview(n);};
$('review-version').onchange=()=>{
 const chosen=R.versions.find(v=>v.jobId===$('review-version').value);
 if(!chosen)return;R.version=chosen;R.starts=new Map();fetchPair(chosen.firstFrame);
};
for(const b of document.querySelectorAll('[data-review-view]'))b.onclick=()=>{
 if(!R.version||!REVIEWS.includes(b.dataset.reviewView)||R.view===b.dataset.reviewView)return;
 const frame=R.pair?R.pair.first+R.index:Number.isSafeInteger(R.anchor)?R.anchor:R.version.firstFrame;
 const start=R.pair?.first??R.requestStart;
 R.view=b.dataset.reviewView;fetchPair(frame,start);
};
$('review-play').onclick=playReview;
$('review-retry').onclick=()=>{if(R.version)fetchPair(R.anchor,R.requestStart);};
$('review-seek').oninput=e=>revSeek(Number(e.target.value));
$('review-prev-frame').onclick=()=>revSeek(R.index-1);
$('review-next-frame').onclick=()=>revSeek(R.index+1);
$('review-next-window').onclick=()=>{if(R.pair)fetchPair(R.pair.last+1);};
$('review-prev-window').onclick=()=>{if(R.pair&&R.version){const seen=[...R.starts.keys()].filter(a=>a<R.pair.first).sort((a,b)=>b-a);
 const prior=seen.find(a=>R.starts.get(a)===R.pair.first-1);
 fetchPair(prior??Math.max(R.version.firstFrame,R.pair.first-R.pair.count));}};
reviewDialog.addEventListener('close',()=>{R.seq++;R.busy=false;R.seeking=false;R.versions=[];R.version=null;revClear();});
for(const v of reviewPlayers){
 v.addEventListener('loadeddata',()=>{if(reviewDialog.open&&R.pair&&Number(v.dataset.reviewLoad)===R.seq)resetReviewControls();});
 v.addEventListener('canplay',()=>{if(reviewDialog.open&&R.pair&&!R.ready&&Number(v.dataset.reviewLoad)===R.seq)resetReviewControls();});
 v.addEventListener('seeked',()=>{R.seeking=reviewPlayers.some(x=>x.seeking);});
 v.addEventListener('ended',()=>{if(R.pair&&R.playing){revPause();revClock(R.pair.count-1);}});
 v.addEventListener('error',()=>{if(!reviewDialog.open||!R.pair||Number(v.dataset.reviewLoad)!==R.seq)return;
  R.ready=false;revPause();revOptions();reviewStatus('有一侧代理未能解码。可重选版本或视角重试。',true);});
}
reviewPlayers[0].addEventListener('timeupdate',tickSourceFallback);

window.addEventListener('studio:select-production-node',e=>{
 const id=e.detail?.nodeId; if(!id||!nodes().some(n=>n.id===id)||S.dirty)return;
 S.nodeId=id;S.graphKey=null;graph();renderInspector(true);refreshBranchControls();
});
