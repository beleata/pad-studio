if __name__ == "__main__":
    from multiprocessing import freeze_support
    freeze_support()

import copy
import io
import json
import math
import re
import os
import sys
import tempfile
import zipfile
from dataclasses import asdict, replace
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

from PIL import Image, ImageTk
from geometry import Pad, atomic_write, body_points, clusters, corners, detect, f, footprint, hole_outline, local_point, numbering, pdf, same_position, similar
from slots import paired_slots
from demo import demo_pdf

INK="#192f38"
TEAL="#00766c"
MODES={
    "select":"Посочи площадка за редакция. Изборът в списъка допуска Ctrl и Shift.",
    "region":"Огради с мишката само препоръчания отпечатък, с малко място около площадките.",
    "group":"Щракни върху първата площадка от групата. Сините контури са предложения.",
    "cal":"Щракни последователно в двата края на известен размер. Shift изключва прихващането.",
    "one":"Посочи център или огради единична площадка. Въведи размерите и типа.",
    "slot":"Щракни върху двойния контур или посочи център за ръчно въвеждане. Можеш също да оградиш един крепеж.",
    "poly":"Посочвай върховете поред. Enter завършва контура, Esc отменя.",
    "grid":"Щракни в центъра на първата площадка на масива.",
    "body":"Огради правоъгълния контур на корпуса за слоя F.Fab.",
    "bodypoly":"Посочи върховете на корпуса по ред. Enter затваря F.Fab, Esc отменя.",
    "origin":"Щракни в желаното начало на координатите.",
    "table":"Огради таблица или размер. Ще се отвори отделен прозорец за справка."
}

def number(text):
    val=float(str(text).strip().replace(",","."))
    if not math.isfinite(val):raise ValueError("Въведи крайно число.")
    return val


def drill_size(text):
    parts=re.split("[xх×]",text.lower())
    if len(parts) not in (1,2):raise ValueError("Въведи диаметър или X × Y в mm.")
    w=number(parts[0])
    h=number(parts[-1])
    return w,h

def state():
    return dict(pads=[],scale=0.,body=None,origin=None,region=None,mirror=False)


class Form(simpledialog.Dialog):
    def __init__(self,parent,title,fields,parse=None):
        self.fields,self.parse=fields,parse
        super().__init__(parent,title)
    def body(self,master):
        self.vars={}
        first=None
        for i,(key,label,value,choices) in enumerate(self.fields):
            ttk.Label(master,text=label).grid(row=i,column=0,sticky="w",padx=8,pady=4)
            var=tk.StringVar(value=value)
            self.vars[key]=var
            widget=(ttk.Combobox(master,textvariable=var,values=choices,state="readonly",width=23)
                    if choices else ttk.Entry(master,textvariable=var,width=26))
            widget.grid(row=i,column=1,padx=8,pady=4)
            first=first or widget
        return first
    def validate(self):
        try:
            data={k:v.get().strip() for k,v in self.vars.items()}
            self.result=self.parse(data) if self.parse else data
            return True
        except (ValueError,TypeError) as e:
            messagebox.showerror("Провери полетата",str(e),parent=self)
            return False
    def cancel(self,event=None):
        if self.focus_get() is not None and not getattr(self,"accepted",False):self.result=None
        super().cancel(event)
    def apply(self):self.accepted=True


class ExportView(Form):
    def __init__(self,app,fields):
        self.app=app
        super().__init__(app.root,"Износ за KiCad • изглед отгоре",fields)

    def body(self,master):
        first=super().body(master)
        canvas=tk.Canvas(master,width=400,height=245,bg="#f3f6f5",highlightthickness=0)
        canvas.grid(row=len(self.fields),column=0,columnspan=2,padx=8,pady=8,sticky="ew")
        def draw(*_):
            canvas.delete("all")
            mirror=self.vars["view"].get()=="Отдолу"
            ang=math.radians(int(self.vars["turn"].get()))
            c,s=math.cos(ang),math.sin(ang)
            def transform(pt):
                x,y=pt
                if mirror:x=-x
                return (x*c-y*s,x*s+y*c)
            polygons=[[transform(pt) for pt in corners(p)] for p in self.app.pads]
            body=self.app.st["body"]
            outline=list(map(transform,body_points(body)))
            xs,ys=zip(*(pt for polygon in polygons+[outline] for pt in polygon))
            zoom=min(360/max(max(xs)-min(xs),.01),205/max(max(ys)-min(ys),.01))
            def screen(pt):return (200+(pt[0]-(min_x+max_x)/2)*zoom,122+(pt[1]-(min_y+max_y)/2)*zoom)
            min_x,max_x,min_y,max_y=min(xs),max(xs),min(ys),max(ys)
            if outline:
                canvas.create_polygon([v for pt in outline for v in screen(pt)],outline="#b06320",fill="",dash=(5,2))
            for p,polygon in zip(self.app.pads,polygons):
                color="#c27a2a" if p.kind=="EP" else "#298476"
                canvas.create_polygon([v for pt in polygon for v in screen(pt)],outline=color,fill="#d1e6e1" if p.kind!="EP" else "#f2dcba")
                x,y=screen(transform((p.x,p.y)))
                if p.kind in ("THT","NPTH"):
                    hole=[screen(transform(pt)) for pt in hole_outline(p,self.app.st["scale"])]
                    canvas.create_polygon(hole,outline=color,fill="#f3f6f5")
                if p.num:canvas.create_text(x,y,text=p.num,font=("Segoe UI",8,"bold"),fill=INK)
        for var in self.vars.values():var.trace_add("write",draw)
        draw()
        return first


class Studio:
    def __init__(self,root):
        self.root=root
        root.title("Pad Studio • PDF → KiCad")
        root.geometry("1250x820")
        root.minsize(910,600)
        root.configure(bg="#e9eff0")
        style=ttk.Style()
        style.theme_use("clam")
        style.configure(".",font=("Segoe UI",10))
        style.configure("TButton",padding=(8,5))
        style.configure("Accent.TButton",background=TEAL,foreground="white")
        style.map("Accent.TButton",background=[("active","#005e57")])
        style.configure("TLabelframe.Label",foreground=TEAL,font=("Segoe UI",10,"bold"))
        self.doc=None
        self.dirty=False
        self.path=None
        self.source_path=None
        self.model_window=None
        self.last_provider="Автоматично"
        self.session_keys={}
        self.model_choices={}
        self.states={}
        self.candidates=[]
        self.slots=[]
        self.pts=[]
        self.hints=[]
        self.z=1
        self.photo=None
        self.hist=[]
        self.future=[]
        self.mode="select"
        self.filename=tk.StringVar()
        self.pageinput=tk.StringVar()
        self.status=tk.StringVar()
        self.info=tk.StringVar()
        self.modebuttons={}
        self.drag=None
        bar=tk.Frame(root,bg=INK,padx=12,pady=8)
        bar.pack(fill="x")
        tk.Label(bar,text="Pad Studio",font=("Segoe UI",16,"bold"),bg=INK,fg="white").pack(side="left",padx=(1,18))
        for label,cmd in [("Нов по размери",self.blank),("Отвори PDF",self.open_pdf),("Отвори проект",self.open_project),("Запази проект",self.save),("Примери",self.demo),("?",self.help)]:
            ttk.Button(bar,text=label,command=cmd).pack(side="left",padx=2)
        ttk.Button(bar,text="Изнеси за KiCad",style="Accent.TButton",command=self.export).pack(side="right")
        nav=ttk.Frame(root,padding=(10,5))
        nav.pack(fill="x")
        ttk.Label(nav,textvariable=self.filename,font=("Segoe UI",10,"bold")).pack(side="left",padx=5)
        ttk.Label(nav,text="Стр.").pack(side="left")
        self.pg=ttk.Spinbox(nav,textvariable=self.pageinput,width=5,from_=1,to=1,command=self.change_page)
        self.pg.pack(side="left",padx=(2,6))
        self.pg.bind("<Return>",lambda e:self.change_page())
        for label,cmd in [("−",lambda:self.zoom(.8)),("+",lambda:self.zoom(1.25)),("Побери",self.fit),("Отмени",self.undo),("Повтори",self.redo)]:
            ttk.Button(nav,text=label,width=max(3,len(label)+1),command=cmd).pack(side="left",padx=2)
        ttk.Label(nav,textvariable=self.info).pack(side="right")
        mid=ttk.Frame(root)
        mid.pack(fill="both",expand=True)
        side=ttk.Frame(mid,width=330,padding=(9,4))
        side.pack(side="right",fill="y")
        self.auto_button=ttk.Button(side,text="Автоматично с модел…",style="Accent.TButton",command=self.automatic)
        self.auto_button.pack(fill="x",pady=(0,5))
        tools=ttk.LabelFrame(side,text="Работа върху чертежа",padding=5)
        tools.pack(fill="x")
        for i,(key,label) in enumerate([("region","Област за търсене"),("cal","Калибрирай"),("group","Добави подобни"),("one","Една площадка"),("slot","Крепеж / отвор"),("grid","Точен масив"),("poly","Многоъгълна площадка"),("body","Контур на корпус"),("origin","Начало (0, 0)"),("bodypoly","Корпус по точки"),("table","Покажи таблица"),("select","Избор")]):
            btn=ttk.Button(tools,text=label,command=lambda k=key:self.setmode(k))
            btn.grid(row=i//2,column=i%2,sticky="ew",padx=2,pady=2)
            self.modebuttons[key]=btn
        tools.columnconfigure((0,1),weight=1)
        frame=ttk.LabelFrame(side,text="Площадки",padding=5)
        frame.pack(fill="both",expand=True,pady=(8,0))
        self.tree=ttk.Treeview(frame,columns=("num","kind","size"),show="headings",height=6,selectmode="extended")
        for key,title,width in [("num","№",48),("kind","Тип",52),("size","Размер, mm",135)]:
            self.tree.heading(key,text=title)
            self.tree.column(key,width=width,anchor="center")
        sbar=ttk.Scrollbar(frame,orient="vertical",command=self.tree.yview)
        self.tree.configure(yscrollcommand=sbar.set)
        sbar.pack(side="right",fill="y")
        self.tree.pack(fill="both",expand=True)
        self.tree.bind("<<TreeviewSelect>>",lambda e:self.overlay())
        self.tree.bind("<Double-1>",lambda e:self.edit())
        self.tree.bind("<Delete>",lambda e:self.delete())
        actions=ttk.Frame(side)
        actions.pack(fill="x",pady=4)
        for s,cmd in [("Промени",self.edit),("Номерация",self.renumber),("Премахни",self.delete)]:
            ttk.Button(actions,text=s,command=cmd).pack(side="left",expand=True,fill="x")
        ttk.Button(side,text="Задай точна стъпка на избраните",command=self.align).pack(fill="x")
        repeat=ttk.Frame(side)
        repeat.pack(fill="x",pady=2)
        ttk.Button(repeat,text="Копирай по отстояние",command=self.copy_at_offset).pack(side="left",expand=True,fill="x")
        ttk.Button(repeat,text="Раздели контакт",command=self.split_contact).pack(side="left",expand=True,fill="x")
        surface=ttk.Frame(mid)
        surface.pack(side="left",fill="both",expand=True)
        cv=self.cv=tk.Canvas(surface,background="#c9d4d7",highlightthickness=0)
        sx=ttk.Scrollbar(surface,orient="horizontal",command=cv.xview)
        sy=ttk.Scrollbar(surface,orient="vertical",command=cv.yview)
        cv.configure(xscrollcommand=sx.set,yscrollcommand=sy.set)
        cv.grid(row=0,column=0,sticky="nsew")
        sx.grid(row=1,column=0,sticky="ew")
        sy.grid(row=0,column=1,sticky="ns")
        surface.rowconfigure(0,weight=1)
        surface.columnconfigure(0,weight=1)
        cv.bind("<ButtonPress-1>",self.press)
        cv.bind("<B1-Motion>",self.motion)
        cv.bind("<Motion>",self.hover)
        cv.bind("<ButtonRelease-1>",self.release)
        cv.bind("<ButtonPress-3>",lambda e:cv.scan_mark(e.x,e.y))
        cv.bind("<B3-Motion>",lambda e:cv.scan_dragto(e.x,e.y,gain=1))
        cv.bind("<MouseWheel>",self.wheel)
        root.bind("<Escape>",lambda e:self.setmode("select"))
        cv.bind("<Return>",lambda e:self.finish_poly())
        root.bind("<Control-z>",lambda e:self.undo())
        root.bind("<Control-y>",lambda e:self.redo())
        root.bind("<Control-s>",lambda e:self.save())
        root.bind("<Control-o>",lambda e:self.open_pdf())
        tk.Label(root,textvariable=self.status,anchor="w",bg=INK,fg="white",padx=12,pady=7,wraplength=900).pack(fill="x")
        root.protocol("WM_DELETE_WINDOW",self.close)
        root.update_idletasks()
        self.demo()
        root.after(100,self.fit)

    @property
    def st(self):return self.states.setdefault(self.page,state())
    @property
    def pads(self):return self.st["pads"]
    def discard(self):
        if not self.dirty:return True
        ans=messagebox.askyesnocancel("Проект","Да запазя ли промените в проекта?",parent=self.root)
        return self.save() if ans else ans is False
    def close(self):
        if self.model_window:
            self.model_window.close()
            if self.model_window:return
        if self.discard():self.root.destroy()
    def automatic(self):
        from assistant_ui import ModelWindow
        if self.model_window:
            self.model_window.window.lift()
        else:
            self.model_window=ModelWindow(self)
    def install(self,data,label,page=0,states=None,path=None,source_path=None):
        doc=pdf.open(stream=data,filetype="pdf")
        if doc.needs_pass or not 0<=page<len(doc):
            doc.close()
            raise ValueError("PDF файлът е заключен или страницата липсва.")
        if self.doc:self.doc.close()
        self.doc,self.pdfdata,self.label,self.path,self.page=doc,data,label,path,page
        self.source_path=source_path
        self.states=states or {}
        self.dirty=False
        self.filename.set(label[:42])
        self.pg.configure(to=len(doc))
        self.enter_page()
    def enter_page(self):
        self.pageinput.set(str(self.page+1))
        self.hist,self.future=[],[]
        self.candidates=[]
        self.slots=[]
        self.hints=[]
        self.drag=None
        self.setmode("select")
        if self.st["region"]:self.scan()
        self.fit()
        self.refresh()
        if not self.st["region"]:self.setmode("region")
    def change_page(self):
        try:p=int(self.pageinput.get())-1
        except ValueError:p=-1
        if 0<=p<len(self.doc) and p!=self.page:
            self.page=p
            self.enter_page()
        else:self.pageinput.set(str(self.page+1))
    def demo(self):
        if self.discard():self.install(demo_pdf(),"Учебни чертежи")
    def blank(self):
        fields=[("w","Работна ширина, mm","40",None),("h","Работна височина, mm","30",None)]
        def dimensions(d):
            w,h=number(d["w"]),number(d["h"])
            if min(w,h)<=0 or min(w,h)/max(w,h)<.01:
                raise ValueError("Въведи положителни размери със съотношение до 100:1.")
            return w,h
        dims=Form(self.root,"Нов отпечатък по размери",fields,dimensions).result
        if not dims or not self.discard():return
        w,h=dims
        scale=max(w,h)/900
        with pdf.open() as doc:
            doc.new_page(width=w/scale,height=h/scale)
            data=doc.tobytes()
        st=state()
        st.update(scale=scale,origin=(w/(2*scale),h/(2*scale)))
        self.install(data,"Чертеж по размери",states={0:st})
        self.setmode("one")
    def open_pdf(self):
        path=filedialog.askopenfilename(filetypes=[("PDF","*.pdf")])
        if path and self.discard():
            try:self.install(Path(path).read_bytes(),Path(path).name,source_path=path)
            except Exception as e:self.error(e)
    def error(self,e):messagebox.showerror("Pad Studio",str(e),parent=self.root)
    def save(self):
        dest=self.path or filedialog.asksaveasfilename(defaultextension=".padproj",filetypes=[("Pad Studio","*.padproj")])
        if not dest:return False
        tmp=None
        try:
            with tempfile.NamedTemporaryFile(dir=Path(dest).parent,delete=False) as t:tmp=t.name
            with zipfile.ZipFile(tmp,"w",compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr("source.pdf",self.pdfdata)
                data={i:{**st,"pads":[asdict(p) for p in st["pads"]]} for i,st in self.states.items()}
                z.writestr("project.json",json.dumps(dict(version=2,label=self.label,page=self.page,states=data),ensure_ascii=False))
            os.replace(tmp,dest)
            self.path,self.dirty=dest,False
            self.status.set("Запазен проект • "+str(dest))
            return True
        except Exception as e:self.error(e);return False
        finally:
            if tmp:Path(tmp).unlink(missing_ok=True)
    def open_project(self):
        path=filedialog.askopenfilename(filetypes=[("Pad Studio","*.padproj")])
        if not path or not self.discard():return
        try:
            with zipfile.ZipFile(path) as z:
                data=json.loads(z.read("project.json"))
                if data["version"] not in (1,2):raise ValueError("Неподдържана версия.")
                states={int(k):{**state(),**v,"pads":[Pad(**p) for p in v["pads"]]} for k,v in data["states"].items()}
                self.install(z.read("source.pdf"),data["label"],data["page"],states,path)
        except Exception as e:self.error(e)
    def record(self):
        self.hist.append(copy.deepcopy(self.st))
        self.hist=self.hist[-40:]
        self.future.clear()
        self.dirty=True
    def restore(self,src,dst):
        if not src:return
        dst.append(self.st)
        self.states[self.page]=src.pop()
        self.scan()
        self.dirty=True
        self.setmode("select")
        self.refresh()
    def undo(self):self.restore(self.hist,self.future)
    def redo(self):self.restore(self.future,self.hist)
    def zoom(self,k,e=None):
        w,h=self.cv.winfo_width(),self.cv.winfo_height()
        x,y=(e.x,e.y) if e else (w/2,h/2)
        a,b=self.cv.canvasx(x)/self.z,self.cv.canvasy(y)/self.z
        rect=self.doc[self.page].rect
        self.z=min(10,4800/max(rect.width,rect.height),max(.1,self.z*k))
        self.render()
        self.cv.xview_moveto((a*self.z-x)/self.imgwidth)
        self.cv.yview_moveto((b*self.z-y)/self.imgheight)
    def wheel(self,e):
        if e.state&4:self.zoom(1.25 if e.delta>0 else .8,e)
        else:self.cv.yview_scroll(-int(e.delta/120),"units")
    def fit(self):
        r=self.doc[self.page].rect
        self.z=max(.08,min(3,(self.cv.winfo_width()-5)/r.width,(self.cv.winfo_height()-5)/r.height))
        self.render()
        self.cv.xview_moveto(0)
        self.cv.yview_moveto(0)
    def render(self):
        pix=self.doc[self.page].get_pixmap(matrix=pdf.Matrix(self.z,self.z),alpha=False)
        self.imgwidth,self.imgheight=pix.width,pix.height
        self.photo=ImageTk.PhotoImage(Image.frombytes("RGB",(pix.width,pix.height),pix.samples))
        self.cv.delete("paper")
        self.cv.create_image(0,0,image=self.photo,anchor="nw",tags="paper")
        self.cv.tag_lower("paper")
        self.cv.configure(scrollregion=(0,0,pix.width,pix.height))
        self.overlay()
    def selected(self):return [int(i) for i in self.tree.selection() if int(i)<len(self.pads)]
    def overlay(self):
        if not self.doc:return
        cv,z=self.cv,self.z
        cv.delete("overlay")
        def coords(seq):return [v*z for v in seq]
        if self.st["body"]:
            boundary=coords([v for pt in body_points(self.st["body"]) for v in pt])
            cv.create_polygon(boundary,fill="",outline="#bb5d13",dash=(6,3),width=2,tags="overlay")
        if self.st["region"]:
            cv.create_rectangle(*coords(self.st["region"]),outline="#3681a5",dash=(6,3),width=2,tags="overlay")
        if self.mode in ("group","cal"):
            for p in self.candidates:
                cv.create_polygon(coords([v for pt in corners(p) for v in pt]),fill="",outline="#368ac3",width=1,tags="overlay")
        if self.mode=="slot":
            for item in self.slots:
                for contour in (item.outer,item.inner):
                    cv.create_polygon(coords([v for pt in corners(contour) for v in pt]),fill="",outline="#3987b4",width=2,tags="overlay")
        selected=set(self.selected())
        for i,p in enumerate(self.pads):
            color="#ce491a" if i in selected else TEAL
            cv.create_polygon(coords([v for pt in corners(p) for v in pt]),fill="",outline=color,width=3 if i in selected else 2,tags="overlay")
            if p.drill>0 and self.st["scale"] and p.kind in ("THT","NPTH"):
                hole=hole_outline(p,self.st["scale"])
                cv.create_polygon(coords([v for pt in hole for v in pt]),fill="",outline=color,width=2,tags="overlay")
            cv.create_text(p.x*z,p.y*z,text=p.num or "○",fill=color,font=("Segoe UI",9,"bold"),tags="overlay")
        if self.st["origin"]:
            x,y=coords(self.st["origin"])
            cv.create_line(x-10,y,x+10,y,fill="#9637a1",width=2,tags="overlay")
            cv.create_line(x,y-10,x,y+10,fill="#9637a1",width=2,tags="overlay")
        for x,y in self.pts:cv.create_oval(x*z-3,y*z-3,x*z+3,y*z+3,fill="#cf4912",tags="overlay")
        if len(self.pts)>1:cv.create_line(coords([v for pt in self.pts for v in pt]),fill="#cf4912",width=2,tags="overlay")
    def refresh(self,select=()):
        self.tree.delete(*self.tree.get_children())
        sc=self.st["scale"]
        for i,p in enumerate(self.pads):
            size=f"{p.w*sc:.3f} × {p.h*sc:.3f}" if sc else "—"
            self.tree.insert("","end",iid=str(i),values=(p.num,p.kind,size))
        if select:
            self.tree.selection_set([str(i) for i in select])
            self.tree.see(str(select[0]))
        self.info.set(f"{len(self.pads)} площадки   •   "+(f"{sc:.5f} mm/pt" if sc else "Без калибрация"))
        self.overlay()
    def setmode(self,key):
        self.mode=key
        self.pts=[]
        self.drag=None
        self.cv.delete("drag")
        self.cv.delete("pointer")
        self.status.set(MODES[key])
        for k,b in self.modebuttons.items():b.configure(style="Accent.TButton" if k==key else "TButton")
        self.cv.configure(cursor="arrow" if key=="select" else "crosshair")
        self.overlay()
    def point(self,e):
        return self.cv.canvasx(e.x)/self.z,self.cv.canvasy(e.y)/self.z
    def snap(self,pt):
        options=list(self.hints)
        for p in self.pads+self.candidates:
            options.append((p.x,p.y))
            if p.shape=="rect":options.extend(corners(p))
        if not options:return pt
        q=min(options,key=lambda a:math.dist(pt,a))
        return q if math.dist(pt,q)*self.z<=9 else pt
    def scan(self):
        r=self.st["region"]
        self.candidates=detect(self.doc[self.page],r) if r else []
        self.slots=paired_slots(self.doc[self.page],r) if r else []
    def press(self,e):
        self.cv.focus_set()
        pt=self.point(e)
        if self.mode in ("region","one","slot","body","table"):
            self.drag=pt
            return
        if self.mode in ("cal","poly","bodypoly","origin","grid") and not e.state&1:
            if self.mode=="cal" and not self.hints:
                page=self.doc[self.page]
                for d in page.get_drawings():
                    for it in d["items"]:
                        if it[0]=="l":
                            self.hints.extend([tuple(a*page.rotation_matrix) for a in it[1:3]])
            pt=self.snap(pt)
        if self.mode=="cal":
            self.pts.append(pt)
            self.overlay()
            if len(self.pts)==2:self.calibrate()
        elif self.mode=="origin":
            self.record();self.st["origin"]=pt;self.setmode("select")
        elif self.mode in ("poly","bodypoly"):
            self.pts.append(pt);self.overlay()
        elif self.mode=="grid":self.array(pt)
        elif self.mode=="group":
            seed=self.hit(pt,self.candidates)
            if seed:self.add_group(seed)
            else:self.status.set("Тук няма разпознат контур. Избери друга област или използвай „Една площадка“.") 
        else:
            p=self.hit(pt,self.pads)
            if p:
                i=str(self.pads.index(p))
                self.tree.selection_set(i);self.tree.see(i)
    def hit(self,pt,items):
        x,y=pt
        def inside(p):
            a=math.radians(p.angle);dx,dy=x-p.x,y-p.y
            return (abs(dx*math.cos(a)+dy*math.sin(a))<=p.w/2+2/self.z and
                    abs(-dx*math.sin(a)+dy*math.cos(a))<=p.h/2+2/self.z)
        return min((p for p in items if inside(p)),key=lambda p:p.w*p.h,default=None)
    def motion(self,e):
        if self.drag is None:return
        self.cv.delete("drag")
        self.cv.create_rectangle(*[v*self.z for v in (*self.drag,*self.point(e))],outline=TEAL,dash=(5,2),width=2,tags="drag")
    def hover(self,e):
        self.cv.delete("pointer")
        if self.mode not in ("cal","group") or self.drag:return
        x,y=self.point(e)
        if self.mode=="cal" and not e.state&1:
            a,b=self.snap((x,y))
            if (a,b)!=(x,y):
                a*=self.z;b*=self.z
                self.cv.create_oval(a-4,b-4,a+4,b+4,outline="#db4621",width=2,tags="pointer")
        elif self.mode=="group":
            seed=self.hit((x,y),self.candidates)
            if seed:
                for p in self.candidates:
                    if similar(seed,p):
                        line=[v*self.z for pt in corners(p) for v in pt]
                        self.cv.create_polygon(line,outline="#a44c12",fill="",width=2,tags="pointer")
    def release(self,e):
        if not self.drag:return
        a,b=self.drag;c,d=self.point(e)
        self.drag=None;self.cv.delete("drag")
        box=pdf.Rect(min(a,c),min(b,d),max(a,c),max(b,d)) & self.doc[self.page].rect
        small=box.width*self.z<4 or box.height*self.z<4
        if self.mode=="slot":
            if self.require_scale():
                self.place_slot((a,b) if small else ((a+c)/2,(b+d)/2),None if small else box)
            return
        if small:
            if self.mode=="one" and self.require_scale():
                self.create_one(Pad(a,b,1/self.st["scale"],1/self.st["scale"]))
            return
        r=list(box)
        if self.mode=="region":
            self.record();self.st["region"]=r;self.scan()
            self.setmode("group" if self.st["scale"] else "cal")
            self.status.set(f"Намерени контури: {len(self.candidates)}. "+MODES[self.mode])
        elif self.mode=="body":
            if not self.st["scale"]:
                self.record();self.st["body"]=r;self.setmode("select");return
            sc=self.st["scale"]
            ox,oy=self.reference()
            fields=[("w","Ширина, mm",f(box.width*sc),None),("h","Дълбочина, mm",f(box.height*sc),None),
                    ("x","Център X, mm",f(((a+c)/2-ox)*sc),None),("y","Център Y, mm",f(((b+d)/2-oy)*sc),None)]
            def body_rect(data):
                w,h=number(data["w"])/sc,number(data["h"])/sc
                if min(w,h)<=0:raise ValueError("Размерите на корпуса трябва да са положителни.")
                x,y=ox+number(data["x"])/sc,oy+number(data["y"])/sc
                return [x-w/2,y-h/2,x+w/2,y+h/2]
            r=Form(self.root,"Габарит на корпуса • F.Fab",fields,body_rect).result
            if r:
                self.record();self.st["body"]=r;self.setmode("select")
        elif self.mode=="one":
            self.create_one(Pad((r[0]+r[2])/2,(r[1]+r[3])/2,box.width,box.height))
        elif self.mode=="table":self.table(box)
    def calibrate(self):
        distance=math.dist(*self.pts)
        if distance<.1:self.pts=[];self.overlay();return
        prompt="Действително разстояние между двете точки, mm:"
        if self.pads:prompt+="\nНовият мащаб преизчислява размерите и позициите на съществуващите площадки."
        val=simpledialog.askstring("Калибрация",prompt,parent=self.root)
        try:
            if val is not None:
                new=number(val)/distance
                if new<=0:raise ValueError("Размерът трябва да е положителен.")
                self.record();self.st["scale"]=new
        except ValueError as e:self.error(e)
        self.setmode("group" if self.candidates else "region");self.refresh()
    def table(self,box):
        page=self.doc[self.page]
        zoom=min(4,800/box.width,490/box.height)
        px=page.get_pixmap(matrix=pdf.Matrix(zoom,zoom),clip=box,alpha=False)
        window=tk.Toplevel(self.root)
        window.title("Размери от техническия лист")
        img=ImageTk.PhotoImage(Image.frombytes("RGB",(px.width,px.height),px.samples))
        panel=ttk.Label(window,image=img)
        panel.image=img;panel.pack()
        data=page.get_textbox(box*page.derotation_matrix).strip()
        if data:
            t=tk.Text(window,height=5,width=48);t.insert("1.0",data);t.pack(fill="x")
        self.setmode("select")
    def next_num(self):
        return max([0]+[int(p.num) for p in self.pads if p.num.isascii() and p.num.isdecimal()])+1
    def require_scale(self):
        if self.st["scale"]>0:return True
        self.setmode("cal")
        messagebox.showinfo("Калибрация","Първо посочи двата края на известен размер и въведи стойността в mm.",parent=self.root)
        return False

    def reference(self):
        if self.st["origin"]:return self.st["origin"]
        pts=[pt for p in self.pads for pt in corners(p)]
        pts.extend(body_points(self.st["body"]))
        if not pts:return (0.,0.)
        x,y=zip(*pts)
        return (min(x)+max(x))/2,(min(y)+max(y))/2

    def placement_origin(self,p):
        if self.pads or self.st["origin"] or self.st["body"]:return self.reference()
        return (p.x,p.y)

    def pad_form(self,p,title,batch=False,position=False,copies=0):
        sc=self.st["scale"]
        ox,oy=self.placement_origin(p)
        fields=[]
        if copies>1:
            fields.append(("copies","Постави",f"Еднаквите ({copies})",[f"Еднаквите ({copies})","Само избрания"]))
        if not batch:fields.append(("num","Номер по схемата",p.num,None))
        shapes=["rect","roundrect","circle","oval"]+(["custom"] if p.shape=="custom" else [])
        fields.extend([("kind","Тип",p.kind,["SMD","EP","THT","NPTH"]),
                       ("shape","Форма",p.shape,shapes),
                       ("w","Ширина, mm",f(p.w*sc),None),
                       ("h","Височина, mm",f(p.h*sc),None),
                       ("angle","Завъртане по часовника, °",f(p.angle),None),
                       ("drill","Отвор, mm • Ø или X × Y",f(p.drill) if p.drill==p.drill_height else f"{f(p.drill)} × {f(p.drill_height)}",None),
                       ("offset","Център на отвора ΔX / ΔY, mm",f"{f(p.hole_x)} / {f(p.hole_y)}",None),
                       ("paste","Паста (SMD / EP)","Да" if p.paste else "Не",["Да","Не"]),
                       ("windows","Прозорци за паста (EP)",f"{p.windows_x}x{p.windows_y}",None),
                       ("web","Междина между прозорци, mm",f(p.web),None)])
        if position:
            fields += [("x","Център X, mm",f((p.x-ox)*sc),None),
                       ("y","Център Y надолу, mm",f((p.y-oy)*sc),None)]
        def parse(d):
            props=dict(kind=d["kind"],shape=d["shape"],w=number(d["w"])/sc,h=number(d["h"])/sc,
                       angle=number(d["angle"]),drill=0.,drill_y=None,hole_x=0.,hole_y=0.,paste=d["paste"]=="Да")
            if props["kind"] in ("THT","NPTH"):
                dx,dy=drill_size(d["drill"])
                props.update(drill=dx,drill_y=dy if dy!=dx else None)
                if props["kind"]=="THT":
                    offsets=d["offset"].split("/")
                    if len(offsets)!=2:raise ValueError("Въведи отместването като ΔX / ΔY, например 0,1 / 0.")
                    props.update(hole_x=number(offsets[0]),hole_y=number(offsets[1]))
            if props["kind"]=="EP":
                try:
                    nx,ny=map(int,d["windows"].lower().replace("×","x").replace("х","x").split("x"))
                except ValueError:raise ValueError("Въведи прозорците като 2x2 или 1x1.")
                props.update(windows_x=nx,windows_y=ny,web=number(d["web"]))
            if not batch:props["num"]=d["num"]
            if props["kind"]=="NPTH":
                props.update(shape="circle" if dx==dy else "oval",w=dx/sc,h=dy/sc,num="")
            elif props["shape"]=="circle":props["h"]=props["w"]
            if position:props.update(x=ox+number(d["x"])/sc,y=oy+number(d["y"])/sc)
            footprint("check",[replace(p,**props)],sc)
            if copies>1:props["all_copies"]=d["copies"]!="Само избрания"
            return props
        return Form(self.root,title,fields,parse).result

    def create_one(self,p):
        if not self.require_scale():return
        p.num=str(self.next_num())
        props=self.pad_form(p,"Единична площадка",position=True)
        if props is None:return
        self.record()
        if self.st["origin"] is None:self.st["origin"]=self.placement_origin(p)
        self.pads.append(replace(p,**props));self.setmode("select")
        self.refresh([len(self.pads)-1])

    def place_slot(self,pt,box):
        sc=self.st["scale"]
        slots=self.slots
        if box:
            local=paired_slots(self.doc[self.page],box)
            if len(local)>1:
                self.status.set("Огради един крепеж или щракни върху неговия център.");return
            seed=local[0] if local else None
        else:
            hit=self.hit(pt,[s.outer for s in slots])
            seed=next((s for s in slots if s.outer is hit),None)
        if seed:
            slots=[s for s in slots if seed.matches(s)]
            if not any(same_position(s.outer,seed.outer) for s in slots):slots.insert(0,seed)
            targets=[s.outer for s in slots if not any(same_position(s.outer,p) for p in self.pads)]
            if not any(same_position(t,seed.outer) for t in targets):
                self.status.set("Този крепеж вече е поставен.");return
            p=replace(seed.outer,kind="THT",num="SH",drill=seed.inner.w*sc,drill_y=seed.inner.h*sc)
        else:
            w,h=(box.width*sc,box.height*sc) if box else (1.,1.8)
            rim=min(w,h)*.2
            p=Pad(*pt,w/sc,h/sc,"oval","SH","THT",drill=w-2*rim,drill_y=h-2*rim)
            targets=[p]
        props=self.pad_form(p,"Крепеж / отвор • размери и положение",position=True,copies=len(targets))
        if props is None:return
        if not props.pop("all_copies",False):targets=[p]
        created=[replace(p,**{**props,"x":props["x"]+t.x-p.x,"y":props["y"]+t.y-p.y}) for t in targets]
        self.record()
        if self.st["origin"] is None:self.st["origin"]=self.placement_origin(p)
        first=len(self.pads)
        self.pads.extend(created)
        self.refresh(range(first,len(self.pads)))
        self.status.set(f"Добавени: {len(created)}. Посочи следващия крепеж или избери „Избор“.") 

    def copy_at_offset(self):
        ids=self.selected()
        if not ids:self.status.set("Избери една или повече площадки за копиране.");return
        if not self.require_scale():return
        fields=[("dx","Стъпка X, mm","0",None),("dy","Стъпка Y, mm","0",None),
                ("count","Брой нови копия","1",None),
                ("ids","Номера","Запази",["Запази","Поредни числа"])]
        def parse(d):
            dx,dy=number(d["dx"])/self.st["scale"],number(d["dy"])/self.st["scale"]
            n=int(d["count"])
            if (dx==0 and dy==0) or n<1 or n*len(ids)>2500:raise ValueError("Задай отстояние и от 1 до 2500 нови площадки.")
            out=[]
            num=self.next_num()
            for step in range(1,n+1):
                for i in ids:
                    p=self.pads[i]
                    q=replace(p,x=p.x+step*dx,y=p.y+step*dy)
                    if d["ids"]=="Поредни числа" and p.kind!="NPTH":
                        q.num=str(num);num+=1
                    out.append(q)
            return out
        out=Form(self.root,"Копиране по точно отстояние",fields,parse).result
        if out:
            self.record();first=len(self.pads);self.pads.extend(out);self.refresh(range(first,len(self.pads)))

    def split_contact(self):
        ids=self.selected()
        if len(ids)!=1:
            self.status.set("Избери една правоъгълна SMD площадка.");return
        i=ids[0]
        p=self.pads[i]
        if p.shape!="rect" or p.kind!="SMD":
            self.error("Разделянето е за правоъгълна SMD площадка.");return
        fields=[("names","Изводи по ред (разделени с интервал)",p.num.replace("+"," "),None),
                ("axis","Посока по локалните оси","X",["X","Y"])]
        def parse(d):
            names=d["names"].split()
            if not 2<=len(names)<=64:raise ValueError("Въведи поне два номера от символа.")
            out=[]
            nx=len(names) if d["axis"]=="X" else 1
            ny=len(names) if d["axis"]=="Y" else 1
            w,h=p.w/nx,p.h/ny
            for j,name in enumerate(names):
                u=(j%nx-(nx-1)/2)*w
                v=(j//nx-(ny-1)/2)*h
                x,y=local_point(p,u,v)
                out.append(replace(p,num=name,w=w,h=h,x=x,y=y))
            return out
        out=Form(self.root,"Обща мед • изводи на една и съща мрежа",fields,parse).result
        if out:
            self.record();self.pads[i:i+1]=out;self.refresh(range(i,i+len(out)))

    def finish_poly(self):
        if self.mode not in ("poly","bodypoly") or len(self.pts)<3:return
        pts=self.pts[:]
        from geometry import simple_polygon
        if not simple_polygon(pts):self.error("Контурът се пресича или съдържа съвпадащи върхове.");return
        if self.mode=="bodypoly":
            self.record();self.st["body"]=pts;self.setmode("select");return
        xx,yy=zip(*pts);w=max(xx)-min(xx);h=max(yy)-min(yy)
        if min(w,h)<.1:return
        x=(max(xx)+min(xx))/2;y=(max(yy)+min(yy))/2
        self.create_one(Pad(x,y,w,h,"custom",points=[((a-x)/w,(b-y)/h) for a,b in pts]))

    def edit(self):
        ids=self.selected()
        if not ids or not self.require_scale():return
        group=[self.pads[i] for i in ids]
        # A group edit applies one common pad definition; preserve each polygon.
        if len({p.shape=="custom" for p in group})>1:
            self.error("Избери многоъгълните площадки отделно.");return
        props=self.pad_form(group[0],f"Свойства • {len(group)} бр.",batch=len(group)>1,position=len(group)==1)
        if props is None:return
        if len(group)>1:
            try:footprint("check",[replace(p,**props) for p in group],self.st["scale"])
            except ValueError as exc:self.error(exc);return
        self.record()
        if len(group)==1 and self.st["origin"] is None:
            self.st["origin"]=self.reference()
        for i in ids:self.pads[i]=replace(self.pads[i],**props)
        self.refresh(ids)

    def delete(self):
        ids=set(self.selected())
        if ids:
            self.record();self.st["pads"]=[p for i,p in enumerate(self.pads) if i not in ids];self.refresh()

    def order_fields(self):
        return [("order","Ред на номериране","По редове",["По редове","По колони","Обратно на часовника","По часовника","BGA"]),
                ("start","Първи номер",str(self.next_num()),None)]
    def labels(self,group,seed,d):
        start=int(d["start"])
        if start<0:raise ValueError("Първият номер трябва да е ≥ 0.")
        return numbering(group,seed,{"По редове":"rows","По колони":"cols","Обратно на часовника":"CCW","По часовника":"CW","BGA":"BGA"}[d["order"]],start)
    def add_group(self,seed):
        if not self.require_scale():return
        group=[p for p in self.candidates if similar(seed,p) and not any(same_position(p,q) for q in self.pads)]
        if seed not in group:
            self.status.set("Площадката вече е добавена.");return
        sc=self.st["scale"]
        fields=[("all","Добави",f"Всички подобни ({len(group)})",[f"Всички подобни ({len(group)})","Само избраната"]),
                ("w","Точна ширина, mm",f(seed.w*sc),None),
                ("h","Точна височина, mm",f(seed.h*sc),None)]+self.order_fields()
        def parse(d):
            items=group if d["all"]!="Само избраната" else [seed]
            w,h=number(d["w"]),number(d["h"])
            if min(w,h)<=0:raise ValueError("Размерите трябва да са положителни.")
            if seed.shape=="circle":h=w
            return [replace(p,w=w/sc,h=h/sc,num=n) for p,n in zip(items,self.labels(items,seed,d))]
        items=Form(self.root,"Група от посочения контур",fields,parse).result
        if not items:return
        start=len(self.pads);self.record();self.pads.extend(items);self.refresh(range(start,len(self.pads)))
        self.status.set(f"Добавени площадки: {len(items)}. Избери следваща група или промени типа на избраните.")

    def renumber(self):
        ids=self.selected()
        if not ids:return
        items=[self.pads[i] for i in ids if self.pads[i].kind!="NPTH"]
        if not items:return
        # The focus row can be changed independently of the extended selection.
        fields=[("first","Започни от площадка",items[0].num,list(dict.fromkeys(p.num for p in items)))]+self.order_fields()
        fields[-1]=("start","Първи номер","1",None)
        def parse(d):return self.labels(items,next(p for p in items if p.num==d["first"]),d)
        labels=Form(self.root,"Номерация на избраните",fields,parse).result
        if labels:
            self.record()
            for p,n in zip(items,labels):p.num=n
            self.refresh(ids)

    def array(self,pt):
        if not self.require_scale():return
        fields=[("nx","Колони","4",None),("ny","Редове","1",None),("dx","Стъпка X, mm","1.27",None),
                ("dy","Стъпка Y, mm","1.27",None),("w","Ширина, mm","0.8",None),("h","Височина, mm","1.5",None),
                ("shape","Форма","rect",["rect","circle","roundrect","oval"])]+self.order_fields()
        def parse(d):
            nx,ny=int(d["nx"]),int(d["ny"])
            if min(nx,ny)<1 or nx*ny>2500:raise ValueError("Допустими са от 1 до 2500 площадки.")
            sc=self.st["scale"];w,h=number(d["w"])/sc,number(d["h"])/sc
            dx,dy=number(d["dx"])/sc,number(d["dy"])/sc
            if min(w,h)<=0 or (dx==0 and nx>1) or (dy==0 and ny>1):raise ValueError("Провери размерите и стъпката.")
            if d["shape"]=="circle":h=w
            group=[Pad(pt[0]+j*dx,pt[1]+i*dy,w,h,d["shape"]) for i in range(ny) for j in range(nx)]
            for p,n in zip(group,self.labels(group,group[0],d)):p.num=n
            return group
        group=Form(self.root,"Точен масив от първия център",fields,parse).result
        if group:
            i=len(self.pads);self.record();self.pads.extend(group);self.setmode("select");self.refresh(range(i,len(self.pads)))

    def align(self):
        ids=self.selected()
        if len(ids)<2:
            self.status.set("Избери поне две площадки от една правоъгълна решетка.");return
        group=[self.pads[i] for i in ids]
        sc=self.st["scale"]
        if not self.require_scale():return
        levels=[clusters([getattr(p,k) for p in group],min(getattr(p,s) for p in group)*.35)
                for k,s in (("x","w"),("y","h"))]
        fields=[]
        for axis,values in zip("xy",levels):
            if len(values)>1:
                gaps=[b-a for a,b in zip(values,values[1:])]
                fields.append((axis,f"Стъпка {axis.upper()}, mm",f(min(gaps)*sc),None))
        if not fields:return
        def parse(d):
            result=[]
            for axis,values in zip("xy",levels):
                if axis not in d:
                    result.append([values[0]]);continue
                pitch=number(d[axis])/sc
                if pitch<=0:raise ValueError("Стъпката трябва да е положителна.")
                # Infer empty tracks from multiples of the smallest observed gap.
                base=min(b-a for a,b in zip(values,values[1:]))
                tracks=[0]
                for a,b in zip(values,values[1:]):tracks.append(tracks[-1]+max(1,round((b-a)/base)))
                mid=(values[0]+values[-1])/2
                result.append([mid+(i-tracks[-1]/2)*pitch for i in tracks])
            return result
        target=Form(self.root,"Точна стъпка • запазва центъра на групата",fields,parse).result
        if target:
            self.record()
            for p in group:
                for axis,values,new in zip("xy",levels,target):
                    i=min(range(len(values)),key=lambda i:abs(values[i]-getattr(p,axis)))
                    setattr(p,axis,new[i])
            self.refresh(ids)

    def export(self):
        if not self.pads:self.error("Добави поне една площадка.");return
        if not self.require_scale():return
        dest=filedialog.asksaveasfilename(title="Файл за библиотека .pretty",defaultextension=".kicad_mod",filetypes=[("KiCad footprint","*.kicad_mod")])
        if not dest:return
        fields=[("view","Изглед в PDF","Отдолу" if self.st["mirror"] else "Отгоре",["Отгоре","Отдолу"]),
                ("turn","Завърти по часовника, °",str(self.st.get("turn",0)),["0","90","180","270"])]
        opts=ExportView(self,fields).result
        if opts is None:return
        try:
            mirror=opts["view"]=="Отдолу"
            turn=int(opts["turn"])
            data=footprint(Path(dest).stem,self.pads,self.st["scale"],self.st["body"],self.st["origin"],mirror,turn)
            atomic_write(dest,data)
            if self.st["mirror"]!=mirror or self.st.get("turn",0)!=turn:
                self.record();self.st.update(mirror=mirror,turn=turn)
            self.status.set("Записан отпечатък • "+str(dest))
        except Exception as e:self.error(e)

    def help(self):
        messagebox.showinfo("Работа с Pad Studio",
            "1. Отвори PDF и избери страницата с препоръчания отпечатък. Огради площадките чрез „Област за търсене“.\n\n"
            "2. Калибрирай чрез две точки на известен размер. Ctrl + колелце увеличава, десен бутон и влачене мести чертежа. Използвай дълъг размер за по-точно прихващане.\n\n"
            "3. „Добави подобни“: щракни върху първия контакт. Потвърди броя, точните размери и номерацията. Използвай „Точен масив“ за точна стъпка по таблица.\n\n"
            "4. За термична площадка избери EP и номера ѝ от символа. „Крепеж / отвор“ разпознава двойни овални контури или приема център и размери. THT е метализиран, NPTH е неметализиран. Въведи диаметър или X × Y за прорез.\n\n"
            "5. Двоен клик върху ред редактира размери и център. Ctrl / Shift избира група за еднакви свойства. „Контур на корпус“ задава правоъгълник F.Fab. „Начало“ задава нулата.\n\n"
            "6. Провери размерите, стъпката и номерата спрямо техническия лист. Запази проекта за повторна работа или изнеси .kicad_mod в папка на библиотека .pretty.\n\n"
            "Учебният PDF има три страници: QFN с EP, BGA и проходен конектор. На всяка има размер 4,00 mm за калибриране.",parent=self.root)


if __name__=="__main__":
    root=tk.Tk()
    app=Studio(root)
    if len(sys.argv)==2 and Path(sys.argv[1]).suffix.lower()==".pdf":
        source=Path(sys.argv[1]).resolve()
        try:app.install(source.read_bytes(),source.name,source_path=source)
        except (OSError,ValueError) as error:app.error(error)
    root.mainloop()
