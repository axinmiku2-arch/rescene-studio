/* Film-first hierarchy and read-only historical evidence. */
(() => {
 'use strict';
 const $=id=>document.getElementById(id);
 const H={mode:'review',catalog:null,shots:[],by:new Map(),selected:null,detailId:null,group:null,project:null,productionSelected:null,projectShotKey:null,history:[],player:null,playerId:null,time:null,token:0,overviewScroll:0,catalogAsked:false,story:{query:'',offset:0,shotId:null,overallCount:0}};
 const board=$('studio-workspace'), taskBoard=$('catalog-task-content'), shotList=$('film-shot-list');
 const text=x=>typeof x==='string'?x:'';
 const finite=x=>typeof x==='number'&&Number.isFinite(x);
 const only=x=>document.createTextNode(String(x??''));
 function item(tag,value,cl){const n=document.createElement(tag);if(cl)n.className=cl;if(value!==undefined&&value!==null)n.textContent=String(value);return n;}
 function icon(name){const s=document.createElementNS('http://www.w3.org/2000/svg','svg');const u=document.createElementNS('http://www.w3.org/2000/svg','use');u.setAttribute('href','#i-'+name);s.setAttribute('aria-hidden','true');s.append(u);return s;}
 function set(id,value){$(id).textContent=String(value??'');}
 function clock(s){if(!finite(s)||s<0)return '—';const total=Math.round(s*1000);const h=Math.floor(total/3600000),m=Math.floor(total/60000)%60,x=Math.floor(total/1000)%60,q=total%1000;return (h?String(h).padStart(2,'0')+':':'')+String(m).padStart(2,'0')+':'+String(x).padStart(2,'0')+'.'+String(q).padStart(3,'0');}
 const labels={ready:'可审片',available:'已有素材',candidate:'原生候选',verified:'已核对',done:'已完成记录',completed:'已完成记录',approved:'已确认',source_only:'仅有原片',missing:'缺少素材',not_generated:'尚未生成',queued:'已排队',running:'处理中',failed:'失败',blocked:'待补条件',planned:'已规划',pending:'待处理',not_started:'待开始',reference:'历史参考',existing:'已有记录',recorded:'已有记录',draft:'草案',partial:'部分覆盖',indexed:'已登记',stale:'待复核'};
 const stageNames={source:'原片证据',review:'对照审片',native:'原生候选',render:'历史渲染',qc:'校验记录',analysis:'索引与分析',planning:'任务规划',assembly:'拼接记录',evidence:'现有证据'};
 function status(v){return labels[v]||text(v)||'暂无状态';}
 function isProduction(m=H.mode){return m==='production'||m==='production-detail';}
 function getScope(){return {mode:H.mode,shotId:H.mode==='detail'?H.detailId:H.selected,group:H.group,production:isProduction()};}
 function emit(name,detail){window.dispatchEvent(new CustomEvent('studio:'+name,{detail}));}
 function stack(info){H.history.push(info);if(H.history.length>32)H.history.shift();}
 function snapshot(){
  let p=null;
  try{p=H.player?.snapshot()||null;}catch{}
  const time=finite(p?.time)?p.time:finite(p?.currentTime)?p.currentTime:finite(p?.absoluteTime)?p.absoluteTime:H.time;
  return {mode:H.mode,detailId:H.detailId,group:H.group,shotId:H.selected,time,
    projectId:H.project?.id||null,frame:p?.frame??p?.sourceFrame,storyShotId:H.story.shotId,storyQuery:H.story.query,storyOffset:H.story.offset,
    graphLeft:$('graph').scrollLeft,graphTop:$('graph').scrollTop,taskTop:taskBoard.scrollTop,shotTop:shotList.scrollTop};
 }
 function pause(){
  if(isProduction()||H.mode!=='review')return;
  const p=snapshot();H.time=p.time;
  try{H.player?.pause();}catch{}
 }
 function selector(id,time,force=false){
  const q=H.by.get(id);if(!q)return;
  if(!H.player&&window.StudioFilmReview?.mount)H.player=window.StudioFilmReview.mount($('film-review-mount'),{
   list:visibleShots,onAutoSelect:q=>{H.playerId=q?.id||null;setShot(q,{time:q?.start});}
  });
  if(!H.player){emit('select-shot',{shot:q,time,frame:null,preserve:true,noPlayer:true});return;}
  if(!force&&H.playerId===id&&!finite(time))return;
  let use=finite(time)?time:undefined;
  if(use!==undefined&&(use<q.start||use>=q.end))use=q.start;
  H.playerId=id;
  try{
   const result=H.player.select(q,use===undefined?{}:{time:use});
   if(result&&typeof result.catch==='function')result.catch(()=>{});
  }catch{}
  emit('select-shot',{shot:q,time:use,frame:null,preserve:true,playerSelected:true});
 }
 function setShot(shot,frameOrOptions){
  const q=H.by.get(typeof shot==='string'?shot:shot?.id);if(!q)return;
  if(H.selected!==q.id)H.time=null;
  H.selected=q.id;
  if(finite(frameOrOptions?.time))H.time=frameOrOptions.time;
  left();
 }
 function restoreOffsets(st){
  if(!st)return;
  requestAnimationFrame(()=>{
   $('graph').scrollLeft=st.graphLeft??0;$('graph').scrollTop=st.graphTop??0;
   taskBoard.scrollTop=st.taskTop??0;shotList.scrollTop=st.shotTop??0;
  });
 }
 function views(){
  board.dataset.hierarchyMode=H.mode;
  $('film-review-panel').hidden=H.mode!=='review';
  $('catalog-task-panel').hidden=!['overview','detail','storyboard','storyboard-shot'].includes(H.mode);
  $('production-panel').hidden=!isProduction();
  $('production-inspector').hidden=!isProduction();
  $('production-hierarchy-toolbar').hidden=!isProduction();
  $('produce-selected').hidden=H.mode!=='production';$('selected-shot-count').hidden=H.mode!=='production';$('assemble-adopted').hidden=H.mode!=='production';$('produce-shot').hidden=H.mode!=='production-detail';
  if(isProduction())set('production-hierarchy-crumb',H.mode==='production-detail'?'制片项目 / '+(H.group||'镜头')+' / 任务节点':'制片项目 / 总节点图');
  const nodeMode=isProduction();
  document.querySelector('#production-nav')?.classList.toggle('selected',!nodeMode);
  document.querySelector('#node-workspace-nav')?.classList.toggle('selected',nodeMode);
  document.querySelector('#project-nav')?.classList.remove('selected');
  document.querySelector('#monitor-nav')?.classList.remove('selected');
  left();
  emit('hierarchy-change',getScope());
 }
 function chooseShot(id,{time,push=true}={}){
  const q=H.by.get(id);if(!q)return;
  const prev=snapshot();
  if(push&&H.mode!=='review')stack(prev);
  if(H.mode==='overview')H.overviewScroll=taskBoard.scrollTop;
  H.mode='review';H.detailId=null;H.group=null;H.selected=q.id;
  H.time=finite(time)?time:(prev.shotId===q.id?prev.time:null);
  ++H.token;
  views();
  selector(q.id,H.time,prev.mode!=='review'||prev.shotId!==q.id);
 }
 function showFilm(shot,opts={}){
  if(shot&&typeof shot==='object'&&!shot.id){opts=shot;shot=null;}
  const id=typeof shot==='string'?shot:shot?.id||H.selected||H.catalog?.defaultShot||H.shots[0]?.id;
  if(id)return chooseShot(id,opts);
  if(opts.push!==false&&H.mode!=='review')stack(snapshot());
  H.mode='review';H.group=null;views();
 }
 function renderedOverview(fromBack=false){
  const id=++H.token;H.mode='overview';H.detailId=null;H.group=null;
  set('catalog-task-title','总任务图');set('catalog-task-breadcrumb',(H.catalog?.title||'影片')+' / 总任务图');
  set('catalog-task-subtitle','按项目证据浏览原片、对照和原生候选。双击任一镜头进入它的任务。');
  $('detail-open-review').hidden=true;views();overviewBody();
  if(!fromBack)requestAnimationFrame(()=>{if(id===H.token)taskBoard.scrollTop=H.overviewScroll;});
 }
 function overview(){
  if(H.mode==='overview')return;
  stack(snapshot());pause();renderedOverview();
 }
 function groupOf(id){return typeof id==='string'?(id.match(/^(shot-\d{1,8})(?:-|$)/i)?.[1]||null):null;}
 function scopedNodes(rows){
  if(H.mode!=='production-detail'||!H.group)return rows;
  return (Array.isArray(rows)?rows:[]).filter(n=>groupOf(n.id)===H.group||groupOf(n.shot?.id)===H.group||groupOf(n.shotId)===H.group);
 }

 function setProject(p){
  if(H.project?.id!==p?.id)H.productionSelected=null;
  H.project=p||null;
  if(isProduction()){
   const k=JSON.stringify([p?.id,...editableShots().map(n=>[n.id,n.title,n.status,n.firstFrame,n.lastFrame])]);
   if(k!==H.projectShotKey){H.projectShotKey=k;left();}
  }
 }
 function setProductionNode(id){if(typeof id==='string'){H.productionSelected=groupOf(id);if(isProduction())left();}}

 function showProduction(p,opts={}){
  const before=snapshot();if(p?.id)setProject(p);
  const changed=before.projectId!==H.project?.id;
  if(opts.push!==false&&!isProduction())stack(before);
  pause();
  if(H.mode!=='production-detail'||changed||opts.preserve===false){H.mode='production';H.group=null;}
  views();
 }
 function productionDetail(id){
  const group=groupOf(id);if(!group)return false;
  if(H.mode==='production-detail'&&H.group===group)return true;
  stack(snapshot());pause();H.mode='production-detail';H.group=group;views();
  requestAnimationFrame(()=>{$('graph').scrollLeft=0;$('graph').scrollTop=0;});
  return true;
 }
 function detail(id,opts={}){
  if(typeof id==='object'){opts={...opts,kind:id.kind||opts.kind};id=id.id||id.nodeId||id.shotId;}
  if(opts.kind==='production'||(!H.by.has(id)&&groupOf(id)))return productionDetail(id);
  const q=H.by.get(id);if(!q)return false;
  if(H.mode==='detail'&&H.detailId===id)return true;
  if(opts.push!==false)stack(snapshot());
  pause();renderedDetail(q);return true;
 }
 function back(){
  const prev=H.history.pop();
  if(!prev){if(H.mode==='production-detail'){H.mode='production';H.group=null;views();}else if(H.mode==='detail'){renderedOverview();}else showFilm(null,{push:false});return;}
  ++H.token;H.selected=H.by.has(prev.shotId)?prev.shotId:H.selected;H.time=prev.time;
  if(prev.mode==='overview')renderedOverview(true);
  else if(prev.mode==='detail'&&H.by.has(prev.detailId))renderedDetail(H.by.get(prev.detailId));
  else if(prev.mode==='storyboard')renderStoryLibrary(prev);
  else if(prev.mode==='storyboard-shot'&&prev.storyShotId)openStoryShot(prev.storyShotId,{push:false,restored:prev});
  else if(prev.mode==='production'||prev.mode==='production-detail'){H.mode=prev.mode;H.group=prev.group;views();}
  else {H.mode='review';H.group=null;H.detailId=null;views();if(H.selected)selector(H.selected,prev.time,true);}
  restoreOffsets(prev);
  emit('hierarchy-restored',{...getScope(),frame:prev.frame,time:prev.time});
 }
 function setCatalog(raw){
  const cat=raw?.catalog||raw;const rows=Array.isArray(cat?.shots)?cat.shots:[];
  const past=H.selected;
  H.catalog=cat||null;
  H.shots=rows.filter(q=>q&&typeof q.id==='string'&&q.id.length&&typeof q.title==='string'&&finite(q.start)&&finite(q.end)&&q.end>q.start);
  H.by=new Map(H.shots.map(q=>[q.id,q]));
  H.selected=H.by.has(past)?past:H.by.has(cat?.defaultShot)?cat.defaultShot:H.shots[0]?.id||null;
  set('film-review-title',text(cat?.title)||'宇宙末日');
  $('open-task-overview').disabled=!H.shots.length;
  views();
  if(H.mode==='review'&&H.selected&&!H.playerId)selector(H.selected,undefined,true);
  else if(H.mode==='overview')overviewBody();
  return H.shots.length;
 }
 function sourceOnly(s){return ['source_only','missing','none','not_available','source-only'].includes(s.reviewStatus)||s.sourceOnly===true;}
 function nativeOf(s){return ['candidate','verified','complete','available','ready'].includes(s.nativeStatus);}
 function visibleShots(){
  const q=String($('film-shot-search').value||'').trim().toLocaleLowerCase();
  return H.shots.filter(s=>!q||[s.id,s.title,s.firstFrame,s.lastFrame,'F'+s.firstFrame,'F'+s.lastFrame].some(v=>String(v??'').toLocaleLowerCase().includes(q)));
 }
 function editableShots(){
  const rows=Array.isArray(H.project?.nodes)?H.project.nodes:[];
  const group=new Map();
  for(const n of rows){const k=groupOf(n?.id);if(k&&n.stage==='shot-render'&&!group.has(k))group.set(k,n);}
  return [...group.values()].sort((a,b)=>(a.firstFrame??1e20)-(b.firstFrame??1e20)||String(a.id).localeCompare(String(b.id)));
 }
 function leftProduction(){
  const q=String($('film-shot-search').value||'').trim().toLocaleLowerCase(),rows=editableShots();
  const found=rows.filter(n=>!q||[n.id,n.title,n.firstFrame,n.lastFrame,'F'+n.firstFrame,'F'+n.lastFrame].some(v=>String(v??'').toLocaleLowerCase().includes(q)));
  const at=shotList.scrollTop;shotList.replaceChildren();
  set('film-shots-title','制片镜头');set('film-shot-count',q?found.length+' / '+rows.length:rows.length);
  if(!found.length){shotList.append(item('p',q?'没有符合条件的制片镜头。':'这个制片项目还没有生成镜头任务。','muted'));return;}
  for(const n of found){
   const g=groupOf(n.id),active=H.group===g||H.productionSelected===g;
   const row=item('div',null,'film-shot-row'+(active?' current':''));row.dataset.productionShotId=g;
   const pick=item('button',null,'film-shot-pick');pick.type='button';pick.dataset.productionSelect=n.id;pick.title=n.title||n.id;pick.setAttribute('aria-current',String(active));
   pick.append(item('strong',n.title||n.id),item('span',g.toUpperCase(),'shot-index'),item('small','F'+String(n.firstFrame??'—')+'–'+String(n.lastFrame??'—')+' · '+status(n.status)));
   pick.onclick=()=>{H.productionSelected=g;left();emit('select-production-node',{nodeId:n.id,group:g});};
   const b=item('button',null,'icon-button film-shot-detail');b.type='button';b.dataset.productionTask=n.id;b.title='打开制片镜头任务：'+(n.title||g);b.setAttribute('aria-label',b.title);b.append(icon('nodes'));b.onclick=()=>detail(n.id,{kind:'production'});
   row.append(pick,b);shotList.append(row);
  }
  shotList.scrollTop=at;
 }
 function left(){
  if(isProduction()){leftProduction();return;}
  set('film-shots-title','影片镜头');
  const q=String($('film-shot-search').value||'').trim();
  const found=visibleShots();
  const at=shotList.scrollTop;shotList.replaceChildren();
  set('film-shot-count',q?found.length+' / '+H.shots.length:H.shots.length||'—');
  if(!found.length){shotList.append(item('p',q?'没有符合条件的镜头。':H.catalog?'影片目录没有可选择的镜头。':'正在读取影片目录…','muted'));return;}
  const frag=document.createDocumentFragment();
  for(const s of found){
   const row=item('div',null,'film-shot-row'+(s.id===H.selected?' current':'')+(s.id===H.detailId&&H.mode==='detail'?' detail-open':''));
   row.dataset.filmShotId=s.id;
   const pick=item('button',null,'film-shot-pick');pick.type='button';pick.dataset.filmSelect=s.id;pick.title=s.title;pick.setAttribute('aria-current',String(s.id===H.selected));
   const index=item('span',s.id.toUpperCase(),'shot-index');
   pick.append(item('strong',s.title),index,item('small',clock(s.start)+' · F'+String(s.firstFrame??'—')+'–'+String(s.lastFrame??'—')));
   pick.onclick=()=>chooseShot(s.id);const op=item('button',null,'icon-button film-shot-detail');op.type='button';op.dataset.filmTask=s.id;op.title='打开镜头任务：'+s.title;op.setAttribute('aria-label',op.title);op.append(icon('nodes'));op.onclick=()=>detail(s.id);
   row.append(pick,op);frag.append(row);
  }
  shotList.append(frag);shotList.scrollTop=at;
 }
 function stageCard(index,title,count,desc){
  const a=item('section',null,'catalog-stage-card');a.append(item('div',index,'eyebrow'),item('h2',title),item('strong',count),item('p',desc));return a;
 }
 function overviewBody(){
  taskBoard.replaceChildren();
  if(!H.shots.length){taskBoard.append(item('p','还没有能核对的镜头目录。','muted'));return;}
  const all=H.shots.length;
  const onlySource=Number.isInteger(H.catalog?.sourceOnlyCount)?H.catalog.sourceOnlyCount:H.shots.filter(sourceOnly).length;
  const hasNative=H.shots.filter(nativeOf).length;
  const sum=item('div',null,'catalog-stage-grid');sum.append(
   stageCard('01 / SOURCE','影片记录',all,'包含镜头、区段与总览，不等同于完成项目数。'),
   stageCard('02 / REVIEW','对照审片记录',Math.max(0,all-onlySource),'来自已登记的真实 360 对照，不伪装成母版。'),
   stageCard('03 / NATIVE','标有原生候选的记录',hasNative,'同一素材可能对应镜头或区段记录。')
  );
  const head=item('div',null,'catalog-list-head');head.append(item('h2','镜头组'),item('span','双击进入 · 按 Enter 也可打开'),storyShelfButton());
  const grid=item('div',null,'catalog-shot-grid');
  for(const s of H.shots){
   const b=item('button',null,'catalog-shot-card');b.type='button';b.dataset.catalogShot=s.id;
   b.append(item('span',s.id.toUpperCase(),'eyebrow'),item('strong',s.title),item('small',clock(s.start)+' · '+(nativeOf(s)?'原生候选':sourceOnly(s)?'仅原片':'对照记录')));
   b.title='双击打开镜头任务：'+s.title;
   b.ondblclick=()=>detail(s.id);
   b.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();detail(s.id);}};
   b.onclick=e=>{if(e.detail===0)detail(s.id);};
   grid.append(b);
  }
  taskBoard.append(sum,head,grid,item('p','任务图反映项目中现有记录；不会把审片代理算成已完成的全片母版。','catalog-footnote'));
 }
 function cardDep(n,rows){return (Array.isArray(n.dependsOn)?n.dependsOn:[]).map(k=>rows.find(d=>d.id===k)?.title||k).filter(x=>typeof x==='string');}
 function graphDetail(q,data){
  taskBoard.replaceChildren();
  const historic=storyEvidence(q,data.storyboard);if(historic)taskBoard.append(historic);
  if(!Array.isArray(data.nodes)||!data.nodes.length){taskBoard.append(item('p','没有可核对的历史节点；还可返回对照审片。','muted'));return;}
  const rows=data.nodes.filter(n=>n&&typeof n.id==='string');
  taskBoard.append(item('h2','该镜头节点','catalog-heading'));
  const stage=item('div',null,'catalog-detail-graph');
  for(const n of rows){
   const b=item('section',null,'catalog-task-node');b.dataset.catalogNode=n.id;
   b.append(item('div',stageNames[n.stage]||text(n.stage).toUpperCase()||'NODE','eyebrow'),item('h3',n.title||n.id),item('span',status(n.status),'status-tag'));
   const deps=cardDep(n,rows);
   if(deps.length)b.append(item('p','前置：'+deps.join(' · ')));stage.append(b);
  }
  taskBoard.append(stage);
  const sheet=item('section',null,'catalog-task-sheet');sheet.append(item('h2','分项任务与检查点'));
  for(const n of rows){
   const b=item('div',null,'catalog-task-check');b.append(item('h3',n.title||n.id));
   const instructions=Array.isArray(n.instructions)?n.instructions.filter(x=>typeof x==='string').join('；'):text(n.instructions);
   if(instructions)b.append(item('p',instructions));
   const list=Array.isArray(n.checklist)?n.checklist.map(x=>text(x)||text(x?.text)).filter(Boolean):[];
   if(list.length){const ul=item('ul');for(const one of list)ul.append(item('li',one));b.append(ul);}
   if(text(n.prompt)){const dt=item('details');dt.append(item('summary','节点提示词 / 核对说明'),item('p',n.prompt));b.append(dt);}
   sheet.append(b);
  }
  if(text(q.note))sheet.append(item('p',q.note,'catalog-footnote'));
  taskBoard.append(sheet);
 }

 function storyValue(v){
  if(typeof v==='string')return v.trim();
  if(v===null||v===undefined)return '';
  if(typeof v==='object'){try{return JSON.stringify(v,null,2);}catch{return '';}}
  return String(v);
 }
 function storyRange(a,b){return Number.isSafeInteger(a)&&Number.isSafeInteger(b)?(a===b?'F'+a:'F'+a+'–'+b):'源帧未登记';}
 function storyTime(x){return typeof x==='string'?x:finite(x)?clock(x):'—';}
 const storyFields=[['visual2d','原片画面拆解'],['vrFront','历史 VR 前方设计'],['vrSidesRear','历史 VR 两侧与后方设计'],['attentionAndDepth','注意力与景深'],['shaderSpec','材质 / 视效历史说明']];
 function storyCount(d){
  const n=d?.overallCount??d?.total;
  if(d?.available===false||!Number.isSafeInteger(n)||n<=0)return;
  H.story.overallCount=n;
  set('storyboard-entry-text','拆片资料库 · '+n+' 镜');
 }
 async function storyApi(path){
  const r=await fetch(path,{cache:'no-store'});const data=await r.json();
  if(!r.ok||data?.ok===false)throw new Error(text(data?.error)||text(data?.note)||'拆片资料暂不可读取。');
  return data;
 }
 function storyInfoBlocks(q,collapsed=false){
  const box=item('div',null,'story-info-grid');
  for(const [field,title] of storyFields){
   const value=storyValue(q[field]);
   if(!value)continue;
   const p=item('p',value,'story-long');
   if(collapsed){
    const d=item('details',null,'story-field');d.append(item('summary',title),p);box.append(d);
   }else{
    const d=item('section',null,'story-field');d.append(item('h3',title),p);box.append(d);
   }
  }
  if(!box.childElementCount)box.append(item('p','这条保存的分镜没有可显示的画面说明。','muted'));
  return box;
 }
 function storyEvidence(q,info){
  if(!info)return null;
  const s=item('section',null,'story-embedded');
  s.append(item('h2','画面拆解／历史画面指引'),item('p',text(info.note)||'历史拆片与当前剪辑按原片帧范围比对；此处不是当前制片提示词。','catalog-footnote'));
  if(info.available===false||!Array.isArray(info.overlaps)||!info.overlaps.length){
   s.append(item('p',info.available===false?'历史资料库尚不可用。':'没有与当前片段相交的历史拆片。','muted'));return s;
  }
  let rows=s;
  if(info.overlaps.length>6){
   rows=item('details',null,'story-overlap-list');
   rows.append(item('summary','展开 '+info.overlaps.length+' 条历史画面记录'));
   s.append(rows);
  }
  for(const rec of info.overlaps){
   if(!rec||typeof rec.shotId!=='string')continue;
   const near=rec.firstFrame!==q.firstFrame||rec.lastFrame!==q.lastFrame;
   const i=item('article',null,'story-evidence-card');i.dataset.storyboardOverlap=rec.shotId;
   const h=item('div',null,'story-evidence-head');const tx=item('div');tx.append(item('h3','历史 '+rec.shotId+(rec.title?' · '+rec.title:'')),item('p','历史范围 '+storyRange(rec.firstFrame,rec.lastFrame)+' · 当前重叠 '+storyRange(rec.overlapFirstFrame,rec.overlapLastFrame),'story-meta'));
   const tag=item('span',rec.boundaryOnly?'单帧交界／旧切点':near?'相邻／旧切点':'切点对齐','status-tag');h.append(tx,tag);
   const b=item('button','查看完整历史条目','button quiet');b.type='button';b.dataset.storyboardDetail=rec.shotId;b.onclick=()=>openStoryShot(rec.shotId);
   i.append(h,storyInfoBlocks(rec,true),b);rows.append(i);
  }
  return s;
 }
 function resetStoryHead(mode,title,meta){
  H.mode=mode;H.group=null;H.detailId=null;
  set('catalog-task-title',title);
  set('catalog-task-breadcrumb',(H.catalog?.title||'影片')+' / 历史拆片资料库'+(mode==='storyboard-shot'?' / '+(H.story.shotId||'条目'):''));
  set('catalog-task-subtitle',meta);$('detail-open-review').hidden=true;views();
 }
 function storyShelfButton(){
  const b=item('button',H.story.overallCount?'拆片资料库 · '+H.story.overallCount+' 镜':'拆片资料库','button');
  b.id='overview-storyboard-library';b.type='button';b.prepend(icon('film'));b.onclick=()=>openStoryLibrary();return b;
 }
 function openStoryLibrary({push=true,restored}={}){
  if(push&&H.mode!=='storyboard')stack(snapshot());
  pause();renderStoryLibrary(restored);
 }
 function renderStoryLibrary(restored){
  if(restored){H.story.query=restored.storyQuery||'';H.story.offset=restored.storyOffset||0;}
  H.story.shotId=null;
  resetStoryHead('storyboard','拆片资料库','保存的历史拆片资料，可搜索全部条目。只读，不改变当前剪辑和节点提示词。');
  taskBoard.replaceChildren();
  const bar=item('form',null,'story-search');bar.id='storyboard-search-form';
  const label=item('label','搜索历史镜头','sr-only');label.htmlFor='storyboard-query';
  const inp=item('input');inp.id='storyboard-query';inp.type='search';inp.value=H.story.query;inp.maxLength=80;inp.placeholder='编号、标题、幕次或画面词';
  const button=item('button','搜索','button');button.type='submit';
  bar.append(label,inp,button);
  const count=item('p','正在读取资料库…','story-meta');count.id='storyboard-results';
  const results=item('div',null,'story-results');results.id='storyboard-list';
  const pager=item('div',null,'story-pager');
  const prev=item('button','上一页','button quiet'),next=item('button','下一页','button quiet');
  prev.id='storyboard-prev';next.id='storyboard-next';prev.type='button';next.type='button';prev.disabled=true;next.disabled=true;
  pager.append(prev,next);taskBoard.append(bar,count,results,pager);
  const searchNow=()=>{H.story.query=inp.value.trim().slice(0,80);H.story.offset=0;syncStoryList(count,results,prev,next,0);};
  bar.onsubmit=e=>{e.preventDefault();searchNow();};
  inp.addEventListener('search',()=>{if(inp.value!==H.story.query)searchNow();});
  prev.onclick=()=>{H.story.offset=Math.max(0,H.story.offset-24);syncStoryList(count,results,prev,next,0);};
  next.onclick=()=>{H.story.offset+=24;syncStoryList(count,results,prev,next,0);};
  syncStoryList(count,results,prev,next,restored?.taskTop??0);
 }
 async function syncStoryList(count,list,prev,next,scroll){
  const token=++H.token;const query=H.story.query,offset=H.story.offset;
  count.textContent='正在读取资料库…';list.replaceChildren();prev.disabled=true;next.disabled=true;
  try{
   const d=await storyApi('/api/storyboard?query='+encodeURIComponent(query)+'&offset='+offset+'&limit=24');
   if(H.mode!=='storyboard'||token!==H.token)return;
   storyCount(d);
   if(d.available===false){count.textContent=text(d.note)||'历史资料库尚不可用。';return;}
   const rows=Array.isArray(d.items)?d.items:[];
   const total=Number.isSafeInteger(d.total)?d.total:rows.length;
   count.textContent=(H.story.overallCount?'全库 '+H.story.overallCount+' 镜 · ':'')+(query?'匹配 ':'')+total+' 项'+(rows.length?' · 第 '+(offset+1)+'–'+(offset+rows.length)+' 项':'');
   if(!rows.length)list.append(item('p','没有符合条件的历史拆片。','muted'));
   for(const rec of rows){
    if(!rec||typeof rec.shotId!=='string')continue;
    const b=item('button',null,'story-result');b.type='button';b.dataset.storyboardShot=rec.shotId;
    const left=item('div');left.append(item('span',rec.shotId,'eyebrow'),item('strong',rec.title||'未命名'));
    const right=item('small',[storyValue(rec.act),storyRange(rec.firstFrame,rec.lastFrame),storyTime(rec.startTime)+' → '+storyTime(rec.endTime)].filter(Boolean).join(' · '),'story-meta');
    b.append(left,right);b.onclick=()=>openStoryShot(rec.shotId);list.append(b);
   }
   prev.disabled=offset===0;next.disabled=offset+rows.length>=total||rows.length===0;
   requestAnimationFrame(()=>{if(token===H.token)taskBoard.scrollTop=scroll;});
  }catch(e){if(token===H.token&&H.mode==='storyboard')count.textContent=e?.message||'历史资料库读取失败。';}
 }
 function openStoryShot(id,{push=true,restored}={}){
  if(typeof id!=='string'||!id.length)return;
  if(push)stack(snapshot());
  pause();H.story.shotId=id;
  resetStoryHead('storyboard-shot','历史 '+id,'单条历史拆片。仅供画面对照与制作参考，不是当前剪辑的节点。');
  const token=++H.token;taskBoard.replaceChildren(item('p','正在读取历史拆片……','muted'));taskBoard.scrollTop=0;
  (async()=>{
   try{
    const d=await storyApi('/api/storyboard-shot?shot='+encodeURIComponent(id));if(token!==H.token||H.mode!=='storyboard-shot')return;
    const q=d.shot;if(!q)throw new Error('没有找到这条历史拆片资料。');
    set('catalog-task-title',q.shotId+' · '+q.title);
    const info=[storyValue(q.act),storyRange(q.firstFrame,q.lastFrame),storyTime(q.startTime)+' → '+storyTime(q.endTime)].filter(Boolean).join(' · ');
    set('catalog-task-subtitle',info+' · 旧资料 / 只读');
    taskBoard.replaceChildren(storyInfoBlocks(q));
    if(restored?.taskTop)requestAnimationFrame(()=>{taskBoard.scrollTop=restored.taskTop;});
   }catch(e){if(token===H.token)taskBoard.replaceChildren(item('p',e?.message||'历史拆片读取失败。','muted'));}
  })();
 }

 function renderedDetail(q){
  if(H.mode==='overview')H.overviewScroll=taskBoard.scrollTop;
  const token=++H.token;
  H.mode='detail';H.group=null;H.detailId=q.id;
  set('catalog-task-title',q.title);
  set('catalog-task-breadcrumb',(H.catalog?.title||'影片')+' / 总任务图 / '+q.id.toUpperCase());
  set('catalog-task-subtitle',clock(q.start)+' — '+clock(q.end)+' · F'+q.firstFrame+'–'+q.lastFrame+' · 历史目录的证据和任务记录（只读）');
  $('detail-open-review').hidden=false;views();
  taskBoard.replaceChildren(item('p','正在读取该镜头的实际任务记录…','muted'));taskBoard.scrollTop=0;
  (async()=>{
   try{
    const r=await fetch('/api/catalog-shot?shot='+encodeURIComponent(q.id),{cache:'no-store'});
    const data=await r.json();
    if(token!==H.token)return;
    if(!r.ok||data?.ok===false)throw new Error(text(data.error)||'本地镜头任务不可用。');
    graphDetail(q,data);
   }catch(e){if(token===H.token)taskBoard.replaceChildren(item('p',e?.message||'没有收到镜头任务。','muted'));}
  })();
 }
 async function loadCatalog(){
  if(H.catalogAsked)return;
  H.catalogAsked=true;
  try{
   const r=await fetch('/api/catalog',{cache:'no-store'});
   const data=await r.json();
   if(!r.ok)throw new Error(text(data?.error)||'影片目录暂不可用。');
   if(!H.catalog)setCatalog(data);
  }catch(e){if(!H.catalog){shotList.replaceChildren(item('p',e?.message||'影片目录不可用。','muted'));$('open-task-overview').disabled=true;}}
 }
 $('film-shot-search').addEventListener('input',left);
 $('open-task-overview').onclick=overview;
 $('open-storyboard-library').onclick=()=>openStoryLibrary();
 storyApi('/api/storyboard?offset=0&limit=1').then(storyCount).catch(()=>{});
 $('catalog-task-back').onclick=back;
 $('production-hierarchy-back').onclick=back;
 $('detail-open-review').onclick=()=>{if(H.detailId)chooseShot(H.detailId);};
 $('project-nav').addEventListener('click',e=>{e.stopImmediatePropagation();$('project-library-panel').open=true;$('project-panel').scrollIntoView({block:'nearest'});},true);
 $('production-nav').addEventListener('click',e=>{e.stopImmediatePropagation();showFilm();},true);
 $('graph').addEventListener('dblclick',e=>{const n=e.target.closest?.('[data-node-id]');if(n&&n.dataset.nodeId)productionDetail(n.dataset.nodeId);});
 window.addEventListener('studio:review-position',e=>{if(e.detail?.shotId===H.selected&&finite(e.detail?.time))H.time=e.detail.time;});
 window.StudioHierarchy={setCatalog,loadCatalog,setProject,setProductionNode,setShot,showFilm,showProduction,detail,overview,openStoryLibrary,openStoryShot,back,getScope,scopedNodes,selectedShot:()=>H.by.get(H.selected)||null,snapshot};
 $('open-task-overview').disabled=true;
 // Root also may inject the linked catalog; delayed load is a safe fallback.
 setTimeout(()=>{if(!H.catalog)loadCatalog();},180);
})();
