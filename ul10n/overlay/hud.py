"""Windows global-hotkey floating overlay HUD for live in-game translation & glossary editing.

Features:
- System-wide customizable global hotkey (default `Alt+L`, live rebindable from Settings).
- Instant 3-way filter: 实时 (live captured) / 全部 (all) / 待修 (flagged + failed).
- Opacity toggle (97% / 80%) for unobtrusive overlay over gameplay.
- Inline edit + Save (`Ctrl+Enter`), async AI Retranslate, 1-click Undo (`prev_translation`),
  Skip/Ignore, AND quick inline「存为术语」bar — every change hot-syncs immediately to the game.
- Non-disruptive live refresh: incoming game lines never overwrite text you're actively typing.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import queue
import re
import sys
import threading
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ul10n.server.state import AppServices

_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_NOREPEAT = 0x4000
_WM_HOTKEY = 0x0312
_WM_QUIT = 0x0012
_WM_REBIND = 0x0400 + 42
_HOTKEY_ID = 0x554C

_KEY_VK_MAP: dict[str, int] = {
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): ord(str(d)) for d in range(10)},
    "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73,
    "F5": 0x74, "F6": 0x75, "F7": 0x76, "F8": 0x77,
    "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
}

_FALLBACK_CANDIDATES: tuple[tuple[str, int, int], ...] = (
    ("Alt+L", _MOD_ALT | _MOD_NOREPEAT, 0x4C),
    ("Alt+Shift+L", _MOD_ALT | _MOD_SHIFT | _MOD_NOREPEAT, 0x4C),
    ("Ctrl+Shift+L", _MOD_CONTROL | _MOD_SHIFT | _MOD_NOREPEAT, 0x4C),
    ("F8", _MOD_NOREPEAT, 0x77),
)


def parse_hotkey_spec(label: str) -> tuple[str, int, int] | None:
    """Parse hotkey spec like `Alt+L`, `Ctrl+Shift+L`, or `F8` into `(label, mods, vk)`."""
    raw = (label or "").strip()
    if not raw:
        return None
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    if not parts:
        return None
    mods = _MOD_NOREPEAT
    vk = 0
    norm_parts: list[str] = []
    for p in parts:
        low = p.lower()
        if low == "alt":
            mods |= _MOD_ALT
            norm_parts.append("Alt")
        elif low in ("ctrl", "control"):
            mods |= _MOD_CONTROL
            norm_parts.append("Ctrl")
        elif low == "shift":
            mods |= _MOD_SHIFT
            norm_parts.append("Shift")
        else:
            up = p.upper()
            if up in _KEY_VK_MAP:
                vk = _KEY_VK_MAP[up]
                norm_parts.append(up)
            else:
                return None
    if not vk:
        return None
    return "+".join(norm_parts), mods, vk


class InGameOverlayHUD:
    """Thread-safe native topmost overlay window with customizable Windows global hotkey."""

    def __init__(
        self,
        services: AppServices,
        hotkey_label: str = "Alt+L",
        *,
        show_original: bool = True,
    ) -> None:
        self.services = services
        self.hotkey_label = (hotkey_label or "Alt+L").strip() or "Alt+L"
        self._desired_hotkey = self.hotkey_label
        self._show_original = bool(show_original)
        self._cmd_q: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._ui_thread: threading.Thread | None = None
        self._hk_thread: threading.Thread | None = None
        self._hk_thread_id: int = 0
        self._stop_evt = threading.Event()
        self._visible = False
        self._hotkey_registered = False
        self._started = False
        self._recent_lock = threading.Lock()
        self._recent_live_ids: dict[int, float] = {}

    @property
    def show_original(self) -> bool:
        return self._show_original

    def set_show_original(self, enabled: bool) -> None:
        self._show_original = bool(enabled)
        self._cmd_q.put(("set_show_original", self._show_original))

    @property
    def status(self) -> dict[str, Any]:
        return {
            "enabled": self._started,
            "visible": self._visible,
            "hotkey": self.hotkey_label,
            "hotkey_active": self._hotkey_registered,
            "show_original": self._show_original,
        }

    def start(self) -> None:
        if self._started or sys.platform != "win32":
            return
        self._started = True
        self._stop_evt.clear()
        self.services.bus.add_listener(self._on_bus_event)
        self._ui_thread = threading.Thread(target=self._run_tk_loop, name="ul10n-overlay-ui", daemon=True)
        self._ui_thread.start()
        self._hk_thread = threading.Thread(target=self._run_hotkey_loop, name="ul10n-hotkey", daemon=True)
        self._hk_thread.start()

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        self._stop_evt.set()
        self.services.bus.remove_listener(self._on_bus_event)
        self._cmd_q.put(("quit", None))
        if sys.platform == "win32" and self._hk_thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._hk_thread_id, _WM_QUIT, 0, 0)
            except Exception:
                pass

    def update_hotkey(self, new_label: str) -> None:
        """Dynamically re-register the global hotkey without restarting the app."""
        spec = parse_hotkey_spec(new_label)
        if not spec:
            return
        self._desired_hotkey = spec[0]
        if sys.platform == "win32" and self._hk_thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._hk_thread_id, _WM_REBIND, 0, 0)
            except Exception:
                pass

    def toggle(self) -> bool:
        if not self._started:
            self.start()
        self._cmd_q.put(("toggle", None))
        return not self._visible

    def show(self) -> None:
        if not self._started:
            self.start()
        self._cmd_q.put(("show", None))

    def hide(self) -> None:
        self._cmd_q.put(("hide", None))

    def _on_bus_event(self, payload: dict[str, Any]) -> None:
        if payload.get("type") == "live_entry":
            data = payload.get("data") or {}
            target_pid = self.services.active_project_id
            if not target_pid:
                projs = self.services.global_store.list_projects()
                target_pid = projs[0].id if projs else None
            if data.get("project_id") != target_pid:
                return
            ent = data.get("entry") or {}
            eid = ent.get("id")
            if eid is not None:
                now = time.monotonic()
                with self._recent_lock:
                    self._recent_live_ids[int(eid)] = now
                    if len(self._recent_live_ids) > 256:
                        self._recent_live_ids.pop(next(iter(self._recent_live_ids)))
                        cutoff = now - 60.0
                        self._recent_live_ids = {k: v for k, v in self._recent_live_ids.items() if v >= cutoff}
            # Zero Tkinter queue churn while HUD is hidden during active gameplay
            if self._visible:
                self._cmd_q.put(("refresh", None))

    def _register_preferred_hotkey(self, user32) -> bool:
        try:
            user32.UnregisterHotKey(None, _HOTKEY_ID)
        except Exception:
            pass
        candidates: list[tuple[str, int, int]] = []
        parsed = parse_hotkey_spec(self._desired_hotkey)
        if parsed:
            candidates.append(parsed)
        for cand in _FALLBACK_CANDIDATES:
            if not any(c[0] == cand[0] for c in candidates):
                candidates.append(cand)
        for label, mods, vk in candidates:
            if user32.RegisterHotKey(None, _HOTKEY_ID, mods, vk):
                self.hotkey_label = label
                self._hotkey_registered = True
                self._cmd_q.put(("hotkey_label", label))
                return True
        self._hotkey_registered = False
        return False

    def _run_hotkey_loop(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._hk_thread_id = int(kernel32.GetCurrentThreadId())
        self._register_preferred_hotkey(user32)
        msg = ctypes.wintypes.MSG()
        try:
            while not self._stop_evt.is_set():
                res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    break
                if msg.message == _WM_HOTKEY and msg.wParam == _HOTKEY_ID:
                    self._cmd_q.put(("toggle", None))
                elif msg.message == _WM_REBIND:
                    self._register_preferred_hotkey(user32)
        finally:
            try:
                user32.UnregisterHotKey(None, _HOTKEY_ID)
            except Exception:
                pass
            self._hotkey_registered = False

    def _run_tk_loop(self) -> None:
        try:
            import tkinter as tk
            from tkinter import ttk
        except Exception:
            self._started = False
            return

        # Refined Obsidian Jade studio palette matching UL10nForge WebUI
        bg = "#0d1016"
        surface = "#141822"
        elevated = "#1c2230"
        border = "#2a3242"
        fg = "#f1f4f9"
        muted = "#8b96a8"
        accent = "#34c794"
        accent_hover = "#42dba6"
        accent_soft = "#14352a"
        warn = "#eab354"
        danger = "#e66b6b"

        root = tk.Tk()
        root.title(f"UL10nForge · 游戏内悬浮改译 ({self.hotkey_label})")
        root.configure(bg=bg)
        root.attributes("-topmost", True)
        try:
            root.attributes("-alpha", 0.96)
            root.attributes("-toolwindow", True)
        except Exception:
            pass

        win_w, win_h = 560, 668
        screen_w = root.winfo_screenwidth()
        x_pos = max(20, screen_w - win_w - 24)
        root.geometry(f"{win_w}x{win_h}+{x_pos}+38")
        root.minsize(470, 520)
        root.withdraw()

        style = ttk.Style(root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "HUD.Treeview",
            background=surface,
            fieldbackground=surface,
            foreground=fg,
            bordercolor=border,
            rowheight=31,
            font=("Microsoft YaHei UI", 9),
        )
        style.configure(
            "HUD.Treeview.Heading",
            background=elevated,
            foreground=muted,
            relief="flat",
            font=("Microsoft YaHei UI", 8, "bold"),
        )
        style.map(
            "HUD.Treeview",
            background=[("selected", accent_soft)],
            foreground=[("selected", "#ffffff")],
        )

        ui_state: dict[str, Any] = {
            "filter": "live",       # live | all | flagged
            "translucent": False,
            "show_original": bool(self._show_original),
            "follow_latest": True,
            "entries": {},          # iid -> Entry
            "selected_id": None,
            "latest_top_id": None,
            "loaded_tr": "",
            "loaded_orig": "",
            "project_id": None,
            "busy": False,
        }

        # ── Top Accent Hairline + Header ──────────────────────────────────
        tk.Frame(root, bg=accent, height=2).pack(side="top", fill="x")
        header = tk.Frame(root, bg=surface, padx=12, pady=9)
        header.pack(side="top", fill="x")
        lbl_title = tk.Label(
            header,
            text="实时译文悬浮窗",
            bg=surface,
            fg=fg,
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        lbl_title.pack(side="left")

        btn_hide = tk.Button(
            header,
            text=f"收起 ({self.hotkey_label})",
            bg=elevated,
            fg=muted,
            activebackground=border,
            activeforeground=fg,
            relief="flat",
            padx=9,
            pady=2,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8),
        )
        btn_hide.pack(side="right")

        btn_alpha = tk.Button(
            header,
            text="半透明",
            bg=elevated,
            fg=muted,
            activebackground=border,
            activeforeground=fg,
            relief="flat",
            padx=8,
            pady=2,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8),
        )
        btn_alpha.pack(side="right", padx=(0, 6))

        btn_show_orig = tk.Button(
            header,
            text="显示原文",
            bg=accent_soft,
            fg="#9be5c8",
            activebackground=accent_soft,
            activeforeground=fg,
            relief="flat",
            padx=8,
            pady=2,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8),
        )
        btn_show_orig.pack(side="right", padx=(0, 6))

        btn_follow = tk.Button(
            header,
            text="跟随最新",
            bg=accent_soft,
            fg="#9be5c8",
            activebackground=accent_soft,
            activeforeground=fg,
            relief="flat",
            padx=8,
            pady=2,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8),
        )
        btn_follow.pack(side="right", padx=(0, 6))

        # ── Filter Tabs + Search Row ──────────────────────────────────────
        toolbar = tk.Frame(root, bg=bg, padx=10, pady=8)
        toolbar.pack(side="top", fill="x")

        tab_frame = tk.Frame(toolbar, bg=bg)
        tab_frame.pack(side="left", padx=(0, 8))
        tab_btns: dict[str, tk.Button] = {}
        for key, label in (("live", "实时"), ("all", "全部"), ("attention", "待修")):
            b = tk.Button(
                tab_frame,
                text=label,
                relief="flat",
                padx=9,
                pady=3,
                cursor="hand2",
                font=("Microsoft YaHei UI", 8),
            )
            b.pack(side="left", padx=(0, 4))
            tab_btns[key] = b

        search_var = tk.StringVar()
        ent_search = tk.Entry(
            toolbar,
            textvariable=search_var,
            bg=surface,
            fg=fg,
            insertbackground=fg,
            relief="flat",
            highlightthickness=1,
            highlightbackground=border,
            highlightcolor=accent,
            font=("Microsoft YaHei UI", 9),
        )
        ent_search.pack(side="left", fill="x", expand=True, ipady=4)

        btn_refresh = tk.Button(
            toolbar,
            text="刷新",
            bg=elevated,
            fg=muted,
            activebackground=border,
            activeforeground=fg,
            relief="flat",
            padx=8,
            pady=3,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8),
        )
        btn_refresh.pack(side="right", padx=(6, 0))

        # ── Pack Bottom Panels BEFORE Treeview so 125%/150% DPI never clips editor! ──
        # Quick Inline Glossary Bar (bottom-most)
        glos_bar = tk.Frame(
            root,
            bg=surface,
            padx=12,
            pady=8,
            highlightbackground=border,
            highlightthickness=1,
        )
        glos_bar.pack(side="bottom", fill="x", padx=10, pady=(0, 10))
        tk.Label(
            glos_bar,
            text="顺手存术语（存入后本游戏后续实时翻译立即按此译名统一）：",
            bg=surface,
            fg=muted,
            font=("Microsoft YaHei UI", 8),
        ).pack(anchor="w", pady=(0, 5))
        glos_row = tk.Frame(glos_bar, bg=surface)
        glos_row.pack(fill="x")
        term_src_var = tk.StringVar()
        term_dst_var = tk.StringVar()
        ent_term_src = tk.Entry(
            glos_row,
            textvariable=term_src_var,
            bg=bg,
            fg=fg,
            insertbackground=fg,
            relief="flat",
            highlightthickness=1,
            highlightbackground=border,
            highlightcolor=accent,
            font=("Microsoft YaHei UI", 8),
            width=18,
        )
        ent_term_src.pack(side="left", fill="x", expand=True, ipady=3)
        tk.Label(glos_row, text="=", bg=surface, fg=muted, font=("Microsoft YaHei UI", 9, "bold")).pack(side="left", padx=5)
        ent_term_dst = tk.Entry(
            glos_row,
            textvariable=term_dst_var,
            bg=bg,
            fg=fg,
            insertbackground=fg,
            relief="flat",
            highlightthickness=1,
            highlightbackground=border,
            highlightcolor=accent,
            font=("Microsoft YaHei UI", 8),
            width=18,
        )
        ent_term_dst.pack(side="left", fill="x", expand=True, ipady=3)
        btn_add_term = tk.Button(
            glos_row,
            text="存术语",
            bg=accent_soft,
            fg=accent,
            activebackground=accent,
            activeforeground="#052118",
            relief="flat",
            padx=10,
            pady=3,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8, "bold"),
        )
        btn_add_term.pack(side="right", padx=(6, 0))

        lbl_status = tk.Label(
            glos_bar,
            text=f"游戏中随时按 {self.hotkey_label} 呼出或收起",
            bg=surface,
            fg=muted,
            anchor="w",
            font=("Microsoft YaHei UI", 8),
        )
        lbl_status.pack(fill="x", pady=(6, 0))

        # Bottom Quick-Edit Card (with toggleable Full Scrollable Original Text panel)
        editor = tk.Frame(
            root,
            bg=surface,
            padx=12,
            pady=10,
            highlightbackground=border,
            highlightthickness=1,
        )
        editor.pack(side="bottom", fill="x", padx=10, pady=(8, 6))

        orig_section = tk.Frame(editor, bg=surface)
        orig_section.pack(fill="x", pady=(0, 7))

        orig_head = tk.Frame(orig_section, bg=surface)
        orig_head.pack(fill="x")
        tk.Label(orig_head, text="原文（完整对照）", bg=surface, fg="#9be5c8", font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")
        btn_copy_orig = tk.Button(
            orig_head,
            text="复制原文",
            bg=elevated,
            fg=muted,
            activebackground=border,
            activeforeground=fg,
            relief="flat",
            padx=7,
            pady=1,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8),
        )
        btn_copy_orig.pack(side="right")
        btn_exclude_rule = tk.Button(
            orig_head,
            text="加入排除",
            bg=elevated,
            fg=warn,
            activebackground="#3a2f1c",
            activeforeground=warn,
            relief="flat",
            padx=7,
            pady=1,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8),
        )
        btn_exclude_rule.pack(side="right", padx=(0, 6))
        lbl_entry_meta = tk.Label(orig_head, text="", bg=surface, fg=muted, font=("Microsoft YaHei UI", 8))
        lbl_entry_meta.pack(side="right", padx=(0, 8))

        orig_box_wrap = tk.Frame(orig_section, bg=bg, highlightbackground=border, highlightthickness=1)
        orig_box_wrap.pack(fill="x", pady=(3, 0))
        txt_orig = tk.Text(
            orig_box_wrap,
            height=3,
            bg=bg,
            fg=fg,
            insertbackground=fg,
            relief="flat",
            wrap="word",
            font=("Microsoft YaHei UI", 9),
            padx=7,
            pady=5,
        )
        orig_scroll = ttk.Scrollbar(orig_box_wrap, orient="vertical", command=txt_orig.yview)
        txt_orig.configure(yscrollcommand=orig_scroll.set)
        txt_orig.pack(side="left", fill="x", expand=True)
        orig_scroll.pack(side="right", fill="y")

        # Keep txt_orig selectable/copyable (Ctrl+C / Ctrl+A) while strictly read-only
        def _readonly_orig_key(ev):
            ctrl = bool(ev.state & 0x0004)
            if ctrl and ev.keysym.lower() in ("c", "a"):
                return None
            if ev.keysym in ("Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next"):
                return None
            return "break"

        txt_orig.bind("<Key>", _readonly_orig_key)
        txt_orig.bind("<<Paste>>", lambda _e: "break")
        txt_orig.bind("<<Cut>>", lambda _e: "break")
        txt_orig.bind("<Button-2>", lambda _e: "break")

        tr_head = tk.Frame(editor, bg=surface)
        tr_head.pack(fill="x")
        tk.Label(
            tr_head,
            text="译文（修改后按 Ctrl+Enter 立即保存并在游戏内生效）",
            bg=surface,
            fg=muted,
            font=("Microsoft YaHei UI", 8),
        ).pack(side="left")
        lbl_tr_meta_compact = tk.Label(tr_head, text="", bg=surface, fg=muted, font=("Microsoft YaHei UI", 8))
        lbl_tr_meta_compact.pack(side="right")

        tr_box_wrap = tk.Frame(
            editor,
            bg=bg,
            highlightthickness=1,
            highlightbackground=border,
            highlightcolor=accent,
        )
        tr_box_wrap.pack(fill="x", pady=(3, 9))
        txt_tr = tk.Text(
            tr_box_wrap,
            height=3,
            bg=bg,
            fg=fg,
            insertbackground=fg,
            relief="flat",
            wrap="word",
            font=("Microsoft YaHei UI", 9),
            padx=7,
            pady=5,
        )
        tr_scroll = ttk.Scrollbar(tr_box_wrap, orient="vertical", command=txt_tr.yview)
        txt_tr.configure(yscrollcommand=tr_scroll.set)
        txt_tr.pack(side="left", fill="x", expand=True)
        tr_scroll.pack(side="right", fill="y")

        foot = tk.Frame(editor, bg=surface)
        foot.pack(fill="x")

        btn_retrans = tk.Button(
            foot,
            text="重译",
            bg=elevated,
            fg=fg,
            activebackground=border,
            activeforeground=fg,
            relief="flat",
            padx=10,
            pady=5,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8),
        )
        btn_retrans.pack(side="left", padx=(0, 6))

        btn_undo = tk.Button(
            foot,
            text="还原上一版",
            bg=elevated,
            fg=muted,
            activebackground=border,
            activeforeground=fg,
            relief="flat",
            padx=9,
            pady=5,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8),
            state="disabled",
        )
        btn_undo.pack(side="left", padx=(0, 6))

        btn_skip = tk.Button(
            foot,
            text="不翻",
            bg=elevated,
            fg=muted,
            activebackground="#3a2326",
            activeforeground=danger,
            relief="flat",
            padx=9,
            pady=5,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8),
        )
        btn_skip.pack(side="left", padx=(0, 6))

        btn_discard = tk.Button(
            foot,
            text="放弃草稿",
            bg=elevated,
            fg=muted,
            activebackground=border,
            activeforeground=fg,
            relief="flat",
            padx=8,
            pady=4,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8),
        )
        btn_discard.pack(side="left")

        btn_save = tk.Button(
            foot,
            text="保存并生效",
            bg=accent,
            fg="#052118",
            activebackground=accent_hover,
            activeforeground="#052118",
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        btn_save.pack(side="right")

        # ── Entry Table (packed LAST so it cleanly fills remaining middle space) ──
        list_wrap = tk.Frame(root, bg=bg, padx=10)
        list_wrap.pack(side="top", fill="both", expand=True)
        tree = ttk.Treeview(
            list_wrap,
            columns=("orig", "trans"),
            show="headings",
            style="HUD.Treeview",
            selectmode="browse",
        )
        tree.heading("orig", text="原文（● 表示刚出现）")
        tree.heading("trans", text="译文")
        tree.column("orig", width=250, anchor="w")
        tree.column("trans", width=265, anchor="w")
        scroll = ttk.Scrollbar(list_wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        def _set_status(msg: str, color: str = muted) -> None:
            lbl_status.configure(text=msg, fg=color)

        def _style_tabs() -> None:
            cur = ui_state["filter"]
            for k, btn in tab_btns.items():
                if k == cur:
                    btn.configure(bg=accent_soft, fg="#9be5c8", activebackground=accent_soft)
                else:
                    btn.configure(bg=elevated, fg=muted, activebackground=border)

        def _apply_show_original_ui() -> None:
            show = bool(ui_state["show_original"])
            if show:
                btn_show_orig.configure(text="隐藏原文", bg=accent_soft, fg="#9be5c8", activebackground=accent_soft)
                orig_section.pack(before=tr_head, fill="x", pady=(0, 7))
                tree.configure(displaycolumns=("orig", "trans"))
                lbl_tr_meta_compact.configure(text="")
            else:
                btn_show_orig.configure(text="显示原文", bg=elevated, fg=muted, activebackground=border)
                orig_section.pack_forget()
                tree.configure(displaycolumns=("trans",))
                lbl_tr_meta_compact.configure(text=lbl_entry_meta.cget("text"))

        def _style_follow_btn() -> None:
            if ui_state["follow_latest"]:
                btn_follow.configure(bg=accent_soft, fg="#9be5c8", activebackground=accent_soft)
            else:
                btn_follow.configure(bg=elevated, fg=muted, activebackground=border)

        def _active_project():
            pid = self.services.active_project_id
            if pid:
                p = self.services.global_store.get_project(pid)
                if p:
                    return p
            projects = self.services.global_store.list_projects()
            return projects[0] if projects else None

        def _is_user_typing_dirty() -> bool:
            if not ui_state["selected_id"]:
                return False
            return txt_tr.get("1.0", "end-1c") != ui_state["loaded_tr"]

        def _load_entry_into_editor(entry) -> None:
            ui_state["selected_id"] = entry.id
            ui_state["loaded_tr"] = entry.translation or ""
            ui_state["loaded_orig"] = entry.original or ""
            txt_orig.delete("1.0", "end")
            txt_orig.insert("1.0", entry.original or "")
            txt_tr.delete("1.0", "end")
            txt_tr.insert("1.0", entry.translation or "")
            meta_bits = []
            if entry.source == "xuat_live":
                meta_bits.append("实时")
            if entry.locked:
                meta_bits.append("已锁定")
            if entry.quality_note:
                meta_bits.append(entry.quality_note[:24])
            elif entry.review_reason:
                meta_bits.append(entry.review_reason[:24])
            meta_str = " · ".join(meta_bits)
            lbl_entry_meta.configure(text=meta_str)
            if not ui_state["show_original"]:
                lbl_tr_meta_compact.configure(text=meta_str)
            has_prev = bool((entry.prev_translation or "").strip())
            btn_undo.configure(state="normal" if has_prev else "disabled", fg=fg if has_prev else muted)

        def _refresh_list(keep_selection: bool = True) -> None:
            proj = _active_project()
            if ui_state.get("project_id") != (proj.id if proj else None):
                if _is_user_typing_dirty():
                    _set_status("项目已切换，请先保存或点击「放弃草稿」", warn)
                    return
                ui_state.update(selected_id=None, latest_top_id=None, loaded_tr="", loaded_orig="")
                txt_tr.delete("1.0", "end")
                txt_orig.delete("1.0", "end")
                lbl_entry_meta.configure(text="")
                lbl_tr_meta_compact.configure(text="")
                btn_undo.configure(state="disabled", fg=muted)
                with self._recent_lock:
                    self._recent_live_ids.clear()
            if not proj:
                lbl_title.configure(text="尚未打开游戏项目")
                tree.delete(*tree.get_children())
                ui_state["entries"].clear()
                ui_state["project_id"] = None
                return

            ui_state["project_id"] = proj.id
            store = self.services.project_store(proj.id)
            flt = ui_state["filter"]
            entries, total = store.query_entries(
                status=flt,
                search=search_var.get().strip(),
                offset=0,
                limit=100,
            )
            mode_lbl = {"live": "实时", "all": "全部", "attention": "待修"}.get(flt, flt)
            cap_note = f"（显示前 {len(entries)} 条）" if total > len(entries) else ""
            lbl_title.configure(text=f"{proj.name} · {mode_lbl} {total}{cap_note}")

            now = time.monotonic()
            with self._recent_lock:
                recent_snap = dict(self._recent_live_ids)
            is_dirty = _is_user_typing_dirty()
            prev_sel = ui_state["selected_id"] if keep_selection else None
            prev_top_id = ui_state["latest_top_id"]
            ui_state["suppress_select"] = True
            try:
                tree.delete(*tree.get_children())
                ui_state["entries"].clear()
                for e in entries:
                    iid = str(e.id)
                    ui_state["entries"][iid] = e
                    ts = recent_snap.get(int(e.id), 0.0) if e.id is not None else 0.0
                    fresh_dot = "● " if (now - ts) <= 12.0 else ""
                    orig_flat = fresh_dot + e.original.replace("\n", " ↵ ")
                    tr_flat = (e.translation or "（待翻译）").replace("\n", " ↵ ")
                    tree.insert("", "end", iid=iid, values=(orig_flat, tr_flat))

                new_top_id = entries[0].id if entries else None
                ui_state["latest_top_id"] = new_top_id

                # Auto-follow latest live line when nothing is selected or a fresh line arrived while idle
                should_auto_pick_top = (
                    bool(entries)
                    and not is_dirty
                    and (
                        prev_sel is None
                        or str(prev_sel) not in ui_state["entries"]
                        or (ui_state["follow_latest"] and new_top_id is not None and new_top_id != prev_top_id)
                    )
                )
                if should_auto_pick_top:
                    top_iid = str(entries[0].id)
                    tree.selection_set(top_iid)
                    tree.see(top_iid)
                    _load_entry_into_editor(entries[0])
                elif prev_sel and str(prev_sel) in ui_state["entries"]:
                    tree.selection_set(str(prev_sel))
                    if not is_dirty:
                        _load_entry_into_editor(ui_state["entries"][str(prev_sel)])
            finally:
                # Delay clearing suppress_select until queued <<TreeviewSelect>> events settle
                root.after_idle(lambda: ui_state.__setitem__("suppress_select", False))

        def _on_select(_ev=None) -> None:
            if ui_state.get("suppress_select"):
                return
            sel = tree.selection()
            if not sel:
                return
            if sel[0] == str(ui_state.get("selected_id")) and _is_user_typing_dirty():
                return
            entry = ui_state["entries"].get(sel[0])
            if not entry:
                return
            _load_entry_into_editor(entry)

        def _save_current(_ev=None):
            pid = ui_state.get("project_id")
            eid = ui_state.get("selected_id")
            if not pid or not eid:
                _set_status("请先在列表中选择一条文本", warn)
                return "break"
            new_tr = txt_tr.get("1.0", "end-1c").strip()
            try:
                updated = self.services.save_manual_translation(pid, int(eid), new_tr)
                if updated:
                    _load_entry_into_editor(updated)
                    _set_status("已保存并热同步到游戏", accent)
                    _refresh_list(keep_selection=True)
                else:
                    _set_status("未找到该词条", danger)
            except Exception as exc:
                _set_status(f"保存失败：{exc}", danger)
            return "break"

        def _add_quick_term(_ev=None):
            pid = ui_state.get("project_id")
            if not pid:
                _set_status("请先打开一个游戏项目", warn)
                return "break"
            src_t = term_src_var.get().strip()
            dst_t = term_dst_var.get().strip()
            if not src_t or not dst_t:
                _set_status("请同时填写原文专名与固定译名", warn)
                return "break"
            try:
                item, impacted = self.services.add_project_glossary_term(pid, src_t, dst_t)
                if item:
                    term_src_var.set("")
                    term_dst_var.set("")
                    extra = f"（发现 {impacted} 条旧译可在工作台一键同步）" if impacted > 0 else ""
                    _set_status(f"已存术语「{item.term} = {item.translation}」{extra}", accent)
                else:
                    _set_status("存入术语失败", danger)
            except Exception as exc:
                _set_status(f"存入术语失败：{exc}", danger)
            return "break"

        def _retranslate_current() -> None:
            if ui_state["busy"]:
                return
            pid = ui_state.get("project_id")
            eid = ui_state.get("selected_id")
            if not pid or not eid:
                _set_status("请先选择一条文本", warn)
                return
            ui_state["busy"] = True
            btn_retrans.configure(state="disabled", text="重译中…")
            _set_status("正在重新翻译并同步…", muted)

            def _bg():
                try:
                    updated, ok, note = self.services.retranslate_entry_now(pid, int(eid))
                    self._cmd_q.put(("retrans_done", (pid, int(eid), updated, ok, note)))
                except Exception as exc:
                    self._cmd_q.put(("retrans_done", (pid, int(eid), None, False, str(exc))))

            threading.Thread(target=_bg, daemon=True).start()

        def _undo_current() -> None:
            pid = ui_state.get("project_id")
            eid = ui_state.get("selected_id")
            if not pid or not eid:
                return
            try:
                updated = self.services.restore_entry_translation(pid, int(eid))
                if updated:
                    _load_entry_into_editor(updated)
                    _set_status("已还原上一版译文并热同步", accent)
                    _refresh_list(keep_selection=True)
                else:
                    _set_status("暂无可还原的历史译文", warn)
            except Exception as exc:
                _set_status(f"还原失败：{exc}", danger)

        def _skip_current() -> None:
            pid = ui_state.get("project_id")
            eid = ui_state.get("selected_id")
            if not pid or not eid:
                return
            try:
                updated = self.services.skip_entry(pid, int(eid))
                if updated:
                    ui_state["selected_id"] = None
                    ui_state["loaded_tr"] = ""
                    _set_status("已设为不翻译，游戏中保留原文", muted)
                    _refresh_list(keep_selection=False)
            except Exception as exc:
                _set_status(f"操作失败：{exc}", danger)

        def _switch_filter(flt: str) -> None:
            ui_state["filter"] = flt
            _style_tabs()
            _refresh_list(keep_selection=False)

        def _toggle_alpha() -> None:
            ui_state["translucent"] = not ui_state["translucent"]
            alpha = 0.80 if ui_state["translucent"] else 0.96
            try:
                root.attributes("-alpha", alpha)
            except Exception:
                pass
            btn_alpha.configure(text="不透明" if ui_state["translucent"] else "半透明")

        def _toggle_show_original() -> None:
            ui_state["show_original"] = not ui_state["show_original"]
            self._show_original = bool(ui_state["show_original"])
            _apply_show_original_ui()
            try:
                cfg = self.services.settings()
                cfg.overlay_show_original = self._show_original
                self.services.global_store.save_settings(cfg)
            except Exception:
                pass
            _set_status("已开启完整原文对照" if self._show_original else "已切换为仅显示译文", accent if self._show_original else muted)

        def _toggle_follow_latest() -> None:
            ui_state["follow_latest"] = not ui_state["follow_latest"]
            _style_follow_btn()
            _set_status("已开启自动跟随最新实时文本" if ui_state["follow_latest"] else "已暂停自动跟随（保持当前选中词条）", accent if ui_state["follow_latest"] else muted)

        def _copy_original() -> None:
            orig_text = ui_state.get("loaded_orig") or ""
            if not orig_text:
                _set_status("当前没有可复制的原文", warn)
                return
            try:
                root.clipboard_clear()
                root.clipboard_append(orig_text)
                _set_status("已复制完整原文到剪贴板", accent)
            except Exception as exc:
                _set_status(f"复制失败：{exc}", danger)

        def _exclude_current() -> None:
            pid = ui_state.get("project_id")
            if not pid:
                _set_status("请先打开一个游戏项目", warn)
                return
            # If user highlighted text in translation box, add as output pollution exclusion rule;
            # otherwise add highlighted original fragment (or full original) as source exclusion rule.
            sel_tr = ""
            try:
                sel_tr = txt_tr.get("sel.first", "sel.last").strip()
            except Exception:
                sel_tr = ""
            sel_orig = ""
            try:
                sel_orig = txt_orig.get("sel.first", "sel.last").strip()
            except Exception:
                sel_orig = ""

            if sel_tr:
                target = "output"
                pattern = sel_tr
            elif sel_orig:
                target = "source"
                pattern = sel_orig
            else:
                target = "source"
                pattern = (ui_state.get("loaded_orig") or "").strip()

            if not pattern:
                _set_status("请先选择一条文本或框选要排除的片段", warn)
                return
            if "\n" in pattern or "\r" in pattern or pattern.startswith(("#", "//")) or pattern.lower().startswith("re:"):
                esc = re.escape(pattern).replace("\r", r"\r").replace("\n", r"\n")
                pattern = f"re:^{esc}$"
            if len(pattern) > 256:
                _set_status("该片段过长，请在原文框中划选较短关键词再排除", warn)
                return
            try:
                res = self.services.add_exclusion_pattern(pid, pattern, target=target, apply_existing=True)
                kind_lbl = "译文拦截规则" if target == "output" else "原文排除规则"
                cleaned = res.get("output_cleaned", 0) if target == "output" else res.get("source_skipped", 0)
                extra = f"（已清理 {cleaned} 条并热同步）" if cleaned > 0 else ""
                _set_status(f"已加入{kind_lbl}「{pattern[:24]}」{extra}", accent)
                _refresh_list(keep_selection=False)
            except Exception as exc:
                _set_status(f"添加排除失败：{exc}", danger)

        def _discard_draft() -> None:
            ui_state["selected_id"] = None
            ui_state["loaded_tr"] = ""
            ui_state["loaded_orig"] = ""
            txt_tr.delete("1.0", "end")
            txt_orig.delete("1.0", "end")
            lbl_entry_meta.configure(text="")
            lbl_tr_meta_compact.configure(text="")
            btn_undo.configure(state="disabled", fg=muted)
            _set_status("已放弃未保存草稿", muted)
            _refresh_list(keep_selection=False)

        def _hide_win() -> None:
            self._visible = False
            root.withdraw()

        def _show_win() -> None:
            self._visible = True
            _refresh_list(keep_selection=True)
            root.deiconify()
            root.attributes("-topmost", True)
            root.lift()
            try:
                root.focus_force()
            except Exception:
                pass

        for k, b in tab_btns.items():
            b.configure(command=lambda key=k: _switch_filter(key))
        _style_tabs()
        _apply_show_original_ui()
        _style_follow_btn()

        btn_hide.configure(command=_hide_win)
        btn_alpha.configure(command=_toggle_alpha)
        btn_show_orig.configure(command=_toggle_show_original)
        btn_follow.configure(command=_toggle_follow_latest)
        btn_copy_orig.configure(command=_copy_original)
        btn_exclude_rule.configure(command=_exclude_current)
        btn_refresh.configure(command=lambda: _refresh_list(keep_selection=True))
        btn_save.configure(command=_save_current)
        btn_retrans.configure(command=_retranslate_current)
        btn_undo.configure(command=_undo_current)
        btn_skip.configure(command=_skip_current)
        btn_discard.configure(command=_discard_draft)
        btn_add_term.configure(command=_add_quick_term)
        ent_term_dst.bind("<Return>", _add_quick_term)
        tree.bind("<<TreeviewSelect>>", _on_select)
        txt_tr.bind("<Control-Return>", _save_current)
        root.bind("<Escape>", lambda _e: _hide_win())
        root.protocol("WM_DELETE_WINDOW", _hide_win)

        search_job = {"id": None}

        def _on_search_change(*_args) -> None:
            if search_job["id"]:
                root.after_cancel(search_job["id"])
            search_job["id"] = root.after(160, lambda: _refresh_list(keep_selection=True))

        search_var.trace_add("write", _on_search_change)

        last_live_refresh = {"ts": 0.0, "pending": False}

        def _drain_commands() -> None:
            try:
                _process_commands()
            except Exception as exc:
                if not self._stop_evt.is_set():
                    _set_status(f"刷新失败：{exc}", danger)
            finally:
                if not self._stop_evt.is_set():
                    root.after(120 if self._visible else 500, _drain_commands)

        def _process_commands() -> None:
            need_refresh = False
            while True:
                try:
                    cmd, payload = self._cmd_q.get_nowait()
                except queue.Empty:
                    break
                if cmd == "quit":
                    root.destroy()
                    return
                if cmd == "toggle":
                    if self._visible:
                        _hide_win()
                    else:
                        _show_win()
                elif cmd == "show":
                    _show_win()
                elif cmd == "hide":
                    _hide_win()
                elif cmd == "hotkey_label":
                    lbl = str(payload or self.hotkey_label)
                    root.title(f"UL10nForge · 游戏内悬浮改译 ({lbl})")
                    btn_hide.configure(text=f"收起 ({lbl})")
                    _set_status(f"全局热键已生效：{lbl}", accent)
                elif cmd == "set_show_original":
                    ui_state["show_original"] = bool(payload)
                    _apply_show_original_ui()
                elif cmd == "refresh" and self._visible:
                    need_refresh = True
                elif cmd == "retrans_done":
                    ui_state["busy"] = False
                    btn_retrans.configure(state="normal", text="重译")
                    req_pid, req_eid, updated, ok, note = payload
                    if updated is not None:
                        same_target = (
                            ui_state.get("project_id") == req_pid
                            and str(ui_state.get("selected_id")) == str(req_eid)
                        )
                        if same_target and not _is_user_typing_dirty():
                            _load_entry_into_editor(updated)
                        _refresh_list(keep_selection=True)
                        _set_status("重译完成并已热同步到游戏" if ok else f"重译提示：{note}", accent if ok else warn)
                    else:
                        _set_status(f"重译失败：{note}", danger)
            if need_refresh:
                last_live_refresh["pending"] = True
            if self._visible and last_live_refresh["pending"]:
                now = time.monotonic()
                if (now - last_live_refresh["ts"]) >= 0.45:
                    last_live_refresh["ts"] = now
                    last_live_refresh["pending"] = False
                    _refresh_list(keep_selection=True)
            # Slow idle poll when hidden (500ms) so background overlay uses virtually zero CPU during gameplay

        root.after(200, _drain_commands)
        try:
            root.mainloop()
        except Exception:
            pass
