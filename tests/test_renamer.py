"""Tests for core/renamer.py safety behavior."""

import errno
import os
import signal
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from jellyfix.core import renamer as renamer_module
from jellyfix.core.metadata import Metadata
from jellyfix.core.renamer import RenameOperation, Renamer
from jellyfix.core.scanner import scan_library
from jellyfix.utils.config import Config, get_config, set_config


def _renamer(tmp_path: Path) -> Renamer:
    config = MagicMock()
    config.fetch_metadata = False

    with patch("jellyfix.core.renamer.get_config", return_value=config):
        renamer = Renamer()

    renamer.work_dir = tmp_path
    return renamer


def test_execute_aborts_before_delete_when_reversible_operation_fails(tmp_path):
    delete_target = tmp_path / "foreign.spa.srt"
    delete_target.write_text("subtitle", encoding="utf-8")

    renamer = _renamer(tmp_path)
    renamer.operations = [
        RenameOperation(
            source=delete_target,
            destination=delete_target,
            operation_type="delete",
            reason="delete foreign subtitle",
        ),
        RenameOperation(
            source=tmp_path / "missing.mkv",
            destination=tmp_path / "renamed.mkv",
            operation_type="rename",
            reason="missing source",
        ),
    ]

    stats = renamer.execute_operations(dry_run=False)

    assert stats["failed"] == 1
    assert stats["deleted"] == 0
    assert delete_target.exists()


def test_untagged_kept_subtitle_receives_detected_language(tmp_path):
    subtitle = tmp_path / "Movie.srt"
    subtitle.write_text(
        "1\n00:00:01,000 --> 00:00:04,000\n"
        "You cannot leave this place right now because we still have important work to do. "
        "She will return home when everything is finished, and he wants to speak with everyone. "
        "Where did you find these people and why are they waiting outside the building?\n",
        encoding="utf-8",
    )
    renamer = _renamer(tmp_path)
    renamer.config.rename_no_lang = True
    renamer.config.remove_foreign_subs = False
    renamer.config.kept_languages = ["por", "eng"]
    renamer.config.min_pt_words = 5

    renamer._plan_subtitle_other_operations(subtitle)

    assert len(renamer.operations) == 1
    assert renamer.operations[0].destination == tmp_path / "Movie.eng.srt"


def test_untagged_detected_foreign_subtitle_is_not_deleted(tmp_path):
    subtitle = tmp_path / "Movie.srt"
    subtitle.write_text(
        "1\n00:00:01,000 --> 00:00:04,000\n"
        "Vous ne pouvez pas quitter cet endroit maintenant parce que nous avons encore du travail. "
        "Elle rentrera chez elle quand tout sera terminé et il souhaite parler avec tout le monde. "
        "Pourquoi ces personnes attendent-elles toujours devant le bâtiment ce soir ?\n",
        encoding="utf-8",
    )
    renamer = _renamer(tmp_path)
    renamer.config.rename_no_lang = True
    renamer.config.remove_foreign_subs = True
    renamer.config.kept_languages = ["por", "eng"]
    renamer.config.all_languages = {"por": "Portuguese", "eng": "English", "fre": "French"}
    renamer.config.min_pt_words = 5

    renamer._plan_subtitle_other_operations(subtitle)

    assert renamer.operations == []


class _FakeTvMetadata:
    """Metadata escolhido manualmente no SearchDialog (media_type explícito)."""

    title = "Dark"
    original_title = "Dark"
    year = 2017
    tmdb_id = 70523
    imdb_id = None
    media_type = "tvshow"


def _tv_renamer(tmp_path: Path) -> Renamer:
    renamer = _renamer(tmp_path)
    renamer.config.organize_folders = True
    renamer.config.add_quality_tag = False
    renamer.config.use_ffprobe = False
    renamer.config.rename_nfo = False
    renamer.config.remove_non_media = False
    renamer.config.rename_no_lang = False
    renamer.config.remove_foreign_subs = False
    renamer.config.kept_languages = ["por", "eng"]
    return renamer


def test_manual_tvshow_without_episode_pattern_does_not_crash(tmp_path):
    """Marcar como série um arquivo sem SxxExx não deve estourar TypeError."""
    video = tmp_path / "Dark 2017 1080p.mkv"
    video.write_bytes(b"x")

    renamer = _tv_renamer(tmp_path)
    ops = renamer.replan_for_video_with_metadata(video_path=video, metadata=_FakeTvMetadata(), work_dir=tmp_path)

    assert ops == []


def test_manual_tvshow_infers_episode_from_loose_marker(tmp_path):
    video = tmp_path / "Dark Ep 3.mkv"
    video.write_bytes(b"x")

    renamer = _tv_renamer(tmp_path)
    ops = renamer.replan_for_video_with_metadata(video_path=video, metadata=_FakeTvMetadata(), work_dir=tmp_path)

    assert ops[0].destination == (tmp_path / "Dark (2017) [tmdbid-70523]" / "Season 01" / "Dark - S01E03.mkv")


def test_manual_tvshow_infers_season_from_season_folder(tmp_path):
    video = tmp_path / "Season 02" / "Dark 05.mkv"
    video.parent.mkdir()
    video.write_bytes(b"x")

    renamer = _tv_renamer(tmp_path)
    ops = renamer.replan_for_video_with_metadata(video_path=video, metadata=_FakeTvMetadata(), work_dir=tmp_path)

    assert ops[0].destination == (tmp_path / "Dark (2017) [tmdbid-70523]" / "Season 02" / "Dark - S02E05.mkv")


def test_manual_tvshow_keeps_series_folder_beside_old_one(tmp_path):
    """Sem work_dir a pasta nova era criada DENTRO da pasta de temporada."""
    video = tmp_path / "Dark Antiga (2017)" / "Season 03" / "Dark S03E07.mkv"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"x")

    renamer = _tv_renamer(tmp_path)
    ops = renamer.replan_for_video_with_metadata(video_path=video, metadata=_FakeTvMetadata(), work_dir=tmp_path)

    assert ops[0].destination == (tmp_path / "Dark (2017) [tmdbid-70523]" / "Season 03" / "Dark - S03E07.mkv")


def test_dois_videos_para_o_mesmo_destino_nao_viram_duas_operacoes(tmp_path):
    """
    Regressão: um match errado do TMDB mandava N vídeos para o MESMO caminho.
    A prévia mostrava N operações, mas na execução só a primeira roda (as outras
    são puladas por will_overwrite) — a prévia mentia sobre o resultado.
    """
    primeiro = tmp_path / "The Matrix 1999.mkv"
    segundo = tmp_path / "The.Matrix.1999.mkv"
    primeiro.write_bytes(b"x")
    segundo.write_bytes(b"x")

    renamer = _renamer(tmp_path)
    renamer.config.fetch_metadata = False
    renamer.config.organize_folders = True
    renamer.config.add_quality_tag = False
    renamer.config.use_ffprobe = False
    renamer.metadata_fetcher = None

    renamer._plan_video_rename(primeiro)
    renamer._plan_video_rename(segundo)

    destinos = [op.destination for op in renamer.operations]
    assert len(destinos) == len(set(destinos)), "dois vídeos reservaram o mesmo destino"
    assert len(renamer.operations) == 1
    assert renamer.operations[0].source == primeiro


def test_episodios_distintos_nao_conflitam(tmp_path):
    """O guard de conflito não pode barrar episódios legítimos da mesma série."""
    renamer = _tv_renamer(tmp_path)
    renamer.config.fetch_metadata = False
    renamer.metadata_fetcher = None

    episodios = []
    for ep in range(1, 14):
        f = tmp_path / f"[Grupo] Serial Experiments Lain - {ep:02d} [BD 1080p].mkv"
        f.write_bytes(b"x")
        episodios.append(f)
        renamer._plan_video_rename(f)

    assert len(renamer.operations) == 13
    destinos = [op.destination for op in renamer.operations]
    assert len(set(destinos)) == 13
    assert destinos[0].name == "Serial Experiments Lain - S01E01.mkv"
    assert destinos[0].parent.name == "Season 01"


@pytest.fixture
def config(tmp_path):
    cfg = Config(work_dir=tmp_path, fetch_metadata=False, dry_run=True)
    set_config(cfg)
    return cfg


def _plan(root: Path):
    return Renamer().plan_operations(root, scan_library(root))


def _destination(ops, source: Path) -> Path:
    return next(op.destination for op in ops if op.source == source)


@pytest.mark.parametrize(
    ("container", "filename", "folder"),
    [("Others", "Her.2013.mkv", "Her (2013)"), ("Music", "Us.2019.mkv", "Us (2019)")],
)
def test_title_in_container_name_stays(tmp_path, config, container, filename, folder):
    root = tmp_path / container
    root.mkdir()
    video = root / filename
    video.write_bytes(b"x")

    destination = _destination(_plan(root), video)

    assert destination == root / folder / f"{folder}.mkv"


class _Catalog:
    """A metadata fetcher answering show searches from a table of (title, year)."""

    shows = {
        ("Doctor Who", 1963): Metadata(title="Doctor Who", year=1963, tmdb_id=121),
        ("Doctor Who", 2005): Metadata(title="Doctor Who", year=2005, tmdb_id=57243),
        ("Dark", None): Metadata(title="Dark", year=2017, tmdb_id=70523),
    }

    def forget_failed_requests(self):
        pass

    def search_movie(self, title, year=None, interactive=False):
        return None

    def search_tvshow(self, title, year=None, interactive=False):
        return self.shows.get((title, year)) or self.shows.get((title, None))

    def get_tvshow_season_counts(self, tmdb_id):
        return None


def _apply(root: Path, files, selected=None) -> list:
    """Plan and run the library at root, files relative to it; the files beside root afterwards."""
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"x")
    scan = scan_library(root)
    if selected is not None:
        scan.video_files = [root / name for name in selected]
    get_config().fetch_metadata = True
    renamer = Renamer(metadata_fetcher=_Catalog())
    renamer.plan_operations(root, scan)

    assert renamer.execute_operations(dry_run=False)["failed"] == 0
    return sorted(path.relative_to(root.parent).as_posix() for path in root.parent.rglob("*") if path.is_file())


@pytest.mark.parametrize(
    ("work_name", "expected", "selected"),
    [
        ("Avatar.2009.1080p.BluRay", {"Avatar.2009.1080p.mkv": "Avatar (2009)/Avatar (2009) - 1080p.mkv"}, None),
        ("The.Crown.S03.1080p", {"The.Crown.S03E01.mkv": "The Crown/Season 03/The Crown - S03E01.mkv"}, None),
        (
            "Breaking Bad [tvdbid-81189]",
            {"Breaking.Bad.S01E01.mkv": "Breaking Bad/Season 01/Breaking Bad - S01E01.mkv"},
            None,
        ),
        (
            "Batman",
            {
                "Batman.1989.mkv": "Batman/Batman (1989)/Batman (1989).mkv",
                "Batman.Returns.1992.mkv": "Batman/Batman Returns (1992)/Batman Returns (1992).mkv",
            },
            None,
        ),
        (
            "Batman",
            {
                "Batman.1989.mkv": "Batman/Batman (1989)/Batman (1989).mkv",
                "Batman.Returns.1992.mkv": "Batman/Batman.Returns.1992.mkv",
            },
            ["Batman.1989.mkv"],
        ),
        (
            "Alien [Quadrilogy]",
            {
                "Alien.1979.mkv": "Alien [Quadrilogy]/Alien (1979)/Alien (1979).mkv",
                "Aliens.1986.mkv": "Alien [Quadrilogy]/Aliens (1986)/Aliens (1986).mkv",
            },
            None,
        ),
        (
            "Avatar.2009",
            {
                "Avatar.2009.1080p.mkv": "Avatar (2009)/Avatar (2009) - 1080p.mkv",
                "Avatar.2009.2160p.HDR.mkv": "Avatar (2009)/Avatar (2009) - 2160p.mkv",
            },
            None,
        ),
        (
            "Avatar.2009",
            {
                "Avatar.2009.1080p.mkv": "Avatar (2009)/Avatar (2009) - 1080p.mkv",
                "Avatar.2009.2160p.mkv": "Avatar (2009)/Avatar.2009.2160p.mkv",
            },
            ["Avatar.2009.1080p.mkv"],
        ),
        (
            "Avatar",
            {
                "Avatar (2009)/Avatar (2009) - 1080p.mkv": "Avatar/Avatar (2009)/Avatar (2009) - 1080p.mkv",
                "Avatar.2009.2160p.mkv": "Avatar/Avatar (2009)/Avatar (2009) - 2160p.mkv",
            },
            None,
        ),
        (
            "Avatar",
            {
                "Avatar.2009.CD1.mkv": "Avatar (2009)/Avatar (2009) - cd1.mkv",
                "Avatar.2009.CD2.mkv": "Avatar (2009)/Avatar (2009) - cd2.mkv",
            },
            None,
        ),
        (
            "Avatar.2009.DVD9",
            {"Avatar.2009.DVD9.mkv": "Avatar (2009)/Avatar (2009).mkv"},
            None,
        ),
        (
            "Avatar.2009",
            {
                "Avatar.2009.1080p.mkv": "Avatar (2009)/Avatar (2009) - 1080p.mkv",
                "Avatar.2009.Extended.Cut.1080p.mkv": "Avatar (2009)/Avatar (2009) - 1080p Extended Cut.mkv",
            },
            None,
        ),
        (
            "Avatar.2009",
            {
                "Avatar.2009.1080p.mkv": "Avatar (2009)/Avatar (2009) - 1080p.mkv",
                "trailers/Teaser.mkv": "Avatar (2009)/trailers/Teaser.mkv",
                "behind the scenes/Making Of.mkv": "Avatar (2009)/behind the scenes/Making Of.mkv",
            },
            None,
        ),
        (
            "Dark (2017)",
            {
                "Dark.S01E01.1080p.WEB.mkv": "Dark (2017) [tmdbid-70523]/Season 01/Dark - S01E01.mkv",
                "Dark.2017.S01E02.mkv": "Dark (2017) [tmdbid-70523]/Season 01/Dark - S01E02.mkv",
            },
            None,
        ),
        (
            "Dark",
            {
                "Season 01/Dark - S01E01.mkv": "Dark (2017) [tmdbid-70523]/Season 01/Dark - S01E01.mkv",
                "Dark.S01E02.mkv": "Dark (2017) [tmdbid-70523]/Season 01/Dark - S01E02.mkv",
            },
            ["Dark.S01E02.mkv"],
        ),
        (
            "Doctor Who",
            {
                "Doctor.Who.1963.S01E01.mkv": "Doctor Who/Doctor Who (1963) [tmdbid-121]/Season 01/Doctor Who - S01E01.mkv",
                "Doctor.Who.2005.S01E01.mkv": "Doctor Who/Doctor Who (2005) [tmdbid-57243]/Season 01/Doctor Who - S01E01.mkv",
            },
            None,
        ),
        (
            "The.Crown.S03",
            {
                "The.Crown.S03E01.mkv": "The Crown/Season 03/The Crown - S03E01.mkv",
                "The.Crown.S03E02.mkv": "The Crown/Season 03/The Crown - S03E02.mkv",
            },
            None,
        ),
    ],
    ids=[
        "one-movie",
        "one-season",
        "provider-tag",
        "two-movies",
        "unselected-movie",
        "collection",
        "versions",
        "unselected-version",
        "title-inside",
        "parts",
        "dvd9",
        "editions",
        "extras",
        "episodes-year",
        "organized-show",
        "same-name-shows",
        "episodes",
    ],
)
def test_work_dir_role_from_titles(tmp_path, config, work_name, expected, selected):
    root = tmp_path / work_name

    files = _apply(root, expected, selected)

    assert files == sorted(expected.values())


def test_linked_work_dir_keeps_name(tmp_path, config):
    real = tmp_path / "downloads" / "Avatar.2009"
    real.mkdir(parents=True)
    (real / "Avatar.2009.1080p.mkv").write_bytes(b"x")
    chosen = tmp_path / "library" / "Avatar.2009"
    chosen.parent.mkdir()
    chosen.symlink_to(real)
    renamer = Renamer()
    renamer.plan_operations(chosen, scan_library(chosen))

    assert renamer.execute_operations(dry_run=False)["failed"] == 0
    assert chosen.is_dir()
    assert (real / "Avatar (2009)" / "Avatar (2009) - 1080p.mkv").is_file()


@pytest.mark.parametrize("blocked", ["read-only-parent", "mount-point"])
def test_fixed_work_dir_keeps_name(tmp_path, config, monkeypatch, blocked):
    library = tmp_path / "library"
    root = library / "Avatar.2009"
    root.mkdir(parents=True)
    (root / "Avatar.2009.1080p.mkv").write_bytes(b"x")
    if blocked == "mount-point":
        real_ismount = os.path.ismount
        monkeypatch.setattr(os.path, "ismount", lambda path: Path(path) == root or real_ismount(path))
    else:
        real_access = os.access
        monkeypatch.setattr(os, "access", lambda path, mode: Path(path) != library and real_access(path, mode))
    renamer = Renamer()
    renamer.plan_operations(root, scan_library(root))
    stats = renamer.execute_operations(dry_run=False)

    assert stats["failed"] == 0
    assert (root / "Avatar (2009)" / "Avatar (2009) - 1080p.mkv").is_file()


def test_sticky_parent_keeps_name(tmp_path, config, monkeypatch):
    library = tmp_path / "shared"
    root = library / "Avatar.2009"
    root.mkdir(parents=True)
    library.chmod(0o1755)
    (root / "Avatar.2009.1080p.mkv").write_bytes(b"x")
    # Another user owns both: a sticky folder lets only the owner rename what it holds.
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(root).st_uid + 1)
    renamer = Renamer()

    ops = renamer.plan_operations(root, scan_library(root))

    assert not any(op.source == root for op in ops)


_BIND_RUN = """
import sys
from pathlib import Path
from jellyfix.core.renamer import Renamer
from jellyfix.core.scanner import scan_library
from jellyfix.utils.config import Config, set_config

root = Path(sys.argv[1])
set_config(Config(work_dir=root, fetch_metadata=False, dry_run=False))
renamer = Renamer()
renamer.plan_operations(root, scan_library(root))
print(renamer.execute_operations(dry_run=False)["failed"], sorted(p.name for p in root.iterdir()))
"""


def test_bind_mounted_folder_keeps_name(tmp_path):
    if shutil.which("unshare") is None:
        pytest.skip("unshare is not installed")
    source = tmp_path / "source" / "Avatar.2009"
    source.mkdir(parents=True)
    (source / "Avatar.2009.mkv").write_bytes(b"x")
    target = tmp_path / "library" / "Avatar.2009"
    target.mkdir(parents=True)
    script = 'mount --bind "$1" "$2" || exit 77; exec "$3" -c "$4" "$2"'
    result = subprocess.run(
        ["unshare", "-Urm", "sh", "-c", script, "sh", str(source), str(target), sys.executable, _BIND_RUN],
        env={**os.environ, "PYTHONPATH": str(Path(renamer_module.__file__).parents[2])},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode == 77 or "unshare: " in result.stderr:
        pytest.skip(f"no bind mount in a user namespace: {result.stderr.strip()}")

    assert result.returncode == 0, result.stderr
    assert result.stdout.split("\n")[-2] == "0 ['Avatar (2009)']"


def test_linked_named_video_stays(tmp_path, config):
    real = tmp_path / "downloads" / "Avatar (2009)"
    real.mkdir(parents=True)
    (real / "Avatar (2009).mkv").write_bytes(b"x")
    chosen = tmp_path / "Avatar (2009)"
    chosen.symlink_to(real)
    video = chosen / "Avatar (2009).mkv"
    renamer = Renamer()
    renamer.work_dir = real
    renamer.operations = [RenameOperation(video, real / "Avatar (2009)" / video.name, "move", "test")]

    renamer._flatten_into_work_dir(real / "Avatar (2009)")

    assert renamer.operations == []


def test_case_only_folder_rename(tmp_path, config, monkeypatch):
    root = tmp_path / "avatar (2009)"
    root.mkdir()
    (root / "Avatar.2009.mkv").write_bytes(b"x")
    titled = tmp_path / "Avatar (2009)"
    # A case-insensitive filesystem finds the chosen folder under the title's spelling.
    titled.mkdir()
    real_lstat = os.lstat
    monkeypatch.setattr(os, "lstat", lambda path, **kw: real_lstat(root if Path(path) == titled else path, **kw))

    ops = _plan(root)

    assert ops[-1].source == root and ops[-1].destination == titled
    assert not ops[-1].will_overwrite
    assert _destination(ops, root / "Avatar.2009.mkv") == root / "Avatar (2009).mkv"


def test_case_only_folder_rename_runs(tmp_path, config):
    root = tmp_path / "avatar (2009)"
    root.mkdir()
    (root / "Avatar.2009.mkv").write_bytes(b"x")
    renamer = Renamer()
    renamer.plan_operations(root, scan_library(root))

    stats = renamer.execute_operations(dry_run=False)

    assert stats["failed"] == 0
    assert [p.name for p in tmp_path.iterdir()] == ["Avatar (2009)"]
    assert (tmp_path / "Avatar (2009)" / "Avatar (2009).mkv").is_file()


def test_case_only_file_rename_runs(tmp_path):
    source = tmp_path / "avatar (2009).mkv"
    source.write_bytes(b"x")

    renamer_module._move_file(source, tmp_path / "Avatar (2009).mkv")

    assert [p.name for p in tmp_path.iterdir()] == ["Avatar (2009).mkv"]


def test_link_under_other_case_skipped(tmp_path):
    real = tmp_path / "Avatar.mkv"
    real.write_bytes(b"video")
    link = tmp_path / "avatar.mkv"
    link.symlink_to(real.name)

    assert RenameOperation(link, real, "rename", "case").will_overwrite


_CASEFOLD_RUN = """
import sys
from pathlib import Path
from jellyfix.core.renamer import Renamer
from jellyfix.core.scanner import scan_library
from jellyfix.utils.config import Config, set_config

root = Path(sys.argv[1]) / "avatar (2009)"
root.mkdir()
(root / "Avatar.2009.mkv").write_bytes(b"x")
set_config(Config(work_dir=root, fetch_metadata=False, dry_run=False))
renamer = Renamer()
renamer.plan_operations(root, scan_library(root))
assert renamer.execute_operations(dry_run=False)["failed"] == 0
print(sorted(path.name for path in root.parent.rglob("*")))
"""


def test_case_only_rename_on_casefold(tmp_path):
    """A casefold tmpfs in a user namespace stands in for exFAT and NTFS, which take the rename as a no-op."""
    if shutil.which("unshare") is None:
        pytest.skip("unshare is not installed")
    mount = tmp_path / "casefold"
    mount.mkdir()
    script = (
        'mount -t tmpfs -o casefold tmpfs "$1" || exit 77; mkdir "$1/library" && chattr +F "$1/library" || exit 77; '
        'exec "$2" -c "$3" "$1/library"'
    )
    result = subprocess.run(
        ["unshare", "-Urm", "sh", "-c", script, "sh", str(mount), sys.executable, _CASEFOLD_RUN],
        env={**os.environ, "PYTHONPATH": str(Path(renamer_module.__file__).parents[2])},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode == 77 or "unshare: " in result.stderr:
        pytest.skip(f"no casefold tmpfs in a user namespace: {result.stderr.strip()}")

    assert result.returncode == 0, result.stderr
    assert result.stdout.split("\n")[-2] == "['Avatar (2009)', 'Avatar (2009).mkv']"


@pytest.mark.parametrize(
    ("folder", "planned", "renamed", "flattened"),
    [
        ("Avatar (2009)", "Avatar (2009)/Avatar (2009).mkv", True, "Avatar (2009).mkv"),
        ("Avatar (2009)", "Avatar (2009)/../../Avatar (2009).mkv", True, None),
        ("..", "../Avatar (2009).mkv", False, None),
        ("Avatar (2009)/../..", "Avatar (2009)/../../Avatar (2009).mkv", False, None),
    ],
    ids=["title-folder", "outside-destination", "parent", "escape"],
)
def test_only_title_name_renames_work_dir(tmp_path, config, folder, planned, renamed, flattened):
    root = tmp_path / "Avatar"
    root.mkdir()
    video = root / "Avatar.2009.mkv"
    video.write_bytes(b"x")
    renamer = Renamer()
    renamer.work_dir = root
    renamer.operations = [RenameOperation(video, root / planned, "move_rename", "test")]
    renamer._planned_titles = [(video, folder, False, 2009, ("Avatar",))]

    work_dir_rename = renamer._settle_work_dir_role(root)

    assert (work_dir_rename.destination if work_dir_rename else None) == (tmp_path / folder if renamed else None)
    assert renamer.operations[0].destination == root / (flattened or planned)


def test_organize_off_keeps_current_folders(tmp_path, config):
    config.organize_folders = False
    root = tmp_path / "Library"
    show = root / "Dark"
    show.mkdir(parents=True)
    movie = root / "Her.2013.mkv"
    episode = show / "Dark.S01E02.mkv"
    for video in (movie, episode):
        video.write_bytes(b"x")

    ops = _plan(root)

    assert _destination(ops, movie) == root / "Her (2013).mkv"
    assert _destination(ops, episode) == show / "Dark - S01E02.mkv"


def test_organize_off_manual_episode_stays(tmp_path):
    video = tmp_path / "Dark Ep 3.mkv"
    video.write_bytes(b"x")
    renamer = _tv_renamer(tmp_path)
    renamer.config.organize_folders = False

    ops = renamer.replan_for_video_with_metadata(video_path=video, metadata=_FakeTvMetadata(), work_dir=tmp_path)

    assert ops[0].destination == tmp_path / "Dark - S01E03.mkv"


def test_rename_in_place_takes_artwork(tmp_path, config):
    config.organize_folders = False
    root = tmp_path / "Filmes"
    root.mkdir()
    for name in ("Her.2013.mkv", "Her.2013.nfo", "Her.2013-poster.jpg", "Her.2013 notes.jpg", "folder.jpg"):
        (root / name).write_bytes(b"x")

    moves = {op.source.name: op.destination for op in _plan(root)}

    assert moves["Her.2013.nfo"] == root / "Her (2013).nfo"
    assert moves["Her.2013-poster.jpg"] == root / "Her (2013)-poster.jpg"
    assert "Her.2013 notes.jpg" not in moves
    assert "folder.jpg" not in moves


def test_shared_folder_files_follow_owner(tmp_path, config):
    root = tmp_path / "Filmes"
    root.mkdir()
    for name in ("Alien.1979.mkv", "Zodiac.2007.mkv", "Zodiac.2007-poster.jpg", "folder.jpg", "notes.txt"):
        (root / name).write_bytes(b"x")

    moves = {op.source.name: op.destination for op in _plan(root)}

    assert moves["Zodiac.2007-poster.jpg"] == root / "Zodiac (2007)" / "Zodiac.2007-poster.jpg"
    assert "folder.jpg" not in moves
    assert "notes.txt" not in moves


def test_files_follow_longest_owner(tmp_path, config):
    root = tmp_path / "Filmes"
    root.mkdir()
    for name in ("Alien.mkv", "Alien 3.mkv", "Alien 3-poster.jpg", "Alien 3.nfo", "Alien-poster.jpg"):
        (root / name).write_bytes(b"x")
    scan = scan_library(root)
    scan.video_files = [root / "Alien.mkv"]

    moves = {op.source.name: op.destination for op in Renamer().plan_operations(root, scan)}

    assert moves["Alien-poster.jpg"] == root / "Alien" / "Alien-poster.jpg"
    assert "Alien 3-poster.jpg" not in moves
    assert "Alien 3.nfo" not in moves


@pytest.mark.parametrize("season_folder", ["", "Season 01"], ids=["loose", "season"])
def test_tvshow_nfo_stays_at_show_root(tmp_path, config, season_folder):
    root = tmp_path / "Series"
    show = root / "Dark.Complete"
    (show / season_folder).mkdir(parents=True)
    (show / "tvshow.nfo").write_bytes(b"x")
    for name in ("Dark.S01E01.mkv", "Dark.S01E02.mkv"):
        (show / season_folder / name).write_bytes(b"x")

    moves = {op.source.name: op.destination for op in _plan(root)}

    assert moves["tvshow.nfo"] == root / "Dark" / "tvshow.nfo"


def test_season_pack_files_follow_episodes(tmp_path, config):
    root = tmp_path / "Series"
    pack = root / "Dark.S01.1080p"
    pack.mkdir(parents=True)
    for name in ("Dark.S01E01.mkv", "Dark.S01E02.mkv", "folder.jpg"):
        (pack / name).write_bytes(b"x")

    destination = _destination(_plan(root), pack / "folder.jpg")

    assert destination == root / "Dark" / "Season 01" / "folder.jpg"


def _rename_across_devices(self, target):
    raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))


def _execute_move(tmp_path: Path, source: Path, destination: Path) -> dict:
    renamer = Renamer()
    renamer.work_dir = tmp_path
    renamer.operations = [RenameOperation(source, destination, "move_rename", "test")]
    return renamer.execute_operations(dry_run=False)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
@pytest.mark.parametrize("cross_device", [False, True], ids=["same-fs", "cross-fs"])
def test_failed_move_leaves_no_copy(tmp_path, config, monkeypatch, cross_device):
    source = tmp_path / "Others" / "Alien.1979.1080p.mkv"
    source.parent.mkdir()
    source.write_bytes(b"video")
    source.parent.chmod(0o555)
    destination = tmp_path / "Alien (1979)" / "Alien (1979) - 1080p.mkv"
    if cross_device:
        monkeypatch.setattr(Path, "rename", _rename_across_devices)
    try:
        stats = _execute_move(tmp_path, source, destination)
    finally:
        source.parent.chmod(0o755)

    assert stats["failed"] == 1
    assert source.read_bytes() == b"video"
    assert not destination.exists()


def test_manual_movie_takes_flagged_subtitles(tmp_path, config):
    from jellyfix.core.metadata import Metadata

    root = tmp_path / "Filmes"
    root.mkdir()
    video = root / "Matrix.1999.mkv"
    video.write_bytes(b"x")
    for name in ("Matrix.1999.eng.sdh.srt", "Matrix.1999.pt-BR.srt"):
        (root / name).write_text("1\n00:00:01,000 --> 00:00:02,000\nline\n", encoding="utf-8")
    metadata = Metadata(title="Matrix", year=1999, tmdb_id=603, media_type="movie")

    ops = Renamer().replan_for_video_with_metadata(video, metadata, work_dir=root)

    folder = root / "Matrix (1999) [tmdbid-603]"
    assert _destination(ops, root / "Matrix.1999.eng.sdh.srt") == folder / f"{folder.name}.eng.sdh.srt"
    assert _destination(ops, root / "Matrix.1999.pt-BR.srt") == folder / f"{folder.name}.por.srt"


@pytest.mark.parametrize("remove_non_media", [False, True], ids=["keep", "remove"])
def test_manual_movie_leaves_container_files(tmp_path, config, remove_non_media):
    from jellyfix.core.metadata import Metadata

    config.remove_non_media = remove_non_media
    root = tmp_path / "Filmes"
    root.mkdir()
    for name in ("Matrix.1999.mkv", "Matrix.1999.nfo", "Zodiac.2007.mkv", "Zodiac.2007.nfo", "folder.jpg", "notes.txt"):
        (root / name).write_bytes(b"x")
    metadata = Metadata(title="Matrix", year=1999, tmdb_id=603, media_type="movie")

    ops = Renamer().replan_for_video_with_metadata(root / "Matrix.1999.mkv", metadata, work_dir=root)

    assert {op.source.name for op in ops} == {"Matrix.1999.mkv", "Matrix.1999.nfo"}


SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello there, my friend.\n\n" * 5


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["Movie.2000.eng2.sdh.srt"], {"Movie.2000.eng2.sdh.srt": "Movie (2000).eng.sdh.srt"}),
        (
            ["Movie.2000.eng.srt", "Movie.2000.eng2.sdh.srt"],
            {"Movie.2000.eng.srt": "Movie (2000).eng.srt", "Movie.2000.eng2.sdh.srt": "Movie (2000).eng.sdh.srt"},
        ),
        (
            ["Movie.2000.pt-PT.srt", "Movie.2000.pt-PT2.srt"],
            {"Movie.2000.pt-PT.srt": "Movie (2000).pt-PT.srt", "Movie.2000.pt-PT2.srt": "Movie (2000).pt-PT2.srt"},
        ),
    ],
    ids=["promoted-sdh", "sdh-own-group", "pt-pt-follower"],
)
def test_variant_names_keep_flags(tmp_path, config, names, expected):
    config.kept_languages = ["por", "eng", "por-pt"]
    root = tmp_path / "Filmes"
    root.mkdir()
    (root / "Movie.2000.mkv").write_bytes(b"x")
    for name in names:
        (root / name).write_text(SRT, encoding="utf-8")

    moves = {op.source.name: op.destination for op in _plan(root)}

    assert {name: moves[name] for name in names} == {
        name: root / "Movie (2000)" / new_name for name, new_name in expected.items()
    }


def test_rename_variants_off_keeps_names(tmp_path, config):
    config.rename_por2 = False
    root = tmp_path / "Filmes"
    root.mkdir()
    (root / "Movie.2000.mkv").write_bytes(b"x")
    (root / "Movie.2000.eng2.srt").write_text(SRT * 3, encoding="utf-8")
    (root / "Movie.2000.srt").write_text(SRT, encoding="utf-8")
    (root / "Movie.2000.por2.srt").write_text(SRT.replace("Hello there, my friend", "Olá"), encoding="utf-8")

    moves = {op.source.name: op.destination for op in _plan(root)}

    folder = root / "Movie (2000)"
    assert moves["Movie.2000.eng2.srt"] == folder / "Movie (2000).eng2.srt"
    assert moves["Movie.2000.srt"] == folder / "Movie (2000).eng.srt"
    assert moves["Movie.2000.por2.srt"] == folder / "Movie (2000).por2.srt"


@pytest.mark.parametrize("names", [("sdh", "cc"), ("cc", "sdh")], ids=["sdh-first", "cc-first"])
def test_competing_sdh_names_follow_video(tmp_path, config, names):
    root = tmp_path / "Filmes"
    root.mkdir()
    (root / "Movie.2000.mkv").write_bytes(b"x")
    subtitles = [root / f"Movie.2000.eng.{flag}.srt" for flag in names]
    for subtitle in subtitles:
        subtitle.write_text(SRT, encoding="utf-8")
    scan = scan_library(root)
    scan.subtitle_files = subtitles

    ops = Renamer().plan_operations(root, scan)

    moves = {op.source.name: op.destination.name for op in ops}

    assert moves["Movie.2000.eng.sdh.srt"] == "Movie (2000).eng.sdh.srt"
    assert moves["Movie.2000.eng.cc.srt"] == "Movie (2000).eng.cc.srt"


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (
            ["Movie.2000.en.cc.forced.srt", "Movie.2000.eng.sdh.forced.srt"],
            {"Movie (2000).eng.cc.forced.srt", "Movie (2000).eng.sdh.forced.srt"},
        ),
        (["Movie.2000.en.srt", "Movie.2000.eng.srt"], {"Movie (2000).eng.srt", "Movie (2000).eng2.srt"}),
    ],
    ids=["alias-flag", "same-language"],
)
def test_conflict_fallback_uses_three_letters(tmp_path, config, names, expected):
    root = tmp_path / "Filmes"
    root.mkdir()
    (root / "Movie.2000.mkv").write_bytes(b"x")
    for name in names:
        (root / name).write_text(SRT, encoding="utf-8")

    moves = {op.source.name: op.destination.name for op in _plan(root)}

    assert {moves[name] for name in names} == expected


def test_extras_named_ancestor_ignored(tmp_path, config):
    root = tmp_path / "other" / "Movies"
    root.mkdir(parents=True)
    video = root / "Matrix.1999.mkv"
    video.write_bytes(b"x")

    ops = Renamer().plan_operations(root)

    assert _destination(ops, video) == root / "Matrix (1999)" / "Matrix (1999).mkv"


def test_hidden_folders_left_alone(tmp_path, config):
    root = tmp_path / "Filmes"
    trash = root / ".Trash-1000" / "files"
    trash.mkdir(parents=True)
    (trash / "Alien.1979.mkv").write_bytes(b"x")
    release = root / "Zodiac.2007"
    (release / ".@__thumb" / "trailers").mkdir(parents=True)
    (release / "Zodiac.2007.mkv").write_bytes(b"x")
    (release / ".@__thumb" / "trailers" / "thumb.mp4").write_bytes(b"x")

    for ops in (_plan(root), Renamer().plan_operations(root)):
        sources = {op.source for op in ops}
        assert sources == {release / "Zodiac.2007.mkv"}


def test_appledouble_files_ignored(tmp_path, config):
    root = tmp_path / "Filmes"
    release = root / "Alien.1979"
    release.mkdir(parents=True)
    for name in ("Alien.1979.mkv", "._Alien.1979.mkv", "poster.jpg", "trailer.mp4"):
        (release / name).write_bytes(b"x")

    moves = {op.source.name: op.destination for op in _plan(root)}

    folder = root / "Alien (1979)"
    assert moves["poster.jpg"] == folder / "poster.jpg"
    assert moves["trailer.mp4"] == folder / "trailer.mp4"


def test_existing_destination_skipped(tmp_path, config):
    source = tmp_path / "a.mkv"
    destination = tmp_path / "b.mkv"
    source.write_bytes(b"source")
    destination.write_bytes(b"destination")
    renamer = Renamer()
    renamer.work_dir = tmp_path
    renamer.operations = [RenameOperation(source, destination, "rename", "test")]

    stats = renamer.execute_operations(dry_run=False)

    assert stats["skipped"] == 1
    assert source.read_bytes() == b"source"
    assert destination.read_bytes() == b"destination"


def test_failure_reverts_earlier_moves(tmp_path, config):
    moved = tmp_path / "Alien.1979.mkv"
    moved.write_bytes(b"video")
    library = tmp_path / "Movies"
    library.mkdir()
    renamer = Renamer()
    renamer.work_dir = tmp_path
    renamer.operations = [
        RenameOperation(moved, library / "Alien (1979)" / "Alien (1979).mkv", "move_rename", "test"),
        RenameOperation(tmp_path / "missing.mkv", tmp_path / "other.mkv", "rename", "test"),
    ]

    stats = renamer.execute_operations(dry_run=False)

    assert (stats["failed"], stats["reverted"], stats["moved"]) == (1, 1, 0)
    assert moved.read_bytes() == b"video"
    assert list(library.iterdir()) == []


def test_failed_first_move_leaves_no_folder(tmp_path, config):
    renamer = Renamer()
    renamer.work_dir = tmp_path
    renamer.operations = [
        RenameOperation(tmp_path / "missing.mkv", tmp_path / "New" / "missing.mkv", "move", "test"),
    ]

    stats = renamer.execute_operations(dry_run=False)

    assert stats["failed"] == 1
    assert not (tmp_path / "New").exists()


def test_foreign_forced_never_deleted(tmp_path, config):
    root = tmp_path / "Library"
    movie = root / "Movie.2000"
    season = root / "Dark" / "Season 01"
    lonely = root / "Lonely"
    for folder in (movie, season, lonely):
        folder.mkdir(parents=True)
    (movie / "Movie.2000.mkv").write_bytes(b"x")
    (season / "Dark.S01E01.mkv").write_bytes(b"x")
    forced = [
        movie / "Movie.2000.spa.forced.srt",
        season / "Dark.S01E01.WEB.GRP.spa.forced.srt",
        lonely / "Lonely.spa.forced.srt",
    ]
    for subtitle in forced:
        subtitle.write_text(SRT, encoding="utf-8")

    deleted = {op.source for op in _plan(root) if op.operation_type == "delete"}

    assert deleted.isdisjoint(forced)


def test_mirabel_forced_duplicate_kept(tmp_path, config):
    root = tmp_path / "Filmes"
    root.mkdir()
    (root / "Movie.2000.mkv").write_bytes(b"x")
    for name in ("Movie.2000.por.sdh.forced.srt", "Movie.2000.pt-BR.hi.forced.srt"):
        (root / name).write_text(SRT, encoding="utf-8")

    ops = _plan(root)

    assert _destination(ops, root / "Movie.2000.pt-BR.hi.forced.srt") == (
        root / "Movie (2000)" / "Movie (2000).por.hi.forced.srt"
    )


def test_non_media_kept_when_option_off(tmp_path, config):
    root = tmp_path / "Filmes"
    root.mkdir()
    (root / "Movie.2000.mkv").write_bytes(b"x")
    (root / "notes.txt").write_text("notes")
    config.remove_non_media = True
    scan = scan_library(root)
    config.remove_non_media = False

    ops = Renamer().plan_operations(root, scan)

    assert [op for op in ops if op.operation_type == "delete"] == []


def test_symlinked_container_keeps_unrelated_files(tmp_path, config):
    real = tmp_path / "disk" / "Filmes"
    real.mkdir(parents=True)
    (real / "Alien.1979.mkv").write_bytes(b"x")
    (real / "folder.jpg").write_bytes(b"x")
    link = tmp_path / "Filmes"
    link.symlink_to(real)

    moves = {op.source.name: op.destination for op in _plan(link)}

    assert moves["Alien.1979.mkv"] == real / "Alien (1979)" / "Alien (1979).mkv"
    assert "folder.jpg" not in moves


@pytest.mark.parametrize("opened", ["symlink", "relative"])
def test_show_folder_keeps_files_unresolved(tmp_path, config, monkeypatch, opened):
    real = tmp_path / "disk" / "Series"
    show = real / "Dark"
    show.mkdir(parents=True)
    for name in ("Dark.S01E01.mkv", "Dark.S01E02.mkv", "tvshow.nfo", "poster.jpg"):
        (show / name).write_bytes(b"x")
    monkeypatch.chdir(tmp_path)
    root = Path("disk/Series")
    if opened == "symlink":
        root = tmp_path / "Series"
        root.symlink_to(real)

    moves = {op.source.name: op.destination for op in _plan(root)}

    assert moves["Dark.S01E01.mkv"].name == "Dark - S01E01.mkv"
    assert "tvshow.nfo" not in moves
    assert "poster.jpg" not in moves


def test_cross_fs_move_syncs_first(tmp_path, config, monkeypatch):
    source = tmp_path / "Alien.1979.mkv"
    source.write_bytes(b"video")
    destination = tmp_path / "Alien (1979)" / "Alien (1979).mkv"
    events = []
    real_fsync, real_unlink = os.fsync, Path.unlink

    def record_fsync(fd):
        events.append(("fsync", os.readlink(f"/proc/self/fd/{fd}")))
        real_fsync(fd)

    def record_unlink(self, missing_ok=False):
        events.append(("unlink", str(self)))
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "rename", _rename_across_devices)
    monkeypatch.setattr(os, "fsync", record_fsync)
    monkeypatch.setattr(Path, "unlink", record_unlink)

    stats = _execute_move(tmp_path, source, destination)

    assert stats["moved"] == 1
    assert destination.read_bytes() == b"video"
    assert events == [
        ("fsync", str(destination.resolve())),
        ("fsync", str(destination.parent.resolve())),
        ("unlink", str(source)),
    ]


@pytest.mark.parametrize(("refused", "moved"), [("folder", True), ("file", False)])
def test_folder_sync_refusal_tolerated(tmp_path, config, monkeypatch, refused, moved):
    source = tmp_path / "Alien.1979.mkv"
    source.write_bytes(b"video")
    destination = tmp_path / "Alien (1979)" / "Alien (1979).mkv"

    def fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode) == (refused == "folder"):
            raise OSError(errno.EINVAL, os.strerror(errno.EINVAL))

    monkeypatch.setattr(Path, "rename", _rename_across_devices)
    monkeypatch.setattr(os, "fsync", fsync)

    stats = _execute_move(tmp_path, source, destination)

    assert stats["moved"] == int(moved)
    assert (destination if moved else source).read_bytes() == b"video"
    assert source.exists() != moved


def test_cross_filesystem_move_keeps_symlink(tmp_path, config, monkeypatch):
    target = tmp_path / "store" / "Alien.1979.mkv"
    target.parent.mkdir()
    target.write_bytes(b"video")
    source = tmp_path / "Alien.1979.mkv"
    source.symlink_to(target)
    destination = tmp_path / "Alien (1979)" / "Alien (1979).mkv"
    monkeypatch.setattr(Path, "rename", _rename_across_devices)

    stats = _execute_move(tmp_path, source, destination)

    assert stats["moved"] == 1
    assert destination.readlink() == target
    assert not os.path.lexists(source)
    assert target.read_bytes() == b"video"


@pytest.mark.parametrize("interrupted", ["second-move", "first-log"])
def test_interrupt_reverts_applied_moves(tmp_path, config, monkeypatch, interrupted):
    first, second = tmp_path / "a.mkv", tmp_path / "b.mkv"
    for video in (first, second):
        video.write_bytes(b"video")
    renamer = Renamer()
    renamer.work_dir = tmp_path
    renamer.operations = [
        RenameOperation(first, tmp_path / "A" / "a.mkv", "move", "test"),
        RenameOperation(second, tmp_path / "B" / "b.mkv", "move", "test"),
    ]
    if interrupted == "first-log":
        monkeypatch.setattr(renamer.logger, "action", MagicMock(side_effect=[KeyboardInterrupt(), None]))
    else:
        real_move = renamer_module._move_file

        def move(source, destination):
            if source == second:
                raise KeyboardInterrupt
            real_move(source, destination)

        monkeypatch.setattr(renamer_module, "_move_file", move)

    with pytest.raises(KeyboardInterrupt):
        renamer.execute_operations(dry_run=False)

    assert first.read_bytes() == b"video"
    assert second.read_bytes() == b"video"
    assert not (tmp_path / "A").exists()


@pytest.mark.parametrize(
    ("interrupted", "spelled"),
    [(False, ""), (False, "Avatar.2009/.."), (True, "")],
    ids=["applied", "dotdot-source", "interrupted"],
)
def test_work_dir_rename_runs_last(tmp_path, config, monkeypatch, interrupted, spelled):
    root = tmp_path / "Avatar.2009"
    video = root / "Avatar.2009.1080p" / "Avatar.2009.mkv"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"video")
    titled = tmp_path / "Avatar (2009)"
    renamer = Renamer()
    renamer.work_dir = root
    renamer.operations = [
        RenameOperation(tmp_path / spelled / root.name, titled, "rename", "test"),
        RenameOperation(video, root / "Avatar (2009).mkv", "move_rename", "test"),
    ]
    if interrupted:
        # The second action logged is the folder rename, just applied.
        monkeypatch.setattr(renamer.logger, "action", MagicMock(side_effect=[None, KeyboardInterrupt(), None, None]))
        with pytest.raises(KeyboardInterrupt):
            renamer.execute_operations(dry_run=False)
    else:
        assert renamer.execute_operations(dry_run=False)["failed"] == 0

    if interrupted:
        assert video.read_bytes() == b"video"
        assert not titled.exists()
        assert renamer.work_dir == root
    else:
        assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")) == [
            "Avatar (2009)",
            "Avatar (2009)/Avatar (2009).mkv",
        ]
        assert renamer.work_dir == titled


def test_second_interrupt_finishes_revert(tmp_path, config, monkeypatch):
    videos = [tmp_path / f"{name}.mkv" for name in ("a", "b")]
    for video in videos:
        video.write_bytes(b"video")
    renamer = Renamer()
    renamer.work_dir = tmp_path
    renamer.operations = [
        *(RenameOperation(video, tmp_path / "New" / video.name, "move", "test") for video in videos),
        RenameOperation(tmp_path / "missing.mkv", tmp_path / "other.mkv", "rename", "test"),
    ]
    real_move = renamer_module._move_file

    def move(source, destination):
        if destination in videos:
            os.kill(os.getpid(), signal.SIGINT)
        real_move(source, destination)

    monkeypatch.setattr(renamer_module, "_move_file", move)
    # Python's own SIGINT handler, whatever an earlier test installed, and a
    # second thread, as GTK starts, that receives a signal the main thread blocks.
    previous_handler = signal.signal(signal.SIGINT, signal.default_int_handler)
    idle = threading.Event()
    helper = threading.Thread(target=idle.wait)
    helper.start()

    try:
        with pytest.raises(KeyboardInterrupt):
            renamer.execute_operations(dry_run=False)
    finally:
        idle.set()
        helper.join()
        signal.signal(signal.SIGINT, previous_handler)

    assert [video.read_bytes() for video in videos] == [b"video", b"video"]
    assert not (tmp_path / "New").exists()


@pytest.mark.parametrize("cross_device", [False, True], ids=["same-fs", "cross-fs"])
def test_relative_symlink_still_resolves(tmp_path, config, monkeypatch, cross_device):
    target = tmp_path / "store" / "Alien.1979.mkv"
    target.parent.mkdir()
    target.write_bytes(b"video")
    source = tmp_path / "lib" / "Alien.1979.mkv"
    source.parent.mkdir()
    source.symlink_to(Path("..") / "store" / target.name)
    destination = tmp_path / "lib" / "Alien (1979)" / "Alien (1979).mkv"
    if cross_device:
        monkeypatch.setattr(Path, "rename", _rename_across_devices)

    stats = _execute_move(tmp_path, source, destination)

    assert stats["moved"] == 1
    assert destination.is_symlink()
    assert not destination.readlink().is_absolute()
    assert destination.read_bytes() == b"video"
    assert not os.path.lexists(source)
