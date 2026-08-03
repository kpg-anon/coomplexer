"""Search-term translation.

The Korean boards tag their posts in hangul, so an English or romanized term
finds nothing there. Which sources need which language is declared by the site
modules themselves (Site.lang), so this module never names a site.
"""
from __future__ import annotations

import re
import urllib.parse

from . import sites
from .http import http_get_json
from .term import NC, PURPLE, YELLOW, log, tlog

# jamo + compatibility jamo + precomposed syllables (the ko target script)
HANGUL_RE = re.compile(r"[ᄀ-ᇿ㄰-㆏가-힣]")

# Google Translate's free web endpoint (the one the translate widget uses; no
# API key). data[0] lists [translated, original, ...] segments. The source
# language is pinned to 'en': auto-detect misreads short romanized names
# ('shuhua' detects as Vietnamese). Verified live 2026-07: shuhua -> 슈화.
TRANSLATE_API = "https://translate.googleapis.com/translate_a/single"

#: {source: language} for the sites whose search term gets translated
SOURCE_LANGS = sites.langs()


def translate_term(term, lang):
    """Translate `term` into `lang` via Google's free web endpoint."""
    query = urllib.parse.urlencode(
        {"client": "gtx", "sl": "en", "tl": lang, "dt": "t", "q": term})
    data = http_get_json(f"{TRANSLATE_API}?{query}", timeout=30, retries=2)
    return "".join(seg[0] for seg in (data[0] or []) if seg and seg[0]).strip()


def split_term(term):
    """'iroha|이로하' -> ['iroha', '이로하']: pipe-separated alternatives of
    one search term, picked per source by term_for_source."""
    return [p.strip() for p in term.split("|") if p.strip()] if term else []


def term_for_source(source, term, cache=None, translate=True):
    """The search term one source should use: hangul-tagged boards (see
    SOURCE_LANGS) get the term auto-translated, everything else (reddit) the
    original -- so one run can search reddit for 'shuhua' and kkzz/kgirls for
    '슈화'. A pipe-separated term ('iroha|이로하') carries explicit per-script
    alternatives instead: a hangul board takes the hangul one, reddit the
    non-hangul one, and no translation request is made -- the fix for names
    the translation endpoint mangles. Otherwise a term already in the target
    script passes through, and a failed translation falls back to the
    original with a warning. `cache` (shared across one run's sources) keeps
    it to one request per term+language."""
    lang = SOURCE_LANGS.get(source)
    alts = split_term(term)
    if len(alts) > 1:
        # explicit alternatives beat translation: pick by script, falling
        # back to the first one (translated below when the source needs it)
        wanted = [a for a in alts if bool(HANGUL_RE.search(a)) == bool(lang)]
        if wanted:
            return wanted[0]
        term = alts[0]
    elif alts:
        term = alts[0]
    if not (term and translate and lang) or HANGUL_RE.search(term):
        return term
    if cache is None:
        cache = {}
    key = (lang, term)
    if key not in cache:
        try:
            translated = translate_term(term, lang) or term
        except Exception as exc:
            log.debug('Translation request raised', exc_info=True)
            tlog(f"{YELLOW}Translation to '{lang}' failed ({exc}); "
                 f"searching with the term as-is.{NC}", important=True)
            translated = term
        if translated != term:
            tlog(f"{PURPLE}Translated term:{NC} '{term}' -> '{translated}'")
        cache[key] = translated
    return cache[key]
