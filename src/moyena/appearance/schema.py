"""Renderer-independent description of how the character looks. No Qt.

Two kinds of record, kept apart on purpose:

* a ``Skin`` is the artwork: body shape, body texture, colour palette,
  highlights and shadows, how the body deforms, and the style of the face
  parts (eye shape, sizes, where they sit). It never contains an expression.
* a ``Face`` is an expression of the character: eyelid openness, eye
  direction, brows, mouth shape, cheeks and a small accent mark. It never
  contains artwork, so every expression works with every skin.

The renderer composes skin + face + pose (lift, squash, stretch, look, roll)
+ blink. Every number here is a plain float with a documented range, checked
when the record is built, so a bad preset fails at import time, not at paint
time.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields

__all__ = [
    "BODY_SHAPES",
    "CHEEK_STYLES",
    "EYE_SHAPES",
    "MARKS",
    "TEXTURES",
    "BodyShape",
    "BodyTexture",
    "Colour",
    "Deformation",
    "Face",
    "FaceStyle",
    "Lighting",
    "Palette",
    "Skin",
    "blend_faces",
]


def _check(owner: object, ranges: dict[str, tuple[float, float]]) -> None:
    """Raise ValueError if a numeric field is not finite or outside its range."""
    name = type(owner).__name__
    for key, (lo, hi) in ranges.items():
        value = getattr(owner, key)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"{name}.{key} must be a number, not {value!r}")
        if not math.isfinite(value) or not lo <= value <= hi:
            raise ValueError(f"{name}.{key}={value!r} outside [{lo}, {hi}]")


def _choice(owner: object, key: str, allowed: tuple[str, ...]) -> None:
    value = getattr(owner, key)
    if value not in allowed:
        raise ValueError(f"{type(owner).__name__}.{key}={value!r} is not one of {allowed}")


# -- colour -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Colour:
    """An sRGB colour with alpha, each channel 0-255."""

    r: int
    g: int
    b: int
    a: int = 255

    def __post_init__(self) -> None:
        for key in ("r", "g", "b", "a"):
            value = getattr(self, key)
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255:
                raise ValueError(f"Colour.{key}={value!r} must be an integer 0-255")

    @classmethod
    def hex(cls, text: str) -> Colour:
        """Parse ``#rrggbb`` or ``#rrggbbaa``."""
        digits = text.removeprefix("#")
        if len(digits) not in (6, 8):
            raise ValueError(f"colour {text!r} is not #rrggbb or #rrggbbaa")
        try:
            values = [int(digits[i : i + 2], 16) for i in range(0, len(digits), 2)]
        except ValueError:
            raise ValueError(f"colour {text!r} is not hexadecimal") from None
        return cls(*values)

    def with_alpha(self, a: float) -> Colour:
        return Colour(self.r, self.g, self.b, max(0, min(255, round(float(a)))))

    def mix(self, other: Colour, w: float) -> Colour:
        """``self`` at w=0, ``other`` at w=1."""
        w = min(max(w, 0.0), 1.0)
        return Colour(
            *(
                round(getattr(self, k) + (getattr(other, k) - getattr(self, k)) * w)
                for k in ("r", "g", "b", "a")
            )
        )


# -- the skin (artwork) -------------------------------------------------------------

BODY_SHAPES = ("pebble", "mochi", "puff", "bubble")
TEXTURES = ("smooth", "gloss", "fluff", "stars")
EYE_SHAPES = ("oval", "round", "tall")
CHEEK_STYLES = ("oval", "soft")

# The body must leave room for the highest hop (the renderer's BOUNCE_FRACTION,
# 0.15 of the window height) above it and the ground shadow below it.
MAX_BODY_HEIGHT = 0.76


@dataclass(frozen=True, slots=True)
class BodyShape:
    """Silhouette at rest, as fractions of the window (width, height).

    ``pebble`` is a rounded rectangle with corner radii ``corner_x`` and
    ``corner_y`` (fractions of the body size; 0.5 is fully round).
    ``mochi`` is a dome with a flatter base (``bottom_flatten``), ``bubble``
    an ellipse, ``puff`` an ellipse with ``bumps`` soft scallops.
    """

    kind: str = "pebble"
    width: float = 0.80
    height: float = 0.66
    corner_x: float = 0.46
    corner_y: float = 0.50
    bottom_flatten: float = 0.0  # 0 round base, 0.6 very flat
    bumps: int = 0  # puff only: scallops around the outline
    bump_depth: float = 0.0  # puff only: scallop depth, fraction of the radius

    def __post_init__(self) -> None:
        _choice(self, "kind", BODY_SHAPES)
        _check(
            self,
            {
                "width": (0.5, 0.9),
                "height": (0.45, MAX_BODY_HEIGHT),
                "corner_x": (0.0, 0.5),
                "corner_y": (0.0, 0.5),
                "bottom_flatten": (0.0, 0.6),
                "bump_depth": (0.0, 0.12),
            },
        )
        if isinstance(self.bumps, bool) or not isinstance(self.bumps, int):
            raise ValueError(f"BodyShape.bumps={self.bumps!r} must be an integer")
        if self.kind == "puff" and not 6 <= self.bumps <= 32:
            raise ValueError("a puff needs 6-32 bumps")


@dataclass(frozen=True, slots=True)
class BodyTexture:
    """Procedural surface detail, generated from ``seed`` (never from a file).

    The texture turns with ``Pose.roll``; the face does not. ``sheen`` is a
    ring of colours swept around the body (a pearlescent film); empty for
    none.
    """

    kind: str = "smooth"
    density: int = 0  # number of marks: specks, tufts or stars
    mark_size: float = 0.0  # fraction of the body radius
    opacity: float = 0.0
    seed: int = 0
    sheen: tuple[Colour, ...] = ()
    sheen_opacity: float = 0.0

    def __post_init__(self) -> None:
        _choice(self, "kind", TEXTURES)
        _check(
            self,
            {
                "density": (0, 200),
                "mark_size": (0.0, 0.3),
                "opacity": (0.0, 1.0),
                "sheen_opacity": (0.0, 1.0),
            },
        )
        if self.kind != "smooth" and (self.density == 0 or self.mark_size == 0.0):
            raise ValueError(f"texture {self.kind!r} needs a density and a mark size")
        if self.sheen_opacity > 0 and len(self.sheen) < 2:
            raise ValueError("a sheen needs at least two colours")
        if not all(isinstance(c, Colour) for c in self.sheen):
            raise ValueError("sheen colours must be Colour values")


@dataclass(frozen=True, slots=True)
class Palette:
    body: Colour
    body_light: Colour  # lit side of the body gradient
    body_dark: Colour  # shaded edge of the body gradient
    outline: Colour
    eye: Colour  # eyes, brows and the mouth line
    eye_shine: Colour  # highlight dots in the eyes
    mouth: Colour  # inside of an open mouth
    tongue: Colour
    cheek: Colour  # alpha is the blush strength at blush = 1
    ink: Colour  # accent marks: ? ! z and thought dots
    sparkle: Colour
    sweat: Colour  # sweat drop and tear
    anger: Colour
    shadow: Colour  # ground shadow
    highlight: Colour = Colour(255, 255, 255, 230)  # gloss and rim light

    def __post_init__(self) -> None:
        for f in fields(self):
            if not isinstance(getattr(self, f.name), Colour):
                raise ValueError(f"Palette.{f.name} must be a Colour")


@dataclass(frozen=True, slots=True)
class Lighting:
    """Highlights and shadows.

    The body gradient is lit from (``light_x``, ``light_y``) in body units
    (-0.5 to 0.5 from the centre). ``specular`` draws a gloss highlight,
    ``rim`` a light band inside the lower edge (translucent look),
    ``core_shadow`` darkens the base. The gloss and the texture turn with the
    roll; the base shading stays put unless ``shading_follows_roll`` (the
    classic skin has nothing else that could show the roll).
    """

    light_x: float = -0.2
    light_y: float = -0.25
    light_radius: float = 0.9
    light_stop: float = 0.7  # gradient position of the plain body colour
    specular: float = 0.0
    specular_size: float = 0.0
    rim: float = 0.0
    core_shadow: float = 0.0
    ground_shadow: float = 1.0  # multiplies the palette's shadow alpha
    outline_width: float = 1.0  # multiplies the default outline width; 0 for none
    shading_follows_roll: bool = False

    def __post_init__(self) -> None:
        _check(
            self,
            {
                "light_x": (-0.5, 0.5),
                "light_y": (-0.5, 0.5),
                "light_radius": (0.3, 1.5),
                "light_stop": (0.1, 0.95),
                "specular": (0.0, 1.0),
                "specular_size": (0.0, 0.5),
                "rim": (0.0, 1.0),
                "core_shadow": (0.0, 1.0),
                "ground_shadow": (0.0, 2.0),
                "outline_width": (0.0, 3.0),
            },
        )
        if not isinstance(self.shading_follows_roll, bool):
            raise ValueError("Lighting.shading_follows_roll must be true or false")


@dataclass(frozen=True, slots=True)
class Deformation:
    """How strongly the body follows the pose.

    ``squash_gain`` and ``stretch_gain`` scale the pose's deviation from 1
    (a jelly squashes more than a pebble); ``lift_stretch`` makes the body a
    little taller while it is in the air.
    """

    squash_gain: float = 1.0
    stretch_gain: float = 1.0
    lift_stretch: float = 0.0

    def __post_init__(self) -> None:
        _check(
            self,
            {"squash_gain": (0.0, 2.0), "stretch_gain": (0.0, 2.0), "lift_stretch": (0.0, 1.0)},
        )


@dataclass(frozen=True, slots=True)
class FaceStyle:
    """The skin's drawing style for the face parts (not an expression).

    Sizes are fractions of the body width, heights fractions of the body
    height from its top.
    """

    eye_shape: str = "oval"
    eye_size: float = 0.075
    eye_spacing: float = 0.32  # between eye centres
    eye_height: float = 0.42
    mouth_height: float = 0.60
    rest_mouth: float = 0.0  # mouth shown even at neutral (classic: none)
    cheek_style: str = "oval"
    cheek_size: float = 0.07
    cheek_spacing: float = 0.56  # between cheek centres
    cheek_height: float = 0.58
    line_weight: float = 1.0  # multiplies eye, brow and mouth strokes
    shine: float = 1.0  # eye highlight strength

    def __post_init__(self) -> None:
        _choice(self, "eye_shape", EYE_SHAPES)
        _choice(self, "cheek_style", CHEEK_STYLES)
        _check(
            self,
            {
                "eye_size": (0.04, 0.12),
                "eye_spacing": (0.2, 0.5),
                "eye_height": (0.25, 0.6),
                "mouth_height": (0.45, 0.8),
                "rest_mouth": (0.0, 1.0),
                "cheek_size": (0.0, 0.12),
                "cheek_spacing": (0.3, 0.8),
                "cheek_height": (0.4, 0.8),
                "line_weight": (0.5, 2.0),
                "shine": (0.0, 1.0),
            },
        )
        if self.eye_height >= self.mouth_height:
            raise ValueError("the eyes must sit above the mouth")


RIGS = ("blob", "fold")


@dataclass(frozen=True, slots=True)
class Skin:
    """One complete appearance preset."""

    id: str
    name: str
    shape: BodyShape
    texture: BodyTexture
    palette: Palette
    lighting: Lighting
    deformation: Deformation
    face: FaceStyle
    description: str = ""
    approved: bool = False  # final artwork needs the maintainer's approval
    # Who draws it: "blob" is one body with a face, described by the parts
    # above; "fold" is FOLD, a jointed figure with a painter of her own
    # (``moyena.ui.fold_painter``), for whom they are only a rough outline.
    rig: str = "blob"
    window_scale: float = 1.0  # window height, as a multiple of the configured one
    window_ratio: float = 0.85  # window width over its height

    def __post_init__(self) -> None:
        if not self.id or not self.id.replace("_", "").isalnum() or self.id != self.id.lower():
            raise ValueError(f"skin id {self.id!r} must be lower_snake_case")
        if not self.name:
            raise ValueError("a skin needs a display name")
        _choice(self, "rig", RIGS)
        _check(self, {"window_scale": (0.5, 2.0), "window_ratio": (0.5, 1.5)})
        parts = {
            "shape": BodyShape,
            "texture": BodyTexture,
            "palette": Palette,
            "lighting": Lighting,
            "deformation": Deformation,
            "face": FaceStyle,
        }
        for key, kind in parts.items():
            if not isinstance(getattr(self, key), kind):
                raise ValueError(f"Skin.{key} must be a {kind.__name__}")


# -- the face (expression) ----------------------------------------------------------

# Small accent symbols drawn next to the head. They make an expression readable
# at desktop size, where a 2 px brow change alone is easy to miss.
MARKS = ("none", "sparkle", "exclaim", "question", "dots", "zz", "anger", "sweat", "tear", "note")

_FACE_RANGES: dict[str, tuple[float, float]] = {
    "eye_open": (0.0, 1.0),
    "eye_smile": (0.0, 1.0),
    "eye_scale": (0.5, 1.6),
    "gaze_x": (-1.0, 1.0),
    "gaze_y": (-1.0, 1.0),
    "lid_tilt": (-1.0, 1.0),
    "wink": (-1.0, 1.0),
    "eye_asymmetry": (-1.0, 1.0),
    "sparkle": (0.0, 1.0),
    "closed_curve": (-1.0, 1.0),
    "brows": (0.0, 1.0),
    "brow_tilt": (-1.0, 1.0),
    "brow_raise": (-1.0, 1.0),
    "brow_asymmetry": (-1.0, 1.0),
    "mouth_size": (0.0, 1.0),
    "mouth_width": (0.04, 0.4),
    "mouth_curve": (-1.0, 1.0),
    "mouth_open": (0.0, 1.0),
    "mouth_wave": (0.0, 1.0),
    "mouth_tilt": (-1.0, 1.0),
    "mouth_shift": (-1.0, 1.0),
    "tongue": (0.0, 1.0),
    "blush": (0.0, 2.0),
    "mark_strength": (0.0, 1.0),
}


@dataclass(frozen=True, slots=True)
class Face:
    """Expression parameters. Every value is continuous so two faces can be
    blended; only ``mark`` is discrete (it cross-fades).

    Signs: ``gaze_x`` > 0 looks right, ``gaze_y`` > 0 looks down.
    ``lid_tilt`` and ``brow_tilt`` > 0 slope down towards the middle (cross),
    < 0 up towards the middle (worried). ``wink`` > 0 closes the right eye,
    < 0 the left. ``eye_asymmetry`` > 0 makes the right eye bigger.
    ``closed_curve`` is the shape of a closed eye: -1 an arch (^), 0 a line,
    1 a bowl (sleep). ``mouth_curve`` > 0 smiles, < 0 frowns.
    """

    eye_open: float = 1.0
    eye_smile: float = 0.0
    eye_scale: float = 1.0
    gaze_x: float = 0.0
    gaze_y: float = 0.0
    lid_tilt: float = 0.0
    wink: float = 0.0
    eye_asymmetry: float = 0.0
    sparkle: float = 0.0
    closed_curve: float = 0.0
    brows: float = 0.0  # visibility
    brow_tilt: float = 0.0
    brow_raise: float = 0.0
    brow_asymmetry: float = 0.0  # > 0 raises the right brow
    mouth_size: float = 0.0  # visibility; 0 hides the mouth (the classic rest face)
    mouth_width: float = 0.12
    mouth_curve: float = 0.35
    mouth_open: float = 0.0
    mouth_wave: float = 0.0
    mouth_tilt: float = 0.0  # > 0 raises the right corner
    mouth_shift: float = 0.0  # sideways
    tongue: float = 0.0
    blush: float = 1.0
    mark: str = "none"
    mark_strength: float = 1.0

    def __post_init__(self) -> None:
        _check(self, _FACE_RANGES)
        _choice(self, "mark", MARKS)


_NUMERIC = tuple(_FACE_RANGES)


def blend_faces(a: Face, b: Face, w: float) -> Face:
    """Face between ``a`` (w=0) and ``b`` (w=1); ``w`` is used as given (the
    caller eases it). The accent mark fades out over the first half and the
    new one fades in over the second, so it never pops."""
    if w <= 0.0:
        return a
    if w >= 1.0:
        return b
    values = {k: getattr(a, k) + (getattr(b, k) - getattr(a, k)) * w for k in _NUMERIC}
    if a.mark == b.mark:
        mark = b.mark
    elif w < 0.5:
        mark = a.mark
        values["mark_strength"] = a.mark_strength * (1.0 - 2.0 * w)
    else:
        mark = b.mark
        values["mark_strength"] = b.mark_strength * (2.0 * w - 1.0)
    return Face(mark=mark, **values)
