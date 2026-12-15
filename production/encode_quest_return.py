"""Bounded helper for bundled (stdlib-only) Studio's stereo JPEG encoder."""
from pathlib import Path
import sys
from PIL import Image  # required to avoid recursive fallback
sys.path.insert(0,str(Path(__file__).resolve().parent))
from headset_link import JOB,PANORAMA_IMAGE_LIMIT,_panorama_zip
def main():
    _,path,ident,title,w,h=sys.argv
    dest=Path(path);size=[int(w),int(h)]
    if (not dest.is_absolute() or dest.exists() or not JOB.fullmatch(ident) or
            not 1<=len(title)<=80 or size not in ([2048,1024],[4096,2048])):
        raise ValueError("Invalid local encoder arguments")
    data=sys.stdin.buffer.read(PANORAMA_IMAGE_LIMIT+1)
    if not 1<=len(data)<=PANORAMA_IMAGE_LIMIT:raise ValueError("Invalid image length")
    _panorama_zip(data,size,dest,ident,title)
if __name__=="__main__":main()
