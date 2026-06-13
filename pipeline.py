"""
pipeline.py — GUI-agnostic logic for the long-photo splitter app.

Holds everything that can be reasoned about (and unit-tested) without a UI:
parameter presets, the tunable-parameter spec, recursive image discovery,
output-path / filename resolution, and the background Prefetcher that
classifies and caches upcoming images so review has no latency.

Nothing here imports tkinter.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import detector

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def _default_worker_count() -> int:
    """Pick a sensible number of classify threads for this machine.

    Decode (libjpeg/zlib) and the detector's NumPy/SciPy math both release the
    GIL, so extra threads give real parallel throughput when scanning a folder
    full of ordinary photos for the few long ones.  Capped to avoid disk
    thrashing and excess memory from many simultaneously-decoded images.
    """
    return max(2, min(8, (os.cpu_count() or 4)))

# Folder name used to store processed originals.  Excluded from batch scans.
PROCESSED_FOLDER = "_processed_long_images"


# ---------------------------------------------------------------------------
# Parameters: presets + the subset exposed as sliders
# ---------------------------------------------------------------------------

# medium == the detector's tuned defaults (the "optimum" from the grid search).
PRESETS: Dict[str, dict] = {
    "strict": dict(
        cov_t=0.60, sharp_t=0.80, straight_t=0.85,
        cov_t2=0.65, sharp_t2=0.85, straight_t2=0.90,
        bar_med_std=3.5, seg_rel=0.05,
    ),
    "medium": dict(
        cov_t=0.50, sharp_t=0.70, straight_t=0.75,
        cov_t2=0.55, sharp_t2=0.80, straight_t2=0.85,
        bar_med_std=4.5, seg_rel=0.05,
    ),
    "loose": dict(
        cov_t=0.40, sharp_t=0.60, straight_t=0.60,
        cov_t2=0.50, sharp_t2=0.70, straight_t2=0.75,
        bar_med_std=5.0, seg_rel=0.04,
    ),
}
DEFAULT_PRESET = "medium"


@dataclass(frozen=True)
class Knob:
    # The display label lives in i18n (keyed "knob.<key>"); the GUI translates
    # it per the active language, so it is intentionally not stored here.
    key: str
    lo: float
    hi: float
    step: float
    is_int: bool = False


# The curated set of sliders shown in Area A. Each maps onto a detector param.
KNOBS: List[Knob] = [
    Knob("cov_t", 0.20, 0.80, 0.01),
    Knob("sharp_t", 0.40, 0.95, 0.01),
    Knob("straight_t", 0.40, 0.95, 0.01),
    Knob("grad_t", 10.0, 60.0, 1.0, is_int=True),
    Knob("seg_rel", 0.01, 0.20, 0.005),
]


def preset_params(name: str) -> dict:
    """Full detector params for a named preset (merged onto detector defaults)."""
    params = dict(detector.PARAMS)
    params.update(PRESETS.get(name, PRESETS[DEFAULT_PRESET]))
    return params


def merge_params(base: dict, overrides: dict) -> dict:
    out = dict(base)
    out.update(overrides)
    return out


def match_preset(params: dict) -> Optional[str]:
    """Return the preset name whose knob values match *params*, else None."""
    for name in PRESETS:
        ref = preset_params(name)
        if all(abs(float(params[k.key]) - float(ref[k.key])) < 1e-9 for k in KNOBS):
            return name
    return None


# ---------------------------------------------------------------------------
# Image discovery
# ---------------------------------------------------------------------------

def iter_images(target: Path) -> List[Path]:
    """Return image paths. A file -> [file]; a directory -> recursive, sorted.

    PROCESSED_FOLDER subdirectories are skipped so that already-archived
    originals are never re-queued for splitting.
    """
    target = Path(target)
    if target.is_file():
        return [target] if target.suffix.lower() in SUPPORTED_EXTENSIONS else []
    out = [
        p for p in target.rglob("*")
        if p.is_file()
        and p.suffix.lower() in SUPPORTED_EXTENSIONS
        and not any(part == PROCESSED_FOLDER for part in p.parts)
    ]
    return sorted(out, key=lambda p: str(p).lower())


# ---------------------------------------------------------------------------
# Output resolution
# ---------------------------------------------------------------------------

def resolve_output_dir(
    src: Path, mode: str, custom_dir: Optional[Path],
    folder_root: Optional[Path] = None,
) -> Path:
    """Where a source image's pieces are written.

    mode: 'subfolder' -> '<stem>_split' next to the source
          'same'      -> the source's own folder
          'custom'    -> *custom_dir* (mirrors the sub-tree under folder_root
                         so a recursive folder run doesn't collapse names)
    """
    src = Path(src)
    if mode == "same":
        return src.parent
    if mode == "custom" and custom_dir is not None:
        custom_dir = Path(custom_dir)
        if folder_root is not None:
            try:
                rel = src.parent.relative_to(folder_root)
                return custom_dir / rel
            except ValueError:
                pass
        return custom_dir
    return src.parent / f"{src.stem}_split"


def pieces_cover_original(
    written: Sequence[Path],
    orig_size: Tuple[int, int],
    *,
    expected_pixels: Optional[int] = None,
) -> bool:
    """Sanity gate before deleting an original: all pieces exist, are non-empty,
    and their pixel areas sum to *expected_pixels* (defaults to the full original
    area).  Pass a smaller value when some tiles were intentionally skipped so
    the check reflects only the tiles that were actually written.
    """
    from PIL import Image
    if not written:
        return False
    target = expected_pixels if expected_pixels is not None \
        else orig_size[0] * orig_size[1]
    total = 0
    for p in written:
        if not p.exists() or p.stat().st_size == 0:
            return False
        with Image.open(p) as im:
            total += im.size[0] * im.size[1]
    return total == target


# ---------------------------------------------------------------------------
# Review item + background prefetch / classify / cache
# ---------------------------------------------------------------------------

@dataclass
class ReviewItem:
    path: Path
    width: int
    height: int
    rows: List[int]
    cols: List[int]
    image: object = None          # loaded PIL.Image (RGB) for display/saving
    param_version: int = 0
    is_long: bool = True


def default_analyze(path: Path, params: dict) -> ReviewItem:
    """Load an image and run the detector. Used by the real app.

    The image is used in its *stored* orientation (no EXIF transpose) so that
    the coordinates the user sees and edits are exactly the coordinates the
    splitter/jpegtran cut on disk. Stitched long screenshots are normal-
    orientation in practice, so this is both correct and simplest.
    """
    from PIL import Image
    img = Image.open(path).convert("RGB")
    cuts = detector.detect_cuts(img, params)
    return ReviewItem(
        path=Path(path), width=img.size[0], height=img.size[1],
        rows=list(cuts["rows"]), cols=list(cuts["cols"]), image=img,
    )


class Prefetcher:
    """Background pool: several worker threads walk the master file list in
    parallel, classify each image with the current params, and keep a
    look-ahead buffer of qualifying ReviewItems decoded and ready.

    Files are dispatched to workers concurrently but their results are
    committed into the ready queue strictly in master-list order, so the
    review sequence is identical to a single-threaded scan — only faster.

    Thread-safe. The UI polls `poll(cursor)` and never blocks.
    """

    def __init__(
        self,
        paths: Sequence[Path],
        params: dict,
        *,
        keep_non_long: bool,
        analyze: Callable[[Path, dict], ReviewItem] = default_analyze,
        lookahead: int = 3,
        num_workers: Optional[int] = None,
    ):
        self._paths = list(paths)
        self._params = dict(params)
        self._keep_non_long = keep_non_long
        self._analyze = analyze
        self._lookahead = lookahead
        self._num_workers = num_workers or _default_worker_count()
        # Bound on dispatched-but-not-yet-committed files so one slow decode
        # can't let the scan (and the results buffer) run unboundedly ahead.
        self._max_inflight = max(self._num_workers * 4, 8)

        self._ready: List[ReviewItem] = []     # qualifying items, in order
        self._results: Dict[int, Optional[ReviewItem]] = {}  # done, awaiting commit
        self._dispatch_pos = 0                  # next master index to hand a worker
        self._commit_pos = 0                    # next master index to commit, in order
        self._cursor = 0                        # UI's current position in _ready
        self._version = 0
        self._lock = threading.Condition()
        self._running = False
        self._threads: List[threading.Thread] = []
        self._error: Optional[Exception] = None

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        self._running = True
        self._threads = [
            threading.Thread(target=self._worker, daemon=True)
            for _ in range(self._num_workers)
        ]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._lock.notify_all()

    # -- UI-facing ---------------------------------------------------------
    def request(self, cursor: int) -> None:
        """Tell the worker the UI now wants item *cursor* (and look-ahead)."""
        with self._lock:
            self._cursor = cursor
            self._lock.notify_all()

    def poll(self, cursor: int) -> Tuple[str, Optional[ReviewItem]]:
        """Non-blocking. ('ready', item) | ('pending', None) | ('end', None)."""
        with self._lock:
            if cursor < len(self._ready):
                return "ready", self._ready[cursor]
            if self._commit_pos >= len(self._paths):
                return "end", None
            return "pending", None

    def queue_stats(self, cursor: int) -> dict:
        """Non-blocking snapshot of scan / queue progress.

        All work is integer reads under the lock (nanoseconds).  Safe to call
        from the UI thread on every pump tick.

        Returns
        -------
        total_files : total image files handed to this prefetcher
        scanned     : how many have been inspected by the detector so far
        found_long  : how many qualified (long) items are in the ready queue
        remaining   : known items still ahead of *cursor* in the ready queue
        scan_done   : True once every file has been inspected
        """
        with self._lock:
            found = len(self._ready)
            return {
                "total_files": len(self._paths),
                "scanned":     self._commit_pos,
                "found_long":  found,
                "remaining":   max(0, found - cursor - 1),
                "scan_done":   self._commit_pos >= len(self._paths),
            }

    def set_params(self, params: dict) -> None:
        """Apply new params to *future* items: drop everything past the current
        cursor and rescan from just after the current item. Bumps the version.

        The version bump makes any results still in flight under the old params
        get dropped when their worker finishes; clearing the results buffer and
        resetting the pointers re-dispatches those positions cleanly.
        """
        with self._lock:
            self._params = dict(params)
            self._version += 1
            keep = max(0, self._cursor + 1)  # keep already-shown items + current
            del self._ready[keep:]
            restart = (self._ready[-1]._master_index + 1) if self._ready else 0
            self._commit_pos = restart
            self._dispatch_pos = restart
            self._results.clear()
            self._lock.notify_all()

    @property
    def version(self) -> int:
        return self._version

    @property
    def error(self) -> Optional[Exception]:
        return self._error

    # -- worker ------------------------------------------------------------
    def _should_dispatch_locked(self) -> bool:
        """True when a worker should claim another file to classify.

        Keep dispatching while there are unclassified files, the in-flight
        window isn't saturated, and we still need more qualifying items ahead
        of the cursor. Caller must hold the lock.
        """
        if self._dispatch_pos >= len(self._paths):
            return False
        if (self._dispatch_pos - self._commit_pos) >= self._max_inflight:
            return False
        qualifying_ahead = len(self._ready) - (self._cursor + 1)
        return qualifying_ahead < self._lookahead

    def _commit_locked(self) -> None:
        """Move contiguous finished results into the ready queue, in order.

        Caller must hold the lock. Only results for the next expected master
        index (and the run of consecutive ones after it) are committed, so the
        filtered ready list stays in exact master-list order despite workers
        finishing out of order.
        """
        while self._commit_pos in self._results:
            idx = self._commit_pos
            item = self._results.pop(idx)
            self._commit_pos += 1
            if item is None:        # unreadable / skipped file
                continue
            item.param_version = self._version
            item._master_index = idx  # type: ignore[attr-defined]
            item.is_long = bool(item.rows or item.cols)
            if item.is_long or self._keep_non_long:
                self._ready.append(item)

    def _worker(self) -> None:
        while True:
            with self._lock:
                while self._running and not self._should_dispatch_locked():
                    self._lock.wait()
                if not self._running:
                    return
                pos = self._dispatch_pos
                self._dispatch_pos += 1
                params = dict(self._params)
                version = self._version
                path = self._paths[pos]

            # Heavy work (decode + detect) happens outside the lock so workers
            # run in parallel.
            try:
                item = self._analyze(path, params)
            except Exception:  # unreadable file (e.g. HEIC) -> skip it
                item = None

            with self._lock:
                # Params changed under us: this result is stale. The rescan
                # reset re-dispatches this position fresh, so just drop it.
                if version != self._version:
                    self._lock.notify_all()
                    continue
                self._results[pos] = item
                self._commit_locked()
                self._lock.notify_all()
