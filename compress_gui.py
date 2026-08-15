#!/usr/bin/env python3
"""
视频压缩工具 GUI — 基于 tkinter + ffmpeg，零额外依赖。
"""

import os
import queue
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from compress import (
    FFMPEG, FFMPEG_FOUND, __version__,
    probe, calc_video_bitrate, compress_single,
    normalize_resize, _parse_bitrate, _audio_bps_for_size,
    VideoInfo, CompressConfig,
)

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

FONT = ("Microsoft YaHei UI", 10)
FONT_SMALL = ("Microsoft YaHei UI", 9)
FONT_TITLE = ("Microsoft YaHei UI", 14, "bold")
PAD = 8
BG = "#f4f6f9"
ACCENT = "#2f6feb"
GREEN = "#1d9e5a"
RED = "#d64545"
ORANGE = "#b08a00"
GRAY = "#8a94a6"


def _setup_style(root: tk.Tk):
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(".", font=FONT, background=BG, foreground="#1c2430")
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground="#1c2430")
    style.configure("TLabelframe", background=BG, bordercolor="#d5dbe3",
                    relief="solid", borderwidth=1)
    style.configure("TLabelframe.Label", background=BG, foreground=ACCENT,
                    font=("Microsoft YaHei UI", 10, "bold"))
    style.configure("TButton", padding=(12, 6), background="#ffffff",
                    bordercolor="#ccd3dc", relief="flat", focuscolor=ACCENT)
    style.map("TButton",
              background=[("active", "#e8edf5"), ("disabled", "#f0f2f5")],
              bordercolor=[("active", "#b9c4d2")])
    style.configure("Accent.TButton", background=ACCENT, foreground="white",
                    bordercolor=ACCENT, font=("Microsoft YaHei UI", 10, "bold"))
    style.map("Accent.TButton",
              background=[("active", "#1f5cd0"), ("disabled", "#a9c1ee")],
              foreground=[("disabled", "#eef3fc")])
    style.configure("Danger.TButton", background="#ffffff", foreground=RED)
    style.map("Danger.TButton", background=[("active", "#fdecec")])
    style.configure("Treeview", background="white", fieldbackground="white",
                    foreground="#1c2430", rowheight=28, bordercolor="#e3e8ef",
                    relief="flat")
    style.configure("Treeview.Heading", background="#eef2f7", foreground="#3a4554",
                    font=("Microsoft YaHei UI", 9, "bold"), relief="flat",
                    padding=(6, 5))
    style.map("Treeview",
              background=[("selected", "#dbe7fd")],
              foreground=[("selected", "#1c2430")])
    style.configure("TProgressbar", background=ACCENT, troughcolor="#e3e8ef",
                    bordercolor="#e3e8ef", lightcolor=ACCENT, darkcolor=ACCENT)
    style.configure("TCheckbutton", background=BG, focuscolor=BG)
    style.map("TCheckbutton", background=[("active", BG)])
    style.configure("TRadiobutton", background=BG, focuscolor=BG)
    style.map("TRadiobutton", background=[("active", BG)])
    style.configure("TCombobox", fieldbackground="white", background="white",
                    arrowcolor="#3a4554")
    style.configure("TEntry", fieldbackground="white", bordercolor="#ccd3dc",
                    lightcolor="#ccd3dc")


class VideoCompressApp:
    _STATUS_TAGS = {
        "等待": "wait", "检测中...": "probe", "编码中...": "run",
        "已取消": "stop", "已停止": "stop",
    }

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"视频压缩工具 v{__version__}")
        self.root.configure(bg=BG)

        self.files: list[dict] = []
        self._row_seq = 0
        self._worker: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._progress_queue = queue.Queue()
        self._current_idx = -1

        self._build_ui()
        self._center_window()
        self._poll_progress()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── 布局 ─────────────────────────────────────────────────
    def _center_window(self):
        self.root.update_idletasks()
        w, h = 920, 680
        x = max(0, (self.root.winfo_screenwidth() - w) // 2)
        y = max(0, (self.root.winfo_screenheight() - h) // 3)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.minsize(800, 580)

    def _build_ui(self):
        self._build_header()
        self._build_file_list()
        self._build_settings()
        self._build_bottom()

    def _build_header(self):
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=PAD, pady=(PAD, 2))
        tk.Label(header, text="🎬 视频压缩工具", font=FONT_TITLE, bg=BG,
                 fg="#1c2430").pack(side="left")
        if FFMPEG_FOUND:
            tk.Label(header, text=f"ffmpeg: {os.path.dirname(FFMPEG)}",
                     font=FONT_SMALL, bg=BG, fg=GRAY).pack(side="right")
        else:
            tk.Label(header, text="⚠ 未找到 ffmpeg，请安装后重启",
                     font=FONT_SMALL, bg=BG, fg=RED).pack(side="right")

    def _build_file_list(self):
        frame = ttk.LabelFrame(self.root, text=" 文件列表 ", padding=PAD)
        frame.pack(fill="both", expand=True, padx=PAD, pady=(4, 4))
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

        columns = ("#", "文件名", "大小", "时长", "分辨率", "编码", "状态")
        self.tree = ttk.Treeview(frame, columns=columns, show="headings",
                                 selectmode="extended", height=12)
        widths = {"#": 36, "文件名": 220, "大小": 78, "时长": 62,
                  "分辨率": 86, "编码": 62, "状态": 86}
        for c in columns:
            self.tree.heading(c, text=c)
            self.tree.column(c, width=widths[c], anchor="e" if c == "大小" else "center",
                             stretch=(c == "文件名"))
        self.tree.column("#", anchor="center", stretch=False)
        self.tree.column("文件名", anchor="w")

        self.tree.tag_configure("wait", foreground=GRAY)
        self.tree.tag_configure("probe", foreground=GRAY)
        self.tree.tag_configure("run", foreground=ACCENT)
        self.tree.tag_configure("ok", foreground=GREEN)
        self.tree.tag_configure("fail", foreground=RED)
        self.tree.tag_configure("stop", foreground=ORANGE)
        self.tree.tag_configure("odd", background="#f8fafc")

        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        btn_frame = ttk.Frame(frame)
        btn_frame.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(PAD, 0))
        self.add_btn = ttk.Button(btn_frame, text="➕ 添加文件", command=self._add_files)
        self.add_btn.pack(side="left", padx=(0, 6))
        self.remove_btn = ttk.Button(btn_frame, text="🗑 移除选中", command=self._remove_selected)
        self.remove_btn.pack(side="left", padx=(0, 6))
        self.clear_btn = ttk.Button(btn_frame, text="清空列表", command=self._clear_list)
        self.clear_btn.pack(side="left")
        self._file_count_label = ttk.Label(btn_frame, text="", foreground=GRAY)
        self._file_count_label.pack(side="right")

    def _build_settings(self):
        bottom = ttk.Frame(self.root)
        bottom.pack(fill="x", padx=PAD, pady=(4, 4))
        bottom.columnconfigure(0, weight=1)
        bottom.columnconfigure(1, weight=1)

        left = ttk.LabelFrame(bottom, text=" 压缩设置 ", padding=PAD)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 4))

        mode_row = ttk.Frame(left)
        mode_row.pack(fill="x", pady=(0, 6))
        ttk.Label(mode_row, text="模式:").pack(side="left", padx=(0, 6))
        self.mode_var = tk.StringVar(value="target_size")
        for text, value in (("目标大小", "target_size"), ("CRF", "crf"), ("码率", "bitrate")):
            ttk.Radiobutton(mode_row, text=text, variable=self.mode_var,
                            value=value, command=self._on_mode_change).pack(side="left", padx=(0, 8))

        param_row = ttk.Frame(left)
        param_row.pack(fill="x", pady=(0, 6))
        self.param_label = ttk.Label(param_row, text="目标(MB):")
        self.param_label.pack(side="left", padx=(0, 4))
        self.param_entry = ttk.Entry(param_row, width=10)
        self.param_entry.pack(side="left", padx=(0, 4))
        self.param_entry.insert(0, "99")

        opt_row = ttk.Frame(left)
        opt_row.pack(fill="x", pady=(0, 6))
        ttk.Label(opt_row, text="预设:").pack(side="left", padx=(0, 4))
        self.preset_var = tk.StringVar(value="medium")
        ttk.Combobox(opt_row, textvariable=self.preset_var, width=9,
                     values=["ultrafast", "fast", "medium", "slow", "veryslow"],
                     state="readonly").pack(side="left", padx=(0, 12))
        ttk.Label(opt_row, text="音频码率:").pack(side="left", padx=(0, 4))
        self.audio_var = tk.StringVar(value="128k")
        ttk.Combobox(opt_row, textvariable=self.audio_var, width=7,
                     values=["64k", "96k", "128k", "160k", "192k", "256k"]).pack(side="left")

        chk_row = ttk.Frame(left)
        chk_row.pack(fill="x", pady=(0, 6))
        self.no_audio_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(chk_row, text="移除音频", variable=self.no_audio_var).pack(side="left", padx=(0, 12))
        self.keep_fmt_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(chk_row, text="保持原格式", variable=self.keep_fmt_var).pack(side="left", padx=(0, 12))
        self.two_pass_var = tk.BooleanVar(value=True)
        self.two_pass_chk = ttk.Checkbutton(chk_row, text="两遍编码(精确)", variable=self.two_pass_var)
        self.two_pass_chk.pack(side="left")

        resize_row = ttk.Frame(left)
        resize_row.pack(fill="x")
        ttk.Label(resize_row, text="缩放:").pack(side="left", padx=(0, 4))
        self.resize_var = tk.StringVar(value="")
        ttk.Entry(resize_row, textvariable=self.resize_var, width=10).pack(side="left", padx=(0, 6))
        ttk.Label(resize_row, text="留空不缩放, 如 1280x720", foreground=GRAY,
                  font=FONT_SMALL).pack(side="left")

        right = ttk.LabelFrame(bottom, text=" 输出 & 进度 ", padding=PAD)
        right.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        right.columnconfigure(0, weight=1)

        out_row = ttk.Frame(right)
        out_row.pack(fill="x", pady=(0, 8))
        ttk.Label(out_row, text="输出目录:").pack(side="left", padx=(0, 4))
        self.out_dir_var = tk.StringVar(value=os.path.abspath("."))
        ttk.Entry(out_row, textvariable=self.out_dir_var).pack(side="left", fill="x", expand=True, padx=(0, 4))
        ttk.Button(out_row, text="浏览", command=self._browse_out_dir, width=6).pack(side="right")

        self.progress_var = tk.DoubleVar(value=0)
        self.progress_bar = ttk.Progressbar(right, variable=self.progress_var,
                                            mode="determinate")
        self.progress_bar.pack(fill="x", pady=(0, 2))

        self.progress_label = ttk.Label(right, text="", font=FONT_SMALL)
        self.progress_label.pack(fill="x")

        self.status_label = ttk.Label(right, text="就绪 — 请添加文件",
                                      foreground=GRAY, font=FONT_SMALL)
        self.status_label.pack(fill="x", pady=(6, 0))

    def _build_bottom(self):
        bottom = ttk.Frame(self.root)
        bottom.pack(fill="x", padx=PAD, pady=(2, PAD))
        self.start_btn = ttk.Button(bottom, text="▶ 开始压缩", style="Accent.TButton",
                                    command=self._start)
        self.start_btn.pack(side="left", padx=(0, 6))
        self.stop_btn = ttk.Button(bottom, text="⏹ 停止", style="Danger.TButton",
                                   command=self._stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(0, 6))
        ttk.Button(bottom, text="🔍 预览参数", command=self._preview).pack(side="left", padx=(0, 6))
        ttk.Button(bottom, text="📂 打开输出目录", command=self._open_out_dir).pack(side="left", padx=(0, 6))
        ttk.Button(bottom, text="退出", command=self._on_close).pack(side="right")

    # ── 文件列表操作 ─────────────────────────────────────────
    def _add_files(self):
        paths = filedialog.askopenfilenames(
            title="选择视频文件",
            filetypes=[("视频文件", "*.mp4 *.mkv *.mov *.webm *.avi *.flv *.wmv *.ts *.m2ts *.mts *.3gp *.m4v"),
                       ("所有文件", "*.*")],
        )
        added = 0
        for p in paths:
            if any(f["path"] == p for f in self.files):
                continue
            self._row_seq += 1
            self.files.append({"path": p, "info": None, "status": "检测中..."})
            idx = len(self.files)
            self._insert_row(self._row_seq, p, None, "检测中...", tag="probe")
            threading.Thread(target=self._probe_one, args=(idx, p), daemon=True).start()
            added += 1
        if added:
            self._update_file_count()
            self.status_label.config(text=f"正在读取 {added} 个文件信息...", foreground=GRAY)

    def _probe_one(self, idx: int, path: str):
        try:
            info = probe(path)
            self._progress_queue.put(("probe_done", idx, info))
        except Exception:
            self._progress_queue.put(("probe_fail", idx, path))

    def _remove_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        indices = sorted([self.tree.index(i) for i in sel], reverse=True)
        for idx in indices:
            self.tree.delete(self.tree.get_children()[idx])
            del self.files[idx]
        self._refresh_numbering()
        self._update_file_count()

    def _clear_list(self):
        self.tree.delete(*self.tree.get_children())
        self.files.clear()
        self._update_file_count()

    def _refresh_numbering(self):
        for i, row in enumerate(self.tree.get_children()):
            vals = list(self.tree.item(row, "values"))
            vals[0] = str(i + 1)
            tags = [t for t in self.tree.item(row, "tags") if t != "odd"]
            if i % 2:
                tags.append("odd")
            self.tree.item(row, values=tuple(vals), tags=tuple(tags))

    def _update_file_count(self):
        total = len(self.files)
        total_mb = sum(f["info"].size_mb for f in self.files if f["info"])
        self._file_count_label.config(text=f"{total} 个文件, 合计 {total_mb:.0f} MB")

    def _insert_row(self, iid: int, path: str, info: VideoInfo | None,
                    status: str, tag: str = "wait"):
        pos = len(self.tree.get_children()) + 1
        if info:
            vals = (str(pos), os.path.basename(path), f"{info.size_mb:.0f} MB",
                    info.duration_str, f"{info.width}x{info.height}",
                    info.video_codec or "?", status)
        else:
            vals = (str(pos), os.path.basename(path), "?", "?", "?", "?", status)
        tags = [tag]
        if pos % 2 == 0:  # 按行位置取斑马纹
            tags.append("odd")
        self.tree.insert("", "end", iid=str(iid), values=vals, tags=tuple(tags))

    def _row_iid(self, idx: int) -> str | None:
        children = self.tree.get_children()
        if 0 <= idx < len(children):
            return children[idx]
        return None

    def _update_row_status(self, idx: int, status: str, tag: str | None = None):
        iid = self._row_iid(idx)
        if not iid:
            return
        if tag is None:
            tag = self._STATUS_TAGS.get(status, "wait")
        self.tree.set(iid, "状态", status)
        tags = [t for t in self.tree.item(iid, "tags") if t != "odd"]
        tags.append(tag)
        if self.tree.index(iid) % 2 == 1:  # 按行位置取斑马纹
            tags.append("odd")
        self.tree.item(iid, tags=tuple(tags))

    def _apply_probe(self, idx: int, info: VideoInfo):
        if idx >= len(self.files):
            return
        self.files[idx]["info"] = info
        iid = self._row_iid(idx)
        if not iid:
            return
        self.tree.item(iid, values=(
            str(idx + 1), os.path.basename(info.path),
            f"{info.size_mb:.0f} MB", info.duration_str,
            f"{info.width}x{info.height}", info.video_codec or "?", "等待"))
        self._update_row_status(idx, "等待", "wait")
        self._update_file_count()

    # ── 设置操作 ─────────────────────────────────────────────
    def _on_mode_change(self):
        mode = self.mode_var.get()
        self.param_entry.delete(0, "end")
        if mode == "target_size":
            self.param_label.config(text="目标(MB):")
            self.param_entry.insert(0, "99")
            self.two_pass_chk.config(state="normal")
        elif mode == "crf":
            self.param_label.config(text="CRF(0-51):")
            self.param_entry.insert(0, "23")
            self.two_pass_chk.config(state="disabled")
        elif mode == "bitrate":
            self.param_label.config(text="码率:")
            self.param_entry.insert(0, "1500k")
            self.two_pass_chk.config(state="disabled")

    def _browse_out_dir(self):
        d = filedialog.askdirectory(title="选择输出目录")
        if d:
            self.out_dir_var.set(d)

    def _build_config(self) -> CompressConfig:
        mode = self.mode_var.get()
        param = self.param_entry.get().strip()

        if mode == "target_size":
            try:
                target = float(param)
            except ValueError:
                raise ValueError("目标大小必须是数字 (MB)")
            if target <= 0:
                raise ValueError("目标大小必须大于 0")
            target_mb, crf, vbr = target, 23, ""
        elif mode == "crf":
            try:
                crf = int(param)
            except ValueError:
                raise ValueError("CRF 必须是整数 (0-51)")
            if not 0 <= crf <= 51:
                raise ValueError("CRF 必须在 0-51 之间")
            target_mb, vbr = 0, ""
        else:
            vbr = param
            _parse_bitrate(vbr)  # 校验格式，抛 ValueError
            target_mb, crf = 0, 23

        if not self.no_audio_var.get():
            _parse_bitrate(self.audio_var.get())

        resize = ""
        if self.resize_var.get().strip():
            resize = normalize_resize(self.resize_var.get())

        return CompressConfig(
            mode=mode,
            target_mb=target_mb,
            crf=crf,
            video_bitrate=vbr,
            preset=self.preset_var.get(),
            audio_bitrate=self.audio_var.get(),
            no_audio=self.no_audio_var.get(),
            resize=resize,
            out_format="" if self.keep_fmt_var.get() else "mp4",
            dry_run=False,
            yes=True,
            two_pass=self.two_pass_var.get(),
        )

    # ── 预览 ─────────────────────────────────────────────────
    def _preview(self):
        if not self.files:
            messagebox.showinfo("提示", "请先添加文件")
            return
        try:
            cfg = self._build_config()
        except ValueError as e:
            messagebox.showwarning("参数错误", str(e))
            return

        mode_name = {"target_size": "目标大小", "crf": "CRF", "bitrate": "码率"}[cfg.mode]
        lines = [f"输出目录: {self.out_dir_var.get()}",
                 f"模式: {mode_name} | 预设: {cfg.preset} | 音频: {'无' if cfg.no_audio else cfg.audio_bitrate}"
                 + (" | 两遍编码" if cfg.two_pass else ""), ""]

        for f in self.files:
            info = f["info"]
            name = os.path.basename(f["path"])
            if info is None:
                lines.append(f"⚠ {name} — 信息不可用")
                continue
            out = self._out_path(cfg, f)
            lines.append(f"{name} → {os.path.basename(out)}")
            if cfg.mode == "target_size":
                try:
                    abps = _audio_bps_for_size(cfg, info, _out_ext(cfg, info, out))
                    vbr = calc_video_bitrate(info, cfg.target_mb, abps)
                    est = (int(vbr[:-1]) * 1000 + abps) * info.duration / 8 / 1024 / 1024
                    lines.append(f"    视频码率≈{vbr}, 预估输出≈{est:.1f} MB (目标 {cfg.target_mb:g} MB)")
                except ValueError as e:
                    lines.append(f"    ⚠ {e}")
            elif cfg.mode == "bitrate":
                try:
                    vbps = _parse_bitrate(cfg.video_bitrate)
                    abps = 0 if cfg.no_audio else _parse_bitrate(cfg.audio_bitrate)
                    est = (vbps + abps) * info.duration / 8 / 1024 / 1024
                    lines.append(f"    码率 {cfg.video_bitrate}, 预估输出≈{est:.1f} MB")
                except ValueError:
                    lines.append("    ⚠ 码率格式无效")
            else:
                lines.append(f"    CRF {cfg.crf} (质量模式, 大小不可预估)")
            if cfg.resize:
                lines.append(f"    缩放: {cfg.resize}")
        messagebox.showinfo("预览参数", "\n".join(lines))

    # ── 压缩流程 ─────────────────────────────────────────────
    def _start(self):
        if not self.files:
            messagebox.showinfo("提示", "请先添加文件")
            return
        if self._worker and self._worker.is_alive():
            messagebox.showinfo("提示", "正在压缩中")
            return
        try:
            cfg = self._build_config()          # 主线程构建配置 (tk 变量仅主线程可读)
        except ValueError as e:
            messagebox.showwarning("参数错误", str(e))
            return
        out_dir = self.out_dir_var.get()
        self._stop_event.clear()
        self._current_idx = -1
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.add_btn.config(state="disabled")
        self.remove_btn.config(state="disabled")
        self.clear_btn.config(state="disabled")
        self.progress_var.set(0)
        self.progress_label.config(text="")
        self.status_label.config(text="准备中...", foreground=ACCENT)
        self._worker = threading.Thread(target=self._encode_all, args=(cfg, out_dir), daemon=True)
        self._worker.start()

    def _stop(self):
        self._stop_event.set()
        self.status_label.config(text="⏹ 正在停止...", foreground=ORANGE)

    def _encode_all(self, cfg: CompressConfig, out_dir: str):
        total = len(self.files)
        stopped = False
        used_outputs: set[str] = set()

        for i, f in enumerate(self.files):
            if self._stop_event.is_set():
                stopped = True
                break
            self._current_idx = i
            self._progress_queue.put(("status", i, f"正在编码 ({i + 1}/{total})..."))
            self._progress_queue.put(("row_status", i, "编码中..."))

            out_path = self._out_path(cfg, f, out_dir)
            if out_path in used_outputs:
                stem, ext = os.path.splitext(out_path)
                n = 2
                while f"{stem}_{n}{ext}" in used_outputs:
                    n += 1
                out_path = f"{stem}_{n}{ext}"
            used_outputs.add(out_path)

            def cb(pct, text, _i=i):
                self._progress_queue.put(("progress", _i, (pct, text)))
                if pct is not None:
                    self._progress_queue.put(("row_progress", _i, f"{pct:.0f}%"))

            try:
                ok = compress_single(cfg, f["path"], out_path,
                                     progress_cb=cb, quiet=True,
                                     stop_event=self._stop_event)
            except (ValueError, RuntimeError) as e:
                self.files[i]["status"] = "✗ 失败"
                self._progress_queue.put(("fail", i, f"失败: {e}"))
                continue

            if not ok:
                if self._stop_event.is_set():
                    stopped = True
                    self._progress_queue.put(("row_status", i, "已停止"))
                    break
                self.files[i]["status"] = "✗ 失败"
                self._progress_queue.put(("fail", i, "压缩失败"))
                continue

            self.files[i]["status"] = "✓ 完成"
            try:
                out_mb = os.path.getsize(out_path) / 1024 / 1024
            except OSError:
                out_mb = 0
            self._progress_queue.put(("done", i, f"完成 → {out_mb:.1f} MB"))
            self._progress_queue.put(("update_size", i, f"{out_mb:.0f} MB"))

        if stopped:
            for j in range(self._current_idx + 1, total):
                self._progress_queue.put(("row_status", j, "已取消"))
            self._progress_queue.put(("all_stopped", -1, ""))
        else:
            self._progress_queue.put(("all_done", -1, ""))

    def _out_path(self, cfg: CompressConfig, f: dict, out_dir: str | None = None) -> str:
        if out_dir is None:
            out_dir = self.out_dir_var.get()
        ext = f".{cfg.out_format}" if cfg.out_format else os.path.splitext(f["path"])[1]
        name = os.path.splitext(os.path.basename(f["path"]))[0]
        if not os.path.isdir(out_dir):
            try:
                os.makedirs(out_dir, exist_ok=True)
            except OSError:
                out_dir = "."
        return os.path.join(out_dir, f"{name}_compressed{ext}")

    # ── 事件轮询 (主线程) ────────────────────────────────────
    def _poll_progress(self):
        try:
            while True:
                tag, idx, data = self._progress_queue.get_nowait()
                if tag == "probe_done":
                    self._apply_probe(idx, data)
                elif tag == "probe_fail":
                    self._update_row_status(idx, "读取失败", "fail")
                elif tag == "progress":
                    pct, text = data
                    if pct is not None:
                        self.progress_var.set(pct)
                    self.progress_label.config(text=text)
                elif tag == "row_progress":
                    self._update_row_status(idx, data, "run")
                elif tag == "row_status":
                    self._update_row_status(idx, data)
                elif tag == "status":
                    self.status_label.config(text=data, foreground=ACCENT)
                elif tag == "done":
                    self._update_row_status(idx, "✓ 完成", "ok")
                    self.status_label.config(text=data, foreground=GREEN)
                elif tag == "fail":
                    self._update_row_status(idx, "✗ 失败", "fail")
                    self.status_label.config(text=data, foreground=RED)
                elif tag == "all_done":
                    self.progress_var.set(100)
                    self._finish_run("全部完成 ✓")
                elif tag == "all_stopped":
                    self._finish_run("已停止")
        except queue.Empty:
            pass
        self.root.after(150, self._poll_progress)

    def _finish_run(self, text: str):
        self.start_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self.add_btn.config(state="normal")
        self.remove_btn.config(state="normal")
        self.clear_btn.config(state="normal")
        color = GREEN if text == "全部完成 ✓" else (ORANGE if text == "已停止" else GRAY)
        if text:
            self.status_label.config(text=text, foreground=color)
        self._update_file_count()

    # ── 其他 ─────────────────────────────────────────────────
    def _open_out_dir(self):
        d = self.out_dir_var.get()
        if not os.path.isdir(d):
            messagebox.showwarning("提示", "输出目录不存在")
            return
        try:
            if sys.platform == "win32":
                os.startfile(d)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", d])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception as e:
            messagebox.showwarning("提示", f"无法打开目录: {e}")

    def _on_close(self):
        if self._worker and self._worker.is_alive():
            if not messagebox.askyesno("确认退出", "压缩正在进行，确定要退出吗？"):
                return
            self._stop_event.set()
            self.root.after(400, self._force_close)
            return
        self.root.destroy()

    def _force_close(self):
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=0.5)
        self.root.destroy()


def _out_ext(cfg: CompressConfig, info: VideoInfo, out_path: str) -> str:
    if cfg.out_format:
        return cfg.out_format.lower().lstrip(".")
    return os.path.splitext(out_path)[1].lstrip(".").lower() or info.container


if __name__ == "__main__":
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    _setup_style(root)
    app = VideoCompressApp(root)
    root.mainloop()
