"""
model.py — CutModel: the editable cut state for one image, with no UI.

CutModel owns everything the user edits while reviewing an image:
  rows / cols   horizontal / vertical cut positions (original pixels, sorted)
  disabled      set of (row_idx, col_idx) regions to skip when saving
  selected      the line under keyboard focus, as ('h'|'v', index) or None
plus the geometry it needs to reason about those: image size, the JPEG MCU
grid, and whether force-lossless snapping is on.

Every edit is an intent-level method (add / remove / move-drag / nudge /
toggle …). Each one performs the full, fragile bookkeeping exactly once:
snap to the grid, keep the lists sorted, remap the disabled set across the
new layout, and fix up the selection index. Nothing outside this class needs
to know that ritual, which is what keeps the view (ReviewCanvas) thin.

Pure Python — depends only on splitter's public geometry helpers, so it is
fully unit-testable without Tk or Pillow.
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Set, Tuple

import splitter

MIN_GAP_FRAC = 0.01    # reject a new line dropped within 1% of an existing one

Axis = str             # 'h' (horizontal line / row) or 'v' (vertical / col)
Selection = Optional[Tuple[Axis, int]]
_Snapshot = Tuple[List[int], List[int], Set[Tuple[int, int]]]


class CutModel:
    def __init__(self, width: int, height: int,
                 rows: Sequence[int] = (), cols: Sequence[int] = (),
                 mcu: Tuple[int, int] = (1, 1), snap: bool = False):
        self.width = int(width)
        self.height = int(height)
        self.mcu = (int(mcu[0]), int(mcu[1]))   # (mcu_w, mcu_h); 1 == no grid
        self.snap = bool(snap)
        self.rows: List[int] = sorted(int(r) for r in rows)
        self.cols: List[int] = sorted(int(c) for c in cols)
        self.disabled: Set[Tuple[int, int]] = set()
        self.selected: Selection = None
        self._drag_snapshot: Optional[_Snapshot] = None
        if self.snap:
            self._resnap_all()

    # ------------------------------------------------------------ queries
    def get_cuts(self) -> Tuple[List[int], List[int]]:
        return sorted(self.rows), sorted(self.cols)

    def segments(self) -> Tuple[list, list]:
        return (splitter.segments(self.rows, self.height),
                splitter.segments(self.cols, self.width))

    def region_count(self) -> int:
        rseg, cseg = self.segments()
        return len(rseg) * len(cseg)

    def disabled_count(self) -> int:
        return len(self.disabled)

    def all_disabled(self) -> bool:
        total = self.region_count()
        return total > 0 and len(self.disabled) >= total

    def skip_tiles(self) -> frozenset:
        return frozenset(self.disabled)

    def enabled_pixels(self) -> int:
        """Total pixel area of the regions that will actually be written."""
        n_cols = len(splitter.segments(self.cols, self.width))
        total = 0
        for flat, (_, (left, top, right, bot)) in enumerate(
                splitter.tile_boxes(self.rows, self.cols,
                                    self.width, self.height)):
            if divmod(flat, n_cols) not in self.disabled:
                total += (right - left) * (bot - top)
        return total

    # --------------------------------------------------------- whole-state
    def set_lines(self, rows: Sequence[int], cols: Sequence[int]) -> None:
        """Replace all lines (on image load / recompute); clears edit state."""
        self.rows = sorted(int(r) for r in rows)
        self.cols = sorted(int(c) for c in cols)
        self.disabled = set()
        self.selected = None
        self._drag_snapshot = None
        if self.snap:
            self._resnap_all()

    def set_snap(self, enabled: bool) -> None:
        self.snap = bool(enabled)
        if self.snap:
            self._resnap_all()

    def deselect(self) -> None:
        self.selected = None

    # --------------------------------------------------------------- edits
    def add(self, axis: Axis, pos: float) -> Selection:
        """Add a line at *pos* (original px). Returns its selection, or None
        if it was rejected for sitting on top of an existing line."""
        p = self.snap_pos(axis, pos)
        arr, dim = self._axis(axis)
        if any(abs(p - e) <= dim * MIN_GAP_FRAC for e in arr):
            return None
        old = self._snapshot()
        arr.append(p)
        arr.sort()
        self._remap_disabled(old)
        self.selected = (axis, arr.index(p))
        return self.selected

    def remove(self, axis: Axis, idx: int) -> None:
        arr, _ = self._axis(axis)
        if not 0 <= idx < len(arr):
            return
        self._fix_selection_for_removal(axis, idx)
        old = self._snapshot()
        arr.pop(idx)
        self._remap_disabled(old)

    def delete_selected(self) -> bool:
        if self.selected is None:
            return False
        self.remove(*self.selected)
        return True

    def begin_drag(self, axis: Axis, idx: int) -> None:
        self._drag_snapshot = self._snapshot()
        self.selected = (axis, idx)

    def drag_to(self, axis: Axis, idx: int, pos: float) -> None:
        """Live drag: set the line position in place, without re-sorting."""
        arr, _ = self._axis(axis)
        if 0 <= idx < len(arr):
            arr[idx] = self.snap_pos(axis, pos)

    def end_drag(self, axis: Axis, idx: int) -> None:
        """Finish a drag: re-sort, re-select the moved line, remap regions."""
        arr, _ = self._axis(axis)
        snap = self._drag_snapshot
        self._drag_snapshot = None
        if not 0 <= idx < len(arr):
            return
        moved = arr[idx]
        self.rows.sort()
        self.cols.sort()
        tgt, _ = self._axis(axis)
        try:
            self.selected = (axis, tgt.index(moved))
        except ValueError:
            self.selected = None
        if snap is not None:
            self._remap_disabled(snap)

    def nudge(self, direction: str) -> bool:
        """Move the selected line one step in an arrow direction."""
        if self.selected is None:
            return False
        axis, i = self.selected
        arr, dim = self._axis(axis)
        if not 0 <= i < len(arr):
            self.selected = None
            return False
        if (axis == "h") != (direction in ("Up", "Down")):
            return False   # arrow doesn't match line orientation
        grid = self._grid(axis)
        step = grid if (self.snap and grid > 1) else 1
        delta = -step if direction in ("Up", "Left") else step
        old_val = arr[i]
        new_val = max(1, min(dim - 1, old_val + delta))
        if self.snap and grid > 1:
            new_val = self._snap1(new_val, grid, dim)
        if new_val == old_val or new_val in (arr[:i] + arr[i + 1:]):
            return False
        old = self._snapshot()
        arr[i] = new_val
        arr.sort()
        try:
            self.selected = (axis, arr.index(new_val))
        except ValueError:
            self.selected = (axis, i)
        self._remap_disabled(old)
        return True

    # ----------------------------------------------------- region toggles
    def toggle_region(self, ri: int, ci: int) -> None:
        key = (ri, ci)
        self.disabled.discard(key) if key in self.disabled else self.disabled.add(key)

    def toggle_all_regions(self) -> None:
        total = self.region_count()
        if total == 0:
            return
        if len(self.disabled) >= total:
            self.disabled.clear()
        else:
            rseg, cseg = self.segments()
            self.disabled = {(ri, ci)
                             for ri in range(len(rseg))
                             for ci in range(len(cseg))}

    # ------------------------------------------------------------ snapping
    def snap_pos(self, axis: Axis, v: float) -> int:
        """Original-pixel cut for *v*: MCU-snapped when force-lossless, else
        clamped to the interior."""
        dim = self.height if axis == "h" else self.width
        grid = self._grid(axis)
        if self.snap and grid > 1:
            return self._snap1(v, grid, dim)
        return int(round(max(1, min(dim - 1, v))))

    @staticmethod
    def _snap1(v: float, grid: int, dim: int) -> int:
        """Nearest multiple of *grid* strictly inside (0, dim)."""
        s = max(1, round(v / grid)) * grid
        if s >= dim:
            s = ((dim - 1) // grid) * grid
        return int(s)

    def _resnap_all(self) -> None:
        gw, gh = self.mcu
        if gh > 1:
            self.rows = sorted({self._snap1(r, gh, self.height) for r in self.rows})
        if gw > 1:
            self.cols = sorted({self._snap1(c, gw, self.width) for c in self.cols})
        if self.selected is not None:
            a, i = self.selected
            n = len(self.rows) if a == "h" else len(self.cols)
            if i >= n:
                self.selected = None

    # ------------------------------------------------------------ internal
    def _axis(self, axis: Axis):
        return (self.rows, self.height) if axis == "h" else (self.cols, self.width)

    def _grid(self, axis: Axis) -> int:
        return self.mcu[1] if axis == "h" else self.mcu[0]

    def _snapshot(self) -> _Snapshot:
        return (list(self.rows), list(self.cols), set(self.disabled))

    def _fix_selection_for_removal(self, axis: Axis, idx: int) -> None:
        if self.selected is None:
            return
        sa, si = self.selected
        if sa != axis:
            return
        if si == idx:
            self.selected = None
        elif si > idx:
            self.selected = (sa, si - 1)

    def _remap_disabled(self, old: _Snapshot) -> None:
        """Carry the disabled set across a layout change: a region stays
        disabled only if a region with the identical pixel bounding box exists
        in the new layout; reshaped / new regions default to enabled."""
        old_rows, old_cols, old_dis = old
        if not old_dis:
            self.disabled = set()
            return
        o_rseg = splitter.segments(old_rows, self.height)
        o_cseg = splitter.segments(old_cols, self.width)
        bounds = {
            (rs, re, cs, ce)
            for ri, (rs, re) in enumerate(o_rseg)
            for ci, (cs, ce) in enumerate(o_cseg)
            if (ri, ci) in old_dis
        }
        if not bounds:
            self.disabled = set()
            return
        n_rseg = splitter.segments(self.rows, self.height)
        n_cseg = splitter.segments(self.cols, self.width)
        self.disabled = {
            (ri, ci)
            for ri, (rs, re) in enumerate(n_rseg)
            for ci, (cs, ce) in enumerate(n_cseg)
            if (rs, re, cs, ce) in bounds
        }


def mcu_grid_for(path, suffix: Optional[str] = None) -> Tuple[int, int]:
    """The lossless cut grid for an image: JPEG -> its MCU size, else (1, 1)."""
    from pathlib import Path
    ext = (suffix or Path(path).suffix).lower()
    if ext in (".jpg", ".jpeg"):
        try:
            return splitter.jpeg_mcu_size(path)
        except Exception:
            return (16, 16)
    return (1, 1)
