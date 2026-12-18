#!/usr/bin/env python3
#
# main.py - Entry point for Jellyfix CLI
#

"""
Jellyfix - Intelligent Jellyfin Library Organizer

Automatically renames and organizes movies, TV shows, and subtitles
following Jellyfin naming conventions.
"""

import sys
import argparse
import signal
from pathlib import Path

# Add parent directory to path for relative imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from jellyfix.utils.config import Config, set_config, APP_VERSION
from jellyfix.utils.i18n import _
from jellyfix.cli import run_cli
from rich.console import Console
from rich.markup import escape
from rich.text import Text
from rich.panel import Panel
from rich.box import DOUBLE


def show_help():
    """Display colorful and detailed help using Rich"""
    console = Console()

    def heading(text, style="bold cyan"):
        console.print(f"[{style}]{escape(text)}[/{style}]")

    def option(flags, description, metavar="", note=""):
        # The flag column is 24 characters wide, as in the rest of the help.
        column = flags + (f" {metavar}" if metavar else "")
        padding = " " * max(1, 24 - len(column))
        metavar_markup = f" [yellow]{metavar}[/yellow]" if metavar else ""
        note_markup = f"[bold]{escape(note)}[/bold] " if note else ""
        console.print(f"  [green]{flags}[/green]{metavar_markup}{padding}{note_markup}{escape(description)}")

    def example(comment, command):
        console.print(f"  [dim]# {escape(comment)}[/dim]")
        console.print(f"  [yellow]jellyfix[/yellow]{command}")
        console.print()

    def before_after(kind, before, after):
        console.print(f"  [bold green]{escape(kind)}[/bold green]")
        console.print(f"    [dim]{escape(_('Before:'))}[/dim] {before}")
        console.print(f"    [dim]{escape(_('After:'))}[/dim]  {after}")

    # Title banner — let Rich draw the box so the borders stay aligned
    # regardless of how the terminal renders the emoji widths.
    console.print()
    title = Text()
    title.append("🎬  JELLYFIX  🎬\n", style="bold magenta")
    title.append(_("Intelligent Jellyfin Library Organizer") + "\n", style="cyan")
    title.append(f"v{APP_VERSION}", style="dim")
    title.justify = "center"
    console.print(Panel(title, box=DOUBLE, style="bold blue", width=60, padding=(0, 1)))
    console.print()

    heading(_("USAGE"))
    console.print(f"  [yellow]jellyfix[/yellow] {escape(_('[OPTIONS]'))}")
    console.print(f"  [yellow]jellyfix[/yellow] [dim]--help[/dim]     # {escape(_('Show this help'))}")
    console.print(f"  [yellow]jellyfix[/yellow] [dim]--version[/dim]  # {escape(_('Show version'))}")
    console.print()

    heading(_("DESCRIPTION"))
    console.print("  " + escape(_("Automatically organizes your Jellyfin media library:")))
    for line in (
        _("Renames files to Jellyfin standard"),
        _("Organizes episodes into Season folders"),
        _("Manages subtitles (renames, removes foreign, adds language codes)"),
        _("Fetches metadata from TMDB"),
        _("Detects and adds quality tags (1080p, 720p, etc)"),
    ):
        console.print("    • " + escape(line))
    console.print()

    heading(_("GENERAL OPTIONS"))
    option("-h, --help", _("Show this help message and exit"))
    option("-v, --version", _("Show program version and exit"))
    option("-w, --workdir", _("Working directory (default: current directory)"), metavar="DIR")
    console.print()

    heading(_("EXECUTION MODE"))
    option("--dry-run", _("Preview changes without modifying files"), note=_("(Default)"))
    option("--execute", _("Execute operations and modify files for real"))
    option("-y, --yes", _("Auto-confirm all operations (skip confirmations)"))
    option("--non-interactive", _("Non-interactive mode (for scripts/automation)"))
    console.print()

    heading(_("OUTPUT OPTIONS"))
    option("--verbose", _("Verbose output with detailed information"))
    option("-q, --quiet", _("Quiet mode (show errors only)"))
    option("--log", _("Save detailed log to file"), metavar="FILE")
    console.print()

    heading(_("SUBTITLE OPTIONS"))
    option("--min-pt-words", _("Minimum Portuguese words to detect (default: 5)"), metavar="N")
    option("--no-rename-por2", _("Do NOT rename .por2.srt → .por.srt"))
    option("--no-add-lang", _("Do NOT add language codes to subtitles"))
    option("--no-remove-foreign", _("Do NOT remove foreign subtitles"))
    console.print()

    heading(_("FILE CLEANUP OPTIONS"))
    option("--remove-non-media", _("Remove every file except videos and subtitles"))
    console.print(" " * 26 + escape(_("(images, NFO and hidden files included)")))
    console.print()

    heading(_("METADATA OPTIONS"))
    option("--no-metadata", _("Disable metadata fetching from TMDB"))
    option("--no-quality-tag", _("Do NOT add quality tags to filenames"))
    option("--use-ffprobe", _("Use ffprobe for accurate quality detection"))
    console.print()

    heading(_("EXAMPLES"))
    example(_("Interactive mode (default - launches menu)"), "")
    example(_("Preview changes in a specific directory"), " --workdir /path/to/media --dry-run")
    example(_("Execute operations for real (with confirmation)"), " --workdir /path/to/media --execute")
    example(_("Auto-execute without confirmation (careful!)"), " --workdir /path/to/media --execute -y")
    example(_("Non-interactive mode for scripts"), " --workdir /path/to/media --execute --non-interactive -y")
    example(_("Save detailed log to file"), " --workdir /path/to/media --execute --log jellyfix.log")

    heading(_("EXIT STATUS"))
    console.print("  0  " + escape(_("Success, or nothing to do")))
    console.print("  1  " + escape(_("At least one operation failed, invalid directory, error or interruption")))
    console.print("  2  " + escape(_("Invalid command-line option")))
    console.print()

    heading(_("CONFIGURATION"))
    console.print(f"  {escape(_('Config file:'))} [cyan]~/.jellyfix/config.json[/cyan]")
    console.print("  - " + escape(_("Stores TMDB API key, kept languages, and preferences")))
    console.print("  - " + escape(_("Configure via interactive menu: jellyfix → Settings")))
    console.print()

    heading(_("WHAT JELLYFIX DOES"))
    console.print()
    before_after(_("Movies:"), "movie.name.2023.1080p.bluray.mkv", "Movie Name (2023) \\[tmdbid-12345]/")
    console.print("            Movie Name (2023) \\[tmdbid-12345] - 1080p.mkv")
    console.print()
    before_after(
        _("TV Shows:"),
        "show.name.s01e05.720p.mkv",
        "Show Name (2023) \\[tmdbid-67890]/Season 01/Show Name - S01E05.mkv",
    )
    console.print()
    console.print(f"  [bold green]{escape(_('Subtitles:'))}[/bold green]")
    console.print("    • " + escape(_("Renames: .por2.srt → .por.srt, .eng3.srt → .eng.srt")))
    console.print("    • " + escape(_("Adds language codes: subtitle.srt → Movie.por.srt")))
    console.print("    • " + escape(_("Removes foreign languages (keeps por, eng by default)")))
    console.print("    • " + escape(_("Never removes .forced.srt files")))
    console.print()
    console.print(f"  [bold green]{escape(_('Metadata:'))}[/bold green]")
    console.print("    • " + escape(_("Fetches from TMDB")))
    console.print("    • " + escape(_("Adds IDs to folders:")) + " \\[tmdbid-12345]")
    console.print()

    heading("⚠️  " + _("IMPORTANT NOTES"), style="bold yellow")
    for line in (
        _("Dry-run is the default: files are not modified unless you use --execute"),
        _("Always review the preview before executing"),
        _("Configure TMDB API key for metadata: Settings → Configure APIs"),
        _("Customize kept languages in interactive menu"),
    ):
        console.print("  • " + escape(line))
    console.print()

    heading(_("LINKS"))
    for label, url in (
        (_("Homepage:"), "https://github.com/talesam/jellyfix"),
        (_("Issues:"), "https://github.com/talesam/jellyfix/issues"),
        (_("TMDB API:"), "https://www.themoviedb.org/settings/api"),
    ):
        console.print(f"  {escape(label):<11} [link={url}]{url}[/link]")
    console.print()


def parse_args():
    """Parse command-line arguments"""
    # Check if --help or -h is requested
    if "-h" in sys.argv or "--help" in sys.argv:
        show_help()
        sys.exit(0)

    parser = argparse.ArgumentParser(
        prog="jellyfix",
        description="Intelligent Jellyfin Library Organizer",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        add_help=False,  # We handle help ourselves
    )

    parser.add_argument("-v", "--version", action="version", version=f"jellyfix {APP_VERSION}")

    # Working directory
    parser.add_argument("-w", "--workdir", type=str, metavar="DIR", help="Working directory (default: current)")

    # Execution mode
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", default=False, help="Simulate only, do not modify files")
    mode_group.add_argument("--execute", action="store_true", help="Execute operations for real")

    # Confirmation
    parser.add_argument("-y", "--yes", action="store_true", help="Confirm all operations automatically")

    # Interactive mode
    parser.add_argument("--non-interactive", action="store_true", help="Non-interactive mode (for scripts)")

    # Output verbosity
    verbosity_group = parser.add_mutually_exclusive_group()
    verbosity_group.add_argument("--verbose", action="store_true", help="Verbose mode (more details)")
    verbosity_group.add_argument("-q", "--quiet", action="store_true", help="Quiet mode (errors only)")

    # Logging
    parser.add_argument("--log", type=str, metavar="FILE", help="Save log to file")

    # Subtitle options
    # NOTA: default=None (em vez de False/5) é o que permite distinguir
    # "usuário passou a flag" de "usuário não disse nada". Sem isso não há como
    # respeitar a prioridade CLI > config.json.
    parser.add_argument(
        "--min-pt-words", type=int, default=None, metavar="N", help="Minimum Portuguese words to detect (default: 5)"
    )
    parser.add_argument(
        "--no-rename-por2", action="store_true", default=None, help="Do not rename .por2.srt → .por.srt"
    )
    parser.add_argument(
        "--no-add-lang", action="store_true", default=None, help="Do not add language code to subtitles"
    )
    parser.add_argument(
        "--no-remove-foreign", action="store_true", default=None, help="Do not remove foreign subtitles"
    )

    # File cleanup
    parser.add_argument(
        "--remove-non-media",
        action="store_true",
        default=None,
        help="Remove every file except videos and subtitles (images, NFO and hidden files included)",
    )

    # Metadata
    parser.add_argument("--no-metadata", action="store_true", default=None, help="Disable metadata fetching from TMDB")
    parser.add_argument(
        "--no-quality-tag", action="store_true", default=None, help="Do not add quality tags to filenames"
    )
    parser.add_argument("--use-ffprobe", action="store_true", default=None, help="Use ffprobe for quality detection")

    return parser.parse_args()


def _cancel_once(_signum, _frame):
    """Cancel like Ctrl+C; later stop requests must not interrupt the revert the first one starts.

    A Ctrl+C under jellyfix-batch reaches a job through both the batch script and
    GNU Parallel, so two requests can arrive within a millisecond.
    """
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, signal.SIG_IGN)
    raise KeyboardInterrupt


def main():
    """Main entry point"""
    # Parse arguments
    args = parse_args()

    # Files change only with --execute, in every mode.
    dry_run = not args.execute

    workdir_explicit = args.workdir is not None

    # Mapeia flag da CLI -> opção do Config. Só entram no Config (e na lista de
    # "explícitas", protegidas contra o config.json) as que o usuário passou.
    # Antes, todas eram sempre passadas e depois sobrescritas pelo arquivo:
    # --no-remove-foreign, --no-metadata & cia. simplesmente não faziam efeito.
    negated_flags = {
        "rename_por2": args.no_rename_por2,
        "rename_no_lang": args.no_add_lang,
        "remove_foreign_subs": args.no_remove_foreign,
        "fetch_metadata": args.no_metadata,
        "add_quality_tag": args.no_quality_tag,
    }
    direct_flags = {
        "remove_non_media": args.remove_non_media,
        "use_ffprobe": args.use_ffprobe,
        "min_pt_words": args.min_pt_words,
    }

    overrides = {}
    for key, value in negated_flags.items():
        if value is not None:
            overrides[key] = not value
    for key, value in direct_flags.items():
        if value is not None:
            overrides[key] = value

    # Create configuration
    config = Config(
        work_dir=Path(args.workdir).absolute() if args.workdir else Path.cwd(),
        dry_run=dry_run,
        auto_confirm=args.yes,
        interactive=not args.non_interactive,
        verbose=args.verbose,
        quiet=args.quiet,
        log_file=Path(args.log) if args.log else None,
        workdir_explicit=workdir_explicit,
        **overrides,
    )
    config.load_persistent_settings(explicit_keys=overrides.keys())

    # Set global config
    set_config(config)

    # A stop request (jellyfix-batch, a service manager) cancels like Ctrl+C,
    # so execute_operations can revert a half-applied plan.
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, _cancel_once)

    # Run CLI
    try:
        return run_cli()
    except KeyboardInterrupt:
        print("\nOperation cancelled by user")
        return 1


if __name__ == "__main__":
    sys.exit(main())
