"""TMDB metadata search and match scoring."""

import re
import time
from dataclasses import dataclass
from gettext import ngettext
from typing import Any
from collections.abc import Callable

import requests
from tmdbv3api import TV, Movie, Search, TMDb
from tmdbv3api.exceptions import TMDbException

from ..utils.config import get_config
from ..utils.http import get_session
from ..utils.i18n import _
from ..utils.logger import get_logger
from .detector import MediaType
from .match_review import ChoiceUnavailable, TmdbFields, choose_candidate, record_low_confidence

TMDB_FIELDS = {
    MediaType.MOVIE: TmdbFields("title", "original_title", "release_date", "movie"),
    MediaType.TVSHOW: TmdbFields("name", "original_name", "first_air_date", "tv"),
}
IMAGE_BASE_URL = "https://image.tmdb.org/t/p"
# What a TMDB request raises for an API answer or a network failure.
_TMDB_ERRORS = (TMDbException, requests.RequestException)


@dataclass
class Metadata:
    """Movie or TV show metadata"""

    title: str
    year: int | None = None
    tmdb_id: int | None = None
    imdb_id: str | None = None
    original_title: str | None = None
    overview: str | None = None
    # Image paths
    poster_path: str | None = None  # Relative path (e.g., '/abc123.jpg')
    backdrop_path: str | None = None  # Relative path (e.g., '/xyz789.jpg')
    poster_url: str | None = None  # Full CDN URL
    backdrop_url: str | None = None  # Full CDN URL
    # "movie" or "tvshow" — set when source is unambiguous (manual user choice
    # or TMDB endpoint type). When None, callers fall back to filename detection.
    media_type: str | None = None


def _year_of(date: str | None) -> int | None:
    """Year of a TMDB date such as "1999-03-31", or None."""
    match = re.match(r"\d{4}", date or "")
    return int(match.group()) if match else None


def _printable(text: str) -> str:
    """text with any lone surrogate escaped, so a log handler can encode it."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _metadata_from_result(result: Any, media_type: MediaType) -> Metadata:
    """Metadata of a TMDB search or details result."""
    fields = TMDB_FIELDS[media_type]
    poster_path = getattr(result, "poster_path", None)
    backdrop_path = getattr(result, "backdrop_path", None)
    return Metadata(
        title=getattr(result, fields.title),
        year=_year_of(getattr(result, fields.date, None)),
        tmdb_id=result.id,
        imdb_id=getattr(result, "imdb_id", None),
        original_title=getattr(result, fields.original_title, None),
        overview=getattr(result, "overview", None),
        poster_path=poster_path,
        backdrop_path=backdrop_path,
        poster_url=f"{IMAGE_BASE_URL}/w500{poster_path}" if poster_path else None,
        backdrop_url=f"{IMAGE_BASE_URL}/w1280{backdrop_path}" if backdrop_path else None,
        media_type=media_type.value,
    )


class MetadataFetcher:
    """Busca metadados via TMDB"""

    def __init__(self):
        self.config = get_config()
        self.logger = get_logger()
        self._tmdb = None
        self._tmdb_key = ""
        # Cache de escolhas interativas por (título, ano)
        # Evita perguntar múltiplas vezes para arquivos do mesmo filme
        self._interactive_choices_cache = {}
        # Cache de buscas sem resultado para evitar re-pesquisa
        self._failed_searches: set = set()
        # Requests that failed (timeout, network, server) this plan; the next plan asks again.
        self._failed_requests: set = set()
        # Cache de buscas por ID. A GUI chama get_*_by_id a cada clique no
        # preview; sem isso cada clique pagava uma ida ao TMDB (+ rate limit)
        # para redescobrir dados que não mudam durante a execução.
        self._id_cache: dict = {}
        # Rate limiting: TMDB free tier = 40 req / 10 sec
        self._last_request_time: float = 0.0
        self._min_request_interval: float = 0.25  # 4 req/sec max

    def _rate_limit(self) -> None:
        """Enforce minimum interval between TMDB API requests."""
        now = time.monotonic()
        elapsed = now - self._last_request_time
        if elapsed < self._min_request_interval:
            time.sleep(self._min_request_interval - elapsed)
        self._last_request_time = time.monotonic()

    # ------------------------------------------------------------------
    # Verificação de match (anti-erro): similaridade de título + ano
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_for_match(text: str) -> str:
        """Normaliza p/ comparação: minúsculas, sem acento, sem pontuação."""
        if not text:
            return ""
        import unicodedata

        text = unicodedata.normalize("NFKD", text)
        text = "".join(c for c in text if not unicodedata.combining(c))
        text = text.lower()
        # Remove pontuação, mas PRESERVA letras não-latinas (CJK, cirílico…).
        # Se removêssemos tudo que não é [a-z0-9], um título como "1989放暑假"
        # viraria só "1989" e casaria falsamente com qualquer filme de 1989.
        # Mantemos qualquer caractere >= U+0080 (acentos latinos já foram
        # decompostos e removidos acima, então sobram só scripts estrangeiros).
        kept = []
        for ch in text:
            if ch.isalnum() or ord(ch) >= 0x80:
                kept.append(ch)
            else:
                kept.append(" ")
        text = "".join(kept)
        return re.sub(r"\s+", " ", text).strip()

    @classmethod
    def _title_match_ratio(cls, a: str, b: str) -> float:
        """Similaridade 0..1 entre dois títulos (char + token), robusta a ordem."""
        na, nb = cls._normalize_for_match(a), cls._normalize_for_match(b)
        if not na or not nb:
            return 0.0
        if na == nb:
            return 1.0
        from difflib import SequenceMatcher

        char_ratio = SequenceMatcher(None, na, nb).ratio()
        wa, wb = set(na.split()), set(nb.split())
        token_ratio = len(wa & wb) / len(wa | wb) if (wa | wb) else 0.0
        # Bônus se um título contém o outro (ex.: original vs PT com subtítulo)
        contains = 1.0 if (na in nb or nb in na) else 0.0
        return max(char_ratio, token_ratio, contains * 0.9)

    def _score_candidate(self, query_title: str, query_year, cand) -> float:
        """
        Pontua um candidato do TMDB 0..1 combinando similaridade de título
        (melhor entre título PT e título original) e proximidade de ano.
        Penaliza forte quando o ano não bate (a guarda de ano sozinha falhava
        quando o filme errado tinha o mesmo ano — aqui o título desempata).
        """
        cand_title = getattr(cand, "title", "") or getattr(cand, "name", "")
        cand_orig = getattr(cand, "original_title", "") or getattr(cand, "original_name", "")
        title_sim = max(
            self._title_match_ratio(query_title, cand_title),
            self._title_match_ratio(query_title, cand_orig),
        )
        return title_sim * self._year_factor(query_year, cand)

    @staticmethod
    def _year_factor(query_year, cand) -> float:
        """Fator 0..1 de proximidade entre o ano da busca e o do candidato."""
        cand_year = _year_of(getattr(cand, "release_date", None) or getattr(cand, "first_air_date", None))
        if not query_year or cand_year is None:
            return 0.85  # sem ano p/ comparar: neutro-levemente-cauteloso
        diff = abs(cand_year - query_year)
        if diff == 0:
            return 1.0
        if diff == 1:
            return 0.9
        if diff <= 2:
            return 0.5
        return 0.15  # ano muito diferente: quase certamente errado

    def _best_candidate(self, results, query_title: str, query_year, limit: int = 10):
        """Itera os candidatos, pontua cada um e devolve (melhor, score)."""
        best, best_score = None, -1.0
        count = 0
        for cand in results:
            if count >= limit:
                break
            count += 1
            score = self._score_candidate(query_title, query_year, cand)
            if score > best_score:
                best, best_score = cand, score
        return best, best_score

    def _alt_title_rescue(self, tmdb, results, query_title: str, query_year, threshold: float):
        """
        Segunda chance para o gate de confiança usando TÍTULOS ALTERNATIVOS.

        Arquivos costumam usar o título de lançamento internacional (ex.:
        "Like Stars on Earth"), mas o resultado da busca só expõe o título
        pt-BR ("Como Estrelas na Terra") e o original ("Taare Zameen Par") —
        a similaridade fica baixa e o gate rejeitaria um match CORRETO.

        Para os melhores candidatos cujo ano bate (±1), consulta
        /movie/{id}/alternative_titles e re-pontua. Só aceita se atingir o
        threshold — então o gate continua barrando matches realmente ruins.

        Returns:
            (candidato, score) se algum candidato passar; senão (None, 0.0).
        """
        # Rankeia os candidatos e guarda o year_factor de cada um
        scored = []
        count = 0
        for cand in results:
            if count >= 10:
                break
            count += 1
            scored.append((self._score_candidate(query_title, query_year, cand), cand))
        scored.sort(key=lambda t: t[0], reverse=True)

        checked = 0
        for _base_score, cand in scored:
            if checked >= 3:  # no máximo 3 chamadas extras à API
                break
            yf = self._year_factor(query_year, cand)
            if yf < 0.85:  # só vale a pena se o ano bate (±1) ou é desconhecido
                continue
            cand_id = getattr(cand, "id", None)
            if not cand_id:
                continue
            checked += 1
            self._rate_limit()
            alts = tmdb["movie"].alternative_titles(cand_id)
            # AsObj/dict: a lista fica em 'titles'
            titles_obj = None
            if isinstance(alts, dict):
                titles_obj = alts.get("titles")
            else:
                titles_obj = getattr(alts, "titles", None) or alts
            alt_titles = []
            for item in titles_obj or []:
                t = item.get("title") if isinstance(item, dict) else getattr(item, "title", None)
                if t:
                    alt_titles.append(t)

            best_alt_sim = max(
                (self._title_match_ratio(query_title, t) for t in alt_titles),
                default=0.0,
            )
            alt_score = best_alt_sim * yf
            if alt_score >= threshold:
                self.logger.info(
                    _(
                        "✓ Matched by alternative title (%(score).2f): '%(query)s' (%(year)s) → "
                        "'%(candidate)s' [id %(id)s]"
                    )
                    % {
                        "score": alt_score,
                        "query": query_title,
                        "year": query_year,
                        "candidate": getattr(cand, "title", "?"),
                        "id": cand_id,
                    }
                )
                return cand, alt_score

        return None, 0.0

    def _init_tmdb(self):
        """Return the TMDB client, rebuilt when the configured key changes."""
        if self._tmdb is not None and self._tmdb_key == self.config.tmdb_api_key:
            return self._tmdb

        # Searches that failed under the previous key may succeed now.
        self._tmdb = None
        self._failed_searches.clear()
        self._failed_requests.clear()
        if not self.config.tmdb_api_key:
            self.logger.warning(_("TMDB API key not set. Use: export TMDB_API_KEY=your_key"))
            return None

        # tmdbv3api's cached path calls requests.request() without keep-alive or
        # timeout, paying a TLS handshake per request; _id_cache replaces its cache.
        session = get_session("tmdb-api", timeout=self.config.api_timeout)

        # tmdbv3api keeps the key in os.environ, shared by every client.
        tmdb = TMDb(obj_cached=False, session=session)
        tmdb.api_key = self.config.tmdb_api_key
        tmdb.language = "pt-BR"

        self._tmdb = {
            "client": tmdb,
            "movie": Movie(obj_cached=False, session=session),
            "tv": TV(obj_cached=False, session=session),
            "search": Search(obj_cached=False, session=session),
        }
        self._tmdb_key = self.config.tmdb_api_key
        return self._tmdb

    def get_movie_by_id(self, tmdb_id: int) -> Metadata | None:
        """Movie metadata by TMDB id, or None when TMDB has none."""
        return self._get_by_id(MediaType.MOVIE, tmdb_id)

    def get_tvshow_by_id(self, tmdb_id: int) -> Metadata | None:
        """Show metadata by TMDB id, or None when TMDB has none."""
        return self._get_by_id(MediaType.TVSHOW, tmdb_id)

    def _get_by_id(self, media_type: MediaType, tmdb_id: int) -> Metadata | None:
        cache_key = (media_type, tmdb_id)
        if cache_key in self._id_cache:
            return self._id_cache[cache_key]

        tmdb = self._init_tmdb()
        if not tmdb:
            return None

        try:
            self._rate_limit()
            result = tmdb[TMDB_FIELDS[media_type].path].details(tmdb_id)
            metadata = _metadata_from_result(result, media_type) if result else None
        except _TMDB_ERRORS as e:
            self.logger.error(_("Could not fetch TMDB id %(id)s: %(error)s") % {"id": tmdb_id, "error": e})
            return None

        self._id_cache[cache_key] = metadata
        return metadata

    def get_tvshow_season_counts(self, tmdb_id: int) -> dict[int, int]:
        """
        Número de episódios de cada temporada da série no TMDB.

        Args:
            tmdb_id: TMDB ID da série

        Returns:
            {numero_temporada: episode_count}; vazio se não for possível obter.
        """
        cache_key = ("tv_seasons", tmdb_id)
        if cache_key in self._id_cache:
            return self._id_cache[cache_key]

        tmdb = self._init_tmdb()
        if not tmdb:
            return {}

        counts: dict[int, int] = {}
        try:
            self._rate_limit()
            show = tmdb["tv"].details(tmdb_id)
            for season in getattr(show, "seasons", None) or []:
                number = (
                    season.get("season_number") if isinstance(season, dict) else getattr(season, "season_number", None)
                )
                count = (
                    season.get("episode_count") if isinstance(season, dict) else getattr(season, "episode_count", None)
                )
                if number is not None and count:
                    counts[int(number)] = int(count)
        except _TMDB_ERRORS as e:
            self.logger.debug(f"Temporadas da série {tmdb_id} indisponíveis: {e}")
            return {}

        self._id_cache[cache_key] = counts
        return counts

    def forget_failed_requests(self) -> None:
        """Let the next plan ask TMDB again for titles whose request failed."""
        self._failed_requests.clear()

    def _search_with_fallback(self, search: Callable[[str], Any], title: str):
        """TMDB results for title, dropping trailing words until a search finds any.

        Only an empty answer shortens the title: a request error propagates, since
        a shorter title would match some other film.
        """
        words = title.split()
        for count in range(len(words), 0, -1):
            query = " ".join(words[:count])
            self._rate_limit()
            results = search(query)
            if results and getattr(results, "total_results", 0) > 0:
                dropped = len(words) - count
                if dropped:
                    self.logger.info(
                        ngettext(
                            "✓ Found using '%(query)s' (%(count)d word dropped)",
                            "✓ Found using '%(query)s' (%(count)d words dropped)",
                            dropped,
                        )
                        % {"query": query, "count": dropped}
                    )
                return results
        return None

    def search_movie(self, title: str, year: int | None = None, interactive: bool = False) -> Metadata | None:
        """Movie metadata for a file title, or None when no TMDB result matches it."""
        return self._search(MediaType.MOVIE, title, year, interactive)

    def search_tvshow(self, title: str, year: int | None = None, interactive: bool = False) -> Metadata | None:
        """Show metadata for a file title, or None when no TMDB result matches it."""
        return self._search(MediaType.TVSHOW, title, year, interactive)

    def _search(self, media_type: MediaType, title: str, year: int | None, interactive: bool) -> Metadata | None:
        tmdb = self._init_tmdb()
        if not tmdb:
            return None

        clean_title = self._clean_search_title(title)
        # One answer serves every file of the title: video, subtitles, episodes.
        cache_key = (media_type, clean_title.lower(), year)
        if cache_key in self._interactive_choices_cache:
            self.logger.debug(f"Using the cached choice for '{clean_title}' ({year})")
            return self._interactive_choices_cache[cache_key]
        if cache_key in self._failed_searches or cache_key in self._failed_requests:
            self.logger.debug(f"No TMDB answer for '{clean_title}' ({year}) earlier in this run, skipping")
            return None

        try:
            if media_type is MediaType.MOVIE:
                movies = tmdb["search"].movies
                results = self._search_with_fallback(lambda query: movies(query, year=year or None), clean_title)
            else:
                # TV.search is deprecated and builds its own Search, outside the session and its timeout.
                results = self._search_with_fallback(tmdb["search"].tv_shows, clean_title)
            if not results:
                self.logger.debug(f"No TMDB result for '{clean_title}'")
                self._failed_searches.add(cache_key)
                return None

            if interactive and len(results) > 1 and self.config.ask_on_multiple_results:
                try:
                    result = choose_candidate(results, TMDB_FIELDS[media_type], clean_title, year)
                except ChoiceUnavailable as e:
                    self.logger.warning(_("Interactive choice unavailable (%s); keeping only a confident match") % e)
                    result = self._confident_candidate(tmdb, results, media_type, clean_title, year)
            else:
                result = self._confident_candidate(tmdb, results, media_type, clean_title, year)
        except _TMDB_ERRORS as e:
            # Remembered for this plan only: every file of the title gets one answer and one timeout.
            self._failed_requests.add(cache_key)
            self.logger.warning(
                _("TMDB search for '%(title)s' failed: %(error)s") % {"title": _printable(clean_title), "error": e}
            )
            return None
        except UnicodeEncodeError:
            # A file name in another encoding keeps its undecodable bytes as surrogates, which no URL carries.
            self.logger.warning(
                _("Skipping the TMDB search for '%s': the file name is not valid UTF-8") % _printable(clean_title)
            )
            return None

        metadata = _metadata_from_result(result, media_type) if result is not None else None
        self._interactive_choices_cache[cache_key] = metadata
        return metadata

    def _confident_candidate(self, tmdb, results, media_type: MediaType, query_title: str, year: int | None):
        """The best-ranked result when it clears the confidence threshold, else None.

        Ranking by title and year instead of taking the first result keeps a title
        cleaned down to "Dr" (from "Dr STONE") from matching "Dr. House". A refused
        match goes to the review log.
        """
        candidate, score = self._best_candidate(results, query_title, year)
        if candidate is None:
            return None

        threshold = self.config.match_confidence_threshold
        if score < threshold and media_type is MediaType.MOVIE:
            rescued, rescued_score = self._alt_title_rescue(tmdb, results, query_title, year, threshold)
            if rescued is not None:
                candidate, score = rescued, rescued_score

        fields = TMDB_FIELDS[media_type]
        candidate_title = getattr(candidate, fields.title, "?")
        candidate_id = getattr(candidate, "id", "?")
        if score < threshold:
            self.logger.warning(
                _(
                    "✗ Low confidence (%(score).2f < %(threshold).2f) for '%(query)s' (%(year)s): best candidate "
                    "'%(candidate)s' [id %(id)s]. Skipped; review it by hand."
                )
                % {
                    "score": score,
                    "threshold": threshold,
                    "query": query_title,
                    "year": year,
                    "candidate": candidate_title,
                    "id": candidate_id,
                }
            )
            record_low_confidence(query_title, year, candidate, score, fields)
            return None

        self.logger.debug(
            f"✓ Confident match ({score:.2f}) '{query_title}' ({year}) → '{candidate_title}' [id {candidate_id}]"
        )
        return candidate

    def _clean_search_title(self, title: str) -> str:
        """
        Limpa o título para busca usando heurísticas estruturais.

        Estratégia:
        1. Detecta o ano e pega apenas até ele (geralmente após o ano é lixo)
        2. Remove informações técnicas óbvias
        3. Remove grupos de release

        Args:
            title: Título original

        Returns:
            Título limpo
        """
        original = title

        # Remove informações entre colchetes e parênteses (exceto ano)
        title = re.sub(r"\[[^\]]*\]", "", title)
        title = re.sub(r"\([^\)]*(?:1080|720|480|BluRay|WEB|HDTV|DVDRip)[^\)]*\)", "", title)

        # Substitui separadores por espaços
        title = title.replace(".", " ").replace("_", " ").replace("-", " ")

        # HEURÍSTICA 1: Se tem ano (1900-2099), pega apenas até o ano
        # Ex: "Movie Name 2020 1080p BluRay" -> "Movie Name 2020"
        # IMPORTANTE: só trunca num ano que tenha TÍTULO antes dele. Arquivos
        # com o ano no começo ("1989 Sexta 13 Parte VIII ...") truncariam para
        # só "1989" e casariam com qualquer filme daquele ano (bug real visto
        # com um filme chinês). Nesses casos, remove o ano inicial e segue.
        year_iters = list(re.finditer(r"\b(19\d{2}|20\d{2})\b", title))
        chosen_year = None
        for ym in year_iters:
            if len(title[: ym.start()].strip()) >= 2:  # há texto real antes do ano
                chosen_year = ym
                break
        if chosen_year:
            # Pega tudo até o final do ano
            title = title[: chosen_year.end()].strip()
        elif year_iters:
            # Ano(s) só no início: remove os anos iniciais e limpa o resto abaixo
            title = re.sub(r"^\s*(?:19\d{2}|20\d{2})\b\s*", "", title).strip()

        if not chosen_year:
            # HEURÍSTICA 2: Se não tem ano, detecta onde começa a parte técnica
            # Procura pela primeira ocorrência de padrões técnicos
            technical_start = None

            # Padrões que indicam início de metadados técnicos
            technical_patterns = [
                r"\b(1080p|720p|480p|2160p|4K|8K)\b",  # Resoluções
                r"\b(BluRay|BRRip|WEB-?DL|WEBRip|HDTV|DVDRip|BDRip)\b",  # Formatos
                r"\b(x264|x265|H\.?264|H\.?265|HEVC|XviD)\b",  # Codecs
                r"\b(AAC|AC3|DTS|DD|MP3|FLAC)\b",  # Áudio
                r"\b(DUAL|Dual\.?Audio)\b",  # Dual audio
            ]

            for pattern in technical_patterns:
                match = re.search(pattern, title, re.IGNORECASE)
                if match:
                    if technical_start is None or match.start() < technical_start:
                        technical_start = match.start()

            if technical_start is not None and technical_start > 0:
                title = title[:technical_start].strip()

        # Remove parênteses/colchetes soltos que sobraram (ex.: "Frozen (2013"
        # ficava com um '(' órfão e poluía a busca no TMDB).
        title = re.sub(r"[\(\)\[\]]", " ", title)

        # Remove espaços múltiplos
        title = re.sub(r"\s+", " ", title).strip()

        # Se ficou muito curto (< 2 palavras), usa o original limpo
        if len(title.split()) < 2:
            fallback = original.replace(".", " ").replace("_", " ")
            fallback = re.sub(r"[\(\)\[\]]", " ", fallback)
            fallback = re.sub(r"\s+", " ", fallback).strip()
            if fallback:  # restaura mesmo se 1 palavra (ex.: "1917", "1984")
                title = fallback

        # O ANO vai SEPARADO no parâmetro year= da API. Mantê-lo como texto na
        # string de busca distorce os resultados (ex.: "Frozen 2013" não retorna
        # o Frozen da Disney; "Frozen" retorna). Remove o ano do texto da busca.
        title_no_year = re.sub(r"\b(?:19\d{2}|20\d{2})\b", " ", title)
        title_no_year = re.sub(r"\s+", " ", title_no_year).strip()
        if title_no_year:  # não deixa vazio (caso o "título" fosse só o ano)
            title = title_no_year

        return title

    def get_folder_name(self, metadata: Metadata, provider_id: bool = False) -> str:
        """
        Gera nome de pasta no padrão Jellyfin.

        Args:
            metadata: Metadados
            provider_id: Se deve incluir ID do provedor

        Returns:
            Nome da pasta formatado
        """
        if metadata.year:
            folder_name = f"{metadata.title} ({metadata.year})"
        else:
            folder_name = metadata.title

        # Adiciona ID do provedor se solicitado
        if provider_id:
            if metadata.tmdb_id:
                folder_name += f" [tmdbid-{metadata.tmdb_id}]"
            elif metadata.imdb_id:
                folder_name += f" [imdbid-{metadata.imdb_id}]"

        return folder_name
