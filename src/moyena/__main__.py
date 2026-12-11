"""Command-line entry point: ``uv run moyena`` or ``python -m moyena``."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
import threading
import time
from pathlib import Path
from types import TracebackType

from moyena import __version__
from moyena.config import default_config_path
from moyena.perception.isolation.launcher import FROZEN_WORKER_FLAG

log = logging.getLogger("moyena")


def _log_dir() -> Path:
    if sys.platform == "darwin":
        path = Path.home() / "Library" / "Logs" / "Moyena"
    else:
        path = default_config_path().parent
    return path


def setup_logging(level: str, log_file: Path | None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file is not None:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            handlers.append(
                logging.handlers.RotatingFileHandler(
                    log_file, maxBytes=512_000, backupCount=2, encoding="utf-8"
                )
            )
        except OSError as exc:
            print(f"moyena: cannot open log file {log_file}: {exc}", file=sys.stderr)
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=handlers,
    )

    def excepthook(
        exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None
    ) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        log.critical("Unhandled exception", exc_info=(exc_type, exc, tb))

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        log.critical(
            "Unhandled exception in thread %s",
            args.thread.name if args.thread else "?",
            exc_info=(args.exc_type, args.exc_value or args.exc_type(), args.exc_traceback),
        )

    sys.excepthook = excepthook
    threading.excepthook = thread_hook


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="moyena", description="Moyena desktop companion")
    p.add_argument("--config", type=Path, default=None, help="path to config.toml")
    p.add_argument("--log-level", default="INFO", help="DEBUG, INFO, WARNING, ERROR")
    p.add_argument("--no-log-file", action="store_true", help="log to stderr only")
    p.add_argument("--reset-position", action="store_true", help="ignore saved position")
    p.add_argument(
        "--diagnostics", action="store_true", help="offer the perception diagnostics panel"
    )
    p.add_argument(
        "--self-check",
        action="store_true",
        help="load the face model, run one inference on a blank image, print the result, exit",
    )
    p.add_argument("--version", action="version", version=f"moyena {__version__}")
    return p.parse_args(argv)


def self_check() -> int:
    """Checks that a packaged build can run perception, without a camera: the
    worker must start network-isolated, pass its self-check, load the model and
    answer one blank image. Prints only versions, paths, probe outcomes and
    timings."""
    import numpy as np  # noqa: PLC0415

    from moyena.config import PerceptionSettings, model_path  # noqa: PLC0415
    from moyena.perception.isolation import IsolationUnavailable  # noqa: PLC0415
    from moyena.perception.isolation.client import (  # noqa: PLC0415
        IsolatedFaceLandmarker,
        describe,
    )

    path = model_path(PerceptionSettings())
    frozen = getattr(sys, "frozen", False)
    print(f"moyena {__version__}; python {sys.version.split()[0]}; frozen={frozen}")
    print(f"model: {path} ({'present' if path.is_file() else 'MISSING'})")
    if not path.is_file():
        return 2
    t0 = time.perf_counter()
    try:
        extractor = IsolatedFaceLandmarker(path)
    except IsolationUnavailable as exc:
        print(f"isolation: FAILED ({exc}); camera perception would stay off")
        return 4
    t1 = time.perf_counter()
    print(f"isolation: {extractor.launcher_name}, worker pid {extractor.worker_pid}")
    for name, outcome in describe(extractor.handshake).items():
        print(f"  {name}: {outcome}")
    try:
        result = extractor.detect(np.zeros((480, 640, 3), dtype=np.uint8), 0)
    finally:
        extractor.close()
    t2 = time.perf_counter()
    print(f"worker start and model load {1000 * (t1 - t0):.0f} ms; ", end="")
    print(f"first inference {1000 * (t2 - t1):.0f} ms")
    print(f"faces in blank image: {len(result.faces)} (expected 0)")
    return 0 if not result.faces else 1


def main(argv: list[str] | None = None) -> int:
    started = time.perf_counter()
    raw = sys.argv[1:] if argv is None else argv
    if raw[:1] == [FROZEN_WORKER_FLAG]:
        # A frozen build has no ``python -m``; the launcher runs the app binary
        # with this flag, already network-restricted. Nothing else runs first.
        from moyena.perception.isolation.worker import main as worker_main  # noqa: PLC0415

        return worker_main(raw[1:])
    args = parse_args(argv)
    if args.self_check:
        return self_check()
    setup_logging(args.log_level, None if args.no_log_file else _log_dir() / "moyena.log")
    config_path = args.config or default_config_path()

    # Import Qt only after logging is configured, so import errors are logged.
    from moyena.app import MoyenaApp, create_qt_app  # noqa: PLC0415
    from moyena.core.single_instance import acquire_instance_lock  # noqa: PLC0415

    instance_lock = acquire_instance_lock(config_path.parent)
    if instance_lock is None:
        log.warning("Moyena is already running with %s; this copy exits", config_path)
        return 3

    try:
        app = MoyenaApp(
            create_qt_app(),
            config_path,
            reset_position=args.reset_position,
            diagnostics=True if args.diagnostics else None,
        )
        code = app.run(
            on_started=lambda: log.info(
                "Startup took %.0f ms", (time.perf_counter() - started) * 1000
            )
        )
    except Exception:
        log.critical("Moyena failed", exc_info=True)
        return 1
    finally:
        instance_lock.unlock()
    log.info("Exited with code %d", code)
    return code


if __name__ == "__main__":
    sys.exit(main())
