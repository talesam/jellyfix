"""TMDB client lifetime and match selection in MetadataFetcher."""

import sys
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import requests

from jellyfix.core.metadata import MetadataFetcher
from jellyfix.utils import config as config_module
from jellyfix.utils.config import Config


def test_new_key_reaches_existing_fetcher(monkeypatch):
    # tmdbv3api stores the key in os.environ; setenv makes monkeypatch restore it.
    monkeypatch.setenv("TMDB_API_KEY", "")
    config = Config(tmdb_api_key="old-key")
    monkeypatch.setattr(config_module, "_config", config)
    fetcher = MetadataFetcher()
    assert fetcher._init_tmdb()["client"].api_key == "old-key"

    config.tmdb_api_key = "new-key"
    assert fetcher._init_tmdb()["client"].api_key == "new-key"

    config.tmdb_api_key = ""
    assert fetcher._init_tmdb() is None


class _Results(list):
    """A tmdbv3api result page: iterable, with the total TMDB reports."""

    @property
    def total_results(self):
        return len(self)


def _movie(tmdb_id, title, date):
    return SimpleNamespace(
        id=tmdb_id,
        title=title,
        original_title=title,
        release_date=date,
        overview="",
        poster_path=None,
        backdrop_path=None,
    )


def _show(tmdb_id, name, date):
    return SimpleNamespace(
        id=tmdb_id,
        name=name,
        original_name=name,
        first_air_date=date,
        overview="",
        poster_path=None,
        backdrop_path=None,
    )


class _TmdbStub:
    """tmdbv3api's Search and Movie endpoints answering from fixed tables.

    A table is a list of results for every query, or a dict mapping a query to
    its results or to the exception its request raises.
    """

    def __init__(self, movies=(), shows=()):
        self.movie_answers = movies
        self.show_answers = shows

    @staticmethod
    def _answer(answers, term):
        quote(term)  # tmdbv3api quotes the term into the request URL
        answer = answers.get(term, []) if isinstance(answers, dict) else answers
        if isinstance(answer, Exception):
            raise answer
        return _Results(answer)

    def movies(self, term, year=None):
        return self._answer(self.movie_answers, term)

    def tv_shows(self, term):
        return self._answer(self.show_answers, term)

    def alternative_titles(self, tmdb_id):
        return {"titles": []}


@pytest.fixture
def stub_fetcher(monkeypatch, tmp_path):
    """MetadataFetcher whose TMDB client is a _TmdbStub; home is tmp_path."""
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(config_module, "_config", Config(tmdb_api_key="key"))

    def build(movies=(), shows=()):
        stub = _TmdbStub(movies, shows)
        fetcher = MetadataFetcher()
        # No "tv" entry: TV.search is deprecated and bypasses the session and its timeout.
        fetcher._tmdb = {"client": None, "search": stub, "movie": stub}
        fetcher._tmdb_key = "key"
        fetcher._min_request_interval = 0
        return fetcher

    return build


@pytest.mark.parametrize(
    ("search", "title", "year", "found", "expected_id"),
    [
        ("search_movie", "The Matrix", 1999, _movie(603, "The Matrix", "1999-03-31"), 603),
        ("search_movie", "The Matrix", 1999, _movie(11, "Star Wars", "1977-05-25"), None),
        ("search_tvshow", "Dark", 2017, _show(70523, "Dark", "2017-12-01"), 70523),
        # The mis-match the gate exists for: a cleaned title that only shares "Dr".
        ("search_tvshow", "Dr STONE", None, _show(1408, "Dr. House", "2004-11-16"), None),
    ],
)
def test_confidence_gate_table(stub_fetcher, tmp_path, search, title, year, found, expected_id):
    is_movie = search == "search_movie"
    fetcher = stub_fetcher(movies=[found] if is_movie else [], shows=[] if is_movie else [found])

    metadata = getattr(fetcher, search)(title, year)

    review_log = tmp_path / ".jellyfix" / "review_pendente.txt"
    if expected_id is None:
        assert metadata is None
        assert f"[tmdbid-{found.id}]" in review_log.read_text(encoding="utf-8")
    else:
        assert metadata.tmdb_id == expected_id
        assert not review_log.exists()


def test_movie_and_show_cached_apart(stub_fetcher):
    fetcher = stub_fetcher(
        movies=[_movie(11, "Dark", "2017-05-02")],
        shows=[_show(70523, "Dark", "2017-12-01")],
    )

    assert fetcher.search_movie("Dark", 2017).tmdb_id == 11
    assert fetcher.search_tvshow("Dark", 2017).tmdb_id == 70523


def test_movie_miss_spares_show_search(stub_fetcher):
    fetcher = stub_fetcher(shows=[_show(70523, "Dark", "2017-12-01")])

    assert fetcher.search_movie("Dark", 2017) is None
    assert fetcher.search_tvshow("Dark", 2017).tmdb_id == 70523


def _answer(index):
    """questionary.select stand-in that picks choices[index] as a user would."""

    def select(message, choices, **kwargs):
        return SimpleNamespace(ask=lambda: choices[index].value)

    return select


@pytest.mark.parametrize(("index", "expected_id"), [(0, 603), (1, 604), (-1, None)])
def test_interactive_choice_table(stub_fetcher, monkeypatch, index, expected_id):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("questionary.select", _answer(index))
    config_module.get_config().ask_on_multiple_results = True
    fetcher = stub_fetcher(
        movies=[
            _movie(603, "The Matrix", "1999-03-31"),
            _movie(604, "The Matrix Reloaded", "2003-05-15"),
        ]
    )

    metadata = fetcher.search_movie("The Matrix", 1999, interactive=True)

    assert (metadata.tmdb_id if metadata else None) == expected_id


def _prompt_fails(message, choices, **kwargs):
    raise EOFError("Input is not a terminal")


@pytest.mark.parametrize("unavailable", ["no questionary", "no terminal", "piped stdin"])
@pytest.mark.parametrize(
    ("movies", "expected_id"),
    [
        ([_movie(11, "Star Wars", "1977-05-25"), _movie(603, "The Matrix", "1999-03-31")], 603),
        ([_movie(11, "Star Wars", "1977-05-25"), _movie(1891, "The Empire Strikes Back", "1980-05-20")], None),
    ],
)
def test_unavailable_prompt_uses_gate(stub_fetcher, monkeypatch, unavailable, movies, expected_id):
    if unavailable == "no questionary":
        monkeypatch.setitem(sys.modules, "questionary", None)
    elif unavailable == "no terminal":
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
        monkeypatch.setattr("questionary.select", _prompt_fails)
    else:
        # `yes | jellyfix`: questionary reads the piped line and answers the first result.
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
        monkeypatch.setattr("questionary.select", _answer(0))
    config_module.get_config().ask_on_multiple_results = True
    fetcher = stub_fetcher(movies=movies)

    metadata = fetcher.search_movie("The Matrix", 1999, interactive=True)

    assert (metadata.tmdb_id if metadata else None) == expected_id


def test_request_failure_answers_whole_run(stub_fetcher):
    asked = []

    def flaky(term):
        asked.append(term)
        if len(asked) == 1:
            raise requests.Timeout("read timed out")
        return [_show(70523, "Dark", "2017-12-01")]

    fetcher = stub_fetcher()
    fetcher._tmdb["search"].tv_shows = flaky

    # Every episode of the title lands in one folder, at the cost of one request.
    assert fetcher.search_tvshow("Dark") is None
    assert fetcher.search_tvshow("Dark") is None
    assert asked == ["Dark"]


def test_next_plan_retries_request(stub_fetcher, tmp_path):
    from jellyfix.core.renamer import Renamer

    fetcher = stub_fetcher(shows=[_show(70523, "Dark", "2017-12-01")])
    answer = fetcher._tmdb["search"].tv_shows
    asked = []

    def flaky(term):
        asked.append(term)
        if len(asked) == 1:
            raise requests.Timeout("read timed out")
        return answer(term)

    fetcher._tmdb["search"].tv_shows = flaky
    assert fetcher.search_tvshow("Dark", 2017) is None

    # The GUI keeps one fetcher for the session; a rescan after the network returns asks again.
    Renamer(metadata_fetcher=fetcher).plan_operations(tmp_path)

    assert fetcher.search_tvshow("Dark", 2017).tmdb_id == 70523


def test_undecodable_file_name_no_match(stub_fetcher):
    # A Latin-1 name read as UTF-8 keeps its bytes as lone surrogates.
    title = b"A\xe7\xe3o Total".decode("utf-8", "surrogateescape")
    fetcher = stub_fetcher(movies=[_movie(861, "Total Recall", "1990-06-01")])

    assert fetcher.search_movie(title, 1990) is None
