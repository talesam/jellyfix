#!/usr/bin/env python3
#
# gui/handlers/operations.py - Operations handlers for GUI
#

"""
Operations handlers for GUI interactions.

Connects GUI widgets to core business logic:
  - Directory selection
  - File scanning
  - Operation generation
  - Metadata fetching
  - Operation execution
"""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

import re
import threading
from pathlib import Path

from gi.repository import Gtk, Adw, GLib
from collections.abc import Callable

from ...core.scanner import scan_library
from ...core.renamer import Renamer, video_companions
from ...core.metadata import MetadataFetcher
from ...core.image_manager import ImageManager
from ...utils.logger import get_logger
from ...utils.config import get_config
from ...utils.helpers import is_subtitle_file, is_video_file
from ...utils.i18n import _


def _drop_stale_folder_rename(operations: list, work_dir: Path) -> None:
    """Drop the chosen folder's rename once a correction sends a video into a subfolder of it.

    The plan renames the chosen folder only when every video is organized in
    the folder itself, directly or in its season folders.
    """
    def in_folder_itself(destination):
        return destination.parent == work_dir or (
            destination.parent.parent == work_dir and re.fullmatch(r"Season \d+", destination.parent.name)
        )

    if any(
        is_video_file(op.source) and op.operation_type != 'delete' and not in_folder_itself(op.destination)
        for op in operations
    ):
        operations[:] = [op for op in operations if op.source != work_dir]


class OperationsHandler:
    """Handler for GUI operations"""

    def __init__(self, window: Adw.ApplicationWindow):
        """
        Initialize operations handler.

        Args:
            window: Main application window
        """
        self.window = window
        self.logger = get_logger()
        self.config = get_config()
        self._metadata_fetcher: MetadataFetcher | None = None
        self._image_manager: ImageManager | None = None
        # Scan, planning and poster threads reach both properties.
        self._services_lock = threading.Lock()
        self.current_directory: Path | None = None
        self.operations: list = []
        # Bumped by every scan and plan, so a late result of an older one is dropped.
        self._plan_generation = 0

    @property
    def metadata_fetcher(self) -> MetadataFetcher | None:
        """The shared fetcher while Fetch Metadata is on, built when first needed."""
        if not self.config.fetch_metadata:
            return None
        with self._services_lock:
            if self._metadata_fetcher is None:
                self._metadata_fetcher = MetadataFetcher()
            return self._metadata_fetcher

    @property
    def image_manager(self) -> ImageManager:
        """The one owner of the poster cache, built when first needed."""
        with self._services_lock:
            if self._image_manager is None:
                self._image_manager = ImageManager()
            return self._image_manager

    def select_directory(self, callback: Callable | None = None):
        """
        Open directory chooser dialog.

        Args:
            callback: Optional callback to run after selection
        """
        from ...utils.config_manager import ConfigManager
        from gi.repository import Gio
        
        config_manager = ConfigManager()
        
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Select Directory to Scan"))
        dialog.set_modal(True)
        
        # Set initial folder to last opened directory
        last_dir = config_manager.get_last_directory()
        if last_dir and Path(last_dir).exists():
            initial_folder = Gio.File.new_for_path(last_dir)
            dialog.set_initial_folder(initial_folder)

        def on_response(dialog, result):
            try:
                folder = dialog.select_folder_finish(result)
                if folder:
                    self.current_directory = Path(folder.get_path())
                    self.logger.info(f"Selected directory: {self.current_directory}")
                    
                    # Save as last directory
                    config_manager.set_last_directory(str(self.current_directory))

                    if callback:
                        callback(self.current_directory)
            except (GLib.Error, OSError) as e:
                if "dismissed" not in str(e).lower():
                    self.logger.error(f"Error selecting directory: {e}")

        dialog.select_folder(self.window, None, on_response)

    def scan_directory(self, directory: Path | None = None,
                      complete_callback: Callable | None = None):
        """
        Scan directory for media files.

        Args:
            directory: Directory to scan (uses current_directory if None)
            complete_callback: Called when scan completes with ScanResult
        """
        scan_dir = directory or self.current_directory

        if not scan_dir:
            self.logger.error("No directory selected")
            return

        self.logger.info(f"Scanning directory: {scan_dir}")
        self._plan_generation += 1
        generation = self._plan_generation

        def scan_task():
            """Background scan task"""
            try:
                # Scan directory
                scan_result = scan_library(scan_dir)

                # Update UI on main thread
                GLib.idle_add(self._on_scan_complete, scan_result, generation, complete_callback)

            except Exception as e:  # noqa: BLE001 - worker thread: any failure must reach the UI
                self.logger.error(f"Scan failed: {e}")
                import traceback
                traceback.print_exc()
                GLib.idle_add(self._on_task_failed, _("Scan Failed"), str(e), generation)

        # Run scan in background thread
        thread = threading.Thread(target=scan_task, daemon=True)
        thread.start()

    def _on_scan_complete(self, scan_result, generation: int, callback: Callable | None = None):
        """
        Handle scan completion.

        Args:
            scan_result: ScanResult object from scan
            generation: The scan's _plan_generation
            callback: Optional callback to run
        """
        if generation != self._plan_generation:
            return False
        # Get total files from ScanResult
        total_files = getattr(scan_result, 'total_files', 0)
        self.logger.success(f"Scan complete: {total_files} files found")

        if callback:
            callback(scan_result)

        return False  # Remove from GLib idle queue

    def generate_operations(self, scan_result=None, corrections=None,
                           complete_callback: Callable | None = None):
        """
        Generate rename operations from scanned files.

        Args:
            scan_result: ScanResult from scan (if provided, uses filtered files)
            corrections: Metadata the user chose by hand, by video path
            complete_callback: Called when complete with operations list
        """
        if not self.current_directory:
            self.logger.error("No directory selected")
            return

        self.logger.info(f"Generating operations for directory: {self.current_directory}")
        self._plan_generation += 1
        generation = self._plan_generation
        directory = self.current_directory

        def generate_task():
            """Background operation generation task"""
            try:
                # Create renamer and plan operations
                # Passa o metadata_fetcher para o Renamer para compartilhar o cache de escolhas
                renamer = Renamer(metadata_fetcher=self.metadata_fetcher)
                operations = renamer.plan_operations(directory, scan_result=scan_result)
                if corrections:
                    self._correct(operations, corrections, directory)

                # Update UI on main thread
                GLib.idle_add(self._on_operations_complete, operations, generation, complete_callback)

            except Exception as e:  # noqa: BLE001 - worker thread: any failure must reach the UI
                self.logger.error(f"Operation generation failed: {e}")
                import traceback
                traceback.print_exc()
                GLib.idle_add(self._on_task_failed, _("Operation Generation Failed"), str(e), generation)

        # Run in background thread
        thread = threading.Thread(target=generate_task, daemon=True)
        thread.start()

    def _on_operations_complete(self, operations: list, generation: int, callback: Callable | None = None):
        """
        Handle operations generation completion.

        Args:
            operations: List of generated operations
            generation: The plan's _plan_generation
            callback: Optional callback to run
        """
        if generation != self._plan_generation:
            return False
        self.operations = operations
        self.logger.success(f"Generated {len(operations)} operations")

        if callback:
            callback(operations)

        return False  # Remove from GLib idle queue

    def correct_operations(
        self, operations: list, corrections: dict, complete_callback: Callable, failed_callback: Callable
    ):
        """
        Replan a copy of ``operations`` with the metadata the user chose, in a worker.

        Args:
            operations: The plan shown
            corrections: Metadata to apply, by video path
            complete_callback: Called with the corrected plan and, for each video
                the correction could name, its new operations
            failed_callback: Called before the failure is reported, when the correction raised
        """
        self._plan_generation += 1
        generation = self._plan_generation
        directory = self.current_directory
        operations = list(operations)

        def correct_task():
            try:
                replanned = self._correct(operations, corrections, directory)
                GLib.idle_add(self._on_correction_complete, operations, replanned, generation, complete_callback)
            except Exception as e:  # noqa: BLE001 - worker thread: any failure must reach the UI
                self.logger.error(f"Correction failed: {e}")
                GLib.idle_add(self._on_correction_failed, str(e), generation, failed_callback)

        threading.Thread(target=correct_task, daemon=True).start()

    def _on_correction_complete(self, operations, replanned, generation, callback):
        if generation == self._plan_generation:
            callback(operations, replanned)
        return GLib.SOURCE_REMOVE

    def _on_correction_failed(self, error, generation, callback):
        if generation == self._plan_generation:
            callback()
        return self._on_task_failed(_("Operation Generation Failed"), error, generation)

    def _correct(self, operations: list, corrections: dict, work_dir) -> dict:
        """Replan each corrected video of ``operations`` in place; runs in a worker.

        Returns:
            Each video the correction could name, with its new operations
        """
        renamer = Renamer(metadata_fetcher=self.metadata_fetcher)
        # Unresolved, so a chosen folder opened through a link keeps its name.
        chosen = Path(work_dir)
        replanned = {}
        for video, metadata in corrections.items():
            new_operations = self._replan_video_ops(operations, video, metadata, renamer, chosen)
            if new_operations:
                replanned[video] = new_operations
        if replanned:
            _drop_stale_folder_rename(operations, chosen.resolve())
        return replanned

    def _replan_video_ops(self, operations, video_source, metadata, renamer, work_dir):
        """
        Re-planeja as operações de UM vídeo (e arquivos relacionados) com o
        metadata escolhido, substituindo as operações antigas na lista in-place.

        Returns:
            Lista das novas operações (vazia se o vídeo não foi encontrado
            ou o re-planejamento falhou).
        """
        video_index = next(
            (i for i, op in enumerate(operations) if op.source == video_source), None
        )
        if video_index is None:
            self.logger.warning(f"Video operation not found in list: {video_source.name}")
            return []
        old_folder = operations[video_index].destination.parent

        # Re-plan operations for this video with the new metadata
        # This will respect ALL config settings (remove_foreign_subs, organize_folders, etc.)
        new_operations = renamer.replan_for_video_with_metadata(
            video_path=video_source,
            metadata=metadata,
            work_dir=work_dir,
        )

        if not new_operations:
            self.logger.warning(f"Failed to re-plan operations for {video_source.name}")
            return []

        # The old plan's operations to replace: the video, the files carrying
        # its name, whatever the new plan plans again, and the folder's other
        # files the old plan sent into the video's old folder. A file starting
        # with another video's name belongs to that video.
        folder = video_source.parent
        replaced = {video_source, *video_companions(video_source)}
        replaced.update(op.source for op in new_operations)
        other_stems = [
            path.stem for path in folder.iterdir()
            if path != video_source and is_video_file(path)
        ]

        def followed_old_video(op):
            return (
                old_folder != folder
                and op.source.parent == folder
                and op.operation_type != 'delete'
                and (op.destination.parent == old_folder or old_folder in op.destination.parents)
                and not is_video_file(op.source)
                and not is_subtitle_file(op.source)
                and not any(op.source.name.startswith(stem) for stem in other_stems)
            )

        related_indices = [
            i for i, op in enumerate(operations)
            if op.source in replaced or followed_old_video(op)
        ]

        # Remove old related operations (in reverse order to maintain indices)
        for i in sorted(related_indices, reverse=True):
            del operations[i]

        # Insert new operations at the position where the video was
        insert_position = min(related_indices)
        for i, new_op in enumerate(new_operations):
            operations.insert(insert_position + i, new_op)

        # Log what was updated
        self.logger.info(f"Replaced {len(related_indices)} old operations with {len(new_operations)} new operations")
        for new_op in new_operations:
            if new_op.operation_type == 'delete':
                self.logger.info(f"  - DELETE: {new_op.source.name} ({new_op.reason})")
            else:
                self.logger.info(f"  - {new_op.operation_type.upper()}: {new_op.source.name} → {new_op.destination.name}")

        return new_operations

    def _on_task_failed(self, heading: str, error: str, generation: int):
        """Report a scan or planning failure; the window leaves its loading state."""
        if generation != self._plan_generation:
            return GLib.SOURCE_REMOVE
        self.window.hide_loading()
        dialog = Adw.AlertDialog(heading=heading, body=error)
        dialog.add_response("ok", _("OK"))
        dialog.present(self.window)
        return GLib.SOURCE_REMOVE

    def execute_operations(self, operations: list | None = None,
                          complete_callback: Callable | None = None):
        """
        Execute rename operations.

        Args:
            operations: Operations to execute (uses self.operations if None)
            complete_callback: Called when all operations complete
        """
        ops = self.operations if operations is None else operations

        if not ops:
            self.logger.error("No operations to execute")
            return

        # Check if in dry-run mode
        if self.config.dry_run:
            self.logger.warning("Dry-run mode: operations will not be executed")
            if complete_callback:
                complete_callback(ops, dry_run=True)
            return

        self.logger.info(f"Executing {len(ops)} operations")
        # A scan or plan still running describes the library before this run.
        self._plan_generation += 1

        def execute_task():
            """Background execution task"""
            try:
                # Reuse the CLI executor instead of a second, weaker copy.
                # The old inline loop called shutil.move() directly, without the
                # will_overwrite check — two operations pointing at the same
                # destination silently DESTROYED the first file. It also had no
                # rollback, and its folder cleanup could climb above the
                # working directory.
                renamer = Renamer(metadata_fetcher=self.metadata_fetcher)
                renamer.operations = list(ops)
                renamer.work_dir = (
                    Path(self.current_directory).resolve()
                    if self.current_directory
                    else None
                )

                stats = renamer.execute_operations(dry_run=False)

                if stats.get('failed'):
                    self.logger.warning(f"{stats['failed']} operations failed")
                if stats.get('skipped'):
                    self.logger.warning(
                        f"{stats['skipped']} operations skipped (destination already exists)"
                    )

                # Update UI on main thread
                GLib.idle_add(self._on_execution_complete, ops, stats, renamer.work_dir, complete_callback)

            except Exception as e:  # noqa: BLE001 - worker thread: any failure must reach the UI
                self.logger.error(f"Execution failed: {e}")
                import traceback
                traceback.print_exc()
                GLib.idle_add(self.window.on_execution_failed, str(e))

        # Run in background thread
        thread = threading.Thread(target=execute_task, daemon=True)
        thread.start()

    def _on_execution_complete(self, operations: list, stats: dict, work_dir: Path | None,
                               callback: Callable | None = None):
        """
        Handle execution completion.

        Args:
            operations: The operations that were run
            stats: Renamer.execute_operations counts
            work_dir: The chosen folder's path after the run, renamed when the plan renamed it
            callback: Optional callback to run
        """
        if callback:
            callback(operations, stats=stats, work_dir=work_dir)

        return False  # Remove from GLib idle queue
