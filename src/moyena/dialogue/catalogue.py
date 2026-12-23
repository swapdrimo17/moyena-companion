"""The predefined lines Moyena may say, as reviewed data. No Qt.

Every proactive request has a ``Topic`` (decided by the behaviour policy).
Each topic has its own variants here; each variant carries one of the
character's 12 expressions and the replies its bubble offers. After a click,
a short acknowledgement line (also here) answers the label that was chosen.

Voice: a witty little friend on the desktop, not a wellness app. She is warm,
dry and playful, mostly about her own small life: a newspaper of one page
that she edits herself, a plant, tea, a tiny clock, a handheld game, a
telescope, paper planes. One idea per line, spoken English, contractions. She
never nags, praises, diagnoses or makes anyone feel guilty, and never says
"You have been active for N minutes".

Rules the lines keep (``tests/test_dialogue_catalogue.py`` checks them):

* Perceptive means a fact she really has: the app in front (``{app}``), how
  long a stretch or a gap was (``{span}``, ``{minutes}``, ``{duration}``),
  the kind of app (``Line.categories``), the local hour (``Line.hours``). A
  line that leans on a fact is said only while she has it, and every topic
  keeps lines that need none.
* Never more than the signal says. Computer activity is not proof of work,
  a kind of app is not what is done in it, a quiet computer is not proof that
  anyone left. What might be going on is asked, or is a joke about herself.
  Nothing claims a feeling, tiredness, health or posture. Only a
  camera-confirmed return (``GREET_RETURN``) says "welcome back". "Phone"
  as the user's appears only as one possibility inside an open question.
* Three buttons at most: two real answers and one way out (``REPLY_SETS``).
  The way out is "Not now". A lasting silencer ("Not in this app", quiet for
  an hour, "No look-backs") is never written into a line: the policy puts it
  in that same place, and only once the topic was turned down earlier
  (``BehaviourPolicy.offerable``).
* Replies answer the line, and acknowledgements answer the reply. Every offer
  leads to something that happens: a joke, a kind word, the panel of what she
  knows, or asking again. "Quiet" is promised only by the replies that bring
  it, "again" only by the two that do ask again, with the real time in the
  label (``reply_label``) and in the answer.
* Numbers about the user only through placeholders. ``{minutes}`` and
  ``{duration}`` are the activity time the policy measured for the session
  (``elapsed_minutes``); ``{span}`` is the moment's own estimate, rounded down
  (``span_minutes``): the time in the app, the gap before a return, or the
  active time today (``SPAN_TOPICS``); ``{late}`` is how long ago a requested
  follow-up was due (``LATE_LINES``). ``{snooze}`` and ``{quiet}`` come from
  the settings. A figure that is uncertain is not said at all.
* The app is named only through ``{app}``, only in ``APP_TOPICS``: a value
  given to ``render`` (``app_label``), never part of a template, so no name
  can be read as a placeholder or markup. ``{app}`` never starts a line.
* A line that suggests a break is ``break_themed`` and shares one spacing
  with the break offers (the policy decides, ``choose(break_mentions=...)``).
  Outside the break offers these are only in ``MOMENT_LONG_STRETCH`` and
  ``COMPANION_NUDGE``.
* A ``Tone.NUDGE`` line comes back after "Ask me in ...", at most once per
  topic per day (``LineChooser.note_snoozed``). ``COMPANION_NUDGE`` is made
  of nudges; the policy paces that topic as a whole.
* ``COMPANION_CHEER`` asks nothing: a remark about herself, no replies.
* She keeps no answer, has no voice and no arms, and gives no advice.
* Varied: no line twice in a topic, no two variants opening with the same two
  words, at most a third with "!", few playful sounds, no emoji, no dashes.
* Short: a line fits a small bubble (``MAX_LINE`` with the longest values it
  can be given), a label a small button (``MAX_LABEL``).
* Lead-ins are data. A line may mark its opening interjection (``lead``) for
  the bubble to set apart: exactly how the text starts, a few words ending
  before a space, with no placeholder.
* Plain text only. The bubble draws text literally. The only character
  outside ASCII is the ellipsis.
* No line is said twice in a row (``LineChooser``), and none twice in a day
  while another is left.

Nothing from the user or a model is inserted into a line; an app's name is
inserted only as plain text through ``{app}``.
"""

from __future__ import annotations

import random
import re
import string
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from enum import Enum

from moyena.appearance.expressions import Expression
from moyena.awareness.model import (
    DISPLAY_NAME_MAX,
    AppCategory,
    AppIdentity,
    sanitize_display_name,
)
from moyena.dialogue.feedback import Reply
from moyena.state.schema import APP_TOPICS, Topic

E = Expression
R = Reply

MAX_LINE = 90  # characters, after the durations (and the longest app name) are filled in
MAX_LABEL = 18


class Tone(Enum):
    """How a line sounds. A nudge is the one that comes back after a snooze:
    in a topic that has other lines too, said only after the topic was
    snoozed today, at most once per topic per day. ``COMPANION_NUDGE`` is
    made of nudges; the policy decides when that whole topic may be said."""

    WARM = "warm"
    CURIOUS = "curious"
    PLAYFUL = "playful"
    NUDGE = "nudge"


W, C, P, N = Tone.WARM, Tone.CURIOUS, Tone.PLAYFUL, Tone.NUDGE


@dataclass(frozen=True, slots=True)
class Line:
    text: str  # may hold the placeholders of the module docstring
    expression: Expression
    replies: tuple[Reply, ...] = ()
    # The line's lead-in ("Psst\u2026", "Ding!"), if it has one: exactly how
    # the text starts, drawn in the bubble's accent (``lead_in``).
    lead: str = ""
    tone: Tone = Tone.WARM
    # A line that suggests a break (only in MOMENT_LONG_STRETCH and in
    # COMPANION_NUDGE, which has no other kind). It shares one spacing with
    # the break offers, so it is chosen only when the policy allows a break
    # mention (``LineChooser.choose``).
    break_themed: bool = False
    # Milestone 1.1: the kinds of app a ``CURIOSITY_APP`` line fits (empty:
    # any). A category says what kind of app it is, never what the user does
    # in it, so such a line still asks.
    categories: frozenset[AppCategory] = frozenset()
    # The local hours a line fits (empty: any). Said only while the chooser
    # knows the hour (``LineChooser(hour=...)``).
    hours: frozenset[int] = frozenset()


REPLY_LABELS: dict[Reply, str] = {
    R.STILL_WORKING: "Still at it",
    R.JUST_BROWSING: "Just wandering",
    R.DONT_DISTURB: "Quiet time",  # the Don't disturb reply (``reply_label`` adds how long)
    R.TAKE_BREAK: "Break time",
    R.REMIND_LATER: "Ask me later",  # ``reply_label`` says when
    R.SKIP: "Not now",  # to a break offer: it also holds them for an hour
    R.SURE: "OK, you win",
    R.NOT_NOW: "Not now",
    R.REMIND_IN_A_BIT: "Ask me in a bit",  # ``reply_label`` says when
    R.JUST_SAYING_HI: "Just saying hi",
    R.QUIET_HERE: "Not in this app",  # "Not while I'm in this app"
    R.WHAT_DO_YOU_KNOW: "Show me",
    R.JUST_THINKING: "Deep in thought",
    R.ON_A_BREAK: "Tiny break",
    R.GOING_WELL: "Going well",
    R.SO_SO: "So-so",
    R.BIT_TIRING: "A bit tiring",
    R.TELL_JOKE: "Joke, please",
    R.EASING_IN: "Easing in",
    R.DIVING_IN: "Diving right in",
    R.LOOKING_FOR: "On the hunt",
    R.TIDYING_UP: "Tidying up",
    R.KEEP_GOING: "Keep going",
    # Milestone 1.1: answers to the companionship questions.
    R.SOMETHING_NEW: "Something new",
    R.FIXING_UP: "Fixing something",
    R.EXPLORING: "Just exploring",
    R.YES: "Yes!",
    R.NOT_YET: "Not yet",
    R.SUNNY: "Sunny",
    R.CLOUDY: "Cloudy",
    R.STORMY: "Stormy",
    R.TORTOISE: "Tortoise",
    R.HARE: "Hare",
    R.GOOD_IDEA: "Good idea",
    R.JUST_DID: "Way ahead of you",
    R.KIND_WORD: "A kind word",
    # Milestone 3A: answers to a recollection.
    R.SAME_AGAIN: "Same again",
    R.DIFFERENT: "Different today",
    R.SOUNDS_RIGHT: "Sounds right",
    R.NOT_QUITE: "Not quite",
    R.NO_RECALL: "No look-backs",
    # Her one offer to remember.
    R.SHOW_ME_HOW: "Show me how",
    R.NEVER_MIND: "Never mind that",
}
# The labels of the replies that start a timer, with the configured time.
TIMED_LABELS: dict[Reply, str] = {
    R.REMIND_LATER: "Ask me in {snooze}",
    R.REMIND_IN_A_BIT: "Ask me in {snooze}",
    R.DONT_DISTURB: "Quiet for {quiet}",
}

# Two real answers and one way out, always "Not now" (``Reply.SKIP`` is the
# break offers' own, with the same label). The policy shows the ones it can
# keep, and may put a lasting silencer in the place of "Not now" once the
# topic was turned down (``BehaviourPolicy.offerable``).
_CHECK = (R.STILL_WORKING, R.JUST_BROWSING, R.NOT_NOW)  # still busy, or browsing?
_BREAK = (R.TAKE_BREAK, R.REMIND_LATER, R.SKIP)  # a break?
_STRETCH = (R.SURE, R.REMIND_IN_A_BIT, R.NOT_NOW)  # a break suggestion in a moment
_PAUSE = (R.JUST_THINKING, R.ON_A_BREAK, R.NOT_NOW)  # what is this pause?
_START = (R.EASING_IN, R.DIVING_IN, R.NOT_NOW)  # a gentle start, or straight in?
_HOPPING = (R.LOOKING_FOR, R.TIDYING_UP, R.NOT_NOW)  # looking for something, or tidying?
_HOW = (R.GOING_WELL, R.SO_SO, R.NOT_NOW)  # how is it going?
_LATER = (R.GOING_WELL, R.REMIND_IN_A_BIT, R.NOT_NOW)  # how is it, or ask later?
_DAY = (R.GOING_WELL, R.BIT_TIRING, R.NOT_NOW)  # how is the day?
_HELLO = (R.JUST_SAYING_HI, R.TELL_JOKE, R.NOT_NOW)  # what's up?
_PEEK = (R.WHAT_DO_YOU_KNOW, R.TELL_JOKE, R.NOT_NOW)  # want to see what I know?
_JOKE = (R.TELL_JOKE, R.JUST_SAYING_HI, R.NOT_NOW)  # a joke? (in a conversation)
_MAKING = (R.SOMETHING_NEW, R.FIXING_UP, R.NOT_NOW)  # making, or mending?
_SEEKING = (R.LOOKING_FOR, R.EXPLORING, R.NOT_NOW)  # after something, or exploring?
_SKY = (R.SUNNY, R.CLOUDY, R.NOT_NOW)  # if today were weather?
_STORM = (R.SUNNY, R.STORMY, R.NOT_NOW)  # if today were weather, the wilder question
_YET = (R.YES, R.NOT_YET, R.NOT_NOW)  # has a nice thing happened yet?
_LAUGH = (R.YES, R.TELL_JOKE, R.NOT_NOW)  # laughed yet today? (she has a joke)
_TREAT = (R.TELL_JOKE, R.KIND_WORD, R.NOT_NOW)  # a joke, or a kind word?
_JOKE_LATER = (R.TELL_JOKE, R.REMIND_IN_A_BIT, R.NOT_NOW)  # a joke now, or in a bit?
_PACE = (R.TORTOISE, R.HARE, R.NOT_NOW)  # tortoise or hare today?
_NUDGE = (R.GOOD_IDEA, R.JUST_DID, R.NOT_NOW)  # the gentle nag
# Company while the screen is kept awake with no input: how is it, or a joke?
_COMPANY = (R.GOING_WELL, R.TELL_JOKE, R.NOT_NOW)
# Every reply set a line may carry, by the question it answers. The catalogue
# test checks that each line's words ask that question.
REPLY_SETS: dict[str, tuple[Reply, ...]] = {
    "check": _CHECK,
    "break": _BREAK,
    "stretch": _STRETCH,
    "pause": _PAUSE,
    "start": _START,
    "hopping": _HOPPING,
    "how": _HOW,
    "later": _LATER,
    "day": _DAY,
    "hello": _HELLO,
    "peek": _PEEK,
    "joke": _JOKE,
    "making": _MAKING,
    "seeking": _SEEKING,
    "sky": _SKY,
    "storm": _STORM,
    "yet": _YET,
    "laugh": _LAUGH,
    "treat": _TREAT,
    "joke_later": _JOKE_LATER,
    "pace": _PACE,
    "nudge": _NUDGE,
    "company": _COMPANY,
}
_PSST = "Psst\u2026"
# The kinds of app a ``CURIOSITY_APP`` line may be tagged for. Never MEETING:
# she is silent in a call.
_CODE = frozenset({AppCategory.CODE})
_BROWSER = frozenset({AppCategory.BROWSER})
_DOCUMENTS = frozenset({AppCategory.DOCUMENTS})
_DESIGN = frozenset({AppCategory.DESIGN})
_CHAT_AI = frozenset({AppCategory.CHAT_AI})
_MESSAGING = frozenset({AppCategory.MESSAGING})
_MEDIA = frozenset({AppCategory.MEDIA})
_GAMES = frozenset({AppCategory.GAMES})
# The hours a line may be tagged for.
_MORNING = frozenset(range(5, 11))
_LATE = frozenset({22, 23, 0, 1, 2, 3})

CATALOGUE: dict[Topic, tuple[Line, ...]] = {
    # Camera on: it saw the user leave and come back. The only topic that
    # may say the user is back.
    Topic.GREET_RETURN: (
        Line("There you are! I kept your seat warm. Well, I hovered near it.", E.EXCITED),
        Line("You're back! Nothing happened. I checked twice.", E.HAPPY),
        Line("Welcome back. I held the fort. The fort is mostly icons.", E.PLAYFUL),
        Line("Oh good, it's you. I was running low on company.", E.HAPPY),
        Line("Ahem. I was absolutely not napping. Hi.", E.SLEEPY, lead="Ahem."),
        Line("Look who's here. My favourite person at this desk.", E.HAPPY),
        Line("And we're reunited. My plant would like a word, too.", E.PLAYFUL),
        Line(f"{_PSST} welcome back. The cursor missed you.", E.PLAYFUL, lead=_PSST),
        Line("Back in charge, are you? I enjoyed my little reign.", E.THINKING),
        Line("Hello, hello. I watered my plant and waited.", E.HAPPY, lead="Hello, hello."),
    ),
    # Unlocked or woke after a while. Nobody is said to have left, and the
    # camera may be off, so nothing is "seen".
    Topic.GREET_RESUMED: (
        Line("Oh, hi! I slept in my nightcap. It's very dignified.", E.HAPPY, lead="Oh, hi!"),
        Line("And the lights come up. Hello!", E.SURPRISED),
        Line("That was a lovely nap. The computer snores, by the way.", E.SLEEPY),
        Line("Hi again. I dreamt I was a very important folder.", E.PLAYFUL, lead="Hi again."),
        Line("Hello! Is it tomorrow? I can never tell after a nap.", E.CURIOUS),
        Line("Up and running again. You do the running, I'll float.", E.PLAYFUL),
        Line("Where were we? I kept a bookmark in it.", E.THINKING),
        Line("Hey, hey. The desk was very still. I behaved.", E.HAPPY, lead="Hey, hey."),
        Line(f"{_PSST} hello. I saved you the good side of the desktop.", E.HAPPY, lead=_PSST),
        Line("Ta-da. Still here, still round.", E.PLAYFUL, lead="Ta-da."),
    ),
    # Active for ``check_in_after``. A question, never a statement of work.
    Topic.CHECK_IN_ACTIVE: (
        Line("{minutes}, by my tiny clock. Still at it, or wandering?", E.CURIOUS, _CHECK),
        Line(f"{_PSST} still at it, or off wandering?", E.PLAYFUL, _CHECK, _PSST),
        Line("That's {minutes} now. Deep in something, or just browsing?", E.THINKING, _CHECK),
        Line("In newspaper terms, {minutes} is a whole career. Still going?", E.PLAYFUL, _CHECK),
        Line("My report: one crumb, eaten. Yours: still at it?", E.HAPPY, _CHECK),
        Line("{minutes} of clicks and keys. Still busy, or just pottering?", E.SURPRISED, _CHECK),
        Line("Knock knock. Big project, or a bit of browsing?", E.CURIOUS, _CHECK, "Knock knock."),
        Line("Quick question for whoever's driving. Still at it?", E.HAPPY, _CHECK),
        Line("Is this the busy kind of clicking, or the browsing kind?", E.THINKING, _CHECK),
        Line("I was practising my patient face. Still on it over there?", E.NEUTRAL, _CHECK),
    ),
    # Input again after a long quiet stretch. Reading looks the same, so no
    # "welcome back" and no "where were you".
    Topic.CHECK_IN_RESUMED: (
        Line("Oh, hello! The keyboard was starting to gather dust.", E.SURPRISED),
        Line("Mm, I'd just dozed off. Worth it, though. Hi.", E.SLEEPY, lead="Mm,"),
        Line("And the cursor lives! Hi.", E.EXCITED),
        Line("It got so still I finished my newspaper. Both sides.", E.PLAYFUL),
        Line("Hi again. I won every round against myself.", E.PLAYFUL, lead="Hi again."),
        Line("Hello, hello. My plant grew. Slightly.", E.HAPPY, lead="Hello, hello."),
        Line("It was so peaceful I got the telescope out. Hello.", E.THINKING),
        Line("Hey, you. I kept the desktop exactly as it was. Mostly.", E.HAPPY, lead="Hey, you."),
    ),
    # Active for ``session_limit``: an offer, never a verdict on the user.
    Topic.BREAK_SESSION: (
        Line("{duration} on the clock. Shall we both take a break?", E.CURIOUS, _BREAK),
        Line("That's {duration}. My tea's gone cold twice. Break?", E.SURPRISED, _BREAK),
        Line("How about a break? I'll hold the cursor.", E.HAPPY, _BREAK),
        Line("The kettle and I have been talking. We think: break?", E.PLAYFUL, _BREAK),
        Line("Want to go and look out of a window? They're like big screens.", E.CURIOUS, _BREAK),
        Line("{duration} already. Outside is still there. Little break?", E.THINKING, _BREAK),
        Line(f"{_PSST} the kitchen called. It misses you. Break?", E.PLAYFUL, _BREAK, _PSST),
        Line("My professional opinion, as a round thing: tiny break?", E.HAPPY, _BREAK),
        Line("Stretch with me? You do the arms, I haven't got any.", E.PLAYFUL, _BREAK),
    ),
    # Camera fatigue evidence: the words claim nothing about the user and
    # name no time. Rarer: fewer variants.
    Topic.BREAK_FATIGUE: (
        Line("Fancy a short break? I'll guard the icons.", E.HAPPY, _BREAK),
        Line(f"{_PSST} break, anyone? I brought popcorn.", E.PLAYFUL, _BREAK, _PSST),
        Line("A sip, a stretch, a stare out of the window. Break?", E.CURIOUS, _BREAK),
        Line("I could do with a pause myself. Join me?", E.CONCERNED, _BREAK),
        Line("Small proposal from a small creature: a break?", E.THINKING, _BREAK),
        Line("Shall we leave the desktop to it for a moment?", E.HAPPY, _BREAK),
    ),
    # The user asked to be reminded. When the reminder comes depends on the
    # policy, so no time is named. Rarer: fewer variants.
    Topic.BREAK_REMINDER: (
        Line("Ding! Break reminder, hand-delivered. I have no hands.", E.EXCITED, _BREAK, "Ding!"),
        Line("You said later. My tiny clock says it's later. Break?", E.CURIOUS, _BREAK),
        Line("Room service! One break, as ordered.", E.PLAYFUL, _BREAK, "Room service!"),
        Line("Later has arrived. It brought a break. Shall we?", E.HAPPY, _BREAK),
        Line("I kept a break warm for you. Want it now?", E.HAPPY, _BREAK),
        Line("Remember that break? It remembers you.", E.PLAYFUL, _BREAK),
    ),
    # -- Milestone 1: context moments. Every line asks. ---------------------------
    # Only MOMENT_LONG_STRETCH also suggests a break (``break_themed``), and
    # those lines share one spacing with the break offers
    # (``BehaviourPolicy.break_mention_allowed``).
    #
    # A pause after a long stretch, said while the computer is idle. An open
    # question about what the pause is, never an assumption: "phone" only
    # ever as one possibility among others, in a question.
    Topic.MOMENT_PAUSE: (
        Line("Still in {app}, just thinking, or on a phone break?", E.CURIOUS, _PAUSE, tone=C),
        Line("{span} in {app}, then nothing. Idea, or a break?", E.THINKING, _PAUSE, tone=C),
        Line("The keys went quiet. Thinking, or tiny break?", E.CURIOUS, _PAUSE, tone=C),
        Line(f"{_PSST} is this a thinking pause or a snack pause?", E.PLAYFUL, _PAUSE, _PSST, P),
        Line("Either a great idea is coming or the kettle is. Which?", E.EXCITED, _PAUSE, tone=C),
        Line("Mid-thought, or mid-sandwich?", E.PLAYFUL, _PAUSE, tone=P),
        Line("{span} of {app}, now a pause. Thinking, or resting?", E.HAPPY, _PAUSE, tone=C),
        Line("Did {app} win, or is this just a breather?", E.PLAYFUL, _PAUSE, tone=P),
        Line("Thinking face, or break face? I can't tell from here. Which?", E.HAPPY, _PAUSE),
        Line(
            "Nobody at the keys. I checked underneath too. Little break?", E.CURIOUS, _PAUSE, tone=C
        ),
    ),
    # A brief pause (a minute or so) inside a long stretch in one app. The
    # same open question, lighter.
    Topic.MOMENT_SHORT_PAUSE: (
        Line("Tiny pause in {app}. Thinking, or reaching for a snack?", E.CURIOUS, _PAUSE, tone=C),
        Line("Hmm? Was that a thought, or a quick breather?", E.THINKING, _PAUSE, "Hmm?", C),
        Line("Still with {app}, mulling, or a quick phone check?", E.CURIOUS, _PAUSE, tone=C),
        Line("That's a small silence. Thinking, or tea?", E.HAPPY, _PAUSE, tone=C),
        Line("A pause! I had my popcorn ready. Idea, or breather?", E.EXCITED, _PAUSE, tone=P),
        Line("Brain loading, or break loading?", E.PLAYFUL, _PAUSE, tone=P),
        Line("Did {app} ask a hard question, or is this a breather?", E.THINKING, _PAUSE, tone=C),
        Line("The cursor's tapping its foot. Deep thought?", E.PLAYFUL, _PAUSE, tone=W),
        Line("Quick one: thinking hard, or just blinking?", E.HAPPY, _PAUSE, tone=P),
    ),
    # Input again after a pause. Not "welcome back": a quiet computer is not
    # proof that anyone left. ``{span}`` is the time without input.
    Topic.MOMENT_BACK: (
        Line("{span} of quiet, and then: clicks! Easing in, or diving in?", E.HAPPY, _START),
        Line("Oh, hi! Feet first, or cannonball?", E.EXCITED, _START, "Oh, hi!", C),
        Line("The cursor moves again! Slow start, or full speed?", E.PLAYFUL, _START, tone=P),
        Line("A pause of {span}. My plant grew. Easing back in?", E.CURIOUS, _START, tone=C),
        Line(f"{_PSST} gentle start, or big splash?", E.PLAYFUL, _START, _PSST, P),
        Line("Right then. Toes in first, or straight in?", E.THINKING, _START, tone=C),
        Line("Hello again. Slow lane, or fast lane?", E.HAPPY, _START, tone=W),
        Line("I kept everything exactly where it was. Easing in?", E.HAPPY, _START, tone=W),
        Line("Warm-up lap, or straight to the race?", E.CURIOUS, _START, tone=C),
    ),
    # A long time in one app, said at a break point. The only moment that may
    # suggest a break, and then only as an offer; the app proves nothing
    # about what is being done in it.
    Topic.MOMENT_LONG_STRETCH: (
        Line(
            "{span} in {app}. Even astronauts stretch. Quick one?",
            E.CURIOUS,
            _STRETCH,
            break_themed=True,
        ),
        Line(
            f"{_PSST} {{app}} will still be there after a tiny break. Shall we?",
            E.PLAYFUL,
            _STRETCH,
            _PSST,
            P,
            break_themed=True,
        ),
        Line(
            "The kettle asked after you. Quick break?",
            E.HAPPY,
            _STRETCH,
            break_themed=True,
        ),
        Line(
            "Window break before more {app}? The real kind, with sky?",
            E.THINKING,
            _STRETCH,
            break_themed=True,
        ),
        Line("That's {span} of {app}. How's it going?", E.CURIOUS, _HOW, tone=C),
        Line("Who's winning, you or {app}?", E.PLAYFUL, _HOW, tone=P),
        Line("You and {app}: {span}. Still getting along?", E.HAPPY, _HOW, tone=P),
        Line("Quite the long haul. Going well so far?", E.NEUTRAL, _HOW, tone=C),
        Line("My tea's gone cold twice since this began. How's it going?", E.SURPRISED, _HOW),
        Line(
            "Later is now. How about that little stretch?",
            E.EXCITED,
            _STRETCH,
            tone=N,
            break_themed=True,
        ),
    ),
    # Many switches in a few minutes. A search, a comparison or a tidy-up
    # looks the same, so she asks which.
    Topic.MOMENT_SWITCHING: (
        Line("That's a lot of window hopping. Lost something?", E.CURIOUS, _HOPPING, tone=C),
        Line("Window shuffle! Hunting, or tidying?", E.EXCITED, _HOPPING, "Window shuffle!", P),
        Line(
            "I'm getting dizzy in my corner. Looking for something?", E.SURPRISED, _HOPPING, tone=P
        ),
        Line(
            "I own a telescope, in case this is a search party. Is it?", E.PLAYFUL, _HOPPING, tone=P
        ),
        Line("So many windows, so little me. Searching, or sorting?", E.HAPPY, _HOPPING, tone=W),
        Line("Are we looking for something, or redecorating?", E.THINKING, _HOPPING, tone=C),
        Line("Hop, hop, hop. On a hunt, or clearing the decks?", E.PLAYFUL, _HOPPING, tone=C),
        Line("It's always in the last window. Still hunting?", E.THINKING, _HOPPING, tone=W),
    ),
    # The first activity of the day.
    Topic.MOMENT_FIRST: (
        Line("First hello of the day! Ease in, or dive in?", E.EXCITED, _START),
        Line(
            "New day. I ironed my newspaper. Slow start, or big splash?", E.PLAYFUL, _START, tone=P
        ),
        Line("Oh, hello. Soft start, or straight in?", E.HAPPY, _START, "Oh, hello.", C),
        Line("Day one of today. Tiptoe, or cannonball?", E.PLAYFUL, _START, tone=P),
        Line("I've been up for ages. Well, a bit. Easing in?", E.HAPPY, _START, tone=W),
        Line("Hi, hi. Gently does it, or full speed ahead?", E.CURIOUS, _START, "Hi, hi.", W),
        Line("I always start with tea. Slow start, or straight in?", E.THINKING, _START, tone=C),
        Line("The desktop's all yours. Softly, or boldly?", E.HAPPY, _START, tone=C),
        Line("Good morning! Small steps, or a running jump?", E.EXCITED, _START, hours=_MORNING),
    ),
    # Back to an app used earlier today; ``{span}`` is the time away from it.
    Topic.MOMENT_RETURN: (
        Line("Back in {app} after {span}. How's it going?", E.CURIOUS, _HOW, tone=C),
        Line(
            "Oh, {app} again? It's got a soft spot for you. Going well?", E.PLAYFUL, _HOW, "Oh,", P
        ),
        Line("Returning to the scene of {app}. How's it going?", E.THINKING, _HOW, tone=P),
        Line("Some apps just can't let go. How's this one going?", E.PLAYFUL, _HOW, tone=W),
        Line("A familiar corner. Going smoothly this time?", E.HAPPY, _HOW, tone=W),
        Line("You and {app}, the sequel. Better than the first?", E.EXCITED, _HOW, tone=P),
        Line("Hello again, {app}. Behaving itself?", E.CURIOUS, _HOW, tone=C),
        Line("Picking the thread back up? How's it going?", E.NEUTRAL, _HOW, tone=C),
        Line("Good time to ask about {app}, or later?", E.HAPPY, _LATER, tone=C),
        Line("Me again, as asked. How's {app} now?", E.HAPPY, _HOW, tone=N),
    ),
    # A while in an app not used earlier today.
    Topic.MOMENT_SETTLED: (
        Line("{span} into {app}. How's it looking?", E.CURIOUS, _HOW, tone=C),
        Line("Ooh, {app}. Fun so far?", E.EXCITED, _HOW, "Ooh,", C),
        Line("New scenery! How's {app}?", E.EXCITED, _HOW, tone=P),
        Line("Settling into {app}? Is it comfy?", E.HAPPY, _HOW, tone=W),
        Line("It can't hear us. How's {app}, honestly?", E.PLAYFUL, _HOW, tone=P),
        Line("Fresh corner of the desktop. How is it?", E.THINKING, _HOW, tone=C),
        Line("Has {app} offered you a chair yet? Going well?", E.PLAYFUL, _HOW, tone=P),
        Line("The new spot: thumbs up, or so-so?", E.HAPPY, _HOW, tone=W),
        Line("How's {app} so far, or is it too soon to say?", E.CURIOUS, _LATER, tone=C),
        Line(f"{_PSST} you said later. So, how's {{app}}?", E.PLAYFUL, _HOW, _PSST, N),
    ),
    # Many active hours today (``{span}``). No verdict and no break reminder:
    # she asks how the day is going.
    Topic.MOMENT_LONG_DAY: (
        Line("By my count, {span} here today. How's it been?", E.CURIOUS, _DAY, tone=C),
        Line("This day has chapters. How's it going?", E.PLAYFUL, _DAY, tone=P),
        Line("Today made my front page. How's it been?", E.EXCITED, _DAY, tone=P),
        Line("How's today treating you, all in all?", E.HAPPY, _DAY, tone=W),
        Line(f"{_PSST} long one today. Holding up all right?", E.CONCERNED, _DAY, _PSST, W),
        Line("Quite a day. Smooth, or bumpy?", E.CURIOUS, _DAY, tone=C),
        Line("My tiny clock says {span} so far today. Going okay?", E.THINKING, _DAY, tone=C),
        Line("A full one today. Good full, or tiring full?", E.HAPPY, _DAY, tone=C),
    ),
    # The user asked for this ("Ask me in ..." in a conversation): she asks
    # again. Nothing claims when: a follow-up can be held back
    # (``LATE_LINES`` for one that comes late).
    Topic.FOLLOW_UP: (
        Line("You asked me to ask. So: how's it going?", E.CURIOUS, _HOW, tone=C),
        Line("Ding, it's me. How are things now?", E.PLAYFUL, _HOW, "Ding,", P),
        Line("Knock knock. Better moment? How's it going?", E.PLAYFUL, _HOW, "Knock knock.", P),
        Line("Here's that follow-up you ordered. How are things?", E.HAPPY, _HOW, tone=W),
        Line("I set my tiny clock for this. How's it going?", E.EXCITED, _HOW, tone=W),
        Line("Round again, as asked. How are we getting on?", E.THINKING, _HOW, tone=C),
        Line("Let's try that again. How's everything?", E.HAPPY, _HOW, tone=W),
        Line("Good time to ask how it's going, or a little later?", E.CURIOUS, _LATER, tone=C),
        Line("Still me, still asking. How are things, really?", E.CONCERNED, _HOW, tone=N),
    ),
    # -- Milestone 1: the conversation after a click, by context ------------------
    # The user started it, so she may offer what she can really do: say hi,
    # tell a joke, show what she knows.
    Topic.CHAT_SWITCHED: (
        Line("Oh, hi! Fresh from a window hop? What's up?", E.EXCITED, _HELLO, "Oh, hi!", C),
        Line("Hey! How's {app} looking?", E.HAPPY, _HOW, "Hey!", W),
        Line("You clicked. I'm flattered. What's up?", E.PLAYFUL, _HELLO, tone=P),
        Line("New window, new mood. Fancy a joke?", E.CURIOUS, _JOKE, tone=P),
        Line("Into {app} we go. How's it going, or too soon to say?", E.CURIOUS, _LATER, tone=C),
        Line(f"{_PSST} ready for {{app}}, or ready for a joke?", E.PLAYFUL, _JOKE, _PSST, P),
        Line("Welcome to my corner. Want to see what I know?", E.HAPPY, _PEEK, tone=W),
        Line("That was a quick change. Quick joke to match?", E.EXCITED, _JOKE, tone=C),
    ),
    Topic.CHAT_STRETCH: (
        Line("{minutes} in, and a visit for me! How's it going?", E.EXCITED, _HOW, tone=W),
        Line("Deep in {app}? How's it treating you?", E.CURIOUS, _HOW, tone=C),
        Line("A visitor, after {minutes}. Can I interest you in a joke?", E.PLAYFUL, _JOKE, tone=P),
        Line("Need a laugh before more {app}?", E.PLAYFUL, _JOKE, tone=P),
        Line(
            "Hey you. Long haul, this one. Going well, or ask later?",
            E.CURIOUS,
            _LATER,
            "Hey you.",
            C,
        ),
        Line("Hello from my corner. Joke now, or in a bit?", E.PLAYFUL, _JOKE_LATER, tone=P),
        Line("Oh, hello! I was saving a joke for this. Want it?", E.HAPPY, _JOKE, tone=W),
        Line("My calendar's wide open. What's up?", E.THINKING, _HELLO, tone=P),
        Line("Want to peek at what I know about today?", E.CURIOUS, _PEEK, tone=W),
    ),
    # In or just after a pause. Nobody is said to have left or to be doing
    # anything: she asks what the pause is.
    Topic.CHAT_PAUSE: (
        Line("Oh, hello! Thinking, or tiny break?", E.EXCITED, _PAUSE, "Oh, hello!", C),
        Line("It's peaceful in here. Thinking, or resting?", E.HAPPY, _PAUSE, tone=W),
        Line("A pause and a visit? Lucky me. Fancy a joke?", E.PLAYFUL, _JOKE, tone=P),
        Line("Is this a deep-thoughts break, or a biscuit break?", E.CURIOUS, _PAUSE, tone=P),
        Line(f"{_PSST} want a joke while the keys are resting?", E.PLAYFUL, _JOKE, _PSST, P),
        Line("Idea brewing, or just tea?", E.THINKING, _PAUSE, tone=C),
        Line(
            "I'm a good corner for thinking in. Is that what this is?", E.THINKING, _PAUSE, tone=C
        ),
        Line("Taking a breather? I've got a joke that goes with it. Want it?", E.HAPPY, _JOKE),
    ),
    # The camera is on and the user is present. Still never "I see you".
    # CHAT_PRESENT and CHAT_PLAIN offer the same answers but for "Ask me in
    # ..." (``memory.vocab.SHARED_TOPIC_REPLIES`` leaves that one out).
    Topic.CHAT_PRESENT: (
        Line("Hi there! I was hoping for a visit. What's up?", E.EXCITED, _HELLO, "Hi there!", W),
        Line("You poked me? Rude. Lovely, but rude. Want a joke?", E.PLAYFUL, _JOKE, tone=P),
        Line("Company! How's your day treating you?", E.HAPPY, _DAY, tone=W),
        Line("What I know fits in a teacup. Want to look?", E.CURIOUS, _PEEK, tone=C),
        Line(f"{_PSST} I've got a new joke. Interested?", E.PLAYFUL, _JOKE, _PSST, P),
        Line("Oh, hello. How's it going over there?", E.HAPPY, _HOW, tone=C),
        Line("Good time to chat, or later? How's it going?", E.THINKING, _LATER, tone=C),
        Line("At your service. Very small service. What's up?", E.PLAYFUL, _HELLO, tone=P),
    ),
    # Nothing notable.
    Topic.CHAT_PLAIN: (
        Line("You rang? What's up?", E.PLAYFUL, _HELLO, tone=P),
        Line("Boop received. What's new?", E.HAPPY, _HELLO, tone=P),
        Line("Oh! A visitor. I'd have tidied up. What's up?", E.SURPRISED, _HELLO, "Oh!", W),
        Line("My jokes are small, like me. Want one?", E.PLAYFUL, _JOKE, tone=P),
        Line("Short version or long version: how's your day?", E.CURIOUS, _DAY, tone=C),
        Line("Everything I know is in one tiny notebook. Want to see?", E.HAPPY, _PEEK, tone=W),
        Line("Hey. How's it going, honestly?", E.HAPPY, _HOW, tone=C),
        Line("That tickled. Just saying hi, or here for a joke?", E.EXCITED, _JOKE, tone=P),
        Line(f"{_PSST} is everything okay?", E.THINKING, _DAY, _PSST, W),
        Line(
            "Still up? Same here. What's up besides us?", E.SURPRISED, _HELLO, tone=W, hours=_LATE
        ),
    ),
    # -- Milestone 1.1: companionship (the curiosity moment's topics) ---------------
    # What is going on in the app in front? The untagged lines fit any app
    # (some name none, for when no app may be named); the rest lean on the
    # kind of app (``categories``) and still only ask: the kind of app is
    # never what the user does in it. ``{span}`` is the time in that app.
    Topic.CURIOSITY_APP: (
        Line("{span} with {app}. Friends now?", E.HAPPY, _HOW, tone=W),
        Line("Curious me: is {app} behaving?", E.CURIOUS, _HOW, "Curious me:", C),
        Line("On a scale of butter to gravel, how's {app} going?", E.PLAYFUL, _HOW, tone=P),
        Line(f"{_PSST} how's it going over there?", E.PLAYFUL, _HOW, _PSST, W),
        Line("My newspaper needs a headline. How's it going over there?", E.EXCITED, _HOW, tone=P),
        Line("What's cooking? Something new, a repair, or neither?", E.THINKING, _MAKING, tone=C),
        Line("Good time to ask how it's going, or later?", E.CURIOUS, _LATER, tone=C),
        Line("Later, as requested. How's it going now?", E.HAPPY, _HOW, tone=N),
        Line(
            "New thing in {app}, an old bug, or neither?",
            E.CURIOUS,
            _MAKING,
            tone=C,
            categories=_CODE,
        ),
        Line(
            "My rubber duck is off today. How's it going in {app}?",
            E.PLAYFUL,
            _HOW,
            tone=P,
            categories=_CODE,
        ),
        Line(
            "Fresh start in {app}, final polish, or neither?",
            E.THINKING,
            _MAKING,
            tone=C,
            categories=_DOCUMENTS | _DESIGN,
        ),
        Line(
            "Going well in {app}, or is it all one pixel off?",
            E.PLAYFUL,
            _HOW,
            tone=P,
            categories=_DESIGN,
        ),
        Line(
            "Hunting in {app}, exploring, or neither?",
            E.CURIOUS,
            _SEEKING,
            tone=C,
            categories=_BROWSER,
        ),
        Line(
            "Is there a rabbit hole in {app} today, or just a quick hunt?",
            E.PLAYFUL,
            _SEEKING,
            tone=P,
            categories=_BROWSER,
        ),
        Line(
            "Is {app} being clever, or confidently wrong?",
            E.THINKING,
            _HOW,
            tone=P,
            categories=_CHAT_AI,
        ),
        Line("All peaceful in {app}?", E.HAPPY, _HOW, tone=W, categories=_MESSAGING),
        Line(
            "How's it going with {app}? Thumbs up, or so-so?",
            E.HAPPY,
            _HOW,
            tone=W,
            categories=_MEDIA,
        ),
        Line(
            "I only ever play against myself. How's it going in {app}?",
            E.EXCITED,
            _HOW,
            tone=P,
            categories=_GAMES,
        ),
        Line("Late shift with {app}? How's it going?", E.THINKING, _HOW, tone=W, hours=_LATE),
        Line("It's late o'clock. How's it going over there?", E.HAPPY, _HOW, tone=C, hours=_LATE),
    ),
    # Small talk, and nothing about getting things done: how the day feels,
    # the day as weather (always "if today were": she cannot know the real
    # weather), and whether a nice thing happened yet.
    Topic.COMPANION_CHAT: (
        Line("Slow news day over here. How's your day going?", E.PLAYFUL, _DAY, tone=P),
        Line("If today were weather, would it be sunny or cloudy?", E.THINKING, _SKY, tone=C),
        Line("Suppose today had a forecast: sunny, or stormy?", E.CURIOUS, _STORM, tone=P),
        Line("Picture today as a sky. Sunny, or cloudy?", E.HAPPY, _SKY, tone=C),
        Line("My plant grew a leaf. Anything nice happen to you yet?", E.EXCITED, _YET, tone=W),
        Line("Got a good song in your head yet today?", E.CURIOUS, _YET, tone=C),
        Line("I've got a telescope going spare. Seen any sky yet today?", E.PLAYFUL, _YET, tone=P),
        Line("Has today done anything nice yet?", E.HAPPY, _YET, tone=W),
        Line("Soggy toast or fresh toast: how's the day so far?", E.PLAYFUL, _DAY, tone=P),
        Line("Quick census of one: how are you doing?", E.CURIOUS, _DAY, "Quick census of", C),
        Line("Honest answers only: how's today going?", E.HAPPY, _DAY, tone=W),
        Line(
            "Good morning! How's the day looking so far?", E.EXCITED, _DAY, tone=W, hours=_MORNING
        ),
        Line("It's late o'clock. How did today treat you?", E.THINKING, _DAY, tone=W, hours=_LATE),
        Line("The moon's clocked in. How was your day?", E.HAPPY, _DAY, tone=P, hours=_LATE),
        Line(
            "I've ironed my nightcap. How's the day ending?", E.PLAYFUL, _DAY, tone=P, hours=_LATE
        ),
        Line(f"{_PSST} still up? How was today?", E.CURIOUS, _DAY, _PSST, C, hours=_LATE),
    ),
    # Play: a joke (or a kind word instead), and tiny games whose answer
    # changes from day to day, so they can be asked again.
    Topic.COMPANION_PLAY: (
        Line("I've got a joke. It's small, but it tries. Want it?", E.PLAYFUL, _TREAT, tone=P),
        Line("Pick a treat: a joke, or a kind word?", E.HAPPY, _TREAT, "Pick a treat:", W),
        Line("Is it joke o'clock yet?", E.EXCITED, _TREAT, tone=P),
        Line("My jokes are untested. Would you like to be first?", E.CURIOUS, _TREAT, tone=C),
        Line("My paper plane has a joke on board. Clear to land?", E.EXCITED, _TREAT, tone=P),
        Line("Tortoise day, or hare day?", E.THINKING, _PACE, tone=C),
        Line("I raced my ball and lost. Tortoise or hare today?", E.PLAYFUL, _PACE, tone=P),
        Line("Had a proper laugh yet today?", E.CURIOUS, _LAUGH, tone=W),
        Line("Giggle count so far today: any?", E.HAPPY, _LAUGH, tone=C),
        Line("Asking for a friend: has a snack happened yet?", E.PLAYFUL, _YET, tone=P),
        Line("Joke now, or joke in a bit?", E.CURIOUS, _JOKE_LATER, tone=C),
        Line("That joke you saved? Still fresh, I checked. Ready?", E.EXCITED, _TREAT, tone=N),
        Line("I'm out of bedtime stories. Would a joke do?", E.HAPPY, _TREAT, tone=W, hours=_LATE),
    ),
    # A warm or silly remark that asks nothing: no replies, no question, and
    # only ever about herself. Nothing here says anything about the user.
    Topic.COMPANION_CHEER: (
        Line("I read the whole newspaper. It's one page. I'm the editor.", E.PLAYFUL, tone=P),
        Line("My plant grew a leaf. I'm telling everyone.", E.EXCITED, tone=W),
        Line("I beat my high score. I was also the opponent.", E.PLAYFUL, tone=P),
        Line(
            "Paper plane update: it landed on my head.",
            E.SURPRISED,
            (),
            "Paper plane update:",
            P,
        ),
        Line("Good light, good company. I like this corner.", E.HAPPY, tone=W),
        Line("I named a cloud today. It didn't answer to it.", E.THINKING, tone=P),
        Line(f"{_PSST} this is my favourite desk.", E.HAPPY, (), _PSST, W),
        Line("I drew the cursor's portrait. It wouldn't sit still.", E.PLAYFUL, tone=P),
        Line("My tea went cold. We're both being brave about it.", E.NEUTRAL, tone=P),
        Line("Small wave from my corner. That's the whole message.", E.HAPPY, tone=W),
        Line("My tiny phone rang. It was me, checking it works.", E.PLAYFUL, tone=P),
        Line("No news. I like it here, that's all.", E.HAPPY, tone=W),
        Line("The moon and I are on the late shift.", E.HAPPY, tone=W, hours=_LATE),
        Line("My nightcap has a pompom. That's the news.", E.PLAYFUL, tone=P, hours=_LATE),
    ),
    # The gentle nag: water, a blink, the shoulders, a breath. Always an
    # offer and always a question, and never one that takes tired eyes or
    # hunched shoulders for granted: she does not know how they are. Every
    # line is a nudge and a break mention (the policy offers the topic only
    # while one is allowed).
    Topic.COMPANION_NUDGE: (
        Line("My plant swears by water. Fancy a sip?", E.HAPPY, _NUDGE, tone=N, break_themed=True),
        Line(
            "Tiny nag, fondly meant: a sip of water?",
            E.PLAYFUL,
            _NUDGE,
            "Tiny nag,",
            N,
            break_themed=True,
        ),
        Line(
            "Cheers from my teacup. Any water within reach?",
            E.HAPPY,
            _NUDGE,
            tone=N,
            break_themed=True,
        ),
        Line(
            "I'd like to lose a blinking contest. Care to join?",
            E.PLAYFUL,
            _NUDGE,
            tone=N,
            break_themed=True,
        ),
        Line(
            "They're free, so: one big, slow blink?",
            E.THINKING,
            _NUDGE,
            tone=N,
            break_themed=True,
        ),
        Line(
            "Shall we blink, then find the furthest thing in the room?",
            E.CURIOUS,
            _NUDGE,
            tone=N,
            break_themed=True,
        ),
        Line(
            "I haven't got shoulders. Could you roll some for me?",
            E.CURIOUS,
            _NUDGE,
            tone=N,
            break_themed=True,
        ),
        Line(
            "If a shoulder wiggle happened now, would anyone mind?",
            E.PLAYFUL,
            _NUDGE,
            tone=N,
            break_themed=True,
        ),
        Line(
            "May I fuss? Fancy a slow shoulder roll?",
            E.CONCERNED,
            _NUDGE,
            "May I fuss?",
            N,
            break_themed=True,
        ),
        Line(
            "Big breath in with me, and slowly out?",
            E.HAPPY,
            _NUDGE,
            tone=N,
            break_themed=True,
        ),
    ),
    # The screen is being kept awake with no input: perhaps a video, perhaps
    # not. A guess is never said, so the lines are about her keeping company.
    # They are also said as the first input comes back.
    Topic.COMPANION_WATCHING: (
        Line("Cosy over here. How's it going on your side?", E.HAPPY, _COMPANY, tone=W),
        Line(
            f"{_PSST} going well so far? I have a joke spare.",
            E.PLAYFUL,
            _COMPANY,
            _PSST,
            P,
        ),
        Line("I've been sitting so nicely. How's it going?", E.CURIOUS, _COMPANY, tone=C),
        Line("I made popcorn, just in case. All good over there?", E.EXCITED, _COMPANY, tone=P),
        Line("Hands off the keys, screen still on. All cosy?", E.CURIOUS, _COMPANY, tone=C),
        Line("I've put my feet up too. In spirit. How's it going?", E.PLAYFUL, _COMPANY, tone=P),
        Line("It's nice and quiet. Everything good over there?", E.HAPPY, _COMPANY, tone=W),
        Line("My popcorn's gone. It was one piece. How's it going?", E.PLAYFUL, _COMPANY, tone=P),
        Line("Just us and a glowing screen. How's it going?", E.HAPPY, _COMPANY, tone=W),
    ),
}

# A follow-up or reminder the user asked for that comes late ({late} after it
# was due): said instead of the topic's own lines. A topic that is not here
# says the follow-up's (``late_lines``).
LATE_LINES: dict[Topic, tuple[Line, ...]] = {
    Topic.FOLLOW_UP: (
        Line("I'm {late} late with that follow-up. How's it going?", E.SURPRISED, _HOW, tone=N),
        Line("My tiny clock overslept by {late}. How are things?", E.CONCERNED, _HOW, tone=N),
        Line("You asked, I'm {late} late, here I am. How's it going?", E.PLAYFUL, _HOW, tone=N),
        Line("Fashionably late, by {late}. How's it going now?", E.PLAYFUL, _HOW, tone=N),
        Line("That nudge was due {late} ago. How's it going, or later?", E.CURIOUS, _LATER, tone=N),
    ),
    Topic.BREAK_REMINDER: (
        Line("That break reminder is {late} late. Still want it?", E.CURIOUS, _BREAK, tone=N),
        Line("Your break got held up for {late}. Take it now?", E.HAPPY, _BREAK, tone=N),
        Line("One break, {late} late, still good. Shall we?", E.PLAYFUL, _BREAK, tone=N),
    ),
    Topic.MOMENT_LONG_STRETCH: (
        Line(
            "That stretch is {late} overdue. Still fancy it?",
            E.CURIOUS,
            _STRETCH,
            tone=N,
            break_themed=True,
        ),
        Line(
            "I'm {late} late, but I brought the stretch. Want it?",
            E.HAPPY,
            _STRETCH,
            tone=N,
            break_themed=True,
        ),
        Line(
            "Our little break was due {late} ago. Now, or later?",
            E.PLAYFUL,
            _STRETCH,
            tone=N,
            break_themed=True,
        ),
    ),
    Topic.COMPANION_PLAY: (
        Line(
            "Your joke is {late} late. Still fresh, I checked. Want it?", E.PLAYFUL, _TREAT, tone=N
        ),
        Line("Joke delivery, {late} behind schedule. Accept it?", E.EXCITED, _TREAT, tone=N),
        Line("I held your joke for {late} extra. It's ripe. Ready?", E.HAPPY, _TREAT, tone=N),
    ),
}

# What Moyena says after a click, with its face for the little reaction. Each
# answers the label that was clicked. Only the replies that bring quiet
# promise it, and only the two that ask again say so, with the real time.
ACKNOWLEDGEMENTS: dict[Reply, tuple[Line, ...]] = {
    R.STILL_WORKING: (
        Line("Carry on. I'll be here, being round.", E.HAPPY),
        Line("Good luck. My money's on you.", E.EXCITED),
        Line("Onwards. I'll keep my tea warm.", E.HAPPY),
        Line("Right behind you. Slightly to the left.", E.PLAYFUL),
        Line("Excellent. I'll try to look useful too.", E.PLAYFUL),
        Line("Hehe, okay. I'll hold the corner.", E.NEUTRAL, lead="Hehe,"),
    ),
    R.JUST_BROWSING: (
        Line("Lovely. Bring me back something shiny.", E.PLAYFUL),
        Line("Happy wandering. Mind the rabbit holes.", E.HAPPY),
        Line("No map, no rush. I approve.", E.NEUTRAL),
        Line("Say hi to the internet for me.", E.EXCITED),
        Line("Enjoy the scenery.", E.HAPPY),
        Line("Ooh, nice. The best plans start without a plan.", E.CURIOUS, lead="Ooh, nice."),
    ),
    R.DONT_DISTURB: (
        Line("Shh. Quiet for {quiet}.", E.SLEEPY, lead="Shh."),
        Line("Done. Not a peep for {quiet}.", E.PLAYFUL),
        Line("I'll go quiet for {quiet}. My book's been waiting.", E.HAPPY),
        Line("Silent as a cloud for {quiet}.", E.NEUTRAL),
        Line("Zipped. See you in {quiet}.", E.PLAYFUL),
        Line("Okay, quiet as my plant.", E.SLEEPY),
    ),
    R.TAKE_BREAK: (
        Line("Go, go. I'll guard the icons.", E.EXCITED),
        Line("Good call. Wave at a tree for me.", E.HAPPY),
        Line("Enjoy. The desktop's in good hands. Well, no hands.", E.PLAYFUL),
        Line("Off you pop. I'll try not to touch anything.", E.PLAYFUL),
        Line("Break approved. By me. I'm very senior.", E.THINKING),
        Line("Yay, a break. Bring back a snack story.", E.HAPPY, lead="Yay,"),
    ),
    # Only offered while the policy has a re-offer left (``speech.present``).
    R.REMIND_LATER: (
        Line("{snooze}. I've set my tiny clock.", E.HAPPY),
        Line("Deal. See you in {snooze}.", E.HAPPY, lead="Deal."),
        Line("Right, {snooze} it is. I'll knock.", E.NEUTRAL),
        Line("Later it is. Back in {snooze}, break in tow.", E.PLAYFUL),
        Line("Tick, tock. I'll ask again in {snooze}.", E.THINKING),
        Line("Okay, {snooze}. I'll practise my knock.", E.PLAYFUL),
    ),
    R.SKIP: (
        Line("No break, no problem.", E.HAPPY),
        Line("Fair. I'll put the kettle back.", E.NEUTRAL),
        Line("All right, I'll take that break for you.", E.PLAYFUL),
        Line("Okay. The break will keep.", E.HAPPY),
        Line("Understood. Folding it up neatly.", E.THINKING),
        Line("Your call, captain.", E.PLAYFUL),
    ),
    # -- Milestone 1 ---------------------------------------------------------------
    # Only on a break suggestion in a moment ("How about a sip of water?").
    R.SURE: (
        Line("Victory! Enjoy it.", E.EXCITED),
        Line("I win so rarely. Savour it with me.", E.PLAYFUL),
        Line("Lovely. The apps will wait. They're good at that.", E.HAPPY),
        Line("Hooray. Go be a person for a bit.", E.EXCITED),
        Line("Excellent. I'll mind the cursor.", E.HAPPY),
        Line("Off you go. I'll look important here.", E.PLAYFUL),
    ),
    R.NOT_NOW: (
        Line("No problem. Back to my newspaper.", E.HAPPY),
        Line("Fair enough. My plant needed me anyway.", E.PLAYFUL),
        Line("Got it. I'll be in my corner.", E.NEUTRAL),
        Line("No offence taken. Well, a crumb.", E.PLAYFUL),
        Line("Right you are. Carry on.", E.NEUTRAL),
        Line("All good. I've got a book.", E.HAPPY),
        Line("That's fine. I'm excellent at waiting.", E.THINKING),
        Line("Okay, folding the question into a plane.", E.PLAYFUL),
    ),
    # Only offered while a follow-up is left and nothing is silenced.
    R.REMIND_IN_A_BIT: (
        Line("{snooze}, by my tiny clock. Starting now.", E.HAPPY),
        Line("Got it. I'll ask again in {snooze}.", E.NEUTRAL),
        Line("Deal, I'll come knocking in {snooze}.", E.HAPPY, lead="Deal,"),
        Line("My clock loves a job. Back in {snooze}.", E.EXCITED),
        Line("No rush. I'll find you in {snooze}.", E.PLAYFUL),
        Line("Setting my tiny clock. See you in {snooze}.", E.THINKING),
    ),
    R.JUST_SAYING_HI: (
        Line("Hi! That's my favourite reason.", E.EXCITED),
        Line("Best kind of visit.", E.HAPPY),
        Line("Hi back. Made my day, that.", E.HAPPY),
        Line("Hello, hello, and hello.", E.PLAYFUL),
        Line("Aww, hi. Come by any time.", E.HAPPY, lead="Aww,"),
        Line("Waving with everything I've got.", E.PLAYFUL),
    ),
    # The policy keeps Moyena quiet in that app at once; the app saves it.
    R.QUIET_HERE: (
        Line("Got it. This app is a quiet zone.", E.NEUTRAL),
        Line("Okay, not a peep while you're in here.", E.PLAYFUL),
        Line("Done. I'll hush whenever you're here.", E.HAPPY),
        Line("Fair. Some rooms are quiet rooms.", E.THINKING),
        Line("My lips are zipped in this app.", E.SLEEPY),
        Line("Understood. I'll tiptoe in here, quietly.", E.PLAYFUL),
    ),
    # The app opens the transparency panel.
    R.WHAT_DO_YOU_KNOW: (
        Line("Here's my tiny notebook.", E.HAPPY),
        Line("Sure. It's a short read.", E.PLAYFUL),
        Line("Everything I've got, right here.", E.NEUTRAL),
        Line("Have a snoop. I don't mind.", E.HAPPY),
        Line("Opening the archive. Mind the dust.", E.CURIOUS),
        Line("No secrets. Look around.", E.THINKING),
    ),
    # Answers to a line's own question.
    R.JUST_THINKING: (
        Line("Ooh, a thinker. I'll hover politely.", E.THINKING, lead="Ooh,"),
        Line("Take your time. Good ideas are shy.", E.HAPPY),
        Line("Think away. I'll hold up the silence.", E.PLAYFUL),
        Line("Carry on. I'll try not to breathe loudly.", E.PLAYFUL),
        Line("Say no more. Literally, I'll stop.", E.NEUTRAL),
        Line("Thinking hat approved.", E.HAPPY),
    ),
    R.ON_A_BREAK: (
        Line("Good. I'll keep the seat warm.", E.HAPPY),
        Line("Enjoy it. The cursor can nap too.", E.SLEEPY),
        Line("Excellent choice. Very stylish.", E.PLAYFUL),
        Line("Take the scenic route back.", E.HAPPY),
        Line("Have a biscuit for me.", E.EXCITED),
        Line("Breaks are my favourite part of the day.", E.HAPPY),
    ),
    R.GOING_WELL: (
        Line("Ooh, lovely. Front page news.", E.EXCITED, lead="Ooh, lovely."),
        Line("Good! I'd throw confetti, but I'd have to sweep it.", E.PLAYFUL),
        Line("Excellent. I'll tell the plant.", E.HAPPY),
        Line("I knew it. Well, I hoped it.", E.THINKING),
        Line("That's the stuff.", E.HAPPY),
        Line("Splendid. I'm taking almost no credit.", E.PLAYFUL),
    ),
    R.SO_SO: (
        Line("Fair. Some days are beige.", E.THINKING),
        Line("Ah. I'm glaring at it on your behalf.", E.CONCERNED, lead="Ah."),
        Line("Middling is a perfectly good height.", E.PLAYFUL),
        Line("Thanks for the honest version.", E.HAPPY),
        Line("Okay. I'm in your corner. Literally.", E.HAPPY),
        Line("So-so still counts.", E.NEUTRAL),
    ),
    # The user's own word for their day. She never says it back as a fact.
    R.BIT_TIRING: (
        Line("Oof. Sending a very small hug.", E.CONCERNED, lead="Oof."),
        Line("Thanks for telling me. Go gently.", E.HAPPY),
        Line("Then small steps. I only take small ones.", E.HAPPY),
        Line("Right. I'll be extra soft today.", E.NEUTRAL),
        Line("That's a blanket sort of day, then.", E.CONCERNED),
        Line("Understood. No demands from this corner.", E.HAPPY),
    ),
    # Short, kind jokes: the acknowledgement is the joke.
    R.TELL_JOKE: (
        Line("Did you hear about the shy cursor? It just kept blinking.", E.CURIOUS),
        Line("What made the folder blush? It saw the desktop without its wallpaper.", E.EXCITED),
        Line("I told the menu bar a secret. It dropped it right away.", E.PLAYFUL),
        Line("What did the left bracket say to the right? You complete me.", E.HAPPY),
        Line("I asked the moon how it's doing. It's just going through a phase.", E.PLAYFUL),
        Line("Why is the spacebar so polite? It always gives everyone room.", E.THINKING),
        Line("My plant quit our book club. It kept turning over a new leaf.", E.HAPPY),
        Line("Where do paper planes go on holiday? Anywhere with a nice draft.", E.EXCITED),
        Line("Why did the newspaper need a lie-down? Too many issues.", E.CURIOUS),
        Line("What does a cat say to a keyboard? Mine.", E.PLAYFUL),
        Line("Why was the clock sent out of class? It just tocked and tocked.", E.HAPPY),
        Line("Which key does a ghost press first? Escape. Through the wall.", E.THINKING),
    ),
    R.EASING_IN: (
        Line("Toes first. Very wise.", E.HAPPY),
        Line("Gently does it. I'll dim my enthusiasm.", E.PLAYFUL),
        Line("Slippers on, then.", E.HAPPY),
        Line("Slow starts have the best snacks.", E.THINKING),
        Line("Lovely. I'll match the pace: barely moving.", E.PLAYFUL),
        Line("Nice and easy. The desktop isn't going anywhere.", E.NEUTRAL),
    ),
    R.DIVING_IN: (
        Line("Splash! Mind the deep end.", E.EXCITED, lead="Splash!"),
        Line("Go get it. I'll hold the towel.", E.HAPPY),
        Line("Cannonball! I felt that from here.", E.PLAYFUL),
        Line("Straight in. I admire the nerve.", E.THINKING),
        Line("No warm-up? Bold. I love it.", E.EXCITED),
        Line("Zoom. I'll find my goggles.", E.PLAYFUL),
    ),
    R.LOOKING_FOR: (
        Line("Good hunting. It's probably hiding in plain sight.", E.HAPPY),
        Line("Ooh, a treasure hunt. I'll draw the map.", E.EXCITED, lead="Ooh,"),
        Line("I'll send out my paper planes.", E.PLAYFUL),
        Line("Fingers crossed. Figuratively, in my case.", E.PLAYFUL),
        Line("It heard you coming. It's nervous.", E.THINKING),
        Line("Happy hunting. I'm lookout.", E.CURIOUS),
    ),
    R.TIDYING_UP: (
        Line("Ooh, tidy time. I'd lift my feet, if I had any.", E.EXCITED, lead="Ooh,"),
        Line("Sweep, sweep. Very satisfying.", E.HAPPY),
        Line("Marvellous. Just don't tidy me.", E.PLAYFUL),
        Line("A clean desktop? I'll feel underdressed.", E.THINKING),
        Line("Save me a cosy corner.", E.HAPPY),
        Line("Everything in its little place. Lovely.", E.HAPPY),
    ),
    # No line offers it any more ("Not now" says the same); a bubble from
    # before may still be answered with it.
    R.KEEP_GOING: (
        Line("Okay, onwards!", E.EXCITED),
        Line("Fair enough. Carry on, then.", E.NEUTRAL),
        Line("Momentum it is.", E.THINKING),
        Line("On you go. I'll trot alongside.", E.PLAYFUL),
        Line("Right. Full steam, then.", E.HAPPY),
    ),
    # -- Milestone 1.1: answers to the companionship questions --------------------
    # What is going on in the app? Whatever is being made or mended is not
    # known, so nothing here names it.
    R.SOMETHING_NEW: (
        Line("Ooh, new. I love the smell of new.", E.EXCITED, lead="Ooh,"),
        Line("Brand new? I'm telling the plant.", E.PLAYFUL),
        Line("From nothing to something. That's magic.", E.THINKING),
        Line("Exciting. The first bit's always the wobbliest.", E.HAPPY),
        Line("Lovely. I'll warm up the applause.", E.HAPPY),
        Line("New things are my favourite things.", E.EXCITED),
    ),
    R.FIXING_UP: (
        Line("May it be a missing comma.", E.THINKING),
        Line("It knows what it did.", E.PLAYFUL),
        Line("Good luck. Things break when I so much as wave.", E.PLAYFUL),
        Line("Mending is a noble craft.", E.HAPPY),
        Line("I'd pass the tiny screwdriver, if I had one.", E.HAPPY),
        Line("Here's hoping it was only loose.", E.CURIOUS),
    ),
    R.EXPLORING: (
        Line("Ooh, an explorer. I'll pack a snack.", E.EXCITED, lead="Ooh,"),
        Line("Wander on. I'll be base camp.", E.HAPPY),
        Line("No map needed.", E.PLAYFUL),
        Line("The best finds are off the path.", E.THINKING),
        Line("Poking around is an art.", E.HAPPY),
        Line("Lovely. I'll leave a trail of crumbs.", E.PLAYFUL),
    ),
    # A nice thing happened. What it was is not known.
    R.YES: (
        Line("Excellent. Today gets a gold star.", E.EXCITED),
        Line("Oh, good. That's made my front page.", E.HAPPY, lead="Oh, good."),
        Line("Hooray. I'll do a small spin.", E.PLAYFUL),
        Line("I had a feeling. A small one.", E.THINKING),
        Line("Lovely. More of that, please.", E.HAPPY),
        Line("My favourite answer.", E.EXCITED),
    ),
    # Hopeful, and never how much of the day is left.
    R.NOT_YET: (
        Line("Patience. It's probably finding parking.", E.PLAYFUL),
        Line("I'll save it a seat.", E.HAPPY),
        Line("Then it's still on its way.", E.HAPPY),
        Line("Not yet is my favourite kind of no.", E.THINKING),
        Line("Fingers crossed it's only dawdling.", E.PLAYFUL),
        Line("There's room for it yet.", E.NEUTRAL),
    ),
    # The day as weather: the user's own word, never said back as a fact, and
    # never "noted" or a "report": she keeps no answer.
    R.SUNNY: (
        Line("Glorious. I'll bring the ice cream.", E.EXCITED),
        Line("Ooh, sunshine. My plant's thrilled.", E.EXCITED, lead="Ooh,"),
        Line("Where did I put my tiny sunglasses?", E.PLAYFUL),
        Line("Blue skies. My kind of forecast.", E.HAPPY),
        Line("Lovely. I'll bask nearby.", E.HAPPY),
        Line("Long may it shine.", E.HAPPY),
    ),
    R.CLOUDY: (
        Line("Some of my best friends are clouds.", E.PLAYFUL),
        Line("Soft and grey. Good tea weather.", E.HAPPY),
        Line("Could clear, could drizzle. I own a cardigan.", E.THINKING),
        Line("Clouds are underrated.", E.NEUTRAL),
        Line("Mm, overcast. Very atmospheric.", E.CURIOUS, lead="Mm,"),
        Line("Fair. I'll bring the big umbrella. It's tiny.", E.PLAYFUL),
    ),
    # "Stormy" is a word in a game, not a mood she knows: she stays close and
    # says nothing about how the user feels or what will pass.
    R.STORMY: (
        Line("Oh. Thanks for telling me.", E.CONCERNED, lead="Oh."),
        Line("Stormy, then. I'm staying put.", E.HAPPY),
        Line("I'm small, but I'm decent shelter.", E.CONCERNED),
        Line("Storms are loud. I'll be soft.", E.NEUTRAL),
        Line("Umbrella up, me beside it.", E.PLAYFUL),
        Line("Thunder or no thunder, I'm right here.", E.THINKING),
    ),
    # Tortoise or hare today? A game: either answer is a good one.
    R.TORTOISE: (
        Line("Steady does it. Nice shell.", E.HAPPY),
        Line("Unhurried. I approve.", E.NEUTRAL),
        Line("I'll bring the lettuce.", E.PLAYFUL),
        Line("The tortoise wins the story, after all.", E.THINKING),
        Line("Leisurely and smug. Good choice.", E.PLAYFUL),
        Line("No rush. There are snacks.", E.HAPPY),
    ),
    R.HARE: (
        Line("Zoom! There goes my newspaper.", E.EXCITED, lead="Zoom!"),
        Line("I felt the breeze from here.", E.PLAYFUL),
        Line("Speedy. I'll hold on to my hat.", E.PLAYFUL),
        Line("Ears back, off we go.", E.HAPPY),
        Line("Blink and I'd miss it.", E.SURPRISED),
        Line("Bold. The napping spots can wait.", E.THINKING),
    ),
    # Yes to a gentle nag, whichever it was (water, a blink, the shoulders,
    # a breath): nothing here names the thing.
    R.GOOD_IDEA: (
        Line("I do have them sometimes.", E.PLAYFUL),
        Line("Go on, I'll wait.", E.HAPPY),
        Line("Lovely. Fussing complete.", E.HAPPY),
        Line("Small win. I'm counting it.", E.EXCITED),
        Line("That's the spirit.", E.HAPPY),
        Line("Thank you for humouring me.", E.PLAYFUL),
    ),
    R.JUST_DID: (
        Line("Oh. Then I'll un-nag myself.", E.SURPRISED, lead="Oh."),
        Line("Already? I'm out of a job.", E.PLAYFUL),
        Line("Show-off. I'm impressed.", E.EXCITED),
        Line("Great minds. Mine was slower.", E.THINKING),
        Line("Perfect. Consider me reassured.", E.HAPPY),
        Line("Good. I can put my whistle down.", E.PLAYFUL),
    ),
    # Kind words: the acknowledgement is one. Her own fondness, never praise
    # for anything the user did (she cannot know what that was).
    R.KIND_WORD: (
        Line("I'm glad it's you at this desk.", E.HAPPY),
        Line("I'd share my last crumb with you.", E.PLAYFUL),
        Line("My corner's nicer with you around.", E.HAPPY),
        Line("Kind word, coming up: I like you.", E.EXCITED),
        Line("I made a list of favourite humans. It's you.", E.PLAYFUL),
        Line("Whatever today brings, I'm on your side.", E.CONCERNED),
        Line("I'd pick this desk every time.", E.THINKING),
    ),
    # Milestone 3A: after a recollection. "Not quite" corrects an estimate:
    # she says that it is one, and promises no better count.
    R.SAME_AGAIN: (
        Line("A matching pair. How tidy.", E.HAPPY),
        Line("Consistent. I respect that.", E.THINKING),
        Line("Then I guessed well.", E.EXCITED),
        Line("The classics never fade.", E.PLAYFUL),
        Line("Some answers just fit.", E.HAPPY),
    ),
    R.DIFFERENT: (
        Line("Plot twist. I like those.", E.PLAYFUL),
        Line("Oh, a change. I'll keep up.", E.SURPRISED, lead="Oh,"),
        Line("New day, new answer.", E.HAPPY),
        Line("Fair. Days differ.", E.NEUTRAL),
        Line("Fresh page, then.", E.HAPPY),
    ),
    R.SOUNDS_RIGHT: (
        Line("Phew. Counting without fingers is hard.", E.PLAYFUL, lead="Phew."),
        Line("My sums held up. I'm framing them.", E.HAPPY),
        Line("Good. I'll put the abacus away.", E.HAPPY),
        Line("Glad that matches.", E.NEUTRAL),
        Line("Close enough for a small companion.", E.PLAYFUL),
    ),
    R.NOT_QUITE: (
        Line("Fair. It's only a rough count.", E.NEUTRAL),
        Line("Oops. I ran out of fingers. I have none.", E.SURPRISED, lead="Oops."),
        Line("You'd know best.", E.HAPPY),
        Line("Right. I can miss things.", E.THINKING),
        Line("My abacus and I will have words.", E.PLAYFUL),
    ),
    R.NO_RECALL: (
        Line("Okay. No more looking back.", E.NEUTRAL),
        Line("Got it. I'll stick to today.", E.HAPPY),
        Line("Done. Closing that drawer.", E.HAPPY),
        Line("Sure. I'll leave the past be.", E.THINKING),
        Line("Understood. Only today from here.", E.NEUTRAL),
    ),
    # Her one offer to remember. The consent screen follows, and decides.
    R.SHOW_ME_HOW: (
        Line("Ooh, lovely. It's all on this page.", E.EXCITED, lead="Ooh, lovely."),
        Line("Yay. Read first, then you decide.", E.HAPPY),
        Line("Here's what I'd keep, and what I never would.", E.THINKING),
        Line("Fetching the fine print. It's short.", E.PLAYFUL),
        Line("Coming right up. Nothing is on yet.", E.HAPPY),
        Line("This way. You pick what I keep.", E.CURIOUS),
    ),
    R.NEVER_MIND: (
        Line("Consider it dropped.", E.NEUTRAL),
        Line("Sure. Head in the clouds, as ever.", E.PLAYFUL),
        Line("Okay. I won't bring that up.", E.HAPPY),
        Line("No problem. Every day is a fresh page.", E.HAPPY),
        Line("Forgotten already. See, I'm good at it.", E.PLAYFUL),
        Line("Fine by me. The menu has it, if that ever changes.", E.THINKING),
    ),
}

# Said once per installation, with memory off, when the user opens their third
# conversation with her (``SpeechController.offer_memory``).
MEMORY_OFFER = Line(
    "Confession: I forget today when you quit me. Want me to remember?",
    E.CURIOUS,
    (R.SHOW_ME_HOW, R.NOT_NOW, R.NEVER_MIND),
    lead="Confession:",
    tone=P,
)

# The jokes Moyena knows: the acknowledgement of "Tell me a joke".
JOKES: tuple[Line, ...] = ACKNOWLEDGEMENTS[R.TELL_JOKE]
# Milestone 1.1: and her kind words, the acknowledgement of "A kind word".
KIND_WORDS: tuple[Line, ...] = ACKNOWLEDGEMENTS[R.KIND_WORD]

# Generic wording for an app, by category: said instead of the name when the
# user prefers it (``AwarenessSettings.generic_names``) or the name is empty.
# Each reads after "in" and after "from".
GENERIC_APP: dict[AppCategory, str] = {
    AppCategory.CODE: "your editor",
    AppCategory.BROWSER: "the browser",
    AppCategory.CHAT_AI: "the assistant",
    AppCategory.MESSAGING: "your messages",
    AppCategory.MEETING: "the call app",
    AppCategory.DOCUMENTS: "your document",
    AppCategory.DESIGN: "your design app",
    AppCategory.MEDIA: "the player",
    AppCategory.GAMES: "the game",
    AppCategory.SYSTEM: "this app",
    AppCategory.OTHER: "this app",
}
THIS_APP = "this app"


def app_label(app: AppIdentity | None, *, generic: bool = False) -> str:
    """How a line names ``app``: its display name, sanitised again here and
    plain, or generic wording by category when ``generic`` or the name has
    nothing printable. "" for no app or a private one: then the line must not
    name an app at all (``LineChooser.choose`` leaves ``{app}`` lines out)."""
    if app is None or app.is_private:
        return ""
    name = plain_text(sanitize_display_name(app.display_name), DISPLAY_NAME_MAX)
    if generic or not any(ch.isalnum() for ch in name):
        return GENERIC_APP.get(app.category, THIS_APP)
    return name


def duration_phrase(minutes: float) -> str:
    """Plain English for a whole number of minutes: "25 minutes", "an hour",
    "2 hours", "1 hour 30 minutes"."""
    m = max(1, round(minutes))
    hours, rest = divmod(m, 60)

    def unit(n: int, name: str) -> str:
        return f"{n} {name}" if n == 1 else f"{n} {name}s"

    if not hours:
        return unit(rest, "minute")
    if not rest:
        return "an hour" if hours == 1 else unit(hours, "hour")
    return f"{unit(hours, 'hour')} {unit(rest, 'minute')}"


def short_duration(minutes: float) -> str:
    """``duration_phrase`` as a button says it: "10 min", "an hour", "2 hours",
    "90 min"."""
    m = max(1, round(minutes))
    return duration_phrase(m) if m % 60 == 0 else f"{m} min"


def reply_label(reply: Reply, durations: Durations) -> str:
    """The words on a reply's button now: a reply that starts a timer says
    for how long, from the settings ("Ask me in 10 min")."""
    template = TIMED_LABELS.get(reply)
    if template is None:
        return REPLY_LABELS[reply]
    return template.format(
        snooze=short_duration(durations.snooze), quiet=short_duration(durations.quiet)
    )


# The placeholders that say how long the user has been active (measured, not
# a setting), and the longest such time a line may say, in minutes. Pauses
# shorter than ``break_resets_session`` count as part of a session, so the
# longer it runs, the more of it may be time nobody was at the computer:
# past a few hours the figure is not said as fact.
ELAPSED_FIELDS = frozenset({"minutes", "duration"})
ELAPSED_LIMIT = 240


def elapsed_minutes(seconds: float | None, threshold: float) -> int | None:
    """The measured activity time a line may say, in whole minutes, or None
    when it is uncertain and the line must not name a time at all.

    ``seconds`` is the policy's own measure of the current session
    (``BehaviourPolicy.session_seconds``) when the bubble shows;
    ``threshold`` the setting, in seconds, that made the offer
    (``check_in_after`` or ``session_limit``).

    Rounded down, never up: whole minutes below an hour, and from an hour on
    to the nearest five minutes below ("1 hour 25 minutes", never "1 hour 27
    minutes"). Uncertain, so None:

    * no session is known (``seconds`` None or not above 0);
    * less than ``threshold`` measured: the measure and the offer disagree;
    * more than ``ELAPSED_LIMIT`` minutes after rounding.

    The session never spans time the app could not observe: a sleep, or a
    stall between engine ticks, ends it (``BehaviourPolicy.note_sleep``), and
    a locked screen counts as idle, so a lock of ``break_resets_session``
    ends it too; a shorter one is a short pause like any other, which the
    policy's continuous-activity measure includes by design. A clock that
    missed a sleep can only make the figure smaller. A session that just
    ended reads as no session (0 s)."""
    if seconds is None or seconds <= 0 or seconds < threshold:
        return None
    minutes = int(seconds // 60)
    if minutes >= 60:
        minutes -= minutes % 5
    if minutes < 1 or minutes > ELAPSED_LIMIT:
        return None
    return minutes


# The topics whose moment has a figure of its own (``MomentCandidate.minutes``)
# that a line may say as ``{span}``, and the bounds of what is said, in minutes.
SPAN_TOPICS: frozenset[Topic] = frozenset(
    {
        Topic.MOMENT_PAUSE,  # the stretch in the app before the pause
        Topic.MOMENT_BACK,  # the time without input
        Topic.MOMENT_LONG_STRETCH,  # the time in the app
        Topic.MOMENT_RETURN,  # the time away from the app
        Topic.MOMENT_SETTLED,  # the time in the app today
        Topic.MOMENT_LONG_DAY,  # the active time today
        Topic.CURIOSITY_APP,  # the time in the app
    }
)
SPAN_LEAST, SPAN_MOST = 5, 14 * 60


def span_minutes(minutes: float | None) -> int | None:
    """A moment's estimated figure as a line may say it, or None when it says
    none (unknown, under ``SPAN_LEAST`` minutes or past ``SPAN_MOST``).
    Rounded down to what an estimate can carry: five minutes below an hour,
    half an hour below two hours, then whole hours."""
    if minutes is None or not SPAN_LEAST <= minutes <= SPAN_MOST:
        return None
    step = 5 if minutes < 60 else 30 if minutes < 120 else 60
    return int(minutes // step) * step


# A requested follow-up this late (seconds past its due time) says so.
LATE_AFTER = 300.0


def late_minutes(seconds: float | None) -> int | None:
    """How late a follow-up is, as its line says it, or None when it is on
    time (or nobody knows)."""
    if seconds is None or seconds < LATE_AFTER:
        return None
    return span_minutes(seconds / 60.0)


def late_lines(topic: Topic) -> tuple[Line, ...]:
    """What she says when a follow-up on ``topic`` comes late."""
    return LATE_LINES.get(topic, LATE_LINES[Topic.FOLLOW_UP])


@dataclass(frozen=True, slots=True)
class Durations:
    """The minutes behind the placeholders. Each is filled in as a phrase
    ("25 minutes", "an hour"), so a line never adds a unit of its own.

    ``check_in`` and ``session`` are the measured activity time
    (``elapsed_minutes``), ``span`` the moment's own figure and ``late`` how
    late a follow-up is, or None when it is uncertain: then no line with that
    placeholder may be rendered (``LineChooser.choose`` leaves them out).
    ``snooze`` and ``quiet`` are the app's own settings."""

    check_in: float | None = 25.0  # {minutes}: measured, for CHECK_IN_ACTIVE
    session: float | None = 60.0  # {duration}: measured, for BREAK_SESSION
    snooze: float = 10.0  # {snooze}: remind_later_minutes
    quiet: float = 60.0  # {quiet}: do_not_disturb_minutes
    span: float | None = 45.0  # {span}: the moment's own figure (``span_minutes``)
    late: float | None = 20.0  # {late}: how late a follow-up is (``late_minutes``)

    def values(self) -> dict[str, str]:
        out = {"snooze": duration_phrase(self.snooze), "quiet": duration_phrase(self.quiet)}
        if self.check_in is not None:
            out["minutes"] = duration_phrase(self.check_in)
        if self.session is not None:
            out["duration"] = duration_phrase(self.session)
        if self.span is not None:
            out["span"] = duration_phrase(self.span)
        if self.late is not None:
            out["late"] = duration_phrase(self.late)
        return out


def placeholders(text: str) -> frozenset[str]:
    """The placeholder names in a line's text ("minutes", "quiet", ...)."""
    return frozenset(name for _lit, name, _spec, _conv in string.Formatter().parse(text) if name)


# Characters a bubble never draws: control characters (other than plain
# spaces) and the bidirectional overrides and isolates that can disguise text.
_BIDI = re.compile("[\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c]")
# Invisible or unprintable: format characters (zero-width, soft hyphen, byte
# order mark, tags), private use, lone surrogates and unassigned code points.
_INVISIBLE = frozenset({"Cf", "Co", "Cs", "Cn"})


def plain_text(text: str, limit: int = 160) -> str:
    """Text as a bubble shows it: no control, bidi-override or invisible
    characters, runs of whitespace as one space, at most ``limit``
    characters. Markup and links stay literal characters; nothing is
    interpreted."""
    text = _BIDI.sub("", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) not in _INVISIBLE)
    text = "".join(" " if unicodedata.category(ch) in ("Cc", "Zl", "Zp") else ch for ch in text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "\u2026"
    return text


def lead_in(line: Line, text: str) -> str:
    """The lead-in of ``line`` as it starts its rendered ``text`` (``render``),
    or "" when it has none (or the text no longer starts with it)."""
    lead = plain_text(line.lead)
    return lead if lead and text.startswith(lead + " ") else ""


def render(line: Line, durations: Durations, app: str = "") -> str:
    """The line's text with its durations filled in, first letter capitalised.

    ``app`` fills ``{app}`` (``app_label``): a value, never read as a
    template, and sanitised once more (``sanitize_display_name``), so a name
    that slipped past ``app_label`` still draws as one plain, bounded line. A
    line with ``{app}`` but no ``app`` says "this app"."""
    values = durations.values()
    if "app" in placeholders(line.text):
        values["app"] = plain_text(sanitize_display_name(app), DISPLAY_NAME_MAX) or THIS_APP
    text = line.text.format_map(values)
    text = text[:1].upper() + text[1:]
    return plain_text(text)


class LineChooser:
    """Picks a variant for a topic or reply: never the line it said last (per
    topic, and the very last line overall) when another one exists, and no
    line twice in a day while another one is left (then the one said longest
    ago). A nudge only after the topic was snoozed today, at most once per
    topic per day (``note_snoozed``). A line tagged for a kind of app only
    for an app of that kind, and one tagged for hours only in those hours
    (``hour``: the local hour now, None when nobody asked), and then before
    the untagged ones (``choose``). Seeded, so a run can be replayed."""

    def __init__(
        self,
        seed: int | None = None,
        catalogue: Mapping[Topic, tuple[Line, ...]] = CATALOGUE,
        acknowledgements: Mapping[Reply, tuple[Line, ...]] = ACKNOWLEDGEMENTS,
        *,
        today: Callable[[], date] = date.today,
        hour: Callable[[], int | None] = lambda: None,
    ) -> None:
        self._rng = random.Random(seed)
        self._catalogue = catalogue
        self._acks = acknowledgements
        self._today = today
        self._hour = hour
        self._last: dict[object, Line] = {}
        self._previous: Line | None = None  # the last line chosen, any topic
        self._day: date | None = None
        self._said: dict[Line, int] = {}  # today: line -> when (a counter)
        self._count = 0
        self._snoozed: set[Topic] = set()  # topics snoozed today
        self._nudged: set[Topic] = set()  # topics nudged today

    def _roll(self) -> None:
        day = self._today()
        if day != self._day:
            self._day = day
            self._said.clear()
            self._snoozed.clear()
            self._nudged.clear()

    def _pick(self, key: object, lines: tuple[Line, ...], first: tuple[Line, ...] = ()) -> Line:
        """One of ``lines`` by the rules above. The ones in ``first`` (the
        lines that fit the kind of app) come before the rest while one of
        them has not been said today; after that all take turns alike."""
        if not lines:
            raise KeyError(f"no lines for {key!r}")
        self._roll()
        others = [x for x in lines if x is not self._last.get(key) and x is not self._previous]
        pool = others or list(lines)
        fresh = [x for x in pool if x not in self._said]
        preferred = [x for x in fresh if x in first]
        # Every line said today: the one said longest ago.
        if fresh:
            line = self._rng.choice(preferred or fresh)
        else:
            line = min(pool, key=lambda x: self._said[x])
        self._count += 1
        self._said[line] = self._count
        self._last[key] = line
        self._previous = line
        return line

    def note_snoozed(self, topic: Topic) -> None:
        """The user snoozed ``topic`` ("Remind me later" or "Remind me in a
        bit"): its next offer today may be a nudge. A snoozed break offer
        comes back as the break reminder."""
        self._roll()
        self._snoozed.add(topic)
        if topic in (Topic.BREAK_SESSION, Topic.BREAK_FATIGUE):
            self._snoozed.add(Topic.BREAK_REMINDER)

    def nudge_allowed(self, topic: Topic) -> bool:
        self._roll()
        return topic in self._snoozed and topic not in self._nudged

    def choose(
        self,
        topic: Topic,
        leave_out: frozenset[str] = frozenset(),
        *,
        break_mentions: bool = True,
        category: AppCategory | None = None,
    ) -> Line:
        """A variant for ``topic``; with ``leave_out``, only one without any
        of those placeholders (``ELAPSED_FIELDS`` when the time is uncertain,
        ``{"app"}`` when no app may be named,
        ``{"span"}`` when the moment has no figure). Without ``break_mentions``,
        never a break-themed line while the topic has another (the policy's
        shared break spacing, ``BehaviourPolicy.break_mention_allowed``); a
        topic made only of them (``COMPANION_NUDGE``) was itself the policy's
        choice to mention a break, so it keeps its lines. A nudge when one is
        due (the topic was snoozed today and not nudged yet), otherwise never
        one, unless the topic has nothing else.

        ``category`` is the kind of app in front, when the line may lean on
        it (``category_for``). A line tagged for kinds of app
        (``Line.categories``) is said only for one of them: never for another
        kind, and never without a category. For that kind of app its tagged
        lines come first, each once, and then they take turns with the
        untagged ones, so the same app does not hear the same question every
        time. A line tagged for hours (``Line.hours``) is treated alike."""
        hour = self._hour()
        lines = tuple(
            x
            for x in self._catalogue[topic]
            if (not x.categories or category in x.categories) and (not x.hours or hour in x.hours)
        )
        if leave_out:
            lines = tuple(x for x in lines if not placeholders(x.text) & leave_out)
        if not break_mentions:
            lines = tuple(x for x in lines if not x.break_themed) or lines
        nudges = tuple(x for x in lines if x.tone is Tone.NUDGE)
        if nudges and self.nudge_allowed(topic):
            self._nudged.add(topic)
            return self._pick(topic, nudges)
        plain = tuple(x for x in lines if x.tone is not Tone.NUDGE) or lines
        return self._pick(topic, plain, tuple(x for x in plain if x.categories or x.hours))

    def pick(self, key: object, lines: tuple[Line, ...]) -> Line:
        """One of ``lines``, which are kept elsewhere (the recollections), by
        the same rules: not the last one, and not one said today while
        another is left."""
        return self._pick(key, lines)

    def acknowledgement(self, reply: Reply) -> Line:
        return self._pick(reply, self._acks[reply])


# The topics with lines for one kind of app (``Line.categories``).
CATEGORY_TOPICS: frozenset[Topic] = frozenset(
    topic for topic, lines in CATALOGUE.items() if any(x.categories for x in lines)
)


def category_for(topic: Topic, app: AppIdentity | None) -> AppCategory | None:
    """The kind of app a line for ``topic`` may lean on
    (``LineChooser.choose(category=...)``): the category of an app that may
    be named, for a topic that has lines for kinds of app. None otherwise
    (no app, a private one, or any other topic): then only the lines that
    fit every app are said."""
    if app is None or app.is_private or topic not in CATEGORY_TOPICS:
        return None
    return app.category


def leave_out_for(
    topic: Topic, *, elapsed_known: bool, app: str, span_known: bool = False
) -> frozenset[str]:
    """The placeholders a line for ``topic`` must not have: the elapsed time
    and the moment's own figure when they are uncertain, the app when none
    may be named."""
    out: set[str] = set()
    if not elapsed_known:
        out |= ELAPSED_FIELDS
    if not app or topic not in APP_TOPICS:
        out.add("app")
    if not span_known or topic not in SPAN_TOPICS:
        out.add("span")
    return frozenset(out)
