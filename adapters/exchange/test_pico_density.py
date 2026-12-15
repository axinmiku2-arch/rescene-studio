"""PICO 24/36/60-sector exchange contract; structural fixtures, no ADB/network."""
import json, os, tempfile, unittest
from pathlib import Path
from exchange import classify, deliver, PICO

class PanoDensityTests(unittest.TestCase):
    def fixture(self, total=24, n=3, add_density=True):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory=Path(tmp.name)/"capture"; directory.mkdir()
        sectors=[round(i*(total-1)/(n-1)) for i in range(n)]
        samples=[]
        for i,sec in enumerate(sectors):
            l=f"left_{i:03d}.jpg"; r=f"right_{i:03d}.jpg"
            for name in (l,r): (directory/name).write_bytes(bytes.fromhex("ff d8 11 22 33 ff d9"))
            samples.append(dict(left=l,right=r,left_sensor_tick=10+i,right_sensor_tick=20+i,
                  head_pose_valid=True,yaw_pitch_sector=sec))
        doc=dict(schema=PICO,kind="panorama_sources",frames=n,filled_sectors=n,expected_sectors=total,
                 status="source_set_saved_not_stitched",raw_eye_width=1600,raw_eye_height=1200,
                 samples=samples,stereo_layout="separate_original_eyes",image_encoding="jpeg",projection="source_views")
        if add_density: doc["panorama_density"]={24:"fast",36:"standard",60:"fine"}[total]
        self.save(directory,doc);return directory,doc
    def save(self,p,d): (p/"capture.json").write_text(json.dumps(d),encoding="utf8")
    def test_named_and_old_receipts_and_verified_copy(self):
        for size in (24, 36, 60):
            for declared in (False,True):
                with self.subTest(size=size,declared=declared):
                    p,d=self.fixture(size,size,declared)
                    (p/"extra.txt").write_text("not requested",encoding="utf8")
                    result=deliver(p,p.parent/"copy","import")
                    self.assertEqual(classify(p.parent/"copy").details["expected_sectors"],size)
                    self.assertEqual(classify(p.parent/"copy").details["filled_sectors"],size)
                    self.assertEqual(classify(p.parent/"copy").details["panorama_density"],{24:"fast",36:"standard",60:"fine"}[size])
                    self.assertFalse((p.parent/"copy"/"extra.txt").exists())
                    self.assertFalse(result["transferred"])
    def test_reject_inconsistent_or_unknown_grid(self):
        for field, value in (("expected_sectors",72),("expected_sectors",True),("expected_sectors",24.0),
                ("filled_sectors",2),("filled_sectors",3.0),("frames",61),("panorama_density","fine"),
                ("panorama_density","auto"),("panorama_density",0)):
            with self.subTest(field=field,value=value):
                p,d=self.fixture();d[field]=value;self.save(p,d)
                with self.assertRaises(ValueError): classify(p)
    def test_reject_pose_sector_or_duplicate(self):
        for key,value in (("yaw_pitch_sector",-1),("yaw_pitch_sector",24),("yaw_pitch_sector",60),
                          ("yaw_pitch_sector",12),("yaw_pitch_sector",True),("head_pose_valid",False),("left_sensor_tick",False),("right_sensor_tick",0)):
            p,d=self.fixture();d["samples"][0][key]=value;self.save(p,d)
            with self.assertRaises(ValueError): classify(p)
    def test_missing_media_tainted_names_and_duplicate_fields(self):
        p,d=self.fixture();(p/"right_002.jpg").unlink()
        with self.assertRaises((ValueError,OSError)): classify(p)
        p,d=self.fixture();d["samples"][0]["left"]="../left_000.jpg";self.save(p,d)
        with self.assertRaises(ValueError): classify(p)
        p,d=self.fixture();json_text=json.dumps(d);(p/"capture.json").write_text(json_text[:-1]+', "expected_sectors": 60}', encoding="utf8")
        with self.assertRaises(ValueError): classify(p)

if __name__=="__main__":unittest.main()
