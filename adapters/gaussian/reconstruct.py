"""ReScene spatial reconstruction bridge; no network accesses or acquisition."""
import argparse, json, logging, os, re, shutil, stat, subprocess, sys, zipfile
from pathlib import Path, PurePosixPath

BASE = Path(__file__).resolve().parent
Q = Path(os.environ.get("RESCENE_QUEST_TOOLCHAIN",str(BASE.parents[1]/"engines")))
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
WORKER_MODULES = (
    "roomlab_worker.py", "pipeline.py", "colmap_acceleration.py", "live_progress.py",
    "quest_pose_fast.py", "quest_sensors.py", "quest_environment_depth.py",
    "quest_depth_supervision.py", "reconstruction_quality.py", "bad_runtime.py",
)
MAX_FILES = 50_000
MAX_BYTES = 120 * (1024**3)
MAX_ONE = 12 * (1024**3)
RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[0-9¹²³]+|LPT[0-9¹²³]+)(?:\.|$)", re.I)

def jsonwrite(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

def paths(a):
    staged = Path(os.getenv("RESCENE_GAUSSIAN_ENGINE", BASE.parents[1]/"local-engines"/"gaussian")).resolve()
    staged_ok = (staged/"engine-manifest.json").is_file()
    candidates = []  # External engines are only discovered in explicitly configured paths.
    local = next((p for p in candidates if (p/"pc_processing_service"/"roomlab_worker.py").is_file()), None)
    service = a.service or os.getenv("RESCENE_ROOMLAB_SERVICE")
    if service:
        service = Path(service).resolve()
    elif staged_ok and (staged/"roomlab"/"roomlab_worker.py").is_file():
        service = staged/"roomlab"
    elif (BASE/"roomlab"/"roomlab_worker.py").is_file():
        service = BASE/"roomlab"
    elif local:
        service = local/"pc_processing_service"
    brush = a.brush or os.getenv("RESCENE_BRUSH")
    if brush:
        brush = Path(brush).resolve()
    elif staged_ok and (staged/"brush"/"brush_app.exe").is_file():
        brush = staged/"brush"/"brush_app.exe"
    elif (BASE/"brush"/"brush_app.exe").is_file():
        brush = BASE/"brush"/"brush_app.exe"
    elif local:
        brush = local/"brush"/"brush_app.exe"
    return service, brush

def probe(service, brush):
    imports = {}
    for module in ("pycolmap", "PIL", "numpy"):
        try:
            pkg = __import__(module)
            imports[module] = {"ok": True, "version": getattr(pkg, "__version__", "unknown")}
        except Exception as exc:
            imports[module] = {"ok": False, "error": str(exc)}
    files = {f: (service/f).is_file() if service else False for f in WORKER_MODULES}
    optional = {}
    if brush and brush.is_file() and service and files["pipeline.py"]:
        sys.path.insert(0, str(service))
        try:
            from pipeline import density_capabilities, filter_capabilities, erank_available, depth_supervision_available
            optional = {
                "erank": bool(erank_available(str(brush))),
                "depth_supervision": bool(depth_supervision_available(str(brush))),
                "density": density_capabilities(str(brush)),
                "filter": filter_capabilities(str(brush)),
            }
            from colmap_acceleration import cuda_cli
            optional["colmap_cuda_detected"] = bool(cuda_cli())
        except Exception as exc:
            optional["probeError"] = str(exc)
        finally:
            sys.path.pop(0)
    return {
        "brushPath": str(brush) if brush else None, "brushFile": bool(brush and brush.is_file()),
        "roomlabPath": str(service) if service else None, "workerFiles": files, "python": sys.executable,
        "pythonDeps": imports, "optionalHashGates": optional,
        "captureProcessReady": bool(brush and brush.is_file() and all(files.values()) and all(v["ok"] for v in imports.values())),
        "probeRanTraining": False,
    }

def safe_parts(s):
    if not s or any(c in s for c in "\\:\x00*?\"<>|") or s.startswith("/") or "//" in s:
        raise ValueError(f"Unsafe archive path: {s!r}")
    raw = s.rstrip("/").split("/")
    if any(not seg or seg in (".","..") or seg != seg.rstrip(". ") or RESERVED.match(seg) or
           any(ord(c)<32 for c in seg) for seg in raw):
        raise ValueError(f"Unsafe archive path: {s!r}")
    return tuple(raw)

def archive_index(z):
    files, parents, entries = set(), set(), {}
    for entry in z.infolist():
        key = tuple(p.casefold() for p in safe_parts(entry.orig_filename))
        if (entry.orig_filename!=entry.filename or key in entries or
            stat.S_ISLNK(entry.external_attr >> 16) or
            entry.flag_bits&1 or entry.file_size>MAX_ONE or
            entry.compress_type not in {zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED}):
            raise ValueError(f"Unsafe or duplicate ZIP member: {entry.filename!r}")
        entries[key] = entry
        if not entry.is_dir():
            files.add(key)
        parents.update(key[:i] for i in range(1,len(key)))
    if files&parents:
        raise ValueError("Archive contains overlapping file and directory paths")
    nbytes = sum(e.file_size for e in entries.values())
    if len(entries)>MAX_FILES or nbytes>MAX_BYTES:
        raise ValueError("Archive exceeds supported limits (50k members / 120 GiB extracted)")
    return entries, nbytes

def capture_prefix(entries):
    options = {key[:-2] for key,e in entries.items() if len(key) in {2,3} and key[-2]=="images" and
               Path(e.filename).suffix.lower() in IMAGE_EXTS and not e.is_dir()}
    if len(options)!=1:
        raise ValueError("Expected one RoomLab-style capture root containing images/*.jpg or png")
    return next(iter(options))

def no_reparse(path):
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Symlink/reparse point not accepted: {path}")
    return st

def checked_tree(path):
    no_reparse(path)
    files = []
    size = 0
    for directory, dirs, names in os.walk(path, followlinks=False):
        for folder in dirs:
            no_reparse(Path(directory)/folder)
        for name in names:
            file = Path(directory)/name
            st = no_reparse(file)
            if not stat.S_ISREG(st.st_mode) or st.st_size>MAX_ONE:
                raise ValueError(f"Unsupported file: {file}")
            files.append(file)
            size += st.st_size
            if len(files)>MAX_FILES or size>MAX_BYTES:
                raise ValueError("Capture exceeds supported staging limits")
    return files, size

def image_count(paths):
    return sum(p.suffix.lower() in IMAGE_EXTS for p in paths)

def source_info(src):
    if src.is_file() and src.suffix.lower()==".ply":
        return {"kind": "ply", **ply_info(src)}
    if src.is_file() and src.suffix.lower()==".zip":
        with zipfile.ZipFile(src) as z:
            entries, nbytes = archive_index(z)
            prefix = capture_prefix(entries)
            imgs = sum(len(k)==len(prefix)+2 and k[:len(prefix)]==prefix and k[-2]=="images" and
                       Path(e.filename).suffix.lower() in IMAGE_EXTS for k,e in entries.items() if not e.is_dir())
            if imgs<8:
                raise ValueError("RoomLab capture ZIP requires at least eight overlapping source images")
            return {"kind":"capture_zip","images":imgs,"extractedBytes":nbytes}
    if src.is_dir():
        files,size=checked_tree(src)
        if (src/"images").is_dir():
            imgs = image_count(p for p in files if p.parent==src/"images")
        else:
            imgs=0
        if imgs<3:
            raise ValueError("Expected RoomLab capture or undistorted COLMAP dataset with at least three files in images/")
        for sparse in (src/"sparse",src/"sparse"/"0"):
            for ext in (".bin",".txt"):
                if all((sparse/(f+ext)).is_file() for f in ("cameras","images","points3D")):
                    return {"kind":"colmap","images":imgs,"bytes":size,"sparse":str(sparse.relative_to(src))}
        if imgs<8:
            raise ValueError("RoomLab raw capture requires at least eight overlapping source images")
        return {"kind":"capture_dir","images":imgs,"bytes":size}
    raise ValueError("Expected a capture ZIP, RoomLab directory, COLMAP directory, or Gaussian PLY")

def stage(src, info, out, name):
    size=info.get("extractedBytes",info.get("bytes",0))
    if shutil.disk_usage(out).free < size*2+2*1024**3:
        raise ValueError("Not enough disk space for staging and working data")
    dest=out/name
    dest.mkdir()
    if info["kind"]=="capture_zip":
        with zipfile.ZipFile(src) as z:
            entries,_=archive_index(z)
            prefix=capture_prefix(entries)
            for key,e in entries.items():
                if e.is_dir() or key[:len(prefix)]!=prefix:
                    continue
                parts=safe_parts(e.filename)[len(prefix):]
                if len(parts)>1 and parts[0].casefold()=="images":
                    parts=("images",*parts[1:])
                f=dest.joinpath(*parts)
                f.parent.mkdir(parents=True,exist_ok=True)
                with z.open(e) as inp,f.open("xb") as dst:
                    shutil.copyfileobj(inp,dst,1024**2)
    else:
        files,_=checked_tree(src)
        for file in files:
            f=dest/file.relative_to(src)
            f.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(file,f)
    return dest

def ply_info(p):
    count=None; fmt=None; pos=None; props={}
    with p.open("rb") as f:
        if f.readline(32).rstrip()!=b"ply":
            raise ValueError("File is not PLY")
        for _ in range(2048):
            line=f.readline(4096)
            if not line or len(line)>=4096:
                raise ValueError("Invalid PLY header")
            parts=line.decode("ascii").split()
            if not parts:
                continue
            if parts[0]=="format":
                fmt=parts[1]
            elif parts[0]=="element":
                pos=parts[1]
                if pos=="vertex": count=int(parts[2])
            elif parts[0]=="property" and pos=="vertex":
                props[parts[-1]]=parts[1]
            elif parts[0]=="end_header":
                if not count or count<1 or count>20_000_000 or fmt not in ("binary_little_endian","ascii"):
                    raise ValueError("Unsupported/empty PLY")
                if not {"x","y","z","scale_0","scale_1","scale_2","opacity","rot_0","rot_1","rot_2","rot_3","f_dc_0","f_dc_1","f_dc_2"}.issubset(props):
                    raise ValueError("PLY is not a supported Brush Gaussian export")
                num_bytes=p.stat().st_size
                sizes={"float":4,"float32":4,"double":8,"float64":8,"uchar":1,"uint8":1,
                       "char":1,"int8":1,"short":2,"ushort":2,"int":4,"uint":4}
                if fmt=="binary_little_endian" and (any(t not in sizes for t in props.values()) or
                        num_bytes-f.tell()<sum(sizes[t] for t in props.values())*count):
                    raise ValueError("Truncated or unsupported binary vertex data")
                if not f.read(1):
                    raise ValueError("Empty PLY payload")
                return {"vertices":count,"format":fmt,"bytes":num_bytes}
        raise ValueError("PLY header exceeds limit")

def context(log, args, cwd=None):
    print("RECONSTRUCTION_PROCESS_START",flush=True)
    with log.open("xb") as stream:
        return subprocess.run(args,cwd=cwd,stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT).returncode

def run(a, out, info, env, service, brush):
    if info["kind"]=="ply":
        if a.mode!="preview":
            raise ValueError("Use preview for an existing model; it does not retrain")
        result=out/"model.ply"
        shutil.copy2(a.input,result)
        return result,{"previewSemantics":"existing_model_not_retrained"}
    if not env["brushFile"]:
        raise RuntimeError("Verified local Brush binary missing; configure RESCENE_BRUSH")
    quality={
        "fast": {"steps":800,"resolution":720,"splats":150000},
        "balanced": {"steps":2500,"resolution":960,"splats":300000},
        "detail": {"steps":9800,"resolution":2560,"splats":420000},
    }[a.profile].copy()
    if a.mode=="preview":
        quality={"steps":20,"resolution":320,"splats":80000}
    for key in quality:
        value=getattr(a,key)
        if value is not None:
            quality[key]=value
    if a.mode=="preview" and (quality["steps"]>100 or quality["resolution"]>640 or quality["splats"]>100000):
        raise ValueError("Preview cap: 100 steps, 640 px, 100000 splats")
    if info["kind"]=="colmap":
        if a.optimized:
            raise ValueError("Optimized modes require the RoomLab capture path; direct COLMAP import uses the baseline trainer")
        dataset=stage(a.input,info,out,"dataset")
        result=out/"model.ply"
        cmd=[str(brush),str(dataset),"--max-resolution",str(quality["resolution"]),"--total-steps",str(quality["steps"]),
             "--max-splats",str(quality["splats"]),"--sh-degree","2","--export-every",str(quality["steps"]),
             "--export-path",str(out),"--export-name",result.name]
        if context(out/"worker.log",cmd)!=0 or not result.is_file():
            raise RuntimeError("Brush did not finish; see worker.log")
        return result,{"training":quality,"cameraSolve":"reused_COLMAP"}
    if a.mode=="preview":
        raise ValueError("Quick training preview requires a solved COLMAP dataset. Use inspect on raw captures or process to solve first.")
    if not env["captureProcessReady"]:
        raise RuntimeError("RoomLab production runtime incomplete; see probe output")
    stage(a.input,info,out,"scan")
    cfg=dict(brush_bin=str(brush),profile="quick" if a.profile=="fast" else a.profile,
             cpu_threads=a.threads,use_cuda=not a.cpu_sfm,
             brush_max_resolution=quality["resolution"],brush_total_steps=quality["steps"],brush_max_splats=quality["splats"],
             spz_tool_bin="") # PLY is the directly checked format; no implied headset SPZ support.
    if a.optimized:
        capabilities=env["optionalHashGates"]
        if not (capabilities.get("erank") and capabilities.get("depth_supervision")):
            raise RuntimeError("Verified optimized trainer/depth capability missing")
        cfg.update(erank=True,depth_supervision=True,absgs=True,spectral_gs=True)
    jsonwrite(out/"worker-config.json",cfg)
    code=context(out/"worker.log",[sys.executable,"-B",str(service/"roomlab_worker.py"),str(out)],cwd=out)
    status=out/"worker-status.json"
    if not status.is_file():
        raise RuntimeError(f"RoomLab worker exited {code} without a status snapshot; see worker.log")
    data=json.loads(status.read_text(encoding="utf-8-sig"))
    if code!=0 or data.get("status")!="done":
        raise RuntimeError(f"RoomLab failed: {data.get('error') or code}; see worker.log and qa.json")
    path=Path(data["output_path"]).resolve()
    if not path.is_relative_to(out) or path.suffix.lower()!=".ply":
        raise RuntimeError("RoomLab did not return a supported job-local .ply")
    return path,{"training":quality,"cameraSolve":"RoomLab","optimizedRequested":a.optimized}

def num(lo,hi):
    def validate(v):
        x=int(v)
        if not lo<=x<=hi:
            raise argparse.ArgumentTypeError(f"expected {lo}..{hi}")
        return x
    return validate

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--mode",choices=("probe","inspect","preview","process"),default="inspect")
    p.add_argument("--input",type=Path)
    p.add_argument("--output-dir",type=Path)
    p.add_argument("--profile",choices=("fast","balanced","detail"),default="balanced")
    p.add_argument("--steps",type=num(1,15000))
    p.add_argument("--resolution",type=num(128,2560))
    p.add_argument("--splats",type=num(1000,1500000))
    p.add_argument("--threads",type=num(1,32),default=8)
    p.add_argument("--cpu-sfm",action="store_true")
    p.add_argument("--optimized",action="store_true")
    p.add_argument("--service",type=Path)
    p.add_argument("--brush",type=Path)
    a=p.parse_args()
    service,brush=paths(a)
    if a.mode=="probe":
        print(json.dumps(probe(service,brush),ensure_ascii=True,default=str))
        return 0
    if a.input is None:
        p.error("--input is required")
    no_reparse(a.input)
    a.input=a.input.resolve(strict=True)
    out=a.output_dir.resolve() if a.output_dir else None
    if out is not None:
        if out==a.input or out.is_relative_to(a.input) or out.joinpath("result.json").exists():
            p.error("output must be a new/empty job directory outside input")
        out.mkdir(parents=True,exist_ok=True)
        if any(out.iterdir()):
            p.error("output directory is not empty")
    elif a.mode!="inspect":
        p.error("--output-dir is required")
    receipt={"workflow":"reconstruction","mode":a.mode,"status":"failed"}
    try:
        info=source_info(a.input)
        receipt["inputInfo"]=info
        if a.mode=="inspect":
            receipt["status"]="inspected"
        else:
            result,meta=run(a,out,info,probe(service,brush),service,brush)
            receipt.update(status="completed",output=str(result),outputInfo=ply_info(result),**meta)
    except Exception as exc:
        receipt.update(status="failed",error=str(exc))
    if out:
        jsonwrite(out/"result.json",receipt)
    print(json.dumps(receipt,ensure_ascii=True))
    return 1 if receipt["status"]=="failed" else 0

if __name__=="__main__":
    sys.exit(main())
