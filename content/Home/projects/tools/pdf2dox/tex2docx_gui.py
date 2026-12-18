"""Desktop interface for the Overleaf-to-Word converter."""

import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from zipfile import BadZipFile

from overleaf_project import default_entrypoint, zip_entrypoints

BG = "#eef2f6"
PAPER = "#ffffff"
INK = "#182735"
MUTED = "#4e6578"
ACCENT = "#145a55"
FONT = "Malgun Gothic" if os.name == "nt" else "TkDefaultFont"
APP_DIR = Path(__file__).resolve().parent
SOURCE_DIR = APP_DIR / "source"
OUTPUT_DIR = APP_DIR / "output"


class ConverterWindow:
    def __init__(self, root):
        SOURCE_DIR.mkdir(exist_ok=True)
        OUTPUT_DIR.mkdir(exist_ok=True)
        self.root = root
        self.events = Queue()
        self.source = None
        self.result = None
        self.busy = False
        self.options_open = False
        self.log_window = None
        self.source_text = tk.StringVar()
        self.entrypoint = tk.StringVar()
        self.output = tk.StringVar()
        self.reference = tk.StringVar()
        self.aux = tk.StringVar()
        self.bbl = tk.StringVar()
        self.status = tk.StringVar(value="ZIP 파일을 선택하면 변환을 시작할 수 있습니다.")
        self.locked_widgets = []

        root.title("Overleaf → Word")
        root.geometry("780x670")
        root.minsize(680, 580)
        root.configure(background=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)
        self.configure_styles()

        header = tk.Frame(root, bg=ACCENT, padx=28, pady=20)
        header.grid(row=0, column=0, sticky="ew")
        tk.Label(header, text="Overleaf → Word", bg=ACCENT, fg=PAPER,
                 font=(FONT, 25, "bold"), anchor="w").pack(fill="x")
        tk.Label(header, text="Optica 학회 서식 · 편집 가능한 수식 · 숫자 인용",
                 bg=ACCENT, fg="#d7eeea", font=(FONT, 10), anchor="w").pack(fill="x", pady=(4, 0))

        controls = ttk.Frame(root, style="Paper.TFrame", padding=(20, 15))
        controls.grid(row=1, column=0, sticky="ew", padx=20, pady=(20, 12))
        controls.columnconfigure(1, weight=1)
        self.file_row(controls, 0, "Overleaf ZIP", self.source_text, "ZIP 선택…",
                      self.choose_source, readonly=True)
        ttk.Label(controls, text="메인 LaTeX", style="Paper.TLabel").grid(row=1, column=0, sticky="w")
        self.candidates = ttk.Combobox(controls, textvariable=self.entrypoint, state="disabled")
        self.candidates.grid(row=1, column=1, columnspan=2, sticky="ew", pady=5)
        self.candidates.bind("<<ComboboxSelected>>", self.update_controls)
        self.file_row(controls, 2, "Word 저장 위치", self.output, "위치 선택…", self.choose_output)
        self.output.trace_add("write", self.update_controls)
        self.advanced_button = ttk.Button(controls, text="추가 설정 ▸", command=self.toggle_options)
        self.advanced_button.grid(row=3, column=0, sticky="w", pady=(6, 0))
        self.options = ttk.Frame(controls, style="Paper.TFrame")
        self.options.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.options.columnconfigure(1, weight=1)
        for row, label, var, suffix in (
            (0, "컴파일 번호", self.aux, ".aux"),
            (1, "참고문헌 목록", self.bbl, ".bbl"),
            (2, "사용자 Word 서식", self.reference, ".docx"),
        ):
            self.file_row(self.options, row, label, var, f"{suffix} 선택…",
                          lambda value=var, ext=suffix: self.choose_optional(value, ext))
        self.options.grid_remove()

        progress_panel = ttk.Frame(root, style="Paper.TFrame", padding=(20, 15))
        progress_panel.grid(row=2, column=0, sticky="nsew", padx=20, pady=(0, 12))
        progress_panel.columnconfigure(0, weight=1)
        progress_panel.rowconfigure(3, weight=1)
        ttk.Label(progress_panel, text="변환 상태", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(progress_panel, textvariable=self.status, style="Status.TLabel",
                  wraplength=600).grid(row=1, column=0, sticky="ew", pady=(4, 8))
        self.progress = ttk.Progressbar(progress_panel, mode="indeterminate", style="Accent.Horizontal.TProgressbar")
        self.progress.grid(row=2, column=0, sticky="ew", pady=(0, 9))
        log_frame = ttk.Frame(progress_panel, style="Paper.TFrame")
        log_frame.grid(row=3, column=0, sticky="nsew")
        self.log = tk.Text(log_frame, height=6, wrap="word", state="disabled", background="#f4f7f9",
                           foreground=INK, font=(FONT, 9), relief="flat", padx=10, pady=7)
        scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)
        self.log.tag_configure("warning", foreground="#8d4b14")

        actions = ttk.Frame(root)
        actions.grid(row=3, column=0, sticky="ew", padx=20, pady=(0, 18))
        self.open_button = ttk.Button(actions, text="Word 파일 열기", command=self.open_result, state="disabled")
        self.open_button.pack(side="left")
        self.log_button = ttk.Button(actions, text="변환 로그", command=self.show_log, state="disabled")
        self.log_button.pack(side="left", padx=(8, 0))
        self.convert_button = ttk.Button(actions, text="Word로 변환", style="Accent.TButton",
                                         command=self.start_conversion, state="disabled")
        self.convert_button.pack(side="right")
        root.after(80, self.poll_events)

    def configure_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=(FONT, 10), foreground=INK, background=BG)
        style.configure("Paper.TFrame", background=PAPER)
        style.configure("Paper.TLabel", background=PAPER)
        style.configure("Status.TLabel", background=PAPER, foreground=MUTED)
        style.configure("Section.TLabel", background=PAPER, font=(FONT, 12, "bold"))
        style.configure("TButton", padding=(11, 6))
        style.configure("TEntry", padding=5)
        style.configure("TCombobox", padding=5)
        style.configure("Accent.TButton", background=ACCENT, foreground=PAPER, padding=(24, 9),
                        font=(FONT, 10, "bold"))
        style.map("Accent.TButton", background=[("disabled", "#c8d7d6"), ("active", "#0b443f")],
                  foreground=[("disabled", "#485e63")])
        style.configure("Accent.Horizontal.TProgressbar", background=ACCENT, troughcolor="#e5efef")

    def file_row(self, parent, row, title, variable, button, action, readonly=False):
        ttk.Label(parent, text=title, style="Paper.TLabel", width=16).grid(row=row, column=0, sticky="w")
        state = "readonly" if readonly else "normal"
        entry = ttk.Entry(parent, textvariable=variable, state=state)
        entry.grid(row=row, column=1, sticky="ew", pady=5)
        picker = ttk.Button(parent, text=button, width=14, command=action)
        picker.grid(row=row, column=2, padx=(8, 0), pady=5)
        self.locked_widgets.extend(((entry, state), (picker, "normal")))

    def toggle_options(self):
        self.options_open = not self.options_open
        if self.options_open:
            self.options.grid()
            self.advanced_button.configure(text="추가 설정 ▾")
        else:
            self.options.grid_remove()
            self.advanced_button.configure(text="추가 설정 ▸")

    def choose_source(self):
        path = filedialog.askopenfilename(parent=self.root, title="Overleaf 소스 ZIP 선택",
                                          initialdir=SOURCE_DIR,
                                          filetypes=[("Overleaf ZIP", "*.zip")])
        if path:
            self.load_source(Path(path))

    def load_source(self, path):
        try:
            choices = zip_entrypoints(path)
            if not choices:
                raise ValueError("ZIP에서 메인 LaTeX 문서를 찾을 수 없습니다.")
        except (OSError, BadZipFile, RuntimeError, ValueError) as error:
            messagebox.showerror("ZIP을 읽을 수 없습니다", str(error), parent=self.root)
            return
        self.source = path
        self.result = None
        for option in (self.aux, self.bbl):
            option.set("")
        self.source_text.set(str(path))
        self.candidates.configure(values=choices, state="readonly")
        selected = default_entrypoint(choices)
        self.entrypoint.set(selected or "")
        filename = Path(selected or path.name).with_suffix(".docx").name
        self.output.set(str(OUTPUT_DIR / filename))
        self.clear_log()
        self.status.set("저장 위치를 확인한 뒤 Word로 변환하세요." if selected
                        else "ZIP의 메인 LaTeX 파일을 선택하세요.")
        self.update_controls()

    def choose_output(self):
        location = self.output.get().strip()
        existing = Path(location) if location else None
        path = filedialog.asksaveasfilename(parent=self.root, title="Word 문서 저장",
                                            initialdir=existing.parent if existing else OUTPUT_DIR,
                                            initialfile=existing.name if existing else "",
                                            defaultextension=".docx", confirmoverwrite=False,
                                            filetypes=[("Word", "*.docx")])
        if path:
            self.output.set(path)

    def choose_optional(self, variable, suffix):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[(suffix, "*" + suffix)])
        if path:
            variable.set(path)

    def update_controls(self, *_):
        if not hasattr(self, "convert_button"):
            return
        ready = self.source and self.entrypoint.get() and self.output.get().strip() and not self.busy
        self.convert_button.configure(state="normal" if ready else "disabled")
        self.open_button.configure(state="normal" if self.result and not self.busy else "disabled")

    def clear_log(self):
        if self.log_window is not None and self.log_window.winfo_exists():
            self.log_window.destroy()
        self.log_button.configure(state="disabled")
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def append_log(self, message):
        views = [self.log]
        if self.log_window is not None and self.log_window.winfo_exists():
            views.append(self.detail_log)
        for view in views:
            view.configure(state="normal")
            view.insert("end", message + "\n", "warning" if message.startswith("주의") else ())
            view.see("end")
            view.configure(state="disabled")
        self.log_button.configure(state="normal")

    def show_log(self):
        if self.log_window is not None and self.log_window.winfo_exists():
            self.log_window.lift()
            return
        window = tk.Toplevel(self.root)
        self.log_window = window
        window.title("변환 로그")
        window.transient(self.root)
        window.geometry("650x360")
        window.minsize(420, 220)
        panel = ttk.Frame(window, padding=14)
        panel.pack(fill="both", expand=True)
        buttons = ttk.Frame(panel)
        buttons.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(buttons, text="로그 복사", command=self.copy_log).pack(side="left")
        ttk.Button(buttons, text="닫기", command=window.destroy).pack(side="right")
        details = ScrolledText(panel, wrap="word", font=(FONT, 10), padx=8, pady=6)
        self.detail_log = details
        details.tag_configure("warning", foreground="#8d4b14")
        details.insert("1.0", self.log.get("1.0", "end-1c"))
        details.configure(state="disabled")
        details.pack(fill="both", expand=True)
        details.see("end")
        window.bind("<Escape>", lambda event: window.destroy())

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.log.get("1.0", "end-1c"))

    def start_conversion(self):
        if self.busy or self.source is None or not self.entrypoint.get() or not self.output.get().strip():
            return
        output = Path(self.output.get().strip())
        if not output.suffix:
            output = output.with_suffix(".docx")
            self.output.set(str(output))
        if output.exists() and not messagebox.askyesno(
            "Word 파일 교체", f"기존 파일을 교체할까요?\n\n{output}", parent=self.root
        ):
            return
        source = self.source
        options = dict(main_tex=self.entrypoint.get(), reference=self.reference.get().strip() or None,
                       aux=self.aux.get().strip() or None, bbl=self.bbl.get().strip() or None)
        self.result = None
        self.clear_log()
        self.set_busy(True)
        self.status.set("Word 문서를 준비하는 중…")

        def worker():
            try:
                from tex2docx import convert
                result = convert(source, output, **options,
                                 report=lambda line: self.events.put(("log", line)))
            except ImportError as error:
                self.events.put(("error", "현재 Python 환경에 변환 패키지가 없습니다.\n"
                                          "Start Overleaf to Word.cmd를 실행하여 설치하세요.\n"
                                          f"{error}\nPython 경로  {sys.executable}"))
            except Exception as error:
                self.events.put(("error", str(error)))
            else:
                self.events.put(("done", result))

        Thread(target=worker, daemon=True).start()

    def set_busy(self, busy):
        self.busy = busy
        for widget, state in self.locked_widgets:
            widget.configure(state="disabled" if busy else state)
        self.candidates.configure(state="disabled" if busy or self.source is None else "readonly")
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()
        self.update_controls()

    def poll_events(self):
        try:
            while True:
                event, data = self.events.get_nowait()
                if event == "log":
                    self.append_log(data)
                    if not data.startswith("주의"):
                        self.status.set(data)
                elif event == "done":
                    self.result = data
                    self.set_busy(False)
                    self.status.set(f"변환 완료 · 확인 항목 {len(data.warnings)}개" if data.warnings
                                    else "변환 완료 · Word 파일을 열 수 있습니다.")
                else:
                    self.append_log("주의  " + data)
                    self.set_busy(False)
                    self.status.set("변환에 실패했습니다. 변환 로그에서 오류를 확인하세요.")
                    self.show_log()
        except Empty:
            self.root.after(80, self.poll_events)

    def open_result(self):
        if self.result is None:
            return
        try:
            if os.name == "nt":
                os.startfile(self.result.output)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", self.result.output])
        except OSError as error:
            messagebox.showerror("Word 파일을 열 수 없습니다", str(error), parent=self.root)

    def close(self):
        if self.busy:
            messagebox.showinfo("변환 중", "변환이 완료된 뒤 창을 닫을 수 있습니다.", parent=self.root)
            return
        self.root.destroy()


def project_python():
    """Find the converter's environment when the GUI is launched from an editor."""
    if os.name != "nt":
        return None
    environment = APP_DIR / ".venv"
    if Path(sys.prefix).resolve() == environment.resolve():
        return None
    name = "pythonw.exe" if Path(sys.executable).name.lower() == "pythonw.exe" else "python.exe"
    executable = environment / "Scripts" / name
    return executable if executable.is_file() else None


def main():
    executable = project_python()
    if executable:
        return subprocess.call([executable, Path(__file__).resolve(), *sys.argv[1:]])
    root = tk.Tk()
    ConverterWindow(root)
    root.mainloop()


if __name__ == "__main__":
    sys.exit(main())
