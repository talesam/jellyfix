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
