"""How the character looks, separate from what it does. No Qt.

``schema`` describes skins (artwork) and faces (expressions), ``skins`` holds
the presets, ``expressions`` the character's own expressions, the mapping
from its behaviour to them, and the blending and blinking layers. The Qt
renderer in ``moyena.ui.renderer`` is one backend that draws them.

Nothing in this package reads perception, the human-state engine or
interpretation (a test checks it): expressions belong to the character.
"""
