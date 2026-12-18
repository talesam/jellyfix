"""Contract tests for the jellyfix CLI: default mode and exit status."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

MAIN = Path(__file__).resolve().parent.parent / "usr" / "share" / "jellyfix" / "main.py"
VIDEO = "movie.name.2023.1080p.mkv"


def _run_cli(tmp_path: Path, library: Path, *args: str) -> subprocess.CompletedProcess:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {**os.environ, "HOME": str(home)}
    env.pop("TMDB_API_KEY", None)
    return subprocess.run(
        [sys.executable, str(MAIN), "--workdir", str(library), "--no-metadata", "-q", *args],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


@pytest.fixture
def library(tmp_path: Path) -> Path:
    folder = tmp_path / "library"
    folder.mkdir()
    (folder / VIDEO).write_bytes(b"")
    return folder


@pytest.mark.parametrize("mode", [[], ["--non-interactive"]], ids=["interactive", "non-interactive"])
def test_default_is_dry_run(tmp_path, library, mode):
    result = _run_cli(tmp_path, library, *mode)

    assert result.returncode == 0, result.stdout + result.stderr
    assert [p.name for p in library.iterdir()] == [VIDEO]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the read-only folder")
@pytest.mark.parametrize("mode", [["--yes"], ["--non-interactive"]], ids=["interactive", "non-interactive"])
def test_failed_operation_exits_nonzero(tmp_path, library, mode):
    library.chmod(0o555)
    try:
        result = _run_cli(tmp_path, library, "--execute", *mode)
    finally:
        library.chmod(0o755)

    assert result.returncode == 1, result.stdout + result.stderr
    assert (library / VIDEO).exists()


SIGTERM_DURING_RUN = """
import os, runpy, signal, sys, time
namespace = runpy.run_path(sys.argv[1], run_name="jellyfix_main")

def run_cli():
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(10)
    return 0

namespace["main"].__globals__["run_cli"] = run_cli
sys.argv = ["jellyfix", "--workdir", sys.argv[2], "--no-metadata", "-q"]
sys.exit(namespace["main"]())
"""


def test_sigterm_cancels_like_ctrl_c(tmp_path, library):
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [sys.executable, "-c", SIGTERM_DURING_RUN, str(MAIN), str(library)],
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "cancelled" in result.stdout


SECOND_SIGTERM_DURING_ROLLBACK = """
import os, runpy, signal, sys, time
namespace = runpy.run_path(sys.argv[1], run_name="jellyfix_main")

def run_cli():
    try:
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(10)
    except KeyboardInterrupt:
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.1)
        print("rolled back")
        raise
    return 0

namespace["main"].__globals__["run_cli"] = run_cli
sys.argv = ["jellyfix", "--workdir", sys.argv[2], "--no-metadata", "-q"]
sys.exit(namespace["main"]())
"""


def test_second_sigterm_spares_rollback(tmp_path, library):
    """Guards: data loss: jellyfix-batch and GNU Parallel can both pass on one Ctrl+C."""
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [sys.executable, "-c", SECOND_SIGTERM_DURING_ROLLBACK, str(MAIN), str(library)],
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "rolled back" in result.stdout


@pytest.mark.parametrize("mode", [["--yes"], ["--non-interactive"]], ids=["interactive", "non-interactive"])
def test_linked_workdir_keeps_link(tmp_path, mode):
    real = tmp_path / "downloads" / "Avatar.2009"
    real.mkdir(parents=True)
    (real / "Avatar.2009.mkv").write_bytes(b"")
    link = tmp_path / "library" / "Avatar.2009"
    link.parent.mkdir()
    link.symlink_to(real)

    result = _run_cli(tmp_path, link, "--execute", *mode)

    assert result.returncode == 0, result.stdout + result.stderr
    assert link.is_dir()
    assert [p.name for p in real.iterdir()] == ["Avatar (2009)"]
