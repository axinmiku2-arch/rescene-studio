(() => {
'use strict';
const el=id=>document.getElementById('tg-'+id);
const params=new URLSearchParams(location.search);
const STATE={project:null,id:null,review:null,model:null,batch:null,newTask:null,reviewApi:false,busy:false,proofStamp:'',batchStamp:'',modelStamp:'',poll:null,polling:false};
const idPattern=/^p-[0-9a-f]{24}$/;
const text=(el,value)=>{el.textContent=value==null?'':String(value);};
const show=(el,visible)=>{el.hidden=!visible;};
const integer=v=>typeof v==='number'&&Number.isInteger(v)&&v>0?v:null;
const arr=v=>Array.isArray(v)?v:[];
const object=v=>v&&typeof v==='object'&&!Array.isArray(v)?v:null;
const title=p=>p?.title||'无界剧场制片';
const loading=()=>STATE.busy||new Set(['queued','running','processing','pausing','pending']).has((STATE.newTask||STATE.project?.task)?.status);
const decimal=(a,d=1)=>a.toLocaleString('zh-CN',{maximumFractionDigits:d});
const bytes=v=>!Number.isFinite(v)?'':v>=1024**3?decimal(v/1024**3,2)+' GiB':decimal(v/1024**2,1)+' MiB';
const projectQuery=()=>'?id='+encodeURIComponent(STATE.id);
const frameUrl=n=>'/api/theatre/frame'+projectQuery()+'&frame='+n;
const graphUrl=()=>'/production.html?project='+encodeURIComponent(STATE.id);
const notification=(msg,error=false)=>{
 const n=el('message');text(n,msg);n.classList.toggle('error',error);show(n,!!msg);
};
const e=(tag,val,className)=>{
 const item=document.createElement(tag);if(val!==undefined)text(item,val);if(className)item.className=className;return item;
};
async function api(path, data, optional=false){
 const resp=await fetch(path,data===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
 if(optional&&(resp.status===404||resp.status===405||resp.status===501))return null;
 const payload=await resp.json().catch(()=>null);
 if(!resp.ok||!payload||payload.error)throw new Error(payload?.error||('工作站请求未完成（'+resp.status+'）'));
 return payload;
}
async function copy(str,ok){
 if(!str)throw new Error('没有可复制的内容。');
 try{await navigator.clipboard.writeText(str);}
 catch{
   const active=document.activeElement;
   const t=e('textarea');t.value=str;t.style.position='fixed';t.style.left='-120vw';document.body.append(t);t.select();
   let copied=false;try{copied=document.execCommand('copy');}finally{t.remove();active?.focus();}
   if(!copied)throw new Error('剪贴板不可用，请展开提示词后手动复制。');
 }
 notification(ok);
}
function mark(index){
 for(const li of document.querySelectorAll('#tg-steps li')){
  const step=Number(li.dataset.step);
  li.classList.toggle('active',step===index);li.classList.toggle('done',step<index);
  const button=li.querySelector('button');
  if(step===index)button.setAttribute('aria-current','step');else button.removeAttribute('aria-current');
 }
}
function scroll(id){document.getElementById(id)?.scrollIntoView({behavior:'smooth',block:'start'});}
function pill(el,msg,isOk){text(el,msg);el.classList.toggle('ok',isOk);}
function showFrames(host,frames,keyProp){
 const items=arr(frames).filter(v=>integer(typeof v==='number'?v:v?.frame)||integer(v?.frameNumber)||integer(v?.number));
 const stamp=(STATE.id||'')+'|'+items.map(v=>typeof v==='number'?v:[v.frame,v.frameNumber,v.number,v.sha256,v.href].join(':')).join(',');
 if(STATE[keyProp]===stamp)return;
 STATE[keyProp]=stamp;host.replaceChildren();
 for(const v of items.slice(0,12)){
   const n=integer(typeof v==='number'?v:v.frame)||integer(v.frameNumber)||integer(v.number);
   const href=typeof v==='object'&&typeof v.href==='string'&&/^\/api\/(?:theatre\/)?frame\?/.test(v.href)?v.href:frameUrl(n);
   const a=e('a');a.href=href;a.target='_blank';a.rel='noopener';a.title='打开实际源帧 F'+n;
   const im=e('img');im.src=href;im.alt='源帧 F'+n;im.loading='lazy';
   a.append(im,e('span','源帧 F'+n));
   host.append(a);
 }
}
function readCount(){
 const start=integer(Number(el('first').value)),count=integer(Number(el('count').value)),max=Number(el('count').max)||8;
 if(!start||!count||count>max)throw Error('请填写有效的起始帧和批次大小。');
 const total=STATE.project?.indexSummary?.frame_count??STATE.review?.counts?.indexed;
 if(integer(total)&&start>total)throw Error('起始帧超出原片索引。');
 return {id:STATE.id,firstFrame:start,count};
}
function frameCount(){
 const c=object(STATE.review?.counts)||{};
 return typeof c.indexed==='number'?c.indexed:STATE.project?.indexSummary?.frame_count||0;
}
function reviewedCount(){
 const c=object(STATE.review?.counts)||{};
 return typeof c.reviewed==='number'?c.reviewed:0;
}
function batchData(){
 return STATE.batch||STATE.review?.batch||null;
}
function promptText(){
 return batchData()?.prompt||STATE.review?.prompt||'';
}
function storyboardPrompt(){
 const r=STATE.review||{};
 return r.storyboardPrompt||r.storyboard_prompt||r.prompts?.storyboard||'';
}
function paintModel(){
 const m=STATE.model||{},indexed=!!frameCount(),busy=loading(),configured=m.configured===true;
 const stamp=[STATE.id,String(configured),m.id||m.model,m.endpoint].join('|');
 if(stamp!==STATE.modelStamp){
  STATE.modelStamp=stamp;
  el('model-id').value=m.id||m.model||'';
  el('model-endpoint').value=m.endpoint||'http://127.0.0.1:11434';
 }
 text(el('model-copy'),!STATE.reviewApi?'当前工作站没有审片模型接口；帧索引和节点仍可用。'
 :configured?'已设定 '+(m.id||m.model||'本机视觉模型')+'。实际调用逐批读取源帧，不会自动启动后台模型服务。'
 :'未配置本机视觉模型。可配置已经运行的 Ollama 视觉模型，或把实帧与提示词交给外部模型。');
 show(el('model-form').closest('details'),STATE.reviewApi);
 el('model-save').disabled=busy;
 el('model-clear').disabled=busy||!configured;
 el('model-run').disabled=busy||!indexed||!configured;
 el('full-review').disabled=busy||!indexed||!configured;
 const t=STATE.newTask||STATE.project?.task;
 show(el('review-stop'),busy&&/vision|theatre|review/i.test([t?.kind,t?.type,t?.stage].filter(Boolean).join(' ')));
 el('model-run').title=configured?'':'先配置一个已运行的本机视觉模型。';
 el('prepare').disabled=busy||!indexed;
 el('batch-next').disabled=busy||!indexed||!batchData();
 el('first').disabled=busy;el('count').disabled=busy;
}
function paintTask(){
 const t=STATE.newTask||STATE.project?.task||STATE.review?.task;
 show(el('task'),!!t);
 if(!t)return;
 const status=t.status||'',label={queued:'已排队',running:'实际运行中',processing:'实际运行中',done:'操作完成',complete:'操作完成',completed:'操作完成',failed:'操作未完成',paused:'已暂停',stopped:'已停止',cancelled:'已取消'}[status]||'任务状态';
 text(el('task-text'),[label,t.message||t.detail||''].filter(Boolean).join(' · '));
 el('task').classList.toggle('bad',status==='failed');
 el('task').classList.toggle('ok',['done','complete','completed','paused','stopped'].includes(status));
}
function paint(){
 const p=STATE.project,has=!!p;
 show(el('create'),!has);for(const id of ['source','review','graph','open-top'])show(el(id),has);
 if(!p){mark(1);return;}
 const modelWork=loading(),src=p.sourceInput,hasSource=!!src,index=p.indexSummary||{},indexed=!!frameCount(),reviewed=reviewedCount(),nodes=arr(p.nodes),batch=batchData();
 const state=!hasSource?'等候原片':!indexed?'可启动源片审片':!nodes.length?'已得到源帧索引':reviewed?'已有视觉审片证据':'节点骨架待精审';
 text(el('title'),title(p));text(el('sub'),'无界剧场项目 · '+p.id);text(el('stage'),state);
 mark(!hasSource?2:!indexed||!nodes.length?3:4);
 const path=p.sourceGuide?.folder||'';
 text(el('folder'),path||'工作区尚未返回路径');
 el('copy-folder').disabled=!path;el('refresh').disabled=STATE.busy;
 pill(el('source-state'),hasSource?src.name+' · '+bytes(src.bytes):'未识别到唯一原片',hasSource);
 el('dirs').replaceChildren(...arr(p.directories).map(v=>e('li',v)));
 el('scan').disabled=modelWork||!hasSource;
 text(el('scan'),indexed?'已完成源帧索引':'从原片开始审片');
 // Never regenerate an existing task graph from this wizard. Preserve existing creative edits and adopted candidates.
 if(indexed){el('scan').disabled=true;el('scan').title='本项目已有源帧索引。重新生成会影响现有计划，请另建项目。';}
 else el('scan').title='';
 const facts=[];
 if(indexed){
  facts.push('已索引 '+decimal(frameCount(),0)+' 帧');facts.push('视觉审片 '+decimal(reviewed,0)+' 帧');
  if(Number.isFinite(index.segmentCount))facts.push(decimal(index.segmentCount,0)+' 个场景区间');
  if(Number.isFinite(index.duration_s))facts.push('原片 '+decimal(index.duration_s,2)+' 秒');
  if(index.width&&index.height)facts.push(index.width+'×'+index.height);
 }
 el('stats').replaceChildren(...facts.map(v=>e('span',v)));
 show(el('stats'),facts.length>0);
 pill(el('review-state'),reviewed?'视觉证据 '+reviewed+' / '+frameCount():indexed?'索引已建立':hasSource?'原片已就绪':'等待素材',indexed);
 showFrames(el('frames'),p.previewFrames,'proofStamp');
 show(el('batch'),!!STATE.reviewApi&&indexed);
 showFrames(el('batch-frames'),batch?.frames,'batchStamp');
 const past=arr(STATE.review?.batches).filter(x=>x?.batchId&&integer(x.start)&&integer(x.count));
 const picker=el('batch-picker'),pastStamp=past.map(x=>[x.batchId,x.start,x.count,x.status].join(':')).join('|');
 if(el('batch-picker-wrap').dataset.stamp!==pastStamp){
  el('batch-picker-wrap').dataset.stamp=pastStamp;
  picker.replaceChildren(...past.map(x=>{const option=e('option','F'+x.start+'–F'+(x.start+x.count-1)+' · '+({reviewed:'已审',prepared:'已准备'}[x.status]||x.status||'已保留'));option.value=x.batchId;return option;}));
 }
 if(batch?.batchId&&Array.from(picker.options).some(x=>x.value===batch.batchId))picker.value=batch.batchId;
 show(el('batch-picker-wrap'),past.length>1);
 picker.disabled=modelWork;
 pill(el('batch-state'),batch?'批次已准备':'未准备',!!batch);
 const start=batch?.start||batch?.firstFrame,count=batch?.count||arr(batch?.frames).length;
 text(el('batch-detail'),start&&count?'当前 F'+start+'–F'+(Number(start)+Number(count)-1)+'，生成的都是实际原帧。':'先指定源片帧号，再生成可核对的证据批次。');
 const prompt=promptText();
 el('prompt').disabled=!prompt;
 el('prompt-text').value=prompt;
 show(el('import-area'),indexed&&STATE.reviewApi);
 el('import').disabled=modelWork||!indexed||!batch;
 const story=storyboardPrompt();
 const bundle=batch?.bundleUrl||STATE.review?.bundleUrl||'';
 const validBundle=typeof bundle==='string'&&bundle.startsWith('/api/theatre/')&&!bundle.includes('..');
 show(el('download-bundle'),validBundle);if(validBundle)el('download-bundle').href=bundle;
 const reviewNotes=STATE.review?.notes;
 const notes=(Array.isArray(reviewNotes)?reviewNotes:arr(reviewNotes?.observations)).filter(n=>n&&integer(n.frame)&&typeof n.description==='string');
 show(el('notes'),notes.length>0);
 el('note-list').replaceChildren(...notes.slice(0,12).map(n=>{const item=e('li');item.append(e('strong','源帧 F'+n.frame),e('p',n.description));return item;}));
 show(el('storyboard-exchange'),indexed&&STATE.reviewApi&&!!(story||reviewed));
 el('storyboard-prompt').disabled=!story;el('storyboard-prompt-text').value=story;
 el('storyboard-import').disabled=modelWork||!reviewed;
 paintModel();paintTask();
 const plan=object(p.planEvidence)||{},review=object(STATE.review)||{},storyboard=object(review.storyboard);
 show(el('apply'),!!storyboard&&nodes.length>0);el('apply').disabled=modelWork;
 const overview=[storyboard?.summary||storyboard?.overview||review.overview||plan.overview,storyboard?.script||review.scriptDraft||plan.scriptDraft,plan.draftOnly&&!storyboard?.script&&!review.scriptDraft?'目前仅是可编辑骨架，未把时间戳索引当成视觉审片。':null].filter(s=>typeof s==='string'&&s.trim());
 show(el('plan'),overview.length>0);
 text(el('plan'),overview.join('\n\n'));
 const shot=nodes.filter(n=>n?.stage==='shot-render').length;
 pill(el('graph-state'),nodes.length?nodes.length+' 个节点 · '+shot+' 个制片镜头':'等待审片',nodes.length>0);
 const keyStages=['index','review','storyboard','assemble','qc','package'];
 const selected=nodes.filter(n=>keyStages.includes(n?.stage)).slice(0,6);
 const shown=selected.length?selected:nodes.slice(0,6);
 el('node-strip').replaceChildren(...shown.map(n=>{
  const item=e('li',n.title||n.id);item.append(e('small',n.instructions?'含具体指引':'在节点工作台查看'));return item;
 }));
 const url=graphUrl();
 el('open').href=url;el('open-top').href=url;
 const eligible=!!p.canRenderNative&&shot>0&&indexed;
 el('produce').disabled=modelWork||!eligible;
 show(el('stop'),modelWork&&(p.task?.kind==='produce'||p.task?.type==='produce'||p.task?.stage==='rendering'));
 text(el('graph-note'),eligible?'此项目具备原生 ERP 源片和制片节点。可先检查清单、提示词和依赖，再显式启动候选队列。'
 :'现有制片器只接受真正的原生 ERP。普通平片可以审片、编排任务或交给外部工具制作，但不会被强行拉伸成 360°。');
}
async function refresh(quiet=false){
 if(!STATE.id||STATE.polling)return;
 STATE.polling=true;
 try{
   const response=await api('/api/project'+projectQuery());
   if(!response.project)throw Error('未找到该项目。');
   STATE.project=response.project;
   try{
    const detail=await api('/api/theatre/review'+projectQuery(),undefined,true);
    STATE.reviewApi=!!detail;
    STATE.review=detail?.review||null;
    STATE.model=detail?.model||null;
    STATE.batch=detail?.batch||detail?.review?.batch||null;
    STATE.newTask=detail?.task||null;
   }catch(err){if(!quiet)notification('无法读取模型状态：'+err.message,true);}
   pill(el('health'),'本机已连接',true);paint();
 }catch(err){pill(el('health'),'连接未完成',false);if(!quiet)throw err;}
 finally{STATE.polling=false;}
}
function poll(){
 if(STATE.poll)return;
 STATE.poll=setInterval(()=>{if(STATE.id&&!document.hidden&&!STATE.busy)void refresh(true);},2000);
}
async function action(fn,keep=false){
 if(STATE.busy)return;
 STATE.busy=true;if(!keep)notification('');paint();
 try{await fn();}
 catch(err){notification(err?.message||'操作未完成。',true);}
 finally{STATE.busy=false;paint();}
}
async function write(route,body,msg){
 const r=await api(route,body);
 if(r.project)STATE.project=r.project;
 if(r.review)STATE.review=r.review;
 if(r.model)STATE.model=r.model;
 if(r.batch)STATE.batch=r.batch;
 if(r.task)STATE.newTask=r.task;
 await refresh(true);
 if(msg)notification(msg);
 return r;
}
function payload(input,name){
 const value=input.value.trim();
 if(!value)throw Error('请先粘贴'+name+'。');
 if(value.length>200000)throw Error(name+'过大，请分批提交。');
 try{const data=JSON.parse(value);if(!object(data))throw Error();return data;}
 catch{throw Error(name+'不是有效 JSON 对象。请只粘贴 JSON，不要带 Markdown 围栏。');}
}
el('create-form').addEventListener('submit',ev=>{
 ev.preventDefault();
 void action(async()=>{
  const result=await api('/api/projects',{title:el('name').value.trim(),layout:el('layout').value,resolution:Number(el('width').value)});
  if(!idPattern.test(result.project?.id||''))throw Error('项目未返回有效编号。');
  STATE.id=result.project.id;STATE.project=result.project;
  history.replaceState(null,'','/theatre.html?project='+encodeURIComponent(STATE.id));await refresh();poll();scroll('tg-source');
  notification('项目目录已创建。请先把一部原片放进 01_Source。');
 });
});
el('copy-folder').onclick=()=>void action(()=>copy(STATE.project?.sourceGuide?.folder,'原片目录已复制。'));
el('refresh').onclick=()=>void action(async()=>{await refresh();notification(STATE.project?.sourceInput?'已识别原片，可以开始审片。':'尚未识别到唯一原片。请确认已复制完成，且目录中只有一部支持格式的视频。');});
el('scan').onclick=()=>void action(()=>write('/api/scan',{id:STATE.id},'已提交审片。请等源帧索引和任务节点生成；这一步不使用视觉模型。'));
el('model-form').onsubmit=ev=>{
 ev.preventDefault();void action(()=>{
  const endpoint=el('model-endpoint').value.trim(),model=el('model-id').value.trim();
  if(!/^http:\/\/127\.0\.0\.1:\d{2,5}\/?$/.test(endpoint))throw Error('请输入 127.0.0.1 的 HTTP Ollama 地址，例如 http://127.0.0.1:11434。');
  if(!model)throw Error('请输入已安装的视觉模型 ID。');
  if(/qwen3[:\-/]1[._-]7b/i.test(model))throw Error('Qwen3 1.7B 已停用。');
  return write('/api/theatre/model',{id:STATE.id,endpoint,model},'已保存本机视觉模型设置。开始审片时会检查服务是否可用。');
 });
};
el('model-clear').onclick=()=>void action(()=>write('/api/theatre/model',{id:STATE.id,endpoint:null,model:null},'已切回外部模型模式。'));
el('prepare').onclick=()=>void action(()=>write('/api/theatre/prepare',readCount(),'已请求准备指定源帧。证据就绪后可复制提示词。'));
el('model-run').onclick=()=>void action(()=>write('/api/theatre/review',readCount(),'已交给配置的视觉模型处理指定帧，实际结果请看审片计数和任务状态。'));
el('full-review').onclick=()=>{if(!loading()&&STATE.model?.configured)el('full-dialog').showModal();};
el('full-dialog').addEventListener('close',()=>{
 const dialog=el('full-dialog');if(dialog.returnValue!=='yes')return;dialog.returnValue='';
 void action(()=>write('/api/theatre/review',{id:STATE.id,firstFrame:1,count:12,whole:true},'整片视觉审片已请求。工作站只会逐帧记录完成的证据。'));
});
el('review-stop').onclick=()=>void action(()=>write('/api/stop',{id:STATE.id},'已请求暂停。成功验收的帧会保留。'));
el('batch-picker').onchange=()=>{
 const batchId=el('batch-picker').value;
 if(batchId&&batchId!==batchData()?.batchId)void action(()=>write('/api/theatre/batch',{id:STATE.id,batchId},'已打开保存的审片批次。'));
};
el('batch-next').onclick=()=>{
 const b=batchData(),s=integer(b?.start)||integer(b?.firstFrame),n=integer(b?.count)||arr(b?.frames).length;
 if(s&&n){const next=s+n;if(frameCount()&&next>frameCount()){notification('当前批次已到片尾。');return;}el('first').value=String(next);notification('起始帧已移到 F'+next+'。可先准备外部批次，或调用本机模型。');}
};
el('prompt').onclick=()=>void action(()=>copy(promptText(),'已复制审片提示词。请与页面列出的同一批源帧一起使用。'));
el('storyboard-prompt').onclick=()=>void action(()=>copy(storyboardPrompt(),'已复制分镜和剧本提示词。'));
el('import').onclick=()=>void action(async()=>{
 const data=payload(el('result'),'审片结果');
 await write('/api/theatre/import',{id:STATE.id,review:data},'外部视觉审片已校验并保存。');el('result').value='';
});
el('storyboard-import').onclick=()=>void action(async()=>{
 const data=payload(el('storyboard-data'),'分镜结果');
 await write('/api/theatre/storyboard',{id:STATE.id,storyboard:data},'分镜草稿已校验并保存。核对后可填入节点。');el('storyboard-data').value='';
});
el('apply').onclick=()=>{if(!loading()&&STATE.review?.storyboard)el('apply-confirm').showModal();};
el('apply-confirm').addEventListener('close',()=>{
 const dialog=el('apply-confirm');if(dialog.returnValue!=='yes')return;
 dialog.returnValue='';
 void action(()=>write('/api/theatre/apply',{id:STATE.id,revision:STATE.project.revision},'规划已写入节点，可打开任务节点图核对。'));
});
el('produce').onclick=()=>{
 const p=STATE.project;if(!p||loading()||!p.canRenderNative)return;
 const shot=arr(p.nodes).filter(n=>n.stage==='shot-render').length;
 text(el('confirm-text'),'将按当前版本排队处理 '+shot+' 个原生 ERP 镜头，生成候选，不覆盖原片。');
 el('confirm').showModal();
};
el('confirm').addEventListener('close',()=>{
 const dialog=el('confirm');if(dialog.returnValue!=='yes')return;
 dialog.returnValue='';
 void action(()=>write('/api/produce',{id:STATE.id,revision:STATE.project.revision},'候选制片请求已接受，实际进展见任务状态。'));
});
el('stop').onclick=()=>void action(()=>write('/api/stop',{id:STATE.id},'已请求安全暂停。'));
for(const b of document.querySelectorAll('#tg-steps button'))b.onclick=()=>{const target=document.getElementById(b.dataset.target);if(target&&!target.hidden)scroll(b.dataset.target);};
const id=params.get('project')||params.get('id');if(id&&idPattern.test(id)){STATE.id=id;void action(async()=>{await refresh();poll();});}
else{pill(el('health'),'本机工作站',false);if(id)notification('项目编号无效。可返回工作流首页选择历史项目。',true);paint();}
window.addEventListener('pagehide',()=>{if(STATE.poll)clearInterval(STATE.poll);},{once:true});
})();
