"""A second Moyena using the same config must not start (two characters, one camera)."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

from moyena.core.single_instance import LOCK_NAME, acquire_instance_lock


def test_second_lock_on_same_folder_is_refused(tmp_path: Path) -> None:
    first = acquire_instance_lock(tmp_path)
    assert first is not None
    assert acquire_instance_lock(tmp_path) is None
    first.unlock()


def test_lock_is_free_again_after_release(tmp_path: Path) -> None:
    first = acquire_instance_lock(tmp_path)
    assert first is not None
    first.unlock()
    again = acquire_instance_lock(tmp_path)
    assert again is not None
    again.unlock()


def test_locks_on_different_config_folders_are_independent(tmp_path: Path) -> None:
    a = acquire_instance_lock(tmp_path / "a")
    b = acquire_instance_lock(tmp_path / "b")
    assert a is not None and b is not None
    a.unlock()
    b.unlock()


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    return env


def test_lock_left_by_a_dead_process_is_taken_over(tmp_path: Path) -> None:
    # A crashed Moyena leaves its lock file behind; the next start must not be blocked.
    code = textwrap.dedent(
        f"""
        import os
        from pathlib import Path
        from moyena.core.single_instance import acquire_instance_lock
        lock = acquire_instance_lock(Path({str(tmp_path)!r}))
        assert lock is not None
        os._exit(0)  # die without releasing
        """
    )
    subprocess.run([sys.executable, "-c", code], check=True, env=_env(), timeout=60)
    assert (tmp_path / LOCK_NAME).exists()
    lock = acquire_instance_lock(tmp_path)
    assert lock is not None
    lock.unlock()


def test_second_moyena_process_exits_at_once(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    held = acquire_instance_lock(tmp_path)  # stands in for a running Moyena
    assert held is not None
    try:
        result = subprocess.run(
            [sys.executable, "-m", "moyena", "--config", str(config), "--no-log-file"],
            env=_env(),
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        held.unlock()
    assert result.returncode == 3
    assert "already running" in result.stderr
    assert not config.exists()  # exited before loading or writing the config
