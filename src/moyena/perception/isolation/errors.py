"""Exceptions shared by the isolation client, the engine and the UI."""

from __future__ import annotations

ISOLATION_HELP = "Camera perception is off: privacy isolation could not be set up"
WORKER_LOST_HELP = "Camera perception is off: the isolated perception process stopped"


class IsolationUnavailable(RuntimeError):  # noqa: N818 - reads as a state, not a bug
    """The isolated perception process could not be started, verified or kept
    running. Camera perception must stay off; there is no fallback."""

    #: Shown to the user. The exception text is technical and only logged.
    user_message = ISOLATION_HELP


class IsolatedWorkerLost(IsolationUnavailable):
    """The worker was isolated and running, then failed, hung or exited."""

    user_message = WORKER_LOST_HELP
