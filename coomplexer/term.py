"""Terminal presentation: ANSI colors, thread-safe printing, logging."""
from __future__ import annotations

import ctypes
import logging
import os
import sys
from threading import Lock

log = logging.getLogger('coomplexer')

# Set by setup_logging(): -q silences the decorative progress stream (tlog /
# print_box) as well as log.info, while anything marked important still prints.
QUIET = False

# Configuring logging at import time would make verbosity impossible to set
# later (basicConfig is a no-op once the root logger has a handler) and would
# leak this program's formatting into any process that merely imports the
# package. main() calls setup_logging() instead.
LOG_FORMAT = '%(asctime)s %(message)s'
VERBOSE_LOG_FORMAT = '%(asctime)s %(levelname)s %(name)s: %(message)s'
DATE_FORMAT = '%H:%M:%S'


def setup_logging(verbose: bool = False, quiet: bool = False) -> None:
    """Install the package's log handler. -v lowers the bar to DEBUG (which is
    where every swallowed exception cause is recorded, with a traceback), -q
    raises it to WARNING and mutes the progress chatter."""
    global QUIET
    QUIET = quiet
    level = logging.DEBUG if verbose else logging.WARNING if quiet else logging.INFO
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(
        VERBOSE_LOG_FORMAT if verbose else LOG_FORMAT, datefmt=DATE_FORMAT))
    log.handlers[:] = [handler]
    log.setLevel(level)
    log.propagate = False

# ANSI color codes
RED = "\033[1;31m"
GREEN = "\033[1;32m"
YELLOW = "\033[1;33m"
PINK = "\033[1;35m"
PURPLE = "\033[1;34m"
CYAN = "\033[1;36m"
NC = "\033[0m"


def _colors_supported() -> bool:
    """True if stdout can render ANSI colors (enables VT mode on Windows).
    NO_COLOR always wins; FORCE_COLOR overrides the tty check for pipes."""
    if os.environ.get('NO_COLOR'):
        return False
    if os.environ.get('FORCE_COLOR'):
        return True
    if not sys.stdout.isatty():
        return False
    if sys.platform == 'win32':
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_ulong()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
        if not kernel32.SetConsoleMode(handle,
                                       mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING):
            return False
    return True


if not _colors_supported():
    RED = GREEN = YELLOW = PINK = PURPLE = CYAN = NC = ''

_print_lock = Lock()


def tlog(msg, *, important=False):
    """Thread-safe print. Suppressed by -q unless the message reports a
    failure the user would be wrong to miss (important=True)."""
    if QUIET and not important:
        return
    with _print_lock:
        print(msg)


def print_box(msg):
    """Print a message inside an ASCII box."""
    line = f"# {msg} #"
    edge = "#" * len(line)
    tlog(f"\n{PINK}{edge}\n{line}\n{edge}{NC}\n")
