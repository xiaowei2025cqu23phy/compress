"""视频压缩工作台。所有 Tk 操作都留在主线程。"""

from __future__ import annotations

import argparse
import os
import queue
import subprocess
import sys
import threading
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__, gui_tasks
from .cli import configure_console
from .errors import Cancelled
from .media import probe
from .models import MIB, PRESETS, CompressConfig, VideoInfo
from .paths import VIDEO_EXTENSIONS, identity
from .planning import CONTAINERS, parse_crf, parse_target_size, validate_config
from .preferences import load_preferences, preferences_path, save_preferences
from .service import BatchResult, Result

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:
    tk = None
else:
    from .gui_style import (
        ACCENT, ERROR, INK, LINE, MUTED, PAPER, SUCCESS, TINT, WARNING,
        SettingsCard, auto_scrollbar, brand_mark, enable_dpi_awareness, setup_style,
    )

_TK_MISSING = "此 Python 缺少 tkinter。请安装带 Tk 支持的 Python，或使用 python -m vcompress。"
FORMATS = ("跟随源文件", *(name.upper() for name in CONTAINERS))
POLICIES = ("自动编号", "成功后覆盖", "跳过已有文件")
MODES = {"target_size": "目标大小", "crf": "质量 CRF", "bitrate": "指定码率"}


@dataclass
class Row:
    path: Path
    key: tuple
    stop: threading.Event = field(default_factory=threading.Event)
    info: VideoInfo | None = None
    problem: str = ""
    result: Result | None = None
    probing: bool = True


class VideoCompressApp:
    def __init__(self, root: tk.Tk, *, settings_path: Path | None = None, check_tools: bool = True):
        if tk is None:
            raise RuntimeError(_TK_MISSING)
        self.root = root
        setup_style(root)
        root.title(f"视频压缩 · vcompress {__version__}")
        self.scale = max(0.85, root.winfo_fpixels("1i") / 96)
        self.compact = root.winfo_screenheight() / self.scale < 820
        self.settings_path = settings_path or preferences_path()
        warning = ""
        try:
            cfg = load_preferences(self.settings_path)
        except (OSError, ValueError) as exc:
            warning = str(exc)
            cfg = CompressConfig("target_size", target_mb=99, video_bitrate="1500k")

        self.rows: dict[str, Row] = {}
        self._keys: set[tuple] = set()
        self._serial = 0
        self._events = queue.Queue()
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="vcompress")
        self._pending: set[Future] = set()
        self._stop_event = threading.Event()
        self._shutdown = threading.Event()
        self._running = self._closing = self._scanning = False
        self._tool_details = "正在查找 ffmpeg 与 ffprobe"
        self._locked: list[ttk.Widget] = []
        self._init_vars(cfg)
        self._build_ui()
        self._sync_controls()
        self._size_window()
        root.bind("<Control-o>", lambda _: self._add_files())
        root.bind("<Control-Return>", lambda _: self._start())
        root.bind("<Escape>", lambda _: self._stop())
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        if warning:
            self._activity("无法加载保存的设置", warning, WARNING)
        if check_tools:
            self._submit("tools", "", gui_tasks.inspect_tools, self._shutdown)
        root.after(60, self._poll)

    def _px(self, amount: int) -> int:
        return round(amount * self.scale)

    def _size_window(self) -> None:
        self.root.update_idletasks()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        width = min(self._px(1160), sw - self._px(28))
        height = min(self._px(750), sh - self._px(78))
        self.root.minsize(min(width, self._px(910)), min(height, self._px(540)))
        self.root.geometry(f"{width}x{height}+{(sw - width) // 2}+{max(0, (sh - height) // 3)}")

    def _init_vars(self, cfg: CompressConfig) -> None:
        self.mode_var = tk.StringVar(self.root, cfg.mode)
        self.params = {
            "target_size": tk.StringVar(self.root, f"{cfg.target_mb or 99:g}"),
            "crf": tk.StringVar(self.root, str(cfg.crf)),
            "bitrate": tk.StringVar(self.root, cfg.video_bitrate or "1500k"),
        }
        self.preset_var = tk.StringVar(self.root, cfg.preset)
        self.audio_var = tk.StringVar(self.root, cfg.audio_bitrate)
        self.no_audio_var = tk.BooleanVar(self.root, cfg.no_audio)
        self.two_pass_var = tk.BooleanVar(self.root, cfg.two_pass)
        self.resize_var = tk.StringVar(self.root, cfg.resize)
        self.format_var = tk.StringVar(self.root, cfg.out_format.upper() or FORMATS[0])
        self.policy_var = tk.StringVar(self.root, POLICIES[0])
        self.out_dir_var = tk.StringVar(self.root)
        self.recursive_var = tk.BooleanVar(self.root)
        self.progress_var = tk.DoubleVar(self.root, 0.0)

    def _build_ui(self) -> None:
        page = ttk.Frame(self.root, style="Page.TFrame", padding=self._px(12 if self.compact else 20))
        page.pack(fill="both", expand=True)
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        gap = self._px(10 if self.compact else 16)
        header = ttk.Frame(page, style="Page.TFrame")
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, gap))
        brand_mark(header, self._px(36)).pack(side="left", padx=(0, 10))
        ttk.Label(header, text="视频压缩", style="Title.TLabel").pack(side="left")
        ttk.Label(header, text=f"v{__version__}", style="Page.TLabel").pack(side="left", padx=10, pady=(6, 0))
        self.tool_btn = ttk.Button(header, text="检测 FFmpeg…", style="Link.TButton", command=self._tools)
        self.tool_btn.pack(side="right")
        self._build_queue(page)
        self._build_settings(page, gap)
        self._build_footer(page, gap)

    def _build_queue(self, page: ttk.Frame) -> None:
        card = ttk.Frame(page, style="Card.TFrame", padding=self._px(16))
        card.grid(row=1, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(2, weight=1)
        title = ttk.Frame(card)
        title.grid(row=0, column=0, sticky="ew")
        ttk.Label(title, text="文件队列", style="Section.TLabel").pack(side="left")
        self.count = ttk.Label(title, style="Muted.TLabel")
        self.count.pack(side="left", padx=12)
        self.clear_btn = ttk.Button(title, text="清空", style="Link.TButton", command=self._clear_list)
        self.clear_btn.pack(side="right")
        self.remove_btn = ttk.Button(title, text="移除选中", style="Link.TButton", command=self._remove_selected)
        self.remove_btn.pack(side="right")
        toolbar = ttk.Frame(card)
        toolbar.grid(row=1, column=0, sticky="ew", pady=self._px(12))
        self.add_btn = ttk.Button(toolbar, text="＋ 添加文件", style="Add.TButton", command=self._add_files)
        self.add_btn.pack(side="left")
        self.folder_btn = ttk.Button(toolbar, text="添加文件夹", command=self._add_folder)
        self.folder_btn.pack(side="left", padx=8)
        recursive = ttk.Checkbutton(toolbar, text="含子目录", variable=self.recursive_var)
        recursive.pack(side="left")
        self._locked.extend([self.add_btn, self.folder_btn, recursive, self.remove_btn, self.clear_btn])

        holder = ttk.Frame(card)
        holder.grid(row=2, column=0, sticky="nsew")
        holder.rowconfigure(0, weight=1)
        holder.columnconfigure(0, weight=1)
        columns = {"文件名": 172, "大小": 91, "时长": 72, "分辨率": 93, "编码": 69, "状态": 93}
        self.tree = ttk.Treeview(holder, columns=tuple(columns), show="headings", height=3,
                                 selectmode="extended")
        for name, width in columns.items():
            anchor = "w" if name == "文件名" else "center"
            self.tree.heading(name, text=name, anchor=anchor)
            self.tree.column(name, width=self._px(width), minwidth=self._px(120 if name == "文件名" else 52),
                             anchor=anchor,
                             stretch=name == "文件名")
        for tag, color in (("ready", INK), ("busy", ACCENT), ("error", ERROR), ("done", SUCCESS),
                           ("warn", WARNING), ("muted", MUTED)):
            self.tree.tag_configure(tag, foreground=color)
        self.tree.tag_configure("stripe", background="#f6f9fb")
        self.tree.grid(row=0, column=0, sticky="nsew")
        auto_scrollbar(holder, self.tree)
        auto_scrollbar(holder, self.tree, vertical=False)
        self._narrow = False
        self.tree.bind("<Configure>", self._fit_columns)
        self.tree.bind("<<TreeviewSelect>>", self._selection)
        self.tree.bind("<Delete>", lambda _: self._remove_selected())
        self.tree.bind("<Return>", lambda _: self._details())
        self.tree.bind("<Double-1>", lambda _: self._details())
        self.empty = ttk.Frame(holder)
        art = tk.Canvas(self.empty, width=80, height=60, bg=PAPER, highlightthickness=0)
        art.pack(pady=6)
        art.create_rectangle(18, 5, 72, 42, fill=TINT, outline="#97d6c6", width=2)
        art.create_rectangle(8, 15, 61, 52, fill=PAPER, outline=ACCENT, width=2)
        art.create_polygon(29, 24, 29, 43, 44, 34, fill=ACCENT)
        ttk.Label(self.empty, text="添加视频开始压缩", style="Strong.TLabel").pack()
        ttk.Label(self.empty, text="用 Ctrl+O 选择文件，或添加整个文件夹", style="Muted.TLabel").pack(pady=5)
        detail = ttk.Frame(card)
        detail.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        detail.columnconfigure(0, weight=1)
        self.selected = ttk.Label(detail, style="Muted.TLabel", width=1)
        self.selected.grid(row=0, column=0, sticky="ew")
        self.details_btn = ttk.Button(detail, text="查看详情", style="Link.TButton", command=self._details)
        self.details_btn.grid(row=0, column=1, sticky="e")

    def _fit_columns(self, event) -> None:
        """优先让窄窗口仍能看到最右侧的任务状态。"""
        narrow = event.width < self._px(565)
        if self._narrow == narrow:
            return
        self._narrow = narrow
        widths = (82, 61, 77, 57, 70) if narrow else (91, 72, 93, 69, 93)
        for name, width in zip(("大小", "时长", "分辨率", "编码", "状态"), widths):
            self.tree.column(name, width=self._px(width))

    def _build_settings(self, page: ttk.Frame, gap: int) -> None:
        panel = SettingsCard(page, self._px(12 if self.compact else 16))
        panel.grid(row=1, column=1, sticky="nsew", padx=(gap, 0))
        card = panel.body
        card.columnconfigure(0, weight=1)
        step = self._px(7 if self.compact else 10)
        top = ttk.Frame(card)
        top.grid(row=0, column=0, sticky="ew")
        ttk.Label(top, text="压缩设置", style="Section.TLabel").pack(side="left")
        save = ttk.Button(top, text="保存为默认", style="Link.TButton", command=self._save_settings)
        save.pack(side="right")
        self._locked.append(save)
        switch = ttk.Frame(card)
        switch.grid(row=1, column=0, sticky="ew", pady=(step, 0))
        for column, (mode, label) in enumerate(MODES.items()):
            switch.columnconfigure(column, weight=1, uniform="modes")
            button = ttk.Radiobutton(switch, style="Mode.TButton", text=label, value=mode,
                                     variable=self.mode_var, command=self._on_mode_change)
            button.grid(row=0, column=column, sticky="ew")
            self._locked.append(button)

        def line(index: int, text: str) -> ttk.Frame:
            row = ttk.Frame(card)
            row.grid(row=index, column=0, sticky="ew", pady=(step, 0))
            row.columnconfigure(1, weight=1)
            label = ttk.Label(row, text=text, width=10)
            label.grid(row=0, column=0, sticky="w")
            return row

        def combo(row: ttk.Frame, var: tk.StringVar, choices: tuple, editable: bool = False) -> ttk.Combobox:
            box = ttk.Combobox(row, textvariable=var, values=choices, width=10,
                               state="normal" if editable else "readonly")
            box.grid(row=0, column=1, sticky="ew")
            self._locked.append(box)
            return box

        param = line(2, "目标 MB")
        self.param_label = param.grid_slaves(row=0, column=0)[0]
        self.param_entry = ttk.Entry(param, width=10)
        self.param_entry.grid(row=0, column=1, sticky="ew")
        self.two_pass_chk = ttk.Checkbutton(param, text="两遍编码", variable=self.two_pass_var)
        self.two_pass_chk.grid(row=0, column=2, padx=(8, 0))
        self._locked.extend([self.param_entry, self.two_pass_chk])
        combo(line(3, "编码预设"), self.preset_var, PRESETS)
        audio = line(4, "音频码率")
        self.audio_box = combo(audio, self.audio_var, ("64k", "96k", "128k", "160k", "192k", "256k"), True)
        mute = ttk.Checkbutton(audio, text="移除音频", variable=self.no_audio_var, command=self._sync_controls)
        mute.grid(row=0, column=2, padx=(8, 0))
        self._locked.append(mute)
        combo(line(5, "缩放尺寸"), self.resize_var, ("", "1920x1080", "1280x720", "854x480", "640x360"), True)
        ttk.Label(card, text="可输入宽×高，留空沿用原尺寸", style="Muted.TLabel").grid(
            row=6, column=0, sticky="w", pady=(4, 0))

        ttk.Separator(card).grid(row=7, column=0, sticky="ew", pady=self._px(12 if self.compact else 18))
        ttk.Label(card, text="输出设置", style="Section.TLabel").grid(row=8, column=0, sticky="w")
        combo(line(9, "输出格式"), self.format_var, FORMATS)
        combo(line(10, "文件重名"), self.policy_var, POLICIES)
        directory = ttk.Frame(card)
        directory.grid(row=11, column=0, pady=(step, 4), sticky="ew")
        ttk.Label(directory, text="输出目录").pack(side="left")
        ttk.Button(directory, text="打开目录", style="Link.TButton", command=self._open_out_dir).pack(side="right")
        browse = ttk.Button(directory, text="浏览…", style="Link.TButton", command=self._browse_out_dir)
        browse.pack(side="right")
        entry = ttk.Entry(card, textvariable=self.out_dir_var, width=33)
        entry.grid(row=12, column=0, sticky="ew")
        self._locked.extend([entry, browse])
        ttk.Label(card, text="留空时保存到各自的源文件夹", style="Muted.TLabel").grid(
            row=13, column=0, sticky="w", pady=(4, 0))
        self._on_mode_change()

    def _build_footer(self, page: ttk.Frame, gap: int) -> None:
        card = ttk.Frame(page, style="Card.TFrame", padding=(self._px(18), self._px(12)))
        card.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(gap, 0))
        card.columnconfigure(0, weight=1)
        self.status_label = ttk.Label(card, style="Strong.TLabel", width=1, text="准备就绪")
        self.status_label.grid(row=0, column=0, sticky="ew")
        self.percent = ttk.Label(card, text="0%", style="Number.TLabel")
        self.percent.grid(row=0, column=1, sticky="e")
        self.progress_bar = ttk.Progressbar(card, variable=self.progress_var, mode="determinate")
        self.progress_bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 5))
        self.progress_label = ttk.Label(card, style="Muted.TLabel", width=1,
                                        text="添加视频后，可先预览每个文件的输出路径与码率。")
        self.progress_label.grid(row=2, column=0, columnspan=2, sticky="ew")
        self.preview_btn = ttk.Button(card, text="预览计划", command=self._preview)
        self.preview_btn.grid(row=0, column=2, rowspan=3, padx=(24, 10))
        self.start_btn = ttk.Button(card, text="开始压缩", style="Primary.TButton", command=self._start)
        self.start_btn.grid(row=0, column=3, rowspan=3)
        self.stop_btn = ttk.Button(card, text="停止压缩", style="Stop.TButton", command=self._stop)
        self.stop_btn.grid(row=0, column=3, rowspan=3)
        self.stop_btn.grid_remove()

    def _on_mode_change(self) -> None:
        mode = self.mode_var.get()
        self.param_entry.configure(textvariable=self.params[mode])
        self.param_label.configure(text={"target_size": "目标 MB", "crf": "CRF 0–51", "bitrate": "视频码率"}[mode])
        if mode == "target_size":
            self.two_pass_chk.grid()
        else:
            self.two_pass_chk.grid_remove()

    def _build_config(self) -> CompressConfig:
        mode = self.mode_var.get()
        value = self.params[mode].get().strip()
        fmt = self.format_var.get()
        return validate_config(CompressConfig(
            mode=mode, target_mb=parse_target_size(value) if mode == "target_size" else 99,
            crf=parse_crf(value) if mode == "crf" else 23,
            video_bitrate=value if mode == "bitrate" else "1500k", preset=self.preset_var.get(),
            audio_bitrate=self.audio_var.get(), no_audio=self.no_audio_var.get(),
            resize=self.resize_var.get(), out_format=fmt if fmt != FORMATS[0] else "",
            two_pass=self.two_pass_var.get(), yes=True,
            overwrite=self.policy_var.get() == POLICIES[1],
            skip_existing=self.policy_var.get() == POLICIES[2],
        ))

    def _save_settings(self) -> None:
        try:
            save_preferences(self.settings_path, self._build_config())
        except (ValueError, OSError) as exc:
            messagebox.showwarning("无法保存设置", str(exc), parent=self.root)
            return
        self._activity("默认设置已保存", "输出目录与覆盖权限不会保存。", SUCCESS)

    def _activity(self, title: str, detail: str, color: str | None = None) -> None:
        self.status_label.configure(text=title, foreground=color or INK)
        self.progress_label.configure(text=" ".join(detail.splitlines()))

    def _progress(self, value: float) -> None:
        self.progress_var.set(value)
        self.percent.configure(text=f"{value:.0f}%")

    def _ready(self) -> bool:
        return bool(self.rows) and not (
            self._running or self._closing or self._scanning or any(row.probing for row in self.rows.values())
        )

    def _sync_controls(self) -> None:
        locked = self._running or self._closing or self._scanning
        for widget in self._locked:
            widget.state(["disabled" if locked else "!disabled"])
        if self.no_audio_var.get():
            self.audio_box.state(["disabled"])
        if not self.rows:
            self.clear_btn.state(["disabled"])
            self.empty.place(relx=0.5, rely=0.54, anchor="center")
        else:
            self.empty.place_forget()
        self._selection()
        size = sum(r.info.size_bytes for r in self.rows.values() if r.info)
        self.count.configure(text=f"{len(self.rows)} 个文件   ·   {size / MIB:.1f} MB")
        for button in (self.preview_btn, self.start_btn):
            button.state(["!disabled" if self._ready() else "disabled"])
        if self._running:
            self.start_btn.grid_remove()
            self.stop_btn.grid()
            self.stop_btn.state(["disabled" if self._stop_event.is_set() else "!disabled"])
        else:
            self.stop_btn.grid_remove()
            self.start_btn.grid()

    def _selection(self, event=None) -> None:
        selection = self.tree.selection()
        can_remove = selection and not (self._running or self._closing or self._scanning)
        self.remove_btn.state(["!disabled" if can_remove else "disabled"])
        self.details_btn.state(["!disabled" if selection else "disabled"])
        detail = "选中条目查看文件信息，按 Delete 移除"
        if len(selection) == 1 and selection[0] in self.rows:
            row = self.rows[selection[0]]
            detail = row.problem or str(row.path)
            if row.result:
                detail = row.result.message or str(row.result.output)
        elif selection:
            detail = f"已选中 {len(selection)} 个文件"
        self.selected.configure(text=" ".join(detail.splitlines()))

    def _add_files(self) -> None:
        if self._running or self._closing or self._scanning:
            return
        patterns = " ".join(f"*.{ext}" for ext in sorted(VIDEO_EXTENSIONS))
        selected = filedialog.askopenfilenames(parent=self.root, title="选择视频文件",
                                               filetypes=[("视频文件", patterns), ("所有文件", "*")])
        self._add_paths([Path(name) for name in selected])

    def _add_folder(self) -> None:
        if self._running or self._closing or self._scanning:
            return
        folder = filedialog.askdirectory(parent=self.root, title="添加视频文件夹")
        if folder:
            self._scanning = True
            self._sync_controls()
            self._activity("正在查找视频", folder)
            self._submit("folder", "", gui_tasks.scan_folder, Path(folder), self.recursive_var.get(),
                         self._shutdown, self.out_dir_var.get().strip())

    def _add_paths(self, paths: list[Path]) -> None:
        if self._running or self._closing or not paths:
            return
        added = 0
        by_path = {row.path: iid for iid, row in self.rows.items()}
        for source in paths:
            path = source.absolute()
            try:
                key = identity(path)
            except (OSError, RuntimeError):
                key = (path,)
            # 同一路径被新文件替换时注销旧行，让迟到的探测结果失效。
            old = by_path.get(path)
            if old and self.rows[old].key != key:
                self._remove((old,))
                del by_path[path]
            if key in self._keys:
                continue
            self._serial += 1
            iid = f"file-{self._serial}"
            row = Row(path, key)
            self.rows[iid] = row
            by_path[path] = iid
            self._keys.add(key)
            self.tree.insert("", "end", iid=iid, values=(path.name, "—", "—", "—", "—", "读取中"))
            self._set_status(iid, "读取中", "muted")
            self._submit("probe", iid, probe, path, stop_event=row.stop)
            added += 1
        if added:
            self._activity("正在读取视频信息", f"新添加 {added} 项，读取期间可以继续添加或移除文件。")
            self._progress(0)
        else:
            self._activity("文件已在队列中", "已忽略重复文件。")
        self._sync_controls()

    def _remove(self, ids: tuple[str, ...]) -> None:
        if self._running or self._closing or self._scanning:
            return
        for iid in ids:
            row = self.rows.pop(iid)
            row.stop.set()
            self._keys.remove(row.key)
            self.tree.delete(iid)
        self._progress(0)
        self._sync_controls()
        self._activity("队列已更新", f"剩余 {len(self.rows)} 项。")

    def _remove_selected(self) -> None:
        self._remove(self.tree.selection())

    def _clear_list(self) -> None:
        self._remove(tuple(self.rows))

    def _set_status(self, iid: str, label: str, tag: str) -> None:
        tags = (tag, "stripe") if self.tree.index(iid) % 2 else (tag,)
        self.tree.set(iid, "状态", label)
        self.tree.item(iid, tags=tags)

    def _apply_probe(self, iid: str, info: VideoInfo | None, error: str = "") -> None:
        row = self.rows.get(iid)
        if row is None:
            return  # 已被移除的行 ID 不复用，晚到的事件可以安全丢弃。
        row.info, row.problem, row.probing = info, error, False
        if info:
            self.tree.item(iid, values=(
                row.path.name, f"{info.size_mb:.2f} MB", info.duration_str if info.duration else "未知",
                f"{info.width}×{info.height}", info.video_codec.upper() or "未知", "就绪",
            ))
            self._set_status(iid, "就绪", "ready")
        else:
            self._set_status(iid, "读取失败", "error")
        self._sync_controls()
        if self._ready():
            failed = sum(bool(item.problem) for item in self.rows.values())
            if failed:
                self._activity(f"{failed} 个文件读取失败", "选中失败项查看原因，开始时会重新尝试。", WARNING)
            else:
                self._activity("队列已就绪", "可预览输出计划，或按 Ctrl+Enter 开始压缩。")

    def _browse_out_dir(self) -> None:
        directory = filedialog.askdirectory(parent=self.root, title="选择输出目录")
        if directory:
            self.out_dir_var.set(directory)

    def _open_out_dir(self) -> None:
        directory = self.out_dir_var.get().strip()
        selection = self.tree.selection()
        if not directory and self.rows:
            row = self.rows[selection[0]] if selection else next(iter(self.rows.values()))
            directory = str(row.path.parent)
        try:
            path = Path(directory).expanduser().absolute()
            if not directory or not path.is_dir():
                raise ValueError("请先添加视频，或选择一个已存在的输出目录。")
            if sys.platform == "win32":
                os.startfile(path)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showwarning("无法打开目录", str(exc), parent=self.root)

    def _show_text(self, title: str, lines: list[tuple[str, str]]) -> None:
        """可滚动、可复制的计划和诊断信息，长路径或大批次不会撑出屏幕。"""
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        win.geometry(f"{self._px(720)}x{self._px(430)}")
        win.bind("<Escape>", lambda _: win.destroy())
        frame = ttk.Frame(win, padding=16)
        frame.pack(fill="both", expand=True)
        frame.rowconfigure(1, weight=1)
        frame.columnconfigure(0, weight=1)
        ttk.Label(frame, text=title, style="Section.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 8))
        style = ttk.Style(self.root)
        text = tk.Text(frame, wrap="word", bg=PAPER, fg=INK, highlightthickness=1, highlightbackground=LINE,
                       relief="flat", padx=12, pady=6, spacing3=5, font=style.lookup(".", "font"))
        bar = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=bar.set)
        text.tag_configure("title", foreground=ACCENT, font=style.lookup("Strong.TLabel", "font"), spacing1=10)
        text.tag_configure("error", foreground=ERROR)
        text.tag_configure("path", foreground=MUTED)
        for tag, line in lines:
            text.insert("end", line + "\n", tag)
        text.configure(state="disabled")
        text.grid(row=1, column=0, sticky="nsew")
        bar.grid(row=1, column=1, sticky="ns")
        ttk.Button(frame, text="关闭", command=win.destroy).grid(row=2, column=0, sticky="e", pady=(10, 0))
        text.focus_set()

    def _details(self) -> None:
        lines = []
        for iid in self.tree.selection():
            row = self.rows[iid]
            lines.extend([("title", row.path.name), ("path", str(row.path))])
            if row.info:
                info = row.info
                audio = f"{info.audio_codec}  {info.audio_channels} 声道" if info.has_audio else "无音频"
                lines.append(("body", f"{info.width}×{info.height}  ·  {info.fps:.2f} fps  ·  "
                                      f"{info.video_codec}  ·  {audio}  ·  {info.size_mb:.2f} MB"))
            elif row.problem:
                lines.append(("error", row.problem))
            if row.result:
                result = row.result
                if result.output:
                    lines.append(("path", f"→ {result.output}"))
                if result.status == "success":
                    lines.append(("body", f"完成，输出大小 {result.output_bytes / MIB:.2f} MB"))
                elif result.message:
                    lines.append(("error" if result.status == "failed" else "body", result.message))
        if lines:
            self._show_text("文件详情", lines)

    def _tools(self) -> None:
        self._show_text("FFmpeg 环境", [("body", self._tool_details),
                                     ("path", "可通过 FFMPEG_PATH 和 FFPROBE_PATH 分别指定工具。")])

    def _preview(self) -> None:
        if not self._ready():
            return
        try:
            cfg = self._build_config()
        except ValueError as exc:
            messagebox.showwarning("请检查参数", str(exc), parent=self.root)
            return
        snapshot = {r.path: (r.info, r.problem) for r in self.rows.values()}
        self._submit("preview", "", gui_tasks.preview, cfg, self.out_dir_var.get().strip(), snapshot, self._shutdown)

    def _start(self) -> None:
        if not self._ready():
            return
        try:
            cfg = self._build_config()
        except ValueError as exc:
            messagebox.showwarning("请检查参数", str(exc), parent=self.root)
            return
        if cfg.overwrite and not messagebox.askyesno(
            "确认覆盖", "已选择成功后覆盖。会替换已有的同名输出，是否继续？", parent=self.root
        ):
            return
        self._running = True
        self._stop_event.clear()
        for iid, row in self.rows.items():
            row.result = None
            self._set_status(iid, "等待", "muted")
        self._sync_controls()
        self._activity("正在准备压缩", "按 Esc 停止。", ACCENT)
        self._progress(0)
        rows = {row.path: iid for iid, row in self.rows.items()}
        self._submit("batch", "", gui_tasks.encode_queue, cfg, self.out_dir_var.get().strip(),
                     rows, self._events, self._stop_event)

    def _stop(self) -> None:
        if self._running:
            self._stop_event.set()
            self.stop_btn.state(["disabled"])
            self._activity("正在停止", "正在等待编码进程退出并清理临时文件…", WARNING)

    def _batch_event(self, kind: str, iid: str, data: tuple) -> None:
        row = self.rows[iid]
        total = len(self.rows)
        if kind == "start":
            index, job = data
            self.tree.see(iid)
            self._set_status(iid, "准备中", "busy")
            self._activity(f"[{index + 1}/{total}]  {row.path.name}", str(job.output or ""), ACCENT)
        elif kind == "progress" and not self._stop_event.is_set():
            index, percent, text = data
            self.progress_label.configure(text=text)
            self._set_status(iid, "编码中" if percent is None else f"{percent:.0f}%", "busy")
            if percent is not None:
                self._progress((index * 100 + percent) / total)
        elif kind == "result":
            index, result = data
            row.result = result
            status, color = {
                "success": ("已完成", "done"), "failed": ("失败", "error"),
                "skipped": ("已跳过", "muted"), "cancelled": ("已取消", "warn"),
            }[result.status]
            self._set_status(iid, status, color)
            if result.status != "cancelled":
                self._progress((index + 1) * 100 / total)
            self._selection()

    def _finish_run(self, batch: BatchResult | None, problem: Exception | None) -> None:
        self._running = False
        self._sync_controls()
        if problem:
            cancelled = isinstance(problem, Cancelled)
            for iid, row in self.rows.items():
                if not row.result:
                    self._set_status(iid, "已取消" if cancelled else "未完成", "warn")
            self._activity("已停止" if cancelled else "压缩未完成", str(problem), WARNING if cancelled else ERROR)
            if not cancelled:
                messagebox.showerror("压缩未完成", str(problem), parent=self.root)
            return
        counts = batch.summary
        saved = counts["saved_bytes"] / MIB
        text = f"节省 {saved:.2f} MB" if saved >= 0 else f"增加 {-saved:.2f} MB"
        summary = (f"成功 {counts['ok']}   失败 {counts['fail']}   跳过 {counts['skipped']}   "
                   f"取消 {counts['cancelled']}   ·   {text}")
        if counts["cancelled"]:
            self._activity("压缩已停止", summary, WARNING)
        elif counts["fail"]:
            title = "全部任务失败" if counts["fail"] == counts["total"] else "部分任务失败"
            self._activity(f"{title}，选中条目可查看详情", summary, ERROR)
        else:
            self._activity("队列处理完成", summary, SUCCESS)

    def _submit(self, kind: str, iid: str, function, *args, **kwargs) -> None:
        future = self._pool.submit(function, *args, **kwargs)
        self._pending.add(future)
        events = self._events
        future.add_done_callback(lambda done: events.put((kind, iid, done)))

    def _completed(self, kind: str, iid: str, future: Future) -> None:
        try:
            value = future.result()
            problem = None
        except CancelledError:
            return
        except Exception as exc:
            value, problem = None, exc
        if kind == "tools":
            self._tool_details = str(problem) if problem else "\n\n".join(value)
            self.tool_btn.configure(text="FFmpeg 不可用 · 查看原因" if problem else "FFmpeg 已就绪",
                                    style="Error.Link.TButton" if problem else "Ready.Link.TButton")
            if problem:
                self._activity("请检查 FFmpeg 环境", str(problem), ERROR)
        elif kind == "probe":
            self._apply_probe(iid, value, str(problem) if problem else "")
        elif kind == "folder":
            self._scanning = False
            self._sync_controls()
            if problem:
                self._activity("无法读取文件夹", str(problem), ERROR)
            elif value:
                self._add_paths(value)
            else:
                self._activity("未找到视频", "可勾选“含子目录”重试，或直接选择文件。")
        elif kind == "preview":
            if problem:
                messagebox.showwarning("无法预览", str(problem), parent=self.root)
            else:
                self._show_text("压缩计划", value)
        elif kind == "batch":
            self._finish_run(value, problem)

    def _poll(self) -> None:
        """只在主线程取事件。关闭时等后台资源完全回收后再销毁 Tcl 解释器。"""
        try:
            for _ in range(100):
                try:
                    kind, iid, data = self._events.get_nowait()
                except queue.Empty:
                    break
                if isinstance(data, Future):
                    self._pending.discard(data)
                    if not self._closing:
                        self._completed(kind, iid, data)
                elif not self._closing:
                    self._batch_event(kind, iid, data)
        finally:
            if self._closing and not self._pending:
                self._pool.shutdown(wait=True, cancel_futures=True)
                self.root.destroy()
            else:
                self.root.after(60, self._poll)

    def _on_close(self) -> None:
        if self._closing:
            return
        if self._running and not messagebox.askyesno(
            "关闭视频压缩", "编码还在进行。要停止任务，清理临时文件后退出吗？", parent=self.root
        ):
            return
        self._closing = True
        self._shutdown.set()
        for row in self.rows.values():
            row.stop.set()
        self._stop()
        self._sync_controls()
        self._pool.shutdown(wait=False, cancel_futures=True)


def main(argv: list[str] | None = None) -> int:
    configure_console()
    parser = argparse.ArgumentParser(description="视频压缩图形界面")
    parser.add_argument("--smoke-test", action="store_true", help="创建并关闭测试窗口，无显示器时跳过")
    args = parser.parse_args(argv)
    if tk is None:
        if args.smoke_test:
            print(f"跳过 GUI 冒烟测试。{_TK_MISSING}")
            return 0
        print(_TK_MISSING, file=sys.stderr)
        return 1
    enable_dpi_awareness()
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        if args.smoke_test:
            print(f"跳过 GUI 冒烟测试，当前环境无法创建窗口：{exc}")
            return 0
        print(f"无法启动图形界面：{exc}", file=sys.stderr)
        return 1
    if args.smoke_test:
        root.withdraw()
    app = VideoCompressApp(root, check_tools=not args.smoke_test)
    if args.smoke_test:
        root.after_idle(app._on_close)
    root.mainloop()
    if args.smoke_test:
        print("GUI 冒烟测试通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
