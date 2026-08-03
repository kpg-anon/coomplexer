"""Where coomplexer keeps its state (media index, config, playlists):
contained in the repo for a checkout / editable install, in the per-user
data dir when pip-installed."""
from __future__ import annotations

import os
import sys

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
# The directory holding the package: the repo root in a checkout or editable
# install, site-packages when pip-installed.
REPO_DIR = os.path.dirname(PACKAGE_DIR)


def _user_dir() -> str:
    """Per-user data/config directory for installed (site-packages) usage."""
    if sys.platform == 'win32':
        base = os.environ.get('APPDATA') or os.path.expanduser('~')
    elif sys.platform == 'darwin':
        base = os.path.expanduser('~/Library/Application Support')
    else:
        base = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    return os.path.join(base, 'coomplexer')


def _is_checkout() -> bool:
    """True when running from a repo checkout (pyproject.toml sits next to
    the package directory), which includes pip editable installs."""
    return os.path.exists(os.path.join(REPO_DIR, 'pyproject.toml'))


def _locate(filename: str) -> str:
    """Keep state in the repo root for a checkout, or when the file already
    exists there (portable usage); otherwise fall back to the per-user
    directory so a pip install never writes to site-packages."""
    local = os.path.join(REPO_DIR, filename)
    if os.path.exists(local) or _is_checkout():
        return local
    return os.path.join(_user_dir(), filename)


DB_PATH = _locate('media_cache.db')
CONF_PATH = os.path.join(REPO_DIR, 'ss.conf')  # legacy, repo-adjacent only
CONFIG_PATH = _locate('config.toml')


def _default_playlist_dir() -> str:
    """Where generated .m3u playlists land unless --playlist-dir / config.toml
    says otherwise: ./playlists in a repo checkout (so everything stays
    contained in the project), or the per-user data dir when pip-installed."""
    if _is_checkout():
        return os.path.join(REPO_DIR, 'playlists')
    return os.path.join(_user_dir(), 'playlists')


DEFAULT_PLAYLIST_DIR = _default_playlist_dir()
