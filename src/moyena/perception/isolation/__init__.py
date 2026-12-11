"""MediaPipe in a separate, network-isolated process.

MediaPipe's wheel uploads usage metrics with no way to turn them off, so the
app process never runs it. A worker process does, and only after the operating
system has cut it off from the network and the worker has proved it (see
``selfcheck``). The app talks to it over its stdin and stdout pipes
(``protocol``). If isolation cannot be set up and verified, camera perception
stays off; there is no unrestricted fallback.

    client.IsolatedFaceLandmarker  app side: spawns, verifies, sends frames
    launcher                       how the OS restriction is applied per platform
    worker                         the isolated process (``python -I -m ...worker``)
    selfcheck                      network probes run inside the worker
    protocol                       length-prefixed binary messages over the pipes

This package imports no Qt. Importing it does not start anything; this module
re-exports only the exceptions, so the worker can import its submodules before
the self-check without pulling in more than the standard library.
"""

from moyena.perception.isolation.errors import IsolatedWorkerLost, IsolationUnavailable

__all__ = ["IsolatedWorkerLost", "IsolationUnavailable"]
