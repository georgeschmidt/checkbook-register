"""Find the ruled sections on a register page and snap entries to them.

Claude's crop_box coordinates are estimates and drift down the page (photos
have perspective, folds and curl). The printed layout is a much better
reference, so the review UI positions each entry's highlight from it.

How it works
  1. analyze(): the register prints every section as a white line over a
     pale-blue shaded line. In vertical strips of the page we find where
     shading turns to white going down (a section boundary), then chain those
     points across strips into full-width lines, so tilted or curved rules are
     followed. We also measure handwriting per pixel row (dark, neutral-grey
     pixels compared with the local paper brightness; the printing is blue).
  2. sections(): the bands between consecutive lines. Much thinner bands (a
     fold, the gap between booklet pages) are dropped, much taller ones (a
     missed line) are divided evenly, and a couple of virtual bands are added
     above and below the grid because edge lines are often missed.
  3. layout_page(): entries are written in consecutive sections. A dynamic
     program places them using (a) handwriting in a section's first line,
     (b) Claude's crop_box centre as a weak hint, and (c) a reviewer's pin.
     An entry may use more than one section (the second usually holds split
     details): set explicitly with `span`, or inferred when a section between
     two entries is skipped, which the layout then gives to the entry above.

Everything returned is fractional (0..1) over the EXIF-oriented image, like
crop_box. Analyses are cached per image (path + mtime).
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from pathlib import Path

try:
    import numpy as np
    from PIL import Image, ImageOps
    AVAILABLE = True
except Exception:  # pragma: no cover
    np = Image = ImageOps = None
    AVAILABLE = False

WORK_WIDTH = 1000      # analyse a downscaled copy; plenty for ruled sections
N_STRIPS = 10          # vertical strips used to follow tilted/curved lines
MIN_SUPPORT = 0.5      # a line must be seen in at least half the strips
EDGE_SECTIONS = 2      # virtual sections allowed above/below the detected grid

# Layout costs, in units of "one section height off" for the hint.
HINT_WEIGHT = 1.0      # Claude's box centre: useful but often a section off
HINT_SLACK = 0.35      # hint errors under this many sections cost nothing
INK_WEIGHT = 1.0       # an entry's section should contain handwriting
GAP_COST = 1.2         # a section between entries (continuation of the one above)
FOLD_GAP_COST = 1.0    # extra when that continuation would cross a fold/page gap
MULTI_GAP_FACTOR = 0.4 # continuation after an entry whose notes hold a breakdown
SHARE_COST = 3.0       # an entry sharing the section above (normally wrong)
VOID_SHARE_COST = 0.3  # ...unless it's a $0 / void note, which often is
EDGE_INK_COST = 2.5    # leaving a written-on section above the first entry
                       # or below the last one


Line = list[tuple[float, float]]


@dataclass(frozen=True)
class Analysis:
    lines: tuple            # tuple of Line, top to bottom
    ink: tuple              # handwriting fraction per pixel row (len = height)
    shaded: object = None   # bool array (height x N_STRIPS): row is shaded


# --- 1. page analysis -------------------------------------------------------

def analyze(img_path: Path) -> Analysis:
    p = Path(img_path)
    return _analyze_cached(str(p), p.stat().st_mtime)


def detect_lines(img_path: Path) -> list[Line]:
    return list(analyze(img_path).lines)


@functools.lru_cache(maxsize=64)
def _analyze_cached(path: str, _mtime: float) -> Analysis:
    if not AVAILABLE:
        return Analysis((), ())
    with Image.open(path) as raw:
        im = ImageOps.exif_transpose(raw).convert("RGB")
    W = WORK_WIDTH
    H = max(1, round(im.height * W / im.width))
    a = np.asarray(im.resize((W, H)), dtype=np.float32)
    # Blue-minus-red separates the blue shading from the warm paper; a
    # per-row median ignores handwriting and the thin printed rules.
    blue = a[..., 2] - a[..., 0]

    strip_w = W // N_STRIPS
    min_run = max(3, H // 150)
    strip_ys: list[list[int]] = []
    shaded_cols = np.zeros((H, N_STRIPS), dtype=bool)
    for s in range(N_STRIPS):
        prof = np.median(blue[:, s * strip_w:(s + 1) * strip_w], axis=1)
        prof = np.convolve(prof, np.ones(3) / 3, mode="same")
        lo, hi = np.percentile(prof, 20), np.percentile(prof, 80)
        if hi - lo < 6:                 # no shading contrast in this strip
            strip_ys.append([])
            continue
        shaded = _clean_runs(prof > (lo + hi) / 2, min_run)
        shaded_cols[:, s] = shaded
        strip_ys.append([y for y in range(1, H) if shaded[y - 1] and not shaded[y]])

    lines = []
    for ch in _chain(strip_ys, H):
        pts = [((s + 0.5) * strip_w / W, y / H) for s, y in sorted(ch.items())]
        lines.append(_extend(pts))
    lines.sort(key=_mean_y)
    lines = _dedupe(lines)

    # Handwriting: noticeably darker than the local paper and not blue.
    # Measured in the description column only: it is always on the paper
    # (the table, fingers and shadows sit at the photo's edges), every entry
    # and continuation writes there, and its printed heading is blue.
    gray = a.mean(axis=2)
    bg = _box_mean(gray, 15)
    ink_mask = (gray < bg * 0.7) & (blue < 15)
    x0, x1 = int(0.18 * W), int(0.52 * W)
    ink = ink_mask[:, x0:x1].mean(axis=1)
    return Analysis(tuple(tuple(ln) for ln in lines), tuple(float(v) for v in ink),
                    shaded_cols)


def _box_mean(x, r: int):
    """Mean over a (2r+1)^2 window, via an integral image."""
    c = np.cumsum(np.cumsum(np.pad(x, ((r + 1, r), (r + 1, r)), mode="edge"), 0), 1)
    k = 2 * r + 1
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)


def _clean_runs(mask, min_run: int):
    """Absorb runs shorter than min_run (rules, specks, ink) into the run
    before them, so only real shaded/white bands remain."""
    m = mask.copy()
    n, i = len(m), 0
    while i < n:
        j = i
        while j < n and m[j] == m[i]:
            j += 1
        if j - i < min_run and i > 0:
            m[i:j] = m[i - 1]
        i = j
    return m


def _chain(strip_ys: list[list[int]], H: int) -> list[dict[int, float]]:
    """Link boundary points across neighbouring strips into lines."""
    gaps = [b - a for ys in strip_ys for a, b in zip(ys, ys[1:])]
    spacing = float(np.median(gaps)) if gaps else H / 20
    tol = 0.35 * spacing

    chains: list[dict[int, float]] = []
    for s, ys in enumerate(strip_ys):
        used = set()
        for ch in chains:
            last = max(ch)
            if s - last > 2:            # allow a gap of one strip (ink, glare)
                continue
            if len(ch) >= 2:
                s0, s1 = sorted(ch)[-2:]
                slope = (ch[s1] - ch[s0]) / (s1 - s0)
            else:
                slope = 0.0
            pred = ch[last] + slope * (s - last)
            best = None
            for i, y in enumerate(ys):
                d = abs(y - pred)
                if i not in used and d <= tol and (best is None or d < best[1]):
                    best = (i, d)
            if best is not None:
                used.add(best[0])
                ch[s] = ys[best[0]]
        chains.extend({s: y} for i, y in enumerate(ys) if i not in used)
    need = max(2, int(MIN_SUPPORT * len(strip_ys)))
    kept = [ch for ch in chains if len(ch) >= need and _straightish(ch, spacing)]
    # Rules run roughly parallel: drop a chain whose slope differs from the
    # typical one by more than a section across the page.
    slopes = [_slope(ch) for ch in kept]
    if len(slopes) >= 3:
        typical = float(np.median(slopes))
        limit = spacing / max(1, len(strip_ys) - 1)
        kept = [ch for ch, sl in zip(kept, slopes) if abs(sl - typical) <= limit]
    return kept


def _slope(ch: dict[int, float]) -> float:
    xs = sorted(ch)
    if len(xs) < 2:
        return 0.0
    return float(np.polyfit(np.array(xs, float), np.array([ch[x] for x in xs], float), 1)[0])


def _straightish(ch: dict[int, float], spacing: float) -> bool:
    """Reject a chain that jumps between rows (it strays from a straight fit
    by more than a quarter of a section). Gentle tilt and curl are fine."""
    xs = np.array(sorted(ch), dtype=np.float64)
    ys = np.array([ch[s] for s in sorted(ch)], dtype=np.float64)
    if len(xs) < 3:
        return True
    slope, icpt = np.polyfit(xs, ys, 1)
    return float(np.abs(ys - (slope * xs + icpt)).max()) <= 0.25 * spacing


def _extend(pts: Line) -> Line:
    """Extend a polyline flat to both page edges."""
    out = list(pts)
    if out[0][0] > 0:
        out.insert(0, (0.0, out[0][1]))
    if out[-1][0] < 1:
        out.append((1.0, out[-1][1]))
    return out


def _dedupe(lines):
    """Drop a line that runs almost on top of the previous one."""
    out = []
    for ln in lines:
        if out and abs(_mean_y(ln) - _mean_y(out[-1])) < 0.006:
            if len(ln) > len(out[-1]):
                out[-1] = ln
            continue
        out.append(ln)
    return out


def _mean_y(line) -> float:
    return sum(y for _, y in line) / len(line)


def y_at(line, x: float) -> float:
    """Interpolate a polyline's y at fractional x."""
    for (x0, y0), (x1, y1) in zip(line, line[1:]):
        if x0 <= x <= x1:
            t = 0 if x1 == x0 else (x - x0) / (x1 - x0)
            return y0 + t * (y1 - y0)
    return line[0][1] if x < line[0][0] else line[-1][1]


# --- 2. sections -------------------------------------------------------------

def sections(lines, ink=None) -> list[tuple[Line, Line]]:
    """Bands between lines as (top_line, bottom_line), top to bottom.

    The usual section height is taken from bands that contain handwriting
    when `ink` (per-row handwriting, from analyze()) is given, so printed
    grids elsewhere on the photo (e.g. a reminder table) don't skew it.
    """
    lines = [list(ln) for ln in lines]
    if len(lines) < 2:
        return []
    heights = [_mean_y(b) - _mean_y(a) for a, b in zip(lines, lines[1:])]
    med = _typical_height(lines, heights, ink)

    def shifted(line, dy):
        return [(x, y + dy) for x, y in line]

    above, top = [], lines[0]
    for _ in range(EDGE_SECTIONS):
        up = shifted(top, -med)
        if min(y for _, y in up) < -0.25 * med:
            break
        above.insert(0, (up, top))
        top = up
    below, bot = [], lines[-1]
    for _ in range(EDGE_SECTIONS):
        down = shifted(bot, med)
        if max(y for _, y in down) > 1 + 0.25 * med:
            break
        below.append((bot, down))
        bot = down

    inner = []
    for (a, b), h in zip(zip(lines, lines[1:]), heights):
        if h < 0.6 * med:
            continue                        # fold / booklet gap / double rule
        n = round(h / med) if h > 1.6 * med else 1
        prev = a
        for k in range(1, n + 1):           # n > 1: a line was missed
            nxt = b if k == n else [
                (x, y_at(a, x) + k / n * (y_at(b, x) - y_at(a, x))) for x, _ in a]
            inner.append((prev, nxt))
            prev = nxt
    return above + inner + below


def _typical_height(lines, heights, ink) -> float:
    pool = heights
    if ink:
        H = len(ink)
        scores = []
        for a, b in zip(lines, lines[1:]):
            y0 = min(H - 1, max(0, int(_mean_y(a) * H)))
            y1 = min(H, max(y0 + 1, int(_mean_y(b) * H)))
            scores.append(sum(ink[y0:y1]) / (y1 - y0))
        ref = sorted(scores)[int(0.75 * (len(scores) - 1))]
        written = [h for h, sc in zip(heights, scores) if sc >= 0.6 * ref]
        if len(written) >= 3:
            pool = written
    return sorted(pool)[len(pool) // 2]


def section_structure(secs, shaded) -> list[float]:
    """0..1 score per section: does it look like a printed register section
    (white upper line, shaded lower line)? Headings, icon rows, other printed
    grids and the area off the paper score low."""
    if shaded is None or not len(shaded) or not secs:
        return [1.0] * len(secs)
    H, S = shaded.shape
    out = []
    for t, b in secs:
        vals = []
        for s in range(S):
            x = (s + 0.5) / S
            y0 = int(y_at(t, x) * H)
            y1 = int(y_at(b, x) * H)
            if y0 < 0 or y1 > H or y1 - y0 < 4:
                vals.append(0.0)
                continue
            mid = (y0 + y1) // 2
            # inner parts only, away from the boundary rules
            q = max(1, (y1 - y0) // 8)
            upper = shaded[y0 + q:mid - q, s].mean() if mid - q > y0 + q else 1.0
            lower = shaded[mid + q:y1 - q, s].mean() if y1 - q > mid + q else 0.0
            vals.append(max(0.0, lower - upper))
        # upper quartile: busy columns (amounts, glare) often blur the shading
        out.append(float(sorted(vals)[int(0.75 * (len(vals) - 1))]))
    return out


def section_scores(secs, an: Analysis) -> list[float]:
    """How likely each section is to hold an entry: a register section
    (structure) that has been written in (ink). An unwritten register
    section still scores half, since the ink measure misses faint writing."""
    st = section_structure(secs, an.shaded)
    ink = section_ink(secs, an.ink)
    return [s * (0.5 + 0.5 * i) for s, i in zip(st, ink)]


def section_ink(secs, ink) -> list[float]:
    """0..1 score per section: how much handwriting it holds, relative to
    the page's typical written section."""
    H = len(ink)
    if not H or not secs:
        return [0.0] * len(secs)
    raw = []
    for t, b in secs:
        y0 = min(H - 1, max(0, int(_mean_y(t) * H)))
        y1 = min(H, max(y0 + 1, int(_mean_y(b) * H)))
        raw.append(sum(ink[y0:y1]) / (y1 - y0))
    ref = sorted(raw)[int(0.75 * (len(raw) - 1))] or 1e-6
    return [min(1.0, r / ref) for r in raw]


# --- 3. entry layout -----------------------------------------------------------

def layout_page(secs, entries, inkness=None) -> dict[int, tuple[int, int]]:
    """Place entries on sections. Returns {entry_index: (first_section, span)}.

    `entries` is a list of dicts in page order with keys:
      entry_index
      hint_y  fractional centre of Claude's crop_box, or None
      span    sections the entry uses, or None to decide automatically:
              1 = one section, 2 = continues into the next (split details),
              0 = written inside the entry above's section (e.g. a voided
              check noted on its second line); it then gets that region.
      pin     forced first section, or None
      void    True for a $0 / "void" entry, which is cheap to share a section
      multi   True when its notes look like a long split breakdown, so a
              continuation section after it is cheaper
    With span None the entry takes one section, may share the section above
    (cheap only when void), and like every entry may absorb sections left
    over before the next one (treated as its continuation).

    Claude's hints are often off by a section or so, consistently down the
    page, so only their relative spacing is trusted: the layout is tried with
    the hints shifted and scaled, and the cheapest result wins.
    Returns {} if the entries cannot fit.
    """
    M, N = len(secs), len(entries)
    if M == 0 or N == 0:
        return {}
    inkness = inkness or [1.0] * M
    centers = [(_mean_y(a) + _mean_y(b)) / 2 for a, b in secs]
    med_h = sorted(_mean_y(b) - _mean_y(a) for a, b in secs)[M // 2] or 0.05
    # A fold or booklet gap sits before section m when it doesn't start where
    # the previous one ended (sections() dropped a thin band there).
    breaks = [m > 0 and _mean_y(secs[m][0]) - _mean_y(secs[m - 1][1]) > 0.004
              for m in range(M)]

    raw = [e.get("hint_y") for e in entries]
    known = [h for h in raw if h is not None]
    mid = sum(known) / len(known) if known else 0.5
    best = (float("inf"), None)
    for scale in (0.9, 1.0, 1.1, 1.2):
        for step in range(-8, 9):           # shift by up to 2 sections
            shift = step * med_h / 4
            hints = [None if h is None else mid + shift + scale * (h - mid)
                     for h in raw]
            found = _place(entries, hints, centers, med_h, inkness, breaks)
            if found[0] < best[0]:
                best = found
    plan = best[1]
    if plan is None:
        return {}

    # plan: per entry (first_section, own_span); own_span 0 = shares above
    out = {}
    for i, e in enumerate(entries):
        first, own = plan[i]
        if own == 0:
            continue
        nxt = next((plan[k][0] for k in range(i + 1, N) if plan[k][1] > 0), None)
        end = nxt if nxt is not None else first + own
        out[e["entry_index"]] = (first, max(own, end - first))
    prev = None
    for i, e in enumerate(entries):
        if plan[i][1] > 0:
            prev = out[e["entry_index"]]
        elif prev is not None:
            out[e["entry_index"]] = prev
    return out


def _options(e):
    """(own_span, extra_cost) choices for an entry."""
    span = e.get("span")
    if span is not None:
        return [(int(span), 0.0)]
    if e.get("pin") is not None:            # pinned: it has its own section
        return [(1, 0.0)]
    return [(1, 0.0), (0, VOID_SHARE_COST if e.get("void") else SHARE_COST)]


def _place(entries, hints, centers, med_h, inkness, breaks):
    """Dynamic program for one set of hints.
    Returns (cost, [(first_section, own_span), ...] | None)."""
    M, N = len(centers), len(entries)
    INF = float("inf")
    # G[m]: cost of leaving sections[:m] as continuations; differences give
    # the cost of the sections between two entries.
    G = [0.0]
    for m in range(M):
        G.append(G[-1] + GAP_COST + (FOLD_GAP_COST if breaks[m] else 0.0))
    lead = [0.0]                       # cost of leaving sections[:k] above entry 0
    for k in range(M):
        lead.append(lead[-1] + EDGE_INK_COST * inkness[k])
    trail = [0.0] * (M + 1)            # cost of leaving sections[j:] below the last
    for j in range(M - 1, -1, -1):
        trail[j] = trail[j + 1] + EDGE_INK_COST * inkness[j]

    def place_cost(start, span, h):
        c = (centers[start] + centers[start + span - 1]) / 2
        hint = 0.0 if h is None else \
            HINT_WEIGHT * min(max(0.0, abs(c - h) / med_h - HINT_SLACK), 3.0)
        return hint + INK_WEIGHT * (1.0 - inkness[start])

    # best[i][j]: min cost with entries[:i] placed, the last one with its own
    # sections ending at j. back[i][j] = (prev_j, first, own_span).
    best = [[INF] * (M + 1) for _ in range(N + 1)]
    back = [[None] * (M + 1) for _ in range(N + 1)]
    for i in range(1, N + 1):
        e, h = entries[i - 1], hints[i - 1]
        pin = e.get("pin")
        prev_row = best[i - 1]
        for own, extra in _options(e):
            if own == 0:
                if i == 1:
                    continue                # nothing above to share with
                for j in range(1, M + 1):
                    if prev_row[j] + extra < best[i][j]:
                        best[i][j] = prev_row[j] + extra
                        back[i][j] = (j, back[i - 1][j][1], 0)
                continue
            # sections between the previous entry and this one continue the
            # previous entry: cheaper if it looks like a multi-section one
            f = MULTI_GAP_FACTOR if i > 1 and entries[i - 2].get("multi") else 1.0
            run, run_k = INF, None          # min over k <= start of prev_row[k] - f*G[k]
            for start in range(0, M - own + 1):
                if i > 1 and prev_row[start] - f * G[start] < run:
                    run, run_k = prev_row[start] - f * G[start], start
                if pin is not None and start != pin:
                    continue
                end = start + own
                if i == 1:
                    cost, k_best = lead[start], None
                elif run_k is None:
                    continue
                else:
                    cost, k_best = run + f * G[start], run_k
                cost += place_cost(start, own, h) + extra
                if cost < best[i][end]:
                    best[i][end] = cost
                    back[i][end] = (k_best, start, own)
    end = min(range(M + 1), key=lambda j: best[N][j] + trail[j])
    total = best[N][end] + trail[end]
    if total == INF:
        return INF, None
    plan = []
    j = end
    for i in range(N, 0, -1):
        k, first, own = back[i][j]
        plan.append((first, own))
        j = k if own else j
    plan.reverse()
    return total, plan


def region(secs, first: int, span: int) -> dict:
    """An entry's region: bounding box plus the top/bottom polylines."""
    top = [(x, min(1.0, max(0.0, y))) for x, y in secs[first][0]]
    bot = [(x, min(1.0, max(0.0, y))) for x, y in secs[first + span - 1][1]]
    return {
        "x0": 0.0, "x1": 1.0,
        "y0": min(y for _, y in top), "y1": max(y for _, y in bot),
        "top": top, "bottom": bot,
        "section": first, "span": span,
    }


def page_layout(img_path: Path, entries) -> tuple[list, dict]:
    """Convenience: analyse an image and lay out its entries.
    Returns (sections, {entry_index: (first, span)})."""
    an = analyze(img_path)
    secs = sections(an.lines, an.ink)
    return secs, layout_page(secs, entries, section_scores(secs, an))
