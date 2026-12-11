"""Signed distance fields on a pixel grid (numpy), for directions B (jelly, fantasy).

Negative inside, positive outside, in logical pixels. ``smin`` is the
polynomial smooth minimum: two shapes closer than ``k`` melt together with a
rounded neck, the way two drops of jelly (metaballs) do. Everything here runs
once per bubble, when its cached backdrop is built; never per frame.
"""

# Shape functions take their geometry positionally, as shader code does.
# ruff: noqa: PLR0917

from __future__ import annotations

import math

import numpy as np

Arr = np.ndarray


def smin(a: Arr, b: Arr, k: float) -> Arr:
    """Smooth union: like ``min`` but blended over ``k`` px."""
    h = np.clip(0.5 + 0.5 * (b - a) / k, 0.0, 1.0)
    return np.asarray(b * (1.0 - h) + a * h - k * h * (1.0 - h))


def circle(x: Arr, y: Arr, cx: float, cy: float, r: float) -> Arr:
    return np.asarray(np.hypot(x - cx, y - cy) - r)


def ellipse(x: Arr, y: Arr, cx: float, cy: float, rx: float, ry: float) -> Arr:
    """Approximate (good near the edge, which is all we shade)."""
    k0 = np.hypot((x - cx) / rx, (y - cy) / ry)
    k1 = np.hypot((x - cx) / (rx * rx), (y - cy) / (ry * ry))
    return np.asarray(k0 * (k0 - 1.0) / np.maximum(k1, 1e-6))


def round_box(x: Arr, y: Arr, cx: float, cy: float, hw: float, hh: float, r: float | Arr) -> Arr:
    qx = np.abs(x - cx) - hw + r
    qy = np.abs(y - cy) - hh + r
    out = np.hypot(np.maximum(qx, 0.0), np.maximum(qy, 0.0))
    return np.asarray(out + np.minimum(np.maximum(qx, qy), 0.0) - r)


def capsule(
    x: Arr, y: Arr, ax: float, ay: float, bx: float, by: float, ra: float, rb: float
) -> Arr:
    """A segment from a to b, radius ``ra`` at a and ``rb`` at b (a cone with
    round ends; exact enough for small radius changes)."""
    pax, pay = x - ax, y - ay
    bax, bay = bx - ax, by - ay
    h = np.clip((pax * bax + pay * bay) / (bax * bax + bay * bay), 0.0, 1.0)
    return np.asarray(np.hypot(pax - bax * h, pay - bay * h) - (ra + (rb - ra) * h))


def heart(x: Arr, y: Arr, cx: float, cy: float, s: float) -> Arr:
    """A heart of size ``s`` px with its point at the bottom, centred near
    (cx, cy) (after Inigo Quilez's sdHeart, y flipped for screen space)."""
    px = np.abs(x - cx) / s
    py = (cy + 0.5 * s - y) / s  # y up, origin at the point
    upper = px + py > 1.0
    d1 = np.hypot(px - 0.25, py - 0.75) - np.sqrt(2.0) / 4.0
    m = 0.5 * np.maximum(px + py, 0.0)
    d2 = np.sqrt(np.minimum(px * px + (py - 1.0) ** 2, (px - m) ** 2 + (py - m) ** 2))
    d2 = d2 * np.sign(px - py)
    return np.asarray(np.where(upper, d1, d2) * s)


def smoothstep(e0: float, e1: float, v: Arr) -> Arr:
    t = np.clip((v - e0) / (e1 - e0), 0.0, 1.0)
    return np.asarray(t * t * (3.0 - 2.0 * t))


def normals(d: Arr, step: float) -> tuple[Arr, Arr]:
    """Unit outward normals of the field (its normalised gradient)."""
    gy, gx = np.gradient(d, step)
    n = np.maximum(np.hypot(gx, gy), 1e-6)
    return np.asarray(gx / n), np.asarray(gy / n)


class Grid:
    """Sample points for a ``w`` x ``h`` device-pixel image at ``dpr``.

    Distance fields are smooth, so they are evaluated once per *logical*
    pixel (``x``, ``y``) and bilinearly scaled up to device pixels
    (``up``), the way SDF fonts are drawn: the cost of a field does not grow
    with the pixel ratio, and edges stay crisp because the anti-aliasing is
    computed from the interpolated distance at full resolution."""

    def __init__(self, w: int, h: int, dpr: float) -> None:
        self.w, self.h, self.dpr = w, h, dpr
        lw, lh = math.ceil(w / dpr) + 1, math.ceil(h / dpr) + 1
        xs = np.arange(lw, dtype=np.float32) + 0.5
        ys = np.arange(lh, dtype=np.float32) + 0.5
        self.x, self.y = np.meshgrid(xs, ys)
        self.lw, self.lh = lw, lh
        # for each device pixel centre: the logical cell and the weight
        fx = (np.arange(w, dtype=np.float32) + 0.5) / dpr - 0.5
        fy = (np.arange(h, dtype=np.float32) + 0.5) / dpr - 0.5
        self.ix = np.clip(np.floor(fx).astype(np.int32), 0, lw - 2)
        self.iy = np.clip(np.floor(fy).astype(np.int32), 0, lh - 2)
        self.tx = np.clip(fx - self.ix, 0.0, 1.0)[None, :]
        self.ty = np.clip(fy - self.iy, 0.0, 1.0)[:, None]
        # device pixel centres in logical units, for shading
        self.dx, self.dy = np.meshgrid(
            (np.arange(w, dtype=np.float32) + 0.5) / dpr,
            (np.arange(h, dtype=np.float32) + 0.5) / dpr,
        )

    def up(self, a: Arr, box: tuple[int, int, int, int] | None = None) -> Arr:
        """A logical-pixel field, bilinearly scaled up to device pixels
        (separably: along x for the few logical rows, then along y), for
        the whole image or the device-pixel ``box`` (x0, y0, x1, y1)."""
        x0, y0, x1, y1 = box if box is not None else (0, 0, self.w, self.h)
        ix, tx = self.ix[x0:x1], self.tx[:, x0:x1]
        iy, ty = self.iy[y0:y1], self.ty[y0:y1]
        r0, r1 = int(iy.min()), int(iy.max()) + 2
        rows = a[r0:r1]
        tmp = rows[:, ix] * (1 - tx) + rows[:, ix + 1] * tx
        iy = iy - r0
        return np.asarray(tmp[iy] * (1 - ty) + tmp[iy + 1] * ty, dtype=np.float32)

    def normals(self, d: Arr, box: tuple[int, int, int, int] | None = None) -> tuple[Arr, Arr]:
        """Outward unit normals of a logical-pixel field, at device pixels."""
        gy, gx = np.gradient(d)
        n = np.maximum(np.hypot(gx, gy), 1e-6)
        return self.up(gx / n, box), self.up(gy / n, box)


class Canvas:
    """A premultiplied RGBA float buffer with Porter-Duff "over", stored
    flat so that a layer can touch only the pixels it lights (``idx``, flat
    indices): the edge bands are a fraction of the image."""

    def __init__(self, h: int, w: int) -> None:
        self.h, self.w = h, w
        self.rgb = np.zeros((h * w, 3), dtype=np.float32)
        self.a = np.zeros(h * w, dtype=np.float32)

    def over(
        self, colour: tuple[float, float, float] | Arr, alpha: Arr, idx: Arr | None = None
    ) -> None:
        a = np.clip(alpha, 0.0, 1.0).astype(np.float32).ravel()
        c = np.asarray(colour, dtype=np.float32) / 255.0
        c = c.reshape(-1, 3)
        if idx is None:  # in place: no new full-size arrays
            inv = 1.0 - a
            self.rgb *= inv[:, None]
            self.rgb += c * a[:, None]
            self.a *= inv
            self.a += a
            return
        self.rgb[idx] = c * a[:, None] + self.rgb[idx] * (1.0 - a[:, None])
        self.a[idx] = a + self.a[idx] * (1.0 - a)

    def add_light(
        self, colour: tuple[float, float, float], amount: Arr, idx: Arr | None = None
    ) -> None:
        """Screen-blend light into what is already there."""
        c = np.asarray(colour, dtype=np.float32).reshape(1, 3) / 255.0
        k = np.clip(amount, 0.0, 1.0).astype(np.float32).ravel()[:, None]
        if idx is None:
            self.rgb += (c * self.a[:, None] - self.rgb * c) * k
            return
        a = self.a[idx][:, None]
        rgb = self.rgb[idx]
        self.rgb[idx] = rgb + (c * a - rgb * c) * k

    def bgra(self) -> Arr:
        out = np.empty((self.h, self.w, 4), dtype=np.uint8)
        rgb = np.clip(self.rgb * 255.0 + 0.5, 0, 255).astype(np.uint8).reshape(self.h, self.w, 3)
        out[..., 0] = rgb[..., 2]
        out[..., 1] = rgb[..., 1]
        out[..., 2] = rgb[..., 0]
        out[..., 3] = np.clip(self.a * 255.0 + 0.5, 0, 255).astype(np.uint8).reshape(self.h, self.w)
        return out
