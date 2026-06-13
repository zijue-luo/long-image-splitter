"""
detector.py — Boundary detection for stitched long photos (joint-decision model).

A stitch boundary is digitally composited, which gives it three near-physical
signatures that camera-captured edges (horizons, window frames, table edges)
do not have:

  coverage : the brightness step spans most of the image width
  sharp    : the transition completes within exactly one row pair
             (optical edges are blurred over >= 2-3 rows by lens + demosaic)
  straight : every strong column steps at exactly the same row

Detection runs two seam passes (normal-contrast and low-contrast for
same-tone junctions such as snow-on-snow) plus a solid separator-bar
detector, on both axes (horizontal and vertical layouts / grids).

Tuned on 198 labelled samples with objective y = TP - 3*FP - 0.5*extra_fp_cuts
(false positives penalised 3x): TP 92/100 long photos (the misses are
decorated template collages that contain no straight boundary), FP 5/98
(all screenshots containing embedded images — digitally composited edges
that are physically identical to stitch seams).
Boundary-position audit: every produced cut verified to lie on a true seam
or inside a genuine separator gap; known residual under-splits: 3 seams
across 3 images (extremely low-contrast junctions).
"""

from __future__ import annotations

from typing import Dict, List

import numpy as np
from PIL import Image


def _find_peaks(x: np.ndarray, height: float, distance: int) -> np.ndarray:
    """Minimal stand-in for scipy.signal.find_peaks (height + distance only).

    Verified bit-for-bit identical to scipy on the full sample set, so the
    detector keeps numpy as its only heavy dependency (much smaller .exe).
    Finds local maxima (plateau midpoints, boundaries excluded), keeps those
    >= height, then drops any peak within *distance* of a higher-priority one.
    """
    x = np.asarray(x, dtype=np.float64)
    n = x.shape[0]
    mids = []
    i, i_max = 1, n - 1
    while i < i_max:
        if x[i - 1] < x[i]:
            i_ahead = i + 1
            while i_ahead < i_max and x[i_ahead] == x[i]:
                i_ahead += 1
            if x[i_ahead] < x[i]:
                mids.append((i + i_ahead - 1) // 2)
                i = i_ahead
        i += 1
    peaks = np.array(mids, dtype=np.intp)
    if peaks.size:
        peaks = peaks[x[peaks] >= height]
    if peaks.size:
        d = int(np.ceil(distance))
        keep = np.ones(peaks.size, dtype=bool)
        order = np.argsort(x[peaks])           # ascending priority
        for idx in range(peaks.size - 1, -1, -1):
            j = order[idx]
            if not keep[j]:
                continue
            k = j - 1
            while k >= 0 and peaks[j] - peaks[k] < d:
                keep[k] = False
                k -= 1
            k = j + 1
            while k < peaks.size and peaks[k] - peaks[j] < d:
                keep[k] = False
                k += 1
        peaks = peaks[keep]
    return peaks


PARAMS = dict(
    # pass 1: normal-contrast seams
    grad_t=30.0,      # per-pixel step considered "strong"
    cov_t=0.50,       # min fraction of columns with a strong step
    sharp_t=0.70,     # min fraction of the transition completed in one row pair
    straight_t=0.75,  # min fraction of strong columns stepping at the same row
    # pass 2: low-contrast seams (same-tone junctions), stricter geometry
    grad_t2=12.0,
    cov_t2=0.55,
    sharp_t2=0.80,
    straight_t2=0.85,
    # solid separator bars
    bar_std=6.0,      # max within-row std for a "uniform" row
    bar_abs=8,        # min run length, absolute (px)
    bar_rel=0.008,    # min run length, relative to axis length
    flank_t=22.0,     # min texture (std) required on both sides of a bar
    bar_med_std=4.5,  # median within-row std across the run: digital fills
                      # are ~0-4, flat photo regions (sensor noise) sit at 5+
    # output spacing
    seg_rel=0.05,     # min segment size, relative (absolute floor seg_abs)
    seg_abs=120,
)


def _seam_pass(g: np.ndarray, d: np.ndarray, grad_t: float, cov_t: float,
               sharp_t: float, straight_t: float) -> List[tuple]:
    h, w = g.shape
    margin = int(0.03 * h) + 6
    cov = (d > grad_t).mean(axis=1)
    peaks = _find_peaks(cov, height=cov_t, distance=60)
    out = []
    for r in peaks:
        r = int(r)
        if r < margin or r > h - 2 - margin:
            continue
        lo, hi = max(0, r - 4), min(h - 1, r + 5)
        local = d[lo:hi + 1]
        sharp = float(np.mean(d[r] / (local.max(axis=0) + 1e-6)))
        strong = d[r] > grad_t
        if strong.sum() <= w * 0.1:
            continue
        straight = float((local.argmax(axis=0)[strong] == (r - lo)).mean())
        if sharp >= sharp_t and straight >= straight_t:
            out.append((r + 1, float(cov[r])))  # cut row = first row of next segment
    return out


def _seams(g: np.ndarray, P: dict) -> List[tuple]:
    """Accepted seam cuts along axis 0 -> [(row, score)]. Two-pass union."""
    d = np.abs(np.diff(g, axis=0))
    p1 = _seam_pass(g, d, P['grad_t'], P['cov_t'], P['sharp_t'], P['straight_t'])
    p2 = _seam_pass(g, d, P['grad_t2'], P['cov_t2'], P['sharp_t2'], P['straight_t2'])
    merged = dict(p2)
    merged.update(dict(p1))  # pass-1 rows win on duplicates
    p1rows = set(r for r, _ in p1)
    out = [(r, s) for r, s in merged.items()
           if r in p1rows or all(abs(r - q) > 8 for q in p1rows)]
    return sorted(out)


def _bars(g: np.ndarray, P: dict) -> List[tuple]:
    """Accepted separator bars along axis 0 -> [(midpoint, start, length)]."""
    h, w = g.shape
    margin = int(0.03 * h) + 6
    rstd = g.std(axis=1)
    len_req = max(P['bar_abs'], P['bar_rel'] * h)
    runs = []
    start = None
    for i, u in enumerate(rstd < P['bar_std']):
        if u and start is None:
            start = i
        elif not u and start is not None:
            runs.append((start, i - start))
            start = None
    if start is not None:
        runs.append((start, h - start))
    out = []
    for s, l in runs:
        if l < len_req or s < margin or s + l > h - margin:
            continue
        a = g[max(0, s - 40):s]
        b = g[s + l:s + l + 40]
        if not (a.size and b.size and a.std() >= P['flank_t'] and b.std() >= P['flank_t']):
            continue
        if float(np.median(g[s:s + l].std(axis=1))) >= P['bar_med_std']:
            continue
        out.append((s + l // 2, s, l))
    return out


def _axis_cuts(g: np.ndarray, P: dict) -> List[int]:
    """Final cut positions along axis 0 after merge + spacing filter."""
    h = g.shape[0]
    seams = _seams(g, P)
    bars = _bars(g, P)
    # a genuine separator bar only has seams at its two ends; a seam strictly
    # inside the run means the "bar" is flat photo content straddling a real
    # junction -> keep the seam, drop the bar
    bars = [(mid, s, l) for mid, s, l in bars
            if not any(s + 6 < r < s + l - 6 for r, _ in seams)]
    cands = []   # (pos, priority); bars cut at gap midpoints, so they win
    for mid, s, l in bars:
        cands.append((mid, 2.0))
    for r, cov in seams:
        if any(s - 6 <= r <= s + l + 6 for _, s, l in bars):
            continue  # bar-edge seam, absorbed by the bar midpoint
        cands.append((r, cov))
    min_seg = max(P['seg_abs'], P['seg_rel'] * h)
    kept: List[int] = []
    for pos, _score in sorted(cands, key=lambda t: -t[1]):
        if pos < min_seg or h - pos < min_seg:
            continue
        if all(abs(pos - k) >= min_seg for k in kept):
            kept.append(pos)
    return sorted(kept)


def detect_cuts(img: Image.Image, params: dict | None = None) -> Dict[str, List[int]]:
    """
    Detect stitch boundaries on both axes.

    Returns {'rows': [...], 'cols': [...]}: row indices are the first row of
    the next segment; col indices likewise for vertical seams (horizontal or
    grid layouts).
    """
    P = dict(PARAMS)
    if params:
        P.update(params)
    g = np.asarray(img.convert('L'), dtype=np.float32)
    return dict(
        rows=_axis_cuts(g, P),
        cols=_axis_cuts(np.ascontiguousarray(g.T), P),
    )


def detect_split_rows(img: Image.Image, min_height: int | None = None) -> List[int]:
    """
    Back-compatible API: horizontal cut rows only.

    min_height, when given, overrides the absolute floor of the minimum
    segment size (the relative 5%-of-height rule still applies).
    """
    params = {'seg_abs': min_height} if min_height else None
    return detect_cuts(img, params)['rows']
