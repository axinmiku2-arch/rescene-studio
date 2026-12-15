import json
def is_native_quest(source):
    from zipfile import ZipFile,BadZipFile
    if source.is_dir():
        if (source/"scan_meta.json").is_file():return True
        source=source/("capture.json" if (source/"capture.json").is_file() else "manifest.json")
    if not source.is_file():return False
    if source.name.lower()=="scan_meta.json":return True
    try:
        if source.suffix.lower()==".zip":
            with ZipFile(source) as archive:
                if "scan_meta.json" in archive.namelist():return True
                info=archive.getinfo('capture.json' if 'capture.json' in archive.namelist() else 'manifest.json')
                if info.file_size>30000000:return False
                raw=archive.read(info)
        elif source.name.lower() in ("capture.json","manifest.json") and source.stat().st_size<=30000000:raw=source.read_bytes()
        else:return False
        data=json.loads(raw.decode("utf-8-sig"))
        if isinstance(data,dict) and data.get("schema")=="roomvision.raw-stereo-clip.v1":
            return data.get("image_encoding")=="hevc_sbs_mp4" and (data.get("native_left",0) or data.get("native_right",0))!=0
        return isinstance(data,dict) and data.get("schema")=="rescene.stereo-panorama-sources.v2" and data.get("device")=="Quest"
    except (OSError,ValueError,KeyError,BadZipFile):return False
