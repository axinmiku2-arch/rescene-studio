
/* ReScene Studio production live review. Catalog source clock only; no file writes. */
(() => {
'use strict';
const DIR={front:'前方',left:'左侧',right:'右侧',rear:'身后'};
function labelTime(v){
 const n=Math.max(0,Math.round(Number(v||0)*1000));
 return String(Math.floor(n/60000)).padStart(2,'0')+':'+String(Math.floor(n/1000)%60).padStart(2,'0')+'.'+String(n%1000).padStart(3,'0');
}
const num=(v,fallback)=>typeof v==='number'&&Number.isFinite(v)?v:fallback;
const normalize=(s)=>{
 if(!s||typeof s!=='object'||typeof s.id!=='string'||!s.id.trim())return null;
 return { ...s, title:s.title||s.label||s.name||s.id,
   start:num(s.start,num(s.sourceStart,num(s.startSeconds,num(s.startTick,0)/16000))),
   end:num(s.end,num(s.sourceEnd,num(s.endSeconds,num(s.endTick,0)/16000))),
   firstFrame:num(s.firstFrame,num(s.first_frame,null)),
   lastFrame:num(s.lastFrame,num(s.last_frame,null))};
};
function scopedMedia(value){
 if(typeof value!=='string'||!value.startsWith('/'))return null;
 try{
  const u=new URL(value,location.origin), key=u.searchParams.get('name');
  return u.origin===location.origin&&u.pathname==='/api/catalog-media'&&key?u.pathname+u.search:null;
 }catch{return null;}
}
function mount(host,opts={}){
 if(typeof host==='string')host=document.querySelector(host);
 if(!host)return null;
 if(host.__studioFilmReview)return host.__studioFilmReview;
 host.classList.add('film-review-component');
 host.insertAdjacentHTML('beforeend',[
  '<div class="film-review-head"><div class="film-title-group"><div class="film-review-kicker"><span></span> CUT / LIVE REVIEW</div><h2 id="film-review-shot-title">选择一个镜头</h2><div id="film-review-shot-meta">原片时钟 · 对照视口</div></div><div class="film-review-count" aria-label="当前源时间"><small>SOURCE CLOCK</small><strong id="film-review-clock">00:00.000</strong></div></div>',
  '<div class="film-review-toolbar"><div class="film-direction-group" role="group" aria-label="360 环视方向"><small>360 环视</small><button type="button" data-film-view="front" aria-pressed="true" disabled>前方</button><button type="button" data-film-view="left" aria-pressed="false" disabled>左侧</button><button type="button" data-film-view="right" aria-pressed="false" disabled>右侧</button><button type="button" data-film-view="rear" aria-pressed="false" disabled>身后</button></div><div class="film-mode-group" role="group" aria-label="播放模式" hidden><button type="button" data-film-mode="single" aria-pressed="true">单镜头</button><button type="button" data-film-mode="sequence" aria-pressed="false">顺序预览</button></div></div>',
  '<div class="film-media-grid"><figure class="film-monitor"><figcaption><i></i><b>原片</b><small>REFERENCED SOURCE</small></figcaption><div id="film-source-slot" class="film-screen"><p>点击左侧镜头名称，加载原片。</p></div><div class="film-monitor-foot"><span id="film-source-label">尚未载入</span><span id="film-source-clock">—</span></div></figure>',
  '<figure class="film-monitor film-candidate-monitor"><figcaption><i></i><b id="film-review-view-title">360° 前方 · 单眼</b><small>REVIEW VIEWPORT</small></figcaption><div id="film-candidate-slot" class="film-screen"><p>有同源 360 素材时显示对照。</p></div><div class="film-monitor-foot"><span id="film-candidate-label">尚未载入</span><span id="film-candidate-clock">—</span></div></figure></div>',
  '<div class="film-scrub"><label for="film-review-seek">镜头时间线 <small>ORIGINAL CLOCK</small></label><input type="range" id="film-review-seek" min="0" max="1" step="0.001" value="0" disabled><span id="film-review-range">—</span></div>',
  '<div class="film-transport"><div class="film-play-controls"><button type="button" id="film-step-back" aria-label="后退一秒" title="后退一秒" disabled>−1s</button><button type="button" id="film-review-play" aria-label="播放当前镜头" aria-pressed="false" disabled><span class="film-play-icon">▶</span><span id="film-play-text">播放</span></button><button type="button" id="film-step-forward" aria-label="前进一秒" title="前进一秒" disabled>+1s</button></div><div class="film-transport-meta"><span id="film-review-status" role="status">尚未选中镜头。</span><span id="film-review-frame" aria-label="原片帧号">—</span></div></div>',
  '<p id="film-review-note" class="film-review-note">预览是单眼审片代理，不会写入母版。</p>'
 ].join(''));
 if(typeof opts.list==='function')host.querySelector('.film-mode-group').hidden=false;
 const $=id=>host.querySelector('#'+id);
 const set=(id,v)=>{$(id).textContent=v;};
 let shot=null, activeView='front', mode='single', media=null, clock=0, frame=null, generation=0,
     control=null, run=null, stalledRun=null, loading=false, source=null, review=null, leader=null,
     watchTimer=null;
 const LOAD_LIMIT=120000, STALL_LIMIT=8000;
 function current(rev,r,v){return rev===generation&&run===r&&v?.isConnected&&v===leader;}
 function stopWatch(){if(watchTimer!==null){clearInterval(watchTimer);watchTimer=null;}}
 const expected=['ready','source_only','source-only'];
 function available(out){return expected.includes(out?.status)&&!!scopedMedia(out.source);}
 function within(t){return Math.max(shot.start,Math.min(num(t,shot.start),Math.max(shot.start,shot.end-.000125)));}
 function verified(out){return !!scopedMedia(out?.review);}
 function span(){return [num(media?.start,shot?.start||0),num(media?.end,shot?.end||0)];}
 function notify(){if(typeof opts.onChange==='function')opts.onChange(api.snapshot());host.dispatchEvent(new CustomEvent('studio:review-position',{bubbles:true,detail:{shotId:shot?.id||null,time:clock,frame}}));}
 function paintClock(value,sourceFrame=null){
  const from=shot?.start||0,end=shot?.end||0;
  clock=end>from?Math.max(from,Math.min(value,end)):Math.max(0,value);
  frame=typeof sourceFrame==='number'&&Number.isInteger(sourceFrame)?sourceFrame:null;
  set('film-review-clock',labelTime(clock));set('film-review-frame',frame===null?'—':'F'+frame);
  set('film-source-clock',media?.source?labelTime(clock):'—');
  set('film-candidate-clock',verified(media)?labelTime(clock):'—');
  $('film-review-seek').value=String(clock);updateStepLabels();
 }
 function controls(){
  const active=!!run;
   $('film-review-play').disabled=!active&&!stalledRun&&!(mode==='sequence'&&ordered().length)&&!available(media);
  $('film-review-play').setAttribute('aria-pressed',String(active));
  $('film-review-play').setAttribute('aria-label',active?'暂停审片':mode==='sequence'?'从列表顶部顺序预览':'播放当前镜头');
  set('film-play-text',active?'暂停':'播放');
  $('film-review-seek').disabled=!shot||!(shot.end>shot.start);
  updateStepLabels();
  for(const el of host.querySelectorAll('[data-film-view]')){
   el.disabled=loading||(!verified(media)&&media?.candidateStatus!=='unverified');
   el.setAttribute('aria-pressed',String(el.dataset.filmView===activeView));
  }
  for(const el of host.querySelectorAll('[data-film-mode]'))el.setAttribute('aria-pressed',String(el.dataset.filmMode===mode));
  set('film-review-view-title','360° '+DIR[activeView]+' · 单眼');
 }
 function message(id,text){
  const slot=$(id),p=document.createElement('p');p.textContent=text;slot.replaceChildren(p);
 }
 function setVideo(slot,url,kind,poster,description){
  const target=$(slot);
  if(kind==='image'){
   const pic=document.createElement('img');pic.src=url;pic.alt=description;target.replaceChildren(pic);return null;
  }
  const v=document.createElement('video');v.preload=run?'auto':'metadata';v.muted=true;v.defaultMuted=true;v.playsInline=true;v.src=url;
  if(poster)v.poster=poster;
  v.setAttribute('aria-label',description);target.replaceChildren(v);return v;
 }
 function stopMedia(){
   stopWatch();source?.pause();review?.pause();
 }
 function releaseMedia(){
   stopMedia();
   for(const v of [source,review])if(v){v.removeAttribute('src');v.load();}
 }
 function pause(note){
   run=null;stalledRun=null;stopMedia();controls();
   if(note)set('film-review-status',note);
 }
 function pauseForRetry(r,note){
   if(run!==r)return;
   stalledRun=r;run=null;stopMedia();controls();
   set('film-review-status',note);
   $('film-review-play').disabled=false;
 }
 function ordered(){
  if(typeof opts.list!=='function')return [];
  try{
   const rows=opts.list();if(!Array.isArray(rows))return [];
   const seen=new Set();return rows.map(normalize).filter(s=>s&&s.end>s.start&&!seen.has(s.id)&&seen.add(s.id));
  }catch{return [];}
 }
 function done(r,missing=false){
  if(run!==r)return;
  if(missing)r.skips++;
   r.recovered=false;
   if(r.mode==='sequence'&&r.i+1<r.order.length){
   const next=r.order[++r.i];
   select(next,{run:r,auto:true});
  }else pause(r.mode==='sequence'?'顺序预览结束'+(r.skips?' · 跳过 '+r.skips+' 条暂不可播':' · 播完当前列表'):
     missing?'当前镜头暂不可播放。':'单镜头已播完。');
 }
 function attachVideos(out,asVideo=false,rev=generation){
  releaseMedia();
   source=null;review=null;leader=null;
  const src=scopedMedia(asVideo?(out.sourceVideo||(out.sourceKind==='video'?out.source:null)):out.source);
  const dst=scopedMedia(asVideo?(out.reviewVideo||(out.reviewKind==='video'?out.review:null)):out.review);
  const srcKind=asVideo?'video':out.sourceKind||'video',dstKind=asVideo?'video':out.reviewKind||'video';
  if(src)source=setVideo('film-source-slot',src,srcKind,scopedMedia(out.sourcePoster),'原片画面');
  else message('film-source-slot','当前镜头的原片预览暂不可用。');
  if(dst)review=setVideo('film-candidate-slot',dst,dstKind,scopedMedia(out.reviewPoster),'360° '+DIR[activeView]+'单眼审片画面');
  else message('film-candidate-slot',out.candidateStatus==='unverified'?'候选已登记，当前方向未通过对照校验。':
    available(out)?'当前时间段只有原片，没有已对齐的 360 对照。':'没有就绪的 360 对照。');
  leader=source||review;
  const candidate=review, primary=leader, [sliceFrom,sliceTo]=span();
  if(primary){
    let lastHardSync=0;
    const align=(hard=false)=>{
     if(!candidate||candidate===primary||candidate.paused||candidate.seeking||candidate.readyState<2)return;
     const delta=primary.currentTime-candidate.currentTime, now=performance.now();
     if(hard||(Math.abs(delta)>.5&&now-lastHardSync>1800)){
      if(Math.abs(delta)>.12&&primary.currentTime<candidate.duration){
       try{candidate.currentTime=primary.currentTime;lastHardSync=now;}catch{}
      }
     }
     candidate.playbackRate=Math.abs(delta)>.06?Math.max(.94,Math.min(1.06,1+delta*.25)):1;
    };
    primary.addEventListener('timeupdate',()=>{
     if(!run||!current(rev,run,primary)||primary.paused||primary.seeking)return;
     paintClock(sliceFrom+primary.currentTime);align();
    });
    if(candidate&&candidate!==primary){
     candidate.addEventListener('playing',()=>{if(run&&current(rev,run,primary))align(true);});
     candidate.addEventListener('error',()=>{if(run&&current(rev,run,primary))
      set('film-candidate-label','360 对照未能解码 · 原片继续');});
    }
    primary.addEventListener('ended',()=>{
     if(!run||!current(rev,run,primary))return;
     const r=run,next=sliceTo+.00013;
     if(next<shot.end-.00001){r.recovered=false;load(next,{run:r,minStartAbove:sliceFrom,forceVideo:true});}
     else done(r);
    });
    primary.addEventListener('error',()=>{
     if(rev!==generation||primary!==leader||!primary.isConnected)return;
     if(run)pauseForRetry(run,'原片代理未能解码 · 点击播放重试本镜头');
     else set('film-review-status','本机浏览器无法解码原片代理。');
    });
   }
 }
 function status(out,isPlaying){
  const n=verified(out);
  set('film-source-label',out.source?'同源原片代理':'原片代理暂不可用');
  set('film-candidate-label',n?(out.candidateResolution?String(out.candidateResolution)+' 源候选 · ':'')+
     (out.proxyWidth||960)+'×'+(out.proxyHeight||540)+' 单眼':out.candidateStatus==='unverified'?'对照待校验':'仅原片');
  const scoped=run?.mode==='sequence'?(run.i+1)+' / '+run.order.length+' · ':'';
  set('film-review-status',scoped+(isPlaying?'播放中 · ':n?'对照就绪 · ':available(out)?'原片可用 · ':'预览不可用 · ')+shot.id.toUpperCase());
  const details=out.note||(n?'对照窗口显示单眼审片代理，不是双目成片。':'未用原片替代 360 对照。');
  set('film-review-note',details);
 }
 function startSide(v,goal,rev,r,primary){
   if(!v)return;
   const active=()=>current(rev,r,primary)&&v.isConnected&&(v===source||v===review);
   const follow=v!==primary;
   const fail=()=>{
    if(!active())return;
    if(!follow)pauseForRetry(r,'原片无法开始播放 · 点击播放重试本镜头');
    else set('film-candidate-label','360 对照暂不可用 · 原片继续');
   };
   const play=()=>{
    if(!active())return;
    try{
     const offset=(follow?Math.max(goal,span()[0]+primary.currentTime):goal)-span()[0];
     if(Number.isFinite(v.duration)&&Math.abs(v.currentTime-offset)>.018)
      v.currentTime=Math.max(0,Math.min(offset,Math.max(0,v.duration-.002)));
     v.play().catch(fail);
    }catch{fail();}
   };
   if(v.readyState>=1)play();
   else{
    v.addEventListener('loadedmetadata',play,{once:true});
    // Request media now, even when metadata wasn't preloaded. play() is allowed to wait;
    // recovery is driven by the original clip's actual advancing playback time instead.
    v.play().catch(fail);
   }
 }
 function watchProgress(primary,other,rev,r){
   stopWatch();
   let previous=primary.currentTime, advancedAt=performance.now(), otherAt=advancedAt,
       previousOther=other?.currentTime||0, buffering=false, otherBuffering=false;
   watchTimer=setInterval(()=>{
    if(!current(rev,r,primary)){stopWatch();return;}
    const now=performance.now(),t=primary.currentTime;
    if(Math.abs(t-previous)>.015){
     previous=t;advancedAt=now;
     if(buffering){buffering=false;status(media,true);}
    }
    if(primary.ended)return;
    if(now-advancedAt>=2000&&!buffering){
     buffering=true;set('film-review-status','原片正在缓冲 · 保留当前位置…');
    }
    if(now-advancedAt>=STALL_LIMIT){
     if(r.recovered){pauseForRetry(r,'原片未能继续 · 点击播放重试本镜头');return;}
     r.recovered=true;const at=within(Math.max(clock,span()[0]+t));
     load(at,{run:r,forceVideo:true});return;
    }
    if(other&&other!==primary&&!other.ended&&!other.error){
     if(Math.abs(other.currentTime-previousOther)>.015){
      previousOther=other.currentTime;otherAt=now;
      if(otherBuffering){otherBuffering=false;status(media,true);}
     }else if(now-otherAt>=2000&&!otherBuffering){
      otherBuffering=true;set('film-candidate-label','360 对照缓冲中 · 原片继续');
     }
    }
   },500);
 }
 async function playMedia(r,rev=generation,alreadyForced=false){
   if(run!==r||rev!==generation||!available(media))return;
   const goal=within(clock),out=media;
   if(!source||leader!==source||!source.isConnected){
    if(!scopedMedia(out.sourceVideo)&&out.sourceKind!=='video'){
     if(alreadyForced){done(r,true);return;}
     await load(goal,{run:r,forceVideo:true});return;
    }
    attachVideos(out,true,rev);
   }
   const primary=leader;
   if(!primary){done(r,true);return;}
   status(out,true);
   watchProgress(primary,review,rev,r);
   startSide(source,goal,rev,r,primary);startSide(review,goal,rev,r,primary);
 }
 async function load(time,{run:r=null,minStartAbove,forceVideo=false}={}){
  if(!shot||r&&run!==r)return false;
  stopMedia();
  control?.abort();const req=new AbortController();control=req;
  const rev=++generation,id=shot.id, requested=activeView;
  loading=true;controls();
  set('film-review-status',(run?.mode==='sequence'?(run.i+1)+' / '+run.order.length+' · ':'')+'正在读取 '+id.toUpperCase()+'…');
  const p=new URLSearchParams({shot:id,view:requested});
  if(Number.isFinite(time)&&shot.end>shot.start)p.set('seek',String(within(time)));
  if(forceVideo||r)p.set('play','1');
   let timedOut=false;
   const limit=setTimeout(()=>{timedOut=true;req.abort();},LOAD_LIMIT);
   try{
    const response=await fetch('/api/catalog-preview?'+p,{signal:req.signal,cache:'no-store'});
   if(!response.ok)throw Error('HTTP '+response.status);
   const out=await response.json();
   if(req.signal.aborted||rev!==generation||shot?.id!==id)return false;
   if(scopedMedia(out.review)&&out.view!==requested&&(out.view||requested!=='front'))throw Error('未找到指定方向');
   media=out;
   loading=false;
   const stamp=num(out.nominalPts,num(out.start,shot.start));paintClock(stamp,out.sourceFrame);
   attachVideos(out,false,rev);status(out,false);controls();notify();
   if(r&&run===r){
    if(!available(out)||Number.isFinite(minStartAbove)&&num(out.start,shot.start)<=minStartAbove)done(r,true);
    else await playMedia(r,rev,forceVideo);
   }
   return available(out);
  }catch(e){
   if(rev!==generation||req.signal.aborted&&!timedOut)return false;
    loading=false;releaseMedia();media=null;source=null;review=null;leader=null;
    if(timedOut){
     if(r&&run===r)pauseForRetry(r,'代理准备超时 · 点击播放重试本镜头');
     else set('film-review-status','代理准备超时 · 请重新选择此镜头');
     controls();return false;
    }
   message('film-source-slot','此镜头的原片预览暂不可用。');message('film-candidate-slot','无法读取对应时间段的 360 对照。');
   set('film-review-status','预览请求失败 · '+id.toUpperCase());
   set('film-source-label','原片代理未就绪');set('film-candidate-label','对照代理未就绪');
   set('film-review-note','请确认项目外置素材仍在原位置；不会用其他片段替代。');controls();notify();
   if(r&&run===r)done(r,true);
    return false;
   }finally{clearTimeout(limit);}
 }
 function select(item,options={}){
  const next=normalize(item);
  if(!next)return Promise.resolve(false);
  if(!options.run)pause();else if(options.run!==run)return Promise.resolve(false);
  releaseMedia();
   shot=next;media=null;source=null;review=null;leader=null;
  const slider=$('film-review-seek');slider.min=String(shot.start);slider.max=String(Math.max(shot.start,shot.end));
  const target=typeof options.time==='number'?within(options.time):shot.start;
  paintClock(target);
  set('film-review-shot-title',shot.id.toUpperCase()+' · '+shot.title);
  set('film-review-shot-meta',Number.isInteger(shot.firstFrame)&&Number.isInteger(shot.lastFrame)?
   'F'+shot.firstFrame+'–F'+shot.lastFrame+' ／ 原片时钟':'原片时钟 · 镜头范围');
  set('film-review-range',labelTime(shot.start)+' — '+labelTime(shot.end));
  message('film-source-slot','正在加载原片代理…');message('film-candidate-slot','正在校验同源 360 对照…');
  set('film-source-label','读取中…');set('film-candidate-label','校验中…');
  if(options.auto&&typeof opts.onAutoSelect==='function')opts.onAutoSelect(shot);
  return load(typeof options.time==='number'?target:null,{run:options.run});
 }
 function seek(t){
  if(!shot||!(shot.end>shot.start))return;
  pause();const next=within(t);paintClock(next);load(next);
 }
 function toggle(){
  if(run){pause('已暂停。');return;}
   if(stalledRun){
    run=stalledRun;stalledRun=null;run.recovered=false;controls();
    load(within(clock),{run,forceVideo:true});return;
   }
   if(mode==='sequence'){
   const order=ordered();
   if(!order.length){set('film-review-status','当前列表没有可预览的镜头。');return;}
   run={mode,order,i:0,skips:0};controls();select(order[0],{run,auto:true});return;
  }
  if(!available(media))return;
  run={mode,skips:0};controls();
  if(leader?.ended&&span()[1]>=shot.end-.0002){clock=shot.start;load(shot.start,{run});}
  else playMedia(run);
 }
 $('film-review-play').addEventListener('click',toggle);
 $('film-review-seek').addEventListener('input',e=>set('film-review-clock',labelTime(+e.target.value)));
 $('film-review-seek').addEventListener('change',e=>seek(+e.target.value));
 function exactClock(){return Number.isFinite(media?.nominalPts)&&Math.abs(clock-media.nominalPts)<.0002;}
 const steps=[['film-step-back',-1],['film-step-forward',1]];
 function updateStepLabels(){
  for(const [id,n] of steps){
   const button=$(id),neighbor=n<0?media?.prevPts:media?.nextPts, hasNeighbor=exactClock()&&Number.isFinite(neighbor);
   button.textContent=(n<0?'−':'+')+(hasNeighbor?'1帧':'1s');
   const label=(n<0?'后退':'前进')+(hasNeighbor?'一帧':'一秒');
   button.title=label;button.setAttribute('aria-label',label);
   const terminal=exactClock()&&media&&((n<0&&media.prevPts===null)||(n>0&&media.nextPts===null));
   button.disabled=!shot||loading||!available(media)||terminal||(n<0?clock<=shot.start+.00013:clock>=shot.end-.00013);
  }
 }
 for(const [id,n] of steps)$(id).addEventListener('click',()=>{
  if(!shot)return;
  const neighbor=n<0?media?.prevPts:media?.nextPts;
  seek(Number.isFinite(neighbor)&&exactClock()?neighbor:clock+n);
 });
 for(const button of host.querySelectorAll('[data-film-view]'))button.addEventListener('click',()=>{
  const next=button.dataset.filmView;if(!shot||!DIR[next]||next===activeView)return;
  const at=clock, r=run;activeView=next;load(at,{run:r});
 });
 for(const button of host.querySelectorAll('[data-film-mode]'))button.addEventListener('click',()=>{
  const next=button.dataset.filmMode;if(next===mode)return;
  mode=next;pause(mode==='sequence'?'播放时从左侧当前列表顶部开始。':'只播放当前镜头。');
 });
 const api={select,pause:()=>pause('已暂停。'),snapshot:()=>({shot:shot?.id||null,time:clock,frame,view:activeView,playing:!!run,
        status:media?.status||(loading?'loading':'idle')}),resume:()=>{if(!run)toggle();}};
 host.__studioFilmReview=api;return api;
}
window.StudioFilmReview=Object.freeze({mount});
})();
// eof
