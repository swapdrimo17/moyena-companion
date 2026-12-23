"""The predefined lines Moyena may say, as reviewed data. No Qt.

Every proactive request has a ``Topic`` (decided by the behaviour policy).
Each main topic has about ten short variants here (the rarer ones, a hello
after a quiet stretch, the camera-evidence break offer and the reminder,
about seven); each variant carries one of the character's 12 expressions and
the replies its bubble offers. After a click, a short acknowledgement line
(six to nine per reply, and a dozen jokes, also here) answers it.

Voice: a small friend on the desktop. Warm, light, a little playful; never
robotic ("You have been active for N minutes"), never baby talk.

Rules the lines keep (``tests/test_dialogue_catalogue.py`` checks them):

* Accurate words. Computer activity is not proof of work: no line states
  that the user is working, busy or productive (it may *ask* "Still
  working?"). Nothing claims to know how the user feels, how tired they are,
  their health or their posture; a stretch or a pause is only ever offered.
  A quiet computer is not proof that anyone left, so only a camera-confirmed
  return (``GREET_RETURN``) says "welcome back". No line says what the user
  is doing or how well.
* Promises that hold. "I'll stay quiet" only answers Don't disturb (shown
  as "Quiet time" on the bubble; it holds everything proactive for
  ``{quiet}``); "I'll ask again" only answers Remind me later (offered only
  while a re-offer is left).
* Numbers only through placeholders. No line has a digit or a number word;
  every duration is a placeholder the app fills in, and a topic may use only
  the one it has. The two elapsed times, ``{minutes}`` for
  ``CHECK_IN_ACTIVE`` and ``{duration}`` for ``BREAK_SESSION``, are the
  activity time the policy measured for the current session when the bubble
  shows (``elapsed_minutes``: rounded down, never more than was measured),
  so a bubble held back by a cooldown or quiet time still says the real
  time. When that figure is uncertain the app picks a variant without the
  placeholder (``LineChooser.choose``), so every such topic keeps at least
  two of those. ``{snooze}`` for the Remind me later answer and ``{quiet}``
  for the Don't disturb answer say what the app will do, so they come from
  its settings.
* Varied: no line twice in a topic, no two variants of a topic opening with
  the same two words, at most a third of them with "!" (never "!!"), at most
  two playful sounds ("psst", "hehe") per topic, no emoji.
* Short: a line fits a small bubble (``MAX_LINE``, with the longest
  durations it can be given: ``ELAPSED_LIMIT`` for the elapsed times, the
  settings' bounds for the others), a label a small button.
* Lead-ins are data. A line may mark its opening interjection (``lead``:
  "Psst\u2026", "Hi again.", "Hehe,") for the bubble to set apart; it is
  exactly how the text starts, a few words ending before a space, with no
  placeholder. The bubble never guesses one from the text.
* Plain text only. The bubble draws text literally; markup is not markup.
  The only character outside ASCII is the ellipsis.
* No line is said twice in a row (``LineChooser``), and none twice in a day
  while another is left.

Milestone 1, context moments and the conversation after a click:

* Every moment topic and every conversation topic has at least eight
  variants, each tagged with a ``Tone``: warm, curious, playful or nudge.
  Lines ask; they never state what the user is doing: every one of them is a
  question. Nothing says the user is distracted, productive, lazy or wasting
  time, or what they should do. "Phone" appears only inside an open question
  that offers other possibilities too ("Still in Xcode, just thinking, or on
  a phone break?"), never as a statement and never in an acknowledgement:
  inactivity is never taken to mean phone use.
* Curiosity by default. Of the moments only ``MOMENT_LONG_STRETCH`` also
  suggests a break, in lines marked ``break_themed``; they share one spacing
  with the break offers (the policy decides,
  ``LineChooser.choose(break_mentions=...)``).
  ``MOMENT_LONG_DAY`` asks how the day is going and is never a second break
  reminder.
* Replies answer the line. Each line carries one of the ``REPLY_SETS``: the
  answers to its own question ("Still working", "Just thinking", "Taking a
  break" for a pause; "Going well", "So-so" for how something goes), each
  with acknowledgements that fit, and at most one way to quieten her
  (``feedback.SILENCERS``; "Not now" quietens nothing and may show next to
  it). Every offer leads to something that happens:
  "Tell me a joke" is answered with one of ``JOKES`` (short, original and
  kind), "What's known?" opens the transparency panel, "Ask me in a bit"
  asks again; she never offers plans, goals, help or reminders she cannot
  give.
* A nudge ("occasionally nagging") is said only after that topic was snoozed
  today, and at most once per topic per day (``LineChooser.note_snoozed``);
  only topics that offer "Ask me in a bit" have one. (``COMPANION_NUDGE`` is
  nothing but nudges; the policy paces that topic as a whole, see below.)
* The app may be named only through ``{app}``, and only in ``APP_TOPICS``.
  The name is a value given to ``render`` (``app_label``: the sanitised
  display name of a non-private app, or generic wording by category when the
  user prefers it or the name is empty), never part of a template, so no
  name can be read as a placeholder or markup. Each such topic keeps lines
  without ``{app}`` for when the app is unknown or private, and ``{app}``
  never starts a line.

Milestone 1.1, companionship (the curiosity moment's topics,
``schema.COMPANION_TOPICS``). She speaks far more often now, so these are
the lines heard most: friendly, and not a productivity check or a break
reminder.

* Every rule above holds. She knows which app is in front and for how long,
  and nothing else: no line says what the user is doing, feeling or
  thinking, and none hints at content (who they write to, what they read).
* ``CURIOSITY_APP`` asks what is going on in the app in front. Some of its
  lines fit one kind of app (``Line.categories``; never a meeting app, where
  she is silent). The kind of app is not what the user does in it (an editor
  does not prove coding, a player does not prove watching), so a tagged line
  asks all the same and its words leave a way out: "Building in Xcode,
  chasing a bug, or neither?". ``LineChooser.choose`` says a tagged line only
  for an app of that kind, and the topic keeps untagged lines, with and
  without ``{app}``, for every other case.
* ``COMPANION_CHAT`` is small talk and ``COMPANION_PLAY`` play: how the day
  feels, whether a nice thing happened yet (asked so that "Yes!" is the nice
  answer and "Not yet" a hopeful one), the day as weather or as a tortoise
  or a hare, a joke or a kind word. The time of day is not known, so no
  line or answer says how much of the day is left; the real weather is not
  known either, so the weather is always "if today were weather". She has no
  voice (a joke is read, not heard) and keeps no answer (nothing is "noted").
* ``COMPANION_CHEER`` is the one topic made of statements: a warm remark
  that asks nothing, offers no replies and claims nothing about the user.
  She speaks only of herself ("I like it here."); "you" is never the subject
  of a sentence and there is no question mark.
* ``COMPANION_NUDGE`` is the gentle nag: a sip of water, a slow blink, a
  shoulder roll. Offered, never ordered, so every line is a question; never
  "your eyes" or "your shoulders", and never eyes to rest or shoulders to
  unroll, which would claim to know how they are.
  All of its lines are ``Tone.NUDGE`` and ``break_themed``: the policy
  offers the topic only while a break mention is allowed and no break
  offer is coming soon. It has a spacing of its own: saying one does not
  start the break offers' spacing, so it never puts a break offer off.
* "A kind word" is answered with one (``KIND_WORDS``), as "Tell me a joke"
  is answered with a joke: her own fondness, never praise for anything the
  user did.
* Every line that asks shows "Not now", also next to "Not in this app" (a
  lasting setting is never the only way to say no), and where four answers
  leave room her own bubbles offer "Quiet time" as well.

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

MAX_LINE = 80  # characters, after the durations (and the longest app name) are filled in
MAX_LABEL = 16


class Tone(Enum):
    """How a line sounds. A nudge is the "occasionally nagging" one: in a
    topic that has other lines too, said only after the topic was snoozed
    today, at most once per topic per day. ``COMPANION_NUDGE`` is made of
    nudges; the policy decides when that whole topic may be said."""

    WARM = "warm"
    CURIOUS = "curious"
    PLAYFUL = "playful"
    NUDGE = "nudge"


W, C, P, N = Tone.WARM, Tone.CURIOUS, Tone.PLAYFUL, Tone.NUDGE


@dataclass(frozen=True, slots=True)
class Line:
    text: str  # may hold {minutes}, {duration}, {snooze}, {quiet} or {app} (see above)
    expression: Expression
    replies: tuple[Reply, ...] = ()
    # The line's lead-in ("Psst\u2026", "Hehe,"), if it has one: exactly how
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


REPLY_LABELS: dict[Reply, str] = {
    R.STILL_WORKING: "Still working",
    R.JUST_BROWSING: "Just browsing",
    R.DONT_DISTURB: "Quiet time",  # the Don't disturb reply (Reply.DONT_DISTURB)
    R.TAKE_BREAK: "Take a break",
    R.REMIND_LATER: "Remind me later",
    R.SKIP: "Skip",
    R.SURE: "Sure",
    R.NOT_NOW: "Not now",
    R.REMIND_IN_A_BIT: "Ask me in a bit",  # "Remind me in a bit", in the width a bubble allows
    R.JUST_SAYING_HI: "Just saying hi",
    R.QUIET_HERE: "Not in this app",  # "Not while I'm in this app"
    R.WHAT_DO_YOU_KNOW: "What's known?",  # "What do you know?", in the width a bubble allows
    R.JUST_THINKING: "Just thinking",
    R.ON_A_BREAK: "Taking a break",
    R.GOING_WELL: "Going well",
    R.SO_SO: "So-so",
    R.BIT_TIRING: "A bit tiring",
    R.TELL_JOKE: "Tell me a joke",
    R.EASING_IN: "Easing in",
    R.DIVING_IN: "Diving right in",
    R.LOOKING_FOR: "Looking for it",
    R.TIDYING_UP: "Tidying up",
    R.KEEP_GOING: "Keep going",
    # Milestone 1.1: answers to the companionship questions.
    R.SOMETHING_NEW: "Something new",
    R.FIXING_UP: "Fixing it up",
    R.EXPLORING: "Just exploring",
    R.YES: "Yes!",
    R.NOT_YET: "Not yet",
    R.SUNNY: "Sunny",
    R.CLOUDY: "Cloudy",
    R.STORMY: "Stormy",
    R.TORTOISE: "Tortoise",
    R.HARE: "Hare",
    R.GOOD_IDEA: "Good idea",
    R.JUST_DID: "Just did",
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

_CHECK = (R.STILL_WORKING, R.JUST_BROWSING, R.DONT_DISTURB)
_BREAK = (R.TAKE_BREAK, R.REMIND_LATER, R.SKIP)
# Milestone 1: every line offers answers to its own question, then the ways
# to end it in order of preference. The policy shows the ones it can keep
# (``BehaviourPolicy.offerable``): at most four, and at most one of the
# ``SILENCERS`` ("Not in this app" when the app may be made quiet, else
# "Quiet time"), always last. "Not now" is no silencer: it is shown like an
# answer, in the place the set gives it, while there is room before the
# silencer. "Ask me in a bit" is a deferral, not a silence: she comes back
# with the same question.
#
# Moments (proactive):
_PAUSE = (R.STILL_WORKING, R.JUST_THINKING, R.ON_A_BREAK, R.NOT_NOW)  # what is this pause?
_START = (R.EASING_IN, R.DIVING_IN, R.NOT_NOW)  # a gentle start, or straight in?
_HOPPING = (R.LOOKING_FOR, R.TIDYING_UP, R.NOT_NOW)  # looking for something, or tidying?
_STRETCH = (R.SURE, R.KEEP_GOING, R.REMIND_IN_A_BIT, R.QUIET_HERE)  # a break suggestion
_HOW_APP = (R.GOING_WELL, R.SO_SO, R.REMIND_IN_A_BIT, R.QUIET_HERE, R.NOT_NOW)  # how is it?
_HOW_DAY = (R.GOING_WELL, R.SO_SO, R.BIT_TIRING, R.NOT_NOW)  # how is the day?
_FOLLOW = (R.GOING_WELL, R.SO_SO, R.REMIND_IN_A_BIT, R.NOT_NOW)  # asked again, as requested
# The conversation after a click (the user's own): "Not in this app" with a
# named app in front, else "Quiet time".
_HELLO = (R.JUST_SAYING_HI, R.TELL_JOKE, R.WHAT_DO_YOU_KNOW, R.QUIET_HERE, R.DONT_DISTURB)
_PEEK = (R.TELL_JOKE, R.WHAT_DO_YOU_KNOW, R.JUST_SAYING_HI, R.QUIET_HERE, R.DONT_DISTURB)
_JOKE = (R.TELL_JOKE, R.JUST_SAYING_HI, R.QUIET_HERE, R.DONT_DISTURB)
_CHAT_HOW = (R.GOING_WELL, R.SO_SO, R.REMIND_IN_A_BIT, R.QUIET_HERE, R.DONT_DISTURB)
_CHAT_DAY = (R.GOING_WELL, R.SO_SO, R.BIT_TIRING, R.QUIET_HERE, R.DONT_DISTURB)
_CHAT_PAUSE = (R.JUST_THINKING, R.ON_A_BREAK, R.TELL_JOKE, R.QUIET_HERE, R.DONT_DISTURB)
# Milestone 1.1, companionship (the curiosity moment's topics). Every set
# has "Not now", the light refusal that silences nothing, and every one of
# its lines shows it: a set never lists more than three replies before its
# silencer. An app question that names the app or leans on its kind and asks
# how it is going (``_HOW_HERE``), and the browser's, also offer "Not in this
# app": the kinds of app a user may well want her to leave alone. They give
# up "Ask me in a bit" for it, which the two app questions that name no app
# keep (``_FOLLOW``'s answers). Where three replies leave room, a question
# about no app offers "Quiet time" too: she speaks often, and asking her for
# quiet must not need a click on her first.
_MAKING = (R.SOMETHING_NEW, R.FIXING_UP, R.EXPLORING, R.NOT_NOW)  # making, mending or looking?
_SEEKING = (R.LOOKING_FOR, R.EXPLORING, R.NOT_NOW, R.QUIET_HERE)  # after something, or exploring?
_HOW_HERE = (R.GOING_WELL, R.SO_SO, R.NOT_NOW, R.QUIET_HERE)  # how is it, in this app?
_WEATHER = (R.SUNNY, R.CLOUDY, R.STORMY, R.NOT_NOW)  # if today were weather?
_YET = (R.YES, R.NOT_YET, R.NOT_NOW, R.DONT_DISTURB)  # has a nice thing happened yet?
_LAUGH = (R.YES, R.NOT_YET, R.TELL_JOKE, R.NOT_NOW)  # laughed yet today? (she has a joke)
_TREAT = (R.TELL_JOKE, R.KIND_WORD, R.NOT_NOW, R.DONT_DISTURB)  # a joke? (or a kind word)
_PACE = (R.TORTOISE, R.HARE, R.NOT_NOW, R.DONT_DISTURB)  # tortoise or hare today?
# The gentle nag: water, a blink, a shoulder roll.
_NUDGE = (R.GOOD_IDEA, R.JUST_DID, R.NOT_NOW, R.DONT_DISTURB)
# Every reply set a line may carry, by the question it answers. The catalogue
# test checks that each line's words ask that question.
REPLY_SETS: dict[str, tuple[Reply, ...]] = {
    "check": _CHECK,
    "break": _BREAK,
    "pause": _PAUSE,
    "start": _START,
    "hopping": _HOPPING,
    "stretch": _STRETCH,
    "how_app": _HOW_APP,
    "how_day": _HOW_DAY,
    "follow": _FOLLOW,
    "hello": _HELLO,
    "peek": _PEEK,
    "joke": _JOKE,
    "chat_how": _CHAT_HOW,
    "chat_day": _CHAT_DAY,
    "chat_pause": _CHAT_PAUSE,
    "making": _MAKING,
    "seeking": _SEEKING,
    "how_here": _HOW_HERE,
    "weather": _WEATHER,
    "yet": _YET,
    "laugh": _LAUGH,
    "treat": _TREAT,
    "pace": _PACE,
    "nudge": _NUDGE,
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

CATALOGUE: dict[Topic, tuple[Line, ...]] = {
    # Camera on: it saw the user leave and come back. The only topic that
    # may say the user is back.
    Topic.GREET_RETURN: (
        Line("Welcome back!", E.HAPPY),
        Line("Oh, you're back!", E.EXCITED),
        Line("Hey, welcome back.", E.HAPPY),
        Line("There you are!", E.EXCITED),
        Line("I saved your spot. Welcome back.", E.PLAYFUL),
        Line("Look who's here. Hi again.", E.PLAYFUL),
        Line("Hello, hello. Good to see you.", E.HAPPY, lead="Hello, hello."),
        Line("Yay, company again.", E.EXCITED),
        Line("Hi again. I was just daydreaming.", E.THINKING, lead="Hi again."),
        Line("Hi, hi. Missed you a little.", E.PLAYFUL, lead="Hi, hi."),
    ),
    # Unlocked or woke after a while. Nobody is said to have left, and the
    # camera may be off, so nothing is "seen".
    Topic.GREET_RESUMED: (
        Line("Hello again!", E.HAPPY),
        Line("Oh, hi! Ready when you are.", E.HAPPY, lead="Oh, hi!"),
        Line("Hi there.", E.PLAYFUL),
        Line("Oh, we're up and running. Hi!", E.SURPRISED),
        Line("Hey, hey. Good to have company.", E.HAPPY, lead="Hey, hey."),
        Line("Lights on again. Hello.", E.PLAYFUL),
        Line("I had a little nap. Hello.", E.SLEEPY),
        Line("Right where we left off? Hi.", E.CURIOUS),
        Line("Hello, friend. I'm right here.", E.HAPPY),
        Line("Ta-da, still here. Hi.", E.PLAYFUL, lead="Ta-da,"),
    ),
    # Active for ``check_in_after``. A question, never a statement of work.
    Topic.CHECK_IN_ACTIVE: (
        Line("Psst\u2026 still at it?", E.CURIOUS, _CHECK, lead="Psst\u2026"),
        Line("Busy over there, or just browsing?", E.HAPPY, _CHECK),
        Line("{minutes} already! Still working?", E.SURPRISED, _CHECK),
        Line("Just checking in. Working, or wandering?", E.NEUTRAL, _CHECK),
        Line("It's been {minutes}. Still working, or just browsing?", E.CURIOUS, _CHECK),
        Line("Knock knock. Still busy with something?", E.PLAYFUL, _CHECK, lead="Knock knock."),
        Line("That's {minutes} of clicks and keys. Still going?", E.PLAYFUL, _CHECK),
        Line("Quick hello after {minutes}. Still working?", E.HAPPY, _CHECK),
        Line("Sorry to pop in. Still on it, or browsing?", E.CURIOUS, _CHECK),
        Line("Time check: {minutes} so far. Carrying on?", E.THINKING, _CHECK, lead="Time check:"),
    ),
    # Input again after a long quiet stretch. Reading looks the same, so no
    # "welcome back" and no "where were you". Rarer: fewer variants.
    Topic.CHECK_IN_RESUMED: (
        Line("Hello again. It was quiet here for a while.", E.HAPPY),
        Line("Oh, hi. The computer was quiet for a bit.", E.PLAYFUL),
        Line("Hi. I kept your spot warm.", E.HAPPY),
        Line("Oh! Hello there.", E.SURPRISED),
        Line("Hey, hi. I was just humming to myself.", E.PLAYFUL, lead="Hey, hi."),
        Line("Mm, I nearly dozed off. Hi!", E.SLEEPY, lead="Mm,"),
        Line("Hi again. I've been counting clouds.", E.THINKING, lead="Hi again."),
        Line("Hello, hello. I'm still here.", E.HAPPY, lead="Hello, hello."),
    ),
    # Active for ``session_limit``: an offer, never a verdict on the user.
    Topic.BREAK_SESSION: (
        Line(
            "A little breather? It's been {duration}.", E.CURIOUS, _BREAK, lead="A little breather?"
        ),
        Line("How about a tiny stretch?", E.PLAYFUL, _BREAK),
        Line("Want to pause for a moment?", E.THINKING, _BREAK),
        Line("{duration} already! Want a little break?", E.SURPRISED, _BREAK),
        Line("That's {duration} of screen time. Break, maybe?", E.HAPPY, _BREAK),
        Line("Maybe stand up and wiggle a bit?", E.PLAYFUL, _BREAK),
        Line("{duration} went by. Fancy a short pause?", E.THINKING, _BREAK),
        Line("Psst. Want to step away for a bit?", E.CURIOUS, _BREAK, lead="Psst."),
        Line("Good moment for a water refill?", E.HAPPY, _BREAK),
        Line("Shall we look out a window together?", E.CURIOUS, _BREAK),
    ),
    # Camera fatigue evidence: the words claim nothing about the user and
    # name no time. Rarer: fewer variants.
    Topic.BREAK_FATIGUE: (
        Line("How about a short break?", E.CONCERNED, _BREAK),
        Line("Maybe a good moment for a little pause?", E.CURIOUS, _BREAK),
        Line("Fancy a little breather?", E.HAPPY, _BREAK),
        Line("Pause for a sip of water?", E.HAPPY, _BREAK),
        Line("A tiny stretch, maybe?", E.PLAYFUL, _BREAK),
        Line("Shall we take a quiet moment?", E.THINKING, _BREAK),
        Line("Psst. Break, anyone?", E.PLAYFUL, _BREAK, lead="Psst."),
    ),
    # The user asked to be reminded. When the reminder comes depends on the
    # policy, so no time is named. Rarer: fewer variants.
    Topic.BREAK_REMINDER: (
        Line(
            "Here's your reminder: a little break?", E.CURIOUS, _BREAK, lead="Here's your reminder:"
        ),
        Line("Reminder time! Ready for a short break?", E.HAPPY, _BREAK),
        Line("As promised, I'm back. Break now?", E.PLAYFUL, _BREAK),
        Line("Knock knock. It's your break reminder.", E.PLAYFUL, _BREAK, lead="Knock knock."),
        Line("Okay, later is now. Little break?", E.HAPPY, _BREAK),
        Line("Ding! That's the reminder you asked for.", E.EXCITED, _BREAK, lead="Ding!"),
        Line("You said later, so here I am. Break time?", E.CURIOUS, _BREAK),
    ),
    # -- Milestone 1: context moments. Every line asks. ---------------------------
    # Curiosity by default: only MOMENT_LONG_STRETCH also suggests a break
    # (``break_themed``), and those lines share one spacing with the break
    # offers (``BehaviourPolicy.break_mention_allowed``).
    #
    # A pause after a long stretch, said while the computer is idle. An open
    # question about what the pause is, never an assumption: "phone" only
    # ever as one possibility among others, in a question.
    Topic.MOMENT_PAUSE: (
        Line("Still in {app}, just thinking, or on a phone break?", E.CURIOUS, _PAUSE, tone=C),
        Line(f"{_PSST} a quiet pause? Thinking, or a little break?", E.PLAYFUL, _PAUSE, _PSST, P),
        Line("Mid-thought, or mid-break?", E.THINKING, _PAUSE, tone=C),
        Line("Thinking it through, or a little breather?", E.HAPPY, _PAUSE, tone=C),
        Line("Hi. Still at it in {app}, or pausing?", E.HAPPY, _PAUSE, "Hi.", W),
        Line("A little pause? Still working, thinking or resting?", E.CURIOUS, _PAUSE, tone=C),
        Line("What's this pause, then? Work, thoughts or a break?", E.THINKING, _PAUSE, tone=P),
        Line("Pondering something in {app}, or taking a breather?", E.NEUTRAL, _PAUSE, tone=C),
        Line("Ooh, a pause. Big thought brewing, or a little rest?", E.EXCITED, _PAUSE, "Ooh,", P),
        Line("Just a pause? Thinking, reading, or a phone break?", E.CURIOUS, _PAUSE, tone=C),
    ),
    # A brief pause (a minute or so) inside a long stretch in one app. The
    # same open question, lighter.
    Topic.MOMENT_SHORT_PAUSE: (
        Line("A tiny pause in {app}? Thinking, or a quick break?", E.CURIOUS, _PAUSE, tone=C),
        Line("Hmm? Chewing on a thought, or a mini breather?", E.THINKING, _PAUSE, "Hmm?", P),
        Line("Brain at work, or a quick breather?", E.PLAYFUL, _PAUSE, tone=P),
        Line("Still with {app}, mulling, or a quick phone check?", E.CURIOUS, _PAUSE, tone=C),
        Line("A breath between bits, or a thought to chase?", E.HAPPY, _PAUSE, tone=W),
        Line("Did a thought wander by, or is it a mini pause?", E.THINKING, _PAUSE, tone=C),
        Line("Lost in thought, or a mini snack break?", E.PLAYFUL, _PAUSE, tone=P),
        Line("Ooh, a lull. Puzzling over something in {app}?", E.EXCITED, _PAUSE, "Ooh,", C),
        Line("Quick pause? Reading, thinking or resting?", E.CURIOUS, _PAUSE, tone=C),
    ),
    # Input again after a pause. Not "welcome back": a quiet computer is not
    # proof that anyone left.
    Topic.MOMENT_BACK: (
        Line("Oh, hi! A gentle start, or full speed?", E.HAPPY, _START, "Oh, hi!", W),
        Line("Hello again. Ease in gently, or dive right in?", E.CURIOUS, _START, tone=W),
        Line("All set for the next bit? Slowly, or full speed?", E.HAPPY, _START, tone=C),
        Line("Hey there. Gentle start or straight in?", E.PLAYFUL, _START, "Hey there.", C),
        Line("Straight back to the keys, or a slow warm-up?", E.THINKING, _START, tone=C),
        Line("Did the pause do some good? Easing in now?", E.CURIOUS, _START, tone=C),
        Line(f"{_PSST} slow start or full speed?", E.PLAYFUL, _START, _PSST, P),
        Line("Picking things up? Tiptoe in, or full steam ahead?", E.EXCITED, _START, tone=P),
        Line("Back at it? Little steps, or all in?", E.NEUTRAL, _START, tone=C),
    ),
    # A long time in one app, said at a break point. The only moment that may
    # suggest a break, and then only as an offer; the app proves nothing
    # about what is being done in it.
    Topic.MOMENT_LONG_STRETCH: (
        Line(
            "Long stretch in {app}? How about a stretch?",
            E.CURIOUS,
            _STRETCH,
            tone=W,
            break_themed=True,
        ),
        Line(
            f"{_PSST} look up from {{app}} for a little break?",
            E.PLAYFUL,
            _STRETCH,
            _PSST,
            P,
            break_themed=True,
        ),
        Line(
            "How about a sip of water before more {app}?",
            E.HAPPY,
            _STRETCH,
            tone=W,
            break_themed=True,
        ),
        Line(
            "Fancy a window break before more {app}?",
            E.THINKING,
            _STRETCH,
            tone=W,
            break_themed=True,
        ),
        Line("Still happy in {app}? How's it going?", E.HAPPY, _HOW_APP, tone=C),
        Line("Deep in {app}? How's it treating you?", E.CURIOUS, _HOW_APP, tone=C),
        Line("Long haul, huh? Going well so far?", E.THINKING, _HOW_APP, tone=C),
        Line("How's the long haul going?", E.NEUTRAL, _HOW_APP, tone=P),
        Line("Hey, me again. How's {app} going now?", E.CONCERNED, _HOW_APP, "Hey,", N),
    ),
    # Many switches in a few minutes. Never "distracted": a search, a
    # comparison or a tidy-up looks the same, so she asks which.
    Topic.MOMENT_SWITCHING: (
        Line("Window hopping? Hunting for something?", E.CURIOUS, _HOPPING, tone=C),
        Line("Looking for something, or just tidying up?", E.THINKING, _HOPPING, tone=C),
        Line("Lively little desktop, huh? Searching or sorting?", E.EXCITED, _HOPPING, tone=P),
        Line(
            "Window shuffle! Looking for a thing, or tidying?",
            E.PLAYFUL,
            _HOPPING,
            "Window shuffle!",
            P,
        ),
        Line("Lots of hopping? On a hunt, or a tidy-up?", E.HAPPY, _HOPPING, tone=C),
        Line("Is it a search party or a spring clean?", E.PLAYFUL, _HOPPING, tone=P),
        Line("Chasing down a file, or clearing the decks?", E.THINKING, _HOPPING, tone=C),
        Line(f"{_PSST} lost something, or rearranging?", E.CURIOUS, _HOPPING, _PSST, W),
    ),
    # The first activity of the day. The time of day is not known.
    Topic.MOMENT_FIRST: (
        Line("First hello today? Hi! Ease in, or dive right in?", E.EXCITED, _START, tone=W),
        Line("Hi, hi. Shall we start the day gently?", E.HAPPY, _START, "Hi, hi.", W),
        Line("Hello, desk buddy. Slow start or speedy start?", E.PLAYFUL, _START, tone=C),
        Line("Oh, hello. A gentle warm-up, or straight in?", E.CURIOUS, _START, "Oh, hello.", C),
        Line("New day, fresh page. Tiptoe or cannonball?", E.PLAYFUL, _START, tone=P),
        Line("Ready for a nice, calm start? Or full speed?", E.CURIOUS, _START, tone=W),
        Line("How shall we begin today: softly or boldly?", E.THINKING, _START, tone=C),
        Line("A brand new day? Easy does it, or all go?", E.HAPPY, _START, tone=P),
    ),
    # Back to an app used earlier today.
    Topic.MOMENT_RETURN: (
        Line("In {app} once more? How's it going in there?", E.CURIOUS, _HOW_APP, tone=C),
        Line("Oh, {app} again? How are things in there?", E.PLAYFUL, _HOW_APP, "Oh,", P),
        Line("Another round with {app}? Going well?", E.PLAYFUL, _HOW_APP, tone=C),
        Line("A familiar place. How's it treating you?", E.THINKING, _HOW_APP, tone=W),
        Line("Hello again, {app}. How's it all going?", E.EXCITED, _HOW_APP, tone=W),
        Line("Ah, a return trip? Going smoothly?", E.HAPPY, _HOW_APP, "Ah,", C),
        Line("Picking up the thread again? How's it going?", E.NEUTRAL, _HOW_APP, tone=C),
        Line("Hey, me once more. How's {app} this time?", E.CONCERNED, _HOW_APP, "Hey,", N),
    ),
    # A while in an app not used earlier today.
    Topic.MOMENT_SETTLED: (
        Line("Settling into {app}? How's it treating you?", E.CURIOUS, _HOW_APP, tone=C),
        Line("New place, {app}! How's it looking so far?", E.PLAYFUL, _HOW_APP, tone=P),
        Line("Getting comfy in {app}? Going well?", E.HAPPY, _HOW_APP, tone=W),
        Line("Ooh, {app}. Fun so far?", E.EXCITED, _HOW_APP, "Ooh,", C),
        Line("How's {app} so far?", E.THINKING, _HOW_APP, tone=C),
        Line("Is the new spot treating you well?", E.CURIOUS, _HOW_APP, tone=W),
        Line("Exploring {app}? Liking it so far?", E.PLAYFUL, _HOW_APP, tone=P),
        Line("A fresh corner of the desktop? How is it?", E.HAPPY, _HOW_APP, tone=C),
        Line(f"{_PSST} me again. How's {{app}} going?", E.CONCERNED, _HOW_APP, _PSST, N),
    ),
    # Many active hours today. No number, no verdict, and no break reminder:
    # she asks how the day is going.
    Topic.MOMENT_LONG_DAY: (
        Line("Big day at the desk? How's it been?", E.HAPPY, _HOW_DAY, tone=C),
        Line("Quite the day, huh? How's it going?", E.PLAYFUL, _HOW_DAY, tone=C),
        Line("How's today been, all in all?", E.CURIOUS, _HOW_DAY, tone=C),
        Line(f"{_PSST} long day so far? Holding up okay?", E.THINKING, _HOW_DAY, _PSST, W),
        Line("A full day, huh? Treating you kindly?", E.CONCERNED, _HOW_DAY, tone=W),
        Line("How has the day been treating you?", E.HAPPY, _HOW_DAY, tone=W),
        Line("Lots of desk time today? Still going okay?", E.NEUTRAL, _HOW_DAY, tone=C),
        Line("Hello, you. Smooth day, or bumpy?", E.CURIOUS, _HOW_DAY, "Hello, you.", P),
    ),
    # The user asked for this ("Ask me in a bit" in a conversation): she
    # asks again. Nothing claims when: a follow-up can be held back.
    Topic.FOLLOW_UP: (
        Line("Hi again! How's it going now?", E.EXCITED, _FOLLOW, tone=W),
        Line(
            "Knock knock. Better time now? How's it going?",
            E.PLAYFUL,
            _FOLLOW,
            "Knock knock.",
            P,
        ),
        Line("Here's your little follow-up. How are things?", E.CURIOUS, _FOLLOW, tone=W),
        Line("That bit is up. How's everything?", E.CURIOUS, _FOLLOW, tone=C),
        Line("Ding, it's me. How are you getting on?", E.PLAYFUL, _FOLLOW, "Ding,", P),
        Line("Checking in, as asked. Going all right?", E.THINKING, _FOLLOW, tone=W),
        Line("As you asked: how are things now?", E.HAPPY, _FOLLOW, tone=W),
        Line("Me once more. How are things, really?", E.CONCERNED, _FOLLOW, tone=N),
    ),
    # -- Milestone 1: the conversation after a click, by context ------------------
    # The user started it, so she may offer what she can really do: say hi,
    # tell a joke, show what she knows.
    Topic.CHAT_SWITCHED: (
        Line("Oh, hi! Just hopped into {app}? What's up?", E.EXCITED, _HELLO, "Oh, hi!", C),
        Line("New window, new thing? What's up?", E.CURIOUS, _HELLO, tone=C),
        Line("Hello from the sidelines. How's {app} looking?", E.HAPPY, _CHAT_HOW, tone=W),
        Line(f"{_PSST} fresh start in {{app}}? What's new?", E.PLAYFUL, _HELLO, _PSST, P),
        Line("You clicked? I'm all ears. What's new?", E.PLAYFUL, _HELLO, tone=W),
        Line("Switching gears? How's it going?", E.THINKING, _CHAT_HOW, tone=C),
        Line("Hey! How's {app} treating you?", E.HAPPY, _CHAT_HOW, "Hey!", P),
        Line("Moving along? Curious what I know?", E.CURIOUS, _PEEK, tone=W),
        Line("Ready for {app}, or ready for a joke?", E.PLAYFUL, _JOKE, tone=P),
    ),
    Topic.CHAT_STRETCH: (
        Line("Hi! A long stretch in {app}, huh? How's it going?", E.EXCITED, _CHAT_HOW, "Hi!", W),
        Line("Still going strong? Want a joke for the road?", E.PLAYFUL, _JOKE, tone=P),
        Line("Hey you. How's the long haul treating you?", E.HAPPY, _CHAT_HOW, "Hey you.", C),
        Line("Need a laugh, or just saying hello?", E.CURIOUS, _JOKE, tone=W),
        Line("Deep in {app}? What's up?", E.THINKING, _HELLO, tone=C),
        Line("Mm, quite a stretch. Going smoothly?", E.PLAYFUL, _CHAT_HOW, "Mm,", P),
        Line("So, how goes it in {app}?", E.CURIOUS, _CHAT_HOW, tone=C),
        Line("Long haul? Fancy a silly joke?", E.PLAYFUL, _JOKE, tone=P),
        Line("Hello, hello. Anything you'd like to know?", E.HAPPY, _PEEK, "Hello, hello.", W),
    ),
    # In or just after a pause. Nobody is said to have left or to be doing
    # anything: she asks what the pause is.
    Topic.CHAT_PAUSE: (
        Line(
            "Oh, hello! Quiet moment? Thinking, or resting?",
            E.EXCITED,
            _CHAT_PAUSE,
            "Oh, hello!",
            C,
        ),
        Line("Hi. Taking it slow for a bit?", E.HAPPY, _CHAT_PAUSE, tone=C),
        Line(
            f"{_PSST} a pause? Want a little joke to go with it?", E.PLAYFUL, _CHAT_PAUSE, _PSST, P
        ),
        Line("A little lull? Mulling, or a breather?", E.CURIOUS, _CHAT_PAUSE, tone=C),
        Line("Pause for thought, or just a pause?", E.THINKING, _CHAT_PAUSE, tone=C),
        Line("Hey there. Thinking time, or rest time?", E.HAPPY, _CHAT_PAUSE, "Hey there.", W),
        Line("Is this a deep-thoughts kind of pause?", E.CURIOUS, _CHAT_PAUSE, tone=C),
        Line("Hello, friend. Want a joke while it's calm?", E.HAPPY, _CHAT_PAUSE, tone=W),
        Line("Daydreaming a little?", E.PLAYFUL, _CHAT_PAUSE, tone=P),
    ),
    # The camera is on and the user is present. Still never "I see you".
    Topic.CHAT_PRESENT: (
        Line("Hi there! Nice to have company. What's up?", E.EXCITED, _HELLO, "Hi there!", W),
        Line("Oh, hello. What's new with you?", E.HAPPY, _HELLO, tone=W),
        Line("Hey, friend. How's it going?", E.HAPPY, _CHAT_HOW, tone=C),
        Line("You poked me? Joke, or just a hello?", E.PLAYFUL, _JOKE, tone=P),
        Line(f"{_PSST} what brings you over?", E.PLAYFUL, _HELLO, _PSST, C),
        Line("Hello, hello. Need a little giggle?", E.PLAYFUL, _JOKE, "Hello, hello.", W),
        Line("What shall we talk about?", E.CURIOUS, _PEEK, tone=C),
        Line("How's your day treating you?", E.CURIOUS, _CHAT_DAY, tone=C),
        Line("Good to have company. All well?", E.THINKING, _CHAT_HOW, tone=W),
    ),
    # Nothing notable.
    Topic.CHAT_PLAIN: (
        Line("Hi! You rang?", E.PLAYFUL, _HELLO, tone=P),
        Line("Hello there. What's up?", E.HAPPY, _HELLO, tone=W),
        Line("Oh! A visitor. What brings you here?", E.SURPRISED, _HELLO, "Oh!", C),
        Line("Hey. Up for a little joke?", E.CURIOUS, _JOKE, tone=P),
        Line(f"{_PSST} is everything okay?", E.THINKING, _CHAT_DAY, _PSST, W),
        Line("Boop received. What's new?", E.PLAYFUL, _HELLO, tone=P),
        Line("Fancy a joke, or a peek at what I know?", E.HAPPY, _PEEK, tone=W),
        Line("Just saying hi too, or something more?", E.EXCITED, _HELLO, tone=P),
        Line("How's your day so far?", E.CURIOUS, _CHAT_DAY, tone=C),
    ),
    # -- Milestone 1.1: companionship (the curiosity moment's topics) ---------------
    # What is going on in the app in front? The first five fit any app (three
    # of them name none, for when no app may be named); the rest lean on the
    # kind of app (``categories``) and still only ask: the kind of app is
    # never what the user does in it, so the words themselves leave a way out
    # ("or neither") and nothing takes watching, playing or a conversation
    # for granted. Nothing asks who or what, or how a conversation is going.
    Topic.CURIOSITY_APP: (
        Line("Curious me: how's {app} treating you?", E.HAPPY, _HOW_HERE, "Curious me:", C),
        Line("How's {app} behaving today? Nicely?", E.PLAYFUL, _HOW_HERE, tone=P),
        Line(f"{_PSST} how are things going over there?", E.PLAYFUL, _FOLLOW, _PSST, W),
        Line(
            "What's afoot? Making, fixing, exploring or none of those?", E.THINKING, _MAKING, tone=P
        ),
        Line("Hello, me again. How's it going now?", E.CONCERNED, _FOLLOW, "Hello,", N),
        Line(
            "Building in {app}, chasing a bug, or neither?",
            E.CURIOUS,
            _MAKING,
            tone=C,
            categories=_CODE,
        ),
        Line(
            "Fresh start in {app}, polishing, or just pottering?",
            E.THINKING,
            _MAKING,
            tone=C,
            categories=_CODE | _DOCUMENTS | _DESIGN,
        ),
        Line(
            "On a hunt in {app}, just exploring, or neither?",
            E.CURIOUS,
            _SEEKING,
            tone=C,
            categories=_BROWSER,
        ),
        Line(
            "Brainstorming with {app}, a knotty bit, or neither?",
            E.CURIOUS,
            _MAKING,
            tone=C,
            categories=_CHAT_AI,
        ),
        Line(
            "Getting on well with {app} today?",
            E.HAPPY,
            _HOW_HERE,
            tone=W,
            categories=_MESSAGING,
        ),
        Line(
            "Having a good time with {app} so far?",
            E.NEUTRAL,
            _HOW_HERE,
            tone=W,
            categories=_MEDIA,
        ),
        Line(
            "Fun so far in {app}, or so-so?",
            E.EXCITED,
            _HOW_HERE,
            tone=P,
            categories=_GAMES,
        ),
    ),
    # Small talk, and nothing about getting things done. Each question has
    # its own answers: how the day feels, the day as weather (always "if
    # today were": she cannot know the real weather), and whether a nice
    # thing happened yet.
    Topic.COMPANION_CHAT: (
        Line("Hi, you. How's the day feeling so far?", E.HAPPY, _HOW_DAY, "Hi, you.", W),
        Line("On a scale of meh to marvellous, how's today?", E.PLAYFUL, _HOW_DAY, tone=P),
        Line("Honest answers welcome: how are you doing?", E.CONCERNED, _HOW_DAY, tone=W),
        Line("Is the day being kind to you so far?", E.CURIOUS, _HOW_DAY, tone=W),
        Line("If today were weather, what would it be?", E.THINKING, _WEATHER, tone=P),
        Line("Suppose today had a forecast: sunny, cloudy or stormy?", E.CURIOUS, _WEATHER, tone=C),
        Line("Picture today as weather: what's it like so far?", E.HAPPY, _WEATHER, tone=C),
        Line("Has anything made you smile yet today?", E.HAPPY, _YET, tone=W),
        Line("Anything nice lined up to look forward to?", E.CURIOUS, _YET, tone=C),
        Line("Seen any sky yet today?", E.PLAYFUL, _YET, tone=P),
        Line(f"{_PSST} had a little treat yet today?", E.PLAYFUL, _YET, _PSST, P),
        Line("I wonder: heard a good song yet today?", E.THINKING, _YET, "I wonder:", C),
    ),
    # Play: a joke (or a kind word instead), and tiny games whose answer
    # changes from day to day, so they can be asked again.
    Topic.COMPANION_PLAY: (
        Line("Fresh joke, just in. Want a look?", E.PLAYFUL, _TREAT, tone=P),
        Line(f"{_PSST} fancy a silly little joke?", E.PLAYFUL, _TREAT, _PSST, P),
        Line("Is it joke o'clock yet?", E.EXCITED, _TREAT, tone=P),
        Line("Pick a treat: a joke, or a kind word?", E.HAPPY, _TREAT, "Pick a treat:", W),
        Line("Could I interest you in a very small joke?", E.CURIOUS, _TREAT, tone=C),
        Line("Had a good laugh yet today?", E.CURIOUS, _LAUGH, tone=C),
        Line("Any giggles so far today?", E.HAPPY, _LAUGH, tone=W),
        Line("Tiny game: tortoise or hare today?", E.PLAYFUL, _PACE, "Tiny game:", P),
        Line("Silly question: is it a tortoise day or a hare day?", E.THINKING, _PACE, tone=P),
        Line("Strolling or sprinting today? Tortoise or hare?", E.CURIOUS, _PACE, tone=C),
        Line("Important question: has a snack happened yet?", E.EXCITED, _YET, tone=P),
        Line("Weather game: if today were a sky, what's in it?", E.HAPPY, _WEATHER, tone=P),
    ),
    # A warm remark that asks nothing: no replies, no question, and only
    # ever about herself. Nothing here says anything about the user.
    Topic.COMPANION_CHEER: (
        Line("Just floating by. I like it here.", E.HAPPY, tone=W),
        Line(f"{_PSST} I'm glad this is my desk.", E.HAPPY, (), _PSST, W),
        Line("No reason. Just happy to be here.", E.PLAYFUL, tone=W),
        Line("Waving a tiny flag for you over here.", E.EXCITED, tone=P),
        Line("I like it here next to you.", E.HAPPY, tone=W),
        Line("Still here, still on Team You.", E.PLAYFUL, tone=P),
        Line("Fun fact: this is my favourite desk.", E.EXCITED, (), "Fun fact:", P),
        Line("Desk buddy. Best job I've ever had.", E.HAPPY, tone=P),
        Line("Sending a little warmth over. No reply needed.", E.NEUTRAL, tone=W),
        Line("Nothing much to say. Just fond of this spot.", E.THINKING, tone=W),
        Line("Mm, cosy. Good corner, good company.", E.SLEEPY, (), "Mm,", W),
        Line("Little wave from the corner. That's all.", E.PLAYFUL, tone=P),
    ),
    # The gentle nag: water, a blink, the shoulders, a breath. Always an
    # offer and always a question, and never one that takes tired eyes or
    # hunched shoulders for granted ("rest the eyes", "unroll the
    # shoulders"): she does not know how they are. Every line is a nudge and
    # a break mention (the policy offers the topic only while one is allowed).
    Topic.COMPANION_NUDGE: (
        Line(f"{_PSST} a sip of water, maybe?", E.CURIOUS, _NUDGE, _PSST, N, break_themed=True),
        Line(
            "Is there water within reach? Fancy a sip?", E.HAPPY, _NUDGE, tone=N, break_themed=True
        ),
        Line(
            "Tiny nag, kindly meant: a sip of water?",
            E.PLAYFUL,
            _NUDGE,
            "Tiny nag,",
            N,
            break_themed=True,
        ),
        Line(
            "Me, fussing a little: had any water lately?",
            E.CONCERNED,
            _NUDGE,
            tone=N,
            break_themed=True,
        ),
        Line("How about a big, slow blink?", E.PLAYFUL, _NUDGE, tone=N, break_themed=True),
        Line(
            "Shall we blink, then look at something far away?",
            E.THINKING,
            _NUDGE,
            tone=N,
            break_themed=True,
        ),
        Line(
            "Care to blink along with me? Nice and slow?",
            E.HAPPY,
            _NUDGE,
            tone=N,
            break_themed=True,
        ),
        Line(
            "Shoulder roll with me? Up, back and down?",
            E.PLAYFUL,
            _NUDGE,
            tone=N,
            break_themed=True,
        ),
        Line(
            "Would a little shoulder wiggle feel nice?",
            E.CURIOUS,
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
        Line("Big breath in with me? And slowly out?", E.HAPPY, _NUDGE, tone=N, break_themed=True),
    ),
}

# What Moyena says after a click, with its face for the little reaction.
# Only Don't disturb promises quiet and only Remind me later promises to ask
# again: the other answers change nothing that a line could promise.
ACKNOWLEDGEMENTS: dict[Reply, tuple[Line, ...]] = {
    R.STILL_WORKING: (
        Line("Got it. Carry on!", E.HAPPY),
        Line("Hehe, okay. I'll be right here.", E.PLAYFUL, lead="Hehe,"),
        Line("Gotcha. I'll keep you company.", E.HAPPY),
        Line("Alright, go get 'em.", E.EXCITED),
        Line("Okay. Good luck with it.", E.HAPPY),
        Line("Cool cool. I'll just sit here.", E.PLAYFUL, lead="Cool cool."),
        Line("Thanks for letting me know.", E.NEUTRAL),
        Line("Righto. Back to it, then.", E.HAPPY),
        Line("Understood. Cheering from the corner.", E.EXCITED),
    ),
    R.JUST_BROWSING: (
        Line("Enjoy!", E.PLAYFUL),
        Line("Have fun!", E.HAPPY),
        Line("Happy browsing.", E.HAPPY),
        Line("Ooh, nice. Browse away.", E.EXCITED, lead="Ooh, nice."),
        Line("Okay, wander freely.", E.PLAYFUL),
        Line("Sounds nice. I'll hang out here.", E.HAPPY),
        Line("Fair enough. I'll be here.", E.NEUTRAL),
        Line("Got it. Hope you find something fun.", E.CURIOUS),
        Line("Alright, enjoy the scenery.", E.PLAYFUL),
    ),
    R.DONT_DISTURB: (
        Line("No worries. I'll stay quiet.", E.SLEEPY),
        Line("Okay, I'll stay quiet for {quiet}.", E.NEUTRAL),
        Line("Shh. Quiet for {quiet}.", E.SLEEPY, lead="Shh."),
        Line("Got it. Not a peep for {quiet}.", E.PLAYFUL),
        Line("Zipping my lips for {quiet}.", E.PLAYFUL),
        Line("Understood. I'll be very quiet.", E.NEUTRAL),
        Line("Sure thing. I'll hush for {quiet}.", E.HAPPY),
        Line("I'll keep to myself for {quiet}.", E.SLEEPY),
        Line("Of course. Silent as a cloud for {quiet}.", E.PLAYFUL),
    ),
    R.TAKE_BREAK: (
        Line("Enjoy your break!", E.HAPPY),
        Line("Good idea. See you soon.", E.HAPPY),
        Line("Go stretch. I'll guard the desktop!", E.EXCITED),
        Line("Yay, break time.", E.EXCITED, lead="Yay,"),
        Line("Take your time. I'll be here.", E.HAPPY),
        Line("Nice. The desktop's in good hands.", E.PLAYFUL),
        Line("Off you go. I'll hold the fort.", E.PLAYFUL),
        Line("Have fun out there. No rush.", E.HAPPY),
        Line("Lovely. I'll be floating right here.", E.HAPPY),
    ),
    # Only offered while the policy has a re-offer left (``speech.present``).
    R.REMIND_LATER: (
        Line("Sure, I'll ask again in {snooze}.", E.HAPPY),
        Line("Okay, in {snooze} then.", E.NEUTRAL),
        Line("Deal! See you in {snooze}.", E.HAPPY, lead="Deal!"),
        Line("No problem. I'll check back in {snooze}.", E.HAPPY),
        Line("Got it. Back in {snooze}.", E.PLAYFUL),
        Line("Noted. Setting a little timer for {snooze}.", E.THINKING),
        Line("Later it is. I'll pop up in {snooze}.", E.PLAYFUL),
        Line("Sure thing. I'll nudge you in {snooze}.", E.HAPPY),
        Line("Alright. I'll knock again in {snooze}.", E.PLAYFUL),
    ),
    R.SKIP: (
        Line("Okay.", E.NEUTRAL),
        Line("No problem.", E.HAPPY),
        Line("Fair enough. Maybe another time.", E.NEUTRAL),
        Line("Got it, no break for now.", E.THINKING),
        Line("Alright. Carry on.", E.HAPPY),
        Line("Sure thing.", E.HAPPY),
        Line("No break? Okay, your call.", E.PLAYFUL),
        Line("All good. I'll just float here.", E.PLAYFUL),
        Line("Righto, skipping it.", E.NEUTRAL),
    ),
    # -- Milestone 1 ---------------------------------------------------------------
    # Only on a break suggestion in a moment ("How about a stretch?").
    R.SURE: (
        Line("Lovely. Enjoy it.", E.HAPPY),
        Line("Yay. Enjoy the little break.", E.EXCITED, lead="Yay."),
        Line("Good idea. I'll keep your spot.", E.HAPPY),
        Line("Nice. Have a lovely little pause.", E.PLAYFUL),
        Line("Off you go. No rush.", E.PLAYFUL),
        Line("Hooray. See you in a bit.", E.EXCITED),
        Line("Sounds good to me.", E.NEUTRAL),
    ),
    R.NOT_NOW: (
        Line("Got it, not now.", E.NEUTRAL),
        Line("All right, no worries.", E.HAPPY),
        Line("Fair enough, no pressure.", E.NEUTRAL),
        Line("Okay, another time maybe.", E.THINKING),
        Line("Sure, I'll let it be.", E.HAPPY),
        Line("Understood. Carry on.", E.NEUTRAL),
        Line("No pressure at all.", E.PLAYFUL),
        Line("Righty. As you like.", E.PLAYFUL),
        Line("That's fine by me.", E.HAPPY),
    ),
    # Only offered while a follow-up is left and nothing is silenced.
    R.REMIND_IN_A_BIT: (
        Line("Okay, I'll check back in {snooze}.", E.HAPPY),
        Line("Sure thing. Talk in {snooze}.", E.HAPPY),
        Line("Noted. I'll pop up again in {snooze}.", E.THINKING),
        Line("Got it, in {snooze} then.", E.NEUTRAL),
        Line("Alright, a little later it is.", E.PLAYFUL),
        Line("Deal, I'll come find you in {snooze}.", E.PLAYFUL, lead="Deal,"),
        Line("No rush. I'll knock in {snooze}.", E.PLAYFUL),
        Line("Righto. I'll be around in {snooze}.", E.HAPPY),
    ),
    R.JUST_SAYING_HI: (
        Line("Hi back!", E.EXCITED),
        Line("Aww, hi to you too.", E.HAPPY, lead="Aww,"),
        Line("Hello, hello right to you.", E.PLAYFUL),
        Line("Yay, a visit. Hi!", E.EXCITED),
        Line("Hehe, hi.", E.PLAYFUL, lead="Hehe,"),
        Line("Thanks for stopping by.", E.HAPPY),
        Line("Hi! Made my day.", E.HAPPY),
        Line("Waving at you right now.", E.PLAYFUL),
        Line("Hi, friend.", E.HAPPY),
    ),
    # The policy keeps Moyena quiet in that app at once; the app saves it.
    R.QUIET_HERE: (
        Line("Got it. I'll stay quiet in this app.", E.NEUTRAL),
        Line("Okay, not a peep while you're in here.", E.PLAYFUL),
        Line("Noted. Quiet here from now on.", E.NEUTRAL),
        Line("Understood. This app is a quiet zone.", E.HAPPY),
        Line("Sure. I'll hush whenever you're in here.", E.HAPPY),
        Line("Of course. I'll keep to myself in here.", E.SLEEPY),
        Line("Deal. No chatter in this app.", E.PLAYFUL),
        Line("Okay, shh while you're here.", E.SLEEPY, lead="Okay, shh"),
    ),
    # The app opens the transparency panel.
    R.WHAT_DO_YOU_KNOW: (
        Line("Here's what I know so far.", E.HAPPY),
        Line("Opening my little notebook.", E.PLAYFUL),
        Line("Sure, take a look.", E.HAPPY),
        Line("All of it, right here.", E.NEUTRAL),
        Line("Good question. Have a peek.", E.CURIOUS),
        Line("Nothing hidden. See for yourself.", E.THINKING),
        Line("Let me show you.", E.HAPPY),
        Line("Here you go, everything I know.", E.PLAYFUL),
    ),
    # Answers to a line's own question.
    R.JUST_THINKING: (
        Line("Ooh, a thinker. Ponder away.", E.THINKING, lead="Ooh,"),
        Line("Think away. I'm right here.", E.HAPPY),
        Line("Lovely. Take all the room you like.", E.HAPPY),
        Line("Got it. Thinking caps on.", E.PLAYFUL),
        Line("Mm, a good think. Enjoy it.", E.CURIOUS, lead="Mm,"),
        Line("Okay. Ponder on, friend.", E.NEUTRAL),
        Line("Nice. May the idea find you.", E.PLAYFUL),
    ),
    R.ON_A_BREAK: (
        Line("Enjoy it. I'll keep your spot warm.", E.HAPPY),
        Line("Lovely. Take your time.", E.HAPPY),
        Line("Good call. The desktop will wait.", E.PLAYFUL),
        Line("Have a nice little breather.", E.EXCITED),
        Line("Ahh, break time. No rush at all.", E.SLEEPY, lead="Ahh,"),
        Line("Sounds nice. I'll be floating about.", E.NEUTRAL),
    ),
    R.GOING_WELL: (
        Line("Yay, glad to hear it!", E.EXCITED, lead="Yay,"),
        Line("Lovely. That makes me happy.", E.HAPPY),
        Line("Ooh, nice. Long may it last.", E.PLAYFUL, lead="Ooh, nice."),
        Line("Good to hear. Cheering from here.", E.HAPPY),
        Line("That's the best news today.", E.EXCITED),
        Line("Wonderful. Onwards, then.", E.NEUTRAL),
    ),
    R.SO_SO: (
        Line("Fair enough. Some days are like that.", E.THINKING),
        Line("Ah, so-so. I'm here if you want company.", E.CONCERNED, lead="Ah,"),
        Line("Thanks for being honest.", E.HAPPY),
        Line("Okay. Hope it picks up soon.", E.HAPPY),
        Line("Mm, middling. I'm in your corner.", E.CURIOUS, lead="Mm,"),
        Line("Got it. Not every bit can sparkle.", E.PLAYFUL),
    ),
    # The user's own word for their day. She never says it back as a fact.
    R.BIT_TIRING: (
        Line("Thanks for telling me. Go gently.", E.CONCERNED),
        Line("Oh, I hear you. Easy does it.", E.CONCERNED, lead="Oh,"),
        Line("Hang in there. I'm right beside you.", E.HAPPY),
        Line("Understood. Little steps are fine too.", E.NEUTRAL),
        Line("Aww. Sending a soft cloud hug.", E.PLAYFUL, lead="Aww."),
        Line("Okay. No pressure from me.", E.HAPPY),
    ),
    # Short, original, kind jokes: the acknowledgement is the joke.
    R.TELL_JOKE: (
        Line("Why did the tab stay open all day? It didn't want to miss a thing.", E.PLAYFUL),
        Line("What does a cloud do on its day off? It just hangs around.", E.HAPPY),
        Line("Why was the folder blushing? It saw the desktop without its wallpaper.", E.EXCITED),
        Line("What made the bookmark so popular? Everyone kept coming to it.", E.HAPPY),
        Line("What's a spacebar's secret? It always makes room for everyone.", E.THINKING),
        Line("I asked the moon how it's doing. It said it's going through a phase.", E.PLAYFUL),
        Line("Did you hear about the shy cursor? It just kept blinking.", E.CURIOUS),
        Line("How does a star say hello? With a little twinkle.", E.EXCITED),
        Line("Which snack does a pixel love? A tiny little byte.", E.PLAYFUL),
        Line("Where does a cloud keep its secrets? In the cloud, naturally.", E.THINKING),
        Line("I told the menu bar a secret. It dropped it right away.", E.CURIOUS),
        Line("What did the left bracket say to the right? You complete me.", E.HAPPY),
    ),
    R.EASING_IN: (
        Line("Gently does it.", E.HAPPY),
        Line("Nice and easy. No hurry.", E.NEUTRAL),
        Line("Slow and steady. Love it.", E.PLAYFUL),
        Line("Tiptoeing in. Sounds lovely.", E.HAPPY),
        Line("Easy start it is.", E.THINKING),
        Line("Mm, a gentle warm-up. Cosy.", E.CURIOUS, lead="Mm,"),
    ),
    R.DIVING_IN: (
        Line("Whee, off you go!", E.EXCITED, lead="Whee,"),
        Line("Full speed ahead, then.", E.HAPPY),
        Line("Splash! In you go.", E.PLAYFUL, lead="Splash!"),
        Line("Go get it. Cheering from my cloud.", E.HAPPY),
        Line("Straight in. Bold choice.", E.THINKING),
        Line("Alright, all systems go.", E.PLAYFUL),
    ),
    R.LOOKING_FOR: (
        Line("Good luck with the hunt.", E.HAPPY),
        Line("Ooh, a treasure hunt. Hope it turns up.", E.EXCITED, lead="Ooh,"),
        Line("May it be in the very first spot.", E.PLAYFUL),
        Line("Happy hunting.", E.CURIOUS),
        Line("I'll cross my little fingers for you.", E.PLAYFUL),
        Line("Fingers crossed it's close by.", E.THINKING),
    ),
    R.TIDYING_UP: (
        Line("Ooh, tidy time. Very satisfying.", E.EXCITED, lead="Ooh,"),
        Line("A neat desktop is a happy desktop.", E.HAPPY),
        Line("Sweep, sweep. Lovely.", E.PLAYFUL),
        Line("Nice. Fresh and tidy.", E.HAPPY),
        Line("Got it. Making room for new things.", E.THINKING),
        Line("Tidy away. I'll stay out of the dust.", E.PLAYFUL),
    ),
    # No to a break suggestion: she lets it be (and leaves breaks alone a while).
    R.KEEP_GOING: (
        Line("Okay, onwards!", E.EXCITED),
        Line("Fair enough. Carry on, then.", E.NEUTRAL),
        Line("Righto. I'll leave it there.", E.HAPPY),
        Line("No break? That's okay by me.", E.PLAYFUL),
        Line("Got it. Momentum it is.", E.THINKING),
        Line("Sure thing. On you go.", E.HAPPY),
    ),
    # -- Milestone 1.1: answers to the companionship questions --------------------
    # What is going on in the app? Whatever is being made or mended is not
    # known, so nothing here names it.
    R.SOMETHING_NEW: (
        Line("Ooh, something new. How exciting.", E.EXCITED, lead="Ooh,"),
        Line("A fresh start. I love those.", E.HAPPY),
        Line("New things are the best things.", E.PLAYFUL),
        Line("Lovely. May it come together nicely.", E.HAPPY),
        Line("Brand new? That's my favourite kind.", E.CURIOUS),
        Line("From nothing to something. Magic.", E.THINKING),
        Line("Exciting. Enjoy the first steps.", E.EXCITED),
    ),
    R.FIXING_UP: (
        Line("Ah, a fixer-upper. Good luck with it.", E.THINKING, lead="Ah,"),
        Line("May the fix turn out small and obvious.", E.PLAYFUL),
        Line("Polish, polish. It'll shine.", E.PLAYFUL),
        Line("Got it. Fingers crossed it untangles soon.", E.HAPPY),
        Line("Bit by bit. It'll get there.", E.NEUTRAL),
        Line("Mending things. A noble craft.", E.HAPPY),
        Line("Good luck. I'm in the corner if it sulks.", E.CURIOUS),
    ),
    R.EXPLORING: (
        Line("Ooh, an explorer. Enjoy the wander.", E.EXCITED, lead="Ooh,"),
        Line("Exploring is my favourite. Have fun.", E.HAPPY),
        Line("Lovely. No map needed.", E.PLAYFUL),
        Line("Wander away. I'll mind the corner.", E.PLAYFUL),
        Line("Nice. Hope something good turns up.", E.CURIOUS),
        Line("Poking around is underrated. Enjoy.", E.THINKING),
        Line("Got it. Off the beaten path, then.", E.NEUTRAL),
    ),
    # A nice thing happened (or is lined up). What it was is not known.
    R.YES: (
        Line("Oh, good. That makes my day.", E.HAPPY, lead="Oh, good."),
        Line("Hooray. I was hoping so.", E.EXCITED),
        Line("Ooh, lovely. That's the good stuff.", E.PLAYFUL, lead="Ooh, lovely."),
        Line("That's my favourite answer.", E.HAPPY),
        Line("Wonderful. More of that, please.", E.EXCITED),
        Line("Nice. A gold star for today, then.", E.PLAYFUL),
        Line("Excellent news from over there.", E.CURIOUS),
    ),
    # Hopeful, and never how much of the day is left: the time is not known.
    R.NOT_YET: (
        Line("Then it's still to come.", E.HAPPY),
        Line("Fingers crossed it's on its way.", E.PLAYFUL),
        Line("Not yet is a hopeful answer.", E.THINKING),
        Line("Okay. I'll hope for it with you.", E.HAPPY),
        Line("Maybe it's just around the corner.", E.CURIOUS),
        Line("Fair enough. There's room for it yet.", E.NEUTRAL),
        Line("Mm, okay. Here's hoping.", E.CONCERNED, lead="Mm,"),
    ),
    # The day as weather: the user's own word, never said back as a fact, and
    # never "noted" or a "report": she keeps no answer.
    R.SUNNY: (
        Line("Ooh, sunshine. Soak it up.", E.EXCITED, lead="Ooh,"),
        Line("Lovely. Long may it shine.", E.HAPPY),
        Line("Blue skies. I'll fetch my tiny sunglasses.", E.PLAYFUL),
        Line("Sunny! I can almost feel it from here.", E.EXCITED),
        Line("So glad. Enjoy the warmth.", E.HAPPY),
        Line("Bright and clear. My kind of forecast.", E.PLAYFUL),
    ),
    R.CLOUDY: (
        Line("Cloudy? My favourite, obviously.", E.PLAYFUL),
        Line("Clouds are good company, if I may say so.", E.HAPPY),
        Line("Soft and grey. Those days count too.", E.NEUTRAL),
        Line("Mm, cloudy. Could clear, could drizzle.", E.THINKING, lead="Mm,"),
        Line("Oh, I'm fond of an overcast sky.", E.HAPPY),
        Line("Thanks for the forecast. I'm right here.", E.CURIOUS),
    ),
    # "Stormy" is a word in a game, not a mood she knows: she stays close and
    # says nothing about how the user feels or what will pass.
    R.STORMY: (
        Line("Oh. Thanks for telling me.", E.CONCERNED, lead="Oh."),
        Line("Stormy, then. I'm staying put.", E.HAPPY),
        Line("I'm right here under the same sky.", E.CONCERNED),
        Line("Sending a little patch of blue.", E.PLAYFUL),
        Line("Storms are loud. I'll be soft.", E.NEUTRAL),
        Line("Umbrella up, me beside it.", E.PLAYFUL),
        Line("Thunder or no thunder, I'm not going anywhere.", E.THINKING),
    ),
    # Tortoise or hare today? A game: either answer is a good one.
    R.TORTOISE: (
        Line("Steady does it. A classic choice.", E.HAPPY),
        Line("Tortoises get there in style.", E.PLAYFUL),
        Line("Good pick. No rush at all.", E.HAPPY),
        Line("Shell life. Very cosy.", E.PLAYFUL),
        Line("Unhurried. I approve.", E.NEUTRAL),
        Line("The tortoise wins the story, after all.", E.THINKING),
    ),
    # Never advice on how to run the day ("save a little for the finish").
    R.HARE: (
        Line("Zoom! There go the corners.", E.EXCITED, lead="Zoom!"),
        Line("Whoosh. I felt the breeze from here.", E.PLAYFUL),
        Line("Speedy. I'll hold on to my hat.", E.PLAYFUL),
        Line("Hare it is. Ears back, off we go.", E.HAPPY),
        Line("Go, go, go. I'll wave as you pass.", E.EXCITED),
        Line("Bold. The napping spots can wait.", E.THINKING),
    ),
    # Yes to a gentle nag, whichever it was (water, a blink, the shoulders,
    # a breath): nothing here names the thing.
    R.GOOD_IDEA: (
        Line("Lovely. Go on, I'll wait.", E.HAPPY),
        Line("Yay. Small things count.", E.EXCITED, lead="Yay."),
        Line("That's the spirit.", E.HAPPY),
        Line("Nice. I'll do mine too.", E.PLAYFUL),
        Line("Hooray for tiny kindnesses.", E.EXCITED),
        Line("Thank you for humouring me.", E.PLAYFUL),
        Line("Good. Fussing complete.", E.NEUTRAL),
    ),
    R.JUST_DID: (
        Line("Oh, ahead of me. Lovely.", E.SURPRISED, lead="Oh,"),
        Line("Then I'll stop fussing.", E.PLAYFUL),
        Line("Perfect. Nothing to add.", E.HAPPY),
        Line("Already? I'm impressed.", E.EXCITED),
        Line("Great minds, same thought.", E.PLAYFUL),
        Line("Well then. Consider me reassured.", E.NEUTRAL),
        Line("Good. I can rest easy.", E.SLEEPY),
    ),
    # Kind words: the acknowledgement is one. Her own fondness, never praise
    # for anything the user did (she cannot know what that was).
    R.KIND_WORD: (
        Line("I'm glad it's you at this desk.", E.HAPPY),
        Line("Whatever today brings, I'm on your side.", E.CONCERNED),
        Line("I like this desk better with you at it.", E.HAPPY),
        Line("Kind word, coming up: I like you.", E.PLAYFUL),
        Line("You asked for kind: thanks for having me.", E.PLAYFUL),
        Line("I'd pick this corner over any other.", E.THINKING),
        Line("Being here with you is my favourite part.", E.EXCITED),
        Line("My day is better for the company.", E.HAPPY),
    ),
    # Milestone 3A: after a recollection. "Not quite" corrects an estimate:
    # she says that it is one, and promises no better count.
    R.SAME_AGAIN: (
        Line("A repeat, then. Lovely.", E.HAPPY),
        Line("A matching pair. Thanks.", E.PLAYFUL),
        Line("Nice to know. Thank you.", E.HAPPY),
        Line("Then I guessed well.", E.EXCITED),
        Line("Some answers have staying power.", E.THINKING),
        Line("Okay, the same it is.", E.NEUTRAL),
    ),
    R.DIFFERENT: (
        Line("New day, new answer.", E.HAPPY),
        Line("Oh, a change. Thanks for telling me.", E.SURPRISED, lead="Oh,"),
        Line("Fair. Days differ.", E.NEUTRAL),
        Line("Plot twist. I like those.", E.PLAYFUL),
        Line("Fresh page, then.", E.HAPPY),
        Line("Good to know. That was then.", E.THINKING),
    ),
    R.SOUNDS_RIGHT: (
        Line("Phew. Counting without fingers is hard.", E.PLAYFUL, lead="Phew."),
        Line("Nice. My sums held up.", E.HAPPY),
        Line("Good. Thanks for checking.", E.HAPPY),
        Line("Glad that matches.", E.NEUTRAL),
        Line("Close enough for a small companion.", E.PLAYFUL),
        Line("Lovely. Thank you.", E.EXCITED),
    ),
    R.NOT_QUITE: (
        Line("Fair. It's only a rough count.", E.NEUTRAL),
        Line("Thanks. I only see part of it.", E.THINKING),
        Line("Oops. My counting is approximate.", E.SURPRISED, lead="Oops."),
        Line("You'd know best.", E.HAPPY),
        Line("Right. I can miss things.", E.CONCERNED),
        Line("Good to know. Estimates wobble.", E.PLAYFUL),
    ),
    R.NO_RECALL: (
        Line("Okay. No more looking back.", E.NEUTRAL),
        Line("Got it. I'll stick to today.", E.HAPPY),
        Line("Sure. I'll leave the past be.", E.HAPPY),
        Line("Understood. No more of those.", E.NEUTRAL),
        Line("Done. Only today from here.", E.HAPPY),
        Line("Of course. I won't bring it up.", E.CONCERNED),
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


@dataclass(frozen=True, slots=True)
class Durations:
    """The minutes behind the placeholders. Each is filled in as a phrase
    ("25 minutes", "an hour"), so a line never adds a unit of its own.

    ``check_in`` and ``session`` are the measured activity time
    (``elapsed_minutes``), or None when it is uncertain: then no line with
    that placeholder may be rendered (``LineChooser.choose`` leaves them
    out). ``snooze`` and ``quiet`` are the app's own settings."""

    check_in: float | None = 25.0  # {minutes}: measured, for CHECK_IN_ACTIVE
    session: float | None = 60.0  # {duration}: measured, for BREAK_SESSION
    snooze: float = 10.0  # {snooze}: remind_later_minutes
    quiet: float = 60.0  # {quiet}: do_not_disturb_minutes

    def values(self) -> dict[str, str]:
        out = {"snooze": duration_phrase(self.snooze), "quiet": duration_phrase(self.quiet)}
        if self.check_in is not None:
            out["minutes"] = duration_phrase(self.check_in)
        if self.session is not None:
            out["duration"] = duration_phrase(self.session)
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
    for an app of that kind, and then before the untagged ones (``choose``).
    Seeded, so a run can be replayed."""

    def __init__(
        self,
        seed: int | None = None,
        catalogue: Mapping[Topic, tuple[Line, ...]] = CATALOGUE,
        acknowledgements: Mapping[Reply, tuple[Line, ...]] = ACKNOWLEDGEMENTS,
        *,
        today: Callable[[], date] = date.today,
    ) -> None:
        self._rng = random.Random(seed)
        self._catalogue = catalogue
        self._acks = acknowledgements
        self._today = today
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
        ``{"app"}`` when no app may be named). Without ``break_mentions``,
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
        time."""
        lines = tuple(
            x for x in self._catalogue[topic] if not x.categories or category in x.categories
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
        return self._pick(topic, plain, tuple(x for x in plain if x.categories))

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


def leave_out_for(topic: Topic, *, elapsed_known: bool, app: str) -> frozenset[str]:
    """The placeholders a line for ``topic`` must not have: the elapsed time
    when it is uncertain, the app when none may be named."""
    out: set[str] = set()
    if not elapsed_known:
        out |= ELAPSED_FIELDS
    if not app or topic not in APP_TOPICS:
        out.add("app")
    return frozenset(out)
