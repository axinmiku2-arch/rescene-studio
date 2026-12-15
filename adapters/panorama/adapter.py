"""Offline ReScene Studio panorama workflow, backed by existing Room Vision tools."""
import argparse
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys

TOOLS = Path(__file__).resolve().parent / "vendor"
sys.path.insert(0, str(TOOLS))
SCHEMA = "rescene.studio.panorama-result.v1"


def read_json(path, max_size=512000):
    if path.stat().st_size > max_size:
        raise ValueError("Manifest exceeds size limit")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Manifest is not a JSON object")
    return data


def run(a):
    src, out = a.input.resolve(strict=True), a.output.resolve()
    if src == out or (src.is_dir() and src in out.parents):
        raise ValueError("Output must be separate from the capture")
    if src.name.lower()=="capture.json" and (out==src.parent or src.parent in out.parents):
        raise ValueError("Output must be separate from the capture directory")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("Output must be a new or empty directory")
    out.mkdir(parents=True, exist_ok=True)
    reports = {"schema": SCHEMA, "workflow": "panorama-photo", "status": "failed"}
    try:
        if src.is_file() and src.suffix.lower()==".zip":
            sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"fusion"))
            from detect import is_native_quest
            if is_native_quest(src):
                sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"production"))
                from mediaflow.headset_capture import extract_capture,MAX_ARCHIVE
                if src.stat().st_size>MAX_ARCHIVE:raise ValueError("Use a verified native folder above 1 GiB")
                extract_capture(src,out/"native-input",member_limit=6004)
                src=out/"native-input"
        capture = src/"capture.json" if src.is_dir() else src if src.name.lower()=="capture.json" else None
        is_stereo = bool(capture and capture.is_file() and read_json(capture, 30_000_000).get("schema") == "rescene.stereo-panorama-sources.v2")
        if is_stereo:
            if a.coverage not in (None,360) or a.heading is not None or a.phone_profile!="standard":
                raise ValueError("Native stereo uses 360 degrees and recorded heading; phone options do not apply")
            src=capture
        elif src.is_dir():
            matches = [
                p for p in src.glob("*.json")
                if p.is_file() and p.stat().st_size <= 128000
                and not p.is_symlink()
            ]
            selected = []
            for p in matches:
                try:
                    if read_json(p).get("schema") == "roomvision.pano-keyframes.v1":
                        selected.append(p)
                except (OSError, ValueError):
                    continue
            if len(selected) != 1:
                raise ValueError("Choose a single calibrated Quest keyframe manifest; raw Space Pro sweeps are not supported")
            src = selected[0]

        def rel(path):
            return Path(path).resolve(strict=True).relative_to(out).as_posix()

        def finish_package(result):
            manifest = result / "manifest.json"
            data = read_json(manifest)
            reports.update(status="export-ready", packageManifest=rel(manifest),
                           panorama=rel(result / "panorama.jpg"), thumbnail=rel(result / "thumbnail.jpg"),
                           projection=data["projection"], coverageDegrees=data["coverage"],
                           pixelSize=[data["width"], data["height"]], panoramaSha256=data["sha256"])

        if src.suffix.lower() != ".zip" and a.phone_profile != "standard":
            raise ValueError("Phone graph-cut review requires a Room Vision phone capture ZIP")
        if is_stereo:
            from stereo_stitch_v2 import process
            reports.update(process(src.parent,out,a.width or 2048))
        elif src.suffix.lower() == ".zip":
            from roomvision_phone_stitch import run as stitch
            if a.coverage not in (None, 360):
                raise ValueError("Native Room Vision phone capture stitches to 360 degrees")
            if a.heading is not None:
                raise ValueError("Phone capture does not support overriding the initial heading during stitching")
            w = a.width or 2048
            if a.phone_profile == "graphcut-review":
                if w not in (2048, 4096, 8192):
                    raise ValueError("Graph-cut review width must be 2048, 4096 or 8192")
                reports.update(engine="roomvision-phone-r2-graphcut-review", inputType="roomvision.phone-panorama.v1")
                dst = out / "phone-graphcut"
                # Keep the original program unchanged. Forward registration logs to stderr so stdout is result JSON only.
                cp = subprocess.run([sys.executable, "-B", str(TOOLS / "roomvision_pano_r2.py"), str(src), str(dst),
                                     "--width", str(w), "--source-edge", str(a.sample_edge), "--preview-only"],
                                    stdout=sys.stderr)
                if cp.returncode:
                    raise RuntimeError(f"Room Vision R2 process exited {cp.returncode}; see job log")
                metrics = dst / "r2-report.json"
                q = read_json(metrics)
                reports.update(preview=rel(dst / "r2-graphcut.jpg"), coverageMask=rel(dst / "coverage.png"),
                               metricsReport=rel(metrics), pixelSize=[q["width"], q["height"]], coverageDegrees=360,
                               metrics=q, status="preview-only",
                               reviewReason="R2 comparison is intentionally never auto-exported")
            else:
                if w not in (2048, 4096):
                    raise ValueError("Phone stitch width must be 2048 or 4096")
                reports.update(engine="roomvision-phone-sift-v1", inputType="roomvision.phone-panorama.v1")
                dst = out / "phone"
                q = stitch(src, dst, w, a.sample_edge, a.title)
                reports.update(preview=rel(dst / "panorama-review.jpg"), coverageMask=rel(dst / "coverage.png"),
                               metricsReport=rel(dst / "stitch-report.json"), pixelSize=q["panoramaSize"],
                               coverageDegrees=360, metrics=q, status="preview-only")
                if q["autoExport"]:
                    finish_package(dst / "RoomVisionPanoramas" / q["galleryPackage"])
        elif src.suffix.lower() == ".json":
            from PIL import Image
            from roomvision_pose_stitch import read_batch, compose, coverage_report
            from roomvision_panorama_import import package
            if read_json(src).get("schema") != "roomvision.pano-keyframes.v1":
                raise ValueError("Only calibrated Room Vision Quest keyframes supported; raw Space Pro sweeps need verified calibration")
            w, c = a.width or 2048, a.coverage or 360
            reports.update(engine="roomvision-pose-projection-v1", inputType="roomvision.pano-keyframes.v1")
            frames = read_batch(src)
            rgb, mask = compose(frames, w, c)
            q = coverage_report(frames, mask)
            prev, coverage = out / "diagnostic-pano.png", out / "coverage.png"
            Image.fromarray(rgb).save(prev)
            Image.fromarray(mask).save(coverage)
            reports.update(preview=rel(prev), coverageMask=rel(coverage), pixelSize=[rgb.shape[1], rgb.shape[0]],
                           coverageDegrees=c, metrics=q, status="preview-only", rawFrameCount=len(frames))
            if q["passesGeometryGate"]:
                finish_package(package(prev, out / "RoomVisionPanoramas", coverage=c,
                                       heading=a.heading, title=a.title or src.stem,
                                       long_edge=max(2048, w), source="quest"))
        elif src.suffix.lower() in (".png", ".jpg", ".jpeg"):
            from roomvision_panorama_import import package
            reports.update(engine="roomvision-gpano-import-v1", inputType="equirectangular-still")
            finish_package(package(src, out / "RoomVisionPanoramas", coverage=a.coverage,
                                   heading=a.heading, title=a.title, long_edge=a.width or 2048, source="studio"))
            reports["preview"] = reports["panorama"]
        else:
            raise ValueError("Choose phone capture ZIP, calibrated Quest manifest, or equirectangular JPEG/PNG")
    except Exception as e:
        reports.update(status="failed", error=f"{type(e).__name__}: {e}")
    temp = out / "panorama-result.json.tmp"
    temp.write_text(json.dumps(reports, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temp, out / "panorama-result.json")
    print(json.dumps(reports, ensure_ascii=True, allow_nan=False))
    return {"export-ready": 0, "preview-only": 2, "failed": 1}[reports["status"]]


def probe(_):
    versions, errors = {}, {}
    groups = {
        "phone": ["cv2", "numpy", "PIL", "scipy", "roomvision_phone_stitch"],
        "phoneGraphcutReview": ["cv2", "numpy", "PIL", "scipy", "roomvision_pano_r2"],
        "quest": ["numpy", "PIL", "roomvision_pose_stitch", "roomvision_panorama_import"],
        "questNativeStereo": ["cv2","numpy","PIL","scipy","stereo_stitch_v2"],
        "image": ["PIL", "roomvision_panorama_import"],
    }
    for name in set().union(*groups.values()):
        try:
            versions[name] = getattr(importlib.import_module(name), "__version__", "available")
        except Exception as e:
            errors[name] = f"{type(e).__name__}: {e}"
    readiness = {route: all(name not in errors for name in mods) for route, mods in groups.items()}
    print(json.dumps({"workflow": "panorama-photo", "available": any(readiness.values()),
                      "routes": readiness, "python": sys.version.split()[0],
                      "versions": versions, "errors": errors}, ensure_ascii=True))
    return 0 if any(readiness.values()) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True)
    modes.add_parser("probe").set_defaults(action=probe)
    p = modes.add_parser("run")
    p.set_defaults(action=run)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--width", type=int, help="Projection width or package size budget; depends on input type")
    p.add_argument("--coverage", type=int, choices=(180, 360))
    p.add_argument("--phone-profile", choices=("standard", "graphcut-review"), default="standard")
    p.add_argument("--sample-edge", type=int, choices=(1440, 2240, 3200, 4096), default=1440)
    p.add_argument("--title")
    p.add_argument("--heading", type=float)
    a = parser.parse_args()
    try:
        return a.action(a)
    except (ValueError, OSError) as exc:
        print(json.dumps({"workflow": "panorama-photo", "status": "failed", "error": str(exc)}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
