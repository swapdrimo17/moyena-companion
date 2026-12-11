"""Signed distance fields and the jelly material, in numpy. No Qt.

The speech bubble (``moyena.ui.bubble_art``) is a slab of Moyena's own mint
jelly. Its shapes (the slab, the answer drops, the bridge to Moyena, the
splash droplets) are signed distance fields in logical pixels (negative
inside), joined with a smooth minimum so that the necks between them are
real metaball necks. ``shade`` lights the jelly the way the character's
skin is lit, once, into the bubble's cached backdrop; never per frame.

Cost: the fields are sampled once per *logical* pixel (whatever the pixel
ratio) and cached by the caller. The material is worked out at 1x
everywhere (it is smooth inside and outside the jelly) and scaled up; only
the thin band along the edge, where the outline, the rim light and the
anti-aliasing are, is worked out again at the screen's own resolution.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

Arr = npt.NDArray[np.float32]
RGB = tuple[float, float, float]

# -- shapes ---------------------------------------------------------------------------


def smin(a: Arr, b: Arr, k: float) -> Arr:
    """Smooth union: like ``minimum`` but melted together over ``k`` px."""
    h = np.clip(0.5 + 0.5 * (b - a) / k, 0.0, 1.0)
    return np.asarray(b * (1.0 - h) + a * h - k * h * (1.0 - h), dtype=np.float32)


def circle(x: Arr, y: Arr, cx: float, cy: float, r: float) -> Arr:
    return np.asarray(np.hypot(x - cx, y - cy) - r, dtype=np.float32)


def ellipse(x: Arr, y: Arr, cx: float, cy: float, rx: float, ry: float) -> Arr:  # noqa: PLR0917
    """Approximate (good near the edge, which is all that is shaded)."""
    k0 = np.hypot((x - cx) / rx, (y - cy) / ry)
    k1 = np.hypot((x - cx) / (rx * rx), (y - cy) / (ry * ry))
    return np.asarray(k0 * (k0 - 1.0) / np.maximum(k1, 1e-6), dtype=np.float32)


def round_box(x: Arr, y: Arr, box: tuple[float, float, float, float], r: Arr | float) -> Arr:
    """A box (centre x, centre y, half width, half height) with round corners."""
    cx, cy, hw, hh = box
    qx = np.abs(x - cx) - hw + r
    qy = np.abs(y - cy) - hh + r
    out = np.hypot(np.maximum(qx, 0.0), np.maximum(qy, 0.0))
    return np.asarray(out + np.minimum(np.maximum(qx, qy), 0.0) - r, dtype=np.float32)


def capsule(  # noqa: PLR0917 (a shape: its points and radii)
    x: Arr, y: Arr, a: tuple[float, float], b: tuple[float, float], ra: float, rb: float
) -> Arr:
    """A segment from ``a`` to ``b``, radius ``ra`` at a and ``rb`` at b."""
    pax, pay = x - a[0], y - a[1]
    bax, bay = b[0] - a[0], b[1] - a[1]
    h = np.clip((pax * bax + pay * bay) / max(bax * bax + bay * bay, 1e-6), 0.0, 1.0)
    return np.asarray(
        np.hypot(pax - bax * h, pay - bay * h) - (ra + (rb - ra) * h), dtype=np.float32
    )


def heart(x: Arr, y: Arr, cx: float, cy: float, s: float) -> Arr:
    """A heart ``s`` px tall, point down, centred near (cx, cy) (after
    Inigo Quilez's sdHeart, y flipped for the screen)."""
    px = np.abs(x - cx) / s
    py = (cy + 0.5 * s - y) / s
    upper = px + py > 1.0
    d1 = np.hypot(px - 0.25, py - 0.75) - math.sqrt(2.0) / 4.0
    m = 0.5 * np.maximum(px + py, 0.0)
    d2 = np.sqrt(np.minimum(px * px + (py - 1.0) ** 2, (px - m) ** 2 + (py - m) ** 2))
    d2 = d2 * np.sign(px - py)
    return np.asarray(np.where(upper, d1, d2) * s, dtype=np.float32)


def smoothstep(e0: float, e1: float, v: Arr) -> Arr:
    t = np.clip((v - e0) / (e1 - e0), 0.0, 1.0)
    return np.asarray(t * t * (3.0 - 2.0 * t), dtype=np.float32)


@dataclass(frozen=True, slots=True)
class Grid:
    """Logical pixel centres of the rectangle (x0, y0, w, h), whole logical
    pixels, grown by ``pad`` on every side (``x``, ``y``: 2-D arrays)."""

    x0: int
    y0: int
    w: int
    h: int
    pad: int

    def axes(self) -> tuple[Arr, Arr]:
        xs = np.arange(self.x0 - self.pad, self.x0 + self.w + self.pad, dtype=np.float32) + 0.5
        ys = np.arange(self.y0 - self.pad, self.y0 + self.h + self.pad, dtype=np.float32) + 0.5
        return xs, ys

    def points(self) -> tuple[Arr, Arr]:
        xs, ys = self.axes()
        x, y = np.meshgrid(xs, ys)
        return np.asarray(x, dtype=np.float32), np.asarray(y, dtype=np.float32)


# -- the material -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Material:
    """How the jelly is lit, light or dark."""

    edge: RGB  # thin jelly at the rim
    core: RGB  # thick jelly inside
    alpha_edge: float
    alpha_core: float
    plate: RGB  # the dense heart under the text
    plate_alpha: float
    outline: RGB
    outline_alpha: float
    rim: RGB
    rim_amount: float
    spec: RGB
    spec_amount: float
    shadow: RGB
    shadow_alpha: float


SHADOW_DROP = 3  # the contact shadow is the shape this many px lower
SHADOW_SOFT = 3.5  # it fades by 1/e every this many px
SHADOW_REACH = 14.0
BAND = (-6.0, 1.5)  # the edge band worked out at full resolution (field values)
PLATE = (6.5, 12.0)  # the plate fades in between these depths inside the slab
OUTLINE = 1.35  # px, Moyena's line weight


@dataclass(frozen=True, slots=True)
class Light:
    """The kind's own subsurface glow: an ellipse of tinted light low in the
    slab (``centre``, radii ``rx``/``ry``), and how much of it."""

    colour: RGB
    amount: float
    centre: tuple[float, float]
    rx: float
    ry: float


def _rgb(c: RGB) -> Arr:
    return np.asarray(c, dtype=np.float32) / 255.0


def material(  # noqa: PLR0917, PLR0915 (one pass over flat samples, in order)
    m: Material,
    light: Light,
    d: Arr,
    slab: Arr,
    sh: Arr,
    nx: Arr,
    ny: Arr,
    x: Arr,
    y: Arr,
    dpr: float,
    fade: Arr | None = None,
) -> tuple[Arr, Arr]:
    """Premultiplied colour (n, 3) and alpha (n,) of flat sample points:
    ``d`` the whole jelly's field there, ``slab`` the slab's alone, ``sh``
    the field ``SHADOW_DROP`` px higher (for the shadow), ``nx``/``ny`` the
    outward normal, ``x``/``y`` the position, ``fade`` what is left of the
    shadow there (None: all of it). ``dpr`` sets the anti-aliasing.

    Worked out on compact arrays, one colour channel at a time: the points
    inside the jelly are gathered once, the edge band among them once more,
    and each written back once."""
    n = d.shape[0]
    rgb = np.zeros((n, 3), dtype=np.float32)
    a = np.zeros(n, dtype=np.float32)
    cov = np.clip(0.5 - d * dpr, 0.0, 1.0)

    # 1. A light, coloured contact shadow, only around the jelly.
    ring = np.flatnonzero((sh < SHADOW_REACH) & (cov < 1.0))
    if ring.size:
        sa = m.shadow_alpha * np.exp(-np.maximum(sh[ring], 0.0) / SHADOW_SOFT)
        sa = sa * (1.0 - cov[ring])
        if fade is not None:
            sa = sa * fade[ring]
        rgb[ring] = _rgb(m.shadow)[None, :] * sa[:, None]
        a[ring] = sa
    inside = np.flatnonzero(cov > 0.0)
    if inside.size == 0:
        return rgb, a
    dp = np.maximum(-d[inside], 0.0)
    cv = cov[inside]
    ch = [rgb[inside, 0], rgb[inside, 1], rgb[inside, 2]]
    al = a[inside]

    def over(col: RGB, k: Arr, chans: list[Arr], alpha: Arr) -> Arr:
        keep = 1.0 - k
        for i in range(3):
            chans[i] = chans[i] * keep + (col[i] / 255.0) * k
        return alpha * keep + k

    def add(col: RGB, k: Arr, chans: list[Arr], alpha: Arr) -> None:
        for i in range(3):
            c = col[i] / 255.0
            chans[i] = chans[i] + c * (alpha - chans[i]) * k

    # 2. The jelly: deep and see-through at the rim, pale and dense inside.
    t = smoothstep(0.0, 16.0, dp)
    k = (m.alpha_edge + (m.alpha_core - m.alpha_edge) * t) * cv
    keep = 1.0 - k
    for i in range(3):
        c = (m.edge[i] + (m.core[i] - m.edge[i]) * t) / 255.0
        ch[i] = ch[i] * keep + c * k
    al = al * keep + k
    # 3. Subsurface glow, low inside the slab.
    gx, gy = light.centre
    ux = (x[inside] - gx) / light.rx
    uy = (y[inside] - gy) / light.ry
    g = np.exp(-(ux * ux + uy * uy) * 2.2)
    add(light.colour, light.amount * g * smoothstep(0.0, 2.0, dp) * cv, ch, al)
    # 4. The dense heart: an opaque-enough plate under the text.
    plate = smoothstep(PLATE[0], PLATE[1], -slab[inside]) * cv
    al = over(m.plate, m.plate_alpha * plate, ch, al)
    # 5. Light on the edge band only.
    band = np.flatnonzero(dp < 10.0)
    if band.size:
        e = inside[band]
        de, ce, ex, ey = dp[band], cv[band], nx[e], ny[e]
        bch = [c[band] for c in ch]
        bal = al[band]
        facing = np.clip(ex * -0.5 + ey * -0.86, 0.0, 1.0)
        f2 = facing * facing
        q = (de - 4.0) / 2.0
        add(m.spec, m.spec_amount * f2 * f2 * facing * np.exp(-q * q) * ce, bch, bal)
        down = np.clip(ey, 0.0, 1.0)
        q = (de - 1.9) / 1.3
        add(m.rim, m.rim_amount * down * down * np.exp(-q * q) * ce, bch, bal)
        # 6. A faint chromatic fringe: cyan inside the left edges, pink inside the right.
        q = (de - 2.4) / 0.8
        fringe = np.exp(-q * q) * 0.28 * ce
        add((120, 230, 255), np.clip(-ex, 0.0, 1.0) * fringe, bch, bal)
        add((255, 170, 214), np.clip(ex, 0.0, 1.0) * fringe, bch, bal)
        # 7. The outline: Moyena's own colour and line weight.
        line = np.clip((OUTLINE - de) * dpr + 0.5, 0.0, 1.0) * ce
        bal = over(m.outline, m.outline_alpha * line, bch, bal)
        for i in range(3):
            ch[i][band] = bch[i]
        al[band] = bal
    for i in range(3):
        rgb[inside, i] = ch[i]
    a[inside] = al
    return rgb, a


def normals(d: Arr) -> tuple[Arr, Arr]:
    """Outward unit normals of a field on a grid (its normalised gradient)."""
    gy, gx = np.gradient(d)
    n = np.maximum(np.hypot(gx, gy), 1e-6)
    return np.asarray(gx / n, dtype=np.float32), np.asarray(gy / n, dtype=np.float32)


@dataclass(frozen=True, slots=True)
class Fields:
    """The fields over a ``Grid`` with ``pad`` >= SHADOW_DROP + 1: the whole
    jelly (``d``) and the slab alone (``slab``)."""

    grid: Grid
    d: Arr
    slab: Arr


def _up(a: Arr, scale: int) -> Arr:
    """A 2-D or 3-D array of pixel-centre samples, scaled up by a whole
    number along its first two axes (bilinear, centres aligned); one
    sample of margin on every side is used up."""
    if scale == 1:
        return a[1:-1, 1:-1]
    h, w = a.shape[0] - 2, a.shape[1] - 2
    f = (np.arange(scale, dtype=np.float32) + 0.5) / scale - 0.5  # in old samples
    r = np.empty((h * scale, w + 2, *a.shape[2:]), dtype=np.float32)
    for k, fi in enumerate(f):
        if fi < 0:
            np.add(a[:-2] * np.float32(-fi), a[1:-1] * np.float32(1.0 + fi), out=r[k::scale])
        else:
            np.add(a[1:-1] * np.float32(1.0 - fi), a[2:] * np.float32(fi), out=r[k::scale])
    out = np.empty((h * scale, w * scale, *a.shape[2:]), dtype=np.float32)
    for k, fi in enumerate(f):
        if fi < 0:
            np.add(
                r[:, :-2] * np.float32(-fi), r[:, 1:-1] * np.float32(1.0 + fi), out=out[:, k::scale]
            )
        else:
            np.add(
                r[:, 1:-1] * np.float32(1.0 - fi), r[:, 2:] * np.float32(fi), out=out[:, k::scale]
            )
    return out


def _up_any(a: Arr, w: int, h: int, dpr: float) -> Arr:
    """Bilinear scale-up of samples with one sample of margin to ``w`` x
    ``h`` device pixels at any pixel ratio."""
    fx = (np.arange(w, dtype=np.float32) + 0.5) / dpr + 0.5  # in margin samples
    fy = (np.arange(h, dtype=np.float32) + 0.5) / dpr + 0.5
    ix = np.clip(np.floor(fx).astype(np.intp), 0, a.shape[1] - 2)
    iy = np.clip(np.floor(fy).astype(np.intp), 0, a.shape[0] - 2)
    tx = np.clip(fx - ix, 0.0, 1.0).astype(np.float32)
    ty = np.clip(fy - iy, 0.0, 1.0).astype(np.float32)
    extra = (None,) * (a.ndim - 2)
    rows = (
        a[iy] * (1.0 - ty)[(slice(None), None, *extra)]
        + a[iy + 1] * ty[(slice(None), None, *extra)]
    )
    out = (
        rows[:, ix] * (1.0 - tx)[(None, slice(None), *extra)]
        + rows[:, ix + 1] * tx[(None, slice(None), *extra)]
    )
    return np.asarray(out, dtype=np.float32)


_Taps = tuple[npt.NDArray[np.intp], int, Arr, Arr]


def _taps(g: Grid, xs: Arr, ys: Arr, shape: tuple[int, ...]) -> _Taps:
    """Where the logical points (xs, ys) fall between the samples of a
    field on ``g``: for ``_tap``."""
    fx = xs - (g.x0 - g.pad) - 0.5
    fy = ys - (g.y0 - g.pad) - 0.5
    ix = np.clip(np.floor(fx).astype(np.intp), 0, shape[1] - 2)
    iy = np.clip(np.floor(fy).astype(np.intp), 0, shape[0] - 2)
    tx = np.clip(fx - ix, 0.0, 1.0).astype(np.float32)
    ty = np.clip(fy - iy, 0.0, 1.0).astype(np.float32)
    return iy * shape[1] + ix, shape[1], tx, ty


def _tap(v: Arr, at: _Taps) -> Arr:
    """A field (on the grid ``_taps`` was given) at those points, bilinear."""
    i, w, tx, ty = at
    flat = v.ravel()
    top = flat[i] * (1.0 - tx) + flat[i + 1] * tx
    bottom = flat[i + w] * (1.0 - tx) + flat[i + w + 1] * tx
    return np.asarray(top * (1.0 - ty) + bottom * ty, dtype=np.float32)


def shade(
    f: Fields,
    m: Material,
    light: Light,
    dpr: float,
    fade: Arr | None = None,
) -> npt.NDArray[np.uint8]:
    """The lit jelly over ``f.grid``'s rectangle (without its pad) at
    ``dpr``: premultiplied BGRA bytes, (h * dpr) x (w * dpr) x 4. ``fade``
    (on the grid, like the fields) is what is left of the shadow."""
    g = f.grid
    p = g.pad
    sh = np.empty_like(f.d)
    sh[SHADOW_DROP:] = f.d[:-SHADOW_DROP]
    sh[:SHADOW_DROP] = f.d[:1]
    nx, ny = normals(f.d)
    x, y = g.points()
    # 1x, on the rectangle with one sample of margin: the smooth layer.
    s = (slice(p - 1, p + g.h + 1), slice(p - 1, p + g.w + 1))
    shape = x[s].shape
    rgb, a = material(
        m,
        light,
        f.d[s].ravel(),
        f.slab[s].ravel(),
        sh[s].ravel(),
        nx[s].ravel(),
        ny[s].ravel(),
        x[s].ravel(),
        y[s].ravel(),
        1.0,
        None if fade is None else fade[s].ravel(),
    )
    # In the bytes' own order (BGRA), so they need no shuffling at the end.
    smooth = np.concatenate([rgb[:, ::-1], a[:, None]], axis=1).reshape((*shape, 4))
    w_px, h_px = round(g.w * dpr), round(g.h * dpr)
    whole = abs(dpr - round(dpr)) < 1e-6
    if whole:
        k = round(dpr)
        out = _up(smooth, k)

        def up(v: Arr) -> Arr:
            return _up(v[s], k)

    else:
        out = _up_any(smooth, w_px, h_px, dpr)

        def up(v: Arr) -> Arr:
            return _up_any(v[s], w_px, h_px, dpr)

    if dpr > 1.0 + 1e-6:
        # The edge band again, at full resolution.
        dd = up(f.d)
        band = np.flatnonzero((dd > BAND[0]) & (dd < BAND[1]))
        if band.size:
            flat = out.reshape(-1, 4)
            xs = ((band % w_px).astype(np.float32) + 0.5) / dpr + g.x0
            ys = ((band // w_px).astype(np.float32) + 0.5) / dpr + g.y0
            at = _taps(g, xs, ys, f.d.shape)
            vals = [_tap(v, at) for v in (f.slab, sh, nx, ny)]
            nn = np.maximum(np.hypot(vals[2], vals[3]), np.float32(1e-6)).astype(np.float32)
            brgb, ba = material(
                m,
                light,
                dd.ravel()[band],
                vals[0],
                vals[1],
                vals[2] / nn,
                vals[3] / nn,
                xs,
                ys,
                dpr,
                None if fade is None else _tap(fade, at),
            )
            flat[band, :3] = brgb[:, ::-1]
            flat[band, 3] = ba
    out *= 255.0
    out += 0.5
    np.clip(out, 0.0, 255.0, out=out)
    return np.ascontiguousarray(out.astype(np.uint8))


def sample(field: Arr, grid: Grid, x: float, y: float) -> float:
    """A field on ``grid`` at the logical point (x, y), bilinear; far
    outside the grid, a large positive distance."""
    fx = x - (grid.x0 - grid.pad) - 0.5
    fy = y - (grid.y0 - grid.pad) - 0.5
    h, w = field.shape
    if not (0.0 <= fx <= w - 1 and 0.0 <= fy <= h - 1):
        return 1e6
    ix, iy = min(int(fx), w - 2), min(int(fy), h - 2)
    tx, ty = fx - ix, fy - iy
    top = field[iy, ix] * (1 - tx) + field[iy, ix + 1] * tx
    bottom = field[iy + 1, ix] * (1 - tx) + field[iy + 1, ix + 1] * tx
    return float(top * (1 - ty) + bottom * ty)
