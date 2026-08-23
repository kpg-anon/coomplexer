"""coomplexer - one box office for all your mpv screens.

The command-line interface lives in coomplexer.cli; run 'coomplexer --help'
(or 'python -m coomplexer --help') for usage.
"""
__version__ = '1.12.0'

from .cli import build_parser, main  # noqa: E402,F401  re-exported entry points
