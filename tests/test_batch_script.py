"""Regression tests for the jellyfix-batch wrapper."""

import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parent.parent / "usr" / "bin" / "jellyfix-batch"
# Every external command jellyfix-batch and the stand-in jellyfix run.
TOOLS = ("basename", "cat", "chmod", "date", "dirname", "mkdir", "pgrep", "readlink", "realpath", "sleep", "tail")


def _bash_jobs_path(tmp_path: Path) -> str:
    """PATH holding the tools jellyfix-batch needs and no GNU Parallel."""
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in TOOLS:
        (tools / name).symlink_to(shutil.which(name))
    return str(tools)


@pytest.fixture(params=["bash-jobs", "parallel"])
def runner_path(request, tmp_path) -> str:
    """PATH that makes jellyfix-batch take one of its two job runners."""
    if request.param == "parallel":
        if shutil.which("parallel") is None:
            pytest.skip("GNU Parallel is not installed")
        return os.environ["PATH"]
    return _bash_jobs_path(tmp_path)


def _install(tmp_path: Path, fake_body: str) -> Path:
    """Copy jellyfix-batch into a bin folder next to a stand-in jellyfix."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shutil.copy2(SCRIPT, bin_dir / "jellyfix-batch")
    fake_jellyfix = bin_dir / "jellyfix"
    fake_jellyfix.write_text("#!/bin/sh\n" + fake_body, encoding="utf-8")
    fake_jellyfix.chmod(0o755)
    return bin_dir


def _run_batch(bin_dir: Path, path: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(bin_dir / "jellyfix-batch"), *args],
        env={**os.environ, "PATH": path, **(env or {})},
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )


def test_batch_preserves_shell_metacharacters_in_workdir(tmp_path, runner_path):
    media_dir = tmp_path / "Law & Order's Unit"
    media_dir.mkdir()
    args_file = tmp_path / "args.txt"
    bin_dir = _install(tmp_path, 'printf \'%s\\n\' "$@" > "$JELLYFIX_ARGS_FILE"\n')

    result = _run_batch(
        bin_dir,
        runner_path,
        "-n",
        "-l",
        str(tmp_path / "logs"),
        str(media_dir),
        env={"JELLYFIX_ARGS_FILE": str(args_file)},
    )

    assert result.returncode == 0, result.stdout + result.stderr

    args = args_file.read_text(encoding="utf-8").splitlines()
    workdir_index = args.index("--workdir")
    assert args[workdir_index + 1] == str(media_dir)


def test_batch_rejects_invalid_jobs(tmp_path):
    media_dir = tmp_path / "show"
    media_dir.mkdir()

    result = subprocess.run(
        [str(SCRIPT), "-j", "0", "-n", str(media_dir)],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 1
    assert "--jobs" in result.stderr


def test_batch_fails_when_a_folder_fails(tmp_path, runner_path):
    good_dir = tmp_path / "good"
    bad_dir = tmp_path / "bad"
    good_dir.mkdir()
    bad_dir.mkdir()
    bin_dir = _install(tmp_path, 'case "$2" in */bad) exit 3 ;; esac\n')

    result = _run_batch(bin_dir, runner_path, "-n", "-l", str(tmp_path / "logs"), str(good_dir), str(bad_dir))

    assert result.returncode == 1, result.stdout + result.stderr
    assert ("Usando GNU Parallel" in result.stdout) == (runner_path == os.environ["PATH"])


def test_batch_logs_default_to_state_dir(tmp_path, runner_path):
    media_dir = tmp_path / "show"
    media_dir.mkdir()
    bin_dir = _install(tmp_path, "echo preview\n")
    state_dir = tmp_path / "state"

    result = _run_batch(bin_dir, runner_path, "-n", str(media_dir), env={"XDG_STATE_HOME": str(state_dir)})

    assert result.returncode == 0, result.stdout + result.stderr
    log_dir = state_dir / "jellyfix" / "logs"
    assert len(list(log_dir.glob("*_show.log"))) == 1
    assert log_dir.stat().st_mode & 0o777 == 0o700


def test_batch_runs_jellyfix_beside_it(tmp_path, runner_path):
    media_dir = tmp_path / "show"
    media_dir.mkdir()
    bin_dir = _install(tmp_path, "exit 0\n")
    decoy_dir = tmp_path / "decoy"
    decoy_dir.mkdir()
    decoy = decoy_dir / "jellyfix"
    decoy.write_text("#!/bin/sh\nexit 7\n", encoding="utf-8")
    decoy.chmod(0o755)

    result = _run_batch(bin_dir, f"{decoy_dir}:{runner_path}", "-n", "-l", str(tmp_path / "logs"), str(media_dir))

    assert result.returncode == 0, result.stdout + result.stderr


def test_batch_log_holds_jellyfix_output(tmp_path, runner_path):
    media_dir = tmp_path / "show"
    media_dir.mkdir()
    bin_dir = _install(tmp_path, "echo 'planned: rename'\necho 'Traceback: boom' >&2\nexit 1\n")
    log_dir = tmp_path / "logs"

    result = _run_batch(bin_dir, runner_path, "-n", "-l", str(log_dir), str(media_dir))

    assert result.returncode == 1, result.stdout + result.stderr
    (log,) = log_dir.glob("*_show.log")
    text = log.read_text(encoding="utf-8")
    assert "planned: rename" in text
    assert "Traceback: boom" in text


def _press_ctrl_c(process: subprocess.Popen) -> None:
    """Send SIGINT to the whole foreground group, as a terminal's Ctrl+C does."""
    os.killpg(process.pid, signal.SIGINT)


@pytest.mark.parametrize("presses", [1, 2])
def test_batch_interrupt_waits_for_rollback(tmp_path, presses):
    media_dir = tmp_path / "show"
    media_dir.mkdir()
    marks = tmp_path / "marks"
    bin_dir = _install(
        tmp_path,
        "trap 'sleep 1; echo rolled-back >> \"$MARKS\"; exit 143' TERM\n"
        'echo started >> "$MARKS"\n'
        "sleep 5 &\n"
        "wait $!\n"
        'echo finished >> "$MARKS"\n',
    )

    batch = subprocess.Popen(
        [str(bin_dir / "jellyfix-batch"), "-n", "-l", str(tmp_path / "logs"), str(media_dir)],
        env={**os.environ, "PATH": _bash_jobs_path(tmp_path), "MARKS": str(marks)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.monotonic() + 10
    while not marks.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    for _ in range(presses):
        _press_ctrl_c(batch)
        time.sleep(0.3)

    assert batch.wait(timeout=10) == 130
    assert marks.read_text(encoding="utf-8") == "started\nrolled-back\n"
    time.sleep(5)
    assert marks.read_text(encoding="utf-8") == "started\nrolled-back\n"


@pytest.mark.parametrize(
    ("status", "reported"),
    [(3, "Pastas com erro: 3"), (101, "Pastas com erro: mais de 100"), (255, "GNU Parallel falhou")],
)
def test_batch_reports_parallel_status(tmp_path, status, reported):
    media_dir = tmp_path / "show"
    media_dir.mkdir()
    bin_dir = _install(tmp_path, "exit 0\n")
    path = _bash_jobs_path(tmp_path)
    fake_parallel = Path(path) / "parallel"
    # GNU Parallel exits with the failed job count, 101 past 100 failures, 255 on its own error.
    fake_parallel.write_text(f"#!/bin/sh\nexit {status}\n", encoding="utf-8")
    fake_parallel.chmod(0o755)

    result = _run_batch(bin_dir, path, "-n", "-l", str(tmp_path / "logs"), str(media_dir))

    assert result.returncode == 1, result.stdout + result.stderr
    assert reported in re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)


def test_batch_summary_ignores_environment_label(tmp_path):
    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    bin_dir = _install(tmp_path, "exit 3\n")

    result = _run_batch(
        bin_dir,
        _bash_jobs_path(tmp_path),
        "-n",
        "-l",
        str(tmp_path / "logs"),
        str(bad_dir),
        env={"FAIL_LABEL": "boom"},
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Pastas com erro: 1" in re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)


def test_batch_term_stops_parallel_once(tmp_path):
    media_dir = tmp_path / "show"
    media_dir.mkdir()
    marks = tmp_path / "marks"
    bin_dir = _install(tmp_path, "exit 0\n")
    path = _bash_jobs_path(tmp_path)
    fake_parallel = Path(path) / "parallel"
    fake_parallel.write_text(
        "#!/bin/sh\n"
        'stop() { echo stop >> "$MARKS"; sleep 1; echo term >> "$MARKS"; exit 143; }\n'
        "trap stop INT TERM\n"
        'echo started >> "$MARKS"\n'
        "sleep 5 &\n"
        "wait $!\n"
        'echo finished >> "$MARKS"\n',
        encoding="utf-8",
    )
    fake_parallel.chmod(0o755)

    batch = subprocess.Popen(
        [str(bin_dir / "jellyfix-batch"), "-n", "-l", str(tmp_path / "logs"), str(media_dir)],
        env={**os.environ, "PATH": path, "MARKS": str(marks)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.monotonic() + 10
    while not marks.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    batch.send_signal(signal.SIGTERM)

    assert batch.wait(timeout=10) == 130
    assert marks.read_text(encoding="utf-8") == "started\nstop\nterm\n"


@pytest.mark.parametrize(
    ("args", "answer", "expected"),
    [
        (("-n",), "", ["--dry-run"]),
        ((), "n", []),
        ((), "s", ["--execute"]),
    ],
)
def test_batch_mode_reaches_jellyfix(tmp_path, args, answer, expected):
    calls = tmp_path / "calls"
    bin_dir = _install(
        tmp_path, f'for arg; do case "$arg" in --dry-run|--execute) echo "$arg" >> "{calls}";; esac; done\n'
    )
    media_dir = tmp_path / "media"
    media_dir.mkdir()

    result = subprocess.run(
        [str(bin_dir / "jellyfix-batch"), *args, "-l", str(tmp_path / "logs"), str(media_dir)],
        env={**os.environ, "PATH": _bash_jobs_path(tmp_path)},
        input=answer,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert (calls.read_text(encoding="utf-8").split() if calls.exists() else []) == expected


def test_batch_skips_missing_folders(tmp_path):
    seen = tmp_path / "seen"
    bin_dir = _install(tmp_path, f'echo "$2" >> "{seen}"\n')
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    not_a_folder = tmp_path / "movie.mkv"
    not_a_folder.write_bytes(b"x")

    result = _run_batch(
        bin_dir,
        _bash_jobs_path(tmp_path),
        "-n",
        "-l",
        str(tmp_path / "logs"),
        str(not_a_folder),
        str(tmp_path / "missing"),
        str(media_dir),
    )

    assert result.returncode == 0, result.stderr
    assert seen.read_text(encoding="utf-8").split() == [str(media_dir)]


@pytest.mark.skipif(shutil.which("parallel") is None, reason="jellyfix-batch runs jobs one by one without GNU Parallel")
def test_ctrl_c_stops_jobs_once(tmp_path):
    """Guards: data loss: a second stop request can cut a job's rollback short."""
    media_dir = tmp_path / "show"
    media_dir.mkdir()
    marks = tmp_path / "marks"
    bin_dir = _install(
        tmp_path,
        "trap 'echo term >> \"$MARKS\"' TERM\n"
        'echo started >> "$MARKS"\n'
        "sleep 3 & wait $!\n"
        "sleep 1 & wait $!\n"
        'echo rolled-back >> "$MARKS"\n'
        "exit 143\n",
    )

    batch = subprocess.Popen(
        [str(bin_dir / "jellyfix-batch"), "-n", "-l", str(tmp_path / "logs"), str(media_dir)],
        env={**os.environ, "MARKS": str(marks)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.monotonic() + 10
    while not marks.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.2)
    _press_ctrl_c(batch)

    assert batch.wait(timeout=30) == 130
    assert marks.read_text(encoding="utf-8") == "started\nterm\nrolled-back\n"
