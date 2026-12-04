"""Gerenciador de configuração persistente em JSON"""

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Optional, Dict, Any

from .atomic_write import write_atomically
from .logger import get_logger


class ConfigManager:
    """Gerencia configurações persistentes em arquivo JSON"""

    def __init__(self):
        self.config_dir = Path.home() / '.jellyfix'
        self.config_file = self.config_dir / 'config.json'
        self._ensure_config_dir()

    def _ensure_config_dir(self):
        """Create the config directory readable by its owner only.

        config.json holds API keys and passwords; a directory left open by an
        older version is closed here.
        """
        self.config_dir.mkdir(mode=0o700, exist_ok=True)
        if stat.S_IMODE(self.config_dir.stat().st_mode) & 0o077:
            try:
                self.config_dir.chmod(0o700)
            except PermissionError as e:
                get_logger().warning(f"Config directory stays readable by others: {e}")

    def load(self) -> Dict[str, Any]:
        """Return the saved settings, or {} when there is no config file.

        A config.json that does not parse is moved aside and config.bak, the
        copy taken before the last save, takes its place. Raises OSError when
        the file exists but cannot be read, so no caller saves over it.
        """
        try:
            return self._read_object(self.config_file)
        except FileNotFoundError:
            return {}
        except ValueError as e:
            self._move_aside_corrupt(e)
            return self._restore_backup()

    @staticmethod
    def _read_object(path: Path) -> Dict[str, Any]:
        with open(path, 'r', encoding='utf-8') as f:
            config = json.load(f)
        if not isinstance(config, dict):
            raise ValueError(f"top level is {type(config).__name__}, not an object")
        return config

    def _move_aside_corrupt(self, error: ValueError):
        """Keep a damaged config.json under a name of its own, for the owner to repair."""
        fd, corrupt_name = tempfile.mkstemp(dir=self.config_dir,
                                            prefix=f"{self.config_file.name}.",
                                            suffix='.corrupt')
        os.close(fd)
        try:
            os.replace(self.config_file, corrupt_name)
        except OSError:
            Path(corrupt_name).unlink(missing_ok=True)
            raise
        get_logger().warning(f"Config file corrupted: {error}; moved to {corrupt_name}")
        try:
            os.chmod(corrupt_name, 0o600)
        except OSError as e:
            get_logger().warning(f"Could not make {corrupt_name} private: {e}")

    def _restore_backup(self) -> Dict[str, Any]:
        backup_file = self.config_file.with_suffix('.bak')
        try:
            config = self._read_object(backup_file)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            get_logger().warning(f"Config backup unusable ({backup_file}): {e} — using defaults")
            return {}
        self.save(config)
        get_logger().warning(f"Config restored from {backup_file}")
        return config

    def _load_or_empty(self) -> Dict[str, Any]:
        """load() for readers: an unreadable file is reported and read as empty."""
        try:
            return self.load()
        except OSError as e:
            get_logger().warning(f"Config file unreadable ({self.config_file}): {e} — using defaults")
            return {}

    def save(self, config: Dict[str, Any]):
        """
        Salva configurações no arquivo JSON.

        Args:
            config: Dicionário com configurações
        """
        content = json.dumps(config, indent=4, ensure_ascii=False).encode('utf-8')
        try:
            if self.config_file.exists():
                write_atomically(self.config_file.with_suffix('.bak'),
                                      self.config_file.read_bytes())
            write_atomically(self.config_file, content)
        except OSError as e:
            raise OSError(f"Failed to save config: {e}") from e

    def get(self, key: str, default: Any = None) -> Any:
        """
        Obtém valor de configuração.

        Args:
            key: Chave da configuração
            default: Valor padrão se não existir

        Returns:
            Valor da configuração ou default
        """
        return self._load_or_empty().get(key, default)

    def set(self, key: str, value: Any):
        """
        Define valor de configuração.

        Args:
            key: Chave da configuração
            value: Valor a definir
        """
        config = self.load()
        config[key] = value
        self.save(config)

    def remove(self, key: str):
        """
        Remove uma chave de configuração.

        Args:
            key: Chave da configuração a remover
        """
        config = self.load()
        if key in config:
            del config[key]
            self.save(config)

    def get_tmdb_api_key(self) -> Optional[str]:
        """Obtém chave da API TMDB"""
        return self.get('tmdb_api_key')

    def set_tmdb_api_key(self, key: str):
        """Define chave da API TMDB"""
        self.set('tmdb_api_key', key)

    def remove_tmdb_api_key(self):
        """Remove chave da API TMDB"""
        self.remove('tmdb_api_key')

    def get_opensubtitles_credentials(self) -> tuple:
        """Return the first configured opensubtitles.com account."""
        accounts = self.get_opensubtitles_accounts()
        if accounts:
            return accounts[0]['username'], accounts[0]['password']
        return '', ''

    def get_opensubtitles_accounts(self) -> list:
        """Return normalized accounts, migrating the legacy single login."""
        return self._normalize_accounts(self._load_or_empty())

    @staticmethod
    def _normalize_accounts(config: Dict[str, Any]) -> list:
        accounts = []
        seen = set()
        for account in config.get('opensubtitles_accounts') or []:
            if not isinstance(account, dict):
                continue
            username = str(account.get('username') or '').strip()
            password = str(account.get('password') or '')
            if not (username and password) or username.casefold() in seen:
                continue
            normalized = {'username': username, 'password': password}
            apikey = str(account.get('apikey') or '').strip()
            if apikey:
                normalized['apikey'] = apikey
            accounts.append(normalized)
            seen.add(username.casefold())

        legacy_user = str(config.get('opensubtitles_username') or '').strip()
        legacy_password = str(config.get('opensubtitles_password') or '')
        if legacy_user and legacy_password and legacy_user.casefold() not in seen:
            accounts.insert(0, {
                'username': legacy_user,
                'password': legacy_password,
            })
        return accounts

    def set_opensubtitles_credentials(self, username: str, password: str):
        """Add or update an opensubtitles.com account."""
        username = username.strip()
        config = self.load()
        accounts = self._normalize_accounts(config)
        replacement = {'username': username, 'password': password}
        for index, account in enumerate(accounts):
            if account['username'].casefold() == username.casefold():
                accounts[index] = replacement
                break
        else:
            accounts.append(replacement)

        config['opensubtitles_accounts'] = accounts
        # Keep legacy keys for older Jellyfix versions and external tooling.
        config['opensubtitles_username'] = accounts[0]['username']
        config['opensubtitles_password'] = accounts[0]['password']
        self.save(config)

    def remove_opensubtitles_credentials(self):
        """Delete all stored opensubtitles.com accounts."""
        config = self.load()
        config.pop('opensubtitles_accounts', None)
        config.pop('opensubtitles_username', None)
        config.pop('opensubtitles_password', None)
        self.save(config)

    def get_min_pt_words(self) -> int:
        """Obtém número mínimo de palavras portuguesas"""
        return self.get('min_pt_words', 5)

    def set_min_pt_words(self, value: int):
        """Define número mínimo de palavras portuguesas"""
        self.set('min_pt_words', value)

    def export_config(self) -> str:
        """
        Exporta configuração atual como JSON formatado.

        Returns:
            String JSON formatada
        """
        config = self.load()
        return json.dumps(config, indent=4, ensure_ascii=False)

    def import_config(self, json_str: str):
        """
        Importa configuração de string JSON.

        Args:
            json_str: String JSON com configurações
        """
        try:
            config = json.loads(json_str)
            self.save(config)
        except json.JSONDecodeError as e:
            raise Exception(f"JSON inválido: {e}")

    def reset(self):
        """Remove arquivo de configuração (reset para padrões)"""
        if self.config_file.exists():
            self.config_file.unlink()

    def get_config_path(self) -> str:
        """Return config file path"""
        return str(self.config_file)

    def get_recent_libraries(self, max_count: int = 5) -> list:
        """
        Get list of recently scanned libraries.

        Args:
            max_count: Maximum number of libraries to return

        Returns:
            List of dicts with 'path' and 'timestamp' keys
        """
        libraries = self.get('recent_libraries', [])
        return libraries[:max_count]

    def add_recent_library(self, path: str):
        """
        Add a library to recent libraries list.

        Args:
            path: Path to the library directory
        """
        from datetime import datetime

        libraries = self.get('recent_libraries', [])

        # Remove if already exists
        libraries = [lib for lib in libraries if lib.get('path') != path]

        # Add to beginning
        libraries.insert(0, {
            'path': path,
            'timestamp': datetime.now().isoformat()
        })

        # Keep only last 10
        libraries = libraries[:10]

        self.set('recent_libraries', libraries)

    def remove_recent_library(self, path: str):
        """Drop one library from the recent libraries list."""
        libraries = self.get('recent_libraries', [])
        self.set('recent_libraries', [lib for lib in libraries if lib.get('path') != path])

    def clear_recent_libraries(self):
        """Clear all recent libraries"""
        self.set('recent_libraries', [])

    def get_keep_recent_libraries(self) -> bool:
        """Get whether to keep recent libraries across sessions (default: False)."""
        config = self._load_or_empty()
        if 'keep_recent_libraries' in config:
            return bool(config['keep_recent_libraries'])
        # Migration from legacy inverse key
        if 'clear_recent_on_start' in config:
            return not bool(config['clear_recent_on_start'])
        return False

    def set_keep_recent_libraries(self, value: bool):
        """Set whether to keep recent libraries across sessions."""
        config = self.load()
        config['keep_recent_libraries'] = bool(value)
        # Drop legacy inverse key if present
        config.pop('clear_recent_on_start', None)
        self.save(config)

    def get_last_directory(self) -> Optional[str]:
        """Get last opened directory for file chooser"""
        return self.get('last_directory')

    def set_last_directory(self, path: str):
        """Set last opened directory for file chooser"""
        self.set('last_directory', path)

