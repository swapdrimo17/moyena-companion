"""The activity props: drawn, alive, inside the window, and cheap.

Everything is drawn into an offscreen image larger than the window, so that a
pixel outside the window is seen rather than clipped.
"""

from __future__ import annotations

import itertools
import time

import pytest
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from moyena.app import create_qt_app
from moyena.appearance.skins import BLOBS, SKINS
from moyena.character.pose import Pose
from moyena.ui.overlay import WIDTH_RATIO
from moyena.ui.props import PROP_IDS, draw_prop
from moyena.ui.renderer import CharacterRenderer

HEIGHT = 120.0
WIDTH = round(HEIGHT * WIDTH_RATIO)
MARGIN = 40
PROPS = sorted(PROP_IDS)
REST = Pose(0.0, 1.0, "open")
JELLY = SKINS["jelly_mochi"]


@pytest.fixture(scope="module", autouse=True)
def qt() -> QApplication:
    return create_qt_app([])


def body_of(skin: str = "jelly_mochi", pose: Pose = REST) -> QRectF:
    return CharacterRenderer(SKINS[skin])._body(WIDTH, HEIGHT, pose)


def render(
    prop: str,
    *,
    progress: float = 0.5,
    t: float = 7.3,
    body: QRectF | None = None,
    mirrored: bool = False,
    look: float = 0.0,
    layers: tuple[str, ...] = ("back", "front"),
    mitt: QColor | None = None,
) -> QImage:
    """Both layers at 1x, the window ``MARGIN`` pixels in from every edge."""
    size = (round(WIDTH) + 2 * MARGIN, round(HEIGHT) + 2 * MARGIN)
    image = QImage(*size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    painter.translate(MARGIN, MARGIN)
    for layer in layers:
        draw_prop(
            painter,
            prop,
            body=body if body is not None else body_of(),
            width=WIDTH,
            height=HEIGHT,
            progress=progress,
            t=t,
            mirrored=mirrored,
            look=look,
            layer=layer,
            mitt=mitt,
        )
    painter.end()
    return image


def alphas(image: QImage) -> list[bytes]:
    """The alpha channel, one ``bytes`` per row."""
    alpha = image.convertToFormat(QImage.Format.Format_Alpha8)
    data, stride = bytes(alpha.constBits()), alpha.bytesPerLine()
    return [data[y * stride : y * stride + alpha.width()] for y in range(alpha.height())]


def painted(image: QImage) -> int:
    return sum(len(row) - row.count(0) for row in alphas(image))


def outside(image: QImage) -> int:
    """Clearly visible pixels outside the window."""
    rows = alphas(image)
    count = 0
    for y, row in enumerate(rows):
        inside = MARGIN <= y < MARGIN + HEIGHT
        part = row[:MARGIN] + row[MARGIN + round(WIDTH) :] if inside else row
        count += sum(a > 24 for a in part)
    return count


def side_weight(image: QImage) -> float:
    """Mean column of the painted pixels, relative to the window's middle."""
    total = weighted = 0
    for row in alphas(image):
        for x, a in enumerate(row):
            total += a
            weighted += a * x
    return weighted / total - image.width() / 2.0


def test_the_catalogue_is_the_agreed_one() -> None:
    assert PROPS == [
        "ball",
        "book",
        "bubbles",
        "clock",
        "handheld",
        "headphones",
        "laptop",
        "newspaper",
        "nightcap",
        "paper_plane",
        "phone_chat",
        "plant",
        "popcorn",
        "sketch",
        "tea",
        "telescope",
    ]


@pytest.mark.parametrize("prop", PROPS)
def test_every_prop_is_seen_mid_clip(prop: str) -> None:
    for progress, t in ((0.3, 4.1), (0.5, 7.3), (0.7, 11.9)):
        assert painted(render(prop, progress=progress, t=t)) > 150


@pytest.mark.parametrize("prop", PROPS)
def test_nothing_is_drawn_at_either_end_and_it_fades_between(prop: str) -> None:
    for progress in (-0.1, 0.0, 1.0, 1.1, float("nan")):
        assert painted(render(prop, progress=progress)) == 0
    # The first and last frames are still nearly invisible: no pop.
    for progress in (0.001, 0.999):
        assert max(max(row) for row in alphas(render(prop, progress=progress))) < 12


@pytest.mark.parametrize("prop", PROPS)
def test_every_prop_stays_inside_the_window(prop: str) -> None:
    bodies = [body_of(skin) for skin in BLOBS]
    bodies += [
        body_of(pose=pose)
        for pose in (
            Pose(0.0, 1.03, "open"),
            Pose(0.0, 0.97, "open"),
            Pose(0.04, 0.98, "open"),
        )
    ]
    # Moments spread over the clip and, by an uneven step, over every loop.
    moments = [(0.02 + 0.96 * i / 40.0, 1.7 + 0.617 * i) for i in range(41)]
    for (i, (progress, t)), look in zip(
        enumerate(moments), itertools.cycle((0.0, 0.6, -0.6, 1.0, -1.0)), strict=False
    ):
        image = render(
            prop,
            progress=progress,
            t=t,
            body=bodies[i % len(bodies)],
            look=look,
            mirrored=i % 4 == 3,
        )
        assert outside(image) == 0, (progress, t, look, i % len(bodies))


def test_unknown_ids_and_layers_draw_nothing() -> None:
    assert painted(render("trombone")) == 0
    assert painted(render("tea", layers=("middle",))) == 0
    assert painted(render("tea", layers=("back",))) == 0
    assert painted(render("tea", body=QRectF())) == 0


def test_the_plane_flies_behind_her_and_in_front_of_her() -> None:
    seen = {
        layer: [painted(render("paper_plane", t=0.3 * i, layers=(layer,))) for i in range(16)]
        for layer in ("back", "front")
    }
    for layer in seen.values():
        assert max(layer) > 80 and min(layer) == 0


@pytest.mark.parametrize("prop", PROPS)
def test_mirrored_swaps_the_side(prop: str) -> None:
    plain, mirrored = render(prop), render(prop, mirrored=True)
    assert painted(mirrored) > 150
    assert side_weight(mirrored) == pytest.approx(-side_weight(plain), abs=1.5)


@pytest.mark.parametrize("prop", PROPS)
def test_a_frame_depends_only_on_its_arguments(prop: str) -> None:
    first = render(prop, t=5.25)
    render(prop, t=9.0, progress=0.8, mirrored=True)
    assert render(prop, t=5.25) == first


@pytest.mark.parametrize("prop", PROPS)
def test_every_prop_moves_without_a_jump(prop: str) -> None:
    """Alive, and with no seam: over several loops a 60th of a second never
    changes more than a small share of the picture's total alpha."""

    def weight(t: float) -> int:
        image = render(prop, t=t)
        return sum(sum(row) for row in alphas(image))

    assert len({bytes(render(prop, t=t).constBits()) for t in (3.0, 3.31, 3.77, 4.4)}) == 4
    weights = [weight(20.0 + i / 60.0) for i in range(0, 400)]
    worst = max(abs(b - a) for a, b in itertools.pairwise(weights))
    assert worst < 0.12 * max(weights)


@pytest.mark.parametrize("skin", sorted(BLOBS))
@pytest.mark.parametrize("prop", sorted(PROP_IDS - {"telescope"}))
def test_her_eyes_stay_free(prop: str, skin: str) -> None:
    """The middle of each eye is never covered, wherever she looks. (The
    telescope is held to one eye; the other one stays free, see below.)"""
    face = SKINS[skin].face
    for i in range(24):
        look = (-0.5, 0.0, 0.5)[i % 3]
        body = body_of(skin)
        image = render(prop, t=2.0 + 0.41 * i, progress=0.1 + 0.8 * i / 24.0, look=look)
        for side in (-1.0, 1.0):
            x = body.center().x() + body.width() * (
                side * face.eye_spacing / 2.0 + look * (0.035 + face.eye_size * 1.1)
            )
            y = body.top() + body.height() * face.eye_height
            assert image.pixelColor(round(MARGIN + x), round(MARGIN + y)).alpha() < 40


def test_the_telescope_covers_one_eye_only() -> None:
    body, face = body_of(), JELLY.face
    image = render("telescope", look=0.4)
    y = round(MARGIN + body.top() + body.height() * face.eye_height)
    shift = 0.4 * (0.035 + face.eye_size * 1.1)
    covered = [
        image.pixelColor(
            round(
                MARGIN + body.center().x() + body.width() * (side * face.eye_spacing / 2 + shift)
            ),
            y,
        ).alpha()
        for side in (-1.0, 1.0)
    ]
    assert covered == [0, 255]


def test_mitts_take_the_colour_they_are_given() -> None:
    red = QColor(200, 30, 40)
    assert render("newspaper", mitt=red) != render("newspaper")
    assert render("ball", mitt=red) == render("ball")  # nothing is held


def test_the_painter_is_left_as_it_was() -> None:
    image = QImage(200, 200, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    painter.translate(3.0, 4.0)
    painter.setOpacity(0.5)
    before = painter.transform()
    for prop in PROPS:
        draw_prop(
            painter,
            prop,
            body=body_of(),
            width=WIDTH,
            height=HEIGHT,
            progress=0.5,
            t=1.0,
            mirrored=True,
            look=0.0,
            layer="front",
        )
    assert painter.transform() == before
    assert painter.opacity() == pytest.approx(0.5, abs=0.01)
    painter.end()


def test_a_dimmed_painter_dims_the_prop() -> None:
    """The renderer fades an interrupted prop through the painter's opacity."""
    image = QImage(round(WIDTH), round(HEIGHT), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    painter.setOpacity(0.25)
    draw_prop(
        painter,
        "laptop",
        body=body_of(),
        width=WIDTH,
        height=HEIGHT,
        progress=0.5,
        t=1.0,
        mirrored=False,
        look=0.0,
        layer="front",
    )
    painter.end()
    lid = body_of().center() + QPointF(-12.0, 22.0)
    assert 40 < image.pixelColor(lid.toPoint()).alpha() < 130


def test_drawing_is_cheap() -> None:
    """Both layers at 2x. About 0.3 ms here; the bound is generous because
    the machine is shared."""
    image = QImage(round(WIDTH) * 2, round(HEIGHT) * 2, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(2.0)
    painter = QPainter(image)
    body = body_of()
    slowest = 0.0
    for prop in PROPS:
        spent = []
        for i in range(60):
            start = time.perf_counter()
            for layer in ("back", "front"):
                draw_prop(
                    painter,
                    prop,
                    body=body,
                    width=WIDTH,
                    height=HEIGHT,
                    progress=0.1 + 0.8 * i / 60.0,
                    t=0.13 * i,
                    mirrored=False,
                    look=0.0,
                    layer=layer,
                )
            spent.append(time.perf_counter() - start)
        slowest = max(slowest, sorted(spent)[len(spent) // 2])
    painter.end()
    assert slowest < 0.004
