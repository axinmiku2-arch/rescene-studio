"""Production Gaussian workflow. Engines are local; browser proxy is never the export."""
from __future__ import annotations

import functools
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import time

STUDIO = Path(__file__).resolve().parents[2]
ADAPTER = STUDIO / "adapters" / "gaussian" / "reconstruct.py"
VENV = Path(os.environ.get("RESCENE_ALGORITHM_PYTHON",__import__("sys").executable))
BRUSH = STUDIO / "local-engines" / "gaussian" / "brush" / "brush_app.exe"
FUSION = STUDIO/"adapters"/"fusion"
sys.path.insert(0,str(FUSION))
from detect import is_native_quest
FUSION_PY = Path(os.environ.get("RESCENE_ALGORITHM_PYTHON",__import__("sys").executable))
FLOOR_MIB = 5120
MAX_PREVIEW = 36000
HARD_MAX_POINTS = 20_000_000
FIELDS = ("x", "y", "z", "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2",
          "rot_3", "f_dc_0", "f_dc_1", "f_dc_2", "opacity")
TYPES = {"char": "b", "int8": "b", "uchar": "B", "uint8": "B", "short": "h",
         "int16": "h", "ushort": "H", "uint16": "H", "int": "i", "int32": "i",
         "uint": "I", "uint32": "I", "float": "f", "float32": "f", "double": "d", "float64": "d"}

def _env():
    return {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}

def _python():
    override = os.environ.get("RESCENE_GAUSSIAN_PYTHON")
    return str(Path(override)) if override else str(VENV if VENV.is_file() else Path(sys.executable))

def _plain(path):
    s = path.lstat()
    if stat.S_ISLNK(s.st_mode) or getattr(s, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise ValueError("Dataset symlinks/junctions are not accepted.")
    return path.resolve(strict=True)

def _args(*args):
    return [_python(), "-X", "utf8", "-B", str(ADAPTER), *map(str, args)]

def _call(cmd, timeout):
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=_env(), timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

@functools.lru_cache(maxsize=4)
def _probe(_time_bucket):
    if not ADAPTER.is_file():
        return {}
    try:
        p = _call(_args("--mode", "probe"), 12)
        return json.loads(p.stdout.splitlines()[-1]) if p.returncode == 0 else {}
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return {}

def _gpu():
    if os.name != "nt":
        return False, "Brush training is configured for this Windows workstation."
    try:
        p = _call(["nvidia-smi", "--query-gpu=memory.free,utilization.gpu",
                   "--format=csv,noheader,nounits"], 5)
        rows = [list(map(int, line.split(","))) for line in p.stdout.strip().splitlines()]
        if p.returncode == 0 and len(rows) == 1:
            free, used = rows[0]
            if free >= FLOOR_MIB and used < 85:
                return True, f"GPU has {free} MiB free ({used}% utilization)."
            return False, f"GPU busy: {free} MiB free; training requires {FLOOR_MIB} MiB free."
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return False, "Could not verify NVIDIA GPU headroom; training not started."

def capabilities(kind):
    if kind != "gaussian":
        return {"ready": False, "detail": "Unknown workflow."}
    data = _probe(int(time.monotonic() // 90))
    raw = bool(data.get("captureProcessReady"))
    brush = bool(data.get("brushFile"))
    detail = "\u53ef\u5bfc\u5165\u5df2\u6709\u7684\u9ad8\u65af PLY\uff0c\u4ea4\u4e92\u9884\u89c8\u5e76\u539f\u6837\u5bfc\u51fa\u3002" + (
        "\u672c\u673a\u5df2\u63a5\u5165 COLMAP\uff0fRoomLab \u548c Brush\u3002\u91cd\u5efa\u524d\u68c0\u67e5\u663e\u5b58\u3002" if raw else
        "\u672c\u673a\u672a\u914d\u7f6e RoomLab \u539f\u59cb\u91c7\u96c6\u5904\u7406\u73af\u5883\u3002")
    optimized = bool(data.get("optionalHashGates", {}).get("depth_supervision"))
    options = [{"key":"mode", "label":"\u5904\u7406\u65b9\u5f0f", "type":"select", "default":"auto", "choices":[
        {"value":"auto","label":"\u81ea\u52a8\uff1a\u5bfc\u5165\u6a21\u578b\u6216\u91cd\u5efa\u91c7\u96c6"},
        {"value":"preview","label":"\u5feb\u901f\u9884\u89c8\uff08\u5df2\u89e3\u7b97\u573a\u666f\u6216\u5df2\u6709\u6a21\u578b\uff09"},
        {"value":"process","label":"\u91cd\u5efa\u5e76\u5bfc\u51fa\uff08\u9700\u6e90\u56fe\u50cf\uff09"}]}]
    if FUSION_PY.is_file():
        detail += " Quest 双目原始包支持测量位姿、左右一致深度、稀疏锚点和 3DGS；预览模式仅几何初始化。"
    if brush or FUSION_PY.is_file():
        options.append({"key":"profile", "label":"\u91cd\u5efa\u7cbe\u5ea6", "type":"select", "default":"balanced", "choices":[
            {"value":"fast","label":"\u5feb\u901f"}, {"value":"balanced","label":"\u5747\u8861"}, {"value":"detail","label":"\u9ad8\u7cbe\u5ea6"}]})
    if optimized:
        options.append({"key":"optimized","label":"\u542f\u7528\u6df1\u5ea6\u4e0e\u5bc6\u5ea6\u4f18\u5316", "type":"bool","default":False,
                        "detail":"\u4ec5 RoomLab \u539f\u59cb\u91c7\u96c6\uff1b\u9700\u53ef\u7528\u7684\u6df1\u5ea6\u4e0e\u4f18\u5316\u5f15\u64ce\u3002"})
    if raw:
        options.append({"key":"cpuSfm","label":"\u7528 CPU \u89e3\u7b97\u76f8\u673a\u4f4d\u59ff", "type":"bool","default":False,
                        "detail":"\u4ec5\u66f4\u6539 COLMAP \u89e3\u7b97\uff1bBrush \u8bad\u7ec3\u4ecd\u4f7f\u7528 GPU\u3002"})
    return {"ready": True, "detail": detail, "options": options,
            "ply": True, "solvedTraining": brush, "captureTraining": raw, "optimized": optimized}

def _header(stream):
    if stream.readline(8).rstrip(b"\r\n") != b"ply":
        raise ValueError("Not a PLY file.")
    fmt = count = current = None
    props = []
    elems = []
    for _ in range(2000):
        line = stream.readline(4096)
        if not line or not line.endswith(b"\n"):
            raise ValueError("Truncated or oversized PLY header.")
        words = line.decode("ascii", errors="strict").split()
        if not words:
            continue
        if words[:1] == ["format"] and len(words) == 3:
            if fmt or words[2] != "1.0":
                raise ValueError("Unsupported PLY version.")
            fmt = words[1]
        elif words[:1] == ["element"] and len(words) == 3:
            current = words[1]
            elems.append(current)
            if current == "vertex":
                if count is not None or elems[0] != "vertex":
                    raise ValueError("Unsupported PLY element order.")
                count = int(words[2])
        elif words[:1] == ["property"] and current == "vertex":
            if len(words) != 3 or words[1] not in TYPES or any(k == words[2] for _, k in props):
                raise ValueError("Unsupported or duplicate PLY vertex field.")
            props.append((words[1], words[2]))
        elif words == ["end_header"]:
            break
    else:
        raise ValueError("PLY header exceeds limit.")
    if fmt not in {"binary_little_endian", "ascii"} or not count or not 1 <= count <= HARD_MAX_POINTS:
        raise ValueError("Unsupported or empty Gaussian PLY.")
    names = [name for _, name in props]
    if not set(FIELDS) <= set(names):
        raise ValueError("PLY lacks Gaussian covariance, rotation, opacity or DC color (point cloud only).")
    return fmt, count, props, [names.index(k) for k in FIELDS]

def _linear(v, lo, hi):
    return min(hi, max(lo, v))

def _rows(path, limit=MAX_PREVIEW):
    """Read a deterministic cross-section after checking format and byte bounds."""
    with path.open("rb") as stream:
        mode, n, props, wanted = _header(stream)
        start = stream.tell()
        if limit < 1:
            raise ValueError("Preview sample limit invalid.")
        size = min(n, limit)
        # Middle of each stratum, unlike simple periodic selection it includes the final vertex band.
        indexes = [min(n - 1, ((2 * k + 1) * n) // (2 * size)) for k in range(size)]
        if mode == "binary_little_endian":
            fmt = struct.Struct("<" + "".join(TYPES[ty] for ty, _ in props))
            if path.stat().st_size - start < fmt.size * n:
                raise ValueError("Truncated binary Gaussian vertex data.")
            for i in indexes:
                stream.seek(start + fmt.size * i)
                row = fmt.unpack(stream.read(fmt.size))
                yield n, [float(row[j]) for j in wanted]
        else:
            sample = iter(indexes)
            keep = next(sample, n)
            for i in range(n):
                line = stream.readline(8192)
                if not line or len(line) == 8192:
                    raise ValueError("Malformed or truncated ASCII Gaussian vertex data.")
                fields = line.split()
                if len(fields) != len(props):
                    raise ValueError("Malformed ASCII Gaussian vertex fields.")
                if i == keep:
                    yield n, [float(fields[j]) for j in wanted]
                    keep = next(sample, n)

def _proxy(source, output):
    # Smooth per-row sigmoid/log-space decode (standard Gaussian PLY); harmonics >DC remain in export.
    rows = []
    count = 0
    rejected = 0
    for count, row in _rows(source):
        if not all(math.isfinite(val) for val in row):
            rejected += 1
            continue
        opacity = 1 / (1 + math.exp(-_linear(row[13], -35, 35)))
        if opacity < 0.005:
            rejected += 1
            continue
        if any(abs(x) > 1e20 for x in row[:3]):
            rejected += 1
            continue
        rows.append((row, opacity))
    if not rows or len(rows) < min(3, count):
        raise ValueError("Gaussian preview has no usable finite, visible vertices.")
    centers = []
    extent = []
    for axis in range(3):
        coords = sorted(r[0][axis] for r in rows)
        low, high = coords[int((len(coords)-1) * .02)], coords[math.ceil((len(coords)-1) * .98)]
        centers.append((low+high)/2)
        extent.append(high-low)
    world_radius = max(max(extent)/2, .0001)
    body = bytearray(struct.pack("<8sI", b"RSGS1\0\0\0", 0))
    vertex = struct.Struct("<14f")
    written = 0
    for row, opacity in rows:
        xyz = [(row[i] - centers[i]) / world_radius for i in range(3)]
        if any(abs(v) > 12 for v in xyz):
            rejected += 1
            continue
        scale = [_linear(math.exp(_linear(v, -30, 40))/world_radius, .00005, .2) for v in row[3:6]]
        q = row[6:10]
        norm = math.hypot(*q)
        q = [1.,0.,0.,0.] if norm < 1e-8 or not math.isfinite(norm) else [v/norm for v in q]
        rgb = [_linear(.5 + .28209479177387814*v, 0., 1.) for v in row[10:13]]
        body.extend(vertex.pack(*xyz, *scale, *q, *rgb, opacity))
        written += 1
    if not written:
        raise ValueError("Gaussian model does not contain a bounded visible scene.")
    struct.pack_into("<I", body, 8, written)
    with output.open("xb") as f:
        f.write(body)
    return {"vertices": count, "previewVertices": written, "discardedPreviewSamples": rejected,
            "previewFormat":"RSGS1", "previewColor":"SH degree 0", "previewIsProxy":True}

def _options(options):
    mode = options.get("mode", "auto")
    profile = options.get("profile", "balanced")
    if mode not in ("auto", "preview", "process") or profile not in ("fast", "balanced", "detail"):
        raise ValueError("Invalid Gaussian mode or quality preset.")
    result = {"mode":mode, "profile":profile}
    for key in ("optimized", "cpuSfm"):
        v = options.get(key, False)
        if type(v) is not bool:
            raise ValueError(f"{key} must be a boolean.")
        result[key] = v
    # Intentionally no arbitrary engine flags/binaries from externally supplied options.
    return result

_STAGE = {"colmap_sfm":(.18,"\u89e3\u7b97\u76f8\u673a\u4f4d\u59ff"), "match_features":(.24,"\u5339\u914d\u56fe\u50cf\u7279\u5f81"),
          "quest_pose_triangulate":(.32,"\u6839\u636e Quest \u4f4d\u59ff\u4e09\u89d2\u5316"), "bundle_adjust":(.38,"\u7ec6\u5316\u76f8\u673a\u4f4d\u59ff"),
          "undistort":(.48,"\u6821\u6b63\u6e90\u56fe\u50cf\u7578\u53d8"), "quality_training_input":(.52,"\u68c0\u67e5\u8bad\u7ec3\u89c6\u56fe"),
          "prepare_depth_supervision":(.57,"\u51c6\u5907\u6df1\u5ea6\u89c2\u6d4b"),"train_brush":(.63,"\u8bad\u7ec3\u9ad8\u65af\u6a21\u578b"),
          "verify":(.84,"\u9a8c\u8bc1\u6a21\u578b\u5bfc\u51fa"),"cleanup_floaters":(.86,"\u6e05\u7406\u5b64\u7acb\u9ad8\u65af"),
          "complete":(.90,"\u5df2\u6821\u9a8c\u8bad\u7ec3\u7ed3\u679c")}

def _sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def _dataset_guard(src, info):
    # Standard COLMAP import only. Validate image names instead of exposing other project paths to the renderer.
    if info.get("kind") != "colmap":
        return
    sparse = src / info["sparse"]
    imgs = src / "images"
    def check(name):
        relative = Path(name)
        if (not name or ":" in name or relative.is_absolute() or any(p in ("..", ".") for p in relative.parts) or
                not (imgs / relative).resolve().is_relative_to(imgs.resolve()) or
                not (imgs / relative).is_file()):
            raise ValueError("A solved COLMAP camera references an image outside the input folder or a missing image.")
    b = sparse/"images.bin"
    count = 0
    if b.is_file():
        with b.open("rb") as f:
            head = f.read(8)
            if len(head) != 8:
                raise ValueError("Invalid COLMAP images.bin.")
            count = struct.unpack("<Q", head)[0]
            if not 3 <= count <= 50000:
                raise ValueError("COLMAP view count outside supported range.")
            for _ in range(count):
                if len(f.read(64)) != 64:
                    raise ValueError("Truncated COLMAP camera record.")
                name = bytearray()
                for j in range(1024):
                    c = f.read(1)
                    if c == b"\0":
                        break
                    if not c:
                        raise ValueError("Truncated COLMAP image name.")
                    name.extend(c)
                else:
                    raise ValueError("Invalid COLMAP image name length.")
                check(name.decode("utf-8"))
                body = f.read(8)
                if len(body) != 8:
                    raise ValueError("Truncated COLMAP observation count.")
                points = struct.unpack("<Q", body)[0]
                if points > 50_000_000 or f.tell()+24*points > b.stat().st_size:
                    raise ValueError("Invalid COLMAP observation count.")
                f.seek(24*points, 1)
    else:
        with (sparse/"images.txt").open(encoding="utf-8-sig") as f:
            seen_camera = False
            for line in f:
                if line.startswith("#") or (not line.strip() and not seen_camera):
                    continue
                if not seen_camera:
                    parts = line.strip().split(maxsplit=9)
                    if len(parts) != 10:
                        raise ValueError("Unsupported COLMAP image record.")
                    check(parts[9])
                    count += 1
                    if count > 50000:
                        raise ValueError("Too many COLMAP cameras.")
                seen_camera = not seen_camera
        if count < 3 or seen_camera:
            raise ValueError("Incomplete COLMAP camera observations.")

def _train(src, out, opts, progress):
    if not ADAPTER.is_file():
        raise RuntimeError("RoomLab/Brush adapter missing. Existing Gaussian PLY can still be imported.")
    p = _call(_args("--mode", "inspect", "--input", src), 90)
    try:
        inspected = json.loads(p.stdout.splitlines()[-1])
    except (IndexError, ValueError):
        inspected = {}
    if p.returncode or inspected.get("status") != "inspected":
        raise ValueError("RoomLab rejected the input layout; use supported capture ZIP/folder or solved COLMAP folder.")
    info = inspected["inputInfo"]
    _dataset_guard(src, info)
    mode = "process" if opts["mode"] == "auto" else opts["mode"]
    if mode == "preview" and info["kind"] != "colmap":
        raise ValueError("Quick training preview needs solved COLMAP. Choose auto/process to solve a raw capture first.")
    if opts["optimized"] and info["kind"] == "colmap":
        raise ValueError("Optimized depth/density presets require a RoomLab raw-capture job.")
    caps = capabilities("gaussian")
    if not caps["solvedTraining"] or (info["kind"] != "colmap" and not caps["captureTraining"]):
        raise RuntimeError("Local RoomLab/Brush dependencies are incomplete for this source type.")
    ready, gpu = _gpu()
    if not ready:
        raise RuntimeError(gpu)
    work = out/"training"
    logpath = out/"engine.log"
    args = _args("--mode", mode, "--input", src, "--output-dir", work, "--profile", opts["profile"], "--threads", 8)
    if opts["optimized"]:
        args += ["--optimized"]
    if opts["cpuSfm"]:
        args += ["--cpu-sfm"]
    previous = None
    last_fraction = .10
    with logpath.open("xb") as log:
        process = subprocess.Popen(args, cwd=out, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                   env=_env(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        progress(last_fraction, "\u51c6\u5907\u8bad\u7ec3\u7d20\u6750")
        while process.poll() is None:
            status_path = work/"worker-status.json"
            try:
                stage = json.loads(status_path.read_text(encoding="utf-8")).get("stage")
            except (OSError, ValueError):
                stage = None
            if stage and stage != previous and stage in _STAGE:
                fraction, label = _STAGE[stage]
                last_fraction = max(last_fraction, fraction)
                progress(last_fraction, label)
                previous = stage
            time.sleep(.65)
    try:
        r = json.loads((work/"result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RuntimeError("RoomLab/Brush quit without a verified result.") from None
    if process.returncode or r.get("status") != "completed":
        raise RuntimeError("RoomLab/Brush did not produce a verified model; inspect the local job logs.")
    model = _plain(Path(r.get("output", "")))
    if not model.is_relative_to(work.resolve()) or model.suffix.lower() != ".ply":
        raise RuntimeError("Unexpected local trainer output.")
    return model, {"operation":mode, "inputKind":info["kind"], "sourceViews":info.get("images"),
                   "cameraSolve":r.get("cameraSolve"),"training":r.get("training"),
                   "optimizedRequested":r.get("optimizedRequested",False)}

def native_run(src,out,opts,progress):
    if not FUSION_PY.is_file():
        raise RuntimeError("缺少 Quest 算法运行环境，未退化为单目重建。")
    mode="preview" if opts["mode"]=="preview" else "process"
    progress(.14,"校验左右眼时序、位姿与深度；自动拒绝坐标不明的素材")
    cmd=[str(FUSION_PY),"-X","utf8","-B",str(FUSION/"fusion_driver.py"),
         "--input",str(src),"--output",str(out),"--mode",mode,"--profile",opts["profile"]]
    result=_call(cmd,10000)
    if result.returncode:
        with (out/"engine.log").open("x",encoding="utf-8") as f:f.write(result.stderr[-64000:])
        raise RuntimeError("Quest 双目融合未完成；请检查原始素材、显存及本机任务的 engine.log。没有生成替代结果。")
    progress(.92,"复核高斯模型和公制头显代理")
    record=out/"gaussian-report.json"
    if record.stat().st_size>2*1024**2:raise RuntimeError("模型报告越界")
    meta=json.loads(record.read_text("utf-8-sig"))
    if (meta.get("schema")!="rescene.studio.fusion-report.v1" or meta["trainedThisRun"]!=(mode=="process")
        or meta["offlineQuest"]["sha256"]!=_sha(out/"Quest-6DoF-Local.zip")
        or meta["modelSha256"]!=_sha(out/"model.ply") or meta["metricPreview"]["sha256"]!=_sha(out/"metric.rgs")
        or (out/"metric.rgs").stat().st_size!=64+56*meta["metricPreview"]["meshSplats"]
        or (out/"preview.rgs").stat().st_size!=12+56*meta["previewVertices"]):
        raise RuntimeError("Fusion 模型或预览与报告不符")
    with (out/"model.ply").open("rb") as f:_header(f)
    phase="实训 3DGS" if meta["trainedThisRun"] else "几何初始化（未训练）"
    progress(1.,phase+" 已完成，需实机回看")
    return {"summary":f"Quest {phase} · {meta['sourceViews']} 眼 · PLY {meta['vertices']:,} · 头显代理 {meta['metricPreview']['meshSplats']:,}",
        "artifacts":[{"file":"model.ply","role":"model","label":"完整模型 PLY"},
                     {"file":"preview.rgs","role":"splat-preview","label":"归一化交互预览"},
                     {"file":"Quest-6DoF-Local.zip","role":"delivery","label":"Quest 6DoF 离线回看包"},
                     {"file":"metric.rgs","role":"metric-splats","label":"Quest 公制 6DoF 代理 · DC 色彩"},
                     {"file":"gaussian-report.json","role":"report","label":"原始证据、几何、覆盖与训练状态"}],
        "metrics":meta}

def run(kind, sources, output, options, progress):
    if kind != "gaussian" or len(sources) != 1:
        raise ValueError("Supply one PLY, RoomLab capture ZIP/folder or solved COLMAP folder.")
    src = _plain(Path(sources[0]))
    out = Path(output).resolve(strict=True)
    if not out.is_dir() or out == src or out.is_relative_to(src):
        raise ValueError("Use a distinct project job output directory.")
    opts = _options(options)
    progress(.04, "\u68c0\u67e5\u9ad8\u65af\u6a21\u578b\u6216\u91c7\u96c6\u76ee\u5f55")
    export = out/"model.ply"
    view = out/"preview.rgs"
    report = out/"gaussian-report.json"
    if any(p.exists() for p in (export, view, report, out/"training", out/"engine.log")):
        raise ValueError("Gaussian output already exists; start a new branch.")
    if is_native_quest(src):return native_run(src,out,opts,progress)
    if src.is_file() and src.suffix.lower() == ".ply":
        if opts["mode"] == "process":
            raise ValueError("Existing PLY has no source camera images; import as a preview instead of retraining.")
        if shutil.disk_usage(out).free < src.stat().st_size+50*1024**2:
            raise RuntimeError("Not enough space to copy model export.")
        model = src
        progress(.45, "\u6821\u9a8c\u5df2\u6709\u9ad8\u65af\u6a21\u578b\uff08\u4e0d\u91cd\u65b0\u8bad\u7ec3\uff09")
        meta = {"operation":"import_existing", "inputKind":"gaussian_ply", "trainedThisRun":False}
    elif src.is_dir() or src.suffix.lower() == ".zip":
        model, meta = _train(src, out, opts, progress)
        meta["trainedThisRun"] = True
    else:
        raise ValueError("Unsupported Gaussian input format.")
    if model == src:
        # Create the preview from the exact exported bytes, not from a separately changing original.
        with model.open("rb") as fin, export.open("xb") as fout:
            shutil.copyfileobj(fin, fout, 1024**2)
    else:
        model.rename(export)
    progress(.93, "\u751f\u6210\u4ea4\u4e92\u5f0f\u9ad8\u65af\u9884\u89c8")
    meta.update(_proxy(export, view), modelBytes=export.stat().st_size, modelSha256=_sha(export))
    if model == src and _sha(src) != meta["modelSha256"]:
        raise RuntimeError("Input changed during Gaussian import; rerun on a stable source.")
    with report.open("x", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    progress(1., "\u9ad8\u65af\u9884\u89c8\u548c\u5b8c\u6574 PLY \u5df2\u5c31\u7eea")
    label = "Imported Gaussian model" if model == src else "Trained Gaussian model"
    return {"summary":f"{label}; {meta['vertices']:,} splats in the full PLY, {meta['previewVertices']:,} in the interactive preview.",
            "artifacts":[{"file":export.name,"role":"model","label":"\u5b8c\u6574\u9ad8\u65af PLY"},
                         {"file":view.name,"role":"splat-preview","label":"\u4ea4\u4e92\u5f0f\u9ad8\u65af\u9884\u89c8"},
                         {"file":report.name,"role":"report","label":"\u9ad8\u65af\u5904\u7406\u4e0e\u6765\u6e90\u62a5\u544a"}],
            "metrics":meta}
