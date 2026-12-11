"""The seven motion prototypes as timelines (pure functions of time).

Each prototype exists in three variants: normal, calm (amplitudes x 0.4, no
overshoot) and reduced (Reduce Motion: opacity fades only, at most 120 ms,
no scale, no spring, no squash, no character bob). See ``TIMING`` for the
numbers and ``MOTION_PROTOTYPES.md`` for what each one is for.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from experiments.art.motion.timing import (
    CALM_AMPLITUDE,
    HIDDEN,
    REDUCED_EXIT_MS,
    REDUCED_FADE_MS,
    REST,
    SETTLED,
    BubbleFrame,
    CharacterFrame,
    ChipFrame,
    Frame,
    LobeWave,
    Spring,
    Timeline,
    Variant,
    WordWave,
    amplitude,
    bump,
    in_quad,
    lerp,
    out_cubic,
    out_quad,
    progress,
    smoothstep,
)
from moyena.appearance.expressions import Expression

# -- the numbers --------------------------------------------------------------------

# Entrance spring (prototype 3 and the combined entrance): zeta 0.70,
# k 576/s^2 (omega0 24 rad/s), landed at 360 ms; overshoot 4.6 %.
ENTER_SPRING = Spring(damping=0.70, stiffness=576.0, duration_ms=360.0)
# Calm mode and prototype 2: the same stiffness, critically damped (no overshoot).
CALM_SPRING = Spring(damping=1.0, stiffness=576.0, duration_ms=300.0)
# A pill's release after a press: zeta 0.68, k 900 (omega0 30), 240 ms; 5 % pop.
RELEASE_SPRING = Spring(damping=0.68, stiffness=900.0, duration_ms=240.0)
# Moyena's wind-up release: a softer, quicker spring on the body squash.
CHAR_SPRING = Spring(damping=0.55, stiffness=900.0, duration_ms=300.0)

EASE_ENTER_MS = 300.0  # prototype 1 without a spring: out-cubic
FADE_IN_MS = 110.0  # opacity of the droplet
SPREAD_DELAY_MS = 30.0  # the droplet holds its round shape this long
SPREAD_MS = 200.0  # lobes travel from the tail's base to their places
SPREAD_FLOOR = 0.08  # how gathered they start (0: one point)
LOBE_START_MS = 30.0
LOBE_STAGGER_MS = 30.0  # between the 5 waves (nearest the tail first)
LOBE_WAVES = 5
LOBE_MS = 150.0  # each lobe's inflation, out-cubic
LOBE_FLOOR = 0.55  # a lobe's radius at the start, of its final radius
TAIL_FLOOR = 0.5
DETAIL_START_MS = 270.0  # cross-fade to the full cached artwork (glow, shading)
DETAIL_MS = 70.0
CONTENT_DROPLET_MS = 200.0  # text and pills come in once the body is most of the way
CONTENT_ART_MS = 60.0  # ... sooner when the full artwork scales in
CONTENT_FADE_MS = 140.0
WORD_STAGGER_MS = 28.0
WORD_FADE_MS = 140.0
PULSE_MS = 280.0
PULSE = 0.03  # text scale pulse amplitude
SQUASH = 0.06  # stretch along the axis of emergence at full speed (volume kept)
SETTLE_SQUASH = 0.035  # the landing squash without a spring (prototype 2)
GROW_FROM_ART = 0.5  # prototypes 2 and 3 scale the full artwork from half size

EXIT_MS = 170.0
EXIT_GROW_TO = 0.3
EXIT_SPREAD_TO = 0.4
EXIT_SQUASH = 0.05
EXIT_DETAIL_MS = 55.0
EXIT_CONTENT_MS = 60.0
EXIT_FADE_FROM = 0.45  # the body fades over the last 55 % of the exit

ANTICIPATION_MS = 140.0  # Moyena's wind-up
ANTICIPATION_LEAD_MS = 110.0  # the bubble starts this long after the wind-up starts
WIND_SQUASH = 0.07
WIND_EYES = 0.3
WIND_BROWS = 0.6
POP_STRETCH = 0.04

HOVER_MS = 120.0
HOVER_LIFT = 1.5  # px
PRESS_MS = 75.0
GLOW_MS = 120.0
GLOW_SCALE = 0.06
GLOW_HOLD_MS = 260.0
GLOW_FADE_MS = 160.0
OTHERS_FADE_MS = 140.0
HANDOFF_MS = 200.0  # from the release to the question's exit
ACK_OVERLAP_MS = 60.0  # the acknowledgement starts before the question is gone


EPS_MS = 1e-6  # float slack when a timeline is evaluated at its very end


@dataclass(frozen=True, slots=True)
class Recipe:
    """How an entrance is built: from a droplet at the tail (lobes inflating)
    or by scaling the full artwork; an ease or a spring; squash or not."""

    droplet: bool = True
    spring: Spring | None = ENTER_SPRING  # None: out-cubic over EASE_ENTER_MS
    squash: float = SQUASH
    settle_squash: float = 0.0
    words: bool = False
    word_count: int = 7  # the check-in line used in the clips has 7 words
    pulse: bool = False
    grow_from: float = 0.0


def _calm(recipe: Recipe) -> Recipe:
    a = CALM_AMPLITUDE
    return replace(
        recipe,
        spring=CALM_SPRING,
        squash=recipe.squash * a,
        settle_squash=recipe.settle_squash * a,
        grow_from=1.0 - a * (1.0 - recipe.grow_from),
    )


def _main_curve(recipe: Recipe, t: float) -> tuple[float, float, float]:
    """Growth progress 0..1 (may overshoot), its normalised speed, and the
    time it lands."""
    s = recipe.spring
    if s is None:
        u = progress(t, 0.0, EASE_ENTER_MS)
        return out_cubic(u), (1.0 - u) ** 2 if 0.0 < u < 1.0 else 0.0, EASE_ENTER_MS
    return s.value(t), s.velocity(t), s.duration_ms


def enter_bubble(
    t: float, variant: Variant, recipe: Recipe, *, start: BubbleFrame | None = None
) -> tuple[BubbleFrame, float]:
    """The bubble's entrance at ``t`` ms, and the entrance's duration.
    ``start``: the frame on screen when an exit was interrupted (the
    entrance resumes from there, without the droplet)."""
    if variant is Variant.REDUCED:
        o0 = start.opacity if start is not None else 0.0
        dur = REDUCED_FADE_MS * (1.0 - o0)
        u = progress(t, 0.0, dur)
        return BubbleFrame(opacity=lerp(o0, 1.0, out_quad(u))), dur
    if variant is Variant.CALM:
        recipe = _calm(recipe)
    a = 1.0 if variant is Variant.NORMAL else CALM_AMPLITUDE
    x, speed, land = _main_curve(recipe, t)
    if start is not None:
        g0, o0, s0, d0 = start.grow, start.opacity, start.spread, start.detail
        grow = lerp(g0, 1.0, x)
        f = BubbleFrame(
            opacity=lerp(o0, 1.0, out_quad(progress(t, 0.0, FADE_IN_MS))),
            grow=grow,
            squash=1.0 + recipe.squash * speed * (1.0 - g0),
            spread=lerp(s0, 1.0, out_cubic(progress(t, 0.0, SPREAD_MS * (1.0 - s0) + 1.0))),
            tail=lerp(start.tail, 1.0, out_cubic(progress(t, 0.0, SPREAD_MS))),
            detail=lerp(d0, 1.0, smoothstep(progress(t, 0.0, land * 0.6))),
            content=lerp(start.content, 1.0, out_quad(progress(t, 0.0, CONTENT_FADE_MS))),
        )
        return _clean(f, t >= land - EPS_MS), land
    grow = lerp(recipe.grow_from, 1.0, x)
    settle = 0.0
    if recipe.settle_squash:
        settle = recipe.settle_squash * bump(progress(t, land * 0.42, land * 0.58))
    squash = 1.0 + recipe.squash * speed - settle
    duration = land
    words: WordWave | None = None
    if recipe.droplet:
        spread_floor = 1.0 - a * (1.0 - SPREAD_FLOOR)
        lobe_floor = 1.0 - a * (1.0 - LOBE_FLOOR)
        tail_floor = 1.0 - a * (1.0 - TAIL_FLOOR)
        sp = out_cubic(progress(t, SPREAD_DELAY_MS, SPREAD_MS))
        lobes = LobeWave(t - LOBE_START_MS, LOBE_STAGGER_MS, LOBE_MS, LOBE_WAVES, lobe_floor)
        opacity = out_quad(progress(t, 0.0, FADE_IN_MS))
        detail = smoothstep(progress(t, DETAIL_START_MS, DETAIL_MS))
        c0 = CONTENT_DROPLET_MS
        f = BubbleFrame(
            opacity=opacity,
            grow=grow,
            squash=squash,
            spread=lerp(spread_floor, 1.0, sp),
            lobes=None if lobes.done else lobes,
            tail=lerp(tail_floor, 1.0, sp),
            detail=detail,
        )
        duration = max(duration, DETAIL_START_MS + DETAIL_MS, LOBE_START_MS + 4 * 30.0 + LOBE_MS)
    else:
        c0 = CONTENT_ART_MS
        f = BubbleFrame(
            opacity=out_quad(progress(t, 0.0, FADE_IN_MS * 0.8)), grow=grow, squash=squash
        )
    if recipe.words:
        words = WordWave(t - c0, WORD_STAGGER_MS, WORD_FADE_MS)
        f = replace(f, content=1.0 if t >= c0 else 0.0, words=words)
        duration = max(
            duration, c0 + max(0, recipe.word_count - 1) * WORD_STAGGER_MS + WORD_FADE_MS
        )
    else:
        f = replace(f, content=out_quad(progress(t, c0, CONTENT_FADE_MS)))
        duration = max(duration, c0 + CONTENT_FADE_MS)
    if recipe.pulse:
        p0 = c0 + CONTENT_FADE_MS
        f = replace(f, text_scale=1.0 + PULSE * a * bump(progress(t, p0, PULSE_MS)))
        duration = max(duration, p0 + PULSE_MS)
    return _clean(f, t >= duration - EPS_MS), duration


def _clean(f: BubbleFrame, done: bool) -> BubbleFrame:
    """The settled frame exactly, once everything has arrived."""
    if done:
        return replace(SETTLED, chips=f.chips)
    return f


def exit_bubble(
    t: float, variant: Variant, *, start: BubbleFrame = SETTLED
) -> tuple[BubbleFrame, float]:
    """Deflating back into the tail's tip: quicker than the entrance, ease-in.
    From ``start`` (the frame on screen when it was dismissed)."""
    o0 = start.opacity
    if variant is Variant.REDUCED:
        dur = REDUCED_EXIT_MS * o0
        u = progress(t, 0.0, dur)
        if t >= dur - EPS_MS:
            return HIDDEN, dur
        return replace(start, opacity=o0 * (1.0 - in_quad(u))), dur
    a = 1.0 if variant is Variant.NORMAL else CALM_AMPLITUDE
    dur = (EXIT_MS if variant is Variant.NORMAL else EXIT_MS * 0.88) * max(0.45, o0)
    u = progress(t, 0.0, dur)
    if t >= dur - EPS_MS:
        return HIDDEN, dur
    detail_end = EXIT_DETAIL_MS * dur / EXIT_MS
    grow_to = 1.0 - a * (1.0 - EXIT_GROW_TO)
    spread_to = 1.0 - a * (1.0 - EXIT_SPREAD_TO)
    f = BubbleFrame(
        opacity=o0 * (1.0 - in_quad(progress(t, dur * EXIT_FADE_FROM, dur * (1 - EXIT_FADE_FROM)))),
        grow=lerp(start.grow, grow_to * start.grow, in_quad(u)),
        squash=start.squash + EXIT_SQUASH * a * in_quad(u),
        spread=lerp(start.spread, spread_to * start.spread, in_quad(u)),
        tail=lerp(start.tail, start.tail * 0.7, in_quad(u)),
        detail=start.detail * (1.0 - smoothstep(progress(t, 0.0, detail_end))),
        content=start.content * (1.0 - out_quad(progress(t, 0.0, EXIT_CONTENT_MS))),
        chips=start.chips,
        text_scale=start.text_scale,
        words=start.words,
        lobes=start.lobes,
    )
    return f, dur


# -- Moyena -------------------------------------------------------------------------


def anticipation(
    t: float, variant: Variant, line: Expression = Expression.CURIOUS
) -> CharacterFrame:
    """A small wind-up (squash, eyes widen, brows up) before the bubble, a
    little pop as it leaves, then the line's own expression."""
    a = amplitude(variant)
    if variant is Variant.REDUCED:
        return CharacterFrame(expression=line, mix=out_quad(progress(t, 0.0, REDUCED_FADE_MS)))
    face_mix = out_quad(progress(t, ANTICIPATION_MS, 220.0))
    wind = smoothstep(progress(t, 0.0, ANTICIPATION_MS))
    spring = CHAR_SPRING if variant is Variant.NORMAL else replace(CHAR_SPRING, damping=1.0)
    release = spring.value(t - ANTICIPATION_MS)
    squash = 1.0 + WIND_SQUASH * a * (wind - release if t > ANTICIPATION_MS else wind)
    pop = bump(progress(t, ANTICIPATION_MS, 220.0))
    eyes = (
        WIND_EYES
        * a
        * (wind if t <= ANTICIPATION_MS else 1.0 - out_quad(progress(t, ANTICIPATION_MS, 260.0)))
    )
    brows = WIND_BROWS * a * bump(progress(t, 0.0, ANTICIPATION_MS + 260.0))
    return CharacterFrame(
        squash=squash,
        stretch=1.0 + POP_STRETCH * a * pop,
        eye_widen=eyes,
        brow_raise=brows,
        expression=line,
        mix=face_mix,
    )


ANTICIPATION_TOTAL_MS = ANTICIPATION_MS + CHAR_SPRING.duration_ms


def happy_squint(
    t: float, variant: Variant, base: Expression = Expression.CURIOUS
) -> CharacterFrame:
    """After "Take a break": eyes squint shut in a smile (^^) and a small hop."""
    a = amplitude(variant)
    mix = out_quad(progress(t, 0.0, 140.0 if a else REDUCED_FADE_MS))
    if variant is Variant.REDUCED:
        return CharacterFrame(expression=Expression.HAPPY, from_expression=base, mix=mix)
    crouch = bump(progress(t, 0.0, 160.0))
    hop = bump(progress(t, 90.0, 300.0)) if variant is Variant.NORMAL else 0.0
    land = bump(progress(t, 360.0, 200.0))
    return CharacterFrame(
        squash=1.0 + 0.05 * a * crouch + 0.04 * a * land,
        stretch=1.0 + 0.03 * a * hop,
        lift=0.05 * a * hop,
        expression=Expression.HAPPY,
        from_expression=base,
        mix=mix,
    )


HAPPY_MS = 560.0


def nod(t: float, variant: Variant, base: Expression = Expression.CURIOUS) -> CharacterFrame:
    """After "Still working": a nod-like bob (two dips, eyes down), a small
    smile, back to a calm face."""
    a = amplitude(variant)
    mix = out_quad(progress(t, 0.0, 180.0 if a else REDUCED_FADE_MS))
    if variant is Variant.REDUCED:
        return CharacterFrame(
            from_expression=base, expression=Expression.NEUTRAL, mix=mix, smile=mix
        )
    d1 = bump(progress(t, 0.0, 240.0))
    d2 = bump(progress(t, 220.0, 220.0))
    return CharacterFrame(
        squash=1.0 + 0.05 * a * d1 + 0.03 * a * d2,
        gaze_y=0.55 * (d1 + 0.7 * d2) * (1.0 if a == 1.0 else 0.6),
        from_expression=base,
        expression=Expression.NEUTRAL,
        mix=mix,
        smile=mix,
    )


NOD_MS = 460.0


# -- pills ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PillScript:
    """When the pointer arrives on a pill, presses and releases it."""

    chosen: int = 0
    count: int = 3
    hover_at: float = 0.0
    press_at: float = 420.0
    release_at: float = 560.0


def pills(t: float, variant: Variant, s: PillScript) -> tuple[tuple[ChipFrame, ...], float]:
    """The pills at ``t``, and when the chosen pill's glow is over."""
    a = amplitude(variant)
    reduced = variant is Variant.REDUCED
    hover = out_cubic(progress(t, s.hover_at, HOVER_MS))
    if t < s.release_at:
        press = out_quad(progress(t, s.press_at, PRESS_MS))
    elif reduced:
        press = 1.0 - progress(t, s.release_at, 80.0)
    else:
        spring = (
            RELEASE_SPRING if variant is Variant.NORMAL else replace(RELEASE_SPRING, damping=1.0)
        )
        press = 1.0 - spring.value(t - s.release_at)
    glow_in = out_cubic(progress(t, s.release_at, GLOW_MS if not reduced else 100.0))
    glow_fade = GLOW_FADE_MS if not reduced else REDUCED_EXIT_MS
    glow_out = progress(t, s.release_at + GLOW_MS + GLOW_HOLD_MS, glow_fade)
    glow = glow_in * (1.0 - glow_out)
    others_ms = OTHERS_FADE_MS if not reduced else REDUCED_EXIT_MS
    others = 1.0 - out_quad(progress(t, s.release_at + 20.0, others_ms))
    chips = []
    for i in range(s.count):
        if i == s.chosen:
            expand = (
                0.0 if reduced else GLOW_SCALE * a * out_cubic(progress(t, s.release_at, 160.0))
            )
            chips.append(
                ChipFrame(
                    lift=0.0 if reduced else HOVER_LIFT * a * hover * (1.0 - min(press, 1.0)),
                    press=press * (a if not reduced else 1.0),
                    glow=glow,
                    scale=1.0 + expand * (1.0 - glow_out),
                    opacity=1.0,
                )
            )
        else:
            chips.append(ChipFrame(opacity=others))
    end = s.release_at + GLOW_MS + GLOW_HOLD_MS + glow_fade
    return tuple(chips), end


# -- the timelines ---------------------------------------------------------------------

Step = Callable[[float], Frame]


def _timeline(name: str, duration: float, at: Step, **notes: str) -> Timeline:
    return Timeline(name, duration, at, dict(notes))


def emergence(variant: Variant, recipe: Recipe, name: str, *, lead: float = 0.0) -> Timeline:
    """The bubble's entrance alone (Moyena still), ``lead`` ms after 0."""
    _, dur = enter_bubble(0.0, variant, recipe)

    def at(t: float) -> Frame:
        if t < lead:
            return Frame(bubble=HIDDEN)
        b, _ = enter_bubble(t - lead, variant, recipe)
        return Frame(bubble=b)

    return _timeline(name, lead + dur, at)


RECIPES = {
    "1-emergence": Recipe(droplet=True, spring=None, squash=0.0),
    "2-squash-stretch": Recipe(
        droplet=False,
        spring=CALM_SPRING,
        squash=SQUASH,
        settle_squash=SETTLE_SQUASH,
        grow_from=GROW_FROM_ART,
    ),
    "3-elastic": Recipe(droplet=False, spring=ENTER_SPRING, squash=0.0, grow_from=GROW_FROM_ART),
    "combined": Recipe(droplet=True, spring=ENTER_SPRING, squash=SQUASH),
    # The recommended everyday entrance: the cached artwork on the spring,
    # with squash and stretch (prototypes 2 + 3), after Moyena's wind-up.
    "everyday": Recipe(droplet=False, spring=ENTER_SPRING, squash=SQUASH, grow_from=GROW_FROM_ART),
}


def entrance_with_anticipation(
    variant: Variant,
    *,
    words: bool = False,
    pulse: bool = False,
    word_count: int = 7,
    recipe_name: str = "combined",
    name: str = "4a-anticipation",
) -> Timeline:
    """Prototype 4a / the recommended entrance: Moyena winds up, the bubble
    grows out of the tail tip as the wind-up releases."""
    recipe = replace(RECIPES[recipe_name], words=words, pulse=pulse, word_count=word_count)
    lead = 0.0 if variant is Variant.REDUCED else ANTICIPATION_LEAD_MS
    _, dur = enter_bubble(0.0, variant, recipe)
    total = max(lead + dur, ANTICIPATION_TOTAL_MS if variant is not Variant.REDUCED else 0.0)
    total = max(total, ANTICIPATION_MS + 260.0 if variant is not Variant.REDUCED else 0.0)

    def at(t: float) -> Frame:
        b = HIDDEN if t < lead else enter_bubble(t - lead, variant, recipe)[0]
        if t >= total:
            b = SETTLED
        return Frame(bubble=b, character=anticipation(t, variant))

    return _timeline(name, total, at)


def answer(
    variant: Variant,
    reaction: Callable[[float, Variant, Expression], CharacterFrame],
    reaction_ms: float,
    name: str,
    *,
    script: PillScript | None = None,
    hold_ms: float = 120.0,
) -> Timeline:
    """Prototypes 4b/4c/6: the pointer on a pill, a press, a release (the
    pill glows and grows a little, the others fade), the question deflates
    into the tail, Moyena reacts, the acknowledgement grows out of the tail.
    """
    s = script or PillScript(hover_at=0.0, press_at=hold_ms, release_at=hold_ms + 110.0)
    _, glow_end = pills(0.0, variant, s)
    exit_at = s.release_at + HANDOFF_MS
    _, exit_dur = exit_bubble(0.0, variant)
    ack_at = exit_at + exit_dur - (ACK_OVERLAP_MS if variant is not Variant.REDUCED else 40.0)
    ack_recipe = replace(RECIPES["combined"], grow_from=0.0)
    _, ack_dur = enter_bubble(0.0, variant, ack_recipe)
    react_at = s.release_at
    total = max(ack_at + ack_dur, react_at + reaction_ms, glow_end)

    def at(t: float) -> Frame:
        chips, _ = pills(t, variant, s)
        main = replace(SETTLED, chips=chips)
        if t >= exit_at:
            main, _ = exit_bubble(t - exit_at, variant, start=main)
        ack = HIDDEN if t < ack_at else enter_bubble(t - ack_at, variant, ack_recipe)[0]
        if t >= total:
            ack = SETTLED
            main = HIDDEN
        ch = REST if t < react_at else reaction(t - react_at, variant, Expression.CURIOUS)
        if t < react_at:
            ch = CharacterFrame(expression=Expression.CURIOUS)
        return Frame(bubble=main, ack=ack, character=ch)

    return _timeline(name, total, at)


def disappearance(variant: Variant) -> Timeline:
    _, dur = exit_bubble(0.0, variant)

    def at(t: float) -> Frame:
        b, _ = exit_bubble(t, variant)
        return Frame(bubble=b, character=CharacterFrame(expression=Expression.CURIOUS))

    return _timeline("7-disappearance", dur, at)


def hero(variant: Variant, word_count: int = 7) -> Timeline:
    """The recommended set end to end: wind-up and emergence with word
    fade-in, a pause, a hover and a press on "Still working", the nod, the
    acknowledgement, a pause, and the acknowledgement deflating."""
    enter = entrance_with_anticipation(variant, words=True, word_count=word_count)
    hover_at = enter.duration_ms + 500.0
    script = PillScript(hover_at=hover_at, press_at=hover_at + 380.0, release_at=hover_at + 500.0)
    ans = answer(variant, nod, NOD_MS, "answer", script=script)
    leave_at = ans.duration_ms + 900.0
    _, exit_dur = exit_bubble(0.0, variant)
    total = leave_at + exit_dur

    def at(t: float) -> Frame:
        if t < hover_at:
            f = enter.at(min(t, enter.duration_ms))
            return replace(
                f,
                character=f.character
                if t < enter.duration_ms
                else CharacterFrame(expression=Expression.CURIOUS),
            )
        f = ans.at(min(t, ans.duration_ms))
        if t >= leave_at:
            ack, _ = exit_bubble(t - leave_at, variant)
            f = replace(f, ack=ack)
        return f

    return _timeline("hero", total, at)


def build(name: str, variant: Variant) -> Timeline:  # noqa: PLR0911
    """A prototype by name, in one variant."""
    if name in ("1-emergence", "2-squash-stretch", "3-elastic"):
        return emergence(variant, RECIPES[name], name)
    if name == "4a-anticipation":
        return entrance_with_anticipation(variant)
    if name == "4b-take-a-break":
        return answer(variant, happy_squint, HAPPY_MS, name)
    if name == "4c-still-working":
        return answer(variant, nod, NOD_MS, name)
    if name == "5a-word-fade":
        return entrance_with_anticipation(variant, words=True)
    if name == "5b-text-pulse":
        return entrance_with_anticipation(variant, pulse=True)
    if name == "6-buttons":
        return answer(
            variant,
            nod,
            NOD_MS,
            name,
            script=PillScript(hover_at=80.0, press_at=480.0, release_at=600.0),
        )
    if name == "7-disappearance":
        return disappearance(variant)
    if name == "hero":
        return hero(variant)
    if name == "8-everyday-entrance":
        return entrance_with_anticipation(variant, recipe_name="everyday", name=name)
    raise KeyError(name)


PROTOTYPES = (
    "1-emergence",
    "2-squash-stretch",
    "3-elastic",
    "4a-anticipation",
    "4b-take-a-break",
    "4c-still-working",
    "5a-word-fade",
    "5b-text-pulse",
    "6-buttons",
    "7-disappearance",
    "hero",
    "8-everyday-entrance",
)

__all__ = ["PROTOTYPES", "RECIPES", "build", "enter_bubble", "exit_bubble", "pills"]
_ = (HIDDEN, REST)
