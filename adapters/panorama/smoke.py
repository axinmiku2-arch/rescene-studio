"""Run CPU QA of the packaged panorama adapter against isolated synthetic inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zipfile
import numpy as np
from PIL import Image

A = Path(__file__).with_name("adapter.py")


def run(data, output, expected, *args):
    p = subprocess.run([sys.executable, "-B", str(A), "run", "--input", str(data), "--output", str(output),
                        *args], text=True, capture_output=True)
    if p.returncode != expected:
        raise RuntimeError(f"Expected {expected}, got {p.returncode}: {p.stdout}\n{p.stderr}")
    r = json.loads((output / "panorama-result.json").read_text(encoding="utf-8"))
    if expected == 0:
        m = json.loads((output / r["packageManifest"]).read_text(encoding="utf-8"))
        image = output / r["panorama"]
        with Image.open(image) as jpg:
            assert jpg.size == (m["width"], m["height"])
            assert jpg.info.get("xmp")
        assert hashlib.sha256(image.read_bytes()).hexdigest() == m["sha256"] == r["panoramaSha256"]
    else:
        assert "packageManifest" not in r and not list(output.rglob("manifest.json"))
    return r


def make_quest(root):
    root.mkdir()
    meta = {"schema": "roomvision.pano-keyframes.v1", "projection": "rectified-pinhole", "frames": []}
    axes = [(0,0,1),(1,0,0),(0,0,-1),(-1,0,0),(0,1,0),(0,-1,0)]
    for n, direction in enumerate(axes):
        up = (0,1,0) if n < 4 else ((0,0,-1) if n == 4 else (0,0,1))
        rot = np.stack((np.cross(up, direction), up, direction), axis=-1)
        x, y = np.meshgrid(np.arange(88, dtype=np.float32), np.arange(88, dtype=np.float32))
        vectors = np.stack(((x-43.5)/38,-(y-43.5)/38,np.ones_like(x)),axis=-1) @ rot.T
        img = np.round((vectors/np.linalg.norm(vectors,axis=-1,keepdims=True)+1)*127.5).astype(np.uint8)
        name = f"frame{n}.png"
        Image.fromarray(img).save(root/name)
        meta["frames"].append(dict(image=name, fx=38, fy=38, cx=43.5, cy=43.5, cameraToWorld=rot.tolist(),
                                  positionMeters=[0,0,0]))
    full = root/"quest-full.json"
    full.write_text(json.dumps(meta),encoding="utf-8")
    meta["frames"] = meta["frames"][:4]
    partial = root/"quest-without-poles.json"
    partial.write_text(json.dumps(meta),encoding="utf-8")
    return full, partial


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--phone-fixture", type=Path)
    a = p.parse_args()
    a.out.mkdir(parents=True,exist_ok=False)
    full, part = make_quest(a.out/"keyframes")
    q = run(full, a.out/"quest-complete", 0, "--width", "256")
    assert q["metrics"]["overall"] == 1 and q["metrics"]["opticalCenterDriftMeters"] == 0
    n = run(part, a.out/"quest-partial", 2, "--width", "256")
    assert n["metrics"]["north"] < .2 and n["metrics"]["south"] < .2
    pano = a.out/"quest-complete"/q["panorama"]
    i = run(pano, a.out/"reimport", 0)
    assert i["coverageDegrees"] == 360
    weird = a.out/"invalid.zip"
    with zipfile.ZipFile(weird,"w") as z:
        z.writestr("../invalid","bad")
    b = run(weird, a.out/"rejected", 1)
    assert "archive member" in b["error"]
    result = {"questFull": q["metrics"], "questPartial": n["metrics"], "gpanoReimport": i["pixelSize"],
              "invalidZip": b["error"], "phoneFixture": None}
    if a.phone_fixture:
        ph = run(a.phone_fixture, a.out/"phone", 0)
        result["phoneFixture"] = {k: ph["metrics"][k] for k in
            ("photos","pairs","coverage","beforeMedianDegrees","afterMedianDegrees","afterP90Degrees","autoExport")}
    (a.out/"smoke-summary.json").write_text(json.dumps(result,indent=2),encoding="utf-8")
    print(json.dumps(result,indent=2))


if __name__=="__main__":
    main()
