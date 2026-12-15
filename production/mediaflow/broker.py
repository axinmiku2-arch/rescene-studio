
"""Persistent local jobs for Studio's non-film workflows."""
import importlib, json, math, os, re, shutil, stat, tempfile, threading, time, uuid
from pathlib import Path
from urllib.parse import urlencode

KINDS = {
    "stereo-photo": ("stereo", "2D 转 3D 照片"),
    "stereo-video": ("stereo", "2D 转 3D 视频"),
    "gaussian": ("gaussian", "高斯泼溅"),
    "panorama-photo": ("panorama", "全景照片"),
}
ID = re.compile(r"m-[a-f0-9]{32}\Z")
IMAGE = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
VIDEO = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
INPUT = {
    "stereo-photo": IMAGE, "stereo-video": VIDEO,
    "gaussian": {".zip", ".ply"}, "panorama-photo": IMAGE | {".zip", ".json"},
}
TYPES = dict.fromkeys((".bin", ".ply", ".rgs", ".zip", ".splat", ".npy"), "application/octet-stream") | {
    ".mp4": "video/mp4", ".webm": "video/webm", ".json": "application/json", ".jsonl": "application/x-ndjson",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".txt": "text/plain; charset=utf-8",
}
REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)
MAX_UPLOAD = 4 * 1024**3
RESERVE = 1024**3
MAX_INPUT_ENTRIES = 60_000

def strict_object(obj):
    if type(obj) is not dict:
        raise ValueError("参数必须是 JSON 对象")
    return obj

def filename(value):
    if (type(value) is not str or not 1 <= len(value) <= 180 or value in {".",".."}
            or value != value.strip() or value.endswith(".")
            or any(ord(c)<32 or c in '<>:"/\\|?*' for c in value)):
        raise ValueError("不接受此文件名")
    if value.split(".")[0].upper() in {"CON","PRN","AUX","NUL", *(f"{p}{n}" for p in ("COM","LPT") for n in "123456789¹²³")}:
        raise ValueError("不接受系统保留名称")
    return value

def safe_stat(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE:
        raise ValueError("不支持符号链接、目录联接或其他重解析点")
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        raise ValueError("仅允许普通文件或目录")
    return info

def atomic(path,obj):
    data = json.dumps(obj, ensure_ascii=False, allow_nan=False)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False,mode="w",encoding="utf-8") as stream:
        tmp = Path(stream.name)
        stream.write(data)
    try:
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)

def read(path):
    if not stat.S_ISREG(safe_stat(path).st_mode):
        raise ValueError("项目状态不是文件")
    if path.stat().st_size > 4*1024**2:
        raise ValueError("项目状态大于 4 MiB")
    return json.loads(path.read_text(encoding="utf-8"))

def adapter(kind):
    if type(kind) is not str or kind not in KINDS:
        raise ValueError("工作流类型无效")
    return importlib.import_module("mediaflow."+KINDS[kind][0])

def options_ok(opts):
    strict_object(opts)
    if len(opts)>24 or any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,50}",k) for k in opts):
        raise ValueError("参数结构无效")
    for val in opts.values():
        if type(val) is str and len(val)<=120:
            continue
        if type(val) is bool or val is None:
            continue
        if type(val) in (int,float) and abs(val)<=10**8 and math.isfinite(val):
            continue
        raise ValueError("参数只能使用已定义的枚举、布尔或有限数值")
    return opts

class Lease:
    """One heavy media job per persistent Studio data folder across app instances."""
    def __init__(self,path):
        self.handle=None
        flags=os.O_RDWR|os.O_CREAT|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)
        if path.exists() or path.is_symlink():
            if not stat.S_ISREG(safe_stat(path).st_mode):raise ValueError("任务锁文件不是普通文件")
        fd=os.open(path,flags,0o600)
        self.handle=os.fdopen(fd,"r+b",buffering=0)
        try:
            if os.name=="nt":
                import msvcrt
                msvcrt.locking(fd,msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as exc:
            self.close()
            raise BlockingIOError("另一个 Studio 窗口有媒体任务运行") from exc

    def close(self):
        if self.handle is not None:
            self.handle.close()
            self.handle=None

class Broker:
    def __init__(self,root,projection_busy):
        self.root=Path(root).absolute()
        self.projection_busy=projection_busy
        self.lock=threading.RLock()
        self.active=None
        self.uploading=set()
        self.caps_cache=(0,None)

    def busy(self):
        if self.active is not None:return True
        lockfile=self.root/"work.lock"
        if not lockfile.is_file():return False
        try:
            safe_stat(self.root)
            lease=Lease(lockfile)
        except BlockingIOError:
            return True
        lease.close()
        return False

    def capabilities(self):
        if time.monotonic()-self.caps_cache[0]<5 and self.caps_cache[1] is not None:
            return self.caps_cache[1]
        result=[]
        for kind,(module,label) in KINDS.items():
            try:
                c=adapter(kind).capabilities(kind)
                result.append({**c,"kind":kind,"label":label})
            except Exception as exc:
                result.append({"kind":kind,"label":label,"ready":False,"detail":f"处理组件不可用：{type(exc).__name__}","options":[]})
        self.caps_cache=(time.monotonic(),{"workflows":result})
        return self.caps_cache[1]

    def directory(self,jobid):
        if type(jobid) is not str or ID.fullmatch(jobid) is None:
            raise ValueError("项目编号无效")
        p=self.root/jobid
        for w in (self.root,p,p/"01_Source",p/"02_Results"):
            if not stat.S_ISDIR(safe_stat(w).st_mode):
                raise ValueError("项目目录无效")
        return p

    def _job(self,jobid):
        p=self.directory(jobid)
        obj=read(p/"job.json")
        if obj.get("id")!=jobid or obj.get("kind") not in KINDS:
            raise ValueError("项目记录无效")
        if obj.get("status") in {"queued","running"} and self.active!=jobid and not self.busy():
            return obj | {"status":"failed","message":"上次处理未完成；请新建任务重试，原始素材保留。"}
        return obj

    def _inputs(self,jobid,obj,check_tree=False):
        p=self.directory(jobid)/"01_Source"
        inputs=[]
        checked=0
        for path in sorted(p.iterdir(),key=lambda x:x.name.casefold()):
            if path.name.lower() in {"desktop.ini","thumbs.db",".ds_store"}:
                continue
            filename(path.name)
            info=safe_stat(path)
            is_dir=stat.S_ISDIR(info.st_mode)
            if (is_dir and obj["kind"] not in {"gaussian","panorama-photo"}) or (not is_dir and path.suffix.lower() not in INPUT[obj["kind"]]):
                if check_tree:
                    raise ValueError("素材目录有不支持的输入格式："+path.name)
                continue
            if not is_dir and not info.st_size:
                raise ValueError("素材为空："+path.name)
            fingerprint=[]
            if check_tree:
                pending=[path]
                while pending:
                    child=pending.pop()
                    st=safe_stat(child);checked+=1
                    if checked>MAX_INPUT_ENTRIES:
                        raise ValueError("素材树超过允许的文件数量")
                    fingerprint.append((str(child.relative_to(p)),st.st_size,st.st_mtime_ns))
                    if stat.S_ISDIR(st.st_mode):
                        pending.extend(child.iterdir())
            inputs.append((path,{"name":path.name,"bytes":None if is_dir else info.st_size,"directory":is_dir},fingerprint))
            if len(inputs)>4000:
                raise ValueError("顶层输入超过 4000 项，请使用素材目录")
        return inputs

    def _view(self,obj,inspect=False,internal=False):
        obj=dict(obj)
        if internal:
            obj["sourceDir"]=str(self.directory(obj["id"])/"01_Source")
        if inspect and obj["status"]=="draft":
            obj["sources"]=[x[1] for x in self._inputs(obj["id"],obj)]
        obj["artifacts"]=[a | {"url":"/api/mediaflow/artifact?"+urlencode({"id":obj["id"],"file":a["file"]})}
                          for a in obj.get("artifacts",[])]
        return obj

    def get(self,jobid,internal=True):
        with self.lock:return self._view(self._job(jobid),inspect=True,internal=internal)

    def list(self):
        with self.lock:
            if not self.root.exists(): return {"jobs":[]}
            safe_stat(self.root)
            dirs=sorted((p for p in self.root.iterdir() if ID.fullmatch(p.name)),key=lambda p:p.stat().st_mtime,reverse=True)
            rows=[]
            for p in dirs[:100]:
                try: rows.append(self._view(self._job(p.name)))
                except (OSError,ValueError):continue
            return {"jobs":rows}

    def create(self,kind,options,internal=True):
        adapter(kind)
        options_ok(options)
        with self.lock:
            self.root.mkdir(parents=True,exist_ok=True)
            safe_stat(self.root)
            jobid="m-"+uuid.uuid4().hex
            p=self.root/jobid
            p.mkdir()
            (p/"01_Source").mkdir()
            (p/"02_Results").mkdir()
            obj={"id":jobid,"kind":kind,"status":"draft","options":options,"progress":0,"message":"等待素材",
                 "sources":[],"artifacts":[],"summary":"","createdAt":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())}
            atomic(p/"job.json",obj)
            return self._view(obj,internal=internal)

    def upload(self,jobid,name,length,stream):
        filename(name)
        with self.lock:
            obj=self._job(jobid)
            p=self.directory(jobid);d=p/"01_Source"/name
            if obj["status"]!="draft" or jobid in self.uploading:
                raise ValueError("此任务已锁定或有上传正在进行")
            if Path(name).suffix.lower() not in INPUT[obj["kind"]]:
                raise ValueError("本工作流不接受此文件格式")
            if type(length) is not int or not 0<length<=MAX_UPLOAD:
                raise ValueError("文件须大于零且不超过 4 GiB；更大文件请直接放入素材目录")
            if d.exists() or d.is_symlink():
                raise ValueError("同名素材已存在，不会覆盖")
            if shutil.disk_usage(p).free < length+RESERVE:
                raise ValueError("当前磁盘剩余空间不足")
            self.uploading.add(jobid)
        try:
            # Never expose a partial upload as an input.
            tmp=None
            with tempfile.NamedTemporaryFile(dir=p,delete=False) as f:
                tmp=Path(f.name)
                remaining=length
                while remaining:
                    b=stream.read(min(2**20,remaining))
                    if not b:
                        raise ValueError("上传没有完整收到")
                    f.write(b);remaining-=len(b)
            with self.lock:
                if d.exists() or d.is_symlink():
                    raise ValueError("同名素材已存在，不会覆盖")
                if os.name=="nt":
                    tmp.rename(d)
                else:
                    os.link(tmp,d)
            return self.get(jobid)
        finally:
            if tmp is not None:tmp.unlink(missing_ok=True)
            with self.lock:self.uploading.discard(jobid)

    def start(self,jobid,options=None,internal=True):
        with self.lock:
            obj=self._job(jobid);p=self.directory(jobid)
            if self.active or self.projection_busy():
                raise ValueError("已有 Studio 重任务运行，等它结束再启动，避免抢占显存")
            if obj["status"]!="draft" or jobid in self.uploading:
                raise ValueError("仅等待中的项目可启动；已结束请新建项目重跑")
            if options is not None:
                obj["options"]=options_ok(options)
            backend=adapter(obj["kind"])
            cap=backend.capabilities(obj["kind"])
            if not cap.get("ready"):
                raise ValueError(cap.get("detail","当前机器处理依赖不足"))
            inputs=self._inputs(jobid,obj,check_tree=True)
            if not inputs:raise ValueError("请先放入源素材")
            if obj["kind"] in {"stereo-photo","stereo-video","gaussian"} and len(inputs)!=1:
                raise ValueError("该工作流每个项目只接收一个素材文件或目录")
            obj.update(status="running",message="正在读取并检查素材",sources=[x[1] for x in inputs])
            lease=Lease(self.root/"work.lock")
            try:
                atomic(p/"job.json",obj)
                self.active=jobid
                threading.Thread(target=self._execute,args=(jobid,obj,backend,inputs,lease),daemon=True).start()
            except BaseException:
                lease.close();self.active=None
                raise
            return self._view(obj,internal=internal)

    def _execute(self,jobid,obj,backend,inputs,lease):
        p=self.directory(jobid)
        last=0
        def report(frac,msg):
            nonlocal last
            now=time.monotonic()
            if now-last<.35:return
            last=now
            with self.lock:
                obj.update(progress=max(obj["progress"],min(.99,max(0,float(frac)))),message=str(msg)[:400])
                atomic(p/"job.json",obj)
        try:
            result=strict_object(backend.run(obj["kind"],[x[0] for x in inputs],p/"02_Results",obj["options"],report))
            check=self._inputs(jobid,obj,check_tree=True)
            if [x[2] for x in inputs]!=[x[2] for x in check]:
                raise ValueError("源素材在处理期间发生变化，结果未发布")
            arts=result.get("artifacts",[])
            if type(arts) is not list or not 1<=len(arts)<=100:
                raise ValueError("处理器没有返回可核验结果")
            published=[]
            for a in arts:
                name=filename(a["file"])
                info=safe_stat(p/"02_Results"/name)
                if not stat.S_ISREG(info.st_mode) or not info.st_size or Path(name).suffix.lower() not in TYPES:
                    raise ValueError("结果缺失或格式不能发布："+name)
                if any(i["file"].casefold()==name.casefold() for i in published):
                    raise ValueError("重复结果名称")
                published.append({"file":name,"role":str(a["role"])[:60],"label":str(a["label"])[:120],"bytes":info.st_size})
            obj.update(status="complete",progress=1,message="处理完成",artifacts=published,
                       summary=str(result.get("summary",""))[:2000],metrics=result.get("metrics",{}))
            # Refuse unbounded or unserializable adapter metadata.
            if len(json.dumps(obj,allow_nan=False))>3*1024**2:
                raise ValueError("任务元数据无效")
        except Exception as exc:
            obj.update(status="failed",message=" ".join(str(exc).split())[:650] or type(exc).__name__,artifacts=[],summary="",metrics={})
        finally:
            with self.lock:
                try:atomic(p/"job.json",obj)
                finally:lease.close();self.active=None

    def artifact(self,jobid,name):
        filename(name)
        with self.lock:
            obj=self._job(jobid)
            if obj["status"]!="complete" or not any(a["file"]==name for a in obj.get("artifacts",[])):
                raise ValueError("结果未登记或未完成")
            p=self.directory(jobid)/"02_Results"/name
            info=safe_stat(p)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("结果文件已失效")
            return p,TYPES[p.suffix.lower()]
