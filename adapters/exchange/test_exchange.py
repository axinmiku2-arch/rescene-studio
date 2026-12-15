"""Exchange integration tests: tiny structural fixtures plus optionally a real media smoke."""
import json, tempfile, unittest, subprocess, os, struct
from pathlib import Path
from exchange import classify, deliver, file_hash, content_pack, PICO, PC, PANO, EXHIBITION

# Tiny STRUCTURAL JPEG markers; these intentionally do not stand in for decode evidence.
PIC = b"\xff\xd8example\xff\xd9"
MP4 = b"\x00\x00\x00\x14ftypisom\x00\x00\x02\x00isom"

class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def dir(self,name):
        path=self.root/name; path.mkdir(); return path

    def meta(self,p,name,obj):
        (p/name).write_text(json.dumps(obj),encoding="utf-8")

    def pico(self,name,kind="photo"):
        p=self.dir(name)
        d=dict(schema=PICO,kind=kind,status="complete",frames=1,raw_eye_width=1920,
               raw_eye_height=1080,stereo_layout="separate_original_eyes",image_encoding="jpeg",
               samples=[dict(left="left_000.jpg",right="right_000.jpg",left_sensor_tick=109,right_sensor_tick=110)])
        if kind=="video":
            d.update(stereo_layout="left_right",frames=20,media="stereo.mp4",video_width=1920,video_height=960)
            (p/"stereo.mp4").write_bytes(MP4)
        else:
            (p/"left_000.jpg").write_bytes(PIC); (p/"right_000.jpg").write_bytes(PIC)
        self.meta(p,"capture.json",d)
        return p,d

    def test_confirmed_pico_receipt_and_roundtrip(self):
        p,d=self.pico("photo")
        (p/"private_note.txt").write_text("not copied")
        out=self.root/"local"
        r=deliver(p,out,"import")
        self.assertEqual(r["target_status"],"local_handoff")
        self.assertEqual(classify(out).kind,"pico_photo")
        self.assertFalse((out/"private_note.txt").exists())
        self.assertEqual(file_hash(p/"left_000.jpg"),file_hash(out/"left_000.jpg"))
        exported=self.root/"export"
        e=deliver(out,exported,"export","pico")
        self.assertFalse(e["transferred"])
        self.assertEqual(e["target_status"],"local_only_no_verified_receiver")
        self.assertEqual(classify(exported).kind,"studio_handoff")
        (exported/"media/left_000.jpg").write_bytes(PIC+b"no")
        with self.assertRaisesRegex(ValueError,"hash or size"): classify(exported)

    def test_pico_needs_finalized_and_does_not_overwrite(self):
        p,d=self.pico("vid","video")
        self.assertEqual(classify(p).kind,"pico_video")
        out=self.dir("exists")
        with self.assertRaisesRegex(ValueError,"already exists"): deliver(p,out,"import")
        with self.assertRaisesRegex(ValueError,"outside input"): deliver(p,p/"nested","import")
        d["status"]="partial"; self.meta(p,"capture.json",d)
        with self.assertRaisesRegex(ValueError,"not finalized"): classify(p)
        self.assertFalse((self.root/"partial").exists())

    def test_panorama_checks_exact_named_input(self):
        p=self.dir("pano")
        self.meta(p,"manifest.json",dict(schema=PANO,frames=[dict(image="frame_000.jpg"),dict(image="frame_001.jpg")]))
        for i in (0,1): (p/f"frame_{i:03d}.jpg").write_bytes(PIC)
        a=classify(p)
        self.assertEqual(a.details["projection"],"source_views")
        self.meta(p,"manifest.json",dict(schema=PANO,frames=[dict(image="frame_000.jpg"),dict(image="../private.jpg")]))
        with self.assertRaisesRegex(ValueError,"Unsafe path"): classify(p)

    def test_explicit_mono_erp_roundtrip_for_both_headsets(self):
        p=self.dir("pan")
        receipt=dict(schema=PC,state="complete",image_encoding="hevc_360_mono_mp4",projection="equirectangular",stereo_layout="mono",duration_s=12.0)
        self.meta(p,"manifest.json",receipt); (p/"panorama.mp4").write_bytes(MP4)
        for target in ("pico","quest"):
            out=self.root/("hand_"+target)
            e=deliver(p,out,"export",target)
            self.assertFalse(e["transferred"])
            self.assertEqual(e["target_status"],"pico_private_media_layout_only" if target=="pico" else "legacy_quest_file_layout_only")
            self.assertEqual(classify(out).kind,"rs_mono_360")
            self.assertEqual(file_hash(p/"panorama.mp4"),file_hash(out/"panorama.mp4"))
        receipt["stereo_layout"]="top_bottom";self.meta(p,"manifest.json",receipt)
        with self.assertRaisesRegex(ValueError,"Invalid mono ERP declaration"):classify(p)

    def test_legacy_quest_preserves_playback_layout_not_delivery(self):
        p=self.dir("rv")
        self.meta(p,"manifest.json",dict(schema=PC,state="complete",image_encoding="hevc_360_tb_mp4",
                                       projection="equirectangular",stereo_layout="top_bottom"))
        (p/"stereo360.mp4").write_bytes(MP4)
        out=self.root/"legacy_quest"
        e=deliver(p,out,"export","quest")
        self.assertEqual(e["target_status"],"legacy_quest_file_layout_only")
        self.assertFalse(e["transferred"])
        self.assertEqual(classify(out).kind,"legacy_quest_360")
        self.assertEqual(file_hash(p/"stereo360.mp4"),file_hash(out/"stereo360.mp4"))

    def test_standalone_file_can_be_checked_and_exported_after_import(self):
        p=self.root/"single.jpg"; p.write_bytes(PIC)
        out=self.root/"imported"
        deliver(p,out,"import")
        self.assertEqual(classify(out).kind,"studio_handoff")
        safe=self.root/"share"
        tr=deliver(out,safe,"export")
        self.assertEqual(tr["primary_media"],"media/single.jpg")

    def test_preserve_quest_native_photo(self):
        p=self.dir("quest")
        (p/"images").mkdir()
        rows={k:{"image":f"images/frame_000000_{k.upper()}.jpg"} for k in "lr"}
        for v in rows.values(): (p/v["image"]).write_bytes(PIC)
        self.meta(p,"manifest.json",dict(image_encoding="jpeg_stereo_photo",pairs=1,
                                        stereo_layout="separate_eyes",projection="perspective"))
        self.meta(p,"pairs.jsonl",rows)
        self.assertEqual(classify(p).kind,"stereo_photo")

    @unittest.skipUnless(os.environ.get("RESCENE_TEST_FFMPEG"),"set FFMPEG path for encoded-media smoke")
    def test_real_local_encoding_and_decode(self):
        ff=os.environ["RESCENE_TEST_FFMPEG"]
        src=self.root/"stereo.mp4"
        subprocess.run([ff,"-v","error","-f","lavfi","-i","testsrc2=s=128x64:r=8",
                        "-t","1","-c:v","libx264","-threads","1",str(src)],check=True, timeout=30)
        dest=self.root/"pack"
        out=deliver(src,dest,"export","pico")
        payload=dest/out["primary_media"]
        self.assertEqual(file_hash(payload),file_hash(src))
        subprocess.run([ff,"-v","error","-i",str(payload),"-f","null","-"],check=True,timeout=30)

    @unittest.skipUnless(os.environ.get("RESCENE_TEST_FFMPEG"),"set FFMPEG path for content-pack smoke")
    def test_theatre_exhibition_pack_and_hashes(self):
        ff=Path(os.environ["RESCENE_TEST_FFMPEG"])
        fp=ff.with_name("ffprobe.exe")
        film=self.root/"synth.mp4"
        subprocess.run([str(ff),"-v","error","-f","lavfi","-i","testsrc2=s=64x64:r=8",
                        "-t","1","-c:v","libx264","-threads","1",str(film)],check=True,timeout=30)
        ex=self.dir("hall")
        (ex/"models").mkdir()
        j=b'{"asset":{"version":"2.0"}} '
        j += b" " * (-len(j)%4)
        glb=struct.pack("<4sII",b"glTF",2,20+len(j))+struct.pack("<I4s",len(j),b"JSON")+j
        (ex/"models/entry.glb").write_bytes(glb)
        self.meta(ex,"my-layout.json",dict(schema=EXHIBITION,entry="lobby",
                                        exhibits=[dict(id="entry",title="Entry",
                                                       kind="model",file="models/entry.glb",
                                                       position=[0,0,1],film_time_s=0.2)]))
        dest=self.root/"Synthetic.rscene"
        r=content_pack(film,dest,fp,"Synthetic fixture","equirectangular_360","top_bottom",
                       exhibition_layout=ex/"my-layout.json")
        self.assertEqual(r["primary_media"],"theatre/film.mp4")
        self.assertEqual(classify(dest).details["exhibits"],1)
        self.assertEqual(file_hash(dest/"theatre/film.mp4"),file_hash(film))
        self.assertFalse(r["transferred"])
        self.assertTrue(r["film"]["projection_geometry_unverified"])
        subprocess.run([str(ff),"-v","error","-i",str(dest/r["primary_media"]),"-f","null","-"],check=True,timeout=30)
        with self.assertRaisesRegex(ValueError,"2:1"):
            content_pack(film,self.root/"bad.rscene",fp,"Bad","equirectangular_360","mono")
        (dest/"exhibition/models/entry.glb").write_bytes(glb+b"corrupt")
        with self.assertRaisesRegex(ValueError,"hash or size"): classify(dest)

if __name__=="__main__":
    unittest.main(verbosity=2)
