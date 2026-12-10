"""Phase 5C.1: predefined proactive dialogue. No Qt, no language model.

The behaviour policy decides whether and when Moyena speaks; this package only
holds the words (``catalogue``), the replies a user can click and where their
feedback goes (``feedback``), and the speech bubble's screen geometry
(``placement``). Nothing here reads the screen, the camera or the network, and
nothing is stored.
"""
