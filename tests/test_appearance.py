"""Phase 5A: the appearance schema, skins, expressions, blending and blinking.

No Qt here: everything in ``moyena.appearance`` is renderer-independent.
Clocks are explicit numbers and the blinker is seeded.
"""

from __future__ import annotations

import ast
import itertools
import logging
import subprocess
import sys
from dataclasses import fields, replace
from pathlib import Path

import pytest

from moyena.appearance.expressions import (
    ACTIVITY_EXPRESSIONS,
    BEHAVIOUR_EXPRESSIONS,
    BLINK_SECONDS,
    EXPRESSION_BLEND_SECONDS,
    FACES,
    STATE_EXPRESSIONS,
    Blinker,
    Expression,
    ExpressionBlender,
    apply_pose_eyes,
    blink_closure,
    expression_for,
)
from moyena.appearance.schema import (
    BodyShape,
    BodyTexture,
    Colour,
    Face,
    FaceStyle,
    Lighting,
    Skin,
    blend_faces,
)
from moyena.appearance.skins import BLOBS, DEFAULT_SKIN, SKINS, skin_named
from moyena.character.behaviours import CATALOGUE
from moyena.core.events import CharacterState as S

E = Expression
SRC = Path(__file__).parents[1] / "src" / "moyena"
NUMERIC = [f.name for f in fields(Face) if f.name != "mark"]


# -- schema validation ----------------------------------------------------------------


def test_colour_validation_and_hex() -> None:
    assert Colour.hex("#7ec8b4") == Colour(126, 200, 180)
    assert Colour.hex("ff000080") == Colour(255, 0, 0, 128)
    for bad in ("#12345", "#gggggg", ""):
        with pytest.raises(ValueError):
            Colour.hex(bad)
    for args in ((256, 0, 0), (0, -1, 0), (0, 0, 0, 300)):
        with pytest.raises(ValueError):
            Colour(*args)
    with pytest.raises(ValueError):
        Colour(1.5, 0, 0)  # type: ignore[arg-type]
    assert Colour(0, 0, 0).mix(Colour(200, 100, 50), 0.5) == Colour(100, 50, 25)
    assert Colour(1, 2, 3, 200).with_alpha(999).a == 255


@pytest.mark.parametrize(
    "build",
    [
        lambda: BodyShape(kind="cube"),
        lambda: BodyShape(height=0.9),  # no room left for the hop
        lambda: BodyShape(kind="puff", bumps=2, bump_depth=0.05),
        lambda: BodyShape(width=float("nan")),
        lambda: BodyTexture(kind="stars"),  # stars need a density and a size
        lambda: BodyTexture(sheen=(Colour(1, 1, 1),), sheen_opacity=0.5),
        lambda: Lighting(specular=1.5),
        lambda: Lighting(outline_width=True),
        lambda: FaceStyle(eye_shape="square"),
        lambda: FaceStyle(eye_height=0.7, mouth_height=0.6),
        lambda: Face(eye_open=1.2),
        lambda: Face(mark="heart"),
        lambda: Face(blush=-0.1),
        lambda: replace(SKINS["classic"], id="Bad Id"),
        lambda: replace(SKINS["classic"], name=""),
        lambda: replace(SKINS["classic"], shape=BodyTexture()),  # type: ignore[arg-type]
    ],
)
def test_invalid_appearance_values_are_refused(build: object) -> None:
    with pytest.raises(ValueError):
        build()  # type: ignore[operator]


def test_the_skins_are_valid_and_classic_is_the_default() -> None:
    assert list(SKINS) == ["fold", "jelly_mochi", "classic", "fluffy_puff", "cosmic_bubble"]
    assert BLOBS == ("jelly_mochi", "classic", "fluffy_puff", "cosmic_bubble")
    assert DEFAULT_SKIN == "classic"
    for skin_id, skin in SKINS.items():
        assert isinstance(skin, Skin) and skin.id == skin_id and skin.name and skin.description
    # Artwork is not final until the maintainer approves it.
    assert [s.id for s in SKINS.values() if s.approved] == ["fold", "jelly_mochi", "classic"]


def test_classic_skin_keeps_the_phase_4_look() -> None:
    c = SKINS["classic"]
    assert c.shape == BodyShape() and (c.shape.width, c.shape.height) == (0.80, 0.66)
    assert c.palette.body == Colour(126, 200, 180) and c.palette.cheek == Colour(240, 140, 150, 150)
    assert c.face.rest_mouth == 0.0  # no mouth at rest, as before
    assert c.texture.kind == "smooth" and c.lighting.specular == 0.0


def test_unknown_skin_falls_back_to_classic_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert skin_named("cosmic_bubble") is SKINS["cosmic_bubble"]
    with caplog.at_level(logging.WARNING):
        for bad in ("glitter", "", None, 3):
            assert skin_named(bad) is SKINS["classic"]
    assert caplog.text.count("Unknown skin") == 4


def test_expressions_are_not_baked_into_skins() -> None:
    """A skin carries no expression parameters (the palette only has colours,
    some named after the face part they paint), and a face no artwork."""
    face_fields = {f.name for f in fields(Face)}
    for skin in SKINS.values():
        for part in (skin.shape, skin.texture, skin.lighting, skin.face, skin.deformation):
            assert not {f.name for f in fields(part)} & face_fields, type(part).__name__
        assert all(isinstance(getattr(skin.palette, f.name), Colour) for f in fields(skin.palette))
    assert all(isinstance(getattr(Face(), k), float | int) for k in NUMERIC)


# -- the twelve expressions -----------------------------------------------------------


def test_all_twelve_expressions_have_a_face() -> None:
    assert [e.value for e in Expression] == [
        "neutral", "happy", "excited", "curious", "confused", "thinking",
        "surprised", "sleepy", "playful", "concerned", "annoyed", "sad",
    ]  # fmt: skip
    assert set(FACES) == set(Expression)
    assert FACES[E.NEUTRAL] == Face()  # the Phase 1-4 face


def _differences(a: Face, b: Face) -> int:
    changed = sum(abs(getattr(a, k) - getattr(b, k)) >= 0.2 for k in NUMERIC)
    return int(changed) + (a.mark != b.mark)


def test_expressions_differ_in_several_features() -> None:
    """Small faces need redundancy: each expression changes at least three
    features from neutral and at least three from every other expression."""
    for e in Expression:
        if e is not E.NEUTRAL:
            assert _differences(FACES[e], FACES[E.NEUTRAL]) >= 3, e
    for a, b in itertools.combinations(Expression, 2):
        assert _differences(FACES[a], FACES[b]) >= 3, (a, b)


def test_blend_endpoints_midpoint_and_mark_cross_fade() -> None:
    a, b = FACES[E.SURPRISED], FACES[E.SAD]
    assert blend_faces(a, b, 0.0) == a
    assert blend_faces(a, b, 1.0) == b
    mid = blend_faces(a, b, 0.5)
    assert mid.eye_scale == pytest.approx((a.eye_scale + b.eye_scale) / 2)
    strengths = []
    for i in range(101):
        f = blend_faces(a, b, i / 100)
        strengths.append(f.mark_strength if f.mark == b.mark else -f.mark_strength)
    # The old mark fades to nothing, then the new one fades in: no pop.
    assert all(abs(y - x) <= 0.021 for x, y in itertools.pairwise(strengths))
    assert strengths[0] == -1.0 and strengths[-1] == 1.0


def test_expression_blender_eases_and_restarts_from_the_shown_face() -> None:
    blender = ExpressionBlender()
    neutral, happy = FACES[E.NEUTRAL], FACES[E.HAPPY]
    assert blender.face(E.NEUTRAL, 10.0) == neutral  # nothing shown yet: no blend
    first = blender.face(E.HAPPY, 10.0)
    assert first == neutral
    half = blender.face(E.HAPPY, 10.0 + EXPRESSION_BLEND_SECONDS / 2)
    assert neutral.eye_smile < half.eye_smile < happy.eye_smile
    assert blender.remaining(10.0 + EXPRESSION_BLEND_SECONDS / 2) == pytest.approx(
        EXPRESSION_BLEND_SECONDS / 2
    )
    # Switch half-way: the next blend starts from what is on screen.
    after = blender.face(E.SAD, 10.0 + EXPRESSION_BLEND_SECONDS / 2)
    assert after == half
    assert blender.face(E.SAD, 11.0) == FACES[E.SAD]
    assert blender.remaining(11.0) == 0.0
    with pytest.raises(ValueError):
        ExpressionBlender(0.0)
    with pytest.raises(ValueError):
        ExpressionBlender(faces={E.NEUTRAL: Face()})


def test_expression_changes_are_smooth_frame_to_frame() -> None:
    blender = ExpressionBlender()
    t, frames = 0.0, []
    for target in (E.NEUTRAL, E.EXCITED, E.ANNOYED, E.SLEEPY):
        for _ in range(30):
            frames.append(blender.face(target, t))
            t += 1 / 60
    for a, b in itertools.pairwise(frames):
        assert max(abs(getattr(a, k) - getattr(b, k)) for k in NUMERIC) < 0.5


# -- behaviour -> expression ----------------------------------------------------------


def test_every_ambient_behaviour_and_state_has_an_expression() -> None:
    # One face for a short clip, or a series of them for a long activity; never both.
    assert not BEHAVIOUR_EXPRESSIONS.keys() & ACTIVITY_EXPRESSIONS.keys()
    assert BEHAVIOUR_EXPRESSIONS.keys() | ACTIVITY_EXPRESSIONS.keys() == {b.id for b in CATALOGUE}
    assert set(STATE_EXPRESSIONS) == set(S)


@pytest.mark.parametrize(
    ("state", "behaviour", "progress", "since", "expected"),
    [
        (S.IDLE, "hop", 0.3, 0.0, E.EXCITED),
        (S.IDLE, "look_around", 0.3, 0.0, E.CURIOUS),
        (S.IDLE, "doze", 0.5, 0.0, E.SLEEPY),
        (S.IDLE, "breathe", 0.5, 0.0, E.NEUTRAL),
        (S.IDLE, "blink", 0.5, 0.0, E.NEUTRAL),
        (S.IDLE, None, 0.0, 0.0, E.NEUTRAL),
        (S.IDLE, "stretch", 0.5, 0.0, E.HAPPY),
        (S.IDLE, "fidget", 0.5, 0.0, E.PLAYFUL),
        (S.IDLE, "arrive", 0.5, 0.0, E.HAPPY),
        (S.IDLE, "something_new", 0.5, 0.0, E.NEUTRAL),
        (S.REACTING, None, 0.1, 0.0, E.SURPRISED),
        (S.REACTING, None, 0.6, 0.0, E.PLAYFUL),
        (S.DRAGGING, None, 0.0, 0.2, E.SURPRISED),
        (S.DRAGGING, None, 0.0, 2.0, E.PLAYFUL),
        (S.GREETING, None, 0.3, 0.0, E.HAPPY),
        (S.SUGGESTING_BREAK, None, 0.0, 10.0, E.CONCERNED),
        (S.SLEEPING, None, 0.0, 0.0, E.SLEEPY),
    ],
)
def test_behaviour_to_expression_mapping(
    state: S, behaviour: str | None, progress: float, since: float, expected: Expression
) -> None:
    assert expression_for(state, behaviour, progress, since) is expected


def test_pose_eye_styles_fold_into_the_face() -> None:
    neutral = FACES[E.NEUTRAL]
    assert apply_pose_eyes(neutral, "open", E.NEUTRAL) == neutral
    assert apply_pose_eyes(neutral, "closed", E.NEUTRAL) == neutral  # the lid layer closes it
    assert apply_pose_eyes(neutral, "happy", E.NEUTRAL).eye_smile == 1.0
    excited = FACES[E.EXCITED]
    assert apply_pose_eyes(excited, "happy", E.EXCITED) == excited  # the expression wins
    sleep = apply_pose_eyes(FACES[E.SLEEPY], "sleep", E.SLEEPY)
    assert sleep.closed_curve == 1.0 and sleep.mark == "zz"
    assert apply_pose_eyes(neutral, "wide", E.NEUTRAL).eye_scale >= 1.25


# -- blinking -------------------------------------------------------------------------


def _blinks(blinker: Blinker, seconds: float, step: float = 1 / 60) -> list[float]:
    """Start times of blinks seen when sampling every ``step`` seconds."""
    starts, closed, t = [], False, 0.0
    while t < seconds:
        c = blinker.closure(t)
        assert 0.0 <= c <= 1.0
        if c > 0.5 and not closed:
            starts.append(t)
        closed = c > 0.5
        t += step
    return starts


def test_blink_profile_closes_fast_and_opens_slower() -> None:
    assert blink_closure(0.0) == blink_closure(1.0) == 0.0
    assert blink_closure(0.4) == pytest.approx(1.0)
    assert blink_closure(0.2) == pytest.approx(0.5)
    assert blink_closure(0.7) == pytest.approx(0.5)


def test_blinker_is_deterministic_and_keeps_its_rhythm() -> None:
    a, b = _blinks(Blinker(seed=4), 120.0), _blinks(Blinker(seed=4), 120.0)
    assert a == b and len(a) >= 15
    assert _blinks(Blinker(seed=5), 120.0) != a
    gaps = [y - x for x, y in itertools.pairwise(a)]
    # Single blinks are 2.8-6.5 s apart; a double blink adds a short gap.
    assert all(g < 6.5 + 2 * BLINK_SECONDS for g in gaps)
    assert all(g > 2.8 or g < 3 * BLINK_SECONDS for g in gaps)


def test_blinker_restarts_after_a_long_gap_and_holds_while_eyes_are_closed() -> None:
    blinker = Blinker(seed=1)
    blinker.closure(0.0)
    # Hidden for a minute: no burst of missed blinks, just a fresh interval.
    assert blinker.closure(60.0) == 0.0
    assert blinker.closure(60.0 + 2.0) == 0.0  # shortest interval is 2.8 s
    # The eyes were closed by an ambient blink clip until 70 s: no own blink
    # for at least the shortest interval after that.
    t = 63.0
    while t < 70.0:
        blinker.hold(t)
        t += 1 / 30
    assert max(blinker.closure(70.0 + i / 60) for i in range(int(2.7 * 60))) == 0.0


def test_blinking_is_independent_of_the_expression() -> None:
    """The blink layer has no inputs from the expression: the same seed blinks
    at the same moments whatever expression is shown or blending."""
    blinker, reference = Blinker(seed=9), Blinker(seed=9)
    expressions = ExpressionBlender()
    t, cycle = 0.0, itertools.cycle(Expression)
    target = next(cycle)
    while t < 30.0:
        if int(t * 60) % 20 == 0:  # a new expression every third of a second
            target = next(cycle)
        expressions.face(target, t)
        assert blinker.closure(t) == reference.closure(t)
        t += 1 / 60
    assert blinker.count >= 3


# -- independence from sensing --------------------------------------------------------

FORBIDDEN = ("moyena.perception", "moyena.state", "moyena.interpretation")
APPEARANCE_FILES = [*sorted((SRC / "appearance").glob("*.py")), SRC / "ui" / "skin_painter.py"]


def test_appearance_modules_import_nothing_from_sensing() -> None:
    """Static check: the expression and appearance code never imports
    perception, the human-state engine or interpretation (expressions are the
    character's own, never a reading of the user)."""
    assert len(APPEARANCE_FILES) >= 5
    for path in APPEARANCE_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert not name.startswith(FORBIDDEN), f"{path.name} imports {name}"


def test_appearance_package_loads_no_sensing_and_no_qt() -> None:
    """Runtime check, in a clean interpreter: importing the appearance package
    pulls in neither sensing modules nor Qt (it is renderer-independent)."""
    code = (
        "import sys, moyena.appearance.schema, moyena.appearance.skins,"
        " moyena.appearance.expressions;"
        "print(','.join(sorted(m for m in sys.modules if m.startswith("
        f"{(*FORBIDDEN, 'PySide6')!r}))))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    assert out.stdout.strip() == ""
