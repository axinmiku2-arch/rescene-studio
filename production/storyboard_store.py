
"""Read-only indexed historical lookbook; never rewrites source notes or active shots."""
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path
import csv, hashlib, json, os, re, sqlite3, tempfile
from project_graph import _guard

BASE=Path(__file__).resolve().parent
SOURCE=Path(__file__).resolve().parent/"data"/"optional-storyboard"
DB=BASE/"data"/"cosmos-storyboard.sqlite3"
FIELDS={
 "visual_2d":"visual2d","vr_front":"vrFront","vr_sides_rear":"vrSidesRear",
 "attention_and_depth":"attentionAndDepth","shader_spec":"shaderSpec",
 "subtitles":"subtitles","backend":"backend","skills":"skills","vr_mode":"vrMode"}
REQUIRED=tuple(FIELDS)[:5]
SCHEMA="""
PRAGMA foreign_keys=ON;
PRAGMA user_version=1;
CREATE TABLE documents (
 id TEXT PRIMARY KEY, title TEXT NOT NULL, file_name TEXT NOT NULL,
 json_sha256 TEXT NOT NULL, csv_sha256 TEXT NOT NULL, total_frames INT NOT NULL,
 fps TEXT NOT NULL, imported_utc TEXT NOT NULL, provenance TEXT NOT NULL
);
CREATE TABLE shots (
 document_id TEXT NOT NULL REFERENCES documents(id), shot_id TEXT NOT NULL,
 ordinal INT NOT NULL, act TEXT NOT NULL, title TEXT NOT NULL, title_original TEXT NOT NULL,
 frame_first INT NOT NULL CHECK(frame_first>0), frame_last INT NOT NULL CHECK(frame_last>=frame_first),
 hero_frame INT NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL, duration REAL NOT NULL,
 PRIMARY KEY(document_id,shot_id),UNIQUE(document_id,ordinal)
);
CREATE INDEX shot_intervals ON shots(document_id,frame_first,frame_last);
CREATE TABLE visual_notes (
 document_id TEXT NOT NULL, shot_id TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL,
 PRIMARY KEY(document_id,shot_id,kind),
 FOREIGN KEY(document_id,shot_id) REFERENCES shots(document_id,shot_id)
);
CREATE INDEX notes_kind ON visual_notes(document_id,kind,shot_id);
"""
DOC="cosmos-historical-storyboard"
TITLE="《宇宙末日》VR360 全景迁移交接稿"
PROVENANCE="现存全案交接稿，作者未在文件内核实；非当前制片节点或已确认采用的渲染指令。"
def _data(source):
    p=_guard(source/"shots.json");q=_guard(source/"shots.csv")
    rb=p.read_bytes();cb=q.read_bytes()
    if len(rb)>2_000_000 or len(cb)>2_000_000:raise ValueError("历史拆片文件超出范围")
    data=json.loads(rb.decode("utf-8-sig"))
    table=list(csv.DictReader(cb.decode("utf-8-sig").splitlines(keepends=True)))
    rows=data["shots"]
    if data["total_frames"]!=42220 or data["shot_count"]!=143 or len(rows)!=143 or len(table)!=143:
        raise ValueError("历史拆片的总帧数或镜头数不符")
    if data["fps"]!="24000/1001" or Path(data["source_video"]).name!="01.宇宙末日_365220412.mp4":
        raise ValueError("历史交接稿不是已识别的《宇宙末日》原片")
    cursor=1
    for i,(row,csvrow) in enumerate(zip(rows,table),1):
        a,b=row["start_frame"],row["end_frame"]
        if (row["shot_id"]!=f"S{i:03d}" or row["index"]!=i or type(a) is not int or type(b) is not int or a!=cursor or b<a
            or row["frame_count"]!=b-a+1 or not a<=row["hero_frame"]<=b):
            raise ValueError("历史拆片帧范围不连续")
        for k in ("shot_id","start_frame","end_frame",*FIELDS):
            if str(row[k])!=csvrow[k]:raise ValueError(f"CSV 与 JSON 不一致：S{i:03d} {k}")
        if any(not row[k].strip() for k in REQUIRED):raise ValueError("历史镜头缺少画面字段")
        if any(not isinstance(row[k],str) or len(row[k])>12000 for k in FIELDS):raise ValueError("历史说明格式不正确")
        cursor=b+1
    if cursor!=42221:raise ValueError("拆片未覆盖完整原片")
    return data,hashlib.sha256(rb).hexdigest(),hashlib.sha256(cb).hexdigest()
def _db(path):
    con=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)
    con.row_factory=sqlite3.Row;con.execute("PRAGMA query_only=ON")
    return con
def import_handoff(source=SOURCE,path=DB):
    source=_guard(Path(source).absolute());path=_guard(Path(path).absolute())
    data,jsha,csha=_data(source)
    if path.is_file():
        with closing(_db(path)) as con:
            row=con.execute("SELECT json_sha256,csv_sha256 FROM documents WHERE id=?",(DOC,)).fetchone()
            if row and tuple(row)==(jsha,csha):
                stats=tuple(con.execute("SELECT count(*),min(frame_first),max(frame_last),sum(frame_last-frame_first+1) FROM shots WHERE document_id=?",(DOC,)).fetchone())
                notes=con.execute("SELECT count(*) FROM visual_notes WHERE document_id=?",(DOC,)).fetchone()[0]
                if con.execute("PRAGMA quick_check").fetchone()[0]=="ok" and stats==(143,1,42220,42220) and notes==143*len(FIELDS):
                    return {"shots":143,"totalFrames":42220,"notes":notes,"reused":True}
        raise ValueError("已有不同内容的拆片数据库，保留旧库；请指定新路径")
    path.parent.mkdir(exist_ok=True)
    fd,name=tempfile.mkstemp(prefix=".storyboard-",suffix=".sqlite3",dir=path.parent);os.close(fd)
    tmp=Path(name)
    try:
        with closing(sqlite3.connect(tmp)) as con:
            con.executescript(SCHEMA)
            with con:
                con.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?)",
                   (DOC,TITLE,"shots.json",jsha,csha,42220,data["fps"],datetime.now(timezone.utc).isoformat(),PROVENANCE))
                for i,v in enumerate(data["shots"],1):
                    ident=v["shot_id"]
                    con.execute("INSERT INTO shots VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (DOC,ident,i,v["act"],v["milestone_zh"],v["milestone_en"],v["start_frame"],
                       v["end_frame"],v["hero_frame"],v["start_tc"],v["end_tc"],v["duration_sec"]))
                    con.executemany("INSERT INTO visual_notes VALUES (?,?,?,?)",[(DOC,ident,k,v[src]) for src,k in FIELDS.items()])
            assert con.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
            assert not con.execute("PRAGMA foreign_key_check").fetchall()
            assert tuple(con.execute("SELECT count(*),min(frame_first),max(frame_last),sum(frame_last-frame_first+1) FROM shots").fetchone())==(143,1,42220,42220)
        os.link(tmp,path)
    finally:tmp.unlink(missing_ok=True)
    return {"shots":143,"totalFrames":42220,"notes":143*len(FIELDS),"reused":False}
def _headline(row):
    return {"shotId":row["shot_id"],"title":row["title"],"act":row["act"],"firstFrame":row["frame_first"],
       "lastFrame":row["frame_last"],"startTime":row["start_time"],"endTime":row["end_time"],
       "heroFrame":row["hero_frame"],"duration":row["duration"]}
def _query_notes(con,ident):
    return {r["kind"]:r["value"] for r in con.execute(
       "SELECT kind,value FROM visual_notes WHERE document_id=? AND shot_id=?",(DOC,ident))}
def search(query="",offset=0,limit=24,path=DB):
    if not isinstance(query,str) or len(query)>120 or type(offset) is not int or type(limit) is not int or offset<0 or not 1<=limit<=60:
        raise ValueError("检索条件无效")
    path=_guard(Path(path).absolute())
    empty={"available":False,"total":0,"overallCount":0,"items":[],"nextOffset":None}
    if not path.is_file():return empty
    with closing(_db(path)) as con:
        overall=con.execute("SELECT count(*) FROM shots WHERE document_id=?",(DOC,)).fetchone()[0]
        term=query.strip()
        match="""FROM shots s WHERE document_id=? AND (
            instr(lower(s.shot_id),lower(?)) OR instr(s.title,?) OR instr(s.act,?) OR
            EXISTS(SELECT 1 FROM visual_notes v WHERE v.document_id=s.document_id AND v.shot_id=s.shot_id
              AND instr(lower(v.value),lower(?))>0))"""
        args=(DOC,term,term,term,term)
        total=con.execute("SELECT count(*) "+match,args).fetchone()[0]
        rows=con.execute("SELECT s.* "+match+" ORDER BY s.ordinal LIMIT ? OFFSET ?",(*args,limit,offset)).fetchall()
        return {"available":True,"total":total,"overallCount":overall,"items":[_headline(x) for x in rows],
                "nextOffset":offset+limit if offset+limit<total else None,"provenance":PROVENANCE}
def shot(ident,path=DB):
    if not isinstance(ident,str) or not re.fullmatch(r"S[0-9]{3}",ident):raise ValueError("历史镜头编号无效")
    path=_guard(Path(path).absolute())
    if not path.is_file():raise ValueError("未安装历史拆片数据库")
    with closing(_db(path)) as con:
        row=con.execute("SELECT * FROM shots WHERE document_id=? AND shot_id=?",(DOC,ident)).fetchone()
        if not row:raise ValueError("没有该历史镜头")
        return {"shot":_headline(row)|_query_notes(con,ident),"provenance":PROVENANCE}
def intersects(a,b,path=DB):
    if type(a) is not int or type(b) is not int or not 1<=a<=b<=42220:
        return {"available":False,"overlaps":[],"note":"当前镜头没有可核对的历史原片范围。"}
    path=_guard(Path(path).absolute())
    if not path.is_file():return {"available":False,"overlaps":[],"note":"未安装历史拆片数据库。"}
    note="按原片帧号取交集。旧切点与现行节点可能不同；描述保留原文，不覆盖当前制片指令。"
    with closing(_db(path)) as con:
        found=[]
        for row in con.execute("SELECT * FROM shots WHERE document_id=? AND frame_first<=? AND frame_last>=? ORDER BY ordinal",(DOC,b,a)):
            x,y=row["frame_first"],row["frame_last"]
            l,r=max(a,x),min(b,y)
            rel="exact" if (a,b)==(x,y) else "historical-contained" if a<=x<=y<=b else "historical-covers" if x<=a<=b<=y else "partial"
            item=_headline(row)|_query_notes(con,row["shot_id"])
            found.append(item|{"overlapFirstFrame":l,"overlapLastFrame":r,"overlapFrames":r-l+1,"relationship":rel,"boundaryOnly":l==r and rel!="exact"})
    return {"available":True,"overlaps":found,"note":note,"matchedFrames":sum(r["overlapFrames"] for r in found),
            "sourceFirstFrame":a,"sourceLastFrame":b}
if __name__=="__main__":
    print(json.dumps(import_handoff(),ensure_ascii=False))
