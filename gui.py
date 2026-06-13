"""
gui.py — Tkinter desktop UI for the long-photo splitter.

Area A (left)  : parameter sliders, strict/medium/loose presets, a
                 "recompute current" button, and save settings (filename
                 template, output location, delete-original-on-success).
Area B (right) : the review canvas — shows the image with the detected split
                 lines and lets the user add / move / delete them purely by
                 mouse (drag a line, click empty space to add, click the ×
                 handle to delete). The "Accept & Save" button writes the pieces.

Layering (UI-free logic is testable without Tk):
  detector.py   stitch-boundary detection
  splitter.py   format-aware lossless saving + public geometry helpers
  pipeline.py   presets, image discovery, output resolution, prefetch cache
  model.py      CutModel — the editable cut state (lines, region toggles,
                selection, MCU snapping) with all the bookkeeping
This file is the view: App builds the widgets; ReviewCanvas renders a CutModel
and turns mouse/keyboard input into model calls. Parameter edits apply to the
*next* image; the current image only changes on "Recompute current image".

All user-facing text is localised via i18n.t(); the GUI ships Simplified
Chinese and English and can switch live from the language picker.
"""

from __future__ import annotations

import json
import shutil
import tkinter as tk
import warnings
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Optional

CONFIG_PATH = Path(__file__).resolve().parent / "config.json"

from PIL import Image, ImageTk

import i18n
import pipeline
import splitter
from i18n import t
from model import CutModel, mcu_grid_for
from pipeline import Prefetcher, ReviewItem

GRAB_PX = 7            # click tolerance for grabbing a line
HANDLE = 14           # size of the delete (×) handle
ROW_COLOR = "#ff3b30"
COL_COLOR = "#00b8d4"
SEL_ROW_COLOR = "#ffcc00"   # selected horizontal line
SEL_COL_COLOR = "#00ffff"   # selected vertical line

_KEY_REPEAT_INITIAL = 350   # ms before arrow-key repeat starts
_KEY_REPEAT_INTERVAL = 50   # ms between repeat steps

CB_SIZE = 18   # region-include checkbox side length (display px)
CB_PAD  = 5    # offset from the region's top-left corner (display px)


# ===========================================================================
# Review canvas
# ===========================================================================

class ReviewCanvas(ttk.Frame):
    """View + input controller for one image.

    Owns no edit state: the cut lines, region toggles and selection all live in
    a CutModel. This class only renders that model and turns mouse / keyboard
    input into model calls, then redraws and notifies via on_change.
    """

    def __init__(self, master, on_change=None):
        super().__init__(master)
        self.on_change = on_change
        self.canvas = tk.Canvas(self, bg="#2b2b2b", highlightthickness=0,
                                cursor="tcross")
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.hbar = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.vbar.set, xscrollcommand=self.hbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.hbar.grid(row=1, column=0, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

        self._item: Optional[ReviewItem] = None     # source (pixels + path)
        self.model: Optional[CutModel] = None       # editable cut state
        self._snap_pref = False                     # force-lossless preference
        self._scale = 1.0
        self._photo: Optional[ImageTk.PhotoImage] = None
        self._disp_w = self._disp_h = 0
        self.new_orient = tk.StringVar(value="h")   # orientation of added lines

        # transient pointer/keyboard interaction state (view-only)
        self._drag = None              # ('del'|'move'|'add', (axis, idx) | None)
        self._press_xy = None
        self._moved = False
        self._key_repeat_job = None
        self._key_repeat_dir = None

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Motion>", self._on_hover)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Configure>", self._on_configure)
        for key in ("Up", "Down", "Left", "Right"):
            self.canvas.bind(f"<KeyPress-{key}>", self._on_key_press)
            self.canvas.bind(f"<KeyRelease-{key}>", self._on_key_release)
        self.canvas.bind("<Escape>", lambda _ev: self._deselect())
        self.canvas.bind("<Delete>", lambda _ev: self._delete_selected())

    # -- public API (used by App) ------------------------------------------
    def load(self, item: ReviewItem) -> None:
        self._item = item
        self.model = CutModel(item.width, item.height, item.rows, item.cols,
                              mcu=mcu_grid_for(item.path), snap=self._snap_pref)
        self._stop_key_repeat()
        self._render()

    def clear(self) -> None:
        self._item = None
        self.model = None
        self._photo = None
        self._stop_key_repeat()
        self.canvas.delete("all")

    def set_force_lossless(self, enabled: bool) -> None:
        """Toggle MCU snapping; enabling re-snaps the current lines at once."""
        self._snap_pref = bool(enabled)
        if self.model is not None:
            self.model.set_snap(self._snap_pref)
            self._redraw_lines()
            self._after_edit()

    def has_item(self) -> bool:
        return self.model is not None

    def get_cuts(self):
        return self.model.get_cuts() if self.model else ([], [])

    def get_disabled(self) -> frozenset:
        return self.model.skip_tiles() if self.model else frozenset()

    def region_count(self) -> int:
        return self.model.region_count() if self.model else 0

    def disabled_count(self) -> int:
        return self.model.disabled_count() if self.model else 0

    def all_disabled(self) -> bool:
        return self.model.all_disabled() if self.model else False

    def enabled_pixels(self) -> int:
        return self.model.enabled_pixels() if self.model else 0

    def toggle_all_regions(self) -> None:
        if self.model is None:
            return
        self.model.toggle_all_regions()
        self._redraw_lines()
        self._after_edit()

    # -- rendering ---------------------------------------------------------
    def _target_width(self) -> int:
        vw = self.canvas.winfo_width()
        if vw <= 1:
            vw = 560
        return max(200, min(vw - 4, 720))

    def _render(self) -> None:
        if self._item is None or self._item.image is None:
            return
        ow, oh = self._item.width, self._item.height
        tw = self._target_width()
        self._scale = tw / ow
        self._disp_w = tw
        self._disp_h = max(1, int(round(oh * self._scale)))
        disp = self._item.image.resize((self._disp_w, self._disp_h), Image.BILINEAR)
        self._photo = ImageTk.PhotoImage(disp)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self._photo, anchor="nw", tags="img")
        self.canvas.configure(scrollregion=(0, 0, self._disp_w, self._disp_h))
        self._redraw_lines()

    # Two complementary dash=(D,D) lines (offset 0 and D) tile the line in
    # alternating white / colour so a selected line shows the image through it.
    _SEL_DASH = 5

    def _draw_split_line(self, x0, y0, x1, y1, sel, color, tags) -> None:
        if sel:
            d = self._SEL_DASH
            self.canvas.create_line(x0, y0, x1, y1, fill="white", width=2,
                                    dash=(d, d), dashoffset=0, tags=tags)
            self.canvas.create_line(x0, y0, x1, y1, fill=color, width=2,
                                    dash=(d, d), dashoffset=d, tags=tags)
        else:
            self.canvas.create_line(x0, y0, x1, y1, fill=color, width=2, tags=tags)

    def _redraw_lines(self) -> None:
        self.canvas.delete("line")
        self.canvas.delete("region_cb")
        if self.model is None:
            return
        s = self._scale
        sel = self.model.selected
        for i, r in enumerate(self.model.rows):
            y = r * s
            on = sel == ("h", i)
            color = SEL_ROW_COLOR if on else ROW_COLOR
            self._draw_split_line(0, y, self._disp_w, y, on, color, ("line", f"h{i}"))
            self._draw_handle(2, y, color, ("line", f"hx{i}"))
        for i, c in enumerate(self.model.cols):
            x = c * s
            on = sel == ("v", i)
            color = SEL_COL_COLOR if on else COL_COLOR
            self._draw_split_line(x, 0, x, self._disp_h, on, color, ("line", f"v{i}"))
            self._draw_handle(x, 2, color, ("line", f"vx{i}"))
        self._draw_region_checkboxes()

    def _draw_handle(self, x, y, color, tags) -> None:
        h = HANDLE
        self.canvas.create_rectangle(x, y, x + h, y + h, fill=color,
                                     outline="white", width=1, tags=tags)
        self.canvas.create_text(x + h / 2, y + h / 2, text="×", fill="white",
                                 font=("Segoe UI", 9, "bold"), tags=tags)

    # -- region checkboxes -------------------------------------------------
    def _region_origins(self):
        """Yield (ri, ci, x, y) display positions of every region checkbox."""
        if self.model is None or self.model.region_count() == 0:
            return
        s = self._scale
        row_segs, col_segs = self.model.segments()
        for ri, (top, _) in enumerate(row_segs):
            for ci, (left, _) in enumerate(col_segs):
                yield ri, ci, left * s + HANDLE + CB_PAD, top * s + CB_PAD

    def _draw_region_checkboxes(self) -> None:
        """A save/skip toggle in the top-left of every region (offset past the
        line-delete handle). Tagged "region_cb"; redrawn with the lines."""
        for ri, ci, x, y in self._region_origins():
            enabled = (ri, ci) not in self.model.disabled
            self._draw_one_checkbox(x, y, enabled, ri, ci)

    def _draw_one_checkbox(self, x, y, enabled, ri, ci) -> None:
        sz = CB_SIZE
        tag = ("region_cb", f"rcb_{ri}_{ci}")
        fill = "#22c55e" if enabled else "#ef4444"
        self.canvas.create_rectangle(x, y, x + sz, y + sz, fill=fill,
                                     outline="white", width=1.5, tags=tag)
        m = sz * 0.22
        if enabled:
            self.canvas.create_line(x + m, y + sz * 0.50, x + sz * 0.40, y + sz - m,
                                    x + sz - m, y + m, fill="white", width=2, tags=tag)
        else:
            self.canvas.create_line(x + m, y + m, x + sz - m, y + sz - m,
                                    fill="white", width=2, tags=tag)
            self.canvas.create_line(x + sz - m, y + m, x + m, y + sz - m,
                                    fill="white", width=2, tags=tag)

    def _hit_checkbox(self, x, y):
        for ri, ci, x0, y0 in self._region_origins():
            if x0 <= x <= x0 + CB_SIZE and y0 <= y <= y0 + CB_SIZE:
                return (ri, ci)
        return None

    # -- coordinate helpers ------------------------------------------------
    def _cx(self, ev):
        return self.canvas.canvasx(ev.x)

    def _cy(self, ev):
        return self.canvas.canvasy(ev.y)

    def _in_image(self, x, y) -> bool:
        return 0 <= x <= self._disp_w and 0 <= y <= self._disp_h

    def _hit_handle(self, x, y):
        """Return ('h'|'v', index) if (x,y) is on a delete handle, else None."""
        for i, r in enumerate(self.model.rows):
            hy = r * self._scale
            if 2 <= x <= 2 + HANDLE and hy <= y <= hy + HANDLE:
                return ("h", i)
        for i, c in enumerate(self.model.cols):
            hx = c * self._scale
            if hx <= x <= hx + HANDLE and 2 <= y <= 2 + HANDLE:
                return ("v", i)
        return None

    def _hit_line(self, x, y):
        for i, r in enumerate(self.model.rows):
            if abs(r * self._scale - y) <= GRAB_PX:
                return ("h", i)
        for i, c in enumerate(self.model.cols):
            if abs(c * self._scale - x) <= GRAB_PX:
                return ("v", i)
        return None

    # -- pointer events ----------------------------------------------------
    def _on_press(self, ev):
        if self.model is None:
            return
        self.canvas.focus_set()
        x, y = self._cx(ev), self._cy(ev)
        self._press_xy = (x, y)
        self._moved = False
        # Checkbox toggle wins over handle / add so it can't be misread.
        cb = self._hit_checkbox(x, y)
        if cb is not None:
            self.model.toggle_region(*cb)
            self._draw_region_checkboxes()
            self._after_edit()
            self._drag = None
            return
        handle = self._hit_handle(x, y)
        if handle is not None:
            self._drag = ("del", handle)
            return
        line = self._hit_line(x, y)
        if line is not None:
            self.model.begin_drag(*line)
            self._drag = ("move", line)
            self._redraw_lines()
        else:
            self.model.deselect()
            self._redraw_lines()
            self._drag = ("add", None) if self._in_image(x, y) else None

    def _on_motion(self, ev):
        if self._drag is None:
            return
        x, y = self._cx(ev), self._cy(ev)
        px, py = self._press_xy
        if abs(x - px) > 3 or abs(y - py) > 3:
            self._moved = True
        kind, ref = self._drag
        if kind == "move" and self._moved:
            axis, i = ref
            self.model.drag_to(axis, i, (y if axis == "h" else x) / self._scale)
            self._redraw_lines()

    def _on_release(self, ev):
        if self._drag is None:
            return
        kind, ref = self._drag
        x, y = self._cx(ev), self._cy(ev)
        if kind == "del" and not self._moved:
            self.model.remove(*ref)
            self._redraw_lines()
            self._after_edit()
        elif kind == "add" and not self._moved:
            axis = self.new_orient.get()
            self.model.add(axis, (y if axis == "h" else x) / self._scale)
            self._redraw_lines()
            self._after_edit()
        elif kind == "move":
            self.model.end_drag(*ref)
            self._redraw_lines()
            self._after_edit()
        self._drag = None

    def _after_edit(self):
        if self.on_change:
            self.on_change()

    # -- selection & keyboard nudge ----------------------------------------
    def _deselect(self) -> None:
        if self.model and self.model.selected is not None:
            self.model.deselect()
            self._stop_key_repeat()
            self._redraw_lines()

    def _delete_selected(self) -> None:
        if self.model is None or self.model.selected is None:
            return
        self._stop_key_repeat()
        if self.model.delete_selected():
            self._redraw_lines()
            self._after_edit()

    def _on_key_press(self, ev) -> None:
        if self.model is None or ev.keysym not in ("Up", "Down", "Left", "Right"):
            return
        if self._key_repeat_dir == ev.keysym:
            return
        self._stop_key_repeat()
        self._key_repeat_dir = ev.keysym
        if self.model.nudge(ev.keysym):
            self._redraw_lines()
            self._after_edit()
        self._key_repeat_job = self.canvas.after(_KEY_REPEAT_INITIAL, self._do_key_repeat)

    def _do_key_repeat(self) -> None:
        self._key_repeat_job = None
        if self._key_repeat_dir is None or self.model is None:
            return
        if self.model.nudge(self._key_repeat_dir):
            self._redraw_lines()
            self._after_edit()
        self._key_repeat_job = self.canvas.after(_KEY_REPEAT_INTERVAL, self._do_key_repeat)

    def _on_key_release(self, ev) -> None:
        if ev.keysym in ("Up", "Down", "Left", "Right"):
            self._stop_key_repeat()

    def _stop_key_repeat(self) -> None:
        self._key_repeat_dir = None
        if self._key_repeat_job is not None:
            self.canvas.after_cancel(self._key_repeat_job)
            self._key_repeat_job = None

    # -- hover / scroll / resize -------------------------------------------
    def _on_hover(self, ev):
        if self.model is None:
            self.canvas.configure(cursor="tcross")
            return
        x, y = self._cx(ev), self._cy(ev)
        if self._hit_handle(x, y) is not None:
            self.canvas.configure(cursor="hand2")
        else:
            line = self._hit_line(x, y)
            if line is None:
                self.canvas.configure(cursor="tcross")
            elif line[0] == "h":
                self.canvas.configure(cursor="sb_v_double_arrow")
            else:
                self.canvas.configure(cursor="sb_h_double_arrow")

    def _on_wheel(self, ev):
        self.canvas.yview_scroll(-1 if ev.delta > 0 else 1, "units")

    def _on_configure(self, ev):
        if self._item is not None and abs(self._target_width() - self._disp_w) > 8:
            self._render()


# ===========================================================================
# Main application
# ===========================================================================

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        # Pick the UI language before any widget is built. A saved choice wins;
        # on first run we provisionally use the OS locale and then ask the user
        # once (see _prompt_language_first_run), remembering the answer in config.
        saved_lang = self._read_saved_language()
        self._first_run_lang = saved_lang is None
        i18n.set_language(saved_lang or i18n.system_default())
        self.lang_var = tk.StringVar(value=i18n.get_language())
        self.title(t("app.title"))
        self.geometry("1180x780")
        self.minsize(900, 600)

        # --- session / parameter state ---
        self.params: dict = pipeline.preset_params(pipeline.DEFAULT_PRESET)
        self._knob_vars: dict = {}
        self._knob_labels: dict = {}
        self._suspend_knob_cb = False
        self.prefetcher: Optional[Prefetcher] = None
        self.cursor = 0
        self.current: Optional[ReviewItem] = None
        self.mode = "folder"            # 'folder' or 'file'
        self.folder_root: Optional[Path] = None
        self._saved = 0
        self._skipped = 0
        self._pump_job = None

        # --- save settings state ---
        self.name_template = tk.StringVar(value=splitter.DEFAULT_NAME_TEMPLATE)
        self.out_mode = tk.StringVar(value="subfolder")
        self.custom_dir = tk.StringVar(value="")
        # "nothing" | "delete" | "move"
        self.after_save_action = tk.StringVar(value="nothing")
        # Default OFF: the user marks exactly where to cut (WYSIWYG, no MCU
        # snapping of the line). Saving is still opportunistically lossless —
        # any cut that happens to land on an MCU boundary is cropped with
        # jpegtran; only pieces touching an off-grid cut are re-encoded.
        # Turning this ON snaps lines to the grid for a fully lossless split.
        self.force_lossless = tk.BooleanVar(value=False)
        self.jpegtran_path = tk.StringVar(value="")
        self.preset_label = tk.StringVar(value="medium")

        # Frames rebuilt on a live language switch (see _set_language).
        self.area_a: Optional[ttk.Frame] = None

        self._build_layout()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._load_config()
        # Sync the canvas snap state to the final force_lossless value, whether
        # that came from config.json or the compiled-in default (no config yet).
        self._on_force_lossless()

        # First launch only: let the user confirm the UI language once the main
        # window has rendered. The choice is then persisted and never asked again.
        if self._first_run_lang:
            self.after(80, self._prompt_language_first_run)

    # ------------------------------------------------------------------ UI
    def _build_layout(self):
        self.columnconfigure(0, minsize=360)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        self._build_area_a()
        self._build_area_b()

    def _build_area_a(self):
        self.area_a = outer = ttk.Frame(self, padding=2)
        outer.grid(row=0, column=0, sticky="nsew")
        canvas = tk.Canvas(outer, borderwidth=0, highlightthickness=0, width=340)
        sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        frame = ttk.Frame(canvas, padding=10)
        win_id = canvas.create_window((0, 0), window=frame, anchor="nw")

        def _sync_scroll(_ev=None):
            # Clamp scrollregion height to at least the canvas viewport height so
            # the canvas cannot be left in a scrolled-down state when content fits.
            bb = canvas.bbox("all")
            if not bb:
                return
            cw = canvas.winfo_width()
            ch = canvas.winfo_height()
            canvas.configure(scrollregion=(0, 0, max(bb[2], cw), max(bb[3], ch)))

        frame.bind("<Configure>", _sync_scroll)
        # Keep the inner frame exactly as wide as the canvas so that widgets
        # using fill="x" reach the right edge without overflowing or being cut.
        canvas.bind("<Configure>",
                    lambda e: (canvas.itemconfig(win_id, width=e.width),
                               _sync_scroll()))
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # Language picker — switches the whole UI live.
        lrow = ttk.Frame(frame); lrow.pack(fill="x", pady=(0, 6))
        ttk.Label(lrow, text=t("a.language")).pack(side="left")
        lang_box = ttk.Combobox(lrow, state="readonly", width=10,
                                values=list(i18n.LANGUAGES.values()))
        lang_box.set(i18n.LANGUAGES[i18n.get_language()])
        lang_box.pack(side="left", padx=6)
        lang_box.bind("<<ComboboxSelected>>",
                      lambda _e: self._set_language(self._lang_code(lang_box.get())))
        ttk.Separator(frame).pack(fill="x", pady=(0, 6))

        ttk.Label(frame, text=t("a.presets"), font=("Segoe UI", 11, "bold")).pack(anchor="w")
        prow = ttk.Frame(frame); prow.pack(fill="x", pady=(4, 2))
        for name, label in [("strict", "strict"), ("medium", "medium"),
                            ("loose", "loose")]:
            ttk.Button(prow, text=label, width=9,
                       command=lambda n=name: self._apply_preset(n)).pack(side="left", padx=2)
            if name == "medium":
                ttk.Label(prow, text=t("a.recommended"), foreground="#0a7").pack(side="left", padx=(0, 4))
        ttk.Label(frame, textvariable=self.preset_label,
                  foreground="#0a7").pack(anchor="w", pady=(0, 8))

        ttk.Separator(frame).pack(fill="x", pady=6)
        ttk.Label(frame, text=t("a.fine_tuning"), font=("Segoe UI", 11, "bold")).pack(anchor="w")
        for knob in pipeline.KNOBS:
            self._build_knob(frame, knob)

        ttk.Button(frame, text=t("a.recompute"),
                   command=self._recompute_current).pack(fill="x", pady=(10, 2))
        ttk.Label(frame, text=t("a.recompute_hint"),
                  foreground="#888").pack(anchor="w")

        ttk.Separator(frame).pack(fill="x", pady=8)
        ttk.Label(frame, text=t("a.save_settings"), font=("Segoe UI", 11, "bold")).pack(anchor="w")

        ttk.Label(frame, text=t("a.name_format")).pack(anchor="w", pady=(4, 0))
        ttk.Entry(frame, textvariable=self.name_template).pack(fill="x")
        self.name_template.trace_add("write", lambda *_: self._update_name_preview())
        self.name_preview = ttk.Label(frame, foreground="#888")
        self.name_preview.pack(anchor="w")
        ttk.Label(frame, text=t("a.name_tokens"),
                  foreground="#aaa").pack(anchor="w")

        ttk.Label(frame, text=t("a.output_location")).pack(anchor="w", pady=(8, 0))
        ttk.Radiobutton(frame, text=t("a.out_subfolder"),
                        variable=self.out_mode, value="subfolder").pack(anchor="w")
        ttk.Radiobutton(frame, text=t("a.out_same"),
                        variable=self.out_mode, value="same").pack(anchor="w")
        crow = ttk.Frame(frame); crow.pack(fill="x")
        ttk.Radiobutton(crow, text=t("a.out_custom"), variable=self.out_mode,
                        value="custom").pack(side="left")
        ttk.Button(crow, text=t("a.choose"), width=7,
                   command=self._choose_custom_dir).pack(side="left")
        ttk.Label(frame, textvariable=self.custom_dir,
                  foreground="#888", wraplength=320).pack(anchor="w")

        ttk.Label(frame, text=t("a.after_save"),
                  wraplength=320, justify="left").pack(anchor="w", pady=(8, 0))
        ttk.Radiobutton(frame, text=t("a.after_nothing"),
                        variable=self.after_save_action, value="nothing").pack(anchor="w")
        ttk.Radiobutton(frame, text=t("a.after_delete"),
                        variable=self.after_save_action, value="delete").pack(anchor="w")
        ttk.Radiobutton(frame, text=t("a.after_move", folder=pipeline.PROCESSED_FOLDER),
                        variable=self.after_save_action, value="move").pack(anchor="w")
        ttk.Label(frame, text=t("a.after_move_hint", folder=pipeline.PROCESSED_FOLDER),
                  foreground="#aaa", wraplength=320).pack(anchor="w")

        ttk.Checkbutton(frame, text=t("a.force_lossless"),
                        variable=self.force_lossless,
                        command=self._on_force_lossless).pack(anchor="w", pady=(2, 0))
        ttk.Label(frame, text=t("a.force_lossless_hint"),
                  foreground="#aaa", wraplength=320).pack(anchor="w")

        ttk.Separator(frame).pack(fill="x", pady=8)
        jt_state = t("a.jpegtran_bundled") if splitter.bundled_jpegtran() else t("a.jpegtran_missing")
        ttk.Label(frame, text=t("a.jpegtran_state", state=jt_state),
                  foreground="#666", wraplength=320, justify="left").pack(anchor="w")
        ttk.Label(frame, text=t("a.jpegtran_hint"),
                  foreground="#aaa", wraplength=320, justify="left").pack(anchor="w")
        jrow = ttk.Frame(frame); jrow.pack(fill="x")
        ttk.Entry(jrow, textvariable=self.jpegtran_path).pack(
            side="left", fill="x", expand=True)
        ttk.Button(jrow, text="…", width=3,
                   command=self._choose_jpegtran).pack(side="left")

        self._sync_knobs_from_params()
        self._update_name_preview()

    def _build_knob(self, parent, knob):
        row = ttk.Frame(parent); row.pack(fill="x", pady=2)
        # No fixed width: the label wraps to the panel width so longer strings
        # (e.g. the English knob names) stay fully visible instead of clipping.
        ttk.Label(row, text=t("knob." + knob.key),
                  wraplength=320, justify="left").pack(anchor="w", fill="x")
        var = tk.DoubleVar(value=float(self.params[knob.key]))
        self._knob_vars[knob.key] = var
        sub = ttk.Frame(row); sub.pack(fill="x")
        ttk.Scale(sub, from_=knob.lo, to=knob.hi, variable=var,
                  command=lambda *_: self._on_knob_change()).pack(
            side="left", fill="x", expand=True)
        val = ttk.Label(sub, width=6); val.pack(side="left")
        self._knob_labels[knob.key] = val

    def _build_area_b(self):
        self.area_b = ttk.Frame(self)
        self.area_b.grid(row=0, column=1, sticky="nsew")
        self.area_b.rowconfigure(1, weight=1)
        self.area_b.columnconfigure(0, weight=1)

        self.topbar = ttk.Frame(self.area_b, padding=6)
        self.lbl_file = ttk.Label(self.topbar, text="", font=("Segoe UI", 10, "bold"))
        self.lbl_file.pack(side="left")
        self.lbl_stat = ttk.Label(self.topbar, text="", foreground="#888")
        self.lbl_stat.pack(side="left", padx=12)
        ttk.Button(self.topbar, text=t("b.open_file"),
                   command=self._open_file).pack(side="right", padx=2)
        ttk.Button(self.topbar, text=t("b.open_folder"),
                   command=self._open_folder).pack(side="right", padx=2)
        orow = ttk.Frame(self.topbar); orow.pack(side="right", padx=14)
        ttk.Label(orow, text=t("b.add_line")).pack(side="left")

        self.review = ReviewCanvas(self.area_b, on_change=self._on_review_change)
        ttk.Radiobutton(orow, text=t("b.orient_h"), value="h",
                        variable=self.review.new_orient).pack(side="left")
        ttk.Radiobutton(orow, text=t("b.orient_v"), value="v",
                        variable=self.review.new_orient).pack(side="left")

        self.bottombar = ttk.Frame(self.area_b, padding=6)
        self._btn_accept = ttk.Button(self.bottombar, text=t("b.accept_save"),
                                      command=self._accept_save)
        self._btn_accept.pack(side="right", padx=4)
        self._btn_skip = ttk.Button(self.bottombar, text=t("b.skip"),
                                    command=self._skip)
        self._btn_skip.pack(side="right")
        self._toggle_regions_btn = ttk.Button(
            self.bottombar, text=t("b.deselect_all"),
            command=self._toggle_all_regions)
        self._toggle_regions_btn.pack(side="right", padx=(0, 6))
        ttk.Label(self.bottombar, foreground="#888",
                  text=t("b.edit_hint")).pack(side="left")

        self.empty = ttk.Frame(self.area_b)
        # Use expanding spacer rows/cols so `inner` is always truly centered
        # regardless of when the frame is gridded or re-gridded.
        self.empty.rowconfigure(0, weight=1)
        self.empty.rowconfigure(2, weight=1)
        self.empty.columnconfigure(0, weight=1)
        self.empty.columnconfigure(2, weight=1)
        inner = ttk.Frame(self.empty)
        inner.grid(row=1, column=1)
        ttk.Label(inner, text=t("b.empty_title"),
                  font=("Segoe UI", 14)).pack(pady=10)
        ttk.Button(inner, text=t("b.open_folder"), width=20,
                   command=self._open_folder).pack(pady=4)
        ttk.Button(inner, text=t("b.open_file"), width=20,
                   command=self._open_file).pack(pady=4)
        ttk.Label(inner, text=t("b.empty_hint"),
                  foreground="#888", justify="center").pack(pady=10)

        self._show_empty()

    # --------------------------------------------------------- state swap
    def _show_empty(self):
        self.topbar.grid_forget()
        self.review.grid_forget()
        self.bottombar.grid_forget()
        self.empty.grid(row=0, column=0, rowspan=3, sticky="nsew")

    def _show_active(self):
        self.empty.grid_forget()
        self.topbar.grid(row=0, column=0, sticky="ew")
        self.review.grid(row=1, column=0, sticky="nsew")
        self.bottombar.grid(row=2, column=0, sticky="ew")

    # --------------------------------------------------------- parameters
    def _sync_knobs_from_params(self):
        self._suspend_knob_cb = True
        for knob in pipeline.KNOBS:
            self._knob_vars[knob.key].set(float(self.params[knob.key]))
            self._fmt_knob(knob)
        self._suspend_knob_cb = False

    def _fmt_knob(self, knob):
        v = self.params[knob.key]
        text = f"{int(round(v))}" if knob.is_int else f"{v:.2f}"
        self._knob_labels[knob.key].configure(text=text)

    def _on_knob_change(self):
        if self._suspend_knob_cb:
            return
        for knob in pipeline.KNOBS:
            v = self._knob_vars[knob.key].get()
            self.params[knob.key] = int(round(v)) if knob.is_int else round(v, 4)
            self._fmt_knob(knob)
        self.preset_label.set(pipeline.match_preset(self.params) or t("preset.custom"))
        if self.prefetcher is not None:
            self.prefetcher.set_params(dict(self.params))   # future images only

    def _apply_preset(self, name):
        self.params = pipeline.preset_params(name)
        self._sync_knobs_from_params()
        self.preset_label.set(name)
        if self.prefetcher is not None:
            self.prefetcher.set_params(dict(self.params))

    def _recompute_current(self):
        if self.current is None or self.current.image is None:
            return
        import detector
        self.configure(cursor="watch"); self.update_idletasks()
        try:
            cuts = detector.detect_cuts(self.current.image, self.params)
        finally:
            self.configure(cursor="")
        self.current.rows = list(cuts["rows"])
        self.current.cols = list(cuts["cols"])
        self.review.load(self.current)

    def _on_force_lossless(self):
        self.review.set_force_lossless(self.force_lossless.get())

    # ------------------------------------------------------------- saving
    def _update_name_preview(self):
        name = splitter.format_tile_name(
            self.name_template.get(), t("a.name_example_stem"), 1, "01")
        self.name_preview.configure(text=t("a.name_example", name=name))

    def _choose_custom_dir(self):
        d = filedialog.askdirectory(title=t("dlg.choose_output"))
        if d:
            self.custom_dir.set(d)
            self.out_mode.set("custom")

    def _choose_jpegtran(self):
        f = filedialog.askopenfilename(title=t("dlg.choose_jpegtran"))
        if f:
            self.jpegtran_path.set(f)

    # -------------------------------------------------------------- open
    def _open_folder(self):
        d = filedialog.askdirectory(title=t("dlg.choose_folder"))
        if not d:
            return
        paths = pipeline.iter_images(Path(d))
        if not paths:
            messagebox.showinfo(t("msg.no_images_title"), t("msg.no_images_body"))
            return
        self.mode = "folder"
        self.folder_root = Path(d)
        self._start_session(paths, keep_non_long=False)

    def _open_file(self):
        sel = filedialog.askopenfilenames(
            title=t("dlg.choose_images"),
            filetypes=[(t("dlg.filter_images"), "*.jpg *.jpeg *.png *.webp"),
                       (t("dlg.filter_all"), "*.*")])
        # askopenfilenames returns a tuple, but on some Tk builds a string —
        # splitlist normalises both. Keep the picking order, drop duplicates.
        paths, seen = [], set()
        for f in self.tk.splitlist(sel):
            for p in pipeline.iter_images(Path(f)):
                if p not in seen:
                    seen.add(p)
                    paths.append(p)
        if not paths:
            if sel:   # user picked something, but nothing was a supported image
                messagebox.showinfo(t("msg.unsupported_title"), t("msg.unsupported_body"))
            return
        self.mode = "file"
        self.folder_root = None
        self._start_session(paths, keep_non_long=True)

    def _start_session(self, paths, keep_non_long):
        if self.prefetcher is not None:
            self.prefetcher.stop()
        self._saved = 0
        self._skipped = 0
        self.cursor = 0
        self.current = None
        self.prefetcher = Prefetcher(paths, dict(self.params),
                                     keep_non_long=keep_non_long)
        self.prefetcher.start()
        self.prefetcher.request(self.cursor)
        self._show_active()
        self.lbl_file.configure(text="")
        self.lbl_stat.configure(text=t("b.searching"))
        self._schedule_pump()

    # -------------------------------------------------------------- pump
    def _schedule_pump(self):
        if self._pump_job is not None:
            self.after_cancel(self._pump_job)
        self._pump_job = self.after(40, self._pump)

    def _queue_hint(self) -> str:
        """One-line queue progress string, built from a non-blocking snapshot.

        All reads happen inside a single lock acquisition (nanoseconds); safe
        to call on every 40 ms pump tick with no perceptible overhead.
        """
        if self.prefetcher is None:
            return ""
        s = self.prefetcher.queue_stats(self.cursor)
        remaining = s["remaining"]
        found     = s["found_long"]
        if s["scan_done"]:
            # Exact count known: show a stable "N left" figure.
            return t("b.left_exact", n=remaining)
        # Scan still running: prefix with ≥ so the user knows it may grow.
        pct = int(s["scanned"] / s["total_files"] * 100) if s["total_files"] else 0
        return t("b.left_approx", n=remaining, pct=pct, found=found)

    def _pump(self):
        self._pump_job = None
        if self.prefetcher is None:
            return
        status, item = self.prefetcher.poll(self.cursor)
        if status == "ready":
            if item is not self.current:
                self._show_item(item)
        elif status == "pending":
            hint = self._queue_hint()
            self.lbl_stat.configure(text=t(
                "b.status_searching", label=t("b.searching_next"), hint=hint,
                counters=t("b.counters", saved=self._saved, skipped=self._skipped)))
            self._schedule_pump()
        elif status == "end":
            self._finish_session()

    def _show_item(self, item):
        self.current = item
        self.review.load(item)
        self._set_action_buttons("normal")
        self._refresh_toggle_btn()
        self.lbl_file.configure(text=item.path.name)
        kind = t("b.kind_long") if item.is_long else t("b.kind_not_long")
        hint = self._queue_hint()
        self.lbl_stat.configure(text=t(
            "b.status_item", kind=kind, w=item.width, h=item.height, hint=hint,
            counters=t("b.counters", saved=self._saved, skipped=self._skipped)))

    def _advance(self):
        self.cursor += 1
        self.current = None
        self.prefetcher.request(self.cursor)
        # Immediately clear the canvas and disable action buttons so the user
        # knows the current image has been handled and the next one is loading.
        self.review.clear()
        self.review.canvas.create_text(
            self.review.canvas.winfo_width() // 2,
            self.review.canvas.winfo_height() // 2,
            text=t("b.loading_next"), fill="#888",
            font=("Segoe UI", 14), tags="loading")
        self._set_action_buttons("disabled")
        self.lbl_stat.configure(text=t("b.searching_next"))
        self._schedule_pump()

    def _set_action_buttons(self, state: str) -> None:
        self._btn_accept.configure(state=state)
        self._btn_skip.configure(state=state)
        self._toggle_regions_btn.configure(state=state)

    # --------------------------------------------------------- region toggle
    def _on_review_change(self) -> None:
        """Called by ReviewCanvas whenever lines or region states change."""
        self._refresh_toggle_btn()

    def _refresh_toggle_btn(self) -> None:
        """Update the toggle-all button label to reflect current region state."""
        if not hasattr(self, "_toggle_regions_btn"):
            return
        total = self.review.region_count()
        if not self.review.has_item() or total == 0:
            self._toggle_regions_btn.configure(state="disabled", text=t("b.deselect_all"))
            return
        self._toggle_regions_btn.configure(state="normal")
        self._toggle_regions_btn.configure(
            text=t("b.select_all") if self.review.all_disabled() else t("b.deselect_all"))

    def _toggle_all_regions(self) -> None:
        self.review.toggle_all_regions()
        self._refresh_toggle_btn()

    def _skip(self):
        if self.current is None:
            return
        self._skipped += 1
        self._advance()

    def _accept_save(self):
        if self.current is None:
            return
        rows, cols = self.review.get_cuts()
        if not rows and not cols:
            if not messagebox.askyesno(
                    t("msg.no_lines_title"), t("msg.no_lines_body")):
                return
            self._skip()
            return

        # The canvas/model owns region geometry and the per-region skip set.
        skip_tiles = self.review.get_disabled()
        src = self.current.path

        # When every region is disabled the user wants no output files — skip
        # the split entirely and jump straight to the after-save action.
        if self.review.all_disabled():
            action = self.after_save_action.get()
            if action in ("delete", "move"):
                self._do_after_save_action(src, action)
            self._saved += 1
            self._advance()
            return

        out_dir = pipeline.resolve_output_dir(
            src, self.out_mode.get(),
            Path(self.custom_dir.get()) if self.custom_dir.get() else None,
            self.folder_root)
        jt = self.jpegtran_path.get().strip() or None
        # When force-lossless is OFF, cut at the exact pixel the user sees
        # (Pillow re-encode).  When ON, jpegtran snaps to the MCU grid for a
        # truly lossless crop (the canvas already showed the snapped position).
        pixel_exact = not self.force_lossless.get()
        try:
            with warnings.catch_warnings(record=True):
                warnings.simplefilter("always")
                written = splitter.split_image(
                    src, out_dir, row_cuts=rows, col_cuts=cols,
                    name_template=self.name_template.get(), jpegtran_path=jt,
                    pixel_exact=pixel_exact, skip_tiles=skip_tiles)
        except Exception as exc:
            messagebox.showerror(t("msg.save_failed_title"),
                                 t("msg.save_failed_body", name=src.name, exc=exc))
            return

        action = self.after_save_action.get()
        if action in ("delete", "move"):
            # When tiles were intentionally skipped the saved area is smaller
            # than the original; ask the model for the expected enabled-pixel
            # count so the sanity check doesn't flag a partial save as an error.
            expected_px = self.review.enabled_pixels() if skip_tiles else None
            ok = pipeline.pieces_cover_original(
                written, (self.current.width, self.current.height),
                expected_pixels=expected_px)
            if not ok:
                messagebox.showwarning(t("msg.kept_title"), t("msg.kept_body"))
            elif src not in written:
                self._do_after_save_action(src, action)
        self._saved += 1
        self._advance()

    def _do_after_save_action(self, src: Path, action: str) -> None:
        """Execute delete or move on *src* after a successful save (or full skip)."""
        if action == "delete":
            try:
                src.unlink()
            except OSError as exc:
                messagebox.showwarning(t("msg.delete_failed_title"),
                                       t("msg.delete_failed_body", exc=exc))
        else:  # move
            proc_dir = src.parent / pipeline.PROCESSED_FOLDER
            try:
                proc_dir.mkdir(exist_ok=True)
                dest = proc_dir / src.name
                if dest.exists():
                    n = 1
                    while dest.exists():
                        dest = proc_dir / f"{src.stem}_{n}{src.suffix}"
                        n += 1
                shutil.move(str(src), dest)
            except OSError as exc:
                messagebox.showwarning(t("msg.move_failed_title"),
                                       t("msg.move_failed_body", exc=exc))

    def _finish_session(self):
        if self.prefetcher is not None:
            self.prefetcher.stop()
            self.prefetcher = None
        self.current = None
        self.review.clear()
        self._show_empty()
        messagebox.showinfo(
            t("msg.done_title"),
            t("msg.done_body", saved=self._saved, skipped=self._skipped))

    # --------------------------------------------------------- language
    @staticmethod
    def _lang_code(label: str) -> str:
        """Map a picker label (e.g. 'English') back to its language code."""
        for code, name in i18n.LANGUAGES.items():
            if name == label:
                return code
        return i18n.get_language()

    def _prompt_language_first_run(self) -> None:
        """First-launch modal: confirm the UI language, defaulting to the OS
        locale. The pick is saved immediately so this never shows again."""
        win = tk.Toplevel(self)
        win.title("选择语言 / Select Language")
        win.transient(self)
        win.resizable(False, False)
        frm = ttk.Frame(win, padding=20)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="请选择界面语言\nPlease choose the interface language",
                  justify="center").pack(pady=(0, 12))
        sel = tk.StringVar(value=i18n.LANGUAGES[i18n.system_default()])
        box = ttk.Combobox(frm, state="readonly", width=14,
                           values=list(i18n.LANGUAGES.values()), textvariable=sel)
        box.pack()

        def _confirm():
            self._set_language(self._lang_code(sel.get()))
            self._save_config()   # remember the choice right away
            win.destroy()

        ttk.Button(frm, text="确定 / OK", command=_confirm).pack(pady=(14, 0))
        win.protocol("WM_DELETE_WINDOW", _confirm)  # closing accepts the default

        win.update_idletasks()
        px, py = self.winfo_rootx(), self.winfo_rooty()
        pw, ph = self.winfo_width(), self.winfo_height()
        ww, wh = win.winfo_width(), win.winfo_height()
        win.geometry(f"+{px + (pw - ww) // 2}+{py + (ph - wh) // 2}")
        win.grab_set()
        box.focus_set()
        self.wait_window(win)

    def _read_saved_language(self):
        """Peek at config.json for a saved language, before any widget exists."""
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return None
        lang = cfg.get("language")
        return lang if isinstance(lang, str) and lang in i18n.LANGUAGES else None

    def _set_language(self, lang: str) -> None:
        """Switch the UI language live by rebuilding both panels."""
        lang = i18n.normalize(lang)
        if lang == i18n.get_language():
            return
        i18n.set_language(lang)
        self.lang_var.set(lang)
        self.title(t("app.title"))

        # Preserve any in-progress cut-line edits across the rebuild by writing
        # them back onto the current item before its review canvas is destroyed.
        if self.current is not None and self.review.model is not None:
            rows, cols = self.review.get_cuts()
            self.current.rows = list(rows)
            self.current.cols = list(cols)

        had_session = self.prefetcher is not None
        item = self.current

        # Tear down and rebuild both areas with the new language.
        if self.area_a is not None:
            self.area_a.destroy()
        self.area_b.destroy()
        self._knob_vars.clear()
        self._knob_labels.clear()
        self._build_area_a()
        self._build_area_b()
        self._sync_knobs_from_params()
        self.preset_label.set(pipeline.match_preset(self.params) or t("preset.custom"))
        self._on_force_lossless()

        # Restore the review view: re-show the current image, or the search
        # status if a session is running but no image is on screen yet.
        if had_session:
            self._show_active()
            if item is not None:
                self._show_item(item)
            else:
                self.lbl_stat.configure(text=t("b.searching"))
                self._schedule_pump()

    # --------------------------------------------------------- config I/O
    def _load_config(self) -> None:
        """Read config.json and restore the previous session's settings.

        Any missing or invalid key is silently ignored so first-run and
        corrupted files both fall through to the compiled-in defaults.
        """
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return

        str_vars = {
            "name_template": self.name_template,
            "out_mode":       self.out_mode,
            "custom_dir":     self.custom_dir,
            "after_save_action": self.after_save_action,
            "jpegtran_path":  self.jpegtran_path,
        }
        for key, var in str_vars.items():
            if key in cfg and isinstance(cfg[key], str):
                var.set(cfg[key])

        if "force_lossless" in cfg:
            self.force_lossless.set(bool(cfg["force_lossless"]))
            self._on_force_lossless()   # propagate to canvas snap state

        if "params" in cfg and isinstance(cfg["params"], dict):
            valid = {k: v for k, v in cfg["params"].items()
                     if k in self.params}
            if valid:
                self.params.update(valid)
                self._sync_knobs_from_params()
                self.preset_label.set(
                    pipeline.match_preset(self.params) or t("preset.custom"))

        if "geometry" in cfg and isinstance(cfg["geometry"], str):
            try:
                self.geometry(cfg["geometry"])
            except Exception:
                pass

    def _save_config(self) -> None:
        """Persist current settings to config.json next to this script."""
        cfg = {
            "language":          i18n.get_language(),
            "name_template":     self.name_template.get(),
            "out_mode":          self.out_mode.get(),
            "custom_dir":        self.custom_dir.get(),
            "after_save_action": self.after_save_action.get(),
            "force_lossless":    self.force_lossless.get(),
            "jpegtran_path":     self.jpegtran_path.get(),
            "params":            dict(self.params),
            "geometry":          self.geometry(),
        }
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except OSError:
            pass  # non-fatal: silently skip if the file can't be written

    def _on_close(self):
        if self.prefetcher is not None:
            self.prefetcher.stop()
        self._save_config()
        self.destroy()


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
