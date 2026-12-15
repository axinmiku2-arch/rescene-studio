"""Construct an offline Quest catalog handoff without touching a headset."""
from pathlib import Path
import hashlib,zipfile,json,struct,os,math
def make(path,report,dest):
    path,dest=Path(path),Path(dest)
    info=report['metricPreview']
    if not (path.is_file() and not path.is_symlink() and 120<=path.stat().st_size<=64+96000*56):
        raise ValueError('invalid metric proxy size')
    data=path.read_bytes()
    sha=hashlib.sha256(data).hexdigest()
    magic,n,*h=struct.unpack_from('<8sI12fI',data)
    if (sha!=info['sha256'] or magic!=b'RSGS2\0\0\0' or n!=info['meshSplats'] or
        h[-1]!=1 or len(data)!=64+56*n or not all(math.isfinite(x) for x in h)):
        raise ValueError('invalid metric proxy proof')
    ident=sha[:32];parent='ReSceneStudioLink/returns/'+ident+'/'
    title=('3DGS' if report['neuralTraining'] else 'Geometry preview')+' · '+sha[:8]
    receipt=dict(schema='rescene.studio.return.v1',id=ident,kind='scan',title=title,layout='rgs2_metric',
                 calibrated=True,width=0,height=0,files=[dict(path='preview.rgs',size=len(data),sha256=sha)])
    body=json.dumps(receipt,ensure_ascii=False,separators=(',',':')).encode('utf8')
    if dest.exists():raise FileExistsError('offline archive already exists')
    tmp=dest.with_name(dest.name+'.partial')
    with zipfile.ZipFile(tmp,'x',compression=zipfile.ZIP_STORED) as z:
        z.writestr(parent+'preview.rgs',data);z.writestr(parent+'result.json',body)
    with zipfile.ZipFile(tmp) as z:
        if (z.testzip() is not None or hashlib.sha256(z.read(parent+'preview.rgs')).hexdigest()!=sha or
            json.loads(z.read(parent+'result.json'))!=receipt):raise ValueError('offline archive verification failed')
    tmp.rename(dest)
    return dict(file=dest.name,schema='rescene.studio.return.v1',kind='offline-catalog-entry',
                id=ident,sha256=hashlib.sha256(dest.read_bytes()).hexdigest(),sourceImagesIncluded=False,
                requiresExplicitCopy=True,headsetInstalled=False)
