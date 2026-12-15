"""Local, read-only host and disk diagnostics for ReScene Production.
No model is installed, loaded, downloaded, or given footage by this module.
"""
from __future__ import annotations

import csv
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from functools import lru_cache

try:
    import psutil as _psutil
except (ImportError, OSError):
    _psutil = None

_MIB = 1024**2
_GIB = 1024**3
_IS_WIN = os.name == "nt"
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)
_LOCK = threading.Lock()
_GPU_CACHE = (0.0, None, None)
_CPU_CACHE: dict[object, tuple] = {}
_STORAGE_CACHE: dict[tuple[str,str], dict] = {}
_SCANS: set[tuple[str,str]] = set()
_CATEGORIES = (
    ("base", "基础组件"), ("models", "模型权重"),
    ("runtime", "依赖环境"), ("projects", "项目文件与产物"),
    ("cache", "预览与缓存"),
)
_ENCODE_FOUND = re.compile(r"(?m)^\s*V\S{5}\s+libx265\s")
_MANIFEST_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_MODELS = (
    ("qwen3:4b", "Qwen3 4B", "planning", 12, 4, False),
    ("qwen3:8b", "Qwen3 8B", "planning", 16, 8, False),
    ("qwen2.5vl:3b", "Qwen2.5-VL 3B", "vision", 16, 6, False),
    ("qwen2.5vl:7b", "Qwen2.5-VL 7B", "vision", 24, 10, False),
    ("llava:7b", "LLaVA 7B", "vision", 16, 8, False),
)

def _safe_stat(path: Path):
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE:
            return None
        return info
    except (OSError, ValueError):
        return None

def _safe_file(path: Path):
    i = _safe_stat(path)
    return i is not None and stat.S_ISREG(i.st_mode)

def _safe_dir(path: Path):
    i = _safe_stat(path)
    return i is not None and stat.S_ISDIR(i.st_mode)

def _bin(names) -> Path | None:
    for raw in names:
        if not raw:
            continue
        path = Path(raw)
        if path.is_absolute() and _safe_file(path):
            return path
    return None

def tool_paths(root: Path | str) -> dict:
    root = Path(root).absolute()
    exe, local = ".exe" if _IS_WIN else "", Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
    classic = Path(os.environ.get("RESCENE_FFMPEG_DIR",str(Path(__file__).resolve().parents[1]/"tools"/"ffmpeg"/"bin")))
    paths = {}
    for name in ("ffmpeg", "ffprobe"):
        paths[name] = _bin([root/"tools"/"ffmpeg"/"bin"/(name+exe),
                            root.parent/"tools"/"ffmpeg"/"bin"/(name+exe),
                            classic/(name+exe), shutil.which(name)])
    paths["ollama"] = _bin([root/"tools"/"ollama"/("ollama"+exe), local/"Programs"/"Ollama"/("ollama"+exe), shutil.which("ollama")])
    paths["nvidia-smi"] = _bin([Path(os.environ.get("SystemRoot", "C:/Windows"))/"System32"/"nvidia-smi.exe",
                                Path(os.environ.get("ProgramFiles", "C:/Program Files"))/"NVIDIA Corporation"/"NVSMI"/"nvidia-smi.exe",
                                shutil.which("nvidia-smi")])
    return paths

def _text_run(argv: list[str], timeout: float = 3.0):
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=timeout, text=True, encoding="utf-8", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return p.stdout[:180000] if p.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None

@lru_cache(maxsize=12)
def _check_ff(path: str, ctime: int, check_encoder: bool):
    out = _text_run([path,"-version"])
    if not out:
        return None, False
    desc = out.splitlines()[0][:180]
    if check_encoder:
        caps = _text_run([path,"-hide_banner","-encoders"])
        return desc, bool(caps and _ENCODE_FOUND.search(caps))
    return desc, None

def _numeric(v, *, low=0, high=10**14):
    try:
        if isinstance(v,bool):
            return None
        x = float(v)
        return x if math.isfinite(x) and low <= x <= high else None
    except (TypeError, ValueError, OverflowError):
        return None

def _byte_mib(v):
    n = _numeric(v, high=10**6)
    return round(n*_MIB) if n is not None else None

def _nvidia(binary, include_process=False):
    global _GPU_CACHE
    if not binary:
        return [], None
    now = time.monotonic()
    with _LOCK:
        t, g, p = _GPU_CACHE
        if t and now - t < 2.0 and (not include_process or p is not None):
            return g, p
    out = _text_run([str(binary),"--query-gpu=index,name,memory.total,memory.used,utilization.gpu",
                     "--format=csv,noheader,nounits"])
    g = []
    for row in csv.reader((out or "").splitlines(),skipinitialspace=True):
        if len(row) != 5:
            continue
        index,name,total,used,util = row
        if not index.isdecimal():
            continue
        g.append({"index":int(index),"name":name.strip()[:120],"vramBytes":_byte_mib(total),
                  "vramUsedBytes":_byte_mib(used),"utilPercent":_numeric(util,high=100)})
    p = None
    if include_process and g:
        values = _text_run([str(binary),"--query-compute-apps=pid,used_gpu_memory","--format=csv,noheader,nounits"])
        if values is not None:
            p = {}
            for row in csv.reader(values.splitlines(),skipinitialspace=True):
                if len(row) != 2 or not row[0].isdecimal():
                    continue
                n= _byte_mib(row[1])
                k= int(row[0])
                prior=p.get(k,0)
                p[k]=None if prior is None or n is None else prior+n
    with _LOCK:
        _GPU_CACHE = (now,g,p)
    return g, p

def _win_host():
    """Host counters with no extra Python library; returns (total, available, cpu ticks)."""
    if not _IS_WIN:
        return None,None,None
    import ctypes as c
    from ctypes import wintypes as w
    class Mem(c.Structure):
        _fields_ = [("Length",w.DWORD),("Load",w.DWORD)] + [(n,c.c_ulonglong)
            for n in ("Total","Avail","Page","AvailPage","Virtual","AvailVirtual","Extended")]
    m=Mem(); m.Length=c.sizeof(m)
    kernel=c.WinDLL("kernel32",use_last_error=True)
    good=kernel.GlobalMemoryStatusEx(c.byref(m))
    a,b,d=w.FILETIME(),w.FILETIME(),w.FILETIME()
    ft=lambda x:(x.dwHighDateTime<<32)|x.dwLowDateTime
    counters=(ft(a),ft(b)+ft(d)) if kernel.GetSystemTimes(c.byref(a),c.byref(b),c.byref(d)) else None
    return int(m.Total) if good else None,int(m.Avail) if good else None,counters

def _host():
    if _psutil:
        try:
            vm=_psutil.virtual_memory()
            ticks=_psutil.cpu_times()
            idle=ticks.idle+getattr(ticks,"iowait",0.0)
            total=sum(ticks)-getattr(ticks,"guest",0.0)-getattr(ticks,"guest_nice",0.0)
            return int(vm.total),int(vm.available),(idle,total)
        except (OSError,_psutil.Error):
            pass
    return _win_host()

def _window_processes():
    """Scoped process tree accountant if portable runtime does not include psutil."""
    if not _IS_WIN:
        return [],False
    import ctypes as c
    from ctypes import wintypes as w
    p=c.WinDLL("kernel32",use_last_error=True)
    ps=c.WinDLL("psapi",use_last_error=True)
    class Entry(c.Structure):
        _fields_=[("dwSize",w.DWORD),("cntUsage",w.DWORD),("th32ProcessID",w.DWORD),
                 ("heap",c.c_size_t),("module",w.DWORD),("threads",w.DWORD),
                 ("parent",w.DWORD),("priority",w.LONG),("flags",w.DWORD),
                 ("exe",w.WCHAR*260)]
    class Mem(c.Structure):
        _fields_=[("cb",w.DWORD),("faults",w.DWORD)]+[(n,c.c_size_t) for n in (
            "peak","working","quota_peak_paged","quota_paged","quota_peak_non","quota_non","page","peak_page")]
    p.CreateToolhelp32Snapshot.argtypes=[w.DWORD,w.DWORD]
    p.CreateToolhelp32Snapshot.restype=w.HANDLE
    p.CloseHandle.argtypes=[w.HANDLE]
    p.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD]
    p.OpenProcess.restype=w.HANDLE
    p.GetProcessTimes.argtypes=[w.HANDLE]+[c.POINTER(w.FILETIME)]*4
    p.GetProcessTimes.restype=w.BOOL
    ps.GetProcessMemoryInfo.argtypes=[w.HANDLE,c.POINTER(Mem),w.DWORD]
    ps.GetProcessMemoryInfo.restype=w.BOOL
    lst={};h=p.CreateToolhelp32Snapshot(2,0)
    if not h or h==c.c_void_p(-1).value:
        return [],False
    try:
        x=Entry();x.dwSize=c.sizeof(x)
        p.Process32FirstW.argtypes=[w.HANDLE,c.POINTER(Entry)]
        p.Process32NextW.argtypes=[w.HANDLE,c.POINTER(Entry)]
        ok=p.Process32FirstW(h,c.byref(x))
        while ok:
            lst.setdefault(int(x.parent),[]).append(int(x.th32ProcessID))
            ok=p.Process32NextW(h,c.byref(x))
    finally:
        p.CloseHandle(h)
    ids={os.getpid()};visit=[os.getpid()];rows=[];complete=True
    for parent in visit:
        for child in lst.get(parent,[]):
            if child!=0 and child not in ids:
                ids.add(child);visit.append(child)
    ft=lambda x:(x.dwHighDateTime<<32)|x.dwLowDateTime
    for pid in visit:
        proc=p.OpenProcess(0x0400|0x0010,False,pid)
        if not proc:
            complete=False
            continue
        try:
            creation,end,k,u=(w.FILETIME() for _ in range(4))
            good=p.GetProcessTimes(proc,c.byref(creation),c.byref(end),c.byref(k),c.byref(u))
            info=Mem();info.cb=c.sizeof(info)
            if good and ps.GetProcessMemoryInfo(proc,c.byref(info),c.sizeof(info)):
                rows.append((pid,ft(creation), (ft(k)+ft(u))/1e7, int(info.working)))
            else:
                complete=False
        finally:
            p.CloseHandle(proc)
    return rows,complete

def _processes():
    if _psutil:
        try:
            me=_psutil.Process()
            processes=[me,*me.children(recursive=True)]
            rows=[];complete=True
            for item in processes:
                try:
                    with item.oneshot():
                        ct=item.cpu_times();created=item.create_time();rss=item.memory_info().rss
                    rows.append((item.pid,created,ct.user+ct.system,rss))
                except (OSError,_psutil.Error):
                    complete=False
            return rows,complete
        except (OSError,_psutil.Error):
            pass
    return _window_processes()

def _change(key, now, sample, reducer):
    global _CPU_CACHE
    if sample is None:
        return None
    with _LOCK:
        old = _CPU_CACHE.get(key)
        if old is None or now-old[0]>.2:
            actual = None if old is None else reducer(old[0],old[1],now,sample)
            _CPU_CACHE[key]=(now,sample,actual)
            return actual
        return old[2]

def _host_percent(_t, before, _n, after):
    idle=after[0]-before[0]
    total=after[1]-before[1]
    return round(min(100,max(0,(total-idle)/total*100)),2) if total>0 else None

def _tree_percent(t, before, n, after):
    if not before or not after or n<=t:
        return None
    dt=sum(max(0,v-before.get(k,v)) for k,v in after.items())
    return round(min(100,max(0,dt/((n-t)*(os.cpu_count() or 1))*100)),2)

def _hardware(gpus, ram):
    return {"cpuLogical":os.cpu_count(),"ramBytes":ram,
            "platform":platform.system(),"architecture":platform.machine(),
            "gpus":[{k:g[k] for k in ("index","name","vramBytes")} for g in gpus],
            "gpuStatus":"nvidia-smi" if gpus else "unavailable"}

def _manual_profile(profile):
    if profile is None:
        return None
    if type(profile) is not dict or set(profile)-{"ramGiB","vramGiB","cpuLogical","gpuVendor"}:
        raise ValueError("硬件配置仅支持 ramGiB、vramGiB、cpuLogical、gpuVendor")
    out={}
    for k, hi in (("ramGiB",16384),("vramGiB",4096),("cpuLogical",2048)):
        if k in profile:
            value=profile[k]
            amount = _numeric(value,low=1 if k=="cpuLogical" else 0,high=hi) if type(value) in (int,float) else None
            if amount is None or (k=="cpuLogical" and not amount.is_integer()):
                raise ValueError("硬件配置数字超范围")
            out[k]=int(amount) if k=="cpuLogical" else amount
    if "gpuVendor" in profile:
        v=profile["gpuVendor"]
        if not isinstance(v,str) or v.lower() not in {"nvidia","amd","intel","cpu","unknown"}:
            raise ValueError("显卡分类不支持")
        out["gpuVendor"]=v.lower()
    return out

def _model_roots(root):
    std=Path.home()/".ollama"/"models"
    return [root/"models",root.parent/"qa"/"ai-live"/"models",std]

def _manifest_ok(base: Path, model: str):
    name,tag=model.split(":",1)
    nodes=[base,base/"manifests",base/"manifests"/"registry.ollama.ai",
           base/"manifests"/"registry.ollama.ai"/"library",
           base/"manifests"/"registry.ollama.ai"/"library"/name]
    if not all(_safe_dir(x) for x in nodes):
        return False
    p=nodes[-1]/tag
    i=_safe_stat(p)
    if not i or not stat.S_ISREG(i.st_mode) or i.st_size>32768 or not _safe_dir(base/"blobs"):
        return False
    try:
        manifest=json.loads(p.read_bytes())
        cfg=manifest.get("config",{})
        layers=manifest.get("layers",[])
        if not cfg or not layers or len(layers)>32:
            return False
        for entry in [cfg,*layers]:
            dig=entry.get("digest",""); size=entry.get("size")
            if not isinstance(dig,str) or not _MANIFEST_DIGEST.fullmatch(dig) or type(size) is not int or size<1:
                return False
            f=_safe_stat(base/"blobs"/dig.replace(":","-",1))
            if f is None or not stat.S_ISREG(f.st_mode) or f.st_size!=size:
                return False
        return True
    except (OSError,ValueError,AttributeError,TypeError):
        return False

def doctor(root, profile=None):
    """Checks even when no model runner is started; supports user-supplied hardware estimates."""
    root=Path(root).absolute()
    meta=tool_paths(root)
    ram,_,_=_host()
    gpus,_=_nvidia(meta["nvidia-smi"])
    hardware=_hardware(gpus,ram)
    manual=_manual_profile(profile)
    measured={"ramGiB":round(ram/_GIB,1) if ram is not None else None,
              "vramGiB":round(max(x["vramBytes"] for x in gpus if x["vramBytes"] is not None)/_GIB,1)
                        if any(x["vramBytes"] is not None for x in gpus) else None,
              "cpuLogical":hardware["cpuLogical"],"gpuVendor":"nvidia" if gpus else "unknown"}
    effective={**measured,**(manual or {})}
    ver=sys.version_info
    tools=[{"id":"python","label":"Python","status":"ready" if ver>=(3,11) else "unsupported",
            "detail":platform.python_version()}]
    enc=False
    prereq={}
    for name,label in (("ffmpeg","FFmpeg"),("ffprobe","FFprobe")):
        p=meta[name]
        desc,cap=_check_ff(str(p),p.stat().st_ctime_ns,name=="ffmpeg") if p else (None,False)
        prereq[name]=bool(desc)
        if name=="ffmpeg":
            enc=bool(cap)
        tools.append({"id":name,"label":label,"status":"ready" if desc else ("failed" if p else "missing"),
                      "detail":desc or ("发现文件但启动验证失败" if p else "未在内置工具目录或 PATH 找到")})
    tools.append({"id":"libx265","label":"HEVC/libx265 母版编码器","status":"ready" if enc else "missing",
                  "detail":"已核对 FFmpeg 编码器表" if enc else "当前 FFmpeg 未报告 libx265 编码器"})
    tools.append({"id":"ollama","label":"Ollama 本地模型环境","status":"installed" if meta["ollama"] else "missing",
                  "detail":"已找到可执行文件；未启动或下载模型" if meta["ollama"] else "尚未找到可执行文件"})
    tools.append({"id":"vision-adapter","label":"视觉模型审片适配器","status":"not_wired",
                  "detail":"先生成真实帧索引；未接入独立视觉模型消费逐帧画面"})
    model_places=_model_roots(root)
    models=[]; rec={}
    for model,label,role,rmin,vmin,linked in _MODELS:
        local_root=next((p for p in model_places if _manifest_ok(p,model)),None)
        compatible=(effective["ramGiB"] is not None and effective["ramGiB"]>=rmin and
                    (vmin==0 or (effective["vramGiB"] is not None and effective["vramGiB"]>=vmin)))
        cached_in_workbench=local_root is not None and local_root == root.parent/"qa"/"ai-live"/"models"
        operational=bool(cached_in_workbench and linked and meta["ollama"])
        status="available" if operational else "cached_not_wired" if local_root else "not_installed"
        detail=("本地规划入口已接通；推理须开启项目任务" if operational else
                "发现完整缓存，但当前制片入口未绑定该模型" if local_root else "未发现完整本地模型；不会自动下载")
        models.append({"id":model,"label":label,"role":role,"status":status,"detail":detail,
                        "installed":bool(local_root),"compatible":compatible,"selectable":operational,
                        "minRamGiB":rmin,"minVramGiB":vmin})
    for role in ("planning","vision"):
        fitted=[v["id"] for v in models if v["role"]==role and v["compatible"]]
        runnable=[v["id"] for v in models if v["role"]==role and v["selectable"] and v["compatible"]]
        rec[role]={"recommended":runnable[0] if runnable else None,"usable":runnable,"alternatives":fitted}
    return {"hardware":hardware,"profile":manual,"effectiveProfile":effective,
            "tools":tools,"models":models,"recommendations":rec,
            "modelCombination":{"planning":rec["planning"]["recommended"],"vision":rec["vision"]["recommended"],
                                "visionInstallCandidates":rec["vision"]["alternatives"],
                                "loadPolicy":"按任务角色先后加载，不承诺同时驻留；模型权重和适配器都必须先通过预检"},
            "ready":ver>=(3,11) and all(prereq.values()),"nativeEncoderReady":enc,
            "planningAvailable":any(x["selectable"] and x["role"]=="planning" for x in models),
            "visionAvailable":False,"notes":[
        "硬件用于推荐，不改变检测读数；门槛是保守预算而非准确性能或采购承诺。",
        "可安装选项不等于已装或可执行。模型不会根据配置自动下载。",
        "AMD/Intel 或设备不支持当前查询时，GPU 数值标为不可用，不填零。"]}

def _posix_key(p):
    return os.path.normcase(os.path.normpath(os.fspath(p)))

def _dedup_scope(p, candidates):
    p=_posix_key(p)
    return any(p==old or p.startswith(old+os.sep) for old in candidates)

def _storage_scan(root: Path, projects_root: Path, paths: dict):
    start=time.monotonic()
    studio=root.parent if root.name.casefold()=="production" else root
    models=_model_roots(root)
    python=Path(sys.base_prefix).absolute()
    envroots=[python]
    # A discovered shared tool path is attributed as its binary, not its unrelated PATH directory.
    only_files=[p for k,p in paths.items() if p and k in {"ffmpeg","ffprobe","ollama"}]
    model_mapped=[_posix_key(p) for p in models]
    env_mapped=[_posix_key(p) for p in envroots]
    studio_workbench_cache = _posix_key(studio/"workbench"/"cache")
    explicit_cache = {_posix_key(root/"cache"),studio_workbench_cache}
    extra_files={_posix_key(p) for p in only_files}
    project_key=_posix_key(projects_root)
    data={k:{"id":k,"label":name,"bytes":0,"fileCount":0,"incomplete":False} for k,name in _CATEGORIES}
    errors=False; abbreviated=False
    issues={"unreadable":0,"reparseSkipped":0}
    seen_mounts=[]
    uniq=set()
    cutoff=start+10.0
    total_count=0
    def member(key, scopes):
        return any(key==old or key.startswith(old+os.sep) for old in scopes)
    def cat(p,key):
        if member(key,model_mapped):return "models"
        if key in extra_files or member(key,env_mapped) or any(n in {".venv","site-packages","venv"} for n in p.parts):return "runtime"
        in_project=member(key,[project_key])
        if member(key,explicit_cache) or in_project and "07_Cache" in p.parts:return "cache"
        return "projects" if in_project else "base"
    requested=[projects_root,studio,*models,*envroots,*only_files]
    for top in requested:
        ktop=_posix_key(top)
        if member(ktop,seen_mounts):
            continue
        try:
            info=top.lstat()
        except FileNotFoundError:
            # A new installation can legitimately have no projects yet.
            continue
        except (OSError,ValueError):
            data[cat(top,ktop)]["incomplete"]=True
            errors=True
            issues["unreadable"]+=1
            continue
        if any(_safe_stat(part) is None for part in top.parents):
            data[cat(top,ktop)]["incomplete"]=True
            issues["unreadable"]+=1
            continue
        queues=[(top,info)]
        while queues:
            if time.monotonic()>cutoff or total_count>180000:
                abbreviated=True
                break
            queued,firstinfo=queues.pop()
            item=queued if firstinfo is not None else Path(queued.path)
            key=_posix_key(item)
            if member(key,seen_mounts):
                continue
            try:
                # On Windows, enumeration normally includes metadata, avoiding
                # one system call per file without following any links.
                info=firstinfo if firstinfo is not None else queued.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or getattr(info,"st_file_attributes",0)&_REPARSE:
                    issues["reparseSkipped"]+=1
                    continue
                if stat.S_ISDIR(info.st_mode):
                    with os.scandir(item) as entries:
                        queues.extend((x,None) for x in entries)
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                if info.st_nlink>1 and info.st_ino:
                    identity=(info.st_dev,info.st_ino)
                    if identity in uniq:
                        continue
                    uniq.add(identity)
                ident=cat(item,key)
                data[ident]["bytes"]+=info.st_size
                data[ident]["fileCount"]+=1
                total_count+=1
            except (OSError,ValueError):
                errors=True
                issues["unreadable"]+=1
                data[cat(item,key)]["incomplete"]=True
        seen_mounts.append(ktop)
    if abbreviated:
        for v in data.values():
            v["incomplete"]=True
    return {"categories":list(data.values()),"totalMeasuredBytes":sum(x["bytes"] for x in data.values()),
            "incomplete":errors or abbreviated or any(x["incomplete"] for x in data.values()),
            "basis":"logical file bytes (not volume allocated/physical bytes)","scanIssues":issues,
            "scannedAt":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),"scanSeconds":round(time.monotonic()-start,2)}

def _read_storage(root, pr, paths):
    key=(_posix_key(root),_posix_key(pr))
    def worker():
        try:
            collected=_storage_scan(root,pr,paths)
            with _LOCK:
                _STORAGE_CACHE[key]={"checked":time.monotonic(),"record":collected}
                if len(_STORAGE_CACHE)>8:
                    first=next(iter(_STORAGE_CACHE))
                    if first!=key: _STORAGE_CACHE.pop(first,None)
        finally:
            with _LOCK:
                _SCANS.discard(key)
    with _LOCK:
        old=_STORAGE_CACHE.get(key)
        scanning=key in _SCANS
        should_run=not scanning and (not old or time.monotonic()-old["checked"]>25)
        if should_run:_SCANS.add(key)
    if should_run:
        threading.Thread(target=worker,daemon=True,name="studio-storage-scan").start()
    try:
        volume=shutil.disk_usage(pr if _safe_dir(pr) else root if _safe_dir(root) else root.parent)
        vol={"totalBytes":volume.total,"freeBytes":volume.free}
    except (OSError,ValueError):
        vol={"totalBytes":None,"freeBytes":None}
    record=old["record"] if old else {"categories":[{"id":k,"label":v,"bytes":None,"fileCount":None,"incomplete":True}
           for k,v in _CATEGORIES],"incomplete":True,"totalMeasuredBytes":None,"basis":"logical file bytes","scannedAt":None}
    return {**record,"workVolume":vol,"scanning":scanning or should_run}

def monitor(root, projects_root, active=None):
    root=Path(root).absolute(); pr=Path(projects_root).absolute(); paths=tool_paths(root)
    total,avail,ct=_host()
    proc,all_observed=_processes()
    gpus,gpu_map=_nvidia(paths["nvidia-smi"],include_process=True)
    now=time.monotonic()
    pct=_change(("host",os.getpid()),now,ct,_host_percent)
    cpu=_change(("studio",os.getpid()),now,{(i,k):v for i,k,v,_ in proc} if proc else None,_tree_percent)
    pids={row[0] for row in proc}
    proc_gpus=[v for k,v in (gpu_map or {}).items() if k in pids]
    usage={"cpuPercent":pct,"ramUsedBytes":total-avail if total is not None and avail is not None else None,
           "ramTotalBytes":total,"gpus":gpus,"studioCpuPercent":cpu,
           "studioRamBytes":sum(x[3] for x in proc) if proc else None,
           "studioPid":os.getpid(),"childPids":sorted(pids-{os.getpid()}),
           "studioGpuBytes":sum(proc_gpus) if proc_gpus and all(x is not None for x in proc_gpus) else None,
           "studioProcessPartial":not all_observed}
    return {"hardware":_hardware(gpus,total),"usage":usage,"storage":_read_storage(root,pr,paths),
            "active":active,"notes":["首轮 CPU 采样为等待第二次读数。",
                "Studio 占用含当前服务进程和可读取的派生进程；不包含整个系统或独立运行的软件。",
                "显卡驱动若不给出进程显存，Studio 显存显示不可用；整卡数值仍可单独显示。",
                "磁盘按明确定义的目录、逻辑文件大小统计；重叠目录不重复计算，不跟随重解析点，也不会自动删除。"]}
