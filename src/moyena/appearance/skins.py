"""Appearance presets (skins). No Qt.

``classic`` is the Phase 1-4 green pebble and stays the fallback (unknown
ids, the renderer's default). FOLD is the character a new config starts with;
Jelly Mochi, who had that place before, is an approved alternative. The other
two are procedural prototypes, used only when chosen in the config or menu.
All are drawn only from gradients, paths and seeded noise generated here (FOLD
after the maintainer's own reference drawing): no downloaded or third-party
artwork.
"""

from __future__ import annotations

import logging

from moyena.appearance.schema import (
    BodyShape,
    BodyTexture,
    Colour,
    Deformation,
    FaceStyle,
    Lighting,
    Palette,
    Skin,
)

log = logging.getLogger(__name__)

__all__ = ["BLOBS", "DEFAULT_SKIN", "PREFERRED_SKIN", "SKINS", "skin_named"]

DEFAULT_SKIN = "classic"  # the fallback: unknown ids and the renderer default
# What a new config starts with: FOLD, the maintainer's choice of 24 December
# 2026 (before her Jelly Mochi). A saved choice is never changed.
PREFERRED_SKIN = "fold"

_INK = Colour(40, 70, 66)
_SPARKLE = Colour(255, 196, 60)
_SWEAT = Colour(110, 180, 240, 230)
_ANGER = Colour(226, 70, 80)

CLASSIC = Skin(
    id="classic",
    name="Classic",
    description="The Phase 1-4 green pebble. The fallback.",
    approved=True,  # the existing placeholder, already in use
    shape=BodyShape(),
    texture=BodyTexture(),
    palette=Palette(
        body=Colour(126, 200, 180),
        body_light=Colour(149, 236, 212),  # QColor(body).lighter(118), as before
        body_dark=Colour(70, 140, 128),
        outline=Colour(40, 70, 66),
        eye=Colour(30, 40, 45),
        eye_shine=Colour(255, 255, 255, 220),
        mouth=Colour(120, 50, 60),
        tongue=Colour(240, 120, 140),
        cheek=Colour(240, 140, 150, 150),
        ink=_INK,
        sparkle=_SPARKLE,
        sweat=_SWEAT,
        anger=_ANGER,
        shadow=Colour(0, 0, 0, 60),
    ),
    lighting=Lighting(shading_follows_roll=True),
    deformation=Deformation(),
    face=FaceStyle(),
)

JELLY_MOCHI = Skin(
    id="jelly_mochi",
    name="Jelly Mochi",
    description="Glossy mint-green jelly with a soft, flat-bottomed mochi shape.",
    approved=True,  # the maintainer's preferred appearance, 9 December 2026
    shape=BodyShape(kind="mochi", width=0.84, height=0.64, bottom_flatten=0.35),
    texture=BodyTexture(
        kind="gloss", density=14, mark_size=0.035, opacity=0.35, seed=11
    ),  # a few tiny bubbles suspended in the jelly
    palette=Palette(
        body=Colour(140, 226, 192),
        body_light=Colour(212, 252, 232),
        body_dark=Colour(66, 166, 136),
        outline=Colour(46, 124, 102),
        eye=Colour(28, 52, 50),
        eye_shine=Colour(255, 255, 255, 240),
        mouth=Colour(150, 60, 72),
        tongue=Colour(250, 130, 150),
        cheek=Colour(255, 140, 160, 150),
        ink=Colour(36, 96, 80),
        sparkle=_SPARKLE,
        sweat=_SWEAT,
        anger=_ANGER,
        shadow=Colour(20, 90, 70, 70),
        highlight=Colour(255, 255, 255, 235),
    ),
    lighting=Lighting(
        light_x=-0.15,
        light_y=-0.3,
        light_radius=0.85,
        light_stop=0.62,
        specular=0.9,
        specular_size=0.22,
        rim=0.55,
        core_shadow=0.0,
        outline_width=0.85,
    ),
    deformation=Deformation(squash_gain=1.35, stretch_gain=1.2, lift_stretch=0.35),
    face=FaceStyle(
        eye_shape="round",
        eye_size=0.07,
        eye_spacing=0.36,
        eye_height=0.5,
        mouth_height=0.66,
        rest_mouth=0.6,
        cheek_spacing=0.62,
        cheek_height=0.64,
    ),
)

FLUFFY_PUFF = Skin(
    id="fluffy_puff",
    name="Fluffy Puff",
    description="A soft pastel puff with a scalloped, fluffy edge and no hard outline.",
    shape=BodyShape(kind="puff", width=0.82, height=0.66, bumps=15, bump_depth=0.05),
    texture=BodyTexture(kind="fluff", density=40, mark_size=0.12, opacity=0.55, seed=23),
    palette=Palette(
        body=Colour(248, 206, 222),
        body_light=Colour(255, 240, 246),
        body_dark=Colour(214, 168, 206),
        outline=Colour(190, 136, 176, 170),
        eye=Colour(72, 44, 70),
        eye_shine=Colour(255, 255, 255, 230),
        mouth=Colour(150, 64, 96),
        tongue=Colour(255, 128, 160),
        cheek=Colour(255, 120, 160, 170),
        ink=Colour(120, 80, 120),
        sparkle=Colour(255, 190, 90),
        sweat=Colour(120, 176, 240, 230),
        anger=Colour(230, 80, 110),
        shadow=Colour(120, 60, 110, 55),
        highlight=Colour(255, 255, 255, 200),
    ),
    lighting=Lighting(
        light_x=-0.1,
        light_y=-0.3,
        light_radius=1.0,
        light_stop=0.6,
        specular=0.0,
        rim=0.0,
        core_shadow=0.25,
        outline_width=0.8,
    ),
    deformation=Deformation(squash_gain=1.15, stretch_gain=1.0),
    face=FaceStyle(
        eye_shape="tall",
        eye_size=0.07,
        eye_spacing=0.34,
        eye_height=0.46,
        mouth_height=0.63,
        rest_mouth=0.6,
        cheek_style="soft",
        cheek_size=0.085,
        cheek_spacing=0.6,
        cheek_height=0.6,
    ),
)

COSMIC_BUBBLE = Skin(
    id="cosmic_bubble",
    name="Cosmic Bubble",
    description="A pearlescent bubble: a swirling pastel film with a few tiny stars inside.",
    shape=BodyShape(kind="bubble", width=0.8, height=0.68),
    texture=BodyTexture(
        kind="stars",
        density=9,
        mark_size=0.06,
        opacity=0.95,
        seed=7,
        sheen=(
            Colour(255, 196, 236),
            Colour(196, 236, 255),
            Colour(206, 255, 226),
            Colour(255, 236, 196),
            Colour(222, 200, 255),
        ),
        sheen_opacity=0.55,
    ),
    palette=Palette(
        body=Colour(178, 190, 250),
        body_light=Colour(240, 236, 255),
        body_dark=Colour(118, 118, 206),
        outline=Colour(92, 86, 170),
        eye=Colour(34, 30, 78),
        eye_shine=Colour(255, 255, 255, 245),
        mouth=Colour(110, 50, 100),
        tongue=Colour(250, 130, 170),
        cheek=Colour(255, 130, 190, 140),
        ink=Colour(70, 64, 150),
        sparkle=Colour(255, 214, 90),
        sweat=Colour(120, 200, 250, 230),
        anger=_ANGER,
        shadow=Colour(40, 30, 110, 60),
        highlight=Colour(255, 255, 255, 240),
    ),
    lighting=Lighting(
        light_x=-0.2,
        light_y=-0.28,
        light_radius=0.95,
        light_stop=0.7,
        specular=0.85,
        specular_size=0.2,
        rim=0.6,
        outline_width=0.75,
    ),
    deformation=Deformation(squash_gain=1.1, stretch_gain=1.1, lift_stretch=0.2),
    face=FaceStyle(
        eye_shape="round",
        eye_size=0.072,
        eye_spacing=0.34,
        eye_height=0.46,
        mouth_height=0.63,
        rest_mouth=0.6,
        cheek_spacing=0.6,
        cheek_height=0.61,
    ),
)

# Drawn by her own painter in her own colours (``moyena.ui.fold_painter``). The
# values here are what the rest of the app may ask of any skin: a name, an
# outline, a window size, a few colours close to hers.
FOLD = Skin(
    id="fold",
    name="FOLD",
    description="A small paper-cut companion with a cream face, a sage fold and a copper button.",
    approved=True,  # the maintainer's primary character, 24 December 2026
    rig="fold",
    window_scale=1.25,  # she is slimmer than a blob: as tall, not as wide
    window_ratio=0.92,
    shape=BodyShape(width=0.545, height=0.75),
    texture=BodyTexture(),
    palette=Palette(
        body=Colour(71, 63, 59),
        body_light=Colour(250, 232, 205),
        body_dark=Colour(57, 47, 41),
        outline=Colour(57, 47, 41),
        eye=Colour(48, 41, 35),
        eye_shine=Colour(255, 255, 255, 0),
        mouth=Colour(120, 50, 60),
        tongue=Colour(207, 130, 65),
        cheek=Colour(207, 130, 65, 90),
        ink=Colour(48, 41, 35),
        sparkle=Colour(207, 130, 65),
        sweat=_SWEAT,
        anger=_ANGER,
        shadow=Colour(77, 50, 37, 60),
    ),
    lighting=Lighting(),
    deformation=Deformation(),
    face=FaceStyle(),
)

SKINS: dict[str, Skin] = {s.id: s for s in (FOLD, JELLY_MOCHI, CLASSIC, FLUFFY_PUFF, COSMIC_BUBBLE)}
# The skins that are one body with a face on it, drawn from their parts.
BLOBS = tuple(s.id for s in SKINS.values() if s.rig == "blob")


def skin_named(name: object) -> Skin:
    """The skin called ``name``; unknown or invalid names give the classic
    skin, with a warning in the log."""
    if isinstance(name, str) and name in SKINS:
        return SKINS[name]
    log.warning("Unknown skin %r; using %r", name, DEFAULT_SKIN)
    return SKINS[DEFAULT_SKIN]
