"""
splitter.py — Format-aware, quality-preserving image splitting.

This module ONLY saves. It takes explicit cut positions (in pixels) and knows
nothing about how they were found — detection lives in detector.py.

Guarantees
----------
* No resize, ever. The produced segments tile the source exactly:
  for a 400x2000 image cut once horizontally, the two pieces are 400xH1 and
  400xH2 with H1 + H2 == 2000 (and likewise width for vertical cuts).
* Format is preserved (a .jpg stays .jpg, .png stays .png, ...).
* Re-encoding is avoided whenever the format allows a byte-exact crop:
    JPEG  -> jpegtran lossless DCT-domain crop (no pixel re-encode)
    PNG / lossless WebP -> Pillow crop (pixels bit-identical; lossless)
  Re-encoding only happens as a flagged fallback:
    JPEG without jpegtran  -> Pillow re-encode keeping original q-tables
    lossy WebP             -> Pillow re-encode

JPEG lossless note
------------------
A JPEG can only be cut losslessly on an MCU boundary (8 or 16 px). Interior
cut points are therefore snapped to the nearest MCU grid line once, so the
pieces still tile exactly; the cut may move by up to 15 px from the requested
row/column. The image's own right/bottom edge (a partial MCU) is preserved —
we never use `-trim`, which would discard those edge pixels and shrink the
output.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import sys
import warnings
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from PIL import Image

# A jpegtran binary ships with the app under vendor/jpegtran so JPEG splits are
# losslessly cropped out of the box, with no user setup. jpegtran.exe finds its
# jpeg8.dll in this same directory (Windows loads dependent DLLs from the exe's
# own folder), so invoking it by absolute path works from any cwd.
def _app_base() -> Path:
    """Directory that holds bundled data — the PyInstaller extraction dir when
    frozen into an .exe, otherwise this source file's folder."""
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if base else Path(__file__).resolve().parent


def bundled_jpegtran() -> Optional[str]:
    """Path to the app-bundled jpegtran, or None if it isn't present."""
    name = "jpegtran.exe" if sys.platform.startswith("win") else "jpegtran"
    cand = _app_base() / "vendor" / "jpegtran" / name
    return str(cand) if cand.exists() else None


# ---------------------------------------------------------------------------
# Geometry helpers (pure, no I/O)
# ---------------------------------------------------------------------------

def _segments(cuts: Sequence[int], total: int) -> List[Tuple[int, int]]:
    """Turn interior cut positions into tiling [start, end) intervals.

    Cuts are sorted, de-duplicated and clamped to (0, total); positions at or
    outside the edges are dropped. The result always tiles [0, total) exactly.
    """
    clean = sorted({int(c) for c in cuts if 0 < int(c) < total})
    bounds = [0, *clean, total]
    return [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]


def _snap_cuts_to_grid(cuts: Sequence[int], total: int, grid: int) -> List[int]:
    """Snap interior cut positions down to the nearest multiple of *grid*.

    Used for lossless JPEG: shared, MCU-aligned boundaries keep the tiling
    exact (no overlap, no gap). Positions that collapse onto 0 or onto each
    other are dropped.
    """
    snapped = sorted({(int(c) // grid) * grid for c in cuts if 0 < int(c) < total})
    return [s for s in snapped if 0 < s < total]


# ---------------------------------------------------------------------------
# JPEG MCU inspection
# ---------------------------------------------------------------------------

def _jpeg_mcu_size(path: Path) -> Tuple[int, int]:
    """Return (mcu_w, mcu_h) in pixels from the SOF luma sampling factors.

    4:2:0 -> (16, 16), 4:2:2 -> (16, 8) / (8, 16), 4:4:4 -> (8, 8).

    On a parse failure we fall back to (16, 16): over-estimating the MCU only
    moves a snapped cut a few more pixels (16 is a multiple of 8, so the cut
    stays MCU-aligned and lossless), whereas *under*-estimating would let
    jpegtran expand a non-aligned crop and overlap neighbouring pieces.
    The whole file is scanned because real photos carry large EXIF/thumbnail
    APP1 segments that push the SOF marker well past the first KB.
    """
    try:
        data = Path(path).read_bytes()
        i = 2  # skip SOI (FF D8)
        n = len(data)
        while i < n - 9:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2  # standalone markers, no length
                continue
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                # SOF0/1/2/... (a real start-of-frame, not DHT/JPG/DAC)
                sampling = data[i + 11]  # component 1 (luma): id,samp,qtab @ i+10
                h_factor = (sampling >> 4) & 0x0F
                v_factor = sampling & 0x0F
                mcu_w = 8 * h_factor if h_factor in (1, 2) else 16
                mcu_h = 8 * v_factor if v_factor in (1, 2) else 16
                return mcu_w, mcu_h
            seg_len = struct.unpack(">H", data[i + 2: i + 4])[0]
            i += 2 + seg_len
    except Exception:
        pass
    return 16, 16


def _webp_is_lossy(path: Path) -> bool:
    """Detect lossy WebP from the RIFF chunk (Pillow's info flag is unreliable).

    VP8L = lossless, 'VP8 ' = lossy. VP8X (extended) is probed one chunk in.
    Unknown -> treated as lossy (safer: avoids a falsely-claimed lossless save).
    """
    try:
        with open(path, "rb") as f:
            head = f.read(64)
        if head[:4] != b"RIFF" or head[8:12] != b"WEBP":
            return True
        fourcc = head[12:16]
        if fourcc == b"VP8L":
            return False
        if fourcc == b"VP8 ":
            return True
        if fourcc == b"VP8X":
            # extended container: the image data chunk follows the 10-byte VP8X
            sub = head[30:34]
            return sub != b"VP8L"
    except Exception:
        pass
    return True


def _find_jpegtran(hint: Optional[str] = None) -> Optional[str]:
    """Return a usable jpegtran path, or None.

    Priority: explicit *hint* -> app-bundled vendor binary -> system PATH.
    """
    if hint:
        return hint if (Path(hint).exists() or shutil.which(hint)) else None
    vendored = bundled_jpegtran()
    if vendored:
        return vendored
    return shutil.which("jpegtran")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

DEFAULT_NAME_TEMPLATE = "{stem}_{index:02d}"


def format_tile_name(template: str, stem: str, index: int, label: str) -> str:
    """Render an output filename stem from *template*.

    Placeholders: {stem} source stem, {index} 1-based running tile number,
    {label} positional label ('01' / 'r1c1'). Falls back to the default
    template if *template* references an unknown field or is malformed.
    """
    fields = {"stem": stem, "index": index, "label": label}
    try:
        return template.format(**fields)
    except (KeyError, IndexError, ValueError):
        return DEFAULT_NAME_TEMPLATE.format(**fields)


def split_image(
    src: Path,
    output_dir: Path,
    *,
    row_cuts: Sequence[int] = (),
    col_cuts: Sequence[int] = (),
    stem_prefix: str = "",
    name_template: str = DEFAULT_NAME_TEMPLATE,
    lossless_only: bool = False,
    jpegtran_path: Optional[str] = None,
    pixel_exact: bool = False,
    skip_tiles: "frozenset[Tuple[int,int]]" = frozenset(),
) -> List[Path]:
    """Split *src* at the given cut positions and write the pieces.

    Parameters
    ----------
    src           : source image path
    output_dir    : directory for the output files (created if needed)
    row_cuts      : horizontal cut rows (split top-to-bottom)
    col_cuts      : vertical cut columns (split left-to-right)
                    Giving both produces a grid of tiles.
    stem_prefix   : source stem used in {stem} (defaults to the source stem)
    name_template : output filename template; see format_tile_name.
                    Default "{stem}_{index:02d}" -> name_01, name_02, ...
    lossless_only : for JPEG, raise instead of falling back to re-encode
    jpegtran_path : explicit jpegtran binary path
    pixel_exact   : when True, skip jpegtran for JPEG and cut at the exact
                    requested pixel using Pillow (slight re-encode loss, but
                    the cut lands precisely where the user placed the line).
                    When False (default), jpegtran snaps cuts to the MCU grid
                    for a truly lossless crop.
    skip_tiles    : set of (row_idx, col_idx) 0-based region indices to
                    exclude from the output entirely.  Remaining tiles are
                    renumbered consecutively.

    Returns the list of written paths, in reading order.
    """
    src = Path(src)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    prefix = stem_prefix or src.stem
    suffix = src.suffix.lower()

    with Image.open(src) as probe:
        width, height = probe.size

    if not row_cuts and not col_cuts:
        return []

    if suffix in (".jpg", ".jpeg"):
        if pixel_exact:
            # WYSIWYG: cut exactly where the user placed each line. Per tile,
            # if all of its boundaries already sit on the MCU grid jpegtran
            # crops it losslessly; otherwise just that tile is re-encoded with
            # Pillow. The cut never moves.
            return _split_jpeg_exact(
                src, width, height, row_cuts, col_cuts, output_dir, prefix,
                name_template=name_template, skip_tiles=skip_tiles,
                jpegtran_path=jpegtran_path,
            )
        return _split_jpeg(
            src, width, height, row_cuts, col_cuts, output_dir, prefix,
            name_template=name_template, skip_tiles=skip_tiles,
            lossless_only=lossless_only, jpegtran_path=jpegtran_path,
        )
    return _split_pillow(
        src, width, height, row_cuts, col_cuts, output_dir, prefix, suffix,
        name_template=name_template, skip_tiles=skip_tiles,
    )


# ---------------------------------------------------------------------------
# Naming + tiling
# ---------------------------------------------------------------------------

def _tile_boxes(
    row_cuts: Sequence[int], col_cuts: Sequence[int], width: int, height: int,
) -> List[Tuple[str, Tuple[int, int, int, int]]]:
    """Yield (label, (left, top, right, bottom)) tiles in reading order."""
    rows = _segments(row_cuts, height)
    cols = _segments(col_cuts, width)
    grid = len(rows) > 1 and len(cols) > 1
    out: List[Tuple[str, Tuple[int, int, int, int]]] = []
    rd, cd = len(str(len(rows))), len(str(len(cols)))
    for ri, (top, bot) in enumerate(rows, 1):
        for ci, (left, right) in enumerate(cols, 1):
            if grid:
                label = f"r{ri:0{rd}d}c{ci:0{cd}d}"
            elif len(cols) > 1:
                label = f"{ci:0{cd}d}"
            else:
                label = f"{ri:0{rd}d}"
            out.append((label, (left, top, right, bot)))
    return out


# ---------------------------------------------------------------------------
# Pillow path (PNG, WebP, JPEG re-encode fallback)
# ---------------------------------------------------------------------------

def _split_pillow(
    src: Path,
    width: int,
    height: int,
    row_cuts: Sequence[int],
    col_cuts: Sequence[int],
    output_dir: Path,
    prefix: str,
    suffix: str,
    *,
    name_template: str = DEFAULT_NAME_TEMPLATE,
    as_jpeg_fallback: bool = False,
    skip_tiles: "frozenset[Tuple[int,int]]" = frozenset(),
) -> List[Path]:
    img = Image.open(src)
    info = img.info

    is_webp_lossy = (
        suffix == ".webp"
        and not getattr(img, "is_animated", False)
        and _webp_is_lossy(src)
    )
    if is_webp_lossy:
        warnings.warn(
            f"{src.name}: lossy WebP cannot be cropped losslessly; "
            "segments are re-encoded (minimal quality loss).",
            UserWarning, stacklevel=2,
        )

    n_cols = len(_segments(col_cuts, width))
    written: List[Path] = []
    out_ext = ".jpg" if as_jpeg_fallback else suffix
    save_index = 0
    for flat_idx, (label, box) in enumerate(
        _tile_boxes(row_cuts, col_cuts, width, height)
    ):
        ri, ci = divmod(flat_idx, n_cols)
        if (ri, ci) in skip_tiles:
            continue
        save_index += 1
        region = img.crop(box)
        name = format_tile_name(name_template, prefix, save_index, label)
        out_path = output_dir / f"{name}{out_ext}"

        save_kwargs: dict = {}
        if out_ext in (".jpg", ".jpeg"):
            # Keep the source quantisation tables + subsampling so the
            # unavoidable re-encode adds as little generational loss as possible.
            save_kwargs = {"quality": "keep", "subsampling": "keep"}
            if "exif" in info:
                save_kwargs["exif"] = info["exif"]
            if "icc_profile" in info:
                save_kwargs["icc_profile"] = info["icc_profile"]
        elif out_ext == ".png":
            save_kwargs = {"compress_level": 6}
        elif out_ext == ".webp":
            save_kwargs = {"quality": 95} if is_webp_lossy else {"lossless": True}
            if "icc_profile" in info:
                save_kwargs["icc_profile"] = info["icc_profile"]

        try:
            region.save(out_path, **save_kwargs)
        except (ValueError, OSError):
            # "keep" only valid for unmodified JPEGs on some Pillow builds;
            # retry with a high fixed quality.
            if out_ext in (".jpg", ".jpeg"):
                save_kwargs.pop("subsampling", None)
                save_kwargs["quality"] = 95
                save_kwargs["subsampling"] = 0
                region.save(out_path, **save_kwargs)
            else:
                raise
        written.append(out_path)

    img.close()
    return written


# ---------------------------------------------------------------------------
# JPEG lossless path (jpegtran)
# ---------------------------------------------------------------------------

def _split_jpeg(
    src: Path,
    width: int,
    height: int,
    row_cuts: Sequence[int],
    col_cuts: Sequence[int],
    output_dir: Path,
    prefix: str,
    *,
    name_template: str = DEFAULT_NAME_TEMPLATE,
    lossless_only: bool,
    jpegtran_path: Optional[str],
    skip_tiles: "frozenset[Tuple[int,int]]" = frozenset(),
) -> List[Path]:
    jpegtran = _find_jpegtran(jpegtran_path)
    if jpegtran is None:
        if lossless_only:
            raise RuntimeError(
                "jpegtran not found and lossless_only is set. "
                "Install libjpeg-turbo or pass jpegtran_path."
            )
        warnings.warn(
            f"{src.name}: jpegtran not found; re-encoding with Pillow "
            "(original q-tables kept — minimal loss, exact size).",
            UserWarning, stacklevel=2,
        )
        return _split_pillow(
            src, width, height, row_cuts, col_cuts, output_dir, prefix,
            ".jpg", name_template=name_template, as_jpeg_fallback=True,
            skip_tiles=skip_tiles,
        )

    mcu_w, mcu_h = _jpeg_mcu_size(src)
    # Snap interior cuts to the MCU grid so every tile boundary is lossless and
    # the tiles still cover the image exactly (shared, aligned boundaries).
    snap_rows = _snap_cuts_to_grid(row_cuts, height, mcu_h)
    snap_cols = _snap_cuts_to_grid(col_cuts, width, mcu_w)

    moved = [c for c in row_cuts if 0 < c < height and (c // mcu_h) * mcu_h != c]
    moved += [c for c in col_cuts if 0 < c < width and (c // mcu_w) * mcu_w != c]
    if moved:
        warnings.warn(
            f"{src.name}: {len(moved)} cut(s) snapped to the JPEG MCU grid "
            f"(<= {max(mcu_w, mcu_h) - 1}px) to keep the crop lossless.",
            UserWarning, stacklevel=2,
        )

    n_cols = len(_segments(snap_cols, width))
    written: List[Path] = []
    save_index = 0
    for flat_idx, (label, (left, top, right, bot)) in enumerate(
        _tile_boxes(snap_rows, snap_cols, width, height)
    ):
        ri, ci = divmod(flat_idx, n_cols)
        if (ri, ci) in skip_tiles:
            continue
        save_index += 1
        w, h = right - left, bot - top
        name = format_tile_name(name_template, prefix, save_index, label)
        out_path = output_dir / f"{name}.jpg"
        crop_spec = f"{w}x{h}+{left}+{top}"  # no -trim: keep edge partial MCUs
        cmd = [jpegtran, "-crop", crop_spec, "-copy", "all",
               "-outfile", str(out_path), str(src)]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        if result.returncode != 0:
            err = result.stderr.decode(errors="replace").strip()
            if lossless_only:
                raise RuntimeError(f"jpegtran failed for tile {label}: {err}")
            warnings.warn(
                f"{src.name}: jpegtran failed for tile {label} ({err}); "
                "re-encoding this tile with Pillow.",
                UserWarning, stacklevel=2,
            )
            with Image.open(src) as img:
                info = img.info
                kw = {"quality": "keep", "subsampling": "keep"}
                if "exif" in info:
                    kw["exif"] = info["exif"]
                if "icc_profile" in info:
                    kw["icc_profile"] = info["icc_profile"]
                try:
                    img.crop((left, top, right, bot)).save(out_path, **kw)
                except (ValueError, OSError):
                    img.crop((left, top, right, bot)).save(
                        out_path, quality=95, subsampling=0
                    )
        written.append(out_path)

    return written


def _split_jpeg_exact(
    src: Path,
    width: int,
    height: int,
    row_cuts: Sequence[int],
    col_cuts: Sequence[int],
    output_dir: Path,
    prefix: str,
    *,
    name_template: str = DEFAULT_NAME_TEMPLATE,
    jpegtran_path: Optional[str] = None,
    skip_tiles: "frozenset[Tuple[int,int]]" = frozenset(),
) -> List[Path]:
    """Pixel-exact JPEG split (no cut ever moves).

    Each tile is cropped losslessly with jpegtran when *all* of its edges lie
    on the MCU grid (image borders count as aligned, since a partial edge MCU
    is kept losslessly without -trim); otherwise that single tile is re-encoded
    with Pillow at the exact requested pixels. So a stack of cuts that are
    mostly grid-aligned stays mostly lossless, and only the pieces adjacent to
    an off-grid cut take the (tiny) re-encode hit.
    """
    jpegtran = _find_jpegtran(jpegtran_path)
    mcu_w, mcu_h = _jpeg_mcu_size(src) if jpegtran else (0, 0)
    n_cols = len(_segments(col_cuts, width))
    written: List[Path] = []
    save_index = 0
    pil_img = None
    pil_info: dict = {}

    def _aligned(left, top, right, bot) -> bool:
        return (jpegtran is not None
                and left % mcu_w == 0 and top % mcu_h == 0
                and (right == width or right % mcu_w == 0)
                and (bot == height or bot % mcu_h == 0))

    for flat_idx, (label, (left, top, right, bot)) in enumerate(
        _tile_boxes(row_cuts, col_cuts, width, height)
    ):
        ri, ci = divmod(flat_idx, n_cols)
        if (ri, ci) in skip_tiles:
            continue
        save_index += 1
        name = format_tile_name(name_template, prefix, save_index, label)
        out_path = output_dir / f"{name}.jpg"

        if _aligned(left, top, right, bot):
            crop_spec = f"{right - left}x{bot - top}+{left}+{top}"  # no -trim
            cmd = [jpegtran, "-crop", crop_spec, "-copy", "all",
                   "-outfile", str(out_path), str(src)]
            if subprocess.run(cmd, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE).returncode == 0:
                written.append(out_path)
                continue   # lossless tile done; otherwise fall through to Pillow

        if pil_img is None:
            pil_img = Image.open(src)
            pil_info = pil_img.info
        region = pil_img.crop((left, top, right, bot))
        kw = {"quality": "keep", "subsampling": "keep"}
        if "exif" in pil_info:
            kw["exif"] = pil_info["exif"]
        if "icc_profile" in pil_info:
            kw["icc_profile"] = pil_info["icc_profile"]
        try:
            region.save(out_path, **kw)
        except (ValueError, OSError):
            region.save(out_path, quality=95, subsampling=0)
        written.append(out_path)

    if pil_img is not None:
        pil_img.close()
    return written


# ---------------------------------------------------------------------------
# Public geometry API
# ---------------------------------------------------------------------------
# These pure helpers describe how an image tiles given a set of cut positions.
# They are the contract the GUI / CutModel build on, so they are exported under
# stable public names (the leading-underscore originals remain as the in-module
# implementation and must not be relied on from outside this module).

def segments(cuts: Sequence[int], total: int) -> List[Tuple[int, int]]:
    """[start, end) intervals tiling [0, total) for the given interior cuts."""
    return _segments(cuts, total)


def tile_boxes(row_cuts: Sequence[int], col_cuts: Sequence[int],
               width: int, height: int) -> List[Tuple[str, Tuple[int, int, int, int]]]:
    """(label, (left, top, right, bottom)) tiles in reading order."""
    return _tile_boxes(row_cuts, col_cuts, width, height)


def jpeg_mcu_size(path: Path) -> Tuple[int, int]:
    """(mcu_w, mcu_h) in pixels for a JPEG; the lossless cut grid."""
    return _jpeg_mcu_size(path)
