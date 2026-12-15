
"""Theatre setup and model review orchestration over an existing Studio project."""
from pathlib import Path
from urllib.parse import urlencode
import hashlib, json, re, time, uuid

from project_graph import _guard
import theatre_vision as vision

BID=re.compile(r"b-[a-f0-9]{24}\Z")
MODEL=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}\Z")
HOST=re.compile(r"http://127\.0\.0\.1:([0-9]{1,5})/?\Z")
STATIC_PROMPT=(
 "你是无界剧场的审片员。根据上传的真实帧，按帧编号描述可见主体、动作、构图、光色、遮挡和不确定性。"
 "没有提供的帧标为未审，不要猜测对白或画面。原片构图与未来360扩展建议分开。"
 "创建首个审片批次后可复制带具体帧号、时间戳和 JSON 格式的提示词。"
)

def data(path):
    _guard(path)
    if not path.is_file():return None
    if path.stat().st_size>8*1024**2: raise ValueError("审片数据超出上限")
    return json.loads(path.read_text(encoding="utf-8"))

def model_config(service,id,values=None):
    stored=service.prefs(id).get("theatreVision") or {}
    if values is not None:
        if set(values)-{"id","endpoint","model"}:
            raise ValueError("未知模型参数")
        model=values.get("model"); endpoint=values.get("endpoint")
        if model in ("",None):
            stored={}
        else:
            if type(model) is not str or not MODEL.fullmatch(model):
                raise ValueError("请输入已安装的视觉模型 ID")
            if re.search(r"(?i)qwen3.*1[._-]7b",model):
                raise ValueError("已停用 Qwen3 1.7B，请配置实际支持图像的模型")
            if type(endpoint) is not str or not (m:=HOST.fullmatch(endpoint)) or not 1<=int(m[1])<=65535:
                raise ValueError("只接受本机运行的 Ollama 服务：http://127.0.0.1:端口")
            stored={"id":model,"endpoint":endpoint.rstrip("/")}
        service.put_prefs(id,{"theatreVision":stored})
    return {"configured":bool(stored.get("id")),"id":stored.get("id"),"endpoint":stored.get("endpoint"),
            "mode":"local" if stored.get("id") else "external"}

def base(service,id):
    folder=service.store.project_dir(id)
    return folder,_guard(folder/"03_Storyboard"/"visual-review")

def current_source(service,id):
    p=service.public(id)
    ident=p.get("source") or {}
    try:
        source=service.store.discover_source(id)
        info=source.stat()
        if ident.get("bytes")!=info.st_size or ident.get("mtimeNs")!=info.st_mtime_ns:
            return None
    except (ValueError,OSError):
        return None
    return ident.get("sha256")

def batch_dir(service,id,name=None):
    _,r=base(service,id)
    ref=(service.prefs(id).get("theatreBatch") or {}) if name is None else {"folder":name}
    name=ref.get("folder")
    if type(name) is not str or not BID.fullmatch(name):
        raise ValueError("没有已准备的审片批次")
    return _guard(r/name)

def manifest_for(where):
    return data(where/"manifest.json") or {}

def manifest_sha(m):
    v=m.get("sourceSha256") or m.get("source_sha256") or m.get("sha256")
    return v or (m.get("source") or {}).get("sha256")

def review_data(where):
    return data(where/"frame-review.json")

def ids_from(item):
    if not isinstance(item,dict):return None
    return item.get("frame",item.get("frameId",item.get("frame_id")))

def frame_entries(where,m):
    for f in m.get("frames",[]):
        ident=ids_from(f); filename=f.get("filename",f.get("file",f.get("path"))) if isinstance(f,dict) else None
        if type(ident) is not int or ident<1:continue
        if type(filename) is not str:continue
        basename=Path(filename).name
        if not re.fullmatch(r"F[0-9]{1,9}\.jpe?g",basename,flags=re.I):continue
        file=_guard(where/"frames"/basename)
        if file.is_file():yield ident,f,file

def coverage(root,sha):
    out=set()
    if not root.is_dir():return out
    for child in root.iterdir():
        if not BID.fullmatch(child.name) or not child.is_dir():continue
        m=manifest_for(child)
        if manifest_sha(m)!=sha:continue
        proof=review_data(child)
        if not isinstance(proof,dict):continue
        observed={ids_from(x) for x in proof.get("observations",[]) if isinstance(x,dict)}
        out.update(i for i,_,_ in frame_entries(child,m) if i in observed)
    return out

def visible(service,id):
    folder,r=base(service,id)
    status={"prompt":STATIC_PROMPT,"counts":{"indexed":0,"reviewed":0},"status":"unindexed"}
    summary=data(folder/"02_Analysis"/"summary.json") or {}
    indexed=summary.get("frame_count",0)
    sha=current_source(service,id) if indexed else None
    model=model_config(service,id)
    if not sha:
        if indexed: status["status"]="source_changed"
        return {"model":model,"review":status,"task":service.tasks.get(id)}
    status.update(status="indexed",counts={"indexed":indexed,"reviewed":0})
    covered=coverage(r,sha)
    status["counts"]["reviewed"]=min(len(covered),indexed)
    status["batches"]=[]
    recent=sorted((p for p in r.iterdir() if BID.fullmatch(p.name)),key=lambda x:x.stat().st_mtime_ns,reverse=True) if r.is_dir() else []
    for child in recent[:120]:
        row=manifest_for(child)
        if manifest_sha(row)!=sha:continue
        stage="storyboard" if _guard(child/"storyboard.json").is_file() else "reviewed" if review_data(child) else "prepared"
        status["batches"].append({"batchId":row["batchId"],"start":row["start"],"count":row["count"],"status":stage})
    try: w=batch_dir(service,id)
    except ValueError:return {"model":model,"review":status,"task":service.tasks.get(id)}
    m=manifest_for(w)
    if not m or manifest_sha(m)!=sha:
        return {"model":model,"review":status,"task":service.tasks.get(id)}
    bundle=m.get("prompt") or ((w/"prompt.txt").read_text(encoding="utf-8") if _guard(w/"prompt.txt").is_file() else STATIC_PROMPT)
    frames=[{k:v for k,v in f.items() if k not in {"file","filename","path"}} |
            {"frame":ident,"url":"/api/theatre/frame?"+urlencode({"id":id,"frame":ident})} for ident,f,_ in frame_entries(w,m)]
    revision=service.store.read(id)["revision"]
    evidence=vision.status(w)
    story=evidence.get("storyboard")
    visual=evidence.get("frameReview")
    status.update(status="reviewed" if visual else "prepared",prompt=bundle,revision=revision,
                  batch={"batchId":m.get("batchId"),"sourceSha256":sha,"start":m.get("start"),"count":len(frames),"total":indexed,"prompt":bundle,"frames":frames},
                  notes=visual,storyboard=story,
                  storyboardPrompt=evidence.get("storyboardPrompt"),
                  bundleUrl="/api/theatre/bundle?"+urlencode({"id":id}))
    return {"model":model,"review":status,"task":service.tasks.get(id)}

def prepare(service,id,first,count,local=False):
    folder,r=base(service,id)
    if not current_source(service,id):
        raise ValueError("先将原片放入标准目录并分解索引，或重新索引源素材。")
    if not (type(first) is int and first>=1 and type(count) is int and 1<=count<=48):
        raise ValueError("按源帧号从 1 开始，每批 1–48 帧。")
    model=model_config(service,id)
    if local and not model["configured"]:raise ValueError("请先配置支持图片的本地模型，或使用外部审片包。")
    r.mkdir(exist_ok=True)
    source=service.store.discover_source(id)
    idx=folder/"02_Analysis"/"index.json"
    previous=service.prefs(id).get("theatreBatch") or {}
    w=None
    if local and previous.get("first")==first and previous.get("count")==count:
        attempt=batch_dir(service,id)
        if manifest_sha(manifest_for(attempt))==current_source(service,id):
            w=attempt
    if w is None:
        w=_guard(r/("b-"+uuid.uuid4().hex[:24]))
        service.tasks[id].update(stage="extracting",message=f"正在提取源片 F{first} 起的真实画面")
        vision.prepare(source,idx,w,first,count)
        service.put_prefs(id,{"theatreBatch":{"folder":w.name,"first":first,"count":count}})
    if not local:return "已准备真实审片帧、索引和外部模型提示词"
    if service.pause.is_set():return "已完成提取并在模型运行前暂停"
    def progress(done,total):
        if service.pause.is_set():raise RuntimeError("审片已暂停；保留已有批次证据")
        service.tasks[id].update(stage="visual",message=f"本机模型正在审看：{done}/{total}",progress=100*done/max(1,total))
    if not review_data(w):vision.run_local(w,model["id"],model["endpoint"],progress=progress,cancelled=service.pause.is_set)
    if not service.pause.is_set() and not _guard(w/"storyboard.json").is_file():
        service.tasks[id].update(stage="storyboard",message="正在用已核对的画面生成分镜和剧本草稿")
        vision.run_local_storyboard(w,model["id"],model["endpoint"])
    return "当前真实帧批次已审片；请预览结果并确认是否写入制作节点"

def review_all(service,id,count):
    folder,r=base(service,id)
    identity=current_source(service,id)
    model=model_config(service,id)
    indexed=int((data(folder/"02_Analysis"/"summary.json") or {}).get("frame_count",0))
    if not identity or indexed<1:
        raise ValueError("请先分析真实原片并建立帧索引")
    if not model["configured"]:raise ValueError("请先配置本机视觉模型")
    if type(count) is not int or not 1<=count<=48:raise ValueError("每批可审 1–48 帧")
    done=coverage(r,identity)
    deadline=time.monotonic()+86400
    f=1
    while f<=indexed and not service.pause.is_set() and time.monotonic()<deadline:
        if current_source(service,id)!=identity:raise ValueError("源素材发生变化，停止审片")
        while f in done:f+=1
        if f>indexed:break
        last=f
        while last<indexed and last+1 not in done and last-f+1<count:last+=1
        service.tasks[id].update(stage="visual",message=f"正在审片 F{f}–F{last}；累计 {len(done)}/{indexed}")
        prepare(service,id,f,last-f+1,True)
        w=batch_dir(service,id)
        recorded=review_data(w) or {}
        done.update(i for i in (ids_from(x) for x in recorded.get("observations",[])) if type(i) is int and f<=i<=last)
        if f not in done and not service.pause.is_set():raise RuntimeError("批次未持久化真实审片结果，已停止")
        f=last+1
    return f"已审 {len(done)}/{indexed} 帧；{'整片视觉批次已齐，可核对分镜草稿' if len(done)==indexed else '保留有效批次，未审的帧不标完成'}"

def select_batch(service,id,batch_id):
    if type(batch_id) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{8,120}",batch_id):
        raise ValueError("批次编号无效")
    _,root=base(service,id)
    identity=current_source(service,id)
    if identity and root.is_dir():
        for w in root.iterdir():
            if not BID.fullmatch(w.name):continue
            row=manifest_for(w)
            if row.get("batchId")==batch_id and manifest_sha(row)==identity:
                service.put_prefs(id,{"theatreBatch":{"folder":w.name,"first":row["start"],"count":row["count"]}})
                return
    raise ValueError("没有找到和当前原片匹配的审片批次")

def require_current(service,id):
    w=batch_dir(service,id)
    m=manifest_for(w)
    if not m or not current_source(service,id) or manifest_sha(m)!=current_source(service,id):
        raise ValueError("审片批次已过期，请按现有源片重新准备")
    return w,m

def frame_file(service,id,number):
    w,m=require_current(service,id)
    for ident,_,p in frame_entries(w,m):
        if ident==number and 0<p.stat().st_size<=4*1024**2:return p
    raise ValueError("该画面不在当前审片批次")

def apply_story(service,id,revision):
    w,m=require_current(service,id)
    story=vision.status(w).get("storyboard")
    if not story:raise ValueError("请先生成或导入分镜及剧本草稿")
    project=service.store.read(id)
    nodes=[n for n in project["nodes"] if n["stage"]=="shot-plan"]
    shots=story.get("shots") or story.get("storyboard") or []
    if not isinstance(shots,list) or not shots:raise ValueError("没有可应用的分镜数据")
    keyed={}
    ranges=[]
    for shot in shots:
        if not isinstance(shot,dict):continue
        refs=shot.get("frames") or shot.get("evidenceFrames") or shot.get("evidence_frames") or []
        frames=[(ids_from(x) if isinstance(x,dict) else x) for x in refs]
        first=shot.get("startFrame",min([f for f in frames if type(f) is int],default=0))
        last=shot.get("endFrame",max([f for f in frames if type(f) is int],default=0))
        if type(first) is not int or type(last) is not int or first<1 or last<first:continue
        ranges.append((first,last))
        for n in nodes:
            if n["firstFrame"]>last or n["lastFrame"]<first:continue
            keyed.setdefault(n["id"],[]).append(shot)
    if not keyed:raise ValueError("分镜未引用现有制作节点的帧号")
    edits={}
    for n in nodes:
        candidates=keyed.get(n["id"])
        if not candidates:continue
        def txt(record,*fields):
            return next((record[k] for k in fields if isinstance(record.get(k),str) and record[k].strip()),"")
        detail=[txt(x,"description","summary","visual","title") for x in candidates]
        prompts=[txt(x,"prompt","productionPrompt","production_prompt") for x in candidates]
        checks=[i.strip()[:360] for x in candidates for i in (x.get("tasks") or []) if isinstance(i,str) and i.strip()]
        item={}
        if any(detail):item["instructions"]=f"审片批次 {m.get('batchId')}；只覆盖有证据的帧。\n"+"\n".join(x for x in detail if x)[:1900]
        if any(prompts):item["prompt"]="\n\n".join(x for x in prompts if x)[:3900]
        if checks:item["checklist"]=list(dict.fromkeys(checks))[:24]
        if item:edits[n["id"]]=item
    if not edits:raise ValueError("分镜里没有可写入节点的指引、提示词或清单")
    service.store.apply_review_notes(id,revision,edits)
    return len(edits)
