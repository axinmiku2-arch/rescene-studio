"""ReScene Studio Windows experience. Workflows execute through studio_core.py."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import base64
import datetime as dt
import io
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

HERE = Path(__file__).resolve().parent
CORE = HERE / "studio_core.py"
if not CORE.is_file():
    CORE = HERE.parent / "studio_core.py"
PYTHON = Path(sys.executable)
if PYTHON.name.lower() == "pythonw.exe":
    PYTHON = PYTHON.with_name("python.exe")
PREF = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "LINYANOS" / "ReScene Studio" / "ui.json"
BG, PANEL, TOOL, INPUT, FG, MUTED, ACCENT, SELECT = (
    "#0B0E13","#151D27","#202A36","#2B3948","#DCE8F2","#9AAEC0","#86A9C7","#587FAE"
)
GREEN, AMBER, RED = "#93C7B3", "#E5BA89", "#FFAEAD"
ZH, MONO = "Microsoft YaHei UI", "Consolas"
NAV = [
    ("stereo-video", "立体视频", "STEREO VIDEO", "#6F9CCB"),
    ("spatial-photo", "空间照片", "SPATIAL PHOTO", "#83B5AE"),
    ("panorama-photo", "全景照片", "PANORAMA PHOTO", "#A8B58E"),
    ("reconstruction", "三维重建", "RECONSTRUCTION", "#AC9CCB"),
    ("beyond-frame", "无界影像", "BEYOND FRAME", "#C7A37D"),
]
EXCHANGE = ("exchange","文件交付","EXCHANGE","#86A9C7")
WORKSPACE_NAV = [*NAV, EXCHANGE]
LIB_PAGE = 500
PHASE = {"queued":"排队","running":"运行中","done":"完成","failed":"失败",
         "cancelled":"已取消","interrupted":"中断","preview":"仅预览"}
PHOTO = {".jpg",".jpeg",".jfif",".png",".webp",".bmp",".tif",".tiff",".gif",".exr"}
VIDEO = {".mp4",".mov",".mkv",".webm",".avi",".m4v",".ts",".mts",".wmv"}
MEDIA = PHOTO | VIDEO
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

def env():
    return dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1")

def read_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)

def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".ui-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def clean_name(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" .")[:70]
    if not s or s.split(".",1)[0].upper() in {
        "CON","PRN","AUX","NUL",*(f"COM{i}" for i in range(1,10)),*(f"LPT{i}" for i in range(1,10))
    }:
        raise ValueError("请输入可用的 Windows 项目名称。")
    return s

def new_project(parent, name, workflow, quality="均衡"):
    base = (parent / clean_name(name)).absolute()
    base.mkdir(parents=True, exist_ok=False)
    for sub in ("sources", "workflows", "assets", "scenes", "previews", "checkpoints", "exports", "logs"):
        (base / sub).mkdir()
    p = base / "project.json"
    d = dict(schema="rescene.studio.project", version=1, title=name, workflow=workflow,
             quality=quality, assets=[], jobs=[], presets={})
    atomic(p, d)
    return p

def human_size(n):
    if n is None:
        return ""
    for suf in ("B","KiB","MiB","GiB","TiB"):
        if n < 1024 or suf == "TiB":
            return f"{n:,.1f} {suf}" if suf != "B" else f"{n:,.0f} B"
        n /= 1024

def setup(root):
    root.configure(bg=BG)
    root.option_add("*Font", (ZH, 10))
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure(".", background=PANEL, foreground=FG, bordercolor=INPUT, font=(ZH,10))
    st.configure("TFrame", background=PANEL)
    st.configure("TEntry", fieldbackground=INPUT, foreground=FG, insertcolor=FG, padding=6)
    st.configure("TCombobox", fieldbackground=INPUT, foreground=FG, arrowcolor=FG, padding=5)
    st.map("TCombobox", fieldbackground=[("readonly",INPUT)], foreground=[("readonly", FG)])
    root.option_add("*TCombobox*Listbox.background", PANEL)
    root.option_add("*TCombobox*Listbox.foreground", FG)
    st.configure("TButton", background=TOOL, foreground=FG, focuscolor=ACCENT, padding=(10,6))
    st.map("TButton", background=[("active",INPUT),("pressed",SELECT)],
           foreground=[("disabled",MUTED)])
    st.configure("Primary.TButton", background=SELECT, foreground="#FFFFFF")
    st.map("Primary.TButton", background=[("active","#456E9D"),("pressed","#375886")])
    st.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG, rowheight=30)
    st.configure("Treeview.Heading", background=TOOL, foreground=FG, padding=5)
    st.map("Treeview", background=[("selected",SELECT)], foreground=[("selected","#FFFFFF")])
    st.configure("TNotebook", background=BG, borderwidth=0)
    st.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(13,6))
    st.map("TNotebook.Tab", background=[("selected",TOOL)], foreground=[("selected",FG)])
    st.configure("Sash", sashthickness=5, background=BG)
    st.configure("TScrollbar", troughcolor=PANEL, background=INPUT, arrowcolor=FG)

def label(parent, text="", *, size=10, color=FG, bg=PANEL, bold=False, **kw):
    return tk.Label(parent, text=text, font=(ZH,size,"bold" if bold else "normal"),
                    bg=bg, fg=color, anchor="w", **kw)

def frame(parent, bg=PANEL):
    return tk.Frame(parent, bg=bg, bd=0, highlightthickness=0)

def button(parent, text, go, primary=False, **kw):
    return ttk.Button(parent,text=text,command=go,style="Primary.TButton" if primary else "TButton",**kw)

def pane_tree(parent, columns, headings, widths):
    body = frame(parent)
    tv = ttk.Treeview(body, columns=columns, show="headings", selectmode="browse")
    for k, h, w in zip(columns, headings, widths):
        tv.heading(k, text=h, anchor="w")
        tv.column(k, width=w, minwidth=45, anchor="w", stretch=k==columns[0])
    scroll = ttk.Scrollbar(body,orient="vertical", command=tv.yview)
    tv.configure(yscrollcommand=scroll.set)
    tv.pack(side="left",fill="both",expand=True)
    scroll.pack(side="right",fill="y")
    body.pack(fill="both",expand=True)
    return tv

class Studio:
    def __init__(self, root, testing=False):
        self.root = root
        self.testing = testing
        self.root.title("ReScene Studio  |  LINYANOS")
        self.root.geometry("1360x900")
        self.root.minsize(1050,710)
        setup(root)
        try:
            self.pref = read_json(PREF) if not testing else {}
        except (OSError, ValueError):
            self.pref = {}
        self.events = queue.Queue()
        self.catalog = []
        self.meta = {}
        self.catalog_ready = False
        self.library = {"projects":[],"assets":[]}
        self.library_req = 0
        self.library_offset = 0
        self.preview_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="Preview")
        self.preview_futures = []
        self.path = None
        self.project = None
        self.workflow = "stereo-video"
        self.nav_selected = "stereo-video"
        self.assets = {}
        self.asset_path = None
        self.compare_result = None
        self.job_busy = None
        self.do_queue = False
        self.options = {}
        self.output_var = tk.StringVar()
        self.status = tk.StringVar(value="正在检查工作流…" if not testing else "本地自检")
        self.mode = tk.StringVar(value="引导")
        self.preview_message = tk.StringVar(value="导入媒体开始预览")
        self.preview_time = tk.StringVar(value="0")
        self.preview_seek = tk.BooleanVar(value=False)
        self.current_view = None
        self.preview_token = 0
        self.preview_img = {}
        self.preview_sources = {}
        self.preview_pending = None
        self.fullscreen = False
        self.view_split = None
        self.view_bottom = None
        self.settings_lib = None
        self.active_log_id = None
        self.ui_dir = self.pref.get("workspace", str(Path.home() / "Documents" / "ReScene Projects"))
        self._menus()
        self._status_bar()
        self.container = frame(root,BG)
        self.container.pack(fill="both",expand=True)
        self.dashboard()
        self._bind()
        root.protocol("WM_DELETE_WINDOW", self.close)
        if not testing:
            root.after(28,self.pump)
            self.load_catalog()
            self.load_library()

    def _menus(self):
        self.menu = tk.Menu(self.root)
        def group(title, values):
            m = tk.Menu(self.menu,tearoff=False)
            for title2, cmd, key in values:
                if title2=="":
                    m.add_separator()
                else:
                    m.add_command(label=title2,command=cmd,accelerator=key)
            self.menu.add_cascade(label=title, menu=m)
        group("文件", [
            ("新建项目",self.create,"Ctrl+N"), ("打开项目",self.open,"Ctrl+O"),
            ("保存项目",self.save,"Ctrl+S"), ("",None,""),
            ("导入素材",self.import_files,"Ctrl+I"), ("导入采集文件夹",self.import_folder,""),
            ("",None,""), ("返回项目管理器",self.dashboard,""), ("退出",self.close,"")])
        group("视图", [("全屏",self.toggle_fullscreen,"F11"),("打开现有作品库",self.library_window,""),
                      ("文件交付工作区",lambda:self.select_nav("exchange"),""),
                      ("",None,""),("打开项目目录",self.open_project_folder,"")])
        group("工作流", [("运行当前设置",lambda:self.enqueue(True),"Ctrl+Enter"),
                       ("加入队列",lambda:self.enqueue(False),"Ctrl+Shift+Enter"),
                       ("启动队列",self.run_queue,""),("保存当前预设",self.save_preset,""),
                       ("工作流与模型就绪状态",self.model_window,"")])
        group("工具", [("AI 规划 / 外部 Agent",self.ai_assistant,""),("检查工作流",self.load_catalog,""),("打开当前媒体",lambda:self.open_path(self.asset_path),""),
                     ("打开当前结果",lambda:self.open_path(self.compare_result),"")])
        group("帮助", [("关于 ReScene Studio",self.about,"")])
        self.root.config(menu=self.menu)

    def _bind(self):
        def bind(key, fn):
            self.root.bind(key, lambda _: (fn(), "break")[1])
        for k, fn in (("<Control-n>", self.create),("<Control-o>",self.open),
                      ("<Control-s>",self.save),("<Control-i>",self.import_files),
                      ("<Control-Return>",lambda:self.enqueue(True)),
                      ("<Control-Shift-Return>",lambda:self.enqueue(False)),
                      ("<F11>",self.toggle_fullscreen)):
            bind(k,fn)

    def _status_bar(self):
        bar=frame(self.root,TOOL)
        bar.pack(side="bottom",fill="x")
        label(bar, "◇  LINYANOS", color=ACCENT, bg=TOOL,bold=True).pack(side="left",padx=16,pady=5)
        label(bar,textvariable=self.status,bg=TOOL).pack(side="left",padx=9)
        self.devices = label(bar, "PICO  ·  未检测", color=MUTED,bg=TOOL)
        self.devices.pack(side="right",padx=14)
        self.running_badge = label(bar, "计算  ·  空闲", color=MUTED,bg=TOOL)
        self.running_badge.pack(side="right",padx=8)

    def reset(self,view):
        self.current_view=view
        self.preview_token+=1
        self.preview_img.clear()
        self.preview_sources.clear()
        self.preview_pending=None
        for f in self.preview_futures:f.cancel()
        self.preview_futures.clear()
        for w in self.container.winfo_children():
            w.destroy()

    def dashboard(self):
        self.reset("home")
        outer=frame(self.container,BG)
        outer.pack(fill="both",expand=True,padx=44,pady=(30,20))
        label(outer,"LINYANOS    /    SPATIAL FORGE",color=ACCENT,bg=BG,bold=True).pack(anchor="w")
        label(outer,"ReScene Studio",size=35,bg=BG,bold=True).pack(anchor="w",pady=(14,0))
        label(outer,"空间媒体工作站   ·   Beyond the Frame.",size=14,color=MUTED,bg=BG).pack(anchor="w",pady=(5,23))
        act=frame(outer,BG)
        act.pack(fill="x",pady=(0,24))
        for txt,cmd,pr in (("＋  新建项目",self.create,True),("打开项目",self.open,False),
                           ("已有作品库",self.library_window,False),("模型与工作流",self.model_window,False),
                           ("AI 规划",self.ai_assistant,False)):
            button(act,txt,cmd,pr).pack(side="left",padx=(0,10))
        if self.project:
            button(act,"回到当前工作区",self.workspace).pack(side="right")
        panels=ttk.Panedwindow(outer,orient="horizontal")
        panels.pack(fill="both",expand=True)
        recent=frame(panels)
        right=frame(panels)
        panels.add(recent,weight=3)
        panels.add(right,weight=2)
        label(recent,"最近项目",size=14,bold=True).pack(fill="x",padx=15,pady=13)
        self.recent_tree=pane_tree(recent,("name","path"),("项目","位置"),(245,320))
        for i,s in enumerate(self.pref.get("recent",[])):
            p=Path(s)
            try: title=read_json(p).get("title") or p.parent.name
            except (OSError, ValueError): title=p.parent.name
            self.recent_tree.insert("","end",iid=str(i),values=(title if p.is_file() else f"{title}（文件不在）",str(p)))
        def chosen(_=None):
            ids=self.recent_tree.selection()
            if ids:
                self.enter_project(Path(self.recent_tree.item(ids[0],"values")[1]))
        self.recent_tree.bind("<Double-1>",chosen)
        self.recent_tree.bind("<Return>",chosen)
        label(right,"现有作品  /  项目资产库",size=14,bold=True).pack(fill="x",padx=15,pady=13)
        self.dashboard_lib=pane_tree(right,("title","count"),("作品","已编目"),(230,80))
        self.dashboard_lib.bind("<Double-1>",lambda _: self.library_window(self.selected_dashboard_lib()))
        self.dashboard_lib.bind("<Return>",lambda _: self.library_window(self.selected_dashboard_lib()))
        self.dashboard_library()
        caption=label(outer,self.catalog_text(),color=MUTED,bg=BG)
        self.dashboard_catalog_label=caption
        caption.pack(anchor="w",pady=(14,0))

    def selected_dashboard_lib(self):
        q=self.dashboard_lib.selection() if self.widget_alive("dashboard_lib") else ()
        return q[0] if q else None

    def dashboard_library(self):
        if not self.widget_alive("dashboard_lib"):
            return
        t=self.dashboard_lib
        t.delete(*t.get_children())
        for p in self.library.get("projects",[]):
            t.insert("","end",iid=p["id"],values=(p.get("title",p["id"]),p.get("asset_count",0)))

    def catalog_text(self):
        if not self.catalog_ready:
            return "本地工作流  ·  等待检查"
        n = sum(w.get("availability")=="ready" for w in self.catalog)
        return f"本地工作流  ·  {n} 条就绪 / {len(self.catalog)} 条已登记    |    缺失依赖不阻塞项目浏览"

    def dialog(self,title,width=530,height=300):
        t=tk.Toplevel(self.root)
        t.configure(bg=PANEL)
        t.title(title+"  ·  ReScene Studio")
        t.transient(self.root)
        t.geometry(f"{width}x{height}+{max(0,self.root.winfo_x()+80)}+{max(0,self.root.winfo_y()+80)}")
        t.bind("<Escape>",lambda _: t.destroy())
        return t

    def create(self):
        t=self.dialog("新建项目",600,340)
        box=frame(t); box.pack(fill="both",expand=True,padx=22,pady=18)
        label(box,"新建项目",size=17,bold=True).pack(fill="x",pady=(0,15))
        name=tk.StringVar(value="未命名项目")
        folder=tk.StringVar(value=self.ui_dir)
        template=tk.StringVar(value="通用")
        quality=tk.StringVar(value="均衡")
        rows=frame(box);rows.pack(fill="x")
        rows.columnconfigure(1,weight=1)
        for i, txt in enumerate(("项目名称","保存位置","项目模板","输出质量")):
            label(rows,txt).grid(row=i,column=0,sticky="w",padx=(0,14),pady=5)
        e=ttk.Entry(rows,textvariable=name)
        e.grid(row=0,column=1,columnspan=2,sticky="ew",pady=5)
        ttk.Entry(rows,textvariable=folder).grid(row=1,column=1,sticky="ew",pady=5)
        def browse():
            f=filedialog.askdirectory(parent=t,initialdir=folder.get() if Path(folder.get()).is_dir() else str(Path.home()))
            if f: folder.set(f)
        button(rows,"选择…",browse).grid(row=1,column=2,padx=(7,0))
        templates=["通用", *[x[1] for x in NAV]]
        ttk.Combobox(rows,textvariable=template,values=templates,state="readonly").grid(row=2,column=1,sticky="ew",pady=5)
        ttk.Combobox(rows,textvariable=quality,values=["快速","均衡","高质量"],state="readonly").grid(row=3,column=1,sticky="ew",pady=5)
        def accept():
            try:
                parent=Path(folder.get()).expanduser()
                if not folder.get().strip(): raise ValueError("请选择项目保存位置。")
                parent.mkdir(parents=True,exist_ok=True)
                p=new_project(parent,name.get().strip(),dict((x[1],x[0]) for x in NAV).get(template.get(),"stereo-video"),quality.get())
                self.ui_dir=str(parent)
                self.pref["workspace"]=self.ui_dir
                t.destroy()
                self.enter_project(p)
            except (OSError,ValueError) as ex:
                messagebox.showerror("未能创建项目",str(ex),parent=t)
        b=frame(box);b.pack(fill="x",pady=(16,0))
        button(b,"创建并打开",accept,True).pack(side="right")
        button(b,"取消",t.destroy).pack(side="right",padx=6)
        t.bind("<Return>",lambda _: accept())
        t.grab_set()
        e.focus_set()
        e.selection_range(0,"end")

    def open(self):
        f=filedialog.askopenfilename(parent=self.root,title="打开 ReScene Studio 项目",
            filetypes=[("Studio 项目","project.json"),("JSON","*.json")])
        if f: self.enter_project(Path(f))

    def enter_project(self,p):
        try:
            p=p.resolve(strict=True)
            if self.job_busy is not None:
                if self.path==p:
                    self.workspace()
                    return
                raise ValueError("请等待当前项目的运行任务结束后再切换。")
            data=read_json(p)
            if not isinstance(data,dict) or data.get("schema")!="rescene.studio.project" or data.get("version")!=1:
                raise ValueError("这不是受支持的 ReScene Studio 项目。")
            if self.path!=p or self.job_busy is None:
                for j in data.get("jobs",[]):
                    if j.get("state")=="running":
                        j["state"]="interrupted"
            self.path=p
            self.project=data
            self.asset_path=None
            self.compare_result=None
            self.workflow=data.get("workflow","stereo-video")
            rec=self.pref.setdefault("recent",[])
            self.pref["recent"]=[str(p),*[x for x in rec if str(p).lower()!=x.lower()]][:30]
            self.save_prefs()
            self.workspace()
            self.save(quiet=True)
            self.status.set(f"已打开：{data.get('title',p.parent.name)}")
        except (OSError, ValueError, TypeError) as ex:
            messagebox.showerror("打开项目失败",str(ex),parent=self.root)

    def save_prefs(self):
        if not self.testing:
            try:
                atomic(PREF,self.pref)
            except OSError:
                pass

    def save(self,quiet=False):
        if not self.project:
            return
        try:
            atomic(self.path,self.project)
            if not quiet: self.status.set("项目已保存")
        except OSError as ex:
            self.status.set(f"不能保存项目：{ex}")
            if not quiet: messagebox.showerror("保存失败",str(ex),parent=self.root)

    def workspace(self):
        if not self.project: return
        self.reset("work")
        title=frame(self.container,BG); title.pack(fill="x",padx=14,pady=(12,4))
        button(title,"‹  项目管理器",self.dashboard).pack(side="left",padx=(0,13))
        label(title,self.project["title"],size=14,bg=BG,bold=True).pack(side="left")
        button(title,"已有作品库",self.library_window).pack(side="right",padx=(6,0))
        button(title,"模型中心",self.model_window).pack(side="right",padx=(6,0))
        button(title,"AI 规划",self.ai_assistant).pack(side="right",padx=(6,0))
        nav=frame(self.container,TOOL); nav.pack(fill="x",padx=14,pady=(3,8))
        self.tabs={}
        for i,(wid,cn,en,accent) in enumerate(NAV):
            tab=frame(nav,TOOL)
            tab.pack(side="left",padx=(11,4),pady=(5,0),fill="y")
            b=tk.Button(tab,text=f"{cn}  /  {en}",bg=TOOL,fg=FG,activebackground=INPUT,
                        activeforeground=FG,bd=0,highlightthickness=1,highlightcolor=ACCENT,
                        highlightbackground=TOOL,takefocus=True,font=(ZH,9),padx=6,pady=7,
                        command=lambda wid=wid:self.select_nav(wid))
            b.pack(fill="x")
            strip=tk.Frame(tab,bg=TOOL,height=2);strip.pack(fill="x")
            self.tabs[wid]=(b,strip,accent)
        mode=ttk.Combobox(nav,textvariable=self.mode,values=("引导","高级"),state="readonly",width=6)
        mode.pack(side="right",padx=9,pady=5)
        mode.bind("<<ComboboxSelected>>",lambda _:self.inspector())
        vertical=ttk.Panedwindow(self.container,orient="vertical")
        vertical.pack(fill="both",expand=True,padx=14,pady=(0,8))
        upper=ttk.Panedwindow(vertical,orient="horizontal")
        lower=frame(vertical)
        vertical.add(upper,weight=4)
        vertical.add(lower,weight=1)
        left=frame(upper);center=frame(upper);right=frame(upper)
        upper.add(left,weight=0); upper.add(center,weight=1); upper.add(right,weight=0)
        left.config(width=230);right.config(width=310)
        self.root.after(130,lambda:self.set_sashes(upper,vertical))
        assets_bar=frame(left,TOOL);assets_bar.pack(fill="x")
        label(assets_bar,"项目资产",bg=TOOL,bold=True).pack(side="left",padx=12,pady=8)
        button(assets_bar,"＋ 素材",self.import_files).pack(side="right",padx=6,pady=3)
        body=frame(left);body.pack(fill="both",expand=True)
        self.asset_tree=pane_tree(body,("asset","type"),("素材","类型"),(160,56))
        self.asset_tree.bind("<<TreeviewSelect>>",self.on_asset)
        self.asset_tree.bind("<Double-1>",lambda _: self.open_path(self.asset_path))
        asset_tools=frame(left);asset_tools.pack(fill="x",pady=4,padx=5)
        button(asset_tools,"导入文件夹",self.import_folder).pack(side="left")
        button(asset_tools,"重新链接",self.relink).pack(side="right")
        self.preview_area(center)
        self.inspector_outer=right
        self.bottom(lower)
        self.populate_assets()
        self.select_nav(self.workflow,save=False)
        self.refresh_jobs()
        self.refresh_compare()

    def set_sashes(self,upper,vert):
        if not upper.winfo_exists():
            return
        w,h=upper.winfo_width(),vert.winfo_height()
        if w>850 and h>450:
            upper.sashpos(0,234)
            upper.sashpos(1,w-313)
            vert.sashpos(0,h-max(192,min(236,h//3)))

    def select_nav(self,wid,save=True):
        if not self.project:
            self.status.set("先打开项目，再进入工作区。")
            return
        if self.current_view!="work":
            self.workflow=wid
            self.workspace()
            return
        visible={x[0] for x in WORKSPACE_NAV}
        if wid not in visible:
            item=next((x for x in self.catalog if x["id"]==wid),{})
            wid=self.category(item) or "stereo-video"
        self.nav_selected=wid
        self.workflow=wid
        if save:
            self.project["workflow"]=wid
            self.save(quiet=True)
        if self.current_view=="work":
            for k,(b,line,accent) in self.tabs.items():
                line.configure(bg=accent if k==wid else TOOL)
                b.configure(fg=accent if k==wid else MUTED)
            self.inspector()

    def category(self,w):
        s=w.get("category") or w.get("group") or w.get("id","")
        name=str(s).lower()
        if name in {x[0] for x in WORKSPACE_NAV}:return name
        if "exchange" in name or "deliver" in name or "theatre-package" in name:return "exchange"
        if any(x in name for x in ("beyond","360-video","panorama-video","cosmos","immersive")):return "beyond-frame"
        if any(x in name for x in ("gaussian","reconstruction","splat","brush","3dgs","point-cloud")):return "reconstruction"
        if any(x in name for x in ("pano","panorama","stitch")):return "panorama-photo"
        if any(x in name for x in ("photo","still","image","da3")):return "spatial-photo"
        return "stereo-video"

    def inspector(self):
        if self.current_view!="work":return
        outer=self.inspector_outer
        for q in outer.winfo_children(): q.destroy()
        heading=frame(outer,TOOL);heading.pack(fill="x")
        label(heading,"属性检查器",bold=True,bg=TOOL).pack(fill="x",padx=12,pady=8)
        area=frame(outer); area.pack(fill="both",expand=True)
        cvs=tk.Canvas(area,bg=PANEL,highlightthickness=0)
        self.inspector_canvas=cvs
        s=ttk.Scrollbar(area,orient="vertical",command=cvs.yview)
        cvs.configure(yscrollcommand=s.set)
        s.pack(side="right",fill="y");cvs.pack(side="left",fill="both",expand=True)
        col=frame(cvs);slot=cvs.create_window((0,0),window=col,anchor="nw")
        col.bind("<Configure>",lambda _: cvs.configure(scrollregion=cvs.bbox("all")))
        cvs.bind("<Configure>",lambda e: cvs.itemconfig(slot,width=e.width))
        cvs.bind("<MouseWheel>",lambda e: cvs.yview_scroll(-1 if e.delta>0 else 1,"units"))
        row=next(x for x in WORKSPACE_NAV if x[0]==self.nav_selected)
        label(col,row[2],size=9,color=row[3],bold=True).pack(fill="x",padx=12,pady=(13,1))
        label(col,row[1],size=15,bold=True).pack(fill="x",padx=12,pady=(0,9))
        matches=[x for x in self.catalog if self.category(x)==self.nav_selected]
        self.matching=matches
        if not matches:
            txt="正在检查本地计算环境…" if not self.catalog_ready else "尚未登记可调用的此类工作流。"
            label(col,txt,color=MUTED,wraplength=256,justify="left").pack(fill="x",padx=12,pady=10)
            button(col,"重新检查",self.load_catalog).pack(anchor="w",padx=12)
            self.current_workflow=None
            return
        match_var=tk.StringVar()
        combo=ttk.Combobox(col,textvariable=match_var,
            values=[f"{m.get('title',m['id'])}  [{m['id']}]" for m in matches],state="readonly")
        combo.pack(fill="x",padx=12,pady=(0,7))
        selected=self.project.setdefault("selected",{}).get(self.nav_selected)
        combo.current(next((i for i,x in enumerate(matches) if x["id"]==selected),
                           next((i for i,x in enumerate(matches) if x.get("availability")=="ready"),0)))
        def changed(_=None):
            w=matches[max(0,combo.current())]
            self.project["selected"][self.nav_selected]=w["id"]
            self.save(quiet=True)
            self.option_panel(panel,w)
        combo.bind("<<ComboboxSelected>>",changed)
        panel=frame(col);panel.pack(fill="x")
        self.option_panel(panel,matches[combo.current()])

    def option_panel(self,panel,w):
        for t in panel.winfo_children():t.destroy()
        self.current_workflow=w
        state=w.get("availability","missing")
        state_text={"ready":"就绪","missing":"依赖未就绪","experimental":"实验性（未验收）"}.get(state,str(state))
        outer=f"●   {state_text}   /   {w['id']}"
        label(panel,outer,color=GREEN if state=="ready" else AMBER,wraplength=255).pack(fill="x",padx=12,pady=3)
        for k,col in (("description",FG),("detail",MUTED)):
            data=w.get(k)
            if data:
                label(panel,str(data),color=col,wraplength=258,justify="left").pack(fill="x",padx=12,pady=(1,8))
        label(panel,"01  输入素材",bold=True).pack(fill="x",padx=12,pady=(10,3))
        label(panel,{ "file":"选择左侧素材 • 本工作流输入文件",
                     "folder":"选择左侧素材 • 本工作流输入文件夹",
                     "directory":"选择左侧素材 • 本工作流输入文件夹"}.get(w.get("input_kind"),"选择左侧项目素材"),
              color=MUTED,wraplength=250).pack(fill="x",padx=12)
        label(panel,"02  处理参数",bold=True).pack(fill="x",padx=12,pady=(10,3))
        self.options={}
        saved=self.project.get("presets",{}).get(w["id"],{})
        fields=w.get("fields",[]) or []
        if isinstance(fields,dict):
            fields=[dict(v,key=k) if isinstance(v,dict) else {"key":k,"default":v} for k,v in fields.items()]
        for d in fields:
            if not isinstance(d,dict):continue
            key=d.get("key",d.get("id",d.get("name")))
            if not isinstance(key,str) or not key or "=" in key:continue
            if self.mode.get()!="高级" and d.get("advanced"):continue
            value=saved.get(key,d.get("default",""))
            options=d.get("choices") or d.get("enum") or []
            var=tk.StringVar(value="" if value is None else str(value).lower() if isinstance(value,bool) else str(value))
            label(panel,str(d.get("label",key)),color=MUTED).pack(fill="x",padx=12,pady=(6,2))
            if isinstance(options,dict): options=list(options)
            if options or d.get("type") in ("bool","boolean"):
                if not options: options=["true","false"]
                vals=[str(x.get("value",x.get("id",""))) if isinstance(x,dict) else str(x) for x in options]
                ttk.Combobox(panel,textvariable=var,values=vals,state="readonly").pack(fill="x",padx=12)
            else:
                ttk.Entry(panel,textvariable=var).pack(fill="x",padx=12)
            if d.get("help") and self.mode.get()=="高级":
                label(panel,str(d["help"]),color=MUTED,wraplength=250,justify="left",size=9).pack(fill="x",padx=12,pady=(1,3))
            self.options[key]=var
        if not self.options:
            label(panel,"当前使用工作流默认参数。",color=MUTED).pack(fill="x",padx=12)
        label(panel,"03  结果路径",bold=True).pack(fill="x",padx=12,pady=(12,3))
        self.output_var.set("")
        ttk.Entry(panel,textvariable=self.output_var).pack(fill="x",padx=12,pady=(0,3))
        label(panel,"留空则在项目目录自动生成新路径，不覆盖旧结果。",color=MUTED,wraplength=258,justify="left").pack(fill="x",padx=12)
        row=frame(panel);row.pack(fill="x",padx=12,pady=(5,8))
        button(row,"选择路径…",self.choose_output).pack(side="left")
        button(row,"存预设",self.save_preset).pack(side="right")
        action=frame(panel);action.pack(fill="x",padx=12,pady=(0,12))
        ready=state in ("ready","experimental")
        pri=button(action,"运行处理",lambda:self.enqueue(True),True)
        pri.pack(side="left",fill="x",expand=True,padx=(0,5))
        plus=button(action,"加入队列",lambda:self.enqueue(False));plus.pack(side="right",fill="x",expand=True)
        if not ready:
            pri.state(["disabled"])
            plus.state(["disabled"])

    def save_preset(self):
        w=getattr(self,"current_workflow",None)
        if self.project and w:
            old=self.project.setdefault("presets",{}).setdefault(w["id"],{})
            old.update({k:v.get() for k,v in self.options.items()})
            self.save(quiet=True); self.status.set("已保存当前工作流参数预设")

    def import_files(self):
        if not self.project:
            self.status.set("先创建或打开项目，再导入媒体。")
            return
        q=filedialog.askopenfilenames(parent=self.root,title="导入原始素材（保留原文件）",
            filetypes=[("常用媒体","*.mp4 *.mov *.mkv *.webm *.jpg *.jpeg *.png *.webp *.tif *.ply *.splat *.zip *.json"),("全部文件","*.*")])
        if q:self.add_assets(q)

    def import_folder(self):
        if not self.project:return
        p=filedialog.askdirectory(parent=self.root,title="导入采集包或素材文件夹")
        if p:self.add_assets([p])

    def add_assets(self,paths):
        if not self.project:return
        added=0; selected=None
        assets=self.project.setdefault("assets",[])
        for q in paths:
            try:
                p=Path(q).resolve(strict=True)
            except OSError:continue
            a=next((a for a in assets if os.path.normcase(a["path"])==os.path.normcase(str(p))),None)
            if not a:
                a=dict(id=uuid.uuid4().hex, name=p.name, path=str(p), kind="folder" if p.is_dir() else "file")
                assets.append(a);added+=1
            selected=a
        self.save(quiet=True)
        if self.current_view!="work": self.workspace()
        self.populate_assets()
        if selected:
            self.asset_tree.selection_set(selected["id"])
            self.asset_tree.see(selected["id"])
            self.on_asset()
        self.status.set(f"已导入 {added} 项引用，原始素材未移动或覆盖。")

    def populate_assets(self):
        if not self.widget_alive("asset_tree"):return
        t=self.asset_tree
        t.delete(*t.get_children())
        self.assets={}
        for a in self.project.get("assets",[]):
            p=Path(a["path"]); self.assets[a["id"]]=a
            typ="文件夹" if a.get("kind")=="folder" else p.suffix.lstrip(".").upper() or "文件"
            if not p.exists():typ="缺失"
            t.insert("","end",iid=a["id"],values=(a.get("name",p.name),typ))
        if self.asset_path:
            a=next((a for a in self.assets.values() if a["path"]==str(self.asset_path)),None)
            if a:t.selection_set(a["id"])

    def on_asset(self,_=None):
        s=self.asset_tree.selection()
        if not s:
            return
        a=self.assets.get(s[0])
        if not a:return
        p=Path(a["path"])
        changed=p!=self.asset_path
        self.asset_path=p
        self.status.set(p.name if p.exists() else "找不到此素材，请点击「重新链接」。")
        if changed:self.refresh_compare()

    def relink(self):
        if not self.widget_alive("asset_tree") or not self.asset_tree.selection():return
        i=self.asset_tree.selection()[0]; a=self.assets[i]
        old=Path(a["path"])
        if a.get("kind")=="folder":fresh=filedialog.askdirectory(parent=self.root,title="选择采集包的新位置")
        else:fresh=filedialog.askopenfilename(parent=self.root,title="选择素材的新位置")
        if fresh and Path(fresh).exists():
            a.update(path=str(Path(fresh).resolve()),name=Path(fresh).name)
            self.asset_path=Path(a["path"])
            self.save(quiet=True);self.populate_assets();self.refresh_compare()

    def set_stereo_pano_review(self,mode):
        self.stereo_pano_mode.set(mode)
        self.compare_tabs.set("结果")
        self.refresh_compare()

    def preview_area(self,parent):
        bar=frame(parent,TOOL);bar.pack(fill="x")
        label(bar,"媒体检查   /   PREVIEW",bg=TOOL,bold=True).pack(side="left",padx=12,pady=8)
        self.compare_tabs=tk.StringVar(value="源")
        for title, val in (("对比","对比"),("结果","结果"),("源媒体","源")):
            button(bar,title,lambda val=val:self.set_compare(val)).pack(side="right",padx=(0,6),pady=3)
        self.stereo_pano_mode=tk.StringVar(value="pair")
        self.stereo_pano_bar=frame(parent,TOOL)
        label(self.stereo_pano_bar,"双目全景审片",bg=TOOL,bold=True).pack(side="left",padx=12)
        for lab,key in (("左右眼对照","pair"),("覆盖缺口","coverage"),("接缝诊断","seams")):
            button(self.stereo_pano_bar,lab,lambda key=key:self.set_stereo_pano_review(key)).pack(side="left",padx=3,pady=3)
        button(self.stereo_pano_bar,"质量报告",self.open_panorama_quality_report).pack(side="right",padx=6)
        self.preview_canvas=tk.Canvas(parent,bg="#090C12",highlightthickness=0,bd=0)
        self.preview_canvas.pack(fill="both",expand=True)
        self.preview_canvas.bind("<Configure>",self.resize_preview)
        ctrl=frame(parent);ctrl.pack(fill="x",padx=8,pady=(4,6))
        label(ctrl,"取帧（秒）",color=MUTED).pack(side="left",padx=(0,5))
        seek=ttk.Entry(ctrl,textvariable=self.preview_time,width=7)
        seek.pack(side="left")
        seek.bind("<Return>",lambda _:self.refresh_compare())
        button(ctrl,"更新预览",self.refresh_compare).pack(side="left",padx=6)
        button(ctrl,"打开原文件",lambda:self.open_path(self.asset_path)).pack(side="right")
        button(ctrl,"打开结果",lambda:self.open_path(self.compare_result)).pack(side="right",padx=6)
        self.preview_detail=label(parent,"未选择素材",color=MUTED,justify="left")
        self.preview_detail.pack(fill="x",padx=10,pady=(1,5))

    def set_compare(self,val):
        self.compare_tabs.set(val)
        self.refresh_compare()

    def resize_preview(self,_=None):
        if self.preview_pending is not None:
            self.root.after_cancel(self.preview_pending)
        self.preview_pending=self.root.after(230,self.refresh_compare)

    def candidate(self,p):
        if not p:return None
        p=Path(p)
        if p.is_file(): return p if p.suffix.lower() in MEDIA else None
        if p.is_dir():
            try:
                files=[x for tree in (p,p/"exports",p/"preview",p/"previews",p/"exports"/"stereo") if tree.is_dir()
                       for x in tree.iterdir() if x.is_file() and x.suffix.lower() in MEDIA]
                def rank(f):
                    tags=next((i for i,s in enumerate(("sbs","equirect","panorama","360","stereo")) if s in f.name.lower()),9)
                    return tags,0 if f.suffix.lower() in VIDEO else 1, f.name.lower()
                return sorted(files,key=rank)[0] if files else None
            except OSError:return None
        return None

    def binary(self,key):
        arg=self.meta.get(f"{key}_path")
        if isinstance(arg,str) and Path(arg).is_file(): return arg
        arg=os.environ.get(f"RESCENE_{key.upper()}")
        if arg and Path(arg).is_file():return arg
        return shutil.which(key)

    def open_panorama_quality_report(self):
        from studio_panorama_review import read_stereo_review
        data=read_stereo_review(self.compare_result)
        if data and (data.get("reviewHtml") or data.get("report")):
            self.open_path(data.get("reviewHtml") or data["report"])
        else:
            self.status.set("这个任务没有可打开的双目质量报告。")

    def refresh_compare(self):
        self.preview_pending=None
        if self.current_view!="work" or not self.widget_alive("preview_canvas"):
            return
        token=self.preview_token=self.preview_token+1
        self.preview_img.clear();self.preview_sources.clear()
        for fut in self.preview_futures:fut.cancel()
        self.preview_futures.clear()
        view=self.compare_tabs.get()
        cvs=self.preview_canvas
        try: ts=max(0.0,min(float(self.preview_time.get().replace(",",".")),172800.0))
        except ValueError:
            self.status.set("请用秒数定位，例如 2.5。")
            ts=0
        paths=[];w=max(190,cvs.winfo_width()); h=max(150,cvs.winfo_height())
        from studio_panorama_review import read_stereo_review
        review=read_stereo_review(self.compare_result)
        if review and self.widget_alive("stereo_pano_bar"):
            if not self.stereo_pano_bar.winfo_manager():
                self.stereo_pano_bar.pack(fill="x",before=self.preview_canvas)
        elif self.widget_alive("stereo_pano_bar"):
            self.stereo_pano_bar.pack_forget()
        if review and view in ("对比","结果"):
            mode=self.stereo_pano_mode.get()
            if mode=="pair":
                paths.extend((("左眼",review["left"]),("右眼",review["right"])))
            else:
                clip=review.get(mode)
                paths.append(("覆盖缺口" if mode=="coverage" else "接缝诊断",clip))
        else:
            if view in ("对比","源"): paths.append(("源",self.asset_path))
            if view in ("对比","结果"): paths.append(("结果",self.compare_result))
        for tag,p in paths:
            f=self.candidate(p)
            self.preview_sources[tag]=(f,"解码中…" if f else (f"{p.name}  ·  无可内嵌预览，请直接打开" if p else "尚未选择媒体"))
            if f:
                width=max(110,w//len(paths)-26);height=max(100,h-62)
                args=(token,tag,f,ts,width,height,self.binary("ffmpeg"),self.binary("ffprobe"))
                self.preview_futures.append(self.preview_pool.submit(self.decode_preview,*args))
        self.draw_preview()
        names=[p.name for _,p in paths if p]
        text="   |   ".join(names) if names else "未选择素材或结果"
        if review and view!="源":
            flag="仅供质检，未通过可导出门槛" if review["status"]=="preview-only" else "双目候选已生成，尚未做头显佩戴验收"
            text=flag+"    |    "+text if names else flag+"    |    当前诊断图不可用"
        self.preview_detail.configure(text=text)

    def decode_preview(self,token,tag,f,sec,w,h,ffmpeg,ffprobe):
        err="需要 FFmpeg 进行视频取帧，或 Pillow 解码此静态格式。"
        buff=None
        detail=f.name
        try:
            detail+="  ·  "+human_size(f.stat().st_size)
        except OSError:pass
        if f.suffix.lower() in PHOTO:
            try:
                from PIL import Image, ImageOps
                with Image.open(f) as im:
                    detail+=f"  ·  {im.width}×{im.height}"
                    it=ImageOps.exif_transpose(im).convert("RGB")
                    it.thumbnail((w,h),Image.Resampling.LANCZOS)
                    out=io.BytesIO();it.save(out,format="PNG");buff=out.getvalue()
            except (ImportError,ValueError,OSError) as ex:
                err=str(ex)
            if not buff and f.suffix.lower() in {".png",".gif"} and not ffmpeg:
                try:
                    if f.stat().st_size<48_000_000: buff=f.read_bytes()
                except OSError:pass
        if not buff and ffmpeg:
            try:
                command=[ffmpeg,"-hide_banner","-loglevel","error"]
                if f.suffix.lower() in VIDEO:command+=["-ss",str(sec)]
                command+=["-i",str(f),"-frames:v","1","-an","-vf",
                          f"scale={w}:{h}:force_original_aspect_ratio=decrease","-f","image2pipe","-vcodec","png","-"]
                res=subprocess.run(command,capture_output=True,timeout=16,creationflags=NO_WINDOW,env=env())
                if res.returncode==0 and res.stdout:buff=res.stdout
                elif res.returncode==0:err="该时间没有视频帧，请调整秒数。"
                else:err=(res.stderr.decode("utf-8","replace").splitlines() or ["解码失败"])[-1]
            except (OSError,subprocess.TimeoutExpired) as ex:err=str(ex)
        if f.suffix.lower() in VIDEO and ffprobe:
            try:
                x=subprocess.run([ffprobe,"-v","error","-select_streams","v:0","-show_entries",
                  "stream=width,height,r_frame_rate,codec_name:format=duration","-of","json",str(f)],
                  capture_output=True,timeout=6,creationflags=NO_WINDOW,env=env())
                d=json.loads(x.stdout)
                s=(d.get("streams") or [{}])[0]
                detail+=f"  ·  {s.get('width','?')}×{s.get('height','?')}  {s.get('codec_name','')}"
                dur=d.get("format",{}).get("duration")
                if dur is not None:detail+=f"  ·  {float(dur):.2f} s"
            except (OSError,ValueError,subprocess.TimeoutExpired):pass
        self.events.put(("preview",token,tag,f,buff,detail if buff else err,w,h))

    def draw_preview(self):
        if self.current_view!="work" or not self.widget_alive("preview_canvas"):return
        c=self.preview_canvas;c.delete("all")
        w,h=max(c.winfo_width(),1),max(c.winfo_height(),1)
        n=max(1,len(self.preview_sources))
        sw=w/n
        if n>1:c.create_line(sw,0,sw,h,fill=INPUT)
        for i,(tag,(p,text)) in enumerate(self.preview_sources.items()):
            x=i*sw;c.create_text(x+16,16,text=tag,anchor="nw",fill=ACCENT,font=(ZH,10,"bold"))
            if tag in self.preview_img:
                c.create_image(x+sw/2,h/2,image=self.preview_img[tag])
            else:
                c.create_text(x+sw/2,h/2,text=text,width=max(50,sw-25),justify="center",fill=MUTED,font=(ZH,10))
            if tag in self.preview_img:
                c.create_text(x+15,h-13,text=text,anchor="sw",width=max(45,sw-28),fill=MUTED,font=(ZH,8))

    def bottom(self,parent):
        b=frame(parent,TOOL);b.pack(fill="x")
        label(b,"处理中心   /   单任务执行",bg=TOOL,bold=True).pack(side="left",padx=12,pady=7)
        button(b,"开始队列",self.run_queue).pack(side="right",padx=5,pady=2)
        button(b,"移出排队",self.remove_job).pack(side="right",padx=3,pady=2)
        button(b,"重试失败任务",self.retry_job).pack(side="right",padx=3,pady=2)
        panes=ttk.Panedwindow(parent,orient="horizontal")
        panes.pack(fill="both",expand=True)
        jl,lr=frame(panes),frame(panes)
        panes.add(jl,weight=3);panes.add(lr,weight=4)
        self.jobs_tree=pane_tree(jl,("name","phase","time"),("任务","状态","耗时"),(195,66,70))
        self.jobs_tree.bind("<<TreeviewSelect>>",lambda _:self.current_log(reset=True))
        self.jobs_tree.bind("<Double-1>",lambda _:self.open_selected_result())
        self.log_label=label(lr,"日志  ·  选择任务查看",color=MUTED)
        self.log_label.pack(fill="x",padx=8,pady=3)
        self.log=tk.Text(lr,bg="#0D131B",fg=FG,font=(MONO,9),relief="flat",bd=0,
                         wrap="word",state="disabled",height=5,takefocus=True)
        self.log.pack(fill="both",expand=True,padx=6,pady=(0,3))

    def job(self,jid):
        if self.project:
            return next((j for j in self.project.get("jobs",[]) if j.get("id")==jid),None)
        return None

    def chosen_job(self):
        if not self.widget_alive("jobs_tree"):return None
        sel=self.jobs_tree.selection()
        return self.job(sel[0]) if sel else None

    def refresh_jobs(self):
        if not self.widget_alive("jobs_tree") or not self.project:return
        t=self.jobs_tree
        sel=t.selection()
        for j in self.project.get("jobs",[]):
            jid=j["id"]
            secs=round(j.get("elapsed",0))
            phase="待启动" if j.get("hold") and j.get("state")=="queued" else PHASE.get(j.get("state"),"?")
            val=(j.get("label",j["workflow"]),phase,f"{secs}s" if secs else "—")
            if t.exists(jid): t.item(jid,values=val)
            else:t.insert("","end",iid=jid,values=val)
        if not sel and self.job_busy and t.exists(self.job_busy):t.selection_set(self.job_busy)

    def job_log(self,jid):
        return self.path.parent/"logs"/f"{jid}.log"

    def choose_output(self):
        w=getattr(self,"current_workflow",None)
        if not w or not self.path:return
        if self.is_file_output(w):
            suffix=self.output_suffix(w)
            x=filedialog.asksaveasfilename(parent=self.root,initialdir=self.path.parent/"exports",
                initialfile=w["id"]+(suffix or ""),defaultextension=suffix or "")
            if x:self.output_var.set(x)
        else:
            x=filedialog.askdirectory(parent=self.root,initialdir=self.path.parent/"exports",
                title="选择存放结果的父文件夹（Studio 会生成一个新子目录）")
            if x:self.output_var.set(str(Path(x)/self.new_job_name(w)))

    def new_job_name(self,w):
        return f"{clean_name(w['id'])}-{dt.datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"

    def output_suffix(self,w):
        s=w.get("output_extension") or w.get("output_suffix") or w.get("extension") or ""
        if s and isinstance(s,str): return s if s.startswith(".") else "."+s
        if w.get("output_kind") in ("video","file:mp4","mp4"):return ".mp4"
        return ".mp4" if self.nav_selected in ("stereo-video","beyond-frame") else ""

    def is_file_output(self,w):
        return (w.get("output_kind") in ("file","video","image","mp4") or
                str(w.get("output_kind","")).startswith("file:"))

    def source_ok(self,w,p):
        kind=w.get("input_kind")
        if kind in ("folder","dir","directory","capture-folder"):return p.is_dir()
        if kind in ("file","video","image"):return p.is_file()
        return p.exists()

    def enqueue(self,run,hold=False):
        if self.current_view!="work" or not self.project:
            self.status.set("先打开项目。");return
        w=getattr(self,"current_workflow",None)
        if not w or w.get("availability") not in ("ready","experimental"):
            self.status.set("当前工作流未就绪；查看检查器或模型中心。");return
        p=self.asset_path
        if not p or not self.source_ok(w,p):
            messagebox.showwarning("输入不匹配","请在左侧导入并选择该工作流所需的文件或采集文件夹。",parent=self.root);return
        if w.get("availability")=="experimental" and not messagebox.askyesno("实验性工作流",
            "这条路径尚未完成验收。仍要加入本地任务队列？",parent=self.root):return
        shown=self.output_var.get().strip()
        if shown and not Path(shown).is_absolute():
            messagebox.showwarning("无效的输出位置","请输入完整输出路径，或留空自动生成。",parent=self.root);return
        dest=Path(shown) if shown else self.path.parent/"exports"/(
            self.new_job_name(w)+(self.output_suffix(w) if self.is_file_output(w) else ""))
        try:
            dest=dest.resolve()
            if dest.exists() or dest==p.resolve() or p.is_dir() and p.resolve() in dest.parents:
                raise ValueError("不能覆盖已有文件或写入原始素材文件夹。请选择新输出位置。")
            if any(os.path.normcase(j["output"])==os.path.normcase(str(dest)) for j in self.project.get("jobs",[])):
                raise ValueError("另一个任务已占用此结果路径。")
        except (OSError,ValueError) as ex:
            messagebox.showwarning("输出路径不可用",str(ex),parent=self.root);return
        j=dict(id=uuid.uuid4().hex,workflow=w["id"],label=f"{w.get('title',w['id'])} · {p.name}",
               input=str(p),output=str(dest), options={k:v.get() for k,v in self.options.items() if v.get()!=""},
               state="queued",hold=hold,created=dt.datetime.now().isoformat(timespec="seconds"))
        if j["options"].get("preview-seconds","0")!="0":
            j["label"]="短预览 · "+j["label"]
        self.project.setdefault("jobs",[]).append(j)
        self.save(quiet=True);self.refresh_jobs()
        self.jobs_tree.selection_set(j["id"]);self.jobs_tree.see(j["id"])
        self.status.set("已加入队列，参数已固定。")
        if run:self.run_queue(include_held=False)

    def run_queue(self,include_held=True):
        if self.project:
            if include_held:
                for job in self.project.get("jobs",[]):
                    if job.get("state")=="queued":job["hold"]=False
                self.save(quiet=True)
                self.refresh_jobs()
            self.do_queue=True
            self.next_job()

    def next_job(self):
        if self.job_busy or not self.do_queue or not self.project:return
        j=next((v for v in self.project.get("jobs",[]) if v.get("state")=="queued" and not v.get("hold")),None)
        if not j:
            self.do_queue=False
            return
        jid=j["id"]
        j["state"]="running"
        j["elapsed"]=0
        self.job_busy=jid
        self.job_start=time.monotonic()
        self.active_log_id=jid
        self.save(quiet=True); self.refresh_jobs()
        self.running_badge.configure(text="计算  ·  正在运行",fg=GREEN)
        self.status.set(j.get("label","处理任务"))
        subprocess_args=[str(PYTHON),"-u",str(CORE),"run","--workflow",j["workflow"],
                         "--input",j["input"],"--output",j["output"]]
        for k,v in j["options"].items():
            subprocess_args+=["--option",f"{k}={v}"]
        threading.Thread(target=self.worker,args=(jid,subprocess_args,self.job_log(jid),Path(j["output"])),daemon=True).start()

    def worker(self,jid,args,log_path,output_path):
        code=-1
        stage=None
        try:
            log_path.parent.mkdir(parents=True,exist_ok=True)
            with log_path.open("w",encoding="utf-8",newline="\n",buffering=1) as sink:
                sink.write(f"启动时间: {dt.datetime.now().isoformat(timespec='seconds')}\n")
                if output_path.exists():
                    raise FileExistsError("结果位置在排队后被创建。为避免覆盖，没有启动工作流。")
                output_path.parent.mkdir(parents=True,exist_ok=True)
                with subprocess.Popen(args,cwd=str(CORE.parent),env=env(),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                      creationflags=NO_WINDOW,text=True,encoding="utf-8",errors="replace",bufsize=1) as proc:
                    pending=[]; last=time.monotonic()
                    for line in proc.stdout:
                        if line.startswith("{"):
                            try:
                                event=json.loads(line)
                                if isinstance(event,dict): stage=event.get("stage",stage)
                            except ValueError:pass
                        sink.write(line)
                        pending.append(line)
                        if len(pending)>=36 or time.monotonic()-last>.20:
                            self.events.put(("log",jid,"".join(pending)))
                            pending.clear();last=time.monotonic()
                    if pending: self.events.put(("log",jid,"".join(pending)))
                    code=proc.wait()
                if code==0 and not output_path.exists():
                    code=96
                    msg="后端退出码为 0，但指定的结果路径不存在；不能标记为已完成。\n"
                    sink.write(msg);self.events.put(("log",jid,msg))
                sink.write(f"\n退出码: {code}\n")
        except Exception as ex:
            try:
                with log_path.open("a",encoding="utf-8") as sink:sink.write(f"\n未能运行: {ex}\n")
            except OSError:pass
            self.events.put(("log",jid,f"\n未能运行: {ex}\n"))
        self.events.put(("job_end",jid,code,stage if output_path.exists() else None))

    def finish(self,jid,code,stage=None):
        j=self.job(jid)
        if not j:return
        j["elapsed"]=max(0.,time.monotonic()-self.job_start)
        j["exit_code"]=code
        j["state"]="done" if code==0 else ("preview" if code==2 and stage=="preview_only" else "failed")
        self.job_busy=None
        self.running_badge.configure(text="计算  ·  空闲",fg=MUTED)
        self.save(quiet=True); self.refresh_jobs()
        self.status.set("处理完成，可检查结果。" if code==0 else
                        "只生成了诊断预览，未通过完整结果检查。" if j["state"]=="preview" else
                        "任务失败；查看日志后可重试。")
        self.current_log(reset=True)
        if j["state"] in ("done","preview") and self.current_view=="work":
            self.compare_result=Path(j["output"])
            self.set_compare("对比")
        self.root.after(100,self.next_job)

    def retry_job(self):
        j=self.chosen_job()
        if not j or j.get("state") not in ("failed","interrupted","cancelled","preview"):
            self.status.set("请选择失败、中断或取消的任务。");return
        dest=Path(j["output"])
        if dest.suffix:
            new=dest.with_name(f"{dest.stem}-retry-{uuid.uuid4().hex[:5]}{dest.suffix}")
        else:
            new=dest.with_name(f"{dest.name}-retry-{uuid.uuid4().hex[:5]}")
        dupe=dict(j,id=uuid.uuid4().hex,state="queued",output=str(new),elapsed=0)
        dupe.pop("exit_code",None)
        self.project["jobs"].append(dupe)
        self.save(quiet=True);self.refresh_jobs();self.jobs_tree.selection_set(dupe["id"])
        self.status.set("重试已排队，使用新结果路径；保留上次日志和中间文件。")

    def remove_job(self):
        j=self.chosen_job()
        if not j:return
        if j.get("state")=="running":
            self.status.set("运行中任务不支持安全取消；可先取消其他排队任务。");return
        if j.get("state")=="queued":
            j["state"]="cancelled";self.save(quiet=True);self.refresh_jobs()

    def selected_result(self,j):
        p=Path(j["output"]) if j else None
        return p if p and p.exists() else None

    def open_selected_result(self):
        j=self.chosen_job()
        if j:self.open_path(self.selected_result(j))

    def current_log(self,reset=False):
        if not self.widget_alive("log"):return
        j=self.chosen_job()
        if not j:return
        jid=self.active_log_id=j["id"]
        self.log_label.configure(text=f"日志  ·  {j.get('state','')}  ·  {j.get('label',j['workflow'])}")
        r=self.selected_result(j)
        if r and j.get("state") in ("done","preview") and r!=self.compare_result:
            self.compare_result=r
            self.set_compare("对比")
        if reset:
            try:
                with self.job_log(jid).open("rb") as f:
                    f.seek(max(0,self.job_log(jid).stat().st_size-100_000))
                    text=f.read().decode("utf-8","replace")
            except OSError: text=""
            self.log.configure(state="normal");self.log.delete("1.0","end")
            self.log.insert("end",text);self.log.see("end");self.log.configure(state="disabled")

    def append_log(self,jid,text):
        if self.widget_alive("log") and self.active_log_id==jid:
            self.log.configure(state="normal")
            self.log.insert("end",text)
            lines=int(self.log.index("end-1c").split(".")[0])
            if lines>2500:self.log.delete("1.0",f"{lines-1800}.0")
            self.log.see("end")
            self.log.configure(state="disabled")

    def load_catalog(self):
        if self.testing:return
        self.status.set("正在检查本地工作流（不加载大型模型）…")
        threading.Thread(target=self.core_json,args=("catalog",["catalog","--json"]),daemon=True).start()

    def load_library(self,project=None,offset=0):
        if self.testing:return
        self.library_req+=1
        opts=["library","--limit",str(LIB_PAGE),"--json"]
        if project:opts+=["--project",project]
        if offset:opts+=["--offset",str(offset)]
        threading.Thread(target=self.core_json,args=(("library",self.library_req,project,offset),opts),daemon=True).start()

    def core_json(self,tag,args):
        try:
            r=subprocess.run([str(PYTHON),str(CORE),*args],env=env(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                             timeout=120,cwd=str(CORE.parent),creationflags=NO_WINDOW)
            if r.returncode:
                raise RuntimeError((r.stderr.decode("utf-8","replace").strip() or
                                    r.stdout.decode("utf-8","replace").strip() or f"退出码 {r.returncode}")[-600:])
            val=json.loads(r.stdout.decode("utf-8-sig"))
            self.events.put(("core",tag,val,None))
        except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as ex:
            self.events.put(("core",tag,None,str(ex)))

    def model_window(self):
        t=self.dialog("模型与工作流",850,590)
        h=frame(t); h.pack(fill="x",padx=16,pady=13)
        label(h,"模型中心    /    本机依赖状态",size=15,bold=True).pack(side="left")
        button(h,"重新检查",lambda:(self.load_catalog(),t.destroy())).pack(side="right")
        body=frame(t);body.pack(fill="both",expand=True,padx=16)
        tv=pane_tree(body,("workflow","st","kind"),("工作流","状态","输入"),(410,104,120))
        for w in self.catalog:
            st={"ready":"就绪","missing":"未就绪","experimental":"实验性"}.get(w.get("availability"),"未知")
            tv.insert("","end",iid=w["id"],values=(w.get("title",w["id"]),st,str(w.get("input_kind",""))))
        detail=tk.Text(t,bg="#0D131B",fg=FG,font=(ZH,10),wrap="word",height=8,bd=0)
        detail.pack(fill="x",padx=16,pady=(8,14))
        def show(_=None):
            sel=tv.selection()
            w=next((w for w in self.catalog if sel and w["id"]==sel[0]),None)
            text="选择工作流查看可用性。"
            if w:
                text="\n\n".join(str(w[k]) for k in ("description","detail","models","dependencies","license") if w.get(k))
            detail.configure(state="normal");detail.delete("1.0","end");detail.insert("end",text);detail.configure(state="disabled")
        tv.bind("<<TreeviewSelect>>",show);show()

    def library_window(self,selected=None):
        if self.settings_lib and self.settings_lib.winfo_exists():
            self.settings_lib.lift()
            if selected:
                self.choose_library(selected)
            return
        t=self.dialog("已有作品库",990,610)
        self.settings_lib=t
        h=frame(t);h.pack(fill="x",padx=14,pady=12)
        label(h,"已有作品库   /   本机素材索引",size=16,bold=True).pack(side="left")
        label(h,"仅引用，不搬移、不重复存储",color=MUTED).pack(side="right")
        row=frame(t);row.pack(fill="x",padx=14)
        self.lib_choice=tk.StringVar()
        self.lib_selector=ttk.Combobox(row,textvariable=self.lib_choice,state="readonly",values=[])
        self.lib_selector.pack(side="left",fill="x",expand=True,padx=(0,7))
        self.lib_selector.bind("<<ComboboxSelected>>",lambda _:self.choose_library())
        button(row,"刷新索引",lambda:self.load_library(self.library_project_id,self.library_offset)).pack(side="right")
        self.lib_info=label(t,"等待本机目录检查…",color=MUTED)
        self.lib_info.pack(fill="x",padx=14,pady=6)
        b=frame(t);b.pack(fill="both",expand=True,padx=14)
        self.lib_tree=pane_tree(b,("name","role","format","size"),("素材","归类","格式","大小"),(470,135,72,98))
        self.lib_tree.bind("<<TreeviewSelect>>",lambda _:self.library_selected())
        self.lib_tree.bind("<Double-1>",lambda _:self.open_library_file())
        tools=frame(t);tools.pack(fill="x",padx=14,pady=10)
        button(tools,"打开",self.open_library_file,True).pack(side="left")
        button(tools,"打开所在文件夹",lambda:self.open_library_file(True)).pack(side="left",padx=7)
        button(tools,"引用到当前项目",self.library_import).pack(side="left")
        self.lib_next=button(tools,"下一页 ›",lambda:self.library_page(1))
        self.lib_next.pack(side="right")
        self.lib_prev=button(tools,"‹ 上一页",lambda:self.library_page(-1))
        self.lib_prev.pack(side="right",padx=5)
        self.lib_path_label=label(t,"",color=MUTED)
        self.lib_path_label.pack(fill="x",padx=14,pady=(0,7))
        self.library_project_id=selected
        self.library_offset=0
        self.library_contents()
        if selected:self.choose_library(selected)

    def library_contents(self,actual=None):
        if not self.settings_lib or not self.settings_lib.winfo_exists():return
        initial=self.library.get("projects",[])
        values=[f"{p.get('title',p['id'])}  ({p.get('asset_count',0)})" for p in initial]
        self.lib_selector.configure(values=["全部作品",*values])
        self.lib_proj_ids=[None,*[p["id"] for p in initial]]
        try:self.lib_selector.current(self.lib_proj_ids.index(self.library_project_id))
        except ValueError:self.lib_selector.current(0)
        d=self.library if actual is None else actual
        show=[a for a in d.get("assets",[]) if not self.library_project_id or a.get("project_id")==self.library_project_id]
        t=self.lib_tree;t.delete(*t.get_children())
        self.lib_visible=show
        for k,a in enumerate(show):
            t.insert("","end",iid=str(k),values=(a.get("name",Path(a.get("path","")).name),a.get("role",""),
                                               a.get("format",""),human_size(a.get("bytes"))))
        total=int(d.get("total_assets")) if actual is not None and isinstance(d.get("total_assets"),int) else sum(int(p.get("asset_count",0)) for p in initial if not self.library_project_id or p["id"]==self.library_project_id)
        lo=self.library_offset+1 if show else 0
        hi=self.library_offset+len(show) if show else 0
        self.lib_info.configure(text=f"显示 {lo}–{hi} 项 / 已编目 {total:,} 项" if initial else "尚未发现可展示的作品索引。")
        self.lib_prev.state(["!disabled"] if self.library_offset else ["disabled"])
        self.lib_next.state(["!disabled"] if hi and hi<total else ["disabled"])
        self.lib_path_label.configure(text="")

    def choose_library(self,selected=None):
        i=self.lib_selector.current()
        self.library_project_id=selected if selected is not None else self.lib_proj_ids[max(0,i)]
        self.library_offset=0
        self.library_contents()
        self.load_library(self.library_project_id)

    def library_page(self,direction):
        self.library_offset=max(0,self.library_offset+direction*LIB_PAGE)
        self.lib_prev.state(["disabled"])
        self.lib_next.state(["disabled"])
        self.lib_info.configure(text="读取索引页…")
        self.load_library(self.library_project_id,self.library_offset)

    def library_selected(self):
        q=self.lib_tree.selection()
        a=self.lib_visible[int(q[0])] if q else None
        if a:
            p=Path(a["path"])
            self.lib_path_label.configure(text=str(p) if p.exists() else f"文件不在：{p}")
            return p
        return None

    def open_library_file(self,parent=False):
        p=self.library_selected()
        if p:self.open_path(p.parent if parent and p.is_file() else p)

    def library_import(self):
        p=self.library_selected()
        if p and self.project:self.add_assets([p])
        elif p:self.status.set("请先新建或打开一个项目，再引用库内素材。")

    def ai_assistant(self):
        prior=getattr(self,"ai_window",None)
        if prior is not None and prior.winfo_exists():
            prior.lift()
            return
        t=self.dialog("AI 规划",820,690)
        self.ai_window=t
        ai=HERE/"studio_ai.py"
        header=frame(t)
        header.pack(fill="x",padx=16,pady=12)
        label(header,"AI 规划   /   本机模型与外部 Agent",size=15,bold=True).pack(side="left")
        settings=frame(t);settings.pack(fill="x",padx=16)
        settings.columnconfigure(1,weight=1)
        saved=self.pref.get("local_ai") or {}
        endpoint=tk.StringVar(value=saved.get("endpoint",os.environ.get("RESCENE_AI_ENDPOINT","")))
        model=tk.StringVar(value=saved.get("model",os.environ.get("RESCENE_AI_MODEL","")))
        status=tk.StringVar(value="未检查。不会自动联网。")
        label(settings,"本机 API 地址",color=MUTED).grid(row=0,column=0,sticky="w",padx=(0,12),pady=5)
        label(settings,"本机模型 ID",color=MUTED).grid(row=1,column=0,sticky="w",padx=(0,12),pady=5)
        ttk.Entry(settings,textvariable=endpoint).grid(row=0,column=1,sticky="ew",pady=5)
        ttk.Entry(settings,textvariable=model).grid(row=1,column=1,sticky="ew",pady=5)
        label(settings,textvariable=status,color=ACCENT,wraplength=710,justify="left").grid(
            row=2,column=0,columnspan=3,sticky="ew",pady=(1,4))
        label(t,"先自行启动本机 OpenAI 兼容服务；示例地址 http://127.0.0.1:1234/v1。按「生成方案」只发下面输入的文本。\n"
                "不会自动把原片、文件名、目录、日志或凭据交给模型或云端；不会自动执行方案。",
              color=MUTED,wraplength=760,justify="left").pack(fill="x",padx=16,pady=(4,7))
        label(t,"任务说明（请勿输入令牌或私密信息）",bold=True).pack(fill="x",padx=16,pady=(3,2))
        prompt=tk.Text(t,bg="#0D131B",fg=FG,insertbackground=FG,relief="flat",bd=0,
                       font=(ZH,10),height=7,wrap="word",undo=True)
        prompt.pack(fill="x",padx=16,pady=(2,7))
        commands=frame(t);commands.pack(fill="x",padx=16)
        answer=tk.Text(t,bg="#0D131B",fg=FG,insertbackground=FG,relief="flat",bd=0,
                       font=(MONO,10),height=10,wrap="word",state="disabled")
        before=label(t,"待确认方案",bold=True)
        before.pack(fill="x",padx=16,pady=(11,2))
        answer.pack(fill="both",expand=True,padx=16,pady=(2,6))
        actions=frame(t);actions.pack(fill="x",padx=16,pady=(3,13))
        chosen={"plan":None,"pending":False}
        def out(text):
            answer.configure(state="normal")
            answer.delete("1.0","end")
            answer.insert("1.0",str(text)[:18000])
            answer.configure(state="disabled")
        def completed(kind,payload):
            if not t.winfo_exists():return
            chosen["pending"]=False
            compose.state(["!disabled"])
            check.state(["!disabled"])
            save.state(["!disabled"])
            if not isinstance(payload,dict) or not payload.get("ok"):
                status.set(str(payload.get("error","无法使用本机 AI 服务。"))[:850] if isinstance(payload,dict)
                           else "无法使用本机 AI 服务。")
                return
            if kind in ("doctor","save"):
                if payload.get("configured"):
                    status.set("本机地址和模型 ID 已配置；未探测模型服务。")
                    if kind=="save":
                        self.pref["local_ai"]={"endpoint":payload.get("endpoint",""),"model":payload.get("model","")}
                        self.save_prefs()
                        status.set("已保存本机地址和模型 ID；未探测模型服务。")
                else:
                    status.set("未配置模型。填写本机地址和模型 ID，再点击检查。")
                return
            accept_plan(payload,"本地模型已返回方案。请先检查，再手动应用。")
        def accept_plan(raw,from_text):
            chosen["plan"]=None
            try: plan=self.ai_normalize(raw)
            except ValueError as ex:
                out(str(ex))
                status.set("方案不符合当前工作流参数规格，未应用。")
                for b in (apply,add,export):b.state(["disabled"])
                return
            chosen["plan"]=plan
            status.set(from_text)
            out(json.dumps(plan,ensure_ascii=False,indent=2))
            for b in (apply,add,export):b.state(["!disabled"])
        def launch(kind):
            if chosen["pending"]:return
            if not ai.is_file():
                status.set("工作站未包含 AI 规划模块，现有生产工作流仍可用。")
                return
            cmd=[str(PYTHON),"-B",str(ai),"plan" if kind=="plan" else "doctor"]
            ep=endpoint.get().strip();m=model.get().strip()
            if ep:cmd+=["--endpoint",ep]
            if m:cmd+=["--model",m]
            body=None
            if kind=="plan":
                msg=prompt.get("1.0","end-1c").strip()
                if not msg or len(msg.encode("utf-8"))>8192:
                    status.set("请输入任务说明，最多 8 KiB。")
                    return
                if not ep or not m:
                    status.set("请先填写本机地址和模型 ID。")
                    return
                body=msg.encode("utf-8")
                chosen["plan"]=None
                out("等待本机模型返回，不会运行媒体处理。")
                for b in (apply,add,export):b.state(["disabled"])
            chosen["pending"]=True
            for b in (compose,check,save):b.state(["disabled"])
            status.set("等候本机模型…" if kind=="plan" else "正在验证格式，不连接服务器…")
            def call():
                try:
                    response=subprocess.run(cmd,input=body,capture_output=True,timeout=90,creationflags=NO_WINDOW,
                                            cwd=str(ai.parent),env=env())
                    payload=json.loads(response.stdout.decode("utf-8-sig"))
                except (OSError, ValueError, subprocess.TimeoutExpired) as ex:
                    payload={"ok":False,"error":str(ex)}
                self.events.put(("ai",completed,kind,payload))
            threading.Thread(target=call,daemon=True).start()
        def import_plan():
            f=filedialog.askopenfilename(parent=t,title="选择外部 Agent 的方案 JSON",
                                        filetypes=[("工作流方案","*.json")])
            if not f:return
            try:
                path=Path(f)
                if path.stat().st_size>65536:raise ValueError("方案 JSON 超过 64 KiB。")
                data=read_json(path)
            except (ValueError,OSError) as ex:
                status.set(f"无法读取方案：{ex}")
                return
            accept_plan(data,"已读取外部方案；仅保留白名单工作流和参数。未执行。")
        def send_plan():
            p=chosen["plan"]
            if not p:return
            f=filedialog.asksaveasfilename(parent=t,title="保存可交接的方案",
                initialfile="rescene-plan.json",defaultextension=".json",filetypes=[("工作流方案","*.json")])
            if not f:return
            try:
                atomic(Path(f),p)
                status.set("已保存方案 JSON。未上传，也未写入素材路径。")
            except OSError as ex:
                status.set(f"无法保存方案：{ex}")
        def put(queue_it=False):
            chosen_plan=chosen["plan"]
            if not chosen_plan:return
            if not self.project:
                status.set("请先创建或打开项目，然后从这里应用方案。")
                return
            if queue_it and not self.asset_path:
                status.set("请先在主工作区选择素材。本机 AI 不会替你打开文件。")
                return
            self.ai_apply(chosen_plan)
            if queue_it:
                before=len(self.project.get("jobs",[]))
                self.enqueue(False,hold=True)
                if len(self.project.get("jobs",[]))>before:
                    status.set("已加入待启动队列。请另外点击「开始队列」执行。")
                else:status.set("已填参数。任务未加入队列，请确认输入及输出。")
            else:status.set("已填充检查器，未执行。请检查并手动启动。")
        check=button(settings,"检查配置",lambda:launch("doctor"))
        check.grid(row=0,column=2,padx=(7,0))
        save=button(settings,"保存本机设置",lambda:launch("save"))
        save.grid(row=1,column=2,padx=(7,0))
        compose=button(commands,"生成方案（本机）",lambda:launch("plan"),True)
        compose.pack(side="left")
        button(commands,"导入外部方案 JSON",import_plan).pack(side="left",padx=8)
        apply=button(actions,"填入检查器",lambda:put(False))
        apply.pack(side="left")
        add=button(actions,"加入队列（不启动）",lambda:put(True))
        add.pack(side="left",padx=8)
        export=button(actions,"保存方案 JSON",send_plan)
        export.pack(side="left")
        button(actions,"关闭",t.destroy).pack(side="right")
        for b in (apply,add,export):b.state(["disabled"])
        if endpoint.get().strip() and model.get().strip(): launch("doctor")
        else: status.set("未配置本机模型。仍可导入外部 Agent 方案并离线检查。")

    def ai_normalize(self,raw):
        if isinstance(raw,dict) and "plan" in raw:raw=raw["plan"]
        if not isinstance(raw,dict):raise ValueError("方案必须是 JSON 对象。")
        wid=raw.get("workflow")
        w=next((v for v in self.catalog if v.get("id")==wid),None)
        if not w:raise ValueError("方案指定的工作流不在本机清单；先检查工作流或重新选择。")
        if any(k in raw for k in ("input","output","command","path","executable")):
            raise ValueError("方案不能指定命令或本机素材、输出路径。")
        opts=raw.get("options",{})
        if not isinstance(opts,dict):raise ValueError("options 必须是 JSON 对象。")
        fields={d["key"]:d for d in w.get("fields",[]) if isinstance(d,dict) and "key" in d}
        values={}
        for key,val in opts.items():
            field=fields.get(key)
            if not field or isinstance(val,(dict,list)) or val is None:
                raise ValueError(f"无效处理参数：{key}")
            sval=str(val).lower() if isinstance(val,bool) else str(val)
            choices=field.get("choices") or field.get("enum") or ()
            if choices and sval not in [str(x) for x in choices]:
                raise ValueError(f"参数 {key} 不在本机支持范围。")
            if len(sval)>200 or "\n" in sval or "\r" in sval or (not choices and re.search(r"[/\\:]",sval)):
                raise ValueError(f"参数 {key} 不能包含路径或自由指令。")
            values[key]=sval
        return {"workflow":wid,"options":values}

    def ai_apply(self,p):
        if not self.project:return
        p=self.ai_normalize(p)
        workflow=next(w for w in self.catalog if w["id"]==p["workflow"])
        key=self.category(workflow)
        self.project.setdefault("selected",{})[key]=workflow["id"]
        presets=self.project.setdefault("presets",{}).setdefault(workflow["id"],{})
        presets.update(p["options"])
        self.workflow=key
        self.project["workflow"]=key
        if self.current_view!="work":
            self.workspace()
        else:self.select_nav(key)
        self.save(quiet=True)

    def about(self):
        msg=("ReScene Studio  /  LINYANOS\n"
             "本地空间媒体工作站。原始素材以引用方式导入；处理结果与日志写入对应项目。\n\n"
             "当前界面提供项目与预览、真实任务日志、现有作品索引和工作流依赖状态。\n"
             "高级节点编辑、连续时间线和真实 PICO 同步以可用的后端能力为准。")
        messagebox.showinfo("关于 ReScene Studio",msg,parent=self.root)

    def open_path(self,p):
        if not p or not Path(p).exists():
            self.status.set("文件或目录不存在，无法打开。");return
        full=Path(p)
        if full.is_file() and full.suffix.lower() not in MEDIA | {
            ".json",".ply",".splat",".spz",".zip",".txt",".glb",".gltf",".log",".md",".csv"
        }:
            self.status.set("此文件类型仅允许打开所在目录。")
            full=full.parent
        try:
            if os.name=="nt":os.startfile(str(full),"open")
            else:subprocess.Popen(["xdg-open",str(full)],creationflags=NO_WINDOW)
        except OSError as ex:self.status.set(f"无法打开：{ex}")

    def open_project_folder(self):
        if self.path:self.open_path(self.path.parent)

    def toggle_fullscreen(self):
        self.fullscreen=not self.fullscreen
        self.root.attributes("-fullscreen",self.fullscreen)

    def close(self):
        if self.job_busy:
            messagebox.showinfo("任务仍在运行","请等待当前处理结束后再关闭 Studio；计算不会被强制终止。",parent=self.root)
            return
        self.save(quiet=True);self.save_prefs()
        self.preview_pool.shutdown(wait=False,cancel_futures=True)
        self.root.destroy()

    def widget_alive(self,key):
        w=getattr(self,key,None)
        return w is not None and bool(w.winfo_exists())

    def pump(self):
        for _ in range(100):
            try: x=self.events.get_nowait()
            except queue.Empty:break
            kind=x[0]
            if kind=="preview":
                _,token,tag,f,data,text,w,h=x
                if self.current_view!="work" or token!=self.preview_token:continue
                self.preview_sources[tag]=(f,text)
                if data:
                    try:
                        im=tk.PhotoImage(data=base64.b64encode(data))
                        ratio=max(1,(im.width()+w-1)//w,(im.height()+h-1)//h)
                        self.preview_img[tag]=im.subsample(ratio) if ratio>1 else im
                    except tk.TclError:
                        self.preview_sources[tag]=(f,"当前解码器不能预览此格式。")
                self.draw_preview()
            elif kind=="log": self.append_log(x[1],x[2])
            elif kind=="job_end": self.finish(x[1],x[2],x[3])
            elif kind=="ai": x[1](x[2],x[3])
            elif kind=="core":
                _,tag,result,err=x
                if tag=="catalog":
                    self.catalog_ready=True
                    if err:
                        self.status.set("工作流检查失败："+err)
                    else:
                        self.meta=result if isinstance(result,dict) else {}
                        self.catalog=result.get("workflows",[]) if isinstance(result,dict) else result
                        self.status.set(self.catalog_text())
                        if self.current_view=="work":self.inspector()
                        if self.widget_alive("dashboard_catalog_label"):
                            self.dashboard_catalog_label.configure(text=self.catalog_text())
                elif isinstance(tag,tuple) and tag[0]=="library" and tag[1]==self.library_req:
                    if err:
                        if self.widget_alive("lib_info"):
                            self.lib_info.configure(text="现有作品索引暂不可用："+err)
                    elif isinstance(result,dict):
                        if tag[2] is None and tag[3]==0:
                            self.library=result
                            self.dashboard_library()
                        self.library_contents(result)
        if self.job_busy:
            j=self.job(self.job_busy)
            if j:
                j["elapsed"]=time.monotonic()-self.job_start
                if int(j["elapsed"])!=getattr(self,"last_second",None):
                    self.last_second=int(j["elapsed"]); self.refresh_jobs()
        self.root.after(120,self.pump)

def self_test():
    root=tk.Tk()
    app=Studio(root,testing=True)
    root.withdraw()
    with tempfile.TemporaryDirectory(prefix="rescene-ui-test-") as td:
        base=Path(td)
        img=base/"原始素材.png"
        im=tk.PhotoImage(width=3,height=2)
        im.put("#86a9c7",to=(0,0,3,2))
        im.write(str(img),format="png")
        p=new_project(base,"测试项目","spatial-photo")
        app.catalog_ready=True
        app.catalog=[{"id":"photo-fixture","title":"界面测试","category":"spatial-photo",
            "availability":"ready","input_kind":"file","output_kind":"directory",
            "fields":[{"key":"quality","label":"质量","choices":["quick","full"],"default":"quick"}]}]
        app.enter_project(p)
        root.update()
        app.add_assets([img])
        root.update()
        assert len(read_json(p)["assets"])==1 and app.asset_path==img.resolve()
        assert app.current_workflow["id"]=="photo-fixture"
        proposal=app.ai_normalize({"plan":{"workflow":"photo-fixture","options":{"quality":"full"}}})
        app.ai_apply(proposal)
        try:
            app.ai_normalize({"workflow":"photo-fixture","input":"x","options":{"quality":"full"}})
        except ValueError:pass
        else:raise AssertionError("AI plan path must not be accepted")
        app.enqueue(False,hold=True)
        app.do_queue=True
        app.next_job()
        assert app.job_busy is None
        job=read_json(p)["jobs"][0]
        assert job["state"]=="queued" and job["hold"] is True and job["options"]=={"quality":"full"}
        app.ai_assistant()
        root.update()
        assert app.ai_window.winfo_exists()
        app.ai_window.destroy()
        assert img.is_file() and not Path(job["output"]).exists()
        app.library={"projects":[{"id":"cosmos","title":"宇宙末日测试索引","asset_count":1}],
            "assets":[{"project_id":"cosmos","name":img.name,"path":str(img),"bytes":img.stat().st_size,"role":"sample","format":"png"}]}
        app.library_window("cosmos")
        root.update()
        assert len(app.lib_tree.get_children())==1
        app.settings_lib.destroy()
        app.dashboard()
        assert len(app.dashboard_lib.get_children())==1
        app.enter_project(p)
        assert len(app.project["jobs"])==1
        root.update()
        app.preview_pool.shutdown(wait=True,cancel_futures=True)
    root.destroy()
    print("STUDIO_UI_PASS create/reopen/import/persist/queue/library/AI-plan-validation/AI-queue-hold; no workflow executed")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--project",type=Path)
    a=p.parse_args()
    if a.self_test:return self_test()
    r=tk.Tk()
    app=Studio(r)
    if a.project:r.after(30,lambda:app.enter_project(a.project))
    r.mainloop()

if __name__=="__main__":
    main()
