"""tkinter 主题与装饰图形。所有有意义的状态也用文字显示。"""

import sys
import tkinter as tk
from tkinter import font, ttk

BG = "#eff3f6"
PAPER = "#ffffff"
INK = "#152e3b"
MUTED = "#526575"
LINE = "#d5dfe6"
OUTLINE = "#748997"
ACCENT = "#006c64"
TINT = "#e2f4ef"
SUCCESS = "#11693f"
WARNING = "#905209"
ERROR = "#ad3333"


def enable_dpi_awareness() -> None:
    if sys.platform == "win32":
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()


def setup_style(root: tk.Tk) -> None:
    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    available = set(font.families(root))
    family = next(
        (candidate for candidate in ("Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC")
         if candidate in available),
        font.nametofont("TkDefaultFont", root).actual("family"),
    )
    regular, small, bold = (family, 10), (family, 9), (family, 10, "bold")
    root.option_add("*TCombobox*Listbox.font", regular)
    root.configure(background=BG)
    style.configure(".", font=regular, foreground=INK, background=PAPER)
    style.configure("TFrame", background=PAPER)
    style.configure("Page.TFrame", background=BG)
    style.configure("Card.TFrame", background=PAPER, bordercolor=LINE, lightcolor=LINE,
                    darkcolor=LINE, borderwidth=1, relief="solid")
    style.configure("TLabel", background=PAPER, foreground=INK)
    style.configure("Page.TLabel", background=BG, foreground=MUTED, font=small)
    style.configure("Title.TLabel", background=BG, font=(family, 16, "bold"))
    style.configure("Section.TLabel", font=(family, 11, "bold"))
    style.configure("Strong.TLabel", font=bold)
    style.configure("Muted.TLabel", font=small, foreground=MUTED)
    style.configure("Number.TLabel", font=(family, 12, "bold"), foreground=ACCENT)
    style.configure("TSeparator", background=LINE)
    style.configure("TButton", font=regular, background=PAPER, foreground=INK, bordercolor=OUTLINE,
                    borderwidth=1, padding=(10, 6), relief="flat", focuscolor=ACCENT,
                    lightcolor=PAPER, darkcolor=PAPER)
    style.map("TButton", background=[("disabled", "#f4f6f8"), ("active", "#eaf1f4")],
              foreground=[("disabled", "#778995")],
              bordercolor=[("disabled", LINE), ("focus", ACCENT), ("active", ACCENT)])
    for name, color, hover in (("Primary", ACCENT, "#00564f"), ("Stop", ERROR, "#902729")):
        style.configure(f"{name}.TButton", font=bold, foreground=PAPER, background=color,
                        bordercolor=color, lightcolor=color, darkcolor=color,
                        focuscolor=PAPER, padding=(18, 10))
        style.map(f"{name}.TButton", background=[("disabled", "#d7e3e5"), ("active", hover)],
                  foreground=[("disabled", "#536875")],
                  bordercolor=[("disabled", "#d7e3e5"), ("active", hover), ("!disabled", color)],
                  lightcolor=[("disabled", "#d7e3e5"), ("active", hover)],
                  darkcolor=[("disabled", "#d7e3e5"), ("active", hover)])
    style.configure("Link.TButton", font=small, padding=(6, 4), borderwidth=0, foreground=ACCENT)
    style.configure("Error.Link.TButton", foreground=ERROR)
    style.configure("Ready.Link.TButton", background=TINT, padding=(10, 5), foreground=ACCENT)
    style.map("Link.TButton", background=[("active", TINT)])
    style.configure("Add.TButton", foreground=ACCENT, font=bold, background=TINT, bordercolor=ACCENT)
    style.configure("TCheckbutton", font=small, focuscolor=ACCENT, bordercolor=OUTLINE)
    style.map("TCheckbutton", background=[("active", PAPER)], foreground=[("disabled", "#778995")])
    style.configure("Mode.TButton", padding=(4, 7), font=small)
    style.map("Mode.TButton",
              background=[("disabled", "selected", TINT), ("selected", ACCENT), ("active", "#f2f8f8")],
              bordercolor=[("selected", ACCENT), ("focus", ACCENT)],
              focuscolor=[("selected", PAPER)],
              foreground=[("disabled", MUTED), ("selected", PAPER)])
    for name in ("TCombobox", "TEntry"):
        style.configure(name, padding=(7, 5), foreground=INK, fieldbackground=PAPER,
                        bordercolor=OUTLINE, lightcolor=PAPER, darkcolor=PAPER, arrowcolor=MUTED)
        style.map(name, fieldbackground=[("disabled", "#f4f6f8"), ("readonly", PAPER)],
                  foreground=[("disabled", "#778995")], bordercolor=[("focus", ACCENT)])
    style.configure("Treeview", rowheight=int(font.Font(root, font=regular).metrics("linespace") * 1.95),
                    foreground=INK, background=PAPER, fieldbackground=PAPER, borderwidth=0,
                    bordercolor=LINE, relief="flat", font=small)
    style.configure("Treeview.Heading", font=(family, 9, "bold"), foreground=MUTED,
                    background="#f1f5f8", borderwidth=0, padding=(6, 8), relief="flat")
    style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", PAPER)])
    style.map("Treeview.Heading", background=[("active", "#eaf1f4")])
    style.configure("Horizontal.TProgressbar", troughcolor="#dfe9ed", bordercolor=PAPER,
                    background=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT, thickness=9)
    style.configure("TScrollbar", background=OUTLINE, troughcolor="#f4f7f9", bordercolor=PAPER,
                    arrowcolor=MUTED, arrowsize=12, lightcolor=PAPER, darkcolor=PAPER)
    style.map("TScrollbar", background=[("pressed", ACCENT), ("active", MUTED)])


def auto_scrollbar(parent: ttk.Frame, widget: tk.Widget, vertical: bool = True) -> None:
    """仅在内容超出可视范围时占用空间。被滚动的控件放在父布局的 (0, 0)。"""
    bar = ttk.Scrollbar(parent, orient="vertical" if vertical else "horizontal",
                        command=widget.yview if vertical else widget.xview)
    bar.grid(row=0 if vertical else 1, column=1 if vertical else 0, sticky="ns" if vertical else "ew")
    bar.grid_remove()

    def update(first: str, last: str) -> None:
        bar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            bar.grid_remove()
        else:
            bar.grid()

    widget.configure(**{"yscrollcommand" if vertical else "xscrollcommand": update})


class SettingsCard(ttk.Frame):
    """短屏幕下允许滚动，键盘切换焦点时主动把控件带进视野。"""

    def __init__(self, parent: ttk.Frame, padding: int):
        super().__init__(parent, style="Card.TFrame", padding=1)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.view = tk.Canvas(self, height=1, width=1, bg=PAPER, highlightthickness=0)
        self.view.grid(row=0, column=0, sticky="nsew")
        self.body = ttk.Frame(self.view, padding=padding)
        self.window = self.view.create_window(0, 0, window=self.body, anchor="nw")
        auto_scrollbar(self, self.view)
        self.body.bind("<Configure>", self._resize)
        self.view.bind("<Configure>", self._resize)
        root = self.winfo_toplevel()
        root.bind("<FocusIn>", self._reveal, add="+")
        for name in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            root.bind(name, self._scroll, add="+")

    def _resize(self, event) -> None:
        width = self.body.winfo_reqwidth()
        if self.view.winfo_reqwidth() != width:
            self.view.configure(width=width)
        self.view.itemconfigure(self.window, width=max(width, self.view.winfo_width()))
        self.view.configure(scrollregion=self.view.bbox("all"))

    def _reveal(self, event) -> None:
        if not isinstance(event.widget, tk.Widget) or not str(event.widget).startswith(str(self.body)):
            return
        top = event.widget.winfo_rooty() - self.view.winfo_rooty()
        overflow = top + event.widget.winfo_height() - self.view.winfo_height()
        shift = min(0, top - 4) if top < 4 else max(0, overflow + 4)
        if shift:
            self.view.yview_moveto((self.view.canvasy(0) + shift) / max(1, self.body.winfo_height()))

    def _scroll(self, event) -> None:
        if str(event.widget).startswith(str(self.view)) and self.view.yview() != (0.0, 1.0):
            self.view.yview_scroll(-1 if event.num == 4 or event.delta > 0 else 1, "units")


def brand_mark(parent: tk.Widget, size: int) -> tk.Canvas:
    """小尺寸矢量标记，不依赖外部图片或 emoji 字体。"""
    icon = tk.Canvas(parent, width=size, height=size, highlightthickness=0, bg=BG)
    unit = size / 40
    icon.create_polygon(
        *(c * unit for c in (0, 0, 20, 0, 40, 0, 40, 20, 40, 40, 20, 40, 0, 40, 0, 20)),
        smooth=True, fill=ACCENT,
    )
    icon.create_polygon(*(c * unit for c in (16, 11, 16, 29, 29, 20)), fill=PAPER)
    for x, y, sign in ((7, 7, 1), (33, 33, -1)):
        icon.create_line(x * unit, (y + 7 * sign) * unit, x * unit, y * unit,
                         (x + 7 * sign) * unit, y * unit, fill="#a0e6d4", width=2 * unit)
    return icon
