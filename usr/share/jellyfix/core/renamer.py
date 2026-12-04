"""Sistema de renomeação de arquivos para padrão Jellyfin"""

from pathlib import Path
from dataclasses import dataclass
from gettext import ngettext
import errno
import os
import re
import shutil
import signal
import stat
import threading

from ..utils.helpers import (
    clean_filename,
    normalize_spaces,
    extract_year,
    detect_subtitle_language,
    format_season_folder,
    in_hidden_folder,
    is_extras_path,
    is_image_file,
    parse_subtitle_name,
    build_subtitle_name,
    language_code_for_filename,
    extract_season_episode,
    is_video_file,
    is_subtitle_file,
    calculate_subtitle_quality,
    extract_quality_tag,
    detect_video_resolution,
    extract_edition,
    RE_EDITION,
)
from ..utils.config import get_config
from ..utils.i18n import _
from ..utils.logger import get_logger
from .detector import detect_media_type
from .metadata import MetadataFetcher

# Subtitle flags that build_subtitle_name writes under another name.
_ALIAS_FLAGS = frozenset({"cc", "hi", "foreign"})
_RE_PROVIDER_ID_TAG = re.compile(r"\[(?:tmdb|tvdb|imdb)id-[^\]]*\]", re.IGNORECASE)
# A part Jellyfin stacks into one movie ("Movie-cd1.mkv"). "part" is left out:
# it is often the title's own ("Deathly Hallows Part 1"); DVD5 and DVD9 are
# disc formats.
_RE_STACK_PART = re.compile(
    r"[\s._-]+[\[(]?(cd|dvd(?![59]\b)|dis[ck])[\s._-]*(\d+)[\])]?(?=[\s._\-\[(]|$)", re.IGNORECASE
)
# Where release information starts after a title: year, season, resolution,
# stacking part or a bracketed tag.
_RE_RELEASE_INFO_START = re.compile(
    r"\s(?:\(?(?:19|20)\d{2}\)?|s\d{1,2}(?:e\d+)?|season \d+|temporada \d+|\d{3,4}[pi]|[48]k"
    r"|(?:cd|dvd|dis[ck])\d+)(?=\s|$)|\s*[\[(]",
    re.IGNORECASE,
)


def _title_key(name: str) -> str:
    """The title a name starts with, comparable: "The.Crown.S03.1080p" gives "the crown"."""
    name = _RE_PROVIDER_ID_TAG.sub(" ", name).replace(".", " ").replace("_", " ")
    name = " ".join(RE_EDITION.sub(" ", name).split())
    release_info = _RE_RELEASE_INFO_START.search(name, 1)
    if release_info:
        name = name[: release_info.start()]
    return clean_filename(name.rstrip(" -")).lower()


def _media_folder_name(title: str, year: int | None, metadata) -> str:
    """Jellyfin folder name "Title (Year) [tmdbid-N]"; the provider tag needs metadata."""
    name = f"{title} ({year})" if year else title
    if metadata and metadata.tmdb_id:
        return f"{name} [tmdbid-{metadata.tmdb_id}]"
    if metadata and metadata.imdb_id:
        return f"{name} [imdbid-{metadata.imdb_id}]"
    return name


def _operation_type(source: Path, destination: Path) -> str:
    """'move_rename', 'move' or 'rename', from what differs between the two paths."""
    folder_changed = destination.parent != source.parent
    if folder_changed and destination.name != source.name:
        return "move_rename"
    return "move" if folder_changed else "rename"


def _move_file(source: Path, destination: Path) -> None:
    """Move a file, copying only across filesystems and never leaving two copies.

    A copy and its directory entry reach the disk before the source is
    removed, so a power cut cannot lose both. A symbolic link moves as a link;
    a relative one is pointed again from its new folder.
    """
    if source.is_symlink() and source.parent != destination.parent and not source.readlink().is_absolute():
        target = Path(os.path.realpath(source.parent)) / source.readlink()
        destination.symlink_to(os.path.relpath(target, os.path.realpath(destination.parent)))
        try:
            source.unlink()
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
        return
    if _case_only_rename(source, destination):
        # A case-insensitive filesystem can take a rename to its own name as a no-op.
        staging = source.with_name(f".{source.name}.jellyfix-{os.getpid()}")
        source.rename(staging)
        try:
            staging.rename(destination)
        except BaseException:
            staging.rename(source)
            raise
        return
    try:
        source.rename(destination)
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    try:
        shutil.copy2(source, destination, follow_symlinks=False)
        if not destination.is_symlink():
            for path in (destination, destination.parent):
                fd = os.open(path, os.O_RDONLY)
                try:
                    os.fsync(fd)
                except OSError as e:
                    # Some FUSE and network filesystems cannot sync a folder.
                    if path == destination or e.errno not in (errno.EINVAL, errno.ENOTSUP):
                        raise
                finally:
                    os.close(fd)
        source.unlink()
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def map_to_tmdb_episode(season: int, ep_start: int, ep_end: int, season_counts: dict[int, int]) -> tuple | None:
    """
    Converte para a numeração do TMDB um episódio cujo SxxExx não existe lá.

    Releases de anime longo dividem a série em "temporadas" próprias mas
    mantêm o número absoluto: "Black.Clover.S03E104" é o episódio 104, que no
    TMDB fica em S01E104 (a temporada 1 tem 170 episódios). Sem converter, o
    Jellyfin procura S03E104, não acha e o episódio fica sem metadados.

    Só converte quando o par do arquivo é impossível no TMDB (temporada
    inexistente ou episódio além do total dela). Se a temporada não existe,
    exige também que o episódio passe do total da temporada anterior, para
    não transformar um "S03E05" legítimo de outra divisão em S01E05.

    Returns:
        (season, ep_start, ep_end) na numeração do TMDB, ou None se não deve
        (ou não dá para) converter.
    """
    if not season_counts or season == 0:
        return None
    if season in season_counts:
        if ep_end <= season_counts[season]:
            return None
    else:
        previous = [s for s in season_counts if 0 < s < season]
        if not previous or ep_start <= season_counts[max(previous)]:
            return None

    def locate(absolute: int) -> tuple | None:
        offset = 0
        for number in sorted(s for s in season_counts if s > 0):
            count = season_counts[number]
            if absolute <= offset + count:
                return number, absolute - offset
            offset += count
        return None

    start = locate(ep_start)
    end = locate(ep_end)
    if not start or not end or start[0] != end[0]:
        return None
    return start[0], start[1], end[1]


def video_companions(video_path: Path) -> list[Path]:
    """Files beside a video that carry its name: subtitles, .nfo and images.

    A subtitle belongs to the video its parse_subtitle_name base names exactly,
    else to the one its normalized base matches, unless another video there
    has that exact name.
    """
    video_stem = video_path.stem
    video_normalized = normalize_spaces(video_stem)
    siblings = [path for path in video_path.parent.iterdir() if path.is_file() and path != video_path]
    other_video_stems = {path.stem for path in siblings if is_video_file(path)}
    companions = []
    for file_path in siblings:
        file_stem = file_path.stem
        if is_subtitle_file(file_path):
            base = parse_subtitle_name(file_stem)["base_name"]
            if base == video_stem or (base not in other_video_stems and normalize_spaces(base) == video_normalized):
                companions.append(file_path)
        elif file_path.suffix.lower() in (".nfo", ".jpg", ".png", ".jpeg"):
            if file_stem == video_stem or normalize_spaces(file_stem) == video_normalized:
                companions.append(file_path)
    return companions


def _mount_points() -> set:
    """Every mount point this process sees, bind mounts of the same filesystem included."""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as mountinfo:
            fields = [line.split()[4] for line in mountinfo]
    except FileNotFoundError:
        # No procfs: os.path.ismount alone decides.
        return set()
    return {re.sub(r"\\([0-7]{3})", lambda escape: chr(int(escape.group(1), 8)), field) for field in fields}


def _case_only_rename(source: Path, destination: Path) -> bool:
    """Whether destination is source itself under other letter case, as a case-insensitive filesystem finds it."""
    if source.name == destination.name or not os.path.lexists(destination):
        return False
    # lstat, not samefile: a link beside its target under other case is another entry.
    source_stat, destination_stat = os.lstat(source), os.lstat(destination)
    return (source_stat.st_dev, source_stat.st_ino) == (destination_stat.st_dev, destination_stat.st_ino)


@dataclass
class RenameOperation:
    """Representa uma operação de renomeação"""

    source: Path
    destination: Path
    operation_type: str  # 'rename', 'move', 'delete'
    reason: str

    @property
    def will_overwrite(self) -> bool:
        """Verifica se vai sobrescrever um arquivo existente"""
        return (
            self.destination.exists()
            and self.source != self.destination
            and not (self.source.exists() and _case_only_rename(self.source, self.destination))
        )


class Renamer:
    """Gerenciador de renomeação de arquivos"""

    def __init__(self, metadata_fetcher: MetadataFetcher | None = None):
        self.config = get_config()
        self.logger = get_logger()
        self.operations: list[RenameOperation] = []
        # Também inicializados por plan_operations/replan; aqui para que chamar
        # um planejador isolado (testes, GUI) nunca esbarre em atributo ausente.
        self.planned_destinations: set = set()
        self.video_operations_map: dict[str, RenameOperation] = {}
        # (video, media folder name, is show, year, candidate titles) per
        # planned video; the folder is None when it has no title.
        self._planned_titles: list[tuple] = []
        # Usa o metadata_fetcher fornecido (com cache de escolhas) ou cria novo
        if metadata_fetcher:
            self.metadata_fetcher = metadata_fetcher
        else:
            self.metadata_fetcher = MetadataFetcher() if self.config.fetch_metadata else None

    def _claim_video_destination(self, file_path: Path, new_path: Path) -> bool:
        """
        Reserva o destino de um vídeo, recusando se outro vídeo já o reservou.

        Os planejadores de legenda já faziam isso; os de vídeo não, então um
        match errado do TMDB podia mandar N episódios para o MESMO caminho e a
        prévia mostrava N operações como se todas fossem acontecer — na
        execução só a primeira roda e as demais são puladas por will_overwrite.
        Recusar aqui mantém os arquivos em conflito intocados e visíveis.

        Returns:
            True se o destino foi reservado; False se já estava em uso.
        """
        if new_path in self.planned_destinations:
            self.logger.warning(
                _(
                    "Destination conflict: %(source)s → %(target)s (already taken by another video; "
                    "keeping the file as it is)"
                )
                % {"source": file_path.name, "target": new_path.name}
            )
            return False

        self.planned_destinations.add(new_path)
        return True

    @staticmethod
    def _local_title(file_path: Path, media_info) -> tuple:
        """(title, year) of a video from its name alone, without its stacking part."""
        title = clean_filename(_RE_STACK_PART.sub("", normalize_spaces(media_info.title or file_path.stem)))
        return title, extract_year(file_path.stem)

    def _settle_work_dir_role(self, chosen: Path) -> RenameOperation | None:
        """Organize inside the chosen folder, and rename it, when it holds one title.

        The planners put every title in a subfolder of work_dir. When every
        video under work_dir, planned now or not, belongs to one media folder
        that does not exist there yet, and work_dir's own name is that title
        ("Avatar.2009.1080p/", "Dark (2017)/"), the files are organized in
        work_dir itself and work_dir is renamed to the media folder: the
        returned operation, which execute_operations runs last. Otherwise each
        title keeps its subfolder ("Batman/" with two movies, "Others/Her.mkv").
        ``chosen`` is the path the user opened: a symbolic link to work_dir
        would dangle after the rename, so its folder keeps its name, as does
        a mount point or a folder whose parent this user cannot write.
        """
        if not self.config.organize_folders or not self._planned_titles:
            return None
        folders = {(folder, is_show, year) for _video, folder, is_show, year, _titles in self._planned_titles}
        if len(folders) != 1:
            return None
        folder, is_show, year = folders.pop()
        if not folder or folder in (".", "..") or Path(folder).name != folder:
            return None
        titles = {
            _title_key(title)
            for _video, _folder, _is_show, _year, names in self._planned_titles
            for title in names
            if title
        }
        titles.discard("")
        inside = self.work_dir / folder
        if (
            _title_key(self.work_dir.name) not in titles
            or (self.work_dir.name != folder and not self._renamable(chosen))
            or os.path.lexists(inside)
            or (
                self.work_dir.name != folder
                and os.path.lexists(self.work_dir.parent / folder)
                and not _case_only_rename(self.work_dir, self.work_dir.parent / folder)
            )
            or not self._unplanned_videos_match(is_show, year, titles)
        ):
            return None

        self._flatten_into_work_dir(inside)
        if self.work_dir.name == folder:
            return None
        return RenameOperation(
            source=self.work_dir,
            destination=self.work_dir.parent / folder,
            operation_type="rename",
            reason=_("Rename the chosen folder to its title: %(source)s → %(target)s")
            % {
                "source": self.work_dir.name,
                "target": folder,
            },
        )

    def _renamable(self, chosen: Path) -> bool:
        """Whether the chosen folder can take another name without breaking its path."""
        if (
            chosen.is_symlink()
            or os.path.ismount(self.work_dir)
            or str(self.work_dir) in _mount_points()
            or not os.access(self.work_dir.parent, os.W_OK)
        ):
            return False
        # In a sticky folder (/tmp, a shared 1777 library) only the owner may rename an entry.
        parent = os.stat(self.work_dir.parent)
        user = os.geteuid()
        return not parent.st_mode & stat.S_ISVTX or user in (0, parent.st_uid, os.stat(self.work_dir).st_uid)

    def _unplanned_videos_match(self, is_show: bool, year: int | None, titles: set) -> bool:
        """Whether every main video under work_dir left out of the plan is that title, by its name alone."""
        planned_paths = {video.resolve() for video, *_rest in self._planned_titles}
        for video in self.work_dir.rglob("*"):
            if (
                video.name.startswith(".")
                or not is_video_file(video)
                or in_hidden_folder(video, self.work_dir)
                or is_extras_path(video, self.work_dir)
                or video.resolve() in planned_paths
            ):
                continue
            media_info = detect_media_type(video)
            video_title, video_year = self._local_title(video, media_info)
            if (
                media_info.is_tvshow() != is_show
                or _title_key(video_title) not in titles
                or (year and video_year and video_year != year)
            ):
                return False
        return True

    def _flatten_into_work_dir(self, inside: Path) -> None:
        """Plan into work_dir itself what was planned into its subfolder ``inside``."""
        inside = inside.resolve()
        operations = []
        for op in self.operations:
            destination = op.destination.resolve()
            if destination.is_relative_to(inside):
                self.planned_destinations.discard(op.destination)
                op.destination = self.work_dir / destination.relative_to(inside)
                self.planned_destinations.add(op.destination)
                # The source's own name is kept: a symbolic link moves as a link.
                if op.destination == op.source.parent.resolve() / op.source.name:
                    continue
                op.operation_type = _operation_type(op.source, op.destination)
            operations.append(op)
        self.operations = operations

    def plan_operations(self, directory: Path, scan_result=None) -> list[RenameOperation]:
        """
        Planeja todas as operações de renomeação.

        Args:
            directory: Diretório a processar
            scan_result: ScanResult opcional (se fornecido, usa arquivos filtrados; caso contrário, escaneia o diretório)

        Returns:
            Lista de operações planejadas
        """
        self.operations = []
        self.planned_destinations = set()  # Rastreia destinos para evitar conflitos
        self._planned_titles = []
        self.video_operations_map = {}  # Mapa: video_stem -> operação de vídeo
        self.work_dir = directory.resolve()  # Working directory for organizing files
        if self.metadata_fetcher:
            self.metadata_fetcher.forget_failed_requests()

        # Coleta todos os arquivos de legendas para processamento inteligente
        subtitle_files = []
        video_files = []

        if scan_result:
            # Usa arquivos do ScanResult filtrado
            self.logger.debug(
                f"Using filtered ScanResult - videos: {len(scan_result.video_files)}, subtitles: {len(scan_result.subtitle_files)}"
            )
            video_files = scan_result.video_files
            subtitle_files = scan_result.subtitle_files
        else:
            # Escaneia o diretório normalmente
            for file_path in directory.rglob("*"):
                if not file_path.is_file():
                    continue

                if file_path.name.startswith(".") or in_hidden_folder(file_path, directory):
                    continue

                # Extras do Jellyfin (trailer.mp4, behind the scenes/, ...)
                # não são mídia principal e não podem ser reorganizados.
                if is_extras_path(file_path, directory):
                    continue

                # Processa vídeos
                if is_video_file(file_path):
                    video_files.append(file_path)

                # Processa legendas
                elif is_subtitle_file(file_path):
                    # Ignora legendas vazias ou muito pequenas
                    if file_path.stat().st_size < self.config.min_subtitle_bytes:
                        continue
                    subtitle_files.append(file_path)

        # Processa arquivos Mirabel se configurado (ANTES de processar vídeos)
        if self.config.fix_mirabel_files:
            subtitle_files = self._plan_mirabel_fixes(subtitle_files)

        # Processa vídeos
        for file_path in video_files:
            self._plan_video_rename(file_path)
        work_dir_rename = self._settle_work_dir_role(directory)

        # Processa legendas que acompanham vídeos (move/renomeia junto)
        # Retorna lista de legendas já processadas
        processed_subtitles = self._plan_subtitle_companion(subtitle_files, video_files)

        # Processa legendas de forma inteligente (variações de idioma)
        # Exclui as que já foram processadas
        remaining_subtitles = [s for s in subtitle_files if s not in processed_subtitles]
        self._plan_subtitle_variants(remaining_subtitles, directory)

        # Remove arquivos não-mídia se configurado (ANTES de processar extras)
        if self.config.remove_non_media and scan_result and scan_result.non_media_files:
            self._plan_non_media_removal(scan_result.non_media_files)

        # Processa arquivos extras (NFO, imagens, etc) que devem acompanhar os vídeos
        self._plan_extra_files(directory, video_files, scan_result)

        if work_dir_rename:
            self.operations.append(work_dir_rename)
        return self.operations

    def replan_for_video_with_metadata(
        self, video_path: Path, metadata, work_dir: Path | None = None
    ) -> list[RenameOperation]:
        """
        Re-planeja operações para um vídeo específico usando novo metadata fornecido manualmente.
        Retorna lista de novas operações que devem substituir as antigas.

        Args:
            video_path: Caminho do arquivo de vídeo original
            metadata: Novo metadata selecionado manualmente (objeto Metadata)
            work_dir: Raiz da biblioteca (mesma usada no plano original). Sem ela,
                um episódio dentro de "Season 01/" acabava recriando a pasta da
                série DENTRO da pasta de temporada.

        Returns:
            Lista de novas operações (vídeo + legendas + extras) que substituirão as antigas
        """
        # Inicializa variáveis de controle
        self.operations = []
        self.planned_destinations = set()
        self.video_operations_map = {}
        self._planned_titles = []
        self.work_dir = Path(work_dir).resolve() if work_dir else video_path.parent.resolve()

        # Detecta tipo de mídia pelo nome do arquivo (fallback)
        media_info = detect_media_type(video_path)

        # Quando o metadata traz media_type explícito (escolha manual do usuário),
        # ele tem prioridade sobre a detecção por filename — caso contrário um filme
        # com "2" no título pode bater com um padrão de episódio.
        if metadata.media_type == "movie":
            new_video_op = self._plan_movie_rename_with_metadata(video_path, media_info, metadata)
        elif metadata.media_type == "tvshow":
            new_video_op = self._plan_tvshow_rename_with_metadata(video_path, media_info, metadata)
        elif media_info.is_movie():
            new_video_op = self._plan_movie_rename_with_metadata(video_path, media_info, metadata)
        elif media_info.is_tvshow():
            new_video_op = self._plan_tvshow_rename_with_metadata(video_path, media_info, metadata)
        else:
            return []  # Não é filme nem série, não faz nada
        work_dir_rename = self._settle_work_dir_role(Path(work_dir) if work_dir else video_path.parent)

        if not new_video_op:
            return []

        video_stem_original = video_path.stem
        video_normalized = normalize_spaces(video_stem_original)
        related_files = video_companions(video_path)

        # The folder's other files (backdrop.jpg, folder.jpg, movie.nfo) follow
        # the video only out of its own folder: a folder that keeps other
        # media, or holds the new one, keeps them (the _plan_extra_files rule).
        folder = video_path.parent
        shared = folder.resolve() in new_video_op.destination.parent.resolve().parents or any(
            path != video_path
            and is_video_file(path)
            and not path.name.startswith(".")
            and not is_extras_path(path, folder)
            for path in folder.iterdir()
        )
        folder_extras = []
        if not shared:
            folder_extras = [
                file_path
                for file_path in folder.iterdir()
                if file_path.is_file()
                and not file_path.name.startswith(".")
                and not is_video_file(file_path)
                and not is_subtitle_file(file_path)
                and file_path not in related_files
            ]

        # Separa por tipo
        subtitle_files = [f for f in related_files if is_subtitle_file(f)]
        nfo_files = [f for f in related_files if f.suffix.lower() == ".nfo"]
        image_files = [f for f in related_files if f.suffix.lower() in [".jpg", ".png", ".jpeg"]]

        # Configura mapa de operações de vídeo para _plan_subtitle_companion
        self.video_operations_map[video_stem_original] = new_video_op
        self.video_operations_map[video_normalized] = new_video_op

        # Planeja legendas companheiras (remove estrangeiras, renomeia)
        processed_subs = self._plan_subtitle_companion(subtitle_files, [video_path])

        # Planeja variantes de legendas (escolhe melhor qualidade, remove duplicadas)
        remaining_subs = [s for s in subtitle_files if s not in processed_subs]
        if remaining_subs:
            self._plan_subtitle_variants(remaining_subs, video_path.parent)

        # Planeja arquivos NFO
        if nfo_files and self.config.rename_nfo:
            new_video_stem = new_video_op.destination.stem
            new_video_folder = new_video_op.destination.parent

            for nfo_path in nfo_files:
                new_nfo_name = f"{new_video_stem}.nfo"
                new_nfo_path = new_video_folder / new_nfo_name

                if new_nfo_path != nfo_path:
                    op_type = _operation_type(nfo_path, new_nfo_path)

                    self.operations.append(
                        RenameOperation(
                            source=nfo_path,
                            destination=new_nfo_path,
                            operation_type=op_type,
                            reason=_("Follow the video: %(source)s → %(target)s")
                            % {
                                "source": nfo_path.name,
                                "target": new_nfo_name,
                            },
                        )
                    )

        # Planeja arquivos de imagem (com mesmo stem do vídeo)
        if image_files:
            new_video_folder = new_video_op.destination.parent

            for img_path in image_files:
                new_img_path = new_video_folder / img_path.name

                if new_img_path != img_path and new_img_path.parent != img_path.parent:
                    self.operations.append(
                        RenameOperation(
                            source=img_path,
                            destination=new_img_path,
                            operation_type="move",
                            reason=_("Follow the video"),
                        )
                    )

        # Handle extras (backdrop.jpg, folder.jpg, logo.png, movie.nfo, etc.)
        # that don't match video stem but belong to the same folder
        new_video_folder = new_video_op.destination.parent
        if new_video_folder != video_path.parent:
            planned_sources = {op.source for op in self.operations}

            # Extras do Jellyfin (trailer.mp4, behind the scenes/...) também
            # precisam migrar na correção manual, senão ficam órfãos na pasta
            # antiga — mesmo caso do planejamento normal. O helper já se protege
            # sozinho contra pastas contêiner.
            self._plan_extras_following_video(video_path.parent, new_video_folder, planned_sources)
            for extra_path in folder_extras:
                if extra_path in planned_sources:
                    continue
                if self.config.remove_non_media:
                    # Non-media files should be deleted, not moved
                    self.operations.append(
                        RenameOperation(
                            source=extra_path,
                            destination=extra_path,
                            operation_type="delete",
                            reason=_("Delete non-media file: %s") % extra_path.suffix,
                        )
                    )
                else:
                    new_extra_path = new_video_folder / extra_path.name
                    if new_extra_path.exists() and new_extra_path != extra_path:
                        continue
                    self.operations.append(
                        RenameOperation(
                            source=extra_path,
                            destination=new_extra_path,
                            operation_type="move",
                            reason=_("Move extra file with the video: %s") % extra_path.name,
                        )
                    )

        if work_dir_rename:
            self.operations.append(work_dir_rename)
        return self.operations

    def _plan_movie_rename_with_metadata(self, file_path: Path, media_info, metadata) -> RenameOperation | None:
        """
        Planeja renomeação de filme usando metadata fornecido (não busca TMDB).
        Retorna a operação planejada ou None.
        """
        title = clean_filename(metadata.title)
        # Jellyfin groups versions only when the full folder name is the prefix.
        base_name = _media_folder_name(title, metadata.year, metadata)
        new_name = self._movie_file_name(file_path, base_name)
        self._planned_titles.append(
            (
                file_path,
                base_name,
                False,
                metadata.year,
                (self._local_title(file_path, media_info)[0], title, metadata.original_title),
            )
        )

        if not self.config.organize_folders or file_path.parent.name == base_name:
            new_folder = file_path.parent
        else:
            new_folder = self.work_dir / base_name
        new_path = new_folder / new_name

        if new_path != file_path:
            op_type = _operation_type(file_path, new_path)

            if not self._claim_video_destination(file_path, new_path):
                return None

            op = RenameOperation(
                source=file_path,
                destination=new_path,
                operation_type=op_type,
                reason=_("Manual correction: %(title)s (%(year)s)")
                % {
                    "title": metadata.title,
                    "year": metadata.year,
                },
            )
            self.operations.append(op)
            return op

        return None

    def _movie_file_name(self, file_path: Path, base_name: str) -> str:
        """A movie file's name: its folder's base name, then the version label and the stacking part.

        The label is the quality tag and the edition ("1080p Extended Cut"), so
        two editions of one movie stay two versions.
        """
        name = base_name
        quality_tag = None
        if self.config.add_quality_tag:
            quality_tag = extract_quality_tag(file_path.stem)
            if not quality_tag and self.config.use_ffprobe:
                quality_tag = detect_video_resolution(file_path)
        label = " ".join(tag for tag in (quality_tag, extract_edition(file_path.stem)) if tag)
        if label:
            name += f" - {label}"
        part = _RE_STACK_PART.search(file_path.stem)
        if part:
            name += f" - {part.group(1).lower()}{part.group(2)}"
        return name + file_path.suffix

    def _resolve_season_episode(self, file_path: Path, media_info):
        """
        Resolve (season, episode_start, episode_end) para um episódio.

        Necessário porque, na escolha manual pelo SearchDialog, o usuário pode
        marcar como série um arquivo cujo nome não tem padrão SxxExx — aí
        media_info.season/episode_start vêm None. Tenta pasta de temporada e
        padrões soltos (Ep 5, Cap. 5, E05) antes de desistir.

        Returns:
            Tupla (season, ep_start, ep_end) ou None se não for possível deduzir.
        """
        season = media_info.season if media_info else None
        ep_start = media_info.episode_start if media_info else None
        ep_end = media_info.episode_end if media_info else None

        stem = file_path.stem

        # Temporada pela pasta pai ("Season 02", "Temporada 2")
        if season is None:
            for folder in (file_path.parent, file_path.parent.parent):
                name = folder.name.lower()
                if name.startswith(("season", "temporada")):
                    match = re.search(r"(\d+)", name)
                    if match:
                        season = int(match.group(1))
                        break

        # Episódio por padrões soltos, sem número de temporada no nome
        if ep_start is None:
            loose = re.search(
                r"(?:^|[\s._\-\[(])"
                r"(?:e|ep|epis[oó]dio|episode|cap|cap[ií]tulo)\s*\.?\s*"
                r"(\d{1,3})(?:\s*[\-–]\s*(?:e|ep)?\s*(\d{1,3}))?"
                r"(?=$|[\s._\-\])])",
                stem,
                re.IGNORECASE,
            )
            if loose:
                ep_start = int(loose.group(1))
                ep_end = int(loose.group(2)) if loose.group(2) else ep_start

        # Último recurso: número solto no nome, só quando o arquivo já está numa
        # pasta de temporada (contexto suficiente para confiar no número).
        if ep_start is None and file_path.parent.name.lower().startswith(("season", "temporada")):
            candidates = [int(n) for n in re.findall(r"(?<!\d)(\d{1,3})(?!\d)", stem) if not (1900 <= int(n) <= 2099)]
            if candidates:
                ep_start = candidates[0]
                ep_end = ep_start

        # Escolha manual de série: o usuário já disse que é episódio, então vale
        # o número solto no trecho do título, antes do ano e das tags de
        # release ("Kakugo.no.Susume.01.1996.DVDRemux" -> 1). Cortar ali evita
        # pegar o "1" de "DDP5.1" ou o "480" de "480i".
        if ep_start is None:
            title_part = re.split(
                r"[.\s_\-\[(](?:(?:19|20)\d{2}|\d{3,4}[pPiI]|4[kK])(?![0-9A-Za-z])",
                stem,
                maxsplit=1,
            )[0]
            numbers = re.findall(r"(?:^|[.\s_])(\d{1,3})(?=$|[.\s_])", title_part)
            if numbers:
                ep_start = ep_end = int(numbers[-1])

        if ep_start is None:
            return None

        # Sem temporada explícita, assume 1 — convenção do Jellyfin para séries
        # de temporada única.
        if season is None:
            season = 1
        if ep_end is None or ep_end < ep_start:
            ep_end = ep_start

        return (season, ep_start, ep_end)

    def _align_episode_with_tmdb(self, file_path: Path, metadata, season: int, ep_start: int, ep_end: int) -> tuple:
        """Ajusta (season, ep_start, ep_end) à numeração do TMDB, se preciso."""
        if not (self.metadata_fetcher and metadata and metadata.tmdb_id):
            return season, ep_start, ep_end
        counts = self.metadata_fetcher.get_tvshow_season_counts(metadata.tmdb_id)
        if not isinstance(counts, dict):
            return season, ep_start, ep_end
        mapped = map_to_tmdb_episode(season, ep_start, ep_end, counts)
        if not mapped:
            return season, ep_start, ep_end
        self.logger.info(
            _("↪ %(file)s: %(episode)s does not exist on TMDB; absolute numbering → %(mapped)s")
            % {
                "file": file_path.name,
                "episode": f"S{season:02d}E{ep_start:02d}",
                "mapped": f"S{mapped[0]:02d}E{mapped[1]:02d}",
            }
        )
        return mapped

    def _plan_tvshow_rename_with_metadata(self, file_path: Path, media_info, metadata) -> RenameOperation | None:
        """
        Planeja renomeação de série usando metadata fornecido (não busca TMDB).
        Retorna a operação planejada ou None.
        """
        se_info = self._resolve_season_episode(file_path, media_info)
        if se_info is None:
            self.logger.warning(
                _("✗ Could not find the season and episode in '%s'; episode not renamed") % file_path.name
            )
            self._planned_titles.append((file_path, None, True, None, ()))
            return None
        episode = self._align_episode_with_tmdb(file_path, metadata, *se_info)

        title = clean_filename(metadata.title)
        series_folder, new_series_folder, new_path = self._episode_destination(
            file_path,
            title,
            metadata.year,
            metadata,
            episode,
            (media_info.title if media_info else None, title, metadata.original_title),
        )

        if new_path != file_path:
            op_type = _operation_type(file_path, new_path)

            if new_series_folder != series_folder:
                reason = _("Manual correction: %(source)s → %(target)s") % {
                    "source": series_folder.name,
                    "target": new_series_folder.name,
                }
            else:
                reason = _("Manual correction: %(source)s → %(target)s") % {
                    "source": file_path.name,
                    "target": new_path.name,
                }

            if not self._claim_video_destination(file_path, new_path):
                return None

            op = RenameOperation(source=file_path, destination=new_path, operation_type=op_type, reason=reason)
            self.operations.append(op)
            return op

        return None

    def _episode_destination(
        self, file_path: Path, title: str, year: int | None, metadata, episode: tuple, titles: tuple
    ) -> tuple:
        """Plan an episode's place: (series folder, new series folder, new path).

        Jellyfin layout: "Series Folder/Season XX/Series - S01E01-E02.ext", from
        ``episode`` (season, first, last). With organize_folders off the
        episode keeps its folder. ``titles`` are the show's candidate names,
        recorded for _settle_work_dir_role.
        """
        expected_series_folder = _media_folder_name(title, year, metadata)
        self._planned_titles.append((file_path, expected_series_folder, True, year, titles))
        season, episode_start, episode_end = episode
        new_name = f"{title} - S{season:02d}E{episode_start:02d}"
        if episode_end != episode_start:
            new_name += f"-E{episode_end:02d}"
        new_name += file_path.suffix

        if file_path.parent.name.lower().startswith("season"):
            series_folder = file_path.parent.parent
        else:
            series_folder = file_path.parent

        if not self.config.organize_folders:
            return series_folder, series_folder, file_path.parent / new_name

        if series_folder.name == expected_series_folder:
            new_series_folder = series_folder
        else:
            new_series_folder = self.work_dir / expected_series_folder
        return series_folder, new_series_folder, new_series_folder / format_season_folder(season) / new_name

    def _apply_lookup(self, title: str, year: int | None, metadata) -> tuple:
        """Report a metadata lookup and return the (title, year) to name the media with."""
        if not metadata:
            self.logger.warning(_("✗ Not found: %s") % title)
            return title, year
        title = clean_filename(metadata.title)
        year = metadata.year or year
        self.logger.info(
            _("✓ Found: %(title)s (%(year)s) [ID: %(id)s]")
            % {
                "title": title,
                "year": year,
                "id": metadata.tmdb_id,
            }
        )
        return title, year

    def _plan_video_rename(self, file_path: Path):
        """Planeja renomeação de um arquivo de vídeo"""
        media_info = detect_media_type(file_path)

        # TRAVA ANTI-MISCLASSIFICAÇÃO: se a pasta tem [tmdbid-N] fixado, é um
        # filme já identificado — força o caminho de filme mesmo que o detector
        # ache "série" por causa de número no nome (ex.: "Grease 2" virava
        # S02E02 e ia parar dentro de uma série). O id fixado é a fonte da
        # verdade. (Não vale para pastas com subpastas Season, que são séries
        # de verdade — essas têm o arquivo dentro de uma pasta Season/Temporada.)
        in_season_folder = file_path.parent.name.lower().startswith(("season", "temporada"))
        if self._extract_pinned_tmdbid(file_path) is not None and not in_season_folder:
            self._plan_movie_rename(file_path, media_info)
            return

        if media_info.is_movie():
            self._plan_movie_rename(file_path, media_info)
        elif media_info.is_tvshow():
            self._plan_tvshow_rename(file_path, media_info)

    @staticmethod
    def _extract_pinned_tmdbid(file_path: Path) -> int | None:
        """Extrai um tmdbid fixado na pasta-pai (ex.: 'Filme (2020) [tmdbid-603]').

        Verifica também a pasta avó, caso o arquivo esteja um nível abaixo.
        Retorna o id como int, ou None se não houver.
        """
        import re as _re

        for parent in (file_path.parent, file_path.parent.parent):
            m = _re.search(r"\[tmdbid-(\d+)\]", parent.name)
            if m:
                return int(m.group(1))
        return None

    def _plan_movie_rename(self, file_path: Path, media_info):
        """Plan movie file rename"""
        original_title, year = self._local_title(file_path, media_info)
        title = original_title

        if not title:
            self._planned_titles.append((file_path, None, False, None, ()))
            return

        # Fetch metadata if configured
        metadata = None
        if self.metadata_fetcher and self.config.fetch_metadata:
            # IDEMPOTÊNCIA / CORREÇÃO MANUAL: se a pasta já tem [tmdbid-N],
            # confia nesse id (busca direta) em vez de re-pesquisar por título.
            # Evita "consertar" uma pasta certa pro id errado e respeita ids
            # corrigidos na mão; também é mais rápido.
            pinned_id = self._extract_pinned_tmdbid(file_path)
            if pinned_id is not None:
                self.logger.info(_("📌 Folder ID: tmdbid-%s (search skipped)") % pinned_id)
                metadata = self.metadata_fetcher.get_movie_by_id(pinned_id)
                if not metadata:
                    self.logger.warning(_("✗ tmdbid-%s not found; searching by title") % pinned_id)
            if metadata is None:
                self.logger.info(_("🔍 Searching: %s") % title)
                metadata = self.metadata_fetcher.search_movie(title, year, interactive=self.config.interactive)
            title, year = self._apply_lookup(title, year, metadata)

        # Share the full movie name, including provider ID, with the folder.
        base_name = _media_folder_name(title, year, metadata)
        new_name = self._movie_file_name(file_path, base_name)
        self._planned_titles.append(
            (
                file_path,
                base_name,
                False,
                year,
                (original_title, title, metadata.original_title if metadata else None),
            )
        )

        if not self.config.organize_folders or file_path.parent.name == base_name:
            new_path = file_path.parent / new_name
        else:
            new_path = self.work_dir / base_name / new_name

        if new_path != file_path:
            # Detect operation type precisely
            op_type = _operation_type(file_path, new_path)

            if not self._claim_video_destination(file_path, new_path):
                return

            self.operations.append(
                RenameOperation(
                    source=file_path,
                    destination=new_path,
                    operation_type=op_type,
                    reason=_("Standardize movie name: %(source)s → %(target)s")
                    % {
                        "source": file_path.name,
                        "target": new_name,
                    },
                )
            )

    def _plan_tvshow_rename(self, file_path: Path, media_info):
        """Planeja renomeação de um episódio de série"""
        original_title = self._local_title(file_path, media_info)[0]
        title = original_title
        if media_info.season is None or media_info.episode_start is None or not title:
            self._planned_titles.append((file_path, None, True, None, ()))
            return

        # Busca metadados se configurado
        year = None
        metadata = None
        if self.metadata_fetcher and self.config.fetch_metadata:
            # IDEMPOTÊNCIA: se a pasta da série já tem [tmdbid-N] (inclusive
            # depois de uma correção manual do usuário), confia nesse id em vez
            # de re-pesquisar pelo título — senão a correção era desfeita na
            # execução seguinte.
            pinned_id = self._extract_pinned_tmdbid(file_path)
            if pinned_id is not None:
                self.logger.info(_("📌 Folder ID: tmdbid-%s (search skipped)") % pinned_id)
                metadata = self.metadata_fetcher.get_tvshow_by_id(pinned_id)
                if not metadata:
                    self.logger.warning(_("✗ tmdbid-%s not found; searching by title") % pinned_id)

            if metadata is None:
                # O ano ajuda a desempatar séries homônimas; vem do nome do
                # arquivo ou da pasta da série.
                search_year = (
                    extract_year(file_path.stem)
                    or extract_year(file_path.parent.name)
                    or extract_year(file_path.parent.parent.name)
                )
                self.logger.info(_("🔍 Searching show: %s") % title)
                metadata = self.metadata_fetcher.search_tvshow(
                    title, year=search_year, interactive=self.config.interactive
                )
            title, year = self._apply_lookup(title, year, metadata)

        episode = self._align_episode_with_tmdb(
            file_path,
            metadata,
            media_info.season,
            media_info.episode_start,
            media_info.episode_end or media_info.episode_start,
        )
        series_folder, new_series_folder, new_path = self._episode_destination(
            file_path,
            title,
            year,
            metadata,
            episode,
            (original_title, title, metadata.original_title if metadata else None),
        )

        if new_path != file_path:
            op_type = _operation_type(file_path, new_path)

            # Se mudou a pasta da série, inclui isso na razão
            if new_series_folder != series_folder:
                reason = _("Organize with metadata: %(source)s → %(target)s") % {
                    "source": series_folder.name,
                    "target": new_series_folder.name,
                }
            else:
                reason = _("Standardize episode name: %(source)s → %(target)s") % {
                    "source": file_path.name,
                    "target": new_path.name,
                }

            if not self._claim_video_destination(file_path, new_path):
                return

            self.operations.append(
                RenameOperation(source=file_path, destination=new_path, operation_type=op_type, reason=reason)
            )

    def _plan_subtitle_companion(self, subtitle_files: list[Path], video_files: list[Path]) -> list[Path]:
        """
        Processa legendas que acompanham vídeos.
        Quando um vídeo é movido/renomeado, a legenda correspondente também é.
        Legendas de idiomas estrangeiros são marcadas para DELETE se configurado.

        Returns:
            Lista de legendas que foram processadas
        """
        processed_subtitles = []

        # Cria mapa de vídeos por base name (normalizado para matching)
        video_operations = {}
        video_file_set = set(video_files)  # lookup O(1) — era O(n) por operação
        for op in self.operations:
            if op.source in video_file_set:
                # Normaliza o nome do vídeo para fazer matching
                video_stem = op.source.stem
                video_normalized = normalize_spaces(video_stem)
                video_operations[video_normalized] = op
                # Também guarda pela chave exata para matching direto
                video_operations[video_stem] = op

        # Armazena para uso em _plan_subtitle_variants
        self.video_operations_map = video_operations

        # Legendas avulsas com nome de release (ex.: "Show.S03E01...ViSUM.por.srt")
        # só são associadas pelo SxxExx DEPOIS das companheiras reconhecidas
        # pelo nome — assim nunca tomam o nome canônico de uma legenda que já
        # pertencia ao vídeo.
        episode_index = None
        episode_candidates = []
        # Legenda que já leva o nome de um vídeo não é "avulsa".
        video_stems = {normalize_spaces(video.stem) for video in video_files}

        # Processa cada legenda. A subtitle already written with the canonical
        # flags claims its name before an alias (.cc, .hi) that maps to it.
        subtitle_files = sorted(
            subtitle_files,
            key=lambda p: bool(parse_subtitle_name(p.stem)["flags"] & _ALIAS_FLAGS),
        )
        for subtitle_path in subtitle_files:
            # Verifica se é arquivo Mirabel (já identificado em _plan_mirabel_fixes)
            mirabel_data = getattr(self, "mirabel_info", {}).get(subtitle_path)

            if mirabel_data:
                # Usa informações do Mirabel
                subtitle_base = mirabel_data["base_name"]
                lang_code_base = mirabel_data["target_lang"]
                is_variant = False
                is_forced = mirabel_data["forced"]
                is_hearing_impaired = mirabel_data["hearing_impaired"]
                is_default = False
            else:
                # Parser único (helpers.parse_subtitle_name): conhece os flags
                # do Jellyfin (default/forced/foreign/sdh/cc/hi) e nunca os
                # confunde com código de idioma.
                info = parse_subtitle_name(subtitle_path.stem)
                subtitle_base = info["base_name"]
                lang_code_base = info["language"]
                is_variant = info["variant"] is not None
                is_forced = info["forced"]
                is_hearing_impaired = info["hearing_impaired"]
                is_default = info["default"]

                # Forced subtitles do not enter variant processing, so attach a
                # confidently detected kept language here.
                if lang_code_base is None and is_forced and self.config.rename_no_lang:
                    detected_language = detect_subtitle_language(
                        subtitle_path,
                        min_portuguese_words=self.config.min_pt_words,
                    )
                    if detected_language in self.config.kept_languages:
                        lang_code_base = detected_language

            # Procura vídeo correspondente (primeiro tenta match exato, depois normalizado)
            matching_video_op = video_operations.get(subtitle_base)

            if not matching_video_op:
                # Tenta matching normalizado (mais flexível)
                subtitle_normalized = normalize_spaces(subtitle_base)
                matching_video_op = video_operations.get(subtitle_normalized)

            if not matching_video_op and not mirabel_data and not is_variant:
                if normalize_spaces(subtitle_base) in video_stems:
                    continue
                if episode_index is None:
                    episode_index = self._build_episode_video_index(video_files, video_file_set)
                video = self._match_subtitle_by_episode(subtitle_path, subtitle_base, episode_index)
                if video is not None:
                    episode_candidates.append((subtitle_path, info, video))
                continue

            if matching_video_op:
                # Encontrou vídeo correspondente que será movido/renomeado

                # VERIFICA SE É IDIOMA ESTRANGEIRO (NÃO está na lista de mantidos)
                # .forced nunca é removida (regra do projeto).
                is_foreign = False
                if lang_code_base and self.config.remove_foreign_subs and not is_forced:
                    is_foreign = lang_code_base not in self.config.kept_languages

                if is_foreign:
                    # Legenda estrangeira - marcar como processada e DELETE
                    processed_subtitles.append(subtitle_path)
                    self.operations.append(
                        RenameOperation(
                            source=subtitle_path,
                            destination=subtitle_path,  # Será deletado
                            operation_type="delete",
                            reason=_("Delete foreign-language subtitle (%s)") % lang_code_base,
                        )
                    )
                elif is_variant:
                    # Variante de idioma mantido (.por2, .eng3)
                    # NÃO processa aqui - deixa para _plan_subtitle_variants
                    # que vai escolher a melhor legenda se não existir .por.srt
                    pass  # Será tratada depois
                else:
                    # Legenda de idioma mantido (não é variante) - mover/renomear junto com vídeo

                    # Se não tem código de idioma, verifica se vai receber um
                    if not lang_code_base:
                        detected_language = detect_subtitle_language(
                            subtitle_path,
                            min_portuguese_words=self.config.min_pt_words,
                        )
                        if self.config.rename_no_lang and detected_language in self.config.kept_languages:
                            # Defer confidently detected subtitles so variant
                            # quality comparison can include .lang2/.lang3.
                            continue

                    processed_subtitles.append(subtitle_path)

                    # Monta novo nome da legenda baseado no novo nome do vídeo,
                    # preservando os flags do Jellyfin (sdh/forced).
                    new_video_stem = matching_video_op.destination.stem
                    new_subtitle_name = build_subtitle_name(
                        new_video_stem,
                        lang_code_base,
                        subtitle_path.suffix,
                        forced=is_forced,
                        hearing_impaired=is_hearing_impaired,
                        default=is_default,
                    )

                    # Destino é na mesma pasta do novo vídeo
                    new_subtitle_path = matching_video_op.destination.parent / new_subtitle_name

                    # VERIFICA CONFLITO: .hi, .cc and .sdh map to one name; the
                    # later one keeps its own flag tokens, or else takes the next
                    # free variant number (.eng2), after the video's new name.
                    if new_subtitle_path in self.planned_destinations:
                        aliases = parse_subtitle_name(subtitle_path.stem)["flags"] & _ALIAS_FLAGS
                        tokens = [language_code_for_filename(lang_code_base)]
                        if lang_code_base:
                            tokens += [f"{tokens[0]}{number}" for number in range(2, 10)]
                        for token in tokens:
                            fallback_path = matching_video_op.destination.parent / build_subtitle_name(
                                new_video_stem,
                                token,
                                subtitle_path.suffix,
                                forced=is_forced,
                                hearing_impaired=is_hearing_impaired,
                                default=is_default,
                                aliases=aliases,
                            )
                            if fallback_path not in self.planned_destinations:
                                break
                        else:
                            self.logger.warning(
                                _("Destination conflict: %(source)s → %(target)s (already taken; skipped)")
                                % {
                                    "source": subtitle_path.name,
                                    "target": new_subtitle_name,
                                }
                            )
                            continue
                        self.logger.warning(
                            _("Destination conflict: %(source)s → %(target)s (already taken; using %(fallback)s)")
                            % {
                                "source": subtitle_path.name,
                                "target": new_subtitle_name,
                                "fallback": fallback_path.name,
                            }
                        )
                        if fallback_path == subtitle_path:
                            continue
                        new_subtitle_path = fallback_path
                        new_subtitle_name = fallback_path.name

                    if new_subtitle_path != subtitle_path:
                        op_type = _operation_type(subtitle_path, new_subtitle_path)

                        self.operations.append(
                            RenameOperation(
                                source=subtitle_path,
                                destination=new_subtitle_path,
                                operation_type=op_type,
                                reason=_("Follow the video: %(source)s → %(target)s")
                                % {
                                    "source": subtitle_path.name,
                                    "target": new_subtitle_name,
                                },
                            )
                        )

                        # Marca o destino como usado
                        self.planned_destinations.add(new_subtitle_path)

        # A melhor legenda avulsa de cada episódio fica com o nome base.
        episode_candidates.sort(key=lambda c: -self._subtitle_quality(c[0]))
        for subtitle_path, info, video in episode_candidates:
            if self._plan_subtitle_by_episode(subtitle_path, info, video):
                processed_subtitles.append(subtitle_path)

        return processed_subtitles

    @staticmethod
    def _subtitle_quality(path: Path) -> float:
        try:
            file_size = path.stat().st_size
        except OSError:
            file_size = 0
        return calculate_subtitle_quality(path, file_size=file_size)

    def _build_episode_video_index(self, video_files: list[Path], video_file_set: set) -> dict:
        """Indexa os episódios por (pasta de origem, SxxExx) → (vídeo, caminho final).

        Inclui vídeos que NÃO serão alterados (já estão no padrão), que é
        justamente o caso das legendas baixadas à mão depois da organização.
        O caminho final é o destino planejado do vídeo, ou ele mesmo.

        Valores ``None`` marcam chaves ambíguas (duas versões do mesmo episódio).
        Pastas com episódios de mais de uma série ficam fora do índice: sem
        comparar títulos não dá para saber a qual série a legenda pertence.
        """
        destinations = {op.source: op.destination for op in self.operations if op.source in video_file_set}

        index: dict = {}
        series_by_folder: dict[Path, set] = {}
        for video in video_files:
            # Mesma trava de _plan_video_rename: [tmdbid-N] fora de pasta de
            # temporada é planejado como filme — filme não recebe legenda por SxxExx.
            in_season_folder = video.parent.name.lower().startswith(("season", "temporada"))
            if self._extract_pinned_tmdbid(video) is not None and not in_season_folder:
                continue

            target = destinations.get(video, video)
            media_info = detect_media_type(target)
            se_info = extract_season_episode(target.stem)
            if not media_info.is_tvshow() or se_info is None:
                continue

            key = (video.parent, se_info)
            index[key] = None if key in index else (video, target)
            series_by_folder.setdefault(video.parent, set()).add(normalize_spaces(media_info.title or "").lower())

        mixed_folders = {folder for folder, titles in series_by_folder.items() if len(titles) > 1}
        for folder in mixed_folders:
            self.logger.debug(
                f"{folder} tem episódios de mais de uma série: legendas avulsas não são associadas por SxxExx"
            )
        return {key: entry for key, entry in index.items() if key[0] not in mixed_folders}

    def _match_subtitle_by_episode(self, subtitle_path: Path, subtitle_base: str, episode_index: dict) -> tuple | None:
        """Encontra o vídeo de uma legenda avulsa pelo SxxExx, na mesma pasta.

        Multi-episódio só casa com o mesmo intervalo (S01E01-E02 ≠ S01E01).
        """
        se_info = extract_season_episode(subtitle_base)
        if se_info is None:
            return None

        key = (subtitle_path.parent, se_info)
        if key not in episode_index:
            return None

        entry = episode_index[key]
        if entry is None:
            self.logger.warning(
                _("Subtitle %s: more than one video of this episode in the folder; not matched") % subtitle_path.name
            )
        return entry

    def _plan_subtitle_by_episode(self, subtitle_path: Path, info: dict, video: tuple) -> bool:
        """Renomeia uma legenda avulsa para o nome do vídeo do mesmo episódio.

        Se o nome base já existir (ou já estiver reservado), a legenda vira a
        próxima variante livre (.por2, .por3…): nada é sobrescrito, a regra
        "a .por base nunca é substituída por variante" se mantém e a próxima
        execução aplica a política de variantes normalmente.

        Returns:
            True se a legenda foi tratada aqui (operação planejada ou mantida
            de propósito); False para seguir o fluxo normal de variantes.
        """
        lang_code = info["language"]
        is_forced = info["forced"]

        # .forced nunca é removida (regra do projeto).
        if (
            lang_code
            and self.config.remove_foreign_subs
            and not is_forced
            and lang_code not in self.config.kept_languages
        ):
            self.operations.append(
                RenameOperation(
                    source=subtitle_path,
                    destination=subtitle_path,
                    operation_type="delete",
                    reason=_("Delete foreign-language subtitle (%s)") % lang_code,
                )
            )
            return True

        if lang_code is None and self.config.rename_no_lang:
            detected_language = detect_subtitle_language(
                subtitle_path,
                min_portuguese_words=self.config.min_pt_words,
            )
            if detected_language in self.config.kept_languages:
                lang_code = detected_language
        if lang_code is None:
            return False  # sem idioma não dá para criar variante; fluxo normal

        source_video, target_video = video
        target_dir = target_video.parent
        taken = self._taken_subtitle_slots((source_video, target_video), lang_code, subtitle_path, info)

        new_path = None
        for number in range(1, 10):  # .por … .por9 (o parser aceita 1 dígito)
            if number in taken:
                continue
            token = language_code_for_filename(lang_code) + (str(number) if number > 1 else "")
            candidate = target_dir / build_subtitle_name(
                target_video.stem,
                token,
                subtitle_path.suffix,
                forced=is_forced,
                hearing_impaired=info["hearing_impaired"],
                default=info["default"],
            )
            if candidate == subtitle_path:
                return True  # já está com o nome certo
            if candidate.exists() or candidate in self.planned_destinations:
                continue
            new_path = candidate
            break

        if new_path is None:
            self.logger.warning(
                _("Subtitle %(subtitle)s: no free variant name for %(video)s; keeping it")
                % {
                    "subtitle": subtitle_path.name,
                    "video": target_video.stem,
                }
            )
            return True

        op_type = _operation_type(subtitle_path, new_path)
        self.operations.append(
            RenameOperation(
                source=subtitle_path,
                destination=new_path,
                operation_type=op_type,
                reason=_("Match subtitle to its episode: %(source)s → %(target)s")
                % {
                    "source": subtitle_path.name,
                    "target": new_path.name,
                },
            )
        )
        self.planned_destinations.add(new_path)
        return True

    def _taken_subtitle_slots(self, videos, lang_code: str, subtitle_path: Path, info: dict) -> set:
        """Números de variante já ocupados por legendas do próprio vídeo.

        1 = nome base (.por), 2 = .por2… Se o vídeo já tem QUALQUER legenda
        nesse idioma, a avulsa só pode ocupar um número acima do maior: senão
        ela tomaria o .por que a fase de variantes daria à .por2 existente.

        ``videos`` traz o vídeo na origem e no destino: se ele vai mudar de
        nome, as legendas antigas ainda estão com o nome de origem.
        """
        suffix = subtitle_path.suffix
        numbers = set()
        for video in dict.fromkeys(videos):
            try:
                siblings = list(video.parent.iterdir())
            except OSError:
                continue
            for path in siblings:
                if path == subtitle_path or path.suffix.lower() != suffix.lower():
                    continue
                if not is_subtitle_file(path):
                    continue
                sibling = parse_subtitle_name(path.stem)
                if (
                    normalize_spaces(sibling["base_name"]) == normalize_spaces(video.stem)
                    and sibling["language"] == lang_code
                    and sibling["forced"] == info["forced"]
                    and sibling["hearing_impaired"] == info["hearing_impaired"]
                ):
                    numbers.add(sibling["variant"] or 1)
        if numbers:
            numbers.update(range(1, max(numbers) + 1))
        return numbers

    def _plan_subtitle_variants(self, subtitle_files: list[Path], directory: Path):
        """
        Processa legendas de forma inteligente em 2 fases.

        Fase 1: Renomeia variações (lang2, lang3) para lang.srt quando lang.srt não existe
        Fase 2: Remove outras variações duplicadas (se configurado)
        """
        # Organiza legendas por diretório e base name
        from collections import defaultdict

        # Agrupa: {(dir, base_name, lang_code, suffix, sdh, default): [(num, path), ...]}
        grouped = defaultdict(list)

        for file_path in subtitle_files:
            info = parse_subtitle_name(file_path.stem)

            # Pula .forced (nunca mexe)
            if info["forced"]:
                self._plan_subtitle_other_operations(file_path)
                continue

            # Variações .lang2 / .lang3 — de QUALQUER idioma e QUALQUER
            # extensão de legenda (antes só .srt era tratado, então variantes
            # .ass/.vtt eram detectadas pelo scanner e nunca processadas).
            flags = (info["hearing_impaired"], info["default"])
            if info["variant"] is not None and info["language"]:
                key = (file_path.parent, info["base_name"], info["language"], file_path.suffix, *flags)
                grouped[key].append((info["variant"], file_path))
                continue

            detected_language = None
            if info["language"] is None and self.config.rename_no_lang:
                detected_language = detect_subtitle_language(
                    file_path,
                    min_portuguese_words=self.config.min_pt_words,
                )
            if detected_language in self.config.kept_languages:
                key = (
                    file_path.parent,
                    info["base_name"],
                    detected_language,
                    file_path.suffix,
                    *flags,
                )
                # Usa 0 como número para ter prioridade sobre variantes
                grouped[key].append((0, file_path))
                continue

            # Não é variação, processa normalmente
            self._plan_subtitle_other_operations(file_path)

        # Processa cada grupo de variações
        for (parent_dir, base_name, lang_code, suffix, hearing_impaired, default), variants in grouped.items():
            flags = (hearing_impaired, default)
            # Calcula qualidade de cada variação
            scored_variants = []
            for num, path in variants:
                try:
                    file_size = path.stat().st_size
                except OSError:
                    file_size = 0
                quality = calculate_subtitle_quality(path, file_size=file_size)
                scored_variants.append((quality, num, path, file_size))

                # Log de debug (apenas em modo verbose)
                self.logger.debug(f"Legenda {path.name}: qualidade={quality:.1f}, tamanho={file_size} bytes")

            # Ordena por qualidade (MELHOR primeiro, depois menor número como desempate)
            scored_variants.sort(key=lambda x: (-x[0], x[1]))

            # Verifica se existe .lang.<ext> (sem número)
            target_name = build_subtitle_name(
                base_name, lang_code, suffix, hearing_impaired=hearing_impaired, default=default
            )
            target_path = parent_dir / target_name

            # Verifica se há operação de vídeo correspondente (para usar a pasta de destino)
            video_op = self.video_operations_map.get(base_name) or self.video_operations_map.get(
                normalize_spaces(base_name)
            )

            if video_op:
                # Usa a pasta de destino do vídeo
                new_video_stem = video_op.destination.stem
                final_target_name = build_subtitle_name(
                    new_video_stem, lang_code, suffix, hearing_impaired=hearing_impaired, default=default
                )
                final_target_path = video_op.destination.parent / final_target_name
            else:
                # Mantém na pasta original
                final_target_path = target_path

            # With rename_por2 off only a subtitle whose language was detected
            # (number 0) may take the base name; numbered variants keep theirs.
            promotable = [v for v in scored_variants if self.config.rename_por2 or v[1] == 0]

            if not target_path.exists() and promotable:
                # NÃO existe .lang.srt → renomeia a MELHOR variação
                best_quality, best_num, best_path, best_size = promotable[0]
                others = [v for v in scored_variants if v[2] != best_path]

                # Verifica se a melhor tem qualidade > 0 (não é vazia/inválida)
                if best_quality > 0:
                    # Verifica conflito de destino
                    if final_target_path in self.planned_destinations:
                        self.logger.warning(
                            _("Destination conflict: %(source)s → %(target)s (already taken; skipped)")
                            % {
                                "source": best_path.name,
                                "target": final_target_path.name,
                            }
                        )
                    else:
                        op_type = _operation_type(best_path, final_target_path)

                        self.operations.append(
                            RenameOperation(
                                source=best_path,
                                destination=final_target_path,
                                operation_type=op_type,
                                reason=_(
                                    "Rename the best variant %(source)s to %(target)s (%(size)d bytes, "
                                    "quality %(quality).0f)"
                                )
                                % {
                                    "source": best_path.name,
                                    "target": final_target_path.name,
                                    "size": best_size,
                                    "quality": best_quality,
                                },
                            )
                        )
                        self.planned_destinations.add(final_target_path)

                    # Marca as outras para remoção (se configurado)
                    if self.config.remove_language_variants and others:
                        for _quality, _num, path, size in others:
                            self.operations.append(
                                RenameOperation(
                                    source=path,
                                    destination=path,
                                    operation_type="delete",
                                    reason=_("Delete lower-quality variant %(name)s (%(size)d bytes)")
                                    % {
                                        "name": path.name,
                                        "size": size,
                                    },
                                )
                            )
                    else:
                        self._plan_variant_followers(others, lang_code, flags, video_op)
                else:
                    # Todas as variações têm qualidade 0 (vazias/inválidas)
                    self.logger.warning(
                        _("Every %(name)s variant is empty or invalid; none renamed") % {"name": target_name}
                    )
                    self._plan_variant_followers(scored_variants, lang_code, flags, video_op)
            elif target_path.exists() and self.config.remove_language_variants:
                # JÁ existe .lang.<ext> → remove TODAS as variações
                for _quality, _num, path, _size in scored_variants:
                    self.operations.append(
                        RenameOperation(
                            source=path,
                            destination=path,
                            operation_type="delete",
                            reason=_("Delete variant %(name)s (%(base)s exists)")
                            % {
                                "name": path.name,
                                "base": target_name,
                            },
                        )
                    )
            else:
                # NÃO remover é o padrão — mas as variantes precisam
                # acompanhar o vídeo, senão ficam órfãs na pasta antiga.
                self._plan_variant_followers(scored_variants, lang_code, flags, video_op)

    def _plan_extras_following_video(self, old_folder: Path, new_folder: Path, planned_sources: set):
        """Move os extras de uma pasta de mídia para o novo destino do vídeo.

        Fonte única usada tanto pelo planejamento normal quanto pela correção
        manual da GUI — para não existir uma segunda cópia que esquece o caso.
        Preserva a subpasta ("behind the scenes/Making of.mp4").

        Só age quando ``old_folder`` é a pasta DEDICADA de um filme. Numa pasta
        contêiner (vários filmes soltos), varrer recursivamente arrastaria os
        extras de um filme para dentro de outro.
        """
        try:
            candidates = sorted(old_folder.rglob("*"))
        except OSError as e:
            self.logger.debug(f"Não foi possível listar extras em {old_folder}: {e}")
            return

        # Pasta dedicada = contém no máximo UM vídeo principal (fora extras).
        # Dot-files (AppleDouble ._Movie.mkv) are not videos.
        main_videos = [
            p
            for p in candidates
            if is_video_file(p)
            and not p.name.startswith(".")
            and not is_extras_path(p, old_folder)
            and not in_hidden_folder(p, old_folder)
        ]
        if len(main_videos) > 1:
            self.logger.debug(
                f"{old_folder} tem {len(main_videos)} vídeos: tratada como contêiner, extras não são movidos"
            )
            return

        for extra_path in candidates:
            try:
                if not extra_path.is_file():
                    continue
            except OSError:
                continue

            if extra_path.name.startswith(".") or in_hidden_folder(extra_path, old_folder):
                continue
            if not is_extras_path(extra_path, old_folder):
                continue
            if extra_path in planned_sources:
                continue

            new_path = new_folder / extra_path.relative_to(old_folder)

            if new_path == extra_path:
                continue
            if new_path.exists():
                self.logger.warning(_("Extra already at the destination, skipped: %s") % extra_path.name)
                continue

            self.operations.append(
                RenameOperation(
                    source=extra_path,
                    destination=new_path,
                    operation_type="move",
                    reason=_("Move extra with the video: %s") % extra_path.name,
                )
            )
            planned_sources.add(extra_path)

    def _plan_variant_followers(self, scored_variants, lang_code: str, flags, video_op):
        """Faz variantes que NÃO serão promovidas nem removidas seguirem o vídeo.

        Sem isso, com ``remove_language_variants=False`` (o padrão) uma
        ``.por2.srt`` simplesmente não recebia operação nenhuma: o vídeo mudava
        de pasta e ela ficava órfã na pasta antiga — que por consequência nem
        era removida por estar "não vazia".

        ``flags`` is the group's (hearing_impaired, default). Number 0 marks a
        subtitle whose language was only detected: it keeps its untagged name.
        """
        if not video_op:
            return  # vídeo não muda de lugar: variante pode ficar onde está

        new_video_stem = video_op.destination.stem
        target_dir = video_op.destination.parent
        hearing_impaired, default = flags

        for _quality, num, path, _size in scored_variants:
            token = f"{language_code_for_filename(lang_code)}{num}" if num else None
            new_name = build_subtitle_name(
                new_video_stem, token, path.suffix, hearing_impaired=hearing_impaired, default=default
            )
            new_path = target_dir / new_name

            if new_path == path or new_path in self.planned_destinations:
                continue

            op_type = _operation_type(path, new_path)

            self.operations.append(
                RenameOperation(
                    source=path,
                    destination=new_path,
                    operation_type=op_type,
                    reason=_("Follow the video, variant kept: %(source)s → %(target)s")
                    % {
                        "source": path.name,
                        "target": new_name,
                    },
                )
            )
            self.planned_destinations.add(new_path)

    def _plan_subtitle_other_operations(self, file_path: Path):
        """Outras operações de legendas (idiomas estrangeiros, sem idioma, etc.)"""
        info = parse_subtitle_name(file_path.stem)
        lang_code = info["language"]

        # Remove legendas estrangeiras (que NÃO estão na lista de idiomas mantidos).
        # .forced nunca é removida.
        if self.config.remove_foreign_subs and not info["forced"]:
            known_languages = set(self.config.all_languages.keys())
            if lang_code and lang_code in known_languages and lang_code not in self.config.kept_languages:
                self.operations.append(
                    RenameOperation(
                        source=file_path,
                        destination=file_path,  # Será deletado
                        operation_type="delete",
                        reason=_("Delete foreign-language subtitle (%s)") % lang_code,
                    )
                )
                return

        # 3. Adiciona código de idioma a legendas sem código
        if self.config.rename_no_lang and lang_code is None:
            detected_language = detect_subtitle_language(
                file_path,
                min_portuguese_words=self.config.min_pt_words,
            )
            if detected_language in self.config.kept_languages:
                new_name = build_subtitle_name(
                    info["base_name"],
                    detected_language,
                    file_path.suffix,
                    forced=info["forced"],
                    hearing_impaired=info["hearing_impaired"],
                    default=info["default"],
                )
                new_path = file_path.parent / new_name
                if new_path != file_path:
                    self.operations.append(
                        RenameOperation(
                            source=file_path,
                            destination=new_path,
                            operation_type="rename",
                            reason=_("Add the detected language code (.%s)") % detected_language,
                        )
                    )

    def _plan_extra_files(self, directory: Path, video_files: list[Path], scan_result=None):
        """
        Planeja movimentação e renomeação de arquivos extras (NFO, imagens, etc) que acompanham vídeos.

        Quando um vídeo é movido para uma nova pasta, todos os arquivos extras da pasta
        original devem ser movidos junto. Arquivos NFO são também renomeados para
        corresponder ao nome do vídeo se a opção rename_nfo estiver habilitada.

        Args:
            directory: Diretório base
            video_files: Lista de arquivos de vídeo processados
            scan_result: Resultado do scan (opcional) para filtrar arquivos permitidos
        """
        from ..utils.helpers import is_video_file, is_subtitle_file

        # Se temos um scan_result (filtrado), cria um set de arquivos permitidos
        allowed_files = None
        if scan_result:
            allowed_files = set()
            allowed_files.update(scan_result.video_files)
            allowed_files.update(scan_result.subtitle_files)
            allowed_files.update(scan_result.image_files)
            allowed_files.update(scan_result.nfo_files)
            allowed_files.update(scan_result.other_files)
            allowed_files.update(scan_result.non_media_files)
            # Inclui também as listas categorizadas para garantir
            allowed_files.update(scan_result.variant_subtitles)
            allowed_files.update(scan_result.no_lang_subtitles)
            allowed_files.update(scan_result.foreign_subtitles)
            allowed_files.update(scan_result.kept_subtitles)
            allowed_files.update(scan_result.unwanted_images)

        video_moves: dict[Path, list[tuple]] = {}  # old_folder -> [(old_stem, new_folder)]
        renamed_in_place: dict[Path, dict[str, str]] = {}  # folder -> {old_stem: new_stem}
        video_rename_map = {}  # old_stem -> new_stem para renomear NFO
        video_file_set = set(video_files)  # lookup O(1)

        for op in self.operations:
            if op.source in video_file_set:
                old_folder = op.source.parent
                new_folder = op.destination.parent
                old_stem = op.source.stem
                new_stem = op.destination.stem

                # Mapeia pastas
                if old_folder != new_folder:
                    video_moves.setdefault(old_folder, []).append((old_stem, new_folder))
                elif old_stem != new_stem:
                    renamed_in_place.setdefault(old_folder, {})[old_stem] = new_stem

                # Mapeia renomeação de stem (para NFO)
                if old_stem != new_stem:
                    video_rename_map[old_stem] = (new_stem, new_folder)
                elif old_folder != new_folder:
                    # Mesmo stem mas pasta diferente
                    video_rename_map[old_stem] = (old_stem, new_folder)

        planned_sources = {op.source for op in self.operations}

        # tvshow.nfo belongs to the show folder: it follows the show, never
        # into a Season folder.
        def show_folder(folder: Path) -> Path:
            return folder.parent if folder.name.lower().startswith("season") else folder

        for old_folder, moves in video_moves.items():
            tvshow_nfo = show_folder(old_folder) / "tvshow.nfo"
            new_show_folders = {show_folder(folder) for _stem, folder in moves}
            if len(new_show_folders) != 1 or tvshow_nfo in planned_sources or not tvshow_nfo.is_file():
                continue
            new_tvshow_path = new_show_folders.pop() / "tvshow.nfo"
            if new_tvshow_path.resolve() == tvshow_nfo.resolve():
                continue
            if new_tvshow_path.exists():
                self.logger.warning(_("tvshow.nfo already at the destination, skipped"))
                continue
            self.operations.append(
                RenameOperation(
                    source=tvshow_nfo,
                    destination=new_tvshow_path,
                    operation_type="move",
                    reason=_("Move tvshow.nfo to the new show folder"),
                )
            )
            planned_sources.add(tvshow_nfo)

        # Files beside a moved or renamed video follow it.
        for old_folder in dict.fromkeys([*video_moves, *renamed_in_place]):
            entries = list(old_folder.iterdir())
            new_folder_of = dict(video_moves.get(old_folder, ()))
            new_stem_of = renamed_in_place.get(old_folder, {})
            destinations = set(new_folder_of.values())
            # Dot-files (AppleDouble ._Movie.mkv) are not videos.
            main_stems = [
                p.stem
                for p in entries
                if is_video_file(p) and not p.name.startswith(".") and not is_extras_path(p, old_folder)
            ]
            # A folder shared by videos that do not all leave for one folder
            # (loose movies in a container, a show folder above its new Season
            # folder) gives each video only the files named after it.
            shared = (
                len(destinations) > 1
                or any(old_folder.resolve() in folder.resolve().parents for folder in destinations)
                or any(stem not in new_folder_of for stem in main_stems)
            )
            for file_path in entries:
                if not file_path.is_file():
                    continue

                # Verifica se o arquivo é permitido (se houver filtro)
                if allowed_files is not None and file_path not in allowed_files:
                    continue

                # Ignora arquivos ocultos
                if file_path.name.startswith("."):
                    continue

                # Extras pertencem à pasta da mídia e não são realocados aqui
                if is_extras_path(file_path, old_folder):
                    continue

                # Ignora vídeos e legendas (já foram processados)
                if is_video_file(file_path) or is_subtitle_file(file_path):
                    continue

                # Verifica se o arquivo já tem uma operação planejada
                if file_path in planned_sources:
                    continue

                # Verifica se é arquivo NFO e se deve renomear
                is_nfo = file_path.suffix.lower() == ".nfo"

                if is_nfo and self.config.rename_nfo:
                    # Tenta encontrar o vídeo correspondente para renomear o NFO
                    nfo_stem = file_path.stem

                    if nfo_stem in video_rename_map:
                        # NFO corresponde a um vídeo renomeado
                        new_stem, target_folder = video_rename_map[nfo_stem]
                        new_name = f"{new_stem}.nfo"
                        new_path = target_folder / new_name

                        # Verifica conflito
                        if new_path.exists() and new_path != file_path:
                            self.logger.warning(_("NFO already at the destination, skipped: %s") % file_path.name)
                            continue

                        op_type = _operation_type(file_path, new_path)

                        self.operations.append(
                            RenameOperation(
                                source=file_path,
                                destination=new_path,
                                operation_type=op_type,
                                reason=_("Rename NFO to match the video: %(source)s → %(target)s")
                                % {
                                    "source": file_path.name,
                                    "target": new_name,
                                },
                            )
                        )
                        planned_sources.add(file_path)
                        continue

                if shared:
                    # The longest video name a file starts with owns it
                    # ("Alien 3-poster.jpg" is Alien 3's even when only Alien moves).
                    owner = max(
                        (
                            stem
                            for stem in main_stems
                            if file_path.stem.startswith(stem)
                            and not file_path.stem[len(stem) : len(stem) + 1].isalnum()
                        ),
                        key=len,
                        default=None,
                    )
                    if owner in new_stem_of:
                        # Renamed in place, "<video>.jpg" and "<video>-poster.jpg"
                        # keep naming the video as Jellyfin expects.
                        rest = file_path.stem[len(owner) :]
                        if not is_image_file(file_path) or rest[:1] not in ("", "-"):
                            continue
                        new_path = file_path.with_stem(new_stem_of[owner] + rest)
                        if new_path.exists():
                            self.logger.warning(_("File already at the destination, skipped: %s") % file_path.name)
                            continue
                        self.operations.append(
                            RenameOperation(
                                source=file_path,
                                destination=new_path,
                                operation_type="rename",
                                reason=_("Follow the video: %(source)s → %(target)s")
                                % {
                                    "source": file_path.name,
                                    "target": new_path.name,
                                },
                            )
                        )
                        planned_sources.add(file_path)
                        continue
                    if owner not in new_folder_of:
                        continue
                    new_folder = new_folder_of[owner]
                else:
                    new_folder = next(iter(destinations))

                # Move o arquivo extra para a nova pasta (sem renomear)
                new_path = new_folder / file_path.name

                # Verifica se já existe um arquivo com esse nome no destino
                if new_path.exists() and new_path != file_path:
                    self.logger.warning(_("File already at the destination, skipped: %s") % file_path.name)
                    continue

                self.operations.append(
                    RenameOperation(
                        source=file_path,
                        destination=new_path,
                        operation_type="move",
                        reason=_("Move extra file with the video: %s") % file_path.name,
                    )
                )
                planned_sources.add(file_path)

        # Extras acompanham o vídeo, preservando a subpasta.
        #
        # Extras não são mídia principal (não viram filme), mas PERTENCEM à
        # pasta da mídia: "trailer.mp4" e "behind the scenes/Making of.mp4" têm
        # de ir junto quando o filme muda de pasta. Sem isso eles ficavam
        # órfãos na pasta antiga — que sobrevivia como lixo por não estar vazia.
        #
        # IMPORTANTE: só vale quando o vídeo tinha PASTA PRÓPRIA. Para arquivos
        # soltos na raiz da biblioteca, a "pasta de origem" é o próprio
        # diretório de trabalho — varrê-lo recursivamente arrastaria os extras
        # de OUTROS filmes para dentro do primeiro que aparecesse.
        media_folder_map = {}
        for op in self.operations:
            if op.source not in video_file_set:
                continue
            old_folder, new_folder = op.source.parent, op.destination.parent
            if old_folder == new_folder:
                continue
            if old_folder.resolve() == self.work_dir:
                continue  # vídeo solto na raiz: não há pasta de mídia própria
            media_folder_map.setdefault(old_folder, new_folder)

        for old_folder, new_folder in media_folder_map.items():
            self._plan_extras_following_video(old_folder, new_folder, planned_sources)

    def _plan_non_media_removal(self, non_media_files: list[Path]):
        """
        Planeja remoção de arquivos que não sejam .srt ou .mp4.

        Args:
            non_media_files: Lista de arquivos não-mídia a serem removidos
        """
        planned_sources = {op.source for op in self.operations}
        for file_path in non_media_files:
            # Verifica se o arquivo ainda não tem operação planejada
            if file_path in planned_sources:
                continue

            # Adiciona operação de remoção
            self.operations.append(
                RenameOperation(
                    source=file_path,
                    destination=file_path,  # Será deletado
                    operation_type="delete",
                    reason=_("Delete non-media file: %s") % file_path.suffix,
                )
            )
            planned_sources.add(file_path)

    def execute_operations(self, dry_run: bool = True) -> dict[str, int]:
        """
        Executa as operações planejadas.

        Args:
            dry_run: Se True, apenas simula as operações

        Returns:
            Dicionário com estatísticas
        """
        stats = {
            "renamed": 0,
            "moved": 0,
            "deleted": 0,
            "failed": 0,
            "skipped": 0,
            "cleaned": 0,  # Pastas vazias removidas
            "reverted": 0,  # Operações desfeitas por rollback
        }

        # Rastreia pastas de origem para limpeza posterior
        source_folders = set()

        # Rollback log: stores completed operations for reversal on failure
        completed_ops: list[RenameOperation] = []
        created_folders: list[Path] = []

        # Irreversible deletes run after the reversible moves: if one fails,
        # nothing is deleted. The chosen folder's own rename runs last, once
        # every path inside it is settled.
        folder_renames = []
        file_operations = []
        for op in self.operations:
            if op.source.is_dir():
                folder_renames.append(op)
            else:
                file_operations.append(op)
        ordered_operations = sorted(file_operations, key=lambda op: op.operation_type == "delete") + folder_renames

        operation = None
        try:
            for operation in ordered_operations:
                try:
                    # Verifica se vai sobrescrever
                    if operation.will_overwrite:
                        self.logger.warning(
                            _("Skipped (destination exists): %(source)s → %(target)s")
                            % {
                                "source": operation.source.name,
                                "target": operation.destination.name,
                            }
                        )
                        stats["skipped"] += 1
                        continue

                    if dry_run:
                        # Modo dry-run: apenas loga
                        self.logger.debug(
                            f"[DRY-RUN] {operation.operation_type.upper()}: "
                            f"{operation.source} → {operation.destination}"
                        )
                    else:
                        # Executa a operação
                        if operation.operation_type == "delete":
                            operation.source.unlink()
                            self.logger.action(_("Deleted: %s") % operation.source.name)
                            stats["deleted"] += 1

                        elif operation.operation_type in ("move", "move_rename"):
                            # Rastreia pasta de origem para limpeza posterior
                            source_folders.add(operation.source.parent)

                            folder = operation.destination.parent
                            while not folder.exists():
                                created_folders.append(folder)
                                folder = folder.parent
                            operation.destination.parent.mkdir(parents=True, exist_ok=True)
                            _move_file(operation.source, operation.destination)

                            if operation.operation_type == "move_rename":
                                self.logger.action(
                                    _("Moved and renamed: %(source)s → %(target)s")
                                    % {
                                        "source": operation.source,
                                        "target": operation.destination,
                                    }
                                )
                                stats["moved"] += 1
                                stats["renamed"] += 1
                            else:
                                self.logger.action(
                                    _("Moved: %(source)s → %(target)s")
                                    % {
                                        "source": operation.source,
                                        "target": operation.destination,
                                    }
                                )
                                stats["moved"] += 1
                            completed_ops.append(operation)

                        elif operation.operation_type == "rename":
                            _move_file(operation.source, operation.destination)
                            self.logger.action(
                                _("Renamed: %(source)s → %(target)s")
                                % {
                                    "source": operation.source.name,
                                    "target": operation.destination.name,
                                }
                            )
                            stats["renamed"] += 1
                            completed_ops.append(operation)

                except Exception as e:  # noqa: BLE001 - run boundary: a failed operation is counted and the run rolled back
                    self.logger.error(
                        _("Failed to process %(path)s: %(error)s")
                        % {
                            "path": operation.source,
                            "error": e,
                        }
                    )
                    stats["failed"] += 1

                    # Rollback reversible operations on failure. Deletes cannot be
                    # restored, so a failure from the deletes on, the folder rename
                    # included, only aborts the tail.
                    if operation.operation_type != "delete" and operation not in folder_renames and not dry_run:
                        if completed_ops:
                            self.logger.warning(
                                ngettext(
                                    "Failure detected, reverting %d completed operation...",
                                    "Failure detected, reverting %d completed operations...",
                                    len(completed_ops),
                                )
                                % len(completed_ops)
                            )
                        reverted = self._rollback(completed_ops, created_folders)
                        # Estatísticas refletem o estado FINAL: o que foi revertido
                        # não conta como concluído (antes as reversões eram somadas
                        # a 'failed', inflando o número, e renamed/moved eram
                        # zerados mesmo numa reversão parcial).
                        stats["reverted"] = reverted
                        stats["renamed"] = 0
                        stats["moved"] = 0
                    break
        except KeyboardInterrupt:
            # The operation under way counts once its file has left the source.
            if (
                not dry_run
                and operation is not None
                and operation.operation_type != "delete"
                and operation not in completed_ops
                and not os.path.lexists(operation.source)
                and os.path.lexists(operation.destination)
            ):
                completed_ops.append(operation)
            if completed_ops:
                self.logger.warning(
                    ngettext(
                        "Interrupted, reverting %d completed operation...",
                        "Interrupted, reverting %d completed operations...",
                        len(completed_ops),
                    )
                    % len(completed_ops)
                )
            self._rollback(completed_ops, created_folders)
            raise

        # Remove pastas vazias após mover arquivos.
        # SEMPRE limitado ao diretório de trabalho: sem essa âncora a subida na
        # hierarquia podia chegar a pastas do sistema (ex.: /mnt/media) e
        # removê-las caso ficassem vazias.
        renamed_folders = {
            op.source.resolve(): op.destination.resolve() for op in folder_renames if op in completed_ops
        }
        work_dir = getattr(self, "work_dir", None)
        if work_dir and Path(work_dir).resolve() in renamed_folders:
            # Callers read the chosen folder's path from work_dir after a run.
            self.work_dir = work_dir = renamed_folders[Path(work_dir).resolve()]
        if not dry_run and source_folders and work_dir:
            work_dir = Path(work_dir).resolve()
            folders_to_check = set()
            for folder in source_folders:
                current = folder.resolve()
                for old, new in renamed_folders.items():
                    if current.is_relative_to(old):
                        current = new / current.relative_to(old)
                # Sobe até o work_dir INCLUSIVE, e para por aí.
                #
                # O próprio work_dir precisa entrar: quando o usuário aponta o
                # jellyfix direto para a pasta da mídia
                # ("The.Death.of.Robin.Hood.2026.../"), os arquivos vão para uma
                # pasta irmã e a original fica vazia — ela é justamente a que
                # precisa sumir. Exigir "estritamente dentro" deixava esse caso
                # de fora e a pasta vazia ficava para trás.
                while current == work_dir or work_dir in current.parents:
                    folders_to_check.add(current)
                    if current == work_dir:
                        break
                    current = current.parent

            for folder in sorted(folders_to_check, key=lambda p: len(str(p)), reverse=True):
                try:
                    if folder.exists() and folder.is_dir():
                        if not any(folder.iterdir()):
                            folder.rmdir()
                            self.logger.action(_("Removed empty folder: %s") % folder)
                            stats["cleaned"] += 1
                except OSError as e:
                    self.logger.debug(f"Não foi possível remover pasta {folder}: {e}")

        return stats

    def _rollback(self, completed_ops: list[RenameOperation], created_folders: list[Path]) -> int:
        """Reverte operações concluídas em ordem inversa.

        Move/rename operations are reversed (destination → source), then the
        folders the run created are removed where they are empty again.
        Delete operations cannot be reversed and are logged as warnings.
        SIGINT and SIGTERM wait until the revert ends, so a second stop
        request cannot leave the plan half applied.

        Returns:
            Quantidade de operações efetivamente revertidas.
        """
        stop_signals = (signal.SIGINT, signal.SIGTERM)
        deferred: list[int] = []
        previous_handlers = {}
        # The mask holds a signal only for this thread: another thread (GTK starts
        # several) still takes it and Python runs the handler here, so the main
        # thread also records it and delivers it once the revert ends.
        if threading.current_thread() is threading.main_thread():
            for signum in stop_signals:
                if signal.getsignal(signum) is not None:
                    previous_handlers[signum] = signal.signal(
                        signum, lambda received, _frame: deferred.append(received)
                    )
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, stop_signals)
        try:
            reverted = 0
            for op in reversed(completed_ops):
                try:
                    if op.operation_type == "delete":
                        self.logger.warning(_("Cannot undo a deletion: %s") % op.source)
                        continue

                    if op.destination.exists():
                        op.source.parent.mkdir(parents=True, exist_ok=True)
                        _move_file(op.destination, op.source)
                        self.logger.action(
                            _("Reverted: %(source)s → %(target)s")
                            % {
                                "source": op.destination,
                                "target": op.source,
                            }
                        )
                        reverted += 1
                except OSError as e:
                    self.logger.error(
                        _("Failed to revert %(path)s: %(error)s")
                        % {
                            "path": op.destination,
                            "error": e,
                        }
                    )
            for folder in sorted(created_folders, key=lambda p: len(p.parts), reverse=True):
                try:
                    folder.rmdir()
                except OSError as e:
                    self.logger.debug(f"Kept created folder {folder}: {e}")
            return reverted
        finally:
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
            for signum in dict.fromkeys(deferred):
                signal.raise_signal(signum)

    def _plan_mirabel_fixes(self, subtitle_files: list[Path]) -> list[Path]:
        """
        Identifica arquivos Mirabel e guarda informações para renomeação posterior.

        NÃO cria operações aqui - apenas prepara as informações para que
        _plan_subtitle_companion crie uma única operação direta do arquivo
        original para o destino final.

        Padrões reconhecidos (o ``hi`` é PRESERVADO como ``.sdh``, que é o flag
        canônico do Jellyfin para legenda de surdos — antes ele era descartado
        e a legenda SDH virava uma legenda comum, colidindo com a original):
        - .pt-BR.hi.srt → .por.sdh.srt
        - .br.hi.srt → .por.sdh.srt
        - .pt-BR.hi.forced.srt → .por.sdh.forced.srt
        - .en.hi.srt → .eng.sdh.srt

        Args:
            subtitle_files: Lista de arquivos de legenda

        Returns:
            Lista de arquivos de legenda (paths originais, não modificados)
        """
        # Patterns para detectar arquivos Mirabel
        # Grupo 1: base_name, Grupo 2: código do idioma, Grupo 3: .forced (opcional)
        mirabel_patterns = [
            # Português: pt-BR, br, pt_BR, etc → por
            (re.compile(r"^(.+?)\.(pt-BR|pt-br|br|BR|pt_BR|pt_br)\.hi(\.forced)?\.srt$", re.IGNORECASE), "por"),
            # Inglês: en, EN → eng
            (re.compile(r"^(.+?)\.(en|EN)\.hi(\.forced)?\.srt$", re.IGNORECASE), "eng"),
        ]

        # Inicializa o mapa de informações Mirabel
        self.mirabel_info = {}  # Mapa: old_path -> {base_name, target_lang, forced}

        updated_subtitle_files = []
        mirabel_count = 0

        for file_path in subtitle_files:
            matched = False
            for pattern, target_lang in mirabel_patterns:
                match = pattern.match(file_path.name)
                if match:
                    matched = True
                    base_name = match.group(1)
                    forced = match.group(3)  # '.forced' ou None

                    # Constrói novo nome preservando o marcador de surdez (.sdh)
                    new_name = build_subtitle_name(
                        base_name,
                        target_lang,
                        ".srt",
                        forced=bool(forced),
                        hearing_impaired=True,
                    )

                    new_path = file_path.parent / new_name

                    if new_path.exists() and new_path != file_path and forced:
                        # .forced is never deleted: it goes through the normal flow.
                        updated_subtitle_files.append(file_path)
                    elif new_path.exists() and new_path != file_path:
                        # Destino existe - marca para deleção
                        self.operations.append(
                            RenameOperation(
                                source=file_path,
                                destination=file_path,
                                operation_type="delete",
                                reason=_("Duplicate Mirabel subtitle: %s exists") % new_name,
                            )
                        )
                        self.logger.debug(f"Mirabel duplicado será deletado: {file_path.name}")
                    else:
                        # Guarda informações para renomeação posterior
                        self.mirabel_info[file_path] = {
                            "base_name": base_name,
                            "target_lang": target_lang,
                            "forced": bool(forced),
                            "hearing_impaired": True,  # o "hi" do nome Mirabel
                        }
                        mirabel_count += 1
                        # Mantém o path ORIGINAL na lista
                        updated_subtitle_files.append(file_path)
                        self.logger.debug(f"Mirabel identificado: {file_path.name} → {new_name}")
                    break  # Sai do loop de patterns após match

            if not matched:
                # Não é arquivo Mirabel, mantém na lista
                updated_subtitle_files.append(file_path)

        if mirabel_count > 0:
            self.logger.info(
                ngettext(
                    "Found %d Mirabel subtitle to fix",
                    "Found %d Mirabel subtitles to fix",
                    mirabel_count,
                )
                % mirabel_count
            )

        return updated_subtitle_files
