"""FOLD: the articulated paper-cut character. No Qt.

FOLD is a figure with joints rather than a single soft body, so the ``Pose``
of the other skins (lift, squash, gaze) cannot hold her. This package gives
her a pose of her own and everything that moves it:

* ``pose``          the joints and the face, as plain numbers
* ``springs``       the follow-through: every joint chases its target on a
                    damped spring, so a change of mind never jumps
* ``life``          what she does while doing nothing: breath, gaze, weight,
                    small private moments, and a mood that fades
* ``performances``  the activities, as functions of elapsed seconds
* ``activities``    the register of all 36 activities and when they fit
* ``actor``         puts the layers together, one frame at a time

``moyena.ui.fold_painter`` draws the result. The character model, the ambient
director and its rules (quiet, calm, calls, cooldowns) are shared with the
other skins: they decide *when*, this package decides *how it looks*.

Units: the numbers are those of the reference drawing, a 230 x 230 square
with x = 0 on her centre line, y pointing down and the ground at y = 205.
"""
