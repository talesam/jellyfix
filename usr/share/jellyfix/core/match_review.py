"""TMDB matches a person settles: the interactive choice and the low-confidence review log."""

import sys
from pathlib import Path
from typing import Any, NamedTuple, Optional

from ..utils.i18n import _
from ..utils.logger import get_logger

# questionary answers a Choice whose value is None with its title, so skipping needs a value of its own.
_SKIP = object()


class TmdbFields(NamedTuple):
    """Names TMDB gives the fields of one media type."""

    title: str
    original_title: str
    date: str
    # Path segment of the API endpoint and of the website page.
    path: str


def _label(result: Any, fields: TmdbFields) -> str:
    """Title, year and the start of the overview of one TMDB result."""
    label = str(getattr(result, fields.title))
    year = (getattr(result, fields.date, None) or "")[:4]
    if year:
        label += f" ({year})"
    overview = getattr(result, "overview", None) or ""
    if overview:
        label += " - " + (overview[:80] + "..." if len(overview) > 80 else overview)
    return label


class ChoiceUnavailable(Exception):
    """The interactive prompt could not run, so nobody chose a result."""


def choose_candidate(results, fields: TmdbFields, search_title: str, year: Optional[int]) -> Optional[Any]:
    """Ask which of the first ten TMDB results is the searched title; None when skipped.

    Raises ChoiceUnavailable when questionary is missing or there is no terminal.
    """
    # Piped input (yes | jellyfix) would answer the prompt with its first result.
    if sys.stdin is None or not sys.stdin.isatty():
        raise ChoiceUnavailable(_("standard input is not a terminal"))
    try:
        import questionary
        from rich.console import Console

        from ..cli.interactive import custom_style
    except ImportError as e:
        raise ChoiceUnavailable(str(e)) from e

    console = Console()
    search_info = f"{search_title} ({year})" if year else search_title
    console.print(f"\n[yellow]⚠️  {_('Several results found for:')}[/yellow] [cyan]{search_info}[/cyan]")
    console.print(f"[dim]💡 {_('Your choice applies to every file with this title')}[/dim]\n")

    choices = []
    # tmdbv3api result pages iterate but do not slice.
    for index, result in enumerate(results):
        if index >= 10:
            break
        choices.append(questionary.Choice(title=_label(result, fields), value=result))
    choices.append(questionary.Choice(title="❌ " + _("None of these / Skip"), value=_SKIP))

    try:
        answer = questionary.select(
            _("Choose the correct result:"),
            choices=choices,
            style=custom_style,
            instruction=_("(Use ↑↓ to move, ENTER to confirm)"),
        ).ask()
    except (EOFError, OSError) as e:
        raise ChoiceUnavailable(str(e)) from e

    # questionary answers None when the user presses Ctrl+C.
    if answer is None or answer is _SKIP:
        return None
    console.print(f"\n[green]✓ {_('Selected:')}[/green] {getattr(answer, fields.title)}")
    console.print(f"[dim]🔗 {_('Link:')} https://www.themoviedb.org/{fields.path}/{answer.id}[/dim]\n")
    return answer


def record_low_confidence(query_title: str, query_year, candidate: Any, score: float, fields: TmdbFields) -> None:
    """Append a refused match to ~/.jellyfix/review_pendente.txt for the user to settle."""
    try:
        cand_title = getattr(candidate, fields.title, None) or "?"
        cand_id = getattr(candidate, "id", "?")
        cand_year = (getattr(candidate, fields.date, None) or "")[:4] or "?"
        line = (
            f"BAIXA_CONFIANCA score={score:.2f} | busca='{query_title}' ({query_year}) "
            f"| melhor_palpite='{cand_title}' ({cand_year}) [tmdbid-{cand_id}] "
            f"https://www.themoviedb.org/{fields.path}/{cand_id}"
        )
        review = Path.home() / ".jellyfix" / "review_pendente.txt"
        review.parent.mkdir(parents=True, exist_ok=True)
        with review.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except (OSError, ValueError) as e:
        # The review log is a convenience: a full disk, or a title with lone surrogates
        # that UTF-8 cannot encode, must not stop the run.
        get_logger().debug(f"Could not record the low-confidence match: {e}")
