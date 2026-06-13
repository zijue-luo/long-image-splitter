"""
split.py — CLI entry point for the long-photo splitter.

Usage
-----
  python split.py <image_or_dir> [options]

Examples
--------
  # Preview detected cut lines without writing anything
  python split.py stitched.jpg --preview

  # Split a single file; outputs go to ./split_out/
  python split.py stitched.jpg --output-dir split_out

  # Batch-process a whole folder with a larger minimum segment height
  python split.py D:/Photos --min-height 300

  # Require truly lossless JPEG (fails if jpegtran is absent)
  python split.py stitched.jpg --lossless-only --jpegtran C:/tools/jpegtran.exe
"""

from __future__ import annotations

import argparse
import sys
import warnings
from pathlib import Path
from typing import List

from PIL import Image

from detector import detect_cuts
from splitter import split_image


SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def _collect_images(target: Path) -> List[Path]:
    if target.is_file():
        if target.suffix.lower() in SUPPORTED_EXTENSIONS:
            return [target]
        print(f"[skip] {target.name}: unsupported format", file=sys.stderr)
        return []
    images: List[Path] = []
    for ext in SUPPORTED_EXTENSIONS:
        images.extend(target.glob(f"*{ext}"))
        images.extend(target.glob(f"*{ext.upper()}"))
    return sorted(set(images))


def _process_image(
    path: Path,
    args: argparse.Namespace,
) -> None:
    try:
        img = Image.open(path)
    except Exception as exc:
        print(f"[error] {path.name}: cannot open — {exc}", file=sys.stderr)
        return

    cuts = detect_cuts(
        img,
        {'seg_abs': args.min_height} if args.min_height else None,
    )
    row_cuts, col_cuts = cuts['rows'], cuts['cols']

    if not row_cuts and not col_cuts:
        print(f"[skip]  {path.name}: no split points detected")
        return

    n_segments = (len(row_cuts) + 1) * (len(col_cuts) + 1)
    parts = []
    if row_cuts:
        parts.append(f"{len(row_cuts)} row")
    if col_cuts:
        parts.append(f"{len(col_cuts)} col")
    print(
        f"[found] {path.name}: {' + '.join(parts)} cut(s) → {n_segments} segments"
    )

    if args.preview:
        for row in row_cuts:
            print(f"        row {row}")
        for col in col_cuts:
            print(f"        col {col}")
        return

    # Determine output directory
    if args.output_dir:
        out_dir = Path(args.output_dir)
    else:
        out_dir = path.parent / f"{path.stem}_split"

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        written = split_image(
            src=path,
            output_dir=out_dir,
            row_cuts=row_cuts,
            col_cuts=col_cuts,
            lossless_only=args.lossless_only,
            jpegtran_path=args.jpegtran,
        )

    for w in caught:
        print(f"[warn]  {w.message}", file=sys.stderr)

    for out_path in written:
        print(f"  -> {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="split",
        description="Automatically split vertically stitched long photos.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.strip(),
    )
    parser.add_argument(
        "target",
        metavar="IMAGE_OR_DIR",
        help="Path to an image file or a directory containing images.",
    )
    parser.add_argument(
        "--output-dir",
        metavar="PATH",
        default=None,
        help=(
            "Directory for output files.  Defaults to a '<stem>_split' "
            "subfolder next to each source image."
        ),
    )
    parser.add_argument(
        "--min-height",
        type=int,
        default=None,
        metavar="PX",
        help=(
            "Absolute floor for the minimum segment height.  "
            "Default: detector default (120 px, plus a 5%%-of-height rule)."
        ),
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Print detected cut rows without writing any files.",
    )
    parser.add_argument(
        "--lossless-only",
        action="store_true",
        help=(
            "For JPEG: abort instead of falling back to Pillow re-encode "
            "when jpegtran is unavailable."
        ),
    )
    parser.add_argument(
        "--jpegtran",
        metavar="PATH",
        default=None,
        help="Explicit path to the jpegtran binary.",
    )

    args = parser.parse_args()
    target = Path(args.target)

    if not target.exists():
        parser.error(f"Path does not exist: {target}")

    images = _collect_images(target)
    if not images:
        print("No supported images found.", file=sys.stderr)
        sys.exit(1)

    for img_path in images:
        try:
            _process_image(img_path, args)
        except RuntimeError as exc:
            print(f"[error] {img_path.name}: {exc}", file=sys.stderr)
            if args.lossless_only:
                sys.exit(1)


if __name__ == "__main__":
    main()
