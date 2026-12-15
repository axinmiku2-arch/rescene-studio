"""HTTP/FFmpeg and optional real RoomLab/Brush reproduction for the USB bridge."""
from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import math
from pathlib import Path
import struct
import tempfile
import threading
import time
from urllib.parse import urlencode
import uuid
import zipfile

from headset_link import Bridge, Jobs
from mediaflow import headset_capture as capture

CODE = "012345678905"


def make_zip(items):
    b=io.BytesIO()
    with zipfile.ZipFile(b,"w",compression=zipfile.ZIP_STORED) as z:
        for name, value in items.items():
            if isinstance(value,Path): z.write(value,name)
            else: z.writestr(name, json.dumps(value,ensure_ascii=False) if not isinstance(value,(str,bytes)) else value)
    return b.getvalue()


def request(server, method, path, auth=True, body=None, extra=None):
    conn=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=60)
    headers={}
    if auth: headers["Authorization"]="Bearer "+CODE
    if body is not None: headers["Content-Type"]="application/zip"
    try:
        conn.request(method,path,body,{**headers,**(extra or {})})
        r=conn.getresponse()
        data=r.read()
        return (r.status,json.loads(data) if r.getheader("Content-Type","").startswith("application/json") else data)
    finally: conn.close()


def post(server,kind,title,body,id_=None):
    token=id_ or uuid.uuid4().hex
    path="/v1/jobs?"+urlencode({"kind":kind,"name":title})
    return request(server,"POST",path,body=body,extra={"X-Request-ID":token,"X-Content-SHA256":hashlib.sha256(body).hexdigest()})


def await_state(server,id_, expected, timeout=22):
    last=None
    stop=time.monotonic()+timeout
    while time.monotonic()<stop:
        status,j=request(server,"GET","/v1/jobs/"+id_)
        assert status==200,j
        label=j["state"]
        if label!=last and timeout>30: print("state",label,j["message"],flush=True)
        last=label
        if label in ("ready","failed"):
            assert label==expected,j
            return j
        time.sleep(.12 if timeout<30 else 3)
    raise AssertionError(f"Job done timeout: {last}")


def download(server,id_,kind,leaves):
    status,b=request(server,"GET","/v1/jobs/"+id_+"/result")
    assert status==200,(status,b)
    with zipfile.ZipFile(io.BytesIO(b)) as z:
        assert set(z.namelist())=={"result.json",*leaves}
        d=json.loads(z.read("result.json")); assert d["schema"]=="rescene.studio.return.v1" and d["id"]==id_ and d["kind"]==kind,d
        files={r["path"]:z.read(r["path"]) for r in d["files"]}
        assert set(files)==set(leaves)
        for r in d["files"]:
            assert len(files[r["path"]])==r["size"] and hashlib.sha256(files[r["path"]]).hexdigest()==r["sha256"],r
    return d,files


def eye_image(ffmpeg, path, color):
    capture.plain_command([ffmpeg,"-hide_banner","-loglevel","error","-f","lavfi","-i",f"color=c={color}:s=80x64:r=4",
                            "-frames:v","1","-threads","1","-c:v","mjpeg","-update","1",path])


def eyes_rgb(ffmpeg,path,sbs=False):
    filt="format=rgb24,scale=2:1:flags=neighbor" if sbs else "scale=1:1:flags=area"
    return capture.plain_command([ffmpeg,"-hide_banner","-loglevel","error","-i",path,"-frames:v","1","-filter_threads","1",
                                  "-vf",filt,"-pix_fmt","rgb24","-f","rawvideo","-"])


def actual_scan_payload(scan, scope):
    # Reuse immutable captures for optical content; create the current schema
    # envelope/numbering in the test only. No new physical sensor call implied.
    rows=[json.loads(x) for x in (scan/"trajectory.jsonl").read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    ordered={}
    for r in rows:
        if r.get("camera_eye") in ("left","right"):
            ordered.setdefault(r["stereo_pair_id"],{})[r["camera_eye"]]=r
    pairs=sorted((v for v in ordered.values() if set(v)=={"left","right"}),key=lambda x:x["left"]["camera_timestamp_us"])
    assert 8<=len(pairs)<=96,len(pairs)
    root={}; good=[]
    if scope=="quest":
        rows=[]
        p0=pairs[0]["left"]["position_unity"]
        movement=max(math.dist(tuple(r["left"]["position_unity"][k] for k in "xyz"),tuple(p0[k] for k in "xyz")) for r in pairs)
        for i,v in enumerate(pairs):
            for eye,side in (("left","L"),("right","R")):
                a=v[eye]
                leaf=f"images/frame_{i:06d}_{side}.jpg"
                root[leaf]=scan/("images/"+Path(a["image"]).name)
                rows.append({**a,"image":leaf,"stereo_pair_id":i,"scan_stage":"walk"})
        root["scan_meta.json"]={"schema_version":2,"source":"quest_stereo","scan_purpose":"gaussian","stop_reason":"user_finish",
            "color_codec":"jpeg","frame_count":len(rows),"stereo_pairs":len(rows)//2,"rgb_width":rows[0]["width"],
            "rgb_height":rows[0]["height"],"max_pair_skew_us":9000,"jpeg_quality":95,"color_bytes":sum(p.stat().st_size for p in root.values()),"movement_m":movement}
        root["trajectory.jsonl"]= "".join(json.dumps(x)+"\n" for x in rows)
    else:
        for i,v in enumerate(pairs):
            row={"head_pose_valid":True}
            for eye in ("left","right"):
                a=v[eye];leaf=f"{eye}_{i:03d}.jpg"
                root[leaf]=scan/("images/"+Path(a["image"]).name)
                row.update({eye:leaf,eye+"_sensor_tick":a["camera_timestamp_us"]})
            good.append(row)
        p=pairs[0]["left"]
        root["capture.json"]={"schema":"rescene.native-pico-capture.v1","kind":"gaussian_sources",
                             "status":"source_set_saved_not_reconstructed","projection":"translated_source_views",
                             "stereo_layout":"separate_original_eyes","image_encoding":"jpeg","raw_eye_width":p["width"],
                             "raw_eye_height":p["height"],"frames":len(good),"samples":good}
    return make_zip(root),len(pairs)


def actual_photo_payload(scan):
    physical=[json.loads(x) for x in (scan/"trajectory.jsonl").read_text(encoding="utf-8-sig").splitlines()[:2]]
    assert [e["camera_eye"] for e in physical]==["left","right"]
    assert physical[0]["stereo_pair_id"]==physical[1]["stereo_pair_id"]
    row={"skew_us":abs(physical[0]["camera_timestamp_us"]-physical[1]["camera_timestamp_us"])}
    root={"manifest.json":{"schema":"roomvision.raw-stereo-clip.v1","state":"complete","pairs":1,
                           "image_encoding":"jpeg_stereo_photo","stereo_layout":"separate_eyes","projection":"perspective",
                           "pipeline":"quest_passthrough_still_v1"}}
    for k,p in zip(("l","r"),physical):
        leaf=f"images/frame_000000_{k.upper()}.jpg"
        root[leaf]=scan/p["image"]
        row[k]={**p,"image":leaf,"stereo_pair_id":0}
    root["pairs.jsonl"]=json.dumps(row)+"\n"
    return make_zip(root)


def run(server, base, scan=None, photo_source=None):
    status,d=request(server,"GET","/v1/status",auth=False); assert status==401,d
    status,d=request(server,"GET","/v1/status"); assert status==200 and d=={"schema":"rescene.studio.link.v1","ready":True},d
    status,d=request(server,"GET","/v1/status",extra={"Origin":"http://foreign.invalid"}); assert status==403,d
    ffmpeg,ffprobe=capture.ffmpeg_paths()
    paths={name:base/(name+".jpg") for name in ("left","right")}
    eye_image(ffmpeg,paths["left"],"red")
    eye_image(ffmpeg,paths["right"],"blue")
    photo=make_zip({"capture.json":{"schema":"rescene.native-pico-capture.v1","kind":"photo","status":"complete","frames":1,
                   "stereo_layout":"separate_original_eyes","image_encoding":"jpeg","raw_eye_width":80,"raw_eye_height":64,
                   "samples":[{"left":"left_000.jpg","right":"right_000.jpg","left_sensor_tick":1,"right_sensor_tick":2}]},
                    "left_000.jpg":paths["left"],"right_000.jpg":paths["right"]})
    status,d=post(server,"photo","测试双目照片",photo); assert status==202,d
    id_=d["id"]; await_state(server,id_,"ready")
    d,jpg=download(server,id_,"photo",("left.jpg","right.jpg")); assert (d["width"],d["height"],d["layout"],d["calibrated"])==(80,64,"separate_left_right",False),d
    for eye, strong,weak in (("left",0,2),("right",2,0)):
        path=base/(eye+"-returned.jpg"); path.write_bytes(jpg[eye+".jpg"])
        val=eyes_rgb(ffmpeg,path)
        assert val[strong]>210 and val[weak]<45,val
    status,d=post(server,"photo","同一照片重复",photo,id_); assert status==202 and d["id"]==id_ and d["state"]=="ready",d
    status,d=post(server,"video","同一编号不同类型",photo,id_); assert status==409,d
    print("PASS actual PICO photo processing, distinct decoded eyes, receipt hashes, idempotence (structural fixture)",flush=True)

    source=base/"native-stereo-fixture.mp4"
    capture.plain_command([ffmpeg,"-hide_banner","-loglevel","error","-f","lavfi","-i","color=c=red:s=80x64:r=10:d=0.6",
                           "-f","lavfi","-i","color=c=blue:s=80x64:r=10:d=0.6","-f","lavfi","-i","sine=frequency=600:duration=0.6",
                           "-filter_complex_threads","1","-filter_complex","[0:v][1:v]hstack=inputs=2[v]","-map","[v]","-map","2:a",
                           "-c:v","libx265","-x265-params","pools=2:frame-threads=1","-c:a","aac","-tag:v","hvc1",source])
    rows=[]
    for i in range(6):
        p={"skew_us":1}
        for index,eye in enumerate(("left","right")):
            p[eye[0]]={"camera_eye":eye,"image":f"images/frame_{i:06d}_{eye[0].upper()}.jpg","stereo_pair_id":i,
                "camera_timestamp_us":1_000_000+i*100_000+index, "width":80,"height":64,
                "sensor_focal_length":{"x":54,"y":54},"sensor_principal_point":{"x":40,"y":32},"sensor_resolution":{"x":80,"y":64},
                "position_unity":{"x":.06*index,"y":0,"z":0},"rotation_unity":{"x":0,"y":0,"z":0,"w":1}}
        rows.append(p)
    paired="".join(json.dumps(x)+"\n" for x in rows)
    video=make_zip({"manifest.json":{"schema":"roomvision.raw-stereo-clip.v1","state":"complete","fixture_still":False,
                    "pairs":6,"encoded_pairs":6,"pipeline":"dedicated_encoder_worker_v1","image_encoding":"hevc_sbs_mp4"},
                    "pairs.jsonl":paired,"stereo.mp4":source})
    status,d=post(server,"video","测试双目录像",video); assert status==202,d
    id_=d["id"]; await_state(server,id_,"ready")
    d,mp4=download(server,id_,"video",("stereo.mp4",)); assert (d["width"],d["height"],d["layout"],d["calibrated"])==(80,64,"left_right_sbs",False),d
    target=base/"returned-video.mp4"; target.write_bytes(mp4["stereo.mp4"])
    pix=eyes_rgb(ffmpeg,target,True); assert pix[0]>210 and pix[2]<45 and pix[5]>210 and pix[3]<45,pix
    packets=lambda file:capture.plain_command([ffprobe,"-v","error","-show_packets","-show_entries","packet=stream_index,pts_time,dts_time,data_hash","-show_data_hash","sha256","-of","csv=p=0",file])
    assert packets(source)==packets(target),"camera eye or audio packet timestamps/data were altered"
    pico_video=make_zip({"capture.json":{"schema":"rescene.native-pico-capture.v1","kind":"video","status":"complete","frames":6,
                           "stereo_layout":"left_right","media":"stereo.mp4","raw_eye_width":80,"raw_eye_height":64,
                           "video_width":160,"video_height":64,"video_target_fps":10}, "stereo.mp4":source})
    status,d=post(server,"video","PICO 双目录像收据",pico_video); assert status==202,d
    id_=d["id"]; await_state(server,id_,"ready")
    d,mp4=download(server,id_,"video",("stereo.mp4",)); assert d["width"]==80 and mp4["stereo.mp4"]==target.read_bytes(),d
    print("PASS actual Quest/PICO studio remux, unchanged HEVC/AAC packet hashes and timing, decoded eye order (native receipt envelope, encoded fixture)",flush=True)

    quest_photo=make_zip({"manifest.json":{"schema":"roomvision.raw-stereo-clip.v1","state":"complete","fixture_still":False,"pairs":1,
                            "image_encoding":"jpeg_stereo_photo","stereo_layout":"separate_eyes","projection":"perspective",
                            "pipeline":"quest_passthrough_still_v1"},"pairs.jsonl":json.dumps(rows[0])+"\n",
                            "images/frame_000000_L.jpg":paths["left"],"images/frame_000000_R.jpg":paths["right"]})
    status,d=post(server,"photo","Quest 双目照片收据",quest_photo); assert status==202,d
    id_=d["id"]; await_state(server,id_,"ready")
    d,_=download(server,id_,"photo",("left.jpg","right.jpg")); assert d["width"]==80 and not d["calibrated"],d
    print("PASS Quest native photo receipt (encoded fixture, not a camera hardware check)",flush=True)

    status,d=post(server,"scan","无效目录",make_zip({"../bad":b"a"})); assert status==202,d
    id_=d["id"]; await_state(server,id_,"failed")
    status,d=request(server,"GET","/v1/jobs/"+id_+"/result"); assert status==409,d
    assert not (base/"bad").exists()
    print("PASS path bound, failed result refused, no default unauthenticated or browser access",flush=True)

    if photo_source or scan:
        status,d=post(server,"photo","Quest 历史实拍光学校正测试",actual_photo_payload(photo_source or scan)); assert status==202,d
        id_=d["id"]; await_state(server,id_,"ready")
        d,_=download(server,id_,"photo",("left.jpg","right.jpg")); assert d["calibrated"],d
        p=server.jobs.root/id_/"processed"/"rectification.json"
        statistics=json.loads(p.read_text(encoding="utf-8"))
        assert statistics["verified"] and statistics["matches"]>=24,statistics
        print("PASS real Quest native optical photo: "+json.dumps(statistics,ensure_ascii=False),flush=True)

    if scan:
        for scope in ("quest","pico"):
            payload,n=actual_scan_payload(scan,scope)
            status,d=post(server,"scan",scope+" 历史实拍重建测试",payload); assert status==202,d
            id_=d["id"]
            print("reconstruction", scope, n, "actual historical pairs / test envelope",flush=True)
            await_state(server,id_,"ready",timeout=650)
            d,z=download(server,id_,"scan",("preview.rgs",)); assert d["layout"]=="rgs",d
            splats=struct.unpack("<I",z["preview.rgs"][8:12])[0]
            assert (server.jobs.root/id_/"processed"/"model.ply").stat().st_size>1000 and splats>10 and len(z["preview.rgs"])==12+splats*56
            print(f"PASS real RoomLab/COLMAP + Brush + RSGS1 HTTP {scope} path ({splats} splats, original PLY stays on PC)",flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--gaussian-scan",type=Path)
    p.add_argument("--photo-source",type=Path,help="Run actual native stereo still from this historical recording without rerunning scan training")
    args=p.parse_args()
    with tempfile.TemporaryDirectory(prefix="rescene-usb-roundtrip-") as t:
        p=Path(t)
        jobs=Jobs(p/"jobs",p/"media.lock")
        bridge=Bridge(jobs,CODE,0)
        srv=threading.Thread(target=bridge.serve_forever,daemon=True);srv.start()
        try: run(bridge,p,args.gaussian_scan,args.photo_source)
        finally:
            bridge.shutdown();bridge.server_close();srv.join(5);jobs.close()


if __name__=="__main__":
    main()
