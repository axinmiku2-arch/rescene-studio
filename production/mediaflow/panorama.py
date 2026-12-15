"""Studio bridge for the offline Room Vision spherical-photo operations.

The reconstruction, calibrated reprojection, and GPano writer are the
reviewed local panorama adapter, not approximated by a still-image resize.
"""
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "adapters" / "panorama" / "adapter.py"
WORKFLOW = "panorama-photo"
_CHOICES = (2048, 4096)
_STATUSES = {"export-ready": 0, "preview-only": 2}
_MAX_CAPTURE = 8 * 1024**3


def _runtime_choices():
    override = os.environ.get("RESCENE_PANORAMA_PYTHON")
    if override:
        yield override
        return
    yield str(Path(__import__("sys").executable))
    yield sys.executable


def _command(runtime, *args):
    return [str(runtime), "-X", "utf8", "-B", str(ADAPTER), *map(str, args)]


def _environment():
    env = os.environ.copy()
    # CPU panorama must not starve the stereo or Gaussian task executing nearby.
    for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENCV_FOR_THREADS_NUM"):
        env[key] = "1"
    return env


@lru_cache(maxsize=4)
def _probe(adaptor, runtimes):
    if not adaptor.is_file():
        return None, {}
    fallback = (None, {})
    rank = 0
    for runtime in dict.fromkeys(runtimes):
        if not Path(runtime).is_file():
            continue
        try:
            p = subprocess.run(
                _command(runtime, "probe"), timeout=12, capture_output=True,
                text=True, encoding="utf-8", cwd=str(ADAPTER.parent), env=_environment(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            info = json.loads(p.stdout) if p.returncode == 0 else {}
            count = sum(v is True for v in info.get("routes", {}).values())
            if count > rank:
                fallback, rank = (runtime, info), count
            if count == 5:
                break
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
    return fallback


def capabilities(kind):
    if kind != WORKFLOW:
        return {"ready": False, "detail": "不是全景照片工作流"}
    runtime, info = _probe(ADAPTER, tuple(_runtime_choices()))
    routes = info.get("routes", {})
    ready = bool(runtime and any(routes.values()))
    missing = [name for route, name in (("phone", "手机拼接"), ("quest", "已标定关键帧"), ("image", "GPano"))
               if not routes.get(route)]
    return {
        "ready": ready,
        "detail": (("Quest 双目原始包、手机 ZIP、已标定关键帧和 GPano 导入已就绪" if not missing
                    else "仅部分全景能力就绪；缺：" + "、".join(missing)) if ready
                   else "缺少 Room Vision 全景组件或 NumPy、Pillow、OpenCV、SciPy 本机运行环境"),
        "routes": {k: routes.get(k) is True for k in ("phone", "phoneGraphcutReview", "quest", "questNativeStereo", "image")},
        "options": [
            {"key": "width", "label": "全景宽度上限（像素）", "values": list(_CHOICES), "default": 2048},
            {"key": "coverageDegrees", "label": "画面范围", "values": [180, 360], "default": None},
            {"key": "phoneProfile", "label": "手机拼接模式", "values": ["standard", "graphcut-review"], "default": "standard"},
        ],
    }


def _json(path, limit=2 * 1024**2):
    if path.stat().st_size > limit:
        raise ValueError("全景报告或素材清单过大")
    value = json.loads(path.read_text(encoding="utf-8-sig"),
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError("不支持非有限数值")))
    if not isinstance(value, dict):
        raise ValueError("全景报告或素材清单格式无效")
    return value


def _source(sources, out):
    if not sources:
        raise ValueError("请导入一份 Room Vision 手机采集 ZIP、标定 JSON 或 ERP 全景图片")
    if any(p.is_symlink() for p in sources):
        raise ValueError("素材不得是符号链接")
    sources = [p.resolve(strict=True) for p in sources]
    anchors = [p for p in sources if p.is_dir() or p.suffix.lower() in (".zip", ".json")]
    if len(anchors) > 1:
        raise ValueError("同一任务只处理一套全景采集数据")
    if anchors:
        src = anchors[0]
        # A JSON may be accompanied by already-staged verified images, but commas,
        # unrelated directories and paths from the JSON are never copied by Studio.
        if len(sources) > 1 and (src.suffix.lower() != ".json" or
                any(p.parent != src.parent or p.suffix.lower() not in (".jpeg", ".jpg", ".png")
                    for p in sources if p != src)):
            raise ValueError("仅已标定 JSON 支持同批附带图像，且必须与其在同一素材目录")
    elif len(sources) == 1:
        src = sources[0]
    else:
        raise ValueError("散图无法证明球面方向；请使用已标定 JSON 或 Room Vision 采集 ZIP")
    if src == out or (src.is_dir() and src in out.parents) or out in src.parents:
        raise ValueError("全景输出必须与原素材分开")
    manifest=src/"capture.json" if src.is_dir() else src
    if (manifest.name.lower()=="capture.json" and manifest.is_file() and not manifest.is_symlink()
            and manifest.stat().st_size<=30_000_000 and _json(manifest,30_000_000).get("schema")=="rescene.stereo-panorama-sources.v2"):
        if len(sources)!=1 or out==manifest.parent or manifest.parent in out.parents:
            raise ValueError("选择一个独立的头显双目原始目录，勿在输入中写入结果")
        return manifest
    if src.is_dir():
        named = [p for p in src.glob("*.json") if p.is_file() and not p.is_symlink() and
                 p.stat().st_size <= 128000 and _json(p, 128000).get("schema") == "roomvision.pano-keyframes.v1"]
        if len(named) != 1:
            raise ValueError("目录应含唯一一份已标定的 Room Vision 关键帧 JSON")
        src = named[0]
    if not src.is_file() or src.stat().st_size > _MAX_CAPTURE:
        raise ValueError("无效的全景素材，或单个采集包超过 8 GB")
    suffix = src.suffix.lower()
    if suffix == ".json":
        manifest = _json(src, 128000)
        frames = manifest.get("frames")
        if (manifest.get("schema") != "roomvision.pano-keyframes.v1" or not isinstance(frames, list)
                or not 2 <= len(frames) <= 64):
            raise ValueError("选用含 2–64 张已标定图像的 Room Vision 关键帧清单")
        declared = set(sources) if len(sources) > 1 else None
        for f in frames:
            name = f.get("image") if isinstance(f, dict) else None
            if (not isinstance(name, str) or any(c in name for c in "\\/:")
                    or Path(name).suffix.lower() not in (".jpg", ".jpeg", ".png")):
                raise ValueError("标定清单的照片必须是同目录 JPG/PNG 文件名")
            img = src.parent / name
            real = img.resolve(strict=True)
            if (img.is_symlink() or not real.is_file() or real.parent != src.parent
                    or (declared is not None and real not in declared)):
                raise ValueError("标定照片必须位于获准目录，并在一起导入时逐个列出")
    elif suffix not in (".zip", ".png", ".jpg", ".jpeg"):
        raise ValueError("不支持的格式；应为采集 ZIP、标定 JSON 或 ERP JPG/PNG")
    return src


def _safe_file(root, rel):
    if (not isinstance(rel, str) or not rel or Path(rel).is_absolute() or
            "\\" in rel or ":" in rel or ".." in Path(rel).parts):
        raise RuntimeError("全景引擎返回了无效的产物路径")
    path = root / rel
    real = path.resolve(strict=True)
    if path.is_symlink() or root not in real.parents or not real.is_file() or not real.stat().st_size:
        raise RuntimeError("全景产物缺失或不在工作目录")
    return real


def _digest(path):
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for data in iter(lambda: fp.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


def _metric_summary(report):
    keys = (
        "overall", "coverage", "north", "south", "opticalCenterDriftMeters", "passesGeometryGate",
        "photos", "expectedPlanPhotos", "pairs", "inliers", "beforeMedianDegrees", "afterMedianDegrees",
        "afterP90Degrees", "autoExport", "verifiedFrameCoverage", "workingImageMaxEdge",
    )
    nested = report.get("metrics") or {}
    metrics = {k: nested[k] for k in keys if type(nested.get(k)) in (int, float, bool)}
    for k in ("engine", "inputType", "pixelSize", "coverageDegrees", "status", "rawFrameCount"):
        if k in report:
            metrics[k] = report[k]
    metrics["exportReady"] = report["status"] == "export-ready"
    metrics["qualityBasis"] = {"equirectangular-still": "imported-projection-only",
                               "roomvision.pano-keyframes.v1": "calibrated-geometry-coverage",
                               "roomvision.phone-panorama.v1": "capture-registration-coverage"}.get(report["inputType"])
    return metrics


def run(kind, sources, output, options, progress):
    if kind != WORKFLOW:
        raise ValueError("不是全景照片工作流")
    out = Path(output).resolve()
    src = _source([Path(p) for p in sources], out)
    native_zip=False
    if src.suffix.lower()==".zip":
        sys.path.insert(0,str(ROOT/"adapters"/"fusion"))
        from detect import is_native_quest
        native_zip=is_native_quest(src)
    width = options.get("width", 2048)
    coverage = options.get("coverageDegrees")
    profile = options.get("phoneProfile", "standard")
    if type(width) is not int or width not in _CHOICES:
        raise ValueError("支持 2048 或 4096 像素全景宽度上限")
    if coverage is not None and (type(coverage) is not int or coverage not in (180, 360)):
        raise ValueError("画面范围必须为 180 或 360")
    if profile not in ("standard", "graphcut-review"):
        raise ValueError("不支持的手机全景拼接模式")
    suffix = src.suffix.lower()
    if suffix == ".zip" and coverage not in (None, 360):
        raise ValueError("Room Vision 手机采集包输出 360°")
    if profile != "standard" and suffix != ".zip":
        raise ValueError("GraphCut 对照仅用于 Room Vision 手机采集包")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("该任务的输出目录必须为空")
    progress(.03, "正在检查 Room Vision 全景引擎和输入格式")
    runtime, info = _probe(ADAPTER, tuple(_runtime_choices()))
    route = ("phoneGraphcutReview" if profile != "standard" else "phone") if suffix == ".zip" else (
        "quest" if suffix == ".json" else "image")
    if native_zip or src.name.lower()=="capture.json" and _json(src,30_000_000).get("schema")=="rescene.stereo-panorama-sources.v2":
        route="questNativeStereo"
    if not runtime or not info.get("routes", {}).get(route):
        raise RuntimeError("当前素材所需的 Room Vision 全景算法依赖未就绪")
    out.mkdir(parents=True, exist_ok=True)
    if native_zip:
        from mediaflow.headset_capture import extract_capture,MAX_ARCHIVE
        if src.stat().st_size>MAX_ARCHIVE or profile!="standard":raise ValueError("请改用 Quest 双目原始目录")
        extract_capture(src,out/"native-input")
        src=_source([out/"native-input"],out/"native-checked")
    engine_out = out / "panorama-engine"
    args = ["run", "--input", src, "--output", engine_out, "--width", width, "--phone-profile", profile]
    if coverage is not None:
        args += ["--coverage", coverage]
    # Existing ERP is not guessed solely from its aspect ratio. Explicit user
    # confirmation or source GPano metadata is checked by the vendor writer.
    progress(.15, {"phone": "正在匹配照片、细化旋转并拼接球面",
                   "phoneGraphcutReview": "正在拼接 GraphCut 对照（不自动发布）",
                   "questNativeStereo":"按采集位姿与双目深度重投影，并复核覆盖、接缝和垂直视差",
                   "quest": "正在按标定位姿投影照片并核对覆盖",
                   "image": "正在核对 ERP 投影与 GPano 元数据"}[route])
    try:
        with (out / "panorama-engine.log").open("xb") as log:
            p = subprocess.run(
                _command(runtime, *args), timeout=2400, stdout=subprocess.DEVNULL,
                stderr=log, cwd=str(ADAPTER.parent), env=_environment(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("本次全景计算超过 40 分钟，未发布输出") from exc
    path = engine_out / "panorama-result.json"
    if not path.is_file():
        raise RuntimeError("全景处理没有生成有效结果，请检查输入格式及运行环境")
    r = _json(path)
    status = r.get("status")
    expected = _STATUSES.get(status)
    if expected is None or p.returncode != expected or r.get("schema") != "rescene.studio.panorama-result.v1":
        error = (r.get("error") or "输入、算法或相机标定检查未通过")
        # Known domain errors may be shown; never echo source PC paths or filesystem exceptions.
        if not isinstance(error, str) or re.search(r"(?i)[a-z]:[\\/]|file not found|no such file|\\\\", error):
            error = "原始照片或标定文件不存在、不完整或无法读取"
        raise RuntimeError("全景处理失败：" + error[:220])
    if route=="questNativeStereo":
        if r.get("sourceManifestSha256")!=_digest(src):raise RuntimeError("源包在投影期间变更")
        fields=r["stereoReview"];artifacts=[]
        for key,label in (("left","左眼复核"),("right","右眼复核"),("coverage","实拍覆盖"),
                ("depthSupport","深度证据"),("seams","接缝"),("comparison","双眼对照"),("report","双眼验收报告")):
            if key not in fields:continue
            original=_safe_file(engine_out,fields[key])
            final=out/original.name
            with original.open("rb") as a,final.open("xb") as b:shutil.copyfileobj(a,b)
            role={"coverage":"coverage","report":"report","left":"left-erp","right":"right-erp"}.get(key,"stereo-review")
            artifacts.append({"file":final.name,"role":role,"label":label})
        qc=_json(_safe_file(engine_out,fields["report"]))
        if qc["sourceManifestSha256"]!=_digest(src):raise RuntimeError("验收报告来源不符")
        if status=="export-ready":
            from headset_link import _panorama_proof
            _,png=_panorama_proof(engine_out/"stereo-delivery",src)
            delivery=out/"QuestStereo.zip"
            with ZipFile(delivery,"x",compression=ZIP_DEFLATED,compresslevel=1) as z:
                for leaf in ("top-bottom.png","manifest.json"):
                    z.write(_safe_file(engine_out,"stereo-delivery/"+leaf),"stereo-delivery/"+leaf)
                for leaf in ("left-review.jpg","right-review.jpg","coverage.png","seams.jpg","comparison.jpg","review.html","stereo-qc.json","depth-support.png"):
                    if (engine_out/leaf).is_file():z.write(_safe_file(engine_out,leaf),leaf)
            artifacts.append({"file":delivery.name,"role":"delivery","label":"双眼上下格式与验收报告"})
        progress(1.,"双目全景检查完成")
        return {"artifacts":artifacts,"summary":"双目全景 · "+("通过工程验收，仍需头显复核" if status=="export-ready" else "仅供复核："+str(r.get("reviewReason",""))),
                "metrics":{"status":status,"stereo":qc["metrics"],"blockingIssues":qc["blockingIssues"]}}
    metrics = _metric_summary(r)
    artifacts = []

    def add(key, role, label):
        original = _safe_file(engine_out, r[key])
        names = {"coverage": "coverage.png", "panorama": "panorama.jpg", "manifest": "manifest.json",
                 "thumbnail": "thumbnail.jpg"}
        final = out / names.get(role, "panorama-preview" + original.suffix.lower())
        with original.open("rb") as src_file, final.open("xb") as dst_file:
            shutil.copyfileobj(src_file, dst_file, length=1024 * 1024)
        artifacts.append({"file": final.name, "role": role, "label": label})
        return original

    if "coverageMask" in r:
        add("coverageMask", "coverage", "真实覆盖图（白色为已采到）")
    if status == "export-ready":
        jpeg = add("panorama", "panorama", "全景照片 · GPano JPEG")
        manifest = add("packageManifest", "manifest", "Room Vision 全景清单")
        thumb = add("thumbnail", "thumbnail", "全景缩略图")
        data = _json(manifest)
        if (jpeg.parent != manifest.parent or jpeg.parent != thumb.parent
                or jpeg.name != "panorama.jpg" or thumb.name != "thumbnail.jpg"
                or manifest.name != "manifest.json" or r.get("panoramaSha256") != _digest(jpeg)
                or data.get("sha256") != r.get("panoramaSha256")):
            raise RuntimeError("全景包清单与实际输出不一致，未发布")
        progress(.88, "正在封装并核对 Room Vision 全景照片包")
        delivery = out / "RoomVisionPanorama.zip"
        with ZipFile(delivery, "x", compression=ZIP_DEFLATED, compresslevel=2) as z:
            folder = "RoomVisionPanoramas/" + jpeg.parent.name
            for item in (jpeg, manifest, thumb):
                z.write(item, folder + "/" + item.name)
        with ZipFile(delivery) as z:
            if z.testzip() is not None:
                raise RuntimeError("全景 ZIP 校验失败")
        artifacts.append({"file": delivery.name, "role": "export", "label": "导出 Room Vision 全景包（ZIP）"})
        summary = ("已导入已声明／带 GPano 的球面照片；验证了投影和包格式，未重新验收原始拼接质量。"
                   if route == "image" else
                   "全景照片已生成并通过导出门槛；可旋转预览或下载 GPano／Room Vision 包。")
    else:
        add("preview", "panorama_preview", "全景诊断预览（未通过正式导出门槛）")
        summary = ("GraphCut 对照已生成，仅用于人工检查，不作为合格素材自动导出。" if profile == "graphcut-review" else
                   "收到真实全景拼接结果，但覆盖或配准未达到门槛。已保留预览及覆盖图，不导出全景成品。")
    proof = out / "panorama-qc.json"
    proof.write_text(json.dumps({"workflow": WORKFLOW, "summary": summary, **metrics}, ensure_ascii=False,
                                allow_nan=False, indent=2) + "\n", encoding="utf-8")
    artifacts.append({"file": proof.name, "role": "report", "label": "覆盖／配准验收报告"})
    progress(.98, summary)
    return {"artifacts": artifacts, "summary": summary, "metrics": metrics}
