"""Configuration system for Jellyfix"""

from dataclasses import dataclass, field
from pathlib import Path
import os

# Application version
APP_VERSION = "2.12.0"


@dataclass
class Config:
    """Configurações do jellyfix"""

    # Diretórios
    work_dir: Path = field(default_factory=Path.cwd)
    log_file: Path | None = None

    # Operações
    rename_por2: bool = True  # Mantido por compatibilidade, mas agora renomeia TODAS as variações
    rename_no_lang: bool = True
    remove_foreign_subs: bool = True
    remove_language_variants: bool = False  # Remove eng2, por3, etc. quando já existe eng, por
    organize_folders: bool = True
    fetch_metadata: bool = True
    add_quality_tag: bool = True  # Adiciona tag de qualidade (1080p, 720p, etc)
    use_ffprobe: bool = False  # Usa ffprobe para detectar resolução (mais lento mas preciso)
    ask_on_multiple_results: bool = False  # Pergunta ao usuário quando há múltiplos resultados TMDB
    rename_nfo: bool = True  # Renomeia arquivos NFO para corresponder ao vídeo
    remove_non_media: bool = False  # Remove arquivos que não sejam .srt ou .mp4
    fix_mirabel_files: bool = True  # Corrige legendas Mirabel (.pt-BR.hi → .por)

    # Detecção de português
    min_pt_words: int = 5

    # Network / API tunables
    image_download_timeout: int = 10  # seconds for poster/backdrop HTTP requests
    api_timeout: int = 15  # seconds for TMDB API requests (requests has no default)
    # Confiança mínima (similaridade de título PT/original x proximidade de ano)
    # para aceitar um match do TMDB no modo não-interativo. Abaixo disso o
    # jellyfix NÃO renomeia (evita match errado) e registra p/ revisão manual.
    match_confidence_threshold: float = 0.55
    min_subtitle_bytes: int = 20  # files smaller than this are skipped as junk

    # Modos de execução
    dry_run: bool = True
    interactive: bool = True
    verbose: bool = False
    quiet: bool = False
    auto_confirm: bool = False
    workdir_explicit: bool = False  # True when --workdir was explicitly provided

    # APIs
    tmdb_api_key: str = ""
    tmdb_api_key_from_env: bool = False  # TMDB_API_KEY overrides the saved key

    # Subtitle download (subliminal)
    # Primary providers, queried in parallel for every search.
    subtitle_providers: list = field(default_factory=lambda: ["opensubtitlescom", "podnapisi", "gestdown"])
    # Fallback providers, queried only when the primary ones return nothing.
    # Kept login-free on purpose so downloads work without any account
    # (bsplayer = movies+TV, tvsubtitles = TV). addic7ed is great but needs login.
    subtitle_extra_providers: list = field(default_factory=lambda: ["bsplayer", "tvsubtitles"])
    # Max result pages to fetch per provider. The opensubtitles.com API rejects
    # deep/unbounded pagination (HTTP 400) for anonymous clients, so keep this low.
    subtitle_max_pages: int = 1
    # Per-request network timeout for subtitle providers (seconds).
    subtitle_timeout: int = 15
    # OpenSubtitles.com credentials. Anonymous search works, but logging in is
    # required to actually download subtitle content beyond a tiny daily quota.
    opensubtitles_username: str = ""
    opensubtitles_password: str = ""
    opensubtitles_apikey: str = ""
    opensubtitles_accounts: list = field(default_factory=list)

    # Subtitle languages to KEEP (will NOT be removed)
    # Default: Portuguese and English
    kept_languages: list = field(default_factory=lambda: ["por", "eng"])

    # Complete list of known languages (for selection interface)
    all_languages: dict = field(
        default_factory=lambda: {
            "ara": "Arabic",
            "baq": "Basque",
            "bul": "Bulgarian",
            "cat": "Catalan",
            "chi": "Chinese",
            "cze": "Czech",
            "dan": "Danish",
            "dut": "Dutch",
            "eng": "English",
            "est": "Estonian",
            "fil": "Filipino",
            "fin": "Finnish",
            "fre": "French",
            "ger": "German",
            "glg": "Galician",
            "gre": "Greek",
            "heb": "Hebrew",
            "hin": "Hindi",
            "hrv": "Croatian",
            "hun": "Hungarian",
            "ice": "Icelandic",
            "ind": "Indonesian",
            "ita": "Italian",
            "jpn": "Japanese",
            "kan": "Kannada",
            "kor": "Korean",
            "lav": "Latvian",
            "lit": "Lithuanian",
            "mal": "Malayalam",
            "may": "Malay",
            "nno": "Norwegian (Nynorsk)",
            "nob": "Norwegian (Bokmål)",
            "nor": "Norwegian",
            "pol": "Polish",
            "por": "Portuguese",
            "por-pt": "Portuguese (Portugal)",
            "rum": "Romanian",
            "rus": "Russian",
            "slo": "Slovak",
            "slv": "Slovenian",
            "spa": "Spanish",
            "srp": "Serbian",
            "swe": "Swedish",
            "tam": "Tamil",
            "tel": "Telugu",
            "tha": "Thai",
            "tur": "Turkish",
            "ukr": "Ukrainian",
            "vie": "Vietnamese",
        }
    )

    def __post_init__(self):
        """Converte strings para Path objects (sem I/O de disco)"""
        if isinstance(self.work_dir, str):
            self.work_dir = Path(self.work_dir)
        if self.log_file and isinstance(self.log_file, str):
            self.log_file = Path(self.log_file)

    def load_persistent_settings(self, explicit_keys=None):
        """Carrega configurações do arquivo persistente e variáveis de ambiente.

        Chamado separadamente de __post_init__ para evitar I/O no construtor.

        Prioridade (documentada no CLAUDE.md): argumento de linha de comando >
        variável de ambiente > arquivo JSON > padrão.

        Args:
            explicit_keys: nomes de opções que vieram EXPLICITAMENTE da linha
                de comando e portanto não podem ser sobrescritas pelo arquivo.
                Sem isso, ``--no-remove-foreign`` (e as outras flags) eram
                silenciosamente revertidas pelo valor salvo em config.json.
        """
        from .config_manager import ConfigManager

        config_mgr = ConfigManager()
        saved = config_mgr.load_or_empty()
        explicit = set(explicit_keys or ())

        if not self.tmdb_api_key:
            env_tmdb_key = os.getenv("TMDB_API_KEY", "")
            self.tmdb_api_key = env_tmdb_key or saved.get("tmdb_api_key") or ""
            self.tmdb_api_key_from_env = bool(env_tmdb_key)

        # Carrega configurações do arquivo persistente
        saved_languages = saved.get("kept_languages")
        if saved_languages and "kept_languages" not in explicit:
            from .helpers import normalize_language_code

            self.kept_languages = [normalize_language_code(lang) for lang in saved_languages]

        # Carrega opções booleanas.
        # add_quality_tag e use_ffprobe estavam FALTANDO nesta lista: as duas
        # interfaces (CLI e GUI) as gravavam em config.json, mas elas nunca
        # eram lidas de volta — a preferência do usuário voltava ao padrão a
        # cada execução.
        for key in [
            "rename_por2",
            "rename_no_lang",
            "remove_foreign_subs",
            "remove_language_variants",
            "organize_folders",
            "fetch_metadata",
            "ask_on_multiple_results",
            "rename_nfo",
            "remove_non_media",
            "fix_mirabel_files",
            "add_quality_tag",
            "use_ffprobe",
        ]:
            if key in explicit:
                continue
            saved_value = saved.get(key)
            if saved_value is not None:
                setattr(self, key, saved_value)

        # Carrega valores numéricos ajustáveis
        for key in [
            "min_pt_words",
            "match_confidence_threshold",
            "min_subtitle_bytes",
            "image_download_timeout",
            "api_timeout",
        ]:
            if key in explicit:
                continue
            saved_value = saved.get(key)
            if saved_value is not None:
                setattr(self, key, saved_value)

        # Subtitle download settings (file > default)
        for key in ["subtitle_providers", "subtitle_extra_providers", "subtitle_max_pages", "subtitle_timeout"]:
            saved_value = saved.get(key)
            if saved_value is not None:
                setattr(self, key, saved_value)

        if not self.opensubtitles_apikey:
            self.opensubtitles_apikey = os.getenv("OPENSUBTITLES_APIKEY") or saved.get("opensubtitles_apikey") or ""
        self.load_opensubtitles_accounts(config_mgr, saved)

    def load_opensubtitles_accounts(self, config_mgr=None, saved=None):
        """Rebuild the account list from the environment and the saved file.

        The account from the environment goes first, replacing a saved one with
        the same username. Called again after every account edit, so that the
        environment's account survives changes to the saved list.
        """
        if config_mgr is None:
            from .config_manager import ConfigManager

            config_mgr = ConfigManager()
        accounts = config_mgr.get_opensubtitles_accounts(saved)

        env_username = os.getenv("OPENSUBTITLES_USERNAME", "").strip()
        env_password = os.getenv("OPENSUBTITLES_PASSWORD", "")
        if env_username and env_password:
            env_account = {"username": env_username, "password": env_password}
            if self.opensubtitles_apikey:
                env_account["apikey"] = self.opensubtitles_apikey
            accounts = [env_account] + [
                account for account in accounts if account["username"].casefold() != env_username.casefold()
            ]

        self.opensubtitles_accounts = accounts
        primary = accounts[0] if accounts else {}
        self.opensubtitles_username = primary.get("username", "")
        self.opensubtitles_password = primary.get("password", "")


# Configuração global (singleton pattern)
_config: Config | None = None


def get_config() -> Config:
    """Retorna a configuração global"""
    global _config
    if _config is None:
        _config = Config()
        _config.load_persistent_settings()
    return _config


def set_config(config: Config):
    """Define a configuração global"""
    global _config
    _config = config
