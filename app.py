"""檔案轉換器視窗程式。"""
import os
import queue
import sys
import threading
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
from tkinterdnd2 import DND_FILES, TkinterDnD

from astro import ASTRO
from converter import Cancelled, Converter, describe_error, ext_of, targets_for

FONT = "Microsoft JhengHei UI"
MUTED = ("gray40", "gray65")
OK = ("#1a7f4b", "#4cc38a")
BAD = ("#c0362c", "#ff8a80")
STRETCH = {"自動拉伸（看清暗部）": "auto", "維持原始亮度": "linear"}
SAME_FOLDER = "與原檔相同的資料夾"


class Row:
    def __init__(self, app, path):
        self.path, self.result, self.done = path, None, False
        self.frame = ctk.CTkFrame(app.list)
        self.frame.pack(fill="x", pady=3, padx=2)
        self.frame.grid_columnconfigure(0, weight=1)
        name = path.name if len(path.name) <= 48 else path.name[:30] + "…" + path.name[-16:]
        ctk.CTkLabel(self.frame, text=name, anchor="w", font=app.font).grid(
            row=0, column=0, sticky="ew", padx=12, pady=(6, 0))
        self.status = ctk.CTkLabel(self.frame, text="等待轉換", anchor="w", justify="left",
                                   wraplength=400, font=app.small, text_color=MUTED)
        self.status.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 6))
        ctk.CTkLabel(self.frame, text="轉成", font=app.small, text_color=MUTED).grid(row=0, column=1, rowspan=2)
        options = [t.upper() for t in targets_for(path)]
        self.target = ctk.CTkOptionMenu(self.frame, values=options, width=92, font=app.font,
                                        command=lambda _: self.reset())
        self.target.grid(row=0, column=2, rowspan=2, padx=8)
        self.button = ctk.CTkButton(self.frame, text="移除", width=64, font=app.small, fg_color="transparent",
                                    border_width=1, text_color=("gray20", "gray85"),
                                    hover_color=("gray80", "gray30"), command=lambda: app.remove(self))
        self.button.grid(row=0, column=3, rowspan=2, padx=(0, 10))
        self.app = app

    def reset(self):
        self.done, self.result = False, None
        self.set_status("等待轉換")
        self.button.configure(text="移除", command=lambda: self.app.remove(self))

    def set_status(self, text, color=MUTED):
        self.status.configure(text=text, text_color=color)

    def finish(self, result):
        self.done, self.result = True, result
        self.set_status(f"完成：{result.name}", OK)
        self.button.configure(text="開啟", command=lambda: self.app.open_path(result))


class App(ctk.CTk, TkinterDnD.DnDWrapper):
    def __init__(self):
        super().__init__()
        self.TkdndVersion = TkinterDnD._require(self)
        self.font = ctk.CTkFont(FONT, 14)
        self.small = ctk.CTkFont(FONT, 12)
        self.rows, self.events = [], queue.Queue()
        self.cancel, self.worker, self.closing = threading.Event(), None, False
        self.out_dir = None

        self.title("檔案轉換器")
        self.geometry("760x620")
        self.minsize(640, 460)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        self.drop = ctk.CTkButton(self, text="把檔案拖到這裡，或按一下選擇檔案\n文件、試算表、簡報、PDF、圖片、影片、音訊、天文影像",
                                  height=92, font=self.font, fg_color=("gray90", "gray20"), border_width=2,
                                  border_color=("gray70", "gray40"), text_color=("gray15", "gray90"),
                                  hover_color=("gray84", "gray26"), command=self.pick)
        self.drop.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))
        self.list = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.list.grid(row=1, column=0, sticky="nsew", padx=10)

        opts = ctk.CTkFrame(self, fg_color="transparent")
        opts.grid(row=2, column=0, sticky="ew", padx=16, pady=(8, 4))
        opts.grid_columnconfigure(3, weight=1)
        ctk.CTkLabel(opts, text="全部轉成", font=self.font).grid(row=0, column=0, padx=(0, 8))
        self.all_menu = ctk.CTkOptionMenu(opts, values=["—"], width=92, font=self.font, command=self.set_all)
        self.all_menu.grid(row=0, column=1)
        ctk.CTkLabel(opts, text="存到", font=self.font).grid(row=0, column=2, padx=(20, 8))
        self.out_label = ctk.CTkLabel(opts, text=SAME_FOLDER, font=self.small, anchor="w", text_color=MUTED)
        self.out_label.grid(row=0, column=3, sticky="ew")
        self.out_button = ctk.CTkButton(opts, text="選擇資料夾", width=100, font=self.small, command=self.pick_out)
        self.out_button.grid(row=0, column=4)

        self.stretch_label = ctk.CTkLabel(opts, text="天文亮度", font=self.font)
        self.stretch = ctk.CTkOptionMenu(opts, values=list(STRETCH), width=200, font=self.font,
                                         command=self.reset_astro)

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=3, column=0, sticky="ew", padx=16, pady=(4, 16))
        bar.grid_columnconfigure(0, weight=1)
        self.message = ctk.CTkLabel(bar, text="", font=self.small, anchor="w", text_color=MUTED)
        self.message.grid(row=0, column=0, sticky="ew")
        self.clear_button = ctk.CTkButton(bar, text="清空清單", width=90, height=38, font=self.font,
                                          fg_color="transparent", border_width=1, text_color=("gray20", "gray85"),
                                          hover_color=("gray80", "gray30"), command=self.clear)
        self.clear_button.grid(row=0, column=1, padx=8)
        self.go = ctk.CTkButton(bar, text="開始轉換", width=130, height=38, font=self.font, command=self.start)
        self.go.grid(row=0, column=2)

        self.drop_target_register(DND_FILES)
        self.dnd_bind("<<Drop>>", lambda e: self.add(self.tk.splitlist(e.data)))
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.refresh()
        self.after(100, self.poll)

    @property
    def busy(self):
        return self.worker is not None

    def open_path(self, path):
        try:
            os.startfile(path)
        except OSError as e:
            self.message.configure(text=f"無法開啟：{e.strerror}")

    def pick(self):
        self.add(filedialog.askopenfilenames(title="選擇要轉換的檔案"))

    def pick_out(self):
        if self.out_dir:  # 再按一次回到預設
            self.out_dir = None
        else:
            chosen = filedialog.askdirectory(title="選擇輸出資料夾")
            self.out_dir = Path(chosen) if chosen else None
        text = str(self.out_dir) if self.out_dir else SAME_FOLDER
        self.out_label.configure(text=text if len(text) <= 42 else "…" + text[-41:])
        self.out_button.configure(text="改回原資料夾" if self.out_dir else "選擇資料夾")

    def add(self, paths):
        if self.busy:
            self.message.configure(text="轉換中，請等完成後再加入檔案")
            return
        skipped, known = 0, {r.path for r in self.rows}
        for p in map(Path, paths):
            for f in sorted(x for x in p.iterdir() if x.is_file()) if p.is_dir() else [p]:
                if f in known:
                    continue
                if targets_for(f):
                    known.add(f)
                    self.rows.append(Row(self, f))
                else:
                    skipped += 1
        self.refresh()
        if skipped:
            self.message.configure(text=f"略過 {skipped} 個不支援的檔案")

    def remove(self, row):
        if not self.busy:
            row.frame.destroy()
            self.rows.remove(row)
            self.refresh()

    def clear(self):
        for row in self.rows:
            row.frame.destroy()
        self.rows.clear()
        self.refresh()

    def refresh(self):
        common = []
        for row in self.rows:
            for t in row.target.cget("values"):
                if t not in common:
                    common.append(t)
        self.all_menu.configure(values=common or ["—"])
        self.all_menu.set("—")
        self.message.configure(text=f"{len(self.rows)} 個檔案" if self.rows else "")
        self.go.configure(state="normal" if self.rows else "disabled")
        if any(ext_of(r.path) in ASTRO for r in self.rows):  # 有 FITS / XISF 才顯示
            self.stretch_label.grid(row=1, column=0, padx=(0, 8), pady=(8, 0))
            self.stretch.grid(row=1, column=1, columnspan=3, sticky="w", pady=(8, 0))
        else:
            self.stretch_label.grid_remove()
            self.stretch.grid_remove()

    def reset_astro(self, _):
        for row in self.rows:
            if ext_of(row.path) in ASTRO and row.target.get() in ("PNG", "JPG"):
                row.reset()

    def set_all(self, target):
        for row in self.rows:
            if target in row.target.cget("values") and row.target.get() != target:
                row.target.set(target)
                row.reset()

    def start(self):
        if self.busy:
            self.cancel.set()
            self.go.configure(text="正在取消…", state="disabled")
            return
        jobs = [(r, r.path, r.target.get().lower()) for r in self.rows if not r.done]
        if not jobs:
            self.message.configure(text="清單中的檔案都已轉換完成")
            return
        self.cancel.clear()
        self.set_controls("disabled")
        for row, *_ in jobs:
            row.set_status("排隊中")
        self.go.configure(text="取消")
        self.message.configure(text="轉換中…")
        self.worker = threading.Thread(target=self.work, args=(jobs, self.out_dir, STRETCH[self.stretch.get()]))
        self.worker.start()

    def set_controls(self, state):
        for w in (self.drop, self.all_menu, self.out_button, self.clear_button, self.stretch):
            w.configure(state=state)
        for row in self.rows:
            row.target.configure(state=state)
            if not row.done:
                row.button.configure(state=state)

    def work(self, jobs, out_dir, stretch):
        """背景執行緒：只透過 events 與介面溝通。"""
        ok = bad = 0
        with Converter(self.cancel, stretch) as conv:
            for row, path, target in jobs:
                if self.cancel.is_set():
                    self.events.put(("cancelled", row, None))
                    continue
                self.events.put(("progress", row, 0))
                try:
                    result = conv.convert(path, target, out_dir,
                                          lambda f, row=row: self.events.put(("progress", row, f)))
                    ok += 1
                    self.events.put(("ok", row, result))
                except Cancelled:
                    self.events.put(("cancelled", row, None))
                except Exception as e:
                    bad += 1
                    self.events.put(("error", row, describe_error(e)))
        self.events.put(("end", None, (ok, bad)))

    def poll(self):
        while not self.events.empty():
            kind, row, value = self.events.get()
            if kind == "progress":
                row.set_status(f"轉換中… {value:.0%}" if value else "轉換中…")
            elif kind == "ok":
                row.finish(value)
            elif kind == "error":
                row.set_status(f"失敗：{value}", BAD)
            elif kind == "cancelled":
                row.set_status("已取消")
            elif kind == "end":
                self.worker.join()
                self.worker = None
                if self.closing:
                    self.destroy()
                    return
                self.set_controls("normal")
                for r in self.rows:
                    r.button.configure(state="normal")
                self.go.configure(text="開始轉換", state="normal")
                ok, bad = value
                self.message.configure(text=f"完成 {ok} 個" + (f"，失敗 {bad} 個" if bad else ""))
        self.after(100, self.poll)

    def on_close(self):
        if self.busy:  # 等目前的檔案收尾，才能正確關閉背景的 Office
            self.closing = True
            self.cancel.set()
            self.message.configure(text="正在結束…")
        else:
            self.destroy()


if __name__ == "__main__":
    app = App()
    if len(sys.argv) > 1:  # 也可以把檔案直接拖到啟動檔上
        app.add(sys.argv[1:])
    app.mainloop()
