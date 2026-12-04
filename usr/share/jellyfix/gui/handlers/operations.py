#!/usr/bin/env python3
# -*- coding: utf-8 -*-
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

import threading
from pathlib import Path

from gi.repository import Gtk, Adw, GLib
from typing import Optional, List, Callable

from ...core.scanner import scan_library
from ...core.renamer import Renamer
from ...core.metadata import MetadataFetcher
from ...core.image_manager import ImageManager
from ...utils.logger import get_logger
from ...utils.config import get_config
from ...utils.i18n import _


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
        self._metadata_fetcher: Optional[MetadataFetcher] = None
        self._image_manager: Optional[ImageManager] = None
        # Scan, planning and poster threads reach both properties.
        self._services_lock = threading.Lock()
        self.current_directory: Optional[Path] = None
        self.operations: List = []
        # Bumped by every scan and plan, so a late result of an older one is dropped.
        self._plan_generation = 0

    @property
    def metadata_fetcher(self) -> Optional[MetadataFetcher]:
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

    def select_directory(self, callback: Optional[Callable] = None):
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
            except Exception as e:
                if "dismissed" not in str(e).lower():
                    self.logger.error(f"Error selecting directory: {e}")

        dialog.select_folder(self.window, None, on_response)

    def scan_directory(self, directory: Optional[Path] = None,
                      complete_callback: Optional[Callable] = None):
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

            except Exception as e:
                self.logger.error(f"Scan failed: {e}")
                import traceback
                traceback.print_exc()
                GLib.idle_add(self._on_task_failed, _("Scan Failed"), str(e), generation)

        # Run scan in background thread
        thread = threading.Thread(target=scan_task, daemon=True)
        thread.start()

    def _on_scan_complete(self, scan_result, generation: int, callback: Optional[Callable] = None):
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

    def generate_operations(self, scan_result=None,
                           complete_callback: Optional[Callable] = None):
        """
        Generate rename operations from scanned files.

        Args:
            scan_result: ScanResult from scan (if provided, uses filtered files)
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

                # Update UI on main thread
                GLib.idle_add(self._on_operations_complete, operations, generation, complete_callback)

            except Exception as e:
                self.logger.error(f"Operation generation failed: {e}")
                import traceback
                traceback.print_exc()
                GLib.idle_add(self._on_task_failed, _("Operation Generation Failed"), str(e), generation)

        # Run in background thread
        thread = threading.Thread(target=generate_task, daemon=True)
        thread.start()

    def _on_operations_complete(self, operations: List, generation: int, callback: Optional[Callable] = None):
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

    def _on_task_failed(self, heading: str, error: str, generation: int):
        """Report a scan or planning failure; the window leaves its loading state."""
        if generation != self._plan_generation:
            return GLib.SOURCE_REMOVE
        self.window.hide_loading()
        dialog = Adw.AlertDialog(heading=heading, body=error)
        dialog.add_response("ok", _("OK"))
        dialog.present(self.window)
        return GLib.SOURCE_REMOVE

    def execute_operations(self, operations: Optional[List] = None,
                          complete_callback: Optional[Callable] = None):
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

            except Exception as e:
                self.logger.error(f"Execution failed: {e}")
                import traceback
                traceback.print_exc()
                GLib.idle_add(self._on_execution_error, str(e))

        # Run in background thread
        thread = threading.Thread(target=execute_task, daemon=True)
        thread.start()

    def _on_execution_complete(self, operations: List, stats: dict, work_dir: Optional[Path],
                               callback: Optional[Callable] = None):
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

    def _on_execution_error(self, error: str):
        """
        Handle execution error.

        Args:
            error: Error message
        """
        if hasattr(self.window, "hide_loading"):
            self.window.hide_loading()

        dialog = Adw.AlertDialog(
            heading=_("Execution Failed"),
            body=error
        )
        dialog.add_response("ok", _("OK"))
        dialog.present(self.window)

        return False  # Remove from GLib idle queue
