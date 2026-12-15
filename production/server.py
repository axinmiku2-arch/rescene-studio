
"""ReScene Production: local project intake, actual media workers, versioned plan."""
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs,urlencode,quote
import argparse,hashlib,json,math,os,re,shutil,sys,tempfile,threading,time,uuid
from fractions import Fraction

ROOT=Path(__file__).resolve().parent
sys.path.insert(1,str(ROOT.parent/"workbench"))
from project_graph import Store, _guard
from studio_assistant import Assistant
import media_pipeline
import system_doctor
import catalog_bridge
import storyboard_store
import theatre_workflow as theatre
from mediaflow.broker import Broker
from studio_bridge import Bridge, ROUTES, openapi, DESCRIPTOR

WEB=ROOT/"web"
STATIC={"/":"launcher-index.html","/index.html":"index.html","/production.html":"index.html","/app.js":"app.js","/style.css":"style.css","/styles.css":"styles.css",
        "/production.js":"production.js","/production.css":"production.css",
        "/hierarchy.js":"hierarchy.js","/shot_review.js":"shot_review.js","/shot_review.css":"shot_review.css"}
STATIC.update({"/mediaflow.html":"mediaflow.html","/mediaflow.css":"mediaflow.css","/mediaflow.js":"mediaflow.js","/mediaflow-viewers.js":"mediaflow-viewers.js"})
STATIC.update({"/launcher-index.css":"launcher-index.css","/launcher-index.js":"launcher-index.js",
    "/theatre.html":"theatre.html","/theatre.css":"theatre.css","/theatre.js":"theatre.js"})
STATIC.update({"/rs-design.css":"rs-design.css","/rs-shell.js":"rs-shell.js","/favicon.svg":"favicon.svg"})
WIDTHS={960,1920,3840,5760,7680}
LAYOUTS={"unknown","planar","erp-mono","erp-tb"}
GRADE={"yaw":0,"brightness":0,"contrast":1,"saturation":1}
BANDS={"yaw":(-180,180),"brightness":(-.10,.10),"contrast":(.85,1.15),"saturation":(.75,1.25)}
def layout_of(v):
    if v=="flat":v="planar"
    if v not in LAYOUTS:raise ValueError("未知画面布局")
    return v
def pixels(v,layout):
    if isinstance(v,dict):v=v.get("width")
    if type(v) is not int or v not in WIDTHS:raise ValueError("请选择支持的输出宽度")
    return {"width":v,"height":v//2 if layout=="erp-mono" else v}
def grade_of(v):
    if type(v) is not dict or not set(v)<=GRADE.keys():raise ValueError("画面调整参数无效")
    out=GRADE|v
    for k,n in out.items():
        if type(n) not in (int,float) or not math.isfinite(n) or not BANDS[k][0]<=n<=BANDS[k][1] or (k=="yaw" and type(n) is not int):
            raise ValueError("画面调整值超出可用范围")
    return out
def save(path,obj):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False,mode="w",encoding="utf8") as f:
        tmp=Path(f.name);json.dump(obj,f,ensure_ascii=False,allow_nan=False);f.flush()
    try:os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)
def load(path,default=None):
    if not path.is_file():return default
    with path.open(encoding="utf8") as f:return json.load(f)
def clean(s,n=300):
    return " ".join(str(s).split())[:n]

class Application(ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self,port,projects):
        super().__init__(("127.0.0.1",port),Handler)
        self.store=Store(projects);self.projects=projects;self.mutex=threading.RLock()
        self.ai=Assistant();self.tasks={};self.current=None;self.pause=threading.Event()
        self.monitor_cache={};self.monitor_at={}
        self.bridge=None;self.external_reads=threading.BoundedSemaphore(4);self.frame_lock=threading.Lock()
        self.review_lock=threading.Lock()
        self.review_assets={}
        self.mediaflow=Broker(projects.parent/(projects.name+"-media"),lambda: self.current is not None)
    def prefs(self,id):
        cfg=load(self.store.project_dir(id)/"08_Logs"/"production-settings.json",{}) or {}
        if isinstance(cfg.get("models"),list):
            cfg["models"]=[i for i in cfg["models"] if i not in {"qwen3:1.7b","qwen3-1.7b"}]
        return cfg
    def put_prefs(self,id,changes):
        d=self.prefs(id)|changes
        save(self.store.project_dir(id)/"08_Logs"/"production-settings.json",d);return d
    def public(self,id):
        p=self.store.read(id);opts=self.prefs(id);where=self.store.project_dir(id)
        layout=opts.get("layout","unknown")
        p["layout"]=layout
        p["sourceGuide"]={"folder":str(where/"01_Source"),"layout":layout,
                         "instructions":"只放一份原片，不用重命名。已有 ERP 360 母版候选须准确注明 Mono 或上下双目。"}
        try:
            original=self.store.discover_source(id)
            p["sourceInput"]={"name":original.name,"bytes":original.stat().st_size}
        except (OSError,ValueError):
            p["sourceInput"]=None
        p["models"]=opts.get("models",[])
        p["hardwareProfile"]=opts.get("profile")
        p["planEvidence"]=load(where/"03_Storyboard"/"plan.json")
        p["indexSummary"]=load(where/"02_Analysis"/"summary.json")
        frames=(p["indexSummary"] or {}).get("previewFrames",[])
        p["previewFrames"]=[{"frame":f,"href":f"/api/frame?id={id}&frame={f}"} for f in frames if type(f) is int]
        p["task"]=self.tasks.get(id)
        assembly=opts.get("assembly")
        p["assembly"]=assembly if assembly and assembly.get("revision")==p["revision"] else None
        if p["assembly"] and p["assembly"].get("adoptionGeneration",0)!=p.get("adoptionGeneration",0):
            p["assembly"]=None
        if p["assembly"]:
            for n in p["nodes"]:
                if n["stage"]=="assemble":
                    n["status"]=p["assembly"]["status"]
                    n["artifact"]=p["assembly"].get("artifact")
                    if p["assembly"].get("detail"):n["instructions"]+= " "+p["assembly"]["detail"]
        p["canRenderNative"]=layout in {"erp-mono","erp-tb"} and p["source"] is not None
        for n in p["nodes"]:
            if n["stage"]=="shot-render":n["grade"]=opts.get("grades",{}).get(n["id"],dict(GRADE))
        return p
    def background(self,id,kind,fn):
        with self.mutex:
            if self.current is not None:raise ValueError("已有制片任务在运行，先等待或暂停")
            self.store.read(id);self.current=id;self.pause.clear()
            self.tasks[id]={"kind":kind,"status":"running","stage":"starting","message":"任务已启动","startedAt":time.time()}
            def run():
                try:
                    msg=fn()
                    self.tasks[id].update(status="paused" if self.pause.is_set() else "done",stage="complete",message=msg)
                except Exception as exc:
                    self.tasks[id].update(status="failed",stage="error",message=clean(exc,460))
                finally:
                    with self.mutex:self.current=None
            threading.Thread(target=run,daemon=True,name=f"production-{kind}").start()
            return self.tasks[id]
    def check_idle(self):
        if self.current is not None:raise ValueError("任务运行期间不能改变工作图或参数")
    def plan_existing(self,id):
        where=self.store.project_dir(id)
        opts=self.prefs(id);index=load(where/"02_Analysis"/"index.json")
        if not index:raise ValueError("请先启动审片，生成真实帧索引")
        original=self.store.discover_source(id)
        metadata=index["source"];segments=index["segments"]
        # Metadata used in prompts is read from index, never asserted from generated prose.
        graph_segments=[]
        frames=index["frames"];tb=Fraction(metadata["time_base"])
        for v in segments:
            begin=v["start_frame"];stop=v["end_frame"]+1
            while begin<stop:
                end=begin+1
                while end<stop and end-begin<1000 and (frames[end]["end_pts"]-frames[begin]["pts"])*tb<=24:
                    end+=1
                graph_segments.append({"firstFrame":begin+1,"lastFrame":end,"startTick":frames[begin]["pts"],
                     "endTickExclusive":frames[end-1]["end_pts"],"timeBase":metadata["time_base"]})
                begin=end
        if not graph_segments:raise ValueError("没有有效分镜区段")
        self.tasks[id].update(stage="planning",message="读取真实帧索引，生成可编辑节点计划")
        stages={}
        evidence={"provider":None,
                  "vision":"未连接视觉审片；索引来自媒体时间戳及场景统计。",
                  "reason":"内置策划模型已停用。可由外部工具或人工填写提示词和任务。",
                  "overview":"已生成基于真实帧索引的节点骨架，可编辑。",
                  "draftOnly":True,"scriptDraft":None}
        current=self.store.read(id)
        if current["nodes"]:
            prev=current.get("source") or {}
            for field in ("sha256","frame_count","time_base"):
                if prev.get(field)!=metadata.get(field):
                    raise ValueError("现有节点绑定了另一版源素材；请为新素材新建项目，旧节点和成片不会覆盖。")
            return "已有当前源素材的制作节点，保留编辑、版本和采纳状态。"
        self.store.build_graph(id,graph_segments,ai=stages,source=original,source_metadata=metadata)
        save(where/"03_Storyboard"/"plan.json",evidence)
        return "真实帧索引节点骨架已生成，可人工编辑或用外部工具继续。"
    def scan(self,id):
        where=self.store.project_dir(id);source=self.store.discover_source(id); opts=self.prefs(id)
        self.tasks[id].update(stage="indexing",message="FFprobe 读取真实显示帧，FFmpeg 检测场景边界")
        output=where/"02_Analysis"/"index.json"
        indexed=self.store.read(id)
        if indexed.get("nodes"):
            prev=indexed.get("source") or {}
            st=source.stat()
            if prev.get("bytes")!=st.st_size or prev.get("mtimeNs")!=st.st_mtime_ns:
                raise ValueError("源素材与已有节点不同，保留现有项目；请为不同素材新建项目。")
            index=load(output)
            if index and (index.get("source") or {}).get("sha256")==prev.get("sha256"):
                return self.plan_existing(id)
        index=media_pipeline.index_source(source,output,layout=opts.get("layout","unknown"))
        info=index["source"];segs=index["segments"]
        stills=[]
        for f in sorted({segs[i]["start_frame"] for i in range(0,len(segs),max(1,math.ceil(len(segs)/8)))}):
            if self.pause.is_set():break
            target=where/"02_Analysis"/f"frame-{f+1}.jpg"
            # Each project has a single source; on repeat analysis replace the owned
            # still atomically after real decoding, without touching source assets.
            tmp=target.with_name("sample-"+uuid.uuid4().hex+".jpg")
            try:
                media_pipeline.extract_frame(source,tmp,index,f)
                os.replace(tmp,target);stills.append(f+1)
            except (OSError,ValueError,RuntimeError):pass
            finally:tmp.unlink(missing_ok=True)
        save(where/"02_Analysis"/"summary.json",{k:info[k] for k in ("name","width","height","codec","time_base","start_pts","duration_s","frame_count","sha256","layout") if k in info}
             |{"segmentCount":len(segs),"sourceIndex":"02_Analysis/index.json","sceneAnalysis":index.get("scene_analysis"),"previewFrames":stills})
        if self.pause.is_set():return "真实帧索引已保存，待继续生成节点。"
        return self.plan_existing(id)
    def produce(self,id,only=None):
        where=self.store.project_dir(id); opts=self.prefs(id); layout=opts.get("layout","unknown")
        index=load(where/"02_Analysis"/"index.json")
        if layout not in {"erp-mono","erp-tb"} or not index:raise ValueError("未核对可用的 ERP 原生输入，不做假 360")
        source=self.store.discover_source(id); grades=opts.get("grades",{})
        project=self.store.read(id);revision=project["revision"]
        pending=sorted((j for j in project["jobs"] if j["revision"]==revision and j["status"] in {"queued","held"}
                 and (only is None or j["nodeId"] in only)),key=lambda j:(j["shot"]["firstFrame"],j["nodeId"],j["createdAt"]))
        if not pending:raise ValueError("没有等待运行的有效节点")
        done=0;deadline=time.monotonic()+86400
        for j in pending:
            if self.pause.is_set() or time.monotonic()>=deadline:break
            self.tasks[id].update(stage="rendering",nodeId=j["nodeId"],message=f'正在渲染 {j["nodeId"]}，已完成 {done}/{len(pending)}。')
            try:
                self.store.update_job(id,j["id"],"running")
                dest=where/"05_Masters"/f'{j["nodeId"]}-r{revision}-{j["id"][-8:]}.mp4'
                params=grade_of(grades.get(j["nodeId"],{}))
                media_pipeline.derive_360(source,dest,index,start_frame=j["shot"]["firstFrame"]-1,end_frame=j["shot"]["lastFrame"]-1,
                                         layout=layout,resolution=j["resolution"]["width"],**params)
                self.store.update_job(id,j["id"],"done",detail="ERP 候选已验证；未替换原片或正式母版。",artifact=dest)
                done+=1
            except Exception as exc:
                self.store.update_job(id,j["id"],"failed",detail=clean(exc,500))
                raise RuntimeError(f'{j["nodeId"]} 停在首个失败节点：{clean(exc,280)}') from exc
        if done<len(pending):self.pause.set()
        result=f"实际完成 {done}/{len(pending)} 个 360 候选；原片与正式母版未改。"
        if done:result+=" 新结果是分支；由用户选择并入后才能用于合成。"
        return result
    def assemble(self,id):
        from master_assembly import assemble_master
        d=self.store.project_dir(id);p=self.store.read(id);rev=p["revision"]
        if p["approvedRevision"]!=rev:raise ValueError("请先确认当前节点版本")
        nodes=[n for n in p["nodes"] if n["stage"]=="shot-render"]
        if not nodes or not all(n.get("artifact") for n in nodes):
            raise ValueError("还有镜头没有明确并入的版本；不拼接有缺口的母版")
        prev=self.prefs(id).get("assembly",{})
        if prev.get("revision")==rev and prev.get("adoptionGeneration",0)==p.get("adoptionGeneration",0) and prev.get("status")=="done" and (d/prev["artifact"]).is_file():
            return "当前版本已有校验通过的整段母版候选。"
        self.tasks[id].update(stage="assembling",message="逐段核对几何、帧时钟和原片音轨，尝试合成母版候选。")
        index=load(d/"02_Analysis"/"index.json")
        target=d/"05_Masters"/("master-r"+str(rev)+"-"+uuid.uuid4().hex[:8]+".mp4")
        try:
            assemble_master(self.store.discover_source(id),target,index,[d/n["artifact"] for n in nodes])
        except (OSError,ValueError,RuntimeError) as exc:
            reason=clean(exc,420)
            self.put_prefs(id,{"assembly":{"revision":rev,"adoptionGeneration":p.get("adoptionGeneration",0),"status":"blocked","detail":reason}})
            return "各镜头候选已保存；整段母版未合成："+reason
        self.put_prefs(id,{"assembly":{"revision":rev,"adoptionGeneration":p.get("adoptionGeneration",0),"status":"done","artifact":target.relative_to(d).as_posix(),
                         "detail":"整段画面时钟与原片音轨已核对，待视觉和头显终验。"}})
        return "整段母版候选已生成，逐帧时钟和原片音轨已核对。"

    def review_jobs(self,id,node_id):
        if not isinstance(node_id,str) or not re.fullmatch(r"shot-[0-9]{4}-render",node_id):
            raise ValueError("请选择一个渲染节点")
        project=self.store.read(id)
        node=next((n for n in project["nodes"] if n["id"]==node_id and n["stage"]=="shot-render"),None)
        if not node:raise ValueError("未找到渲染节点")
        current=project.get("source")
        base=self.store.project_dir(id)
        found=[]
        for j in reversed(project["jobs"]):
            if j.get("nodeId")!=node_id or j.get("status")!="done" or not j.get("artifact") or not current:continue
            if any(j["source"].get(k)!=current.get(k) for k in ("name","bytes","mtimeNs","sha256")):continue
            if not j["artifact"].startswith("05_Masters/"):continue
            file=_guard(base/j["artifact"])
            if file.parent!=base/"05_Masters" or file.suffix.lower()!=".mp4" or not file.is_file():continue
            shot=j["shot"]
            found.append((j,file,{"jobId":j["id"],"revision":j["revision"],"firstFrame":shot["firstFrame"],
                   "lastFrame":shot["lastFrame"],"width":j["resolution"]["width"],"height":j["resolution"]["height"],
                   "isCurrent":node.get("artifact")==j["artifact"]}))
        return found
    def review_pair(self,id,node_id,job_id,view,start):
        if not isinstance(view,str) or view not in {"front","left","right","rear"}:raise ValueError("不支持的 360 朝向")
        if not isinstance(job_id,str) or not re.fullmatch(r"job-[0-9a-f]{32}",job_id):raise ValueError("请选择真实渲染版本")
        if start is not None and type(start) is not int:raise ValueError("起始帧必须是整数")
        if not self.review_lock.acquire(blocking=False):raise ValueError("另一个对照预览正在生成，请稍候")
        try:
            import node_review
            found=next((entry for entry in self.review_jobs(id,node_id) if entry[0]["id"]==job_id),None)
            if not found:raise ValueError("该镜头版本没有可核对的实际产物")
            _,candidate,desc=found;where=self.store.project_dir(id);original=self.store.discover_source(id)
            index=load(_guard(where/"02_Analysis"/"index.json"))
            if not index:raise ValueError("缺少可用原片索引")
            cache=_guard(where/"07_Cache"/"node-review")
            cache.mkdir(exist_ok=True)
            pair=node_review.build_pair(original,candidate,index,cache,first_frame=desc["firstFrame"],
                              last_frame=desc["lastFrame"],view=view,start_frame=start)
            names={"sourceUrl":pair["sourceFile"],"candidateUrl":pair.get("candidateFile",pair.get("reviewFile"))}
            urls={}
            for label,filename in names.items():
                if not isinstance(filename,str) or not re.fullmatch(r"[A-Za-z0-9_-]{6,144}\.mp4",filename):
                    raise ValueError("对照预览缓存名无效")
                asset=_guard(cache/filename)
                if asset.parent!=cache or not asset.is_file():raise ValueError("对照预览缓存缺失")
                self.review_assets[(id,filename)]=asset
                if len(self.review_assets)>300:self.review_assets.pop(next(iter(self.review_assets)))
                # Local UI streaming endpoint; never accepts filesystem paths.
                urls[label]="/api/review-media?"+urlencode({"id":id,"name":filename})
            public_keys={"startFrame","endFrame","startPts","endPts","timeBase","frameCount","framePts","view",
                         "candidateWidth","candidateHeight","proxyWidth","proxyHeight","duration","scope","yaw"}
            pub={k:v for k,v in pair.items() if k in public_keys}
            pub.setdefault("duration",float((pub["endPts"]-pub["startPts"])*Fraction(pub["timeBase"])))
            pub.setdefault("proxyWidth",960);pub.setdefault("proxyHeight",540)
            pub["scope"]="桌面单眼视口预览（无声）。原片与 360 候选按同一原片帧时钟对照，不代表双目头显验收。"
            return pub|urls|{"jobId":job_id,"isCurrent":desc["isCurrent"],"firstFrame":desc["firstFrame"],"lastFrame":desc["lastFrame"]}
        finally:self.review_lock.release()
    def status(self,id):
        p=self.store.read(id)
        payload={"id":id,"revision":p["revision"],"approvedRevision":p["approvedRevision"],
                 "task":dict(self.tasks[id]) if id in self.tasks else None,"jobs":p["jobs"],
                 "assembly":self.public(id).get("assembly")}
        cursor=hashlib.sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True).encode("utf8")).hexdigest()[:24]
        return payload|{"cursor":cursor}
    def extract_external(self,id,frame):
        if type(frame) is not int or not 1<=frame<=5_000_000:raise ValueError("原片帧号应使用 1 起算的整数")
        if not self.frame_lock.acquire(blocking=False):raise ValueError("已有一次本地抽帧在进行")
        try:
            where=self.store.project_dir(id);original=self.store.discover_source(id)
            idx=load(where/"02_Analysis"/"index.json")
            if not idx or frame>len(idx["frames"]):raise ValueError("先生成索引并检查帧号")
            key=idx["source"]["sha256"][:12]
            out=where/"07_Cache"/f"external-frame-{key}-{frame}.jpg"
            if out.is_symlink():raise ValueError("抽帧缓存目标无效")
            if not out.is_file():
                media_pipeline.extract_frame(original,out,idx,frame-1)
            # Even a re-used thumbnail is tied to the indexed source signature.
            sig=self.store.read(id)["source"]
            st=original.stat()
            if sig is None or (st.st_size,st.st_mtime_ns)!=(sig["bytes"],sig["mtimeNs"]):
                raise ValueError("原片已更改，重新建立索引")
            return {"frame":frame,"pts":idx["frames"][frame-1]["pts"],"timeBase":idx["source"]["time_base"],
                    "localPath":str(out),"scope":"local-only","previewKind":"original-frame"}
        finally:self.frame_lock.release()
    def snapshot_monitor(self,id):
        when=time.monotonic()
        if when-self.monitor_at.get(id,-60)>5:
            self.monitor_cache[id]=system_doctor.monitor(ROOT,self.projects,active=self.tasks.get(id))
            self.monitor_at[id]=when
        return dict(self.monitor_cache.get(id,{}))|{"project":self.public(id) if id else None,"task":self.tasks.get(id)}

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_):pass
    def reply(self,code,obj=None,path=None):
        data=path.read_bytes() if path is not None else json.dumps(obj,ensure_ascii=False,allow_nan=False).encode("utf8")
        typ=({"js":"application/javascript; charset=utf-8","css":"text/css; charset=utf-8","html":"text/html; charset=utf-8",
              "jpg":"image/jpeg","svg":"image/svg+xml"}[path.suffix[1:]] if path is not None else "application/json; charset=utf-8")
        self.send_response(code);self.send_header("Content-Type",typ);self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store");self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self' 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'")
        try:
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
    def allowed(self,post=False):
        host=f"127.0.0.1:{self.server.server_port}"
        return self.headers.get("Host")==host and (not post or self.headers.get("Origin")==f"http://{host}")
    def review_media(self,path,content_type=None,download=False):
        length=path.stat().st_size
        begin=0;end=length-1
        clip=self.headers.get("Range")
        if clip:
            m=re.fullmatch(r"bytes=([0-9]{0,16})-([0-9]{0,16})",clip)
            if not m or not any(m.groups()):
                self.send_response(416);self.send_header("Content-Range",f"bytes */{length}");self.end_headers();return
            if m[1]:
                begin=int(m[1]);end=min(int(m[2]),length-1) if m[2] else length-1
            else:begin=max(0,length-int(m[2]))
            if begin>end:
                self.send_response(416);self.send_header("Content-Range",f"bytes */{length}");self.end_headers();return
        self.send_response(206 if clip else 200)
        self.send_header("Content-Type",content_type or ("image/png" if path.suffix.lower()==".png" else "video/mp4"))
        if download:self.send_header("Content-Disposition","attachment; filename*=UTF-8''"+quote(path.name,safe=""))
        self.send_header("Content-Length",str(end-begin+1))
        self.send_header("Accept-Ranges","bytes");self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        if clip:self.send_header("Content-Range",f"bytes {begin}-{end}/{length}")
        try:
            self.end_headers()
            with path.open("rb") as r:
                r.seek(begin);remaining=end-begin+1
                while remaining:
                    data=r.read(min(65536,remaining))
                    if not data:break
                    self.wfile.write(data);remaining-=len(data)
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
    def api_route(self,post):
        u=urlsplit(self.path)
        if u.path.startswith("/v1/"):
            b=self.server.bridge
            if not self.allowed() or not b or not b.authorize(self.headers.get("Authorization"),post):
                self.reply(401,{"error":"未配对或当前令牌没有此权限"});return None
            if not post and u.path in {"/v1/review-media","/v1/catalog-media","/v1/mediaflow/artifact","/v1/theatre/frame","/v1/theatre/bundle"}:
                return u._replace(path="/api"+u.path[3:])
            special={"/v1/openapi.json","/v1/status"} if not post else set()
            target=ROUTES.get(("POST" if post else "GET",u.path))
            if target:return u._replace(path=target)
            if u.path in special:return u
            self.reply(404,{"error":"未知外部 API"});return None
        if not self.allowed(post):self.reply(403,{"error":"仅本机同源工作台"});return None
        return u
    def do_GET(self):
        u=self.api_route(False)
        if u is None:return
        try:
            if u.path in STATIC:
                f=WEB/STATIC[u.path]
                if not f.is_file():self.reply(404,{"error":"界面资源未就绪"});return
                self.reply(200,path=f);return
            q=parse_qs(u.query,max_num_fields=6);id=q.get("id",[""])[0]
            if u.path=="/v1/openapi.json":
                self.reply(200,openapi());return
            if u.path=="/v1/status":
                delay=max(0,min(10,int(q.get("wait",["0"])[0])))
                cursor=q.get("after",[""])[0]
                if len(cursor)>32:raise ValueError("无效的状态游标")
                if not self.server.external_reads.acquire(blocking=False):
                    self.reply(429,{"error":"状态监听已满，请稍后"});return
                try:
                    until=time.monotonic()+delay
                    data=self.server.status(id)
                    while cursor and data["cursor"]==cursor and time.monotonic()<until:
                        time.sleep(.3);data=self.server.status(id)
                    self.reply(200,data);return
                finally:self.server.external_reads.release()
            if u.path=="/api/index" and self.path.startswith("/v1/"):
                off=max(0,int(q.get("offset",["0"])[0]))
                limit=max(1,min(1000,int(q.get("limit",["500"])[0])))
                d=self.server.store.project_dir(id)
                p=load(d/"02_Analysis"/"index.json")
                if not p:raise ValueError("索引尚未生成")
                frames=p["frames"];result={"source":p["source"],"sceneAnalysis":p.get("scene_analysis"),
                    "frames":frames[off:off+limit],"total":len(frames),"nextOffset":off+limit if off+limit<len(frames) else None,
                    "sourceFrameIndexBase":0}
                if off==0:result["segments"]=p["segments"]
                self.reply(200,result);return
            if u.path=="/api/theatre/review":
                data=theatre.visible(self.server,id)
                if self.path.startswith("/v1/"):
                    proof=data["review"]
                    if proof.get("bundleUrl"):proof["bundleUrl"]=proof["bundleUrl"].replace("/api/","/v1/",1)
                    for f in (proof.get("batch") or {}).get("frames",[]):f["url"]=f["url"].replace("/api/","/v1/",1)
            elif u.path=="/api/theatre/frame":
                path=theatre.frame_file(self.server,id,int(q.get("frame",["0"])[0]))
                self.review_media(path,"image/jpeg");return
            elif u.path=="/api/theatre/bundle":
                w,_=theatre.require_current(self.server,id)
                path=theatre.vision.bundle(w)
                self.review_media(path,"application/zip",True);return
            elif u.path=="/api/mediaflow/capabilities":data=self.server.mediaflow.capabilities()
            elif u.path in {"/api/mediaflow/jobs","/api/mediaflow/job"}:
                external=self.path.startswith("/v1/")
                data=self.server.mediaflow.list() if u.path.endswith("/jobs") else {"job":self.server.mediaflow.get(id,internal=not external)}
                if external:
                    for j in data.get("jobs",[data.get("job")]):
                        for item in j["artifacts"]:item["url"]=item["url"].replace("/api/","/v1/",1)
            elif u.path=="/api/mediaflow/artifact":
                path,typ=self.server.mediaflow.artifact(id,q.get("file",[""])[0])
                self.review_media(path,typ,q.get("download")==["1"]);return
            elif u.path=="/api/catalog":data=catalog_bridge.catalog()
            elif u.path=="/api/catalog-shot":data=catalog_bridge.shot_tasks(q.get("shot",[""])[0])
            elif u.path=="/api/storyboard":
                data=storyboard_store.search(q.get("query",[""])[0],int(q.get("offset",["0"])[0]),int(q.get("limit",["24"])[0]))
            elif u.path=="/api/storyboard-shot":
                data=storyboard_store.shot(q.get("shot",[""])[0].upper())
            elif u.path=="/api/project-storyboard":
                data=catalog_bridge.production_storyboard(self.server.store.read(id),q.get("nodeId",[""])[0])
            elif u.path=="/api/catalog-preview":
                seek=float(q["seek"][0]) if "seek" in q else None
                data=catalog_bridge.preview_for(q.get("shot",[""])[0],q.get("view",["front"])[0],seek,q.get("play")==["1"])
                if self.path.startswith("/v1/"):
                    for k in catalog_bridge.MEDIA:
                        if data.get(k):data[k]=data[k].replace("/api/","/v1/",1)
            elif u.path=="/api/catalog-media":
                self.review_media(catalog_bridge.media_file(q.get("name",[""])[0]));return
            elif u.path=="/api/review-versions":
                data={"versions":[entry[2] for entry in self.server.review_jobs(id,q.get("nodeId",[""])[0])]}
            elif u.path=="/api/review-media":
                path=self.server.review_assets.get((id,q.get("name",[""])[0]))
                if path is None or not _guard(path).is_file():
                    self.reply(404,{"error":"对照预览尚未生成或链接已失效"});return
                self.review_media(path);return
            elif u.path=="/api/projects":data={"projects":self.server.store.list()}
            elif u.path=="/api/project":data={"project":self.server.public(id)}
            elif u.path=="/api/frame":
                f=int(parse_qs(u.query,max_num_fields=5).get("frame",[""])[0])
                project=self.server.public(id)
                if f not in (project["indexSummary"] or {}).get("previewFrames",[]):self.reply(404,{"error":"未登记的抽帧"});return
                path=self.server.store.project_dir(id)/"02_Analysis"/f"frame-{f}.jpg"
                if not path.is_file() or path.is_symlink() or path.stat().st_size>2_000_000:
                    self.reply(404,{"error":"抽帧不可用"});return
                self.reply(200,path=path);return
            elif u.path=="/api/doctor":data=system_doctor.doctor(ROOT,profile=self.server.prefs(id).get("profile") if id else None)
            elif u.path=="/api/monitor":data=self.server.snapshot_monitor(id)
            else:self.reply(404,{"error":"未知操作"});return
            self.reply(200,data)
        except (ValueError,TypeError,KeyError,OSError,RuntimeError,ImportError) as exc:self.reply(400,{"error":clean(exc,350)})
    def do_PUT(self):
        self.close_connection=True
        u=self.api_route(True)
        if u is None:return
        try:
            if u.path!="/api/mediaflow/source":
                self.reply(404,{"error":"Unknown upload route"});return
            if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length",[]))!=1:
                raise ValueError("Upload requires a fixed Content-Length")
            q=parse_qs(u.query,max_num_fields=2)
            if any(len(q.get(k,[]))!=1 for k in ("id","name")):
                raise ValueError("Invalid source identifier")
            self.connection.settimeout(45)
            obj=self.server.mediaflow.upload(q["id"][0],q["name"][0],int(self.headers["Content-Length"]),self.rfile)
            self.reply(200,{"job":obj})
        except (ValueError,TypeError,KeyError,OSError,RuntimeError) as exc:
            self.reply(400,{"error":clean(exc,350)})
    def do_POST(self):
        u=self.api_route(True)
        if u is None:return
        try:
            if self.headers.get_content_type()!="application/json":raise ValueError("应使用 JSON")
            n=int(self.headers.get("Content-Length",0))
            cap=524288 if u.path in {"/api/theatre/import","/api/theatre/storyboard"} else 32768
            if not 0<n<=cap:raise ValueError("请求大小超出范围")
            x=json.loads(self.rfile.read(n))
            if type(x) is not dict:raise ValueError("无效请求")
            a=self.server; p=u.path; id=x.get("id")
            if p.startswith("/api/theatre/"):
                with a.mutex:
                    a.check_idle()
                    if a.mediaflow.busy():raise ValueError("其他媒体任务正在运行")
                    a.store.read(id)
                    applied=None
                    if p.endswith("/model"):
                        theatre.model_config(a,id,x)
                    elif p in {"/api/theatre/prepare","/api/theatre/review"}:
                        if set(x)-{"id","firstFrame","count","whole"}:raise ValueError("未知审片参数")
                        if "whole" in x and type(x["whole"]) is not bool:raise ValueError("审片范围无效")
                        first=x.get("firstFrame",1);count=x.get("count",12)
                        is_local=p.endswith("/review")
                        if x.get("whole"):
                            if not is_local:raise ValueError("整片自动审片需要已配置的本机视觉模型")
                            a.background(id,"whole-visual-review",lambda:theatre.review_all(a,id,count))
                        else:
                            a.background(id,"visual-review" if is_local else "prepare-review",
                                         lambda:theatre.prepare(a,id,first,count,is_local))
                    elif p=="/api/theatre/import":
                        w,_=theatre.require_current(a,id)
                        theatre.vision.accept_external(w,x["review"])
                    elif p=="/api/theatre/storyboard":
                        w,_=theatre.require_current(a,id)
                        theatre.vision.accept_storyboard(w,x["storyboard"])
                    elif p=="/api/theatre/batch":
                        theatre.select_batch(a,id,x.get("batchId"))
                    elif p=="/api/theatre/apply":
                        applied=theatre.apply_story(a,id,x.get("revision"))
                    else:self.reply(404,{"error":"未知审片操作"});return
                self.reply(200,theatre.visible(a,id)|{"applied":applied});return
            if p in {"/api/mediaflow/create","/api/mediaflow/start"}:
                with a.mutex:
                    if p.endswith("/create"):
                        if not set(x)<={"kind","options"}:raise ValueError("Invalid media project request")
                        job=a.mediaflow.create(x.get("kind"),x.get("options",{}),internal=True)
                    else:
                        if not set(x)<={"id","options"}:raise ValueError("Invalid media start request")
                        job=a.mediaflow.start(id,x.get("options"),internal=not self.path.startswith("/v1/"))
                self.reply(200,{"job":job});return
            if p=="/api/review-pair":
                if not {"id","nodeId","jobId"}<=x.keys() or not set(x)<={"id","nodeId","jobId","view","startFrame"}:
                    raise ValueError("对照预览参数无效")
                response=a.review_pair(id,x["nodeId"],x["jobId"],x.get("view","front"),x.get("startFrame"))
                if self.path.startswith("/v1/"):
                    for key in ("sourceUrl","candidateUrl"):response[key]=response[key].replace("/api/","/v1/",1)
                self.reply(200,response);return
            if p=="/api/extract_frame" and self.path.startswith("/v1/"):
                self.reply(200,a.extract_external(id,x.get("frame")));return
            with a.mutex:
                if p=="/api/projects":
                    layout=layout_of(x.get("layout","unknown"))
                    new=a.store.create(x.get("title"),layout=layout,**pixels(x.get("resolution",5760),layout))
                    id=new["id"]; a.put_prefs(id,{"layout":layout,"models":[]})
                elif p=="/api/stop":
                    a.store.read(id)
                    if a.current==id:a.pause.set();a.tasks[id]["message"]="当前安全步骤结束后暂停。"
                else:
                    if p in {"/api/produce","/api/assemble","/api/scan","/api/plan"} and a.mediaflow.busy():
                        raise ValueError("Another media workflow is currently running")
                    a.check_idle();opts=a.prefs(id);layout=opts.get("layout","unknown")
                    if p=="/api/settings":a.store.set_resolution(id,**pixels(x.get("resolution"),layout))
                    elif p=="/api/node":
                        current=a.store.read(id); node=next((r for r in current["nodes"] if r["id"]==x.get("nodeId")),None)
                        if not node:raise ValueError("未找到节点")
                        changes={k:x[k] for k in ("prompt","title","checklist","instructions") if k in x}
                        if "resolution" in x:changes["resolution"]=None if x["resolution"] in (None,"inherit","") else pixels(x["resolution"],layout)
                        g=grade_of(x["grade"]) if "grade" in x and node["stage"]=="shot-render" else None
                        if g is not None and not changes:changes["prompt"]=node.get("prompt","")
                        a.store.edit_node(id,node["id"],changes)
                        if g is not None:a.put_prefs(id,{"grades":opts.get("grades",{})|{node["id"]:g}})
                    elif p=="/api/models":
                        ids=x.get("models")
                        if type(ids) is not list or len(ids)>16 or any(type(i) is not str or len(i)>70 for i in ids):raise ValueError("模型选择无效")
                        profile=x.get("profile",opts.get("profile"))
                        if profile is not None and type(profile) is not dict:raise ValueError("硬件参数应为对象")
                        info=system_doctor.doctor(ROOT,profile=profile)
                        recognized={m["id"] for m in info["models"]}
                        if not set(ids)<=recognized:raise ValueError("未知模型")
                        a.put_prefs(id,{"models":list(dict.fromkeys(ids)),"profile":profile})
                    elif p=="/api/scan":
                        a.store.discover_source(id);a.background(id,"scan",lambda:a.scan(id))
                    elif p=="/api/plan":
                        a.background(id,"plan",lambda:a.plan_existing(id))
                    elif p=="/api/adopt":
                        current=a.store.read(id)
                        if x.get("revision")!=current["revision"]:
                            raise ValueError("镜头计划已更新，请刷新后选择并入")
                        a.store.adopt(id,x.get("nodeId"),x.get("jobId"))
                    elif p=="/api/assemble":
                        current=a.store.read(id)
                        if x.get("revision")!=current["revision"]:raise ValueError("母版只可按当前确认版本合成")
                        a.background(id,"assemble",lambda:a.assemble(id))
                    elif p=="/api/produce":
                        if not a.public(id)["canRenderNative"]:raise ValueError("常规平面原片还不能通过本流程生成真 360；需要明确的 ERP 原生画面")
                        revision=x.get("revision")
                        doc=a.store.read(id);only=x.get("nodeIds")
                        if only is not None and (type(only) is not list or not only or any(type(k) is not str for k in only)
                                or len(set(only))!=len(only)):
                            raise ValueError("无效的节点范围")
                        render={n["id"]:n for n in doc["nodes"] if n["stage"]=="shot-render"}
                        if only is not None and not set(only)<=render.keys():raise ValueError("只能选择项目内的镜头渲染节点")
                        if only is not None:only=sorted(only,key=lambda k:(render[k]["firstFrame"],k))
                        a.store.approve(id,revision)
                        unfinished=[j for j in doc["jobs"] if j["revision"]==revision and j["status"] in {"queued","held","running"}
                                    and (only is None or j["nodeId"] in only)]
                        for j in unfinished:
                            if j["status"]=="running":a.store.update_job(id,j["id"],"held",detail="上次未结束，已由用户确认恢复。")
                        if only is None:
                            if not unfinished:a.store.enqueue(id)
                        else:
                            already={j["nodeId"] for j in unfinished}
                            fresh=[k for k in only if k not in already]
                            if fresh:a.store.enqueue(id,fresh)
                        a.background(id,"produce",lambda:a.produce(id,only))
                    else:self.reply(404,{"error":"未知操作"});return
            self.reply(200,{"project":a.public(id),"task":a.tasks.get(id)})
        except (ValueError,OSError,TypeError,KeyError,RuntimeError) as exc:self.reply(400,{"error":clean(exc,400)})

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--port",type=int,default=0);p.add_argument("--open",action="store_true")
    p.add_argument("--bridge",action="store_true");p.add_argument("--bridge-file",type=Path,default=DESCRIPTOR)
    p.add_argument("--projects",type=Path,default=ROOT/"projects");a=p.parse_args()
    with Application(a.port,a.projects.resolve()) as server:
        url=f"http://127.0.0.1:{server.server_port}/"
        if a.bridge or a.open:
            server.bridge=Bridge(server.server_port,a.bridge_file)
            server.bridge.publish()
        print("RESCENE_PRODUCTION_READY "+url,flush=True)
        if a.open and os.name=="nt":os.startfile(url)
        try:server.serve_forever()
        except KeyboardInterrupt:pass
        finally:
            server.pause.set();server.ai.close()
            if server.bridge:server.bridge.close()
if __name__=="__main__":main()
