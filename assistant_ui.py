"""Model selection and live monitoring for the manual footprint editor."""
import json
import multiprocessing
import os
import queue
import threading
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk
from engine import RATES, rate_id, usage_label
from geometry import body_points, corners, hole_outline, pdf
from pad_auto import new_run, run_job
from pattern import compile_pattern
from providers import AUTO, BASE, credentials, list_models


class ModelWindow:
    def __init__(self, app):
        self.app = app
        self.window = w = tk.Toplevel(app.root)
        w.title("Pad Studio • Автоматичен корпус")
        w.transient(app.root)
        w.geometry("1010x710")
        w.minsize(790, 560)
        w.protocol("WM_DELETE_WINDOW", self.close)
        w.grab_set()
        self.provider = tk.StringVar(w, app.last_provider)
        self.key = tk.StringVar(w, app.session_keys.get(app.last_provider, ""))
        self.submitted = None
        self.model = tk.StringVar(w)
        self.variant = tk.StringVar(w)
        self.catalog_info = tk.StringVar(w)
        self.stage = tk.StringVar(w, "Готов за избор на модел")
        self.metrics = tk.StringVar(w)
        self.drawing_label = tk.StringVar(w, app.label)
        label = Path(app.label).name
        parent = Path(app.source_path or app.path).parent if app.source_path or app.path else Path.home() / "Documents"
        self.destination = tk.StringVar(w, str(parent / (Path(label).stem + "-PadAuto")))
        self.messages = queue.Queue()
        self.revision = 0
        self.lookup_timer = None
        self.account = None
        self.process = None
        self.run = None
        self.report = {}
        self.stamp = None
        self.shown_events = 0
        self.latest_view = None
        self.photo = None
        self.pad_spec = None
        self.view_timer = None

        settings = ttk.Frame(w, padding=(12, 9))
        settings.pack(fill="x")
        settings.columnconfigure(1, weight=1)
        settings.columnconfigure(3, weight=1)
        def field(row, col, label, widget):
            ttk.Label(settings, text=label).grid(row=row, column=col, sticky="w", padx=(4, 8))
            widget.grid(row=row, column=col+1, sticky="ew", padx=(0, 10), pady=3)
            return widget
        self.provider_box = field(0, 0, "Доставчик", ttk.Combobox(settings, textvariable=self.provider, values=[AUTO, *BASE], state="readonly"))
        self.key_box = field(0, 2, "API ключ", ttk.Entry(settings, textvariable=self.key, show="•", exportselection=False))
        self.reload = ttk.Button(settings, text="Зареди модели", command=self.schedule_lookup)
        self.reload.grid(row=0, column=4, sticky="ew")
        self.model_box = field(1, 0, "Модел", ttk.Combobox(settings, textvariable=self.model, state="readonly", width=27))
        self.variant_box = field(1, 2, "Вариант от PDF", ttk.Entry(settings, textvariable=self.variant))
        self.start_button = ttk.Button(settings, text="Създай корпус", style="Accent.TButton", command=self.start)
        self.start_button.grid(row=1, column=4, sticky="ew")
        ttk.Label(settings, text="Резултати в").grid(row=2, column=0, sticky="w", padx=4)
        self.dest_box = ttk.Entry(settings, textvariable=self.destination)
        self.dest_box.grid(row=2, column=1, columnspan=3, sticky="ew", padx=(0, 10))
        self.browse = ttk.Button(settings, text="Избери папка", command=self.choose_folder)
        self.browse.grid(row=2, column=4, sticky="ew")
        ttk.Label(settings, textvariable=self.catalog_info, wraplength=735).grid(row=3, column=0, columnspan=5, sticky="w", padx=4, pady=(5,0))
        self.controls = [self.provider_box, self.key_box, self.model_box, self.variant_box, self.dest_box, self.browse, self.reload]

        self.tabs = ttk.Notebook(w)
        self.tabs.pack(expand=True, fill="both", padx=12)
        self.paper = tk.Canvas(self.tabs, background="#e3e9e9", highlightthickness=0)
        self.copper = tk.Canvas(self.tabs, background="#edf3f1", highlightthickness=0)
        self.tabs.add(self.paper, text="Чертеж")
        self.tabs.add(self.copper, text="Предложени площадки", state="disabled")
        self.paper.bind("<Configure>", self.schedule_view)
        self.copper.bind("<Configure>", self.schedule_view)
        self.tabs.bind("<<NotebookTabChanged>>", self.schedule_view)
        ttk.Label(w, textvariable=self.drawing_label).pack(anchor="w", padx=15)
        progress = ttk.Frame(w, padding=(12, 4))
        progress.pack(fill="x")
        ttk.Label(progress, textvariable=self.stage, font=("Segoe UI", 10, "bold")).pack(side="left")
        ttk.Label(progress, textvariable=self.metrics).pack(side="right")
        log_area = ttk.Frame(w, padding=(12, 0))
        log_area.pack(fill="x")
        self.log = tk.Text(log_area, height=5, wrap="word", state="disabled", font=("Segoe UI", 9))
        scroll = ttk.Scrollbar(log_area, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log.pack(side="left", fill="x", expand=True)
        foot = ttk.Frame(w, padding=(12, 7))
        foot.pack(fill="x")
        self.back = ttk.Button(foot, text="Към ръчна работа", command=self.close)
        self.back.pack(side="left")
        self.stop_button = ttk.Button(foot, text="Спри след текущата заявка", command=self.stop)
        self.stop_button.pack(side="left", padx=4)
        self.folder = ttk.Button(foot, text="Отвори резултата", command=lambda: os.startfile(self.run))
        self.folder.pack(side="right")
        self.edit = ttk.Button(foot, text="Редактирай площадките", command=self.edit_result)
        self.edit.pack(side="right", padx=4)
        for btn in (self.folder, self.edit, self.stop_button, self.start_button):
            btn.state(["disabled"])
        self.key.trace_add("write", self.schedule_lookup)
        self.provider.trace_add("write", self.provider_changed)
        self.model.trace_add("write", self.selection_changed)
        self.key_box.bind("<Return>", self.schedule_lookup)
        self.schedule_lookup()
        self.poll_timer = w.after(150, self.poll)

    def choose_folder(self):
        folder = filedialog.askdirectory(parent=self.window, title="Папка за автоматичните корпуси")
        if folder:
            self.destination.set(folder)

    def schedule_lookup(self, *_):
        if self.process:
            return
        self.revision += 1
        self.account = None
        self.model_box.configure(values=())
        self.model.set("")
        if self.lookup_timer is not None:
            self.window.after_cancel(self.lookup_timer)
        self.catalog_info.set("Проверка на ключа…")
        self.lookup_timer = self.window.after(650, self.lookup)

    def provider_changed(self, *_):
        chosen = self.provider.get()
        typed = self.key.get().strip()
        if chosen != AUTO and (not typed or (self.submitted and self.submitted[0] != chosen and self.submitted[1] == typed)):
            self.key.set(self.app.session_keys.get(chosen, ""))
        self.schedule_lookup()

    def lookup(self):
        self.lookup_timer = None
        try:
            provider, key = credentials(self.provider.get(), self.key.get())
        except ValueError as exc:
            self.catalog_info.set(str(exc))
            return
        generation = self.revision
        self.submitted = (provider, key)
        self.catalog_info.set(f"Зареждане на моделите от {provider}…")
        def fetch():
            try:
                models, excluded = list_models(provider, key)
                result = (models, excluded, None)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                result = ([], [], str(exc).replace(key, "[ключ]"))
            self.messages.put((generation, provider, key, result))
        threading.Thread(target=fetch, daemon=True).start()

    def catalog_ready(self, generation, provider, key, result):
        if generation != self.revision:
            return
        models, excluded, error = result
        if error:
            self.catalog_info.set(f"{provider} · {error}")
            return
        source = "въведен ключ" if self.key.get().strip() else "ключ от средата"
        info = f"{provider} · {source} · съвместими модели: {len(models)}."
        if excluded:
            info += " Само текст: " + ", ".join(excluded) + "."
        if "deepseek-flash" in models:
            info += " deepseek-flash е DeepSeek V4.1 Flash."
        self.catalog_info.set(info)
        self.account = (provider, key)
        self.app.last_provider = provider
        if self.key.get().strip():
            self.app.session_keys[provider] = key
        else:
            self.app.session_keys.pop(provider, None)
        self.model_box.configure(values=models)
        previous = self.app.model_choices.get(provider)
        self.model.set(previous if previous in models else (models[0] if models else ""))

    def selection_changed(self, *_):
        if self.account and self.model.get():
            self.app.model_choices[self.account[0]] = self.model.get()
        self.start_button.state(["!disabled"] if self.account and self.model.get() and not self.process else ["disabled"])
        if not self.run and self.model.get():
            self.metrics.set("Цена по отчетените токени" if rate_id(self.model.get()) in RATES else "Отчитат се токени · липсва местна тарифа")

    def start(self):
        if self.process or not self.account or self.model.get() not in self.model_box.cget("values"):
            return
        try:
            if not self.destination.get().strip():
                raise ValueError("Избери папка за резултата.")
            run = new_run(Path(self.destination.get()).expanduser().resolve())
            ctx = multiprocessing.get_context("spawn")
            self.stop_event = ctx.Event()
            worker = ctx.Process(target=run_job, args=(self.app.pdfdata, self.app.label, self.variant.get().strip(),
                                 self.model.get(), self.account[1], run, self.stop_event))
            worker.start()
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showerror("Стартиране", str(exc), parent=self.window)
            return
        self.run, self.process = run, worker
        self.report, self.stamp, self.shown_events = {}, None, 0
        self.pad_spec = self.latest_view = None
        self.tabs.select(self.paper)
        self.tabs.tab(self.copper, state="disabled")
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        for widget in [*self.controls, self.start_button, self.edit, self.folder]:
            widget.state(["disabled"])
        self.stop_button.state(["!disabled"])
        self.stage.set("Обработка на PDF…")
        self.metrics.set(self.model.get())
        self.schedule_view()

    def stop(self):
        if self.process:
            self.stop_event.set()
            self.stop_button.state(["disabled"])
            self.stage.set("Спиране след текущата заявка…")

    def poll(self):
        try:
            while not self.messages.empty():
                self.catalog_ready(*self.messages.get_nowait())
            if self.process:
                finished = not self.process.is_alive()
                path = self.run / "report.json"
                if path.exists():
                    stamp = path.stat().st_mtime_ns
                    if stamp != self.stamp or finished:
                        data = json.loads(path.read_text(encoding="utf-8"))
                        self.show_progress(data)
                        self.stamp = stamp
                if finished:
                    self.process.join()
                    self.process.close()
                    self.process = None
                    for widget in self.controls:
                        widget.state(["!disabled"])
                    self.stop_button.state(["disabled"])
                    self.folder.state(["!disabled"])
                    self.selection_changed()
                    if self.report.get("status") not in ("complete", "failed", "needs_review", "cancelled"):
                        self.stage.set("Обработката прекъсна преди окончателния отчет.")
        except (OSError, json.JSONDecodeError):
            pass
        finally:
            self.poll_timer = self.window.after(250, self.poll)

    def show_progress(self, data):
        self.report = data
        events = data.get("events", [])
        if len(events) > self.shown_events:
            self.log.configure(state="normal")
            for event in events[self.shown_events:]:
                self.log.insert("end", event["time"] + "   " + event["message"] + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")
            self.shown_events = len(events)
        calls = data["calls"]
        counts = sum(c["input"] + c["output"] for c in calls)
        self.metrics.set(f"{data['model']}  ·  {len(calls)} заявки  ·  {counts:,} токена  ·  {usage_label(data)}")
        titles = {"complete":"Корпусът е готов", "needs_review":"Необходима е ръчна проверка",
                  "cancelled":"Обработката е спряна", "failed":"Грешка при обработката"}
        self.stage.set(titles.get(data["status"]) or ("Спиране след текущата заявка…" if self.stop_event.is_set() else data["progress"].split(" · ")[0]))
        views = data.get("inspections", [])
        if views and self.latest_view != views[-1]:
            self.latest_view = views[-1]
            self.schedule_view()
        spec = data.get("candidate")
        if spec and self.pad_spec != spec:
            _, self.pads = compile_pattern(spec, set(spec["pages"]))
            self.pad_spec = spec
            self.tabs.tab(self.copper, state="normal")
            self.schedule_view()
        if data["status"] == "complete":
            self.tabs.select(self.copper)
            self.edit.state(["!disabled"] if self.registration() else ["disabled"])

    def schedule_view(self, *_):
        if self.view_timer is not None:
            self.window.after_cancel(self.view_timer)
        self.view_timer = self.window.after(70, self.draw_view)

    def draw_view(self):
        self.view_timer = None
        if self.tabs.select() == str(self.copper) and self.pad_spec:
            self.draw_pads()
            self.drawing_label.set(self.pad_spec["name"] + (" · потвърден корпус" if self.report.get("status") == "complete" else " · предложение за проверка"))
            return
        view = self.latest_view or {"page": self.app.page + 1}
        page = self.app.doc[view["page"] - 1]
        rect = page.rect
        if view.get("box"):
            roi = pdf.Rect(view["box"]).normalize() & rect
            if not roi.is_empty:
                rect = (roi + (-8, -8, 8, 8)) & rect
        w, h = self.paper.winfo_width(), self.paper.winfo_height()
        zoom = min(w / rect.width, h / rect.height, 5)
        pix = page.get_pixmap(matrix=pdf.Matrix(zoom, zoom), clip=rect, colorspace=pdf.csRGB, alpha=False, annots=False)
        if pix.width and pix.height:
            self.photo = ImageTk.PhotoImage(Image.frombytes("RGB", (pix.width, pix.height), pix.samples), master=self.window)
            self.paper.delete("all")
            self.paper.create_image(w/2, h/2, image=self.photo)
        self.drawing_label.set(f"{self.app.label} · страница {view['page']}" + (" · област на проверката" if view.get("box") else ""))

    def draw_pads(self):
        canvas = self.copper
        canvas.delete("all")
        outline = body_points(self.pad_spec.get("body_box") or self.pad_spec.get("body_polygon"))
        shapes = [corners(p) for p in self.pads]
        xs, ys = zip(*(point for polygon in [*shapes, outline] for point in polygon))
        w, h = canvas.winfo_width(), canvas.winfo_height()
        scale = max(.01, min((w-32)/max(.001,max(xs)-min(xs)), (h-32)/max(.001,max(ys)-min(ys))))
        dx, dy = w/2-(min(xs)+max(xs))*scale/2, h/2-(min(ys)+max(ys))*scale/2
        def screen(points):
            return [(dx+x*scale,dy+y*scale) for x,y in points]
        if outline:
            canvas.create_polygon(screen(outline), fill="", outline="#ac671e", width=2)
        for p, shape in zip(self.pads, shapes):
            canvas.create_polygon(screen(shape), fill="#a2d4c7", outline="#266454")
            if p.kind in ("THT","NPTH"):
                canvas.create_polygon(screen(hole_outline(p,1)),fill="#edf3f1",outline="#266454")
            if p.num and min(p.w,p.h)*scale >= 11:
                canvas.create_text(screen([(p.x,p.y)])[0], text=p.num, font=("Segoe UI",8))

    def registration(self):
        return next((r for r in self.report.get("registered_outlines", []) if not r["mismatches"]), None)

    def edit_result(self):
        reg = self.registration()
        if self.process or self.report.get("status") != "complete" or not reg:
            return
        app = self.app
        page = reg["page"] - 1
        if app.states.get(page, {}).get("pads") and not messagebox.askyesno("Редактиране", "Да заменя ли площадките на тази страница? Можеш да върнеш промяната с „Отмени“.", parent=self.window):
            return
        scale, (ox, oy) = reg["mm_per_point"], reg["zero_pt"]
        spec = self.pad_spec
        body = spec.get("body_box")
        if body:
            body = [v / scale + (ox if i%2 == 0 else oy) for i,v in enumerate(body)]
        elif spec.get("body_polygon"):
            body = [(ox+x/scale, oy+y/scale) for x,y in spec["body_polygon"]]
        if page != app.page:
            app.page = page
            app.enter_page()
        app.record()
        app.st.update(scale=scale, origin=(ox,oy), body=body, mirror=False, turn=0,
                      pads=[replace(p,x=ox+p.x/scale,y=oy+p.y/scale,w=p.w/scale,h=p.h/scale) for p in self.pads])
        app.setmode("select")
        app.refresh()
        self.close()

    def close(self):
        if self.process:
            if not self.stop_event.is_set() and messagebox.askyesno("Обработката продължава", "Да спра ли след текущата заявка?", parent=self.window):
                self.stop()
            return
        for timer in (self.lookup_timer, self.view_timer, self.poll_timer):
            if timer is not None:
                self.window.after_cancel(timer)
        self.account = None
        self.submitted = None
        self.window.destroy()
        self.app.model_window = None
