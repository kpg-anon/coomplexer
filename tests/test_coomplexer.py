"""Unit tests for coomplexer's pure logic: input gathering, layout parsing,
scrape filtering, and the config.toml precedence chain. No mpv, no network.

Monkeypatches target the submodule where a name is looked up at call time
(e.g. scrape.PAGE_SIZE, media.probe_dimensions), not the package.
"""
import argparse
import inspect
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import types

import pytest

from coomplexer import (cli, config, doctor, grid, media, playlists, scrape,
                        session, solver, stack, term, utils)
from coomplexer.sites import kgirls as site_kgirls
from coomplexer.sites import kkzz as site_kkzz
from coomplexer.sites import reddit as site_reddit
from coomplexer.sites import youtube as site_youtube
from coomplexer import translate as ctranslate
from coomplexer import db as media_db


# ------------------------------------------------------------ shared helpers

def test_is_url():
    assert utils.is_url('https://example.com/v.mp4')
    assert utils.is_url('http://example.com')
    assert not utils.is_url('C:\\videos\\v.mp4')
    assert not utils.is_url('httpx.mp4')


@pytest.mark.parametrize('raw, expected', [
    ('ive wonyoung', 'ive_wonyoung'),
    ('a/b\\c:d', 'a_b_c_d'),
    ('  ', 'search'),
    ('under_score-dash', 'under_score-dash'),
])
def test_slugify(raw, expected):
    assert utils.slugify(raw) == expected


def test_playlist_name_schema():
    import re
    name = utils.playlist_name('grid', ['kpics', 'videos', 'portrait'], 42)
    assert re.fullmatch(r'\d{6}_grid_kpics_videos_portrait_n42_\d{10,}\.m3u', name)
    name = utils.playlist_name('scrape', ['kpopfap', 'itzy yuna', ''], 99)
    assert re.fullmatch(r'\d{6}_scrape_kpopfap_itzy_yuna_n99_\d{10,}\.m3u', name)


def test_cookies_option_browser_vs_file(tmp_path):
    assert utils.cookies_option('firefox') == ('cookies-from-browser', 'firefox')
    # yt-dlp's BROWSER[+KEYRING][:PROFILE] syntax passes through untouched
    assert utils.cookies_option('chrome:Profile 1') == ('cookies-from-browser',
                                                        'chrome:Profile 1')
    key, path = utils.cookies_option('cookies.txt')
    assert key == 'cookies' and path.endswith('cookies.txt')
    jar = tmp_path / 'jar'                      # existing file, no .txt suffix
    jar.write_text('x')
    assert utils.cookies_option(str(jar)) == ('cookies', str(jar))


# ----------------------------------------------------------------- grid

@pytest.mark.parametrize('spec, expected', [
    ('2x2', (2, 2)), ('3x1', (3, 1)), ('4X2', (4, 2)), ('10x10', (10, 10)),
])
def test_parse_grid_valid(spec, expected):
    assert grid.parse_grid(spec) == expected


@pytest.mark.parametrize('spec', ['0x2', '2x0', 'ax2', '2x', 'x2', '2', '2x2x2'])
def test_parse_grid_invalid(spec):
    with pytest.raises(argparse.ArgumentTypeError):
        grid.parse_grid(spec)


@pytest.mark.parametrize('path, kind', [
    ('a.jpg', 'image'), ('b.PNG', 'image'), ('c.mp4', 'video'),
    ('d.webm?token=x', 'video'), ('e.txt', None), ('f', None),
])
def test_media_kind(path, kind):
    assert media.media_kind(path) == kind


def test_type_ok():
    assert media.type_ok('image', 'mixed')
    assert media.type_ok('image', 'images')
    assert not media.type_ok('image', 'videos')
    assert not media.type_ok(None, 'mixed')


def test_read_m3u_resolves_relative_paths_and_urls(tmp_path):
    (tmp_path / 'list.m3u').write_text(
        '#EXTM3U\n\nsub/a.mp4\nhttps://x.com/b.mp4\n# comment\nC:\\abs\\c.mp4\n',
        encoding='utf-8')
    entries = media.read_m3u(str(tmp_path / 'list.m3u'))
    assert entries[0].endswith('a.mp4') and str(tmp_path) in entries[0]
    assert entries[1] == 'https://x.com/b.mp4'
    # a Windows-authored entry stays absolute on every platform: os.path.isabs
    # alone says False on POSIX, which used to rewrite it into a relative path
    # joined against the playlist dir ('/tmp/x/C:bs\\c.mp4')
    assert entries[2] == 'C:\\abs\\c.mp4'


@pytest.mark.parametrize('line', [
    'C:\\abs\\c.mp4', 'c:/abs/c.mp4', '\\\\server\\share\\c.mp4', '/abs/c.mp4'])
def test_read_m3u_keeps_absolute_entries_untouched(tmp_path, line):
    (tmp_path / 'list.m3u').write_text(f'{line}\n', encoding='utf-8')
    assert media.read_m3u(str(tmp_path / 'list.m3u')) == [line]


def test_read_m3u_survives_non_utf8_bytes(tmp_path):
    m3u = tmp_path / 'list.m3u'
    # a cp1252/euc-kr playlist must lose a character, not raise UnicodeDecodeError
    m3u.write_bytes(b'https://x.com/\xb0\xa1.mp4\nsub/b.mp4\n')
    entries = media.read_m3u(str(m3u))
    assert len(entries) == 2
    assert entries[0].startswith('https://x.com/')


def test_scan_folder_warns_instead_of_raising_on_unreadable_folder(tmp_path, monkeypatch):
    def boom(_path):
        raise PermissionError(13, 'denied')
    monkeypatch.setattr(media.os, 'listdir', boom)
    # recursive mode (os.walk) swallows this; non-recursive used to traceback
    assert media.scan_folder(str(tmp_path), 'mixed', False) == []


def test_gather_inputs_dedupes_sorts_and_filters(tmp_path):
    for name in ('B.mp4', 'a.mp4', 'c.jpg', 'd.txt'):
        (tmp_path / name).write_text('x')
    files = media.gather_inputs([str(tmp_path), str(tmp_path / 'a.mp4')], 'mixed', False)
    names = [f.rsplit('\\', 1)[-1].rsplit('/', 1)[-1] for f in files]
    assert names == ['a.mp4', 'B.mp4', 'c.jpg']  # casefold sort, no dupes, no .txt
    videos = media.gather_inputs([str(tmp_path)], 'videos', False)
    assert all(f.endswith('.mp4') for f in videos)


def _sized(tmp_path, name, mb):
    path = tmp_path / name
    path.write_bytes(b'\0' * int(mb * media.MB))
    return str(path)


def test_filter_min_size_keeps_the_big_ones(tmp_path):
    tiny = _sized(tmp_path, 'tiny.mp4', 0.5)
    exact = _sized(tmp_path, 'exact.mp4', 10)
    big = _sized(tmp_path, 'big.mp4', 40)

    assert media.filter_min_size([tiny, exact, big], 10) == [exact, big]
    assert media.filter_min_size([tiny, exact, big], 0.25) == [tiny, exact, big]
    assert media.filter_min_size([tiny, exact, big], 100) == []
    # no floor given: the list is handed back untouched, not re-stat'd
    assert media.filter_min_size([tiny], 0) == [tiny]


def test_filter_min_size_passes_urls_and_drops_unreadable(tmp_path):
    big = _sized(tmp_path, 'big.mp4', 40)
    url = 'https://cdn.example.com/clip.mp4'
    missing = str(tmp_path / 'gone.mp4')

    # a URL has no local size to measure, so it is kept rather than guessed at;
    # a file that cannot be stat'd would fail to open in mpv anyway
    assert media.filter_min_size([url, big, missing], 10) == [url, big]


def test_cmd_grid_size_filter_runs_before_the_probe(monkeypatch, tmp_path, capsys):
    """-S drops files by stat, and the orientation probe never sees them."""
    _sized(tmp_path, 'tiny.mp4', 0.5)
    big = _sized(tmp_path, 'big.mp4', 40)
    probed = []
    monkeypatch.setattr(media_db, 'filter_orientation',
                        lambda files, want_portrait, db_path=None:
                        (probed.extend(files), files)[1])

    grid.cmd_grid(argparse.Namespace(
        paths=[str(tmp_path)], append=None, recent=None, empty=False,
        type='videos', recursive=False, size=10, portrait=True, landscape=False,
        db=None, index=False, no_shuffle=True, limit=None, save=None,
        dry_run=True, grid=(3, 1), speed=1.0, volume=0, no_split=False))

    out = capsys.readouterr().out
    assert 'big.mp4' in out and 'tiny.mp4' not in out
    assert probed == [big]          # the small file never reached the probe
    assert 'at least 10 MB' in out


def test_cmd_grid_size_filter_can_empty_the_selection(monkeypatch, tmp_path):
    _sized(tmp_path, 'tiny.mp4', 0.5)

    with pytest.raises(SystemExit) as exc:
        grid.cmd_grid(argparse.Namespace(
            paths=[str(tmp_path)], append=None, recent=None, empty=False,
            type='videos', recursive=False, size=10, portrait=False,
            landscape=False, db=None, index=False, no_shuffle=True, limit=None,
            save=None, dry_run=True, grid=(3, 1), speed=1.0, volume=0,
            no_split=False))
    assert 'No files of at least 10 MB' in str(exc.value)


def test_cmd_grid_size_tags_the_auto_named_playlist(monkeypatch, tmp_path):
    _sized(tmp_path, 'big.mp4', 40)
    out_dir = tmp_path / 'playlists'
    monkeypatch.setattr(grid, 'DEFAULT_PLAYLIST_DIR', str(out_dir))

    grid.cmd_grid(argparse.Namespace(
        paths=[str(tmp_path)], append=None, recent=None, empty=False,
        type='videos', recursive=False, size=1.5, portrait=False,
        landscape=False, db=None, index=False, no_shuffle=True, limit=None,
        save='', dry_run=True, grid=(3, 1), speed=1.0, volume=0,
        no_split=False))

    written = list(out_dir.glob('*.m3u'))
    assert len(written) == 1
    # formatted with %g, then slugified: a whole -S 100 tags the name '100mb',
    # and a fractional floor keeps its digits with the dot turned into '_'
    assert '1_5mb' in written[0].name


def test_main_grid_size_flag_parses(monkeypatch):
    captured = {}
    monkeypatch.setattr(grid, 'cmd_grid', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv',
                        ['coomplexer', 'grid', 'C:/videos', '-S', '100'])

    cli.main()

    assert captured['size'] == 100.0


def test_main_grid_size_rejects_zero(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv',
                        ['coomplexer', 'grid', 'C:/videos', '--size', '0'])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 2
    assert 'greater than 0' in capsys.readouterr().err


def test_build_mpv_command_immediate_window_and_cookies():
    args = argparse.Namespace(speed=1.0, volume=0, duration=10, no_loop=False,
                              fit=False, log=False, mpv_arg=None, cookies='firefox')
    cmd = grid.build_mpv_command('p.m3u', grid.Tile(0, 0, 100, 100), args, 0)
    assert '--force-window=immediate' in cmd
    assert '--no-resume-playback' in cmd
    assert f'--ytdl-format={utils.DEFAULT_YTDL_FORMAT}' in cmd
    assert f'--ytdl-raw-options-append=format-sort={utils.DEFAULT_FORMAT_SORT}' in cmd
    assert '--ytdl-raw-options-append=cookies-from-browser=firefox' in cmd

    args.cookies = None
    cmd = grid.build_mpv_command('p.m3u', grid.Tile(0, 0, 100, 100), args, 0)
    assert not any('cookies' in a for a in cmd)


def test_build_mpv_command_empty_tile_is_idle():
    args = argparse.Namespace(speed=1.0, volume=0, duration=10, no_loop=False,
                              fit=False, log=False, mpv_arg=None, cookies=None)
    cmd = grid.build_mpv_command('', grid.Tile(0, 0, 100, 100), args, 0)
    # no playlist at all, and mpv told to sit there waiting for a drop
    assert not any(a.startswith('--playlist=') for a in cmd)
    assert '--idle=yes' in cmd
    assert '--force-window=immediate' in cmd
    # a tile with a playlist is unchanged
    cmd = grid.build_mpv_command('p.m3u', grid.Tile(0, 0, 100, 100), args, 0)
    assert '--playlist=p.m3u' in cmd
    assert '--idle=yes' not in cmd


def test_make_tiles_covers_monitor_exactly():
    class Mon:
        x, y, width, height = 0, 0, 2560, 1440
    tiles = grid.make_tiles(Mon, 3, 2)
    assert len(tiles) == 6
    assert sum(t.w * t.h for t in tiles) == 2560 * 1440
    assert tiles[0].geometry == '853x720+0+0'


# ----------------------------------------------------------------- scrape

@pytest.mark.parametrize('url, ok', [
    ('https://redgifs.com/watch/x', True),
    ('https://gfycat.com/shamefuldeardinosaur', False),
    ('https://i.imgur.com/x.gifv', True),
    ('https://i.redd.it/x.jpg', False),        # skip host
    ('https://www.reddit.com/gallery/x', False),
    ('https://example.com/pic.jpeg?w=100', False),  # static image
    ('', False),
    (None, False),
])
def test_is_playable(url, ok):
    assert scrape.is_playable(url) is ok


def fake_fetcher(pages):
    """Build a fetch_page_* stand-in serving canned pages of post dicts."""
    def fetch(subreddit, query, cursor=None):
        idx = 0 if cursor is None else cursor
        posts = pages[idx] if idx < len(pages) else []
        next_cursor = idx + 1 if idx + 1 < len(pages) else None
        return posts, next_cursor
    return fetch


def test_scrape_source_dedupes_filters_and_prefers_override():
    pages = [[
        {'url_overridden_by_dest': 'https://redgifs.com/watch/a',
         'url': 'https://old.reddit.com/r/x/comments/1'},   # override wins
        {'url': 'https://redgifs.com/watch/b'},              # plain url fallback
        {'url': 'https://redgifs.com/watch/b'},              # duplicate
        {'url': 'https://i.redd.it/pic.jpg'},                # filtered out
    ]]
    urls = scrape.scrape_source(fake_fetcher(pages), 'x', 'q', limit=10)
    assert urls == ['https://redgifs.com/watch/a', 'https://redgifs.com/watch/b']


def test_scrape_source_stops_at_gfycat_cutoff(monkeypatch):
    pages = [[
        {'url': 'https://redgifs.com/watch/a'},
        {'url': 'https://gfycat.com/shamefuldeardinosaur'},
        {'url': 'https://redgifs.com/watch/aftercutoff'},
    ], [
        {'url': 'https://redgifs.com/watch/nextpage'},
    ]]
    monkeypatch.setattr(site_reddit, 'PAGE_SIZE', 3)

    urls = scrape.scrape_source(fake_fetcher(pages), 'x', 'q', limit=10)

    assert urls == ['https://redgifs.com/watch/a']


def test_scrape_source_respects_limit_across_pages():
    pages = [
        [{'url': f'https://redgifs.com/watch/p0_{i}'} for i in range(100)],
        [{'url': f'https://redgifs.com/watch/p1_{i}'} for i in range(100)],
    ]
    urls = scrape.scrape_source(fake_fetcher(pages), 'x', 'q', limit=150)
    assert len(urls) == 150


def test_scrape_source_first_page_failure_propagates():
    def boom(subreddit, query, cursor=None):
        raise RuntimeError('blocked')
    with pytest.raises(RuntimeError):
        scrape.scrape_source(boom, 'x', 'q', limit=10)


def test_scrape_falls_back_to_arctic(monkeypatch):
    def reddit_blocked(subreddit, query, cursor=None):
        raise scrape.HTTPStatusError(403)
    archive_pages = [[{'url': 'https://redgifs.com/watch/fromarchive'}]]
    monkeypatch.setattr(site_reddit, 'fetch_page_reddit', reddit_blocked)
    monkeypatch.setattr(site_reddit, 'fetch_page_arctic', fake_fetcher(archive_pages))
    assert scrape.scrape('x', 'q', 10) == ['https://redgifs.com/watch/fromarchive']


def test_scrape_prefers_reddit_when_it_works(monkeypatch):
    reddit_pages = [[{'url': 'https://redgifs.com/watch/fromreddit'}]]
    def archive_should_not_run(subreddit, query, cursor=None):
        raise AssertionError('fallback used despite reddit succeeding')
    monkeypatch.setattr(site_reddit, 'fetch_page_reddit', fake_fetcher(reddit_pages))
    monkeypatch.setattr(site_reddit, 'fetch_page_arctic', archive_should_not_run)
    assert scrape.scrape('x', 'q', 10) == ['https://redgifs.com/watch/fromreddit']


def test_scrape_kkzz_source_never_touches_reddit(monkeypatch):
    kkzz_pages = [[{'url': 'https://i.imgur.com/abc.mp4', 'kkzz_vid': '7'}]]
    def reddit_should_not_run(subreddit, query, cursor=None):
        raise AssertionError('reddit fetcher ran for --source kkzz')
    monkeypatch.setattr(site_reddit, 'fetch_page_reddit', reddit_should_not_run)
    monkeypatch.setattr(site_reddit, 'fetch_page_arctic', reddit_should_not_run)
    monkeypatch.setattr(site_kkzz, 'fetch_page_kkzz', fake_fetcher(kkzz_pages))
    assert scrape.scrape('x', 'q', 10, source='kkzz') == ['https://i.imgur.com/abc.mp4']


# --------------------------------------------------------------- kkzz.kr

KKZZ_LIST_HTML = (
    '<a href="https://kkzz.kr/?search_field=fn_tag&#038;stag=q&#038;vid=101">t</a>'
    '<a href="https://kkzz.kr/?search_field=fn_tag&#038;stag=q&#038;vid=101">dup</a>'
    '<a href="https://kkzz.kr/?search_field=fn_tag&#038;stag=q&#038;vid=102">t2</a>'
    '<a href="https://kkzz.kr/?mode=list&#038;board_page=2&#038;stag=q">2</a>'
    '<a href="https://kkzz.kr/?mode=list&#038;board_page=3&#038;stag=q">3</a>'
)
# post pages repeat every clip (desktop + mobile markup)
KKZZ_POST_HTML = {
    '101': '<video src="https://imgur.com/AbC.mp4"></video>'
           '<video src="https://imgur.com/AbC.mp4"></video>'
           '<video src="https://i.imgur.com/dEf.mp4"></video>',
    '102': '<video src="https://imgur.com/gHi.mp4"></video>',
}


def fake_kkzz_http(list_html):
    def get(url, timeout=60, retries=3, headers=None, cookies=None):
        vid = re.search(r'vid=(\d+)', url)
        if vid:
            return KKZZ_POST_HTML.get(vid.group(1), '')
        return list_html
    return get


def test_fetch_page_kkzz_extracts_and_normalizes_imgur(monkeypatch):
    monkeypatch.setattr(site_kkzz, 'http_get_text', fake_kkzz_http(KKZZ_LIST_HTML))
    posts, cursor = scrape.fetch_page_kkzz('ignored', 'q')
    assert [p['url'] for p in posts] == [
        'https://i.imgur.com/AbC.mp4',   # rewritten off imgur.com, deduped
        'https://i.imgur.com/dEf.mp4',
        'https://i.imgur.com/gHi.mp4',
    ]
    assert [p['kkzz_vid'] for p in posts] == ['101', '101', '102']
    assert cursor == 2  # pagination bar links page 3, so page 1 isn't last


def test_fetch_page_kkzz_stops_on_last_page(monkeypatch):
    # on the last page the bar links no higher page number
    last_page_html = KKZZ_LIST_HTML.replace('board_page=3', 'board_page=1')
    monkeypatch.setattr(site_kkzz, 'http_get_text', fake_kkzz_http(last_page_html))
    posts, cursor = scrape.fetch_page_kkzz('ignored', 'q', cursor=2)
    assert posts and cursor is None


def test_fetch_page_kkzz_empty_page_ends_pagination(monkeypatch):
    monkeypatch.setattr(site_kkzz, 'http_get_text', fake_kkzz_http('<html>no hits</html>'))
    assert scrape.fetch_page_kkzz('ignored', 'q') == ([], None)


def test_kkzz_list_url_search_and_bare():
    url = site_kkzz._kkzz_list_url('슈화', 2)
    assert 'board_page=2' in url and 'stag=%EC%8A%88%ED%99%94' in url
    assert 'search_field=fn_tag' in url
    bare = site_kkzz._kkzz_list_url('', 1)
    assert 'stag' not in bare and 'board_page=1' in bare


def test_resolve_one_passes_direct_media_through():
    # no redgifs token, no yt-dlp: a direct file URL must survive untouched
    url = 'https://i.imgur.com/AbC.mp4'
    assert scrape.resolve_one(url, 'mp4', token=None, ytdlp_available=False) == url


def test_resolve_direct_urls_direct_media_needs_no_ytdlp(monkeypatch):
    monkeypatch.setattr(shutil, 'which', lambda name: None)  # no yt-dlp at all
    monkeypatch.setattr(scrape, '_redgifs_token', lambda: None)
    assert scrape.resolve_direct_urls(['https://i.imgur.com/a.mp4'], fmt='mp4', jobs=1) \
        == ['https://i.imgur.com/a.mp4']


def test_cmd_scrape_kkzz_skips_reddit_solver(monkeypatch, tmp_path):
    def solver_should_not_run(*a, **k):
        raise AssertionError('reddit solver ran for --source kkzz')
    monkeypatch.setattr(scrape.solver, 'authenticate', solver_should_not_run)
    seen = {}

    def fake_scrape(subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
                    source='reddit', flaresolverr=None):
        seen.update(source=source, cookies=cookies)
        return ['https://i.imgur.com/a.mp4']

    monkeypatch.setattr(scrape, 'scrape', fake_scrape)
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs: [(u, u) for u in urls])
    scrape.cmd_scrape(scrape_args(tmp_path, source='kkzz', solver='auto'))
    assert seen == {'source': 'kkzz', 'cookies': None}

    playlists = list(tmp_path.glob('*.m3u'))
    assert len(playlists) == 1 and 'kkzz' in playlists[0].name


# -------------------------------------------------------------- kgirls.net

KGIRLS_LIST_HTML = (
    '<a href="/mgall/501?_filter=search&amp;page=1">post</a>'
    '<a href="/mgall/501?_filter=search&amp;page=1">dup link</a>'
    '<a href="https://www.kgirls.net/mgall/502?page=1">post2</a>'
    '<a href="/index.php?act=dispMemberSignUpForm&amp;page=1">signup nav</a>'
)
KGIRLS_POST_HTML = {
    '501': '<video src="/files/attach/images/1/a.mp4" poster="/files/attach/1/a.jpg">'
           '</video><video src="/files/attach/images/1/a.mp4"></video>'   # repeat
           '<video src="/files/attach/images/1/b.webm"></video>',
    '502': '<video src="/files/attach/images/2/c.mp4"></video>',
}


def fake_kgirls_get(list_html):
    """Stand in for scrape._kgirls_get: post id -> post html, else list html."""
    def get(url, flaresolverr, allow_direct=True):
        m = re.search(r'/mgall/(\d+)', url)
        if m:
            return KGIRLS_POST_HTML.get(m.group(1), '')
        return list_html
    return get


def test_fetch_page_kgirls_extracts_absolute_media(monkeypatch):
    monkeypatch.setattr(site_kgirls, '_kgirls_get', fake_kgirls_get(KGIRLS_LIST_HTML))
    posts, cursor = scrape.fetch_page_kgirls('ignored', 'q', flaresolverr='http://fs/v1')
    assert [p['url'] for p in posts] == [
        'https://www.kgirls.net/files/attach/images/1/a.mp4',   # deduped within post
        'https://www.kgirls.net/files/attach/images/1/b.webm',
        'https://www.kgirls.net/files/attach/images/2/c.mp4',
    ]
    assert [p['kgirls_vid'] for p in posts] == ['501', '501', '502']
    assert cursor == 2  # non-empty page -> keep paginating


def test_fetch_page_kgirls_empty_page_ends_pagination(monkeypatch):
    monkeypatch.setattr(site_kgirls, '_kgirls_get', fake_kgirls_get('<html>no results</html>'))
    assert scrape.fetch_page_kgirls('ignored', 'q', cursor=99,
                                    flaresolverr='http://fs/v1') == ([], None)


def test_kgirls_list_url_search_and_bare():
    url = site_kgirls._kgirls_list_url('슈화', 2)
    assert url.startswith('https://www.kgirls.net/mgall?')
    assert 'page=2' in url and 'search_keyword=%EC%8A%88%ED%99%94' in url
    assert 'search_target=title_content' in url
    bare = site_kgirls._kgirls_list_url('', 1)
    assert 'search_keyword' not in bare and 'page=1' in bare


def test_kgirls_get_uses_direct_then_falls_back_to_flaresolverr(monkeypatch):
    calls = []
    # direct fetch returns a Cloudflare interstitial -> must fall back
    monkeypatch.setattr(site_kgirls, 'http_get_text',
                        lambda url, retries=3: '<title>Just a moment...</title>')
    monkeypatch.setattr(site_kgirls, 'flaresolverr_get_text',
                        lambda ep, url: calls.append((ep, url)) or '<real/>')
    html = scrape._kgirls_get('https://www.kgirls.net/mgall/1', 'http://fs/v1')
    assert html == '<real/>' and calls == [('http://fs/v1', 'https://www.kgirls.net/mgall/1')]


def test_kgirls_get_direct_success_skips_flaresolverr(monkeypatch):
    monkeypatch.setattr(site_kgirls, 'http_get_text', lambda url, retries=3: '<video/>')
    monkeypatch.setattr(site_kgirls, 'flaresolverr_get_text',
                        lambda ep, url: pytest.fail('FlareSolverr used for a clean direct fetch'))
    assert scrape._kgirls_get('https://www.kgirls.net/mgall/1', 'http://fs/v1') == '<video/>'


def test_kgirls_get_list_page_requires_flaresolverr():
    # allow_direct=False (list page) with no endpoint configured -> clear error
    with pytest.raises(RuntimeError, match='FlareSolverr'):
        scrape._kgirls_get('https://www.kgirls.net/mgall?page=1', None, allow_direct=False)


def test_flaresolverr_get_text_posts_and_unwraps(monkeypatch):
    seen = {}

    class FakeResp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return json.dumps(
                {'status': 'ok', 'solution': {'response': '<html>ok</html>'}}).encode()

    def fake_urlopen(req, timeout=None):
        seen['url'] = req.full_url
        seen['payload'] = json.loads(req.data)
        return FakeResp()

    monkeypatch.setattr(scrape.urllib.request, 'urlopen', fake_urlopen)
    html = scrape.flaresolverr_get_text('http://fs:8191/v1', 'https://www.kgirls.net/x')
    assert html == '<html>ok</html>'
    assert seen['url'] == 'http://fs:8191/v1'
    assert seen['payload']['cmd'] == 'request.get'
    assert seen['payload']['url'] == 'https://www.kgirls.net/x'


def test_flaresolverr_get_text_raises_on_error_status(monkeypatch):
    class FakeResp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return json.dumps({'status': 'error', 'message': 'boom'}).encode()
    monkeypatch.setattr(scrape.urllib.request, 'urlopen', lambda req, timeout=None: FakeResp())
    with pytest.raises(RuntimeError, match='boom'):
        scrape.flaresolverr_get_text('http://fs/v1', 'https://www.kgirls.net/x')


def test_cmd_scrape_kgirls_threads_flaresolverr(monkeypatch, tmp_path):
    seen = {}

    def fake_scrape(subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
                    source='reddit', flaresolverr=None):
        seen.update(source=source, cookies=cookies, flaresolverr=flaresolverr)
        return ['https://www.kgirls.net/files/attach/a.mp4']

    monkeypatch.setattr(scrape, 'scrape', fake_scrape)
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs: [(u, u) for u in urls])
    scrape.cmd_scrape(scrape_args(tmp_path, source='kgirls', flaresolverr='http://fs/v1'))
    assert seen == {'source': 'kgirls', 'cookies': None, 'flaresolverr': 'http://fs/v1'}
    playlists = list(tmp_path.glob('*.m3u'))
    assert len(playlists) == 1 and 'kgirls' in playlists[0].name


# ------------------------------------------- term translation / multi-source

def test_parse_sources_single_comma_list_and_dedupe():
    assert scrape.parse_sources('reddit') == ['reddit']
    assert scrape.parse_sources('kkzz,kgirls') == ['kkzz', 'kgirls']
    assert scrape.parse_sources('reddit, KKZZ , reddit') == ['reddit', 'kkzz']


def test_parse_sources_all_and_invalid():
    assert scrape.parse_sources('all') == sorted(scrape.SOURCES)
    with pytest.raises(argparse.ArgumentTypeError, match="unknown source 'myspace'"):
        scrape.parse_sources('reddit,myspace')
    with pytest.raises(argparse.ArgumentTypeError, match='no source'):
        scrape.parse_sources(' , ')


def test_split_limit_even_and_remainder():
    assert scrape._split_limit(12, 3) == [4, 4, 4]
    assert scrape._split_limit(10, 3) == [4, 3, 3]
    assert scrape._split_limit(2, 3) == [1, 1, 0]


def test_term_for_source_translates_korean_boards_only(monkeypatch):
    calls = []
    monkeypatch.setattr(ctranslate, 'translate_term',
                        lambda term, lang: calls.append((term, lang)) or '슈화')
    cache = {}
    assert scrape.term_for_source('reddit', 'shuhua', cache) == 'shuhua'
    assert scrape.term_for_source('kkzz', 'shuhua', cache) == '슈화'
    assert scrape.term_for_source('kgirls', 'shuhua', cache) == '슈화'
    assert calls == [('shuhua', 'ko')]   # one request, cached across sources


def test_term_for_source_passes_hangul_empty_and_disabled_through(monkeypatch):
    monkeypatch.setattr(ctranslate, 'translate_term',
                        lambda term, lang: pytest.fail('translated needlessly'))
    assert scrape.term_for_source('kkzz', '슈화', {}) == '슈화'
    assert scrape.term_for_source('kkzz', '', {}) == ''
    assert scrape.term_for_source('kkzz', 'shuhua', {}, translate=False) == 'shuhua'


def test_term_for_source_falls_back_when_translation_fails(monkeypatch):
    def boom(term, lang):
        raise scrape.HTTPStatusError(429)
    monkeypatch.setattr(ctranslate, 'translate_term', boom)
    cache = {}
    assert scrape.term_for_source('kkzz', 'shuhua', cache) == 'shuhua'
    # the failure is cached too: the next Korean source must not retry
    monkeypatch.setattr(ctranslate, 'translate_term',
                        lambda term, lang: pytest.fail('failure was not cached'))
    assert scrape.term_for_source('kgirls', 'shuhua', cache) == 'shuhua'


def test_split_term_alternatives():
    assert scrape.split_term('iroha|이로하') == ['iroha', '이로하']
    assert scrape.split_term(' iroha | 이로하 ') == ['iroha', '이로하']
    assert scrape.split_term('iroha') == ['iroha']
    assert scrape.split_term('') == []


def test_term_for_source_pipe_picks_per_script_alternative(monkeypatch):
    monkeypatch.setattr(ctranslate, 'translate_term',
                        lambda term, lang: pytest.fail('translated needlessly'))
    cache = {}
    assert scrape.term_for_source('reddit', 'iroha|이로하', cache) == 'iroha'
    assert scrape.term_for_source('kkzz', 'iroha|이로하', cache) == '이로하'
    # order doesn't matter, only the script does
    assert scrape.term_for_source('kgirls', '이로하|iroha', cache) == '이로하'
    assert scrape.term_for_source('reddit', '이로하|iroha', cache) == 'iroha'


def test_term_for_source_pipe_falls_back_to_first_alternative(monkeypatch):
    calls = []
    monkeypatch.setattr(ctranslate, 'translate_term',
                        lambda term, lang: calls.append((term, lang)) or '이로하')
    # no hangul alternative for a hangul board: the first one gets translated
    assert scrape.term_for_source('kkzz', 'iroha|wonhee', {}) == '이로하'
    assert calls == [('iroha', 'ko')]
    # no non-hangul alternative for reddit: the first one passes through
    assert scrape.term_for_source('reddit', '이로하|원희', {}) == '이로하'


def test_translate_term_unwraps_google_segments(monkeypatch):
    seen = {}

    def fake_json(url, timeout=60, retries=3, headers=None, cookies=None):
        seen['url'] = url
        return [[['슈화 ', 'shuhua ', None], [None], ['직캠', 'fancam']], None, 'en']

    monkeypatch.setattr(ctranslate, 'http_get_json', fake_json)
    assert scrape.translate_term('shuhua fancam', 'ko') == '슈화 직캠'
    assert 'tl=ko' in seen['url'] and 'q=shuhua+fancam' in seen['url']


def test_cmd_scrape_multi_source_translates_and_splits_limit(monkeypatch, tmp_path):
    calls = []

    def fake_scrape(subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
                    source='reddit', flaresolverr=None):
        calls.append((source, search_term, limit))
        return [f'https://example.com/{source}/{i}.mp4' for i in range(limit)]

    monkeypatch.setattr(scrape, 'scrape', fake_scrape)
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs: [(u, u) for u in urls])
    monkeypatch.setattr(ctranslate, 'translate_term', lambda term, lang: '슈화')
    scrape.cmd_scrape(scrape_args(tmp_path, terms=['shuhua'], limit=10,
                                  source='reddit,kkzz,kgirls', no_translate=False))
    # reddit keeps the English term; the Korean boards search the translation
    assert calls == [('reddit', 'shuhua', 4), ('kkzz', '슈화', 3), ('kgirls', '슈화', 3)]
    playlists = list(tmp_path.glob('*.m3u'))
    assert len(playlists) == 1
    assert playlists[0].read_text(encoding='utf-8').count('https://') == 10


def test_cmd_scrape_source_shortfall_rolls_to_next_source(monkeypatch, tmp_path):
    calls = []

    def fake_scrape(subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
                    source='reddit', flaresolverr=None):
        calls.append((source, limit))
        if source == 'kkzz':
            return []   # dry source: its share rolls over to kgirls
        return [f'https://example.com/{source}/{i}.mp4' for i in range(limit)]

    monkeypatch.setattr(scrape, 'scrape', fake_scrape)
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs: [(u, u) for u in urls])
    scrape.cmd_scrape(scrape_args(tmp_path, limit=10, source='kkzz,kgirls'))
    assert calls == [('kkzz', 5), ('kgirls', 10)]


def test_scrape_live_source_continues_until_live_limit(monkeypatch):
    pages = [
        [{'url': 'https://redgifs.com/watch/a'}, {'url': 'https://redgifs.com/watch/b'}],
        [{'url': 'https://redgifs.com/watch/c'}, {'url': 'https://redgifs.com/watch/d'}],
        [{'url': 'https://redgifs.com/watch/e'}],
    ]
    resolved = {
        'https://redgifs.com/watch/a': [],
        'https://redgifs.com/watch/b': [('https://redgifs.com/watch/b', 'https://media/b.mp4')],
        'https://redgifs.com/watch/c': [],
        'https://redgifs.com/watch/d': [('https://redgifs.com/watch/d', 'https://media/d.mp4')],
        'https://redgifs.com/watch/e': [('https://redgifs.com/watch/e', 'https://media/e.mp4')],
    }
    batches = []

    def fake_resolve_url_pairs(urls, fmt, jobs, token=None, ytdlp_available=None):
        batches.append(urls)
        pairs = []
        for url in urls:
            pairs.extend(resolved[url])
        return pairs

    monkeypatch.setattr(scrape, '_redgifs_token', lambda: 'token-123')
    monkeypatch.setattr(shutil, 'which', lambda name: 'yt-dlp')
    monkeypatch.setattr(scrape, 'resolve_url_pairs', fake_resolve_url_pairs)
    monkeypatch.setattr(site_reddit, 'PAGE_SIZE', 2)

    direct, source, candidates = scrape.scrape_live_source(
        fake_fetcher(pages), 'x', 'q', limit=3, fmt='mp4', jobs=2)

    assert direct == ['https://media/b.mp4', 'https://media/d.mp4', 'https://media/e.mp4']
    assert source == [
        'https://redgifs.com/watch/b',
        'https://redgifs.com/watch/d',
        'https://redgifs.com/watch/e',
    ]
    assert candidates == 5
    assert batches == [
        ['https://redgifs.com/watch/a', 'https://redgifs.com/watch/b'],
        ['https://redgifs.com/watch/c', 'https://redgifs.com/watch/d'],
        ['https://redgifs.com/watch/e'],
    ]


def test_scrape_live_source_stops_after_gfycat_cutoff(monkeypatch):
    pages = [[
        {'url': 'https://redgifs.com/watch/a'},
        {'url': 'https://gfycat.com/shamefuldeardinosaur'},
        {'url': 'https://redgifs.com/watch/aftercutoff'},
    ], [
        {'url': 'https://redgifs.com/watch/nextpage'},
    ]]

    monkeypatch.setattr(scrape, '_redgifs_token', lambda: 'token-123')
    monkeypatch.setattr(shutil, 'which', lambda name: 'yt-dlp')
    monkeypatch.setattr(site_reddit, 'PAGE_SIZE', 3)
    monkeypatch.setattr(
        scrape,
        'resolve_url_pairs',
        lambda urls, fmt, jobs, token=None, ytdlp_available=None: [
            (url, 'https://media/a.mp4') for url in urls
        ],
    )

    direct, source, candidates = scrape.scrape_live_source(
        fake_fetcher(pages), 'x', 'q', limit=10, fmt='mp4', jobs=2)

    assert direct == ['https://media/a.mp4']
    assert source == ['https://redgifs.com/watch/a']
    assert candidates == 1


def test_scrape_live_source_honors_manual_stop_after_batch(monkeypatch):
    pages = [
        [{'url': 'https://redgifs.com/watch/a'}],
        [{'url': 'https://redgifs.com/watch/b'}],
    ]
    checks = iter([False, True])

    monkeypatch.setattr(scrape, '_redgifs_token', lambda: 'token-123')
    monkeypatch.setattr(shutil, 'which', lambda name: 'yt-dlp')
    monkeypatch.setattr(site_reddit, 'PAGE_SIZE', 1)
    monkeypatch.setattr(
        scrape,
        'resolve_url_pairs',
        lambda urls, fmt, jobs, token=None, ytdlp_available=None: [
            (url, 'https://media/a.mp4') for url in urls
        ],
    )

    direct, source, candidates = scrape.scrape_live_source(
        fake_fetcher(pages), 'x', 'q', limit=10, fmt='mp4', jobs=2,
        stop_requested=lambda: next(checks, True))

    assert direct == ['https://media/a.mp4']
    assert source == ['https://redgifs.com/watch/a']
    assert candidates == 1


def test_load_cookies_from_txt_filters_domain(tmp_path):
    jar = tmp_path / 'cookies.txt'
    jar.write_text(
        '# Netscape HTTP Cookie File\n'
        '.reddit.com\tTRUE\t/\tTRUE\t9999999999\ttoken_v2\tSECRET\n'
        '.reddit.com\tTRUE\t/\tFALSE\t9999999999\tloid\tLID\n'
        '.youtube.com\tTRUE\t/\tTRUE\t9999999999\tSID\tNOPE\n',
        encoding='utf-8')
    cookies = utils.load_cookies(str(jar), domain='reddit.com')
    assert cookies == {'token_v2': 'SECRET', 'loid': 'LID'}  # youtube filtered out


def test_load_cookies_errors_when_empty(tmp_path):
    jar = tmp_path / 'cookies.txt'
    jar.write_text('# Netscape HTTP Cookie File\n', encoding='utf-8')
    with pytest.raises(SystemExit, match='no reddit.com cookies'):
        utils.load_cookies(str(jar))


def test_http_get_json_forwards_cookies(monkeypatch):
    seen = {}

    class FakeResp:
        status_code = 200
        def json(self):
            return {'ok': True}

    def fake_get(url, impersonate, timeout, headers, cookies):
        seen['cookies'] = cookies
        return FakeResp()

    import types
    fake_creq = types.SimpleNamespace(get=fake_get)
    monkeypatch.setitem(sys.modules, 'curl_cffi',
                        types.SimpleNamespace(requests=fake_creq))
    monkeypatch.setitem(sys.modules, 'curl_cffi.requests', fake_creq)

    assert scrape.http_get_json('https://x', cookies={'token_v2': 'S'}) == {'ok': True}
    assert seen['cookies'] == {'token_v2': 'S'}


def test_cmd_scrape_scopes_cookies_to_reddit_only(monkeypatch, tmp_path):
    """Cookies reach the reddit fetcher but never redgifs/other hosts."""
    captured = {}

    def fake_scrape(subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
                    source='reddit', flaresolverr=None):
        captured['cookies'] = cookies
        return ['https://redgifs.com/watch/a']

    monkeypatch.setattr(scrape, 'scrape', fake_scrape)
    monkeypatch.setattr(scrape, 'load_cookies', lambda value: {'token_v2': 'S'})
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs: [(urls[0], 'https://media/a.mp4')])

    scrape.cmd_scrape(scrape_args(tmp_path, cookies='firefox'))
    assert captured['cookies'] == {'token_v2': 'S'}


def test_scrape_binds_cookies_only_to_reddit_fetcher(monkeypatch):
    """The reddit source carries cookies; the archive fetcher stays bare."""
    seen = {}

    def fake_scrape_source(fetch, subreddit, search_term, limit, max_pages,
                           stop_requested, on_url, skip_urls=None):
        import functools
        seen['is_partial'] = isinstance(fetch, functools.partial)
        seen['keywords'] = getattr(fetch, 'keywords', None)
        return ['https://redgifs.com/watch/a']

    monkeypatch.setattr(scrape, 'scrape_source', fake_scrape_source)
    scrape.scrape('sub', 'q', 10, cookies={'token_v2': 'S'})
    assert seen['is_partial'] and seen['keywords'] == {'cookies': {'token_v2': 'S'}}


# --------------------------------------------------------- challenge solver

CHALLENGE_HTML = (
    '<script nonce="x">document.addEventListener("DOMContentLoaded",'
    'async function(){var e=document.forms[0];'
    'e.elements.namedItem("solution").value=await(async e=>e+e)("dead42beef");'
    'e.requestSubmit()},{once:!0});</script>'
    '<form action="/r/x/search/"><input name="solution"/>'
    '<input name="token" value="abc123def456"/></form>'
)


def test_solver_python_fallback_doubles_seed():
    assert solver.compute_solution(CHALLENGE_HTML, "", method="python") == "dead42beefdead42beef"


def test_solver_python_fallback_errors_on_shape_change():
    with pytest.raises(RuntimeError, match="challenge shape changed"):
        solver.compute_solution('<script>document.forms[0]</script>', "", method="python")


@pytest.mark.skipif(not solver.deno_available(), reason="deno not installed")
def test_solver_deno_executes_challenge_script():
    # exercises the real DOM shim: solution is the seed run through the script
    assert solver.compute_solution(CHALLENGE_HTML, "", method="deno") == "dead42beefdead42beef"


def test_fetch_page_reddit_sends_xhr_headers_and_cookies(monkeypatch):
    seen = {}

    def fake_get(url, headers=None, cookies=None):
        seen.update(url=url, headers=headers, cookies=cookies)
        return {"data": {"children": [], "after": None}}

    monkeypatch.setattr(site_reddit, "http_get_json", fake_get)
    scrape.fetch_page_reddit("kpopfap", "shuhua", cookies={"token_v2": "X"})
    assert "www.reddit.com" in seen["url"]
    assert seen["headers"]["Sec-Fetch-Site"] == "same-origin"
    assert seen["cookies"] == {"token_v2": "X"}


def test_reddit_cookies_uses_solver_by_default(monkeypatch, tmp_path):
    monkeypatch.setattr(scrape.solver, "authenticate",
                        lambda sub, term, method: {"token_v2": "SOLVED"})
    monkeypatch.setattr(scrape.solver, "deno_available", lambda: True)
    jar = scrape._reddit_cookies(scrape_args(tmp_path, solver="auto"), "shuhua")
    assert jar == {"token_v2": "SOLVED"}


def test_reddit_cookies_off_skips_solver(monkeypatch, tmp_path):
    monkeypatch.setattr(scrape.solver, "authenticate",
                        lambda *a: pytest.fail("solver must not run with --solver off"))
    assert scrape._reddit_cookies(scrape_args(tmp_path, solver="off"), "q") is None


def test_reddit_cookies_explicit_cookies_win_over_solver(monkeypatch, tmp_path):
    monkeypatch.setattr(scrape, "load_cookies", lambda v: {"token_v2": "BROWSER"})
    monkeypatch.setattr(scrape.solver, "authenticate",
                        lambda *a: pytest.fail("solver must not run when --cookies given"))
    jar = scrape._reddit_cookies(scrape_args(tmp_path, cookies="firefox", solver="auto"), "q")
    assert jar == {"token_v2": "BROWSER"}


def test_reddit_cookies_solver_failure_falls_through(monkeypatch, tmp_path):
    def boom(sub, term, method):
        raise RuntimeError("deno exploded")
    monkeypatch.setattr(scrape.solver, "authenticate", boom)
    assert scrape._reddit_cookies(scrape_args(tmp_path, solver="auto"), "q") is None


def test_retryable_classification():
    assert scrape._retryable(scrape.HTTPStatusError(500))
    assert scrape._retryable(scrape.HTTPStatusError(429))
    assert scrape._retryable(RuntimeError('timeout'))   # no code attr
    assert not scrape._retryable(scrape.HTTPStatusError(403))
    assert not scrape._retryable(scrape.HTTPStatusError(404))


def test_resolve_one_redgifs_uses_bearer_token(monkeypatch):
    seen = {}

    def fake_http_get_json(url, timeout=60, retries=3, headers=None):
        seen['url'] = url
        seen['headers'] = headers
        return {'gif': {'urls': {'hd': 'https://media.redgifs.com/AccurateWorldlyGoose.mp4'}}}

    def no_ytdlp(*args, **kwargs):
        raise AssertionError('yt-dlp fallback should not run')

    monkeypatch.setattr(scrape, 'http_get_json', fake_http_get_json)
    monkeypatch.setattr(subprocess, 'run', no_ytdlp)

    direct = scrape.resolve_one(
        'https://www.redgifs.com/watch/AccurateWorldlyGoose',
        'mp4',
        'token-123',
    )

    assert direct == 'https://media.redgifs.com/AccurateWorldlyGoose.mp4'
    assert seen == {
        'url': f'{scrape.REDGIFS_API}/gifs/accurateworldlygoose',
        'headers': {'Authorization': 'Bearer token-123'},
    }


def test_resolve_direct_urls_dedupes_direct_urls_in_source_order(monkeypatch):
    source = [
        'https://example.com/page-1',
        'https://example.com/dead',
        'https://example.com/page-2',
        'https://example.com/page-3',
    ]
    resolved = {
        'https://example.com/page-1': 'https://cdn.example.com/a.mp4',
        'https://example.com/dead': None,
        'https://example.com/page-2': 'https://cdn.example.com/b.mp4',
        'https://example.com/page-3': 'https://cdn.example.com/a.mp4',
    }

    monkeypatch.setattr(shutil, 'which', lambda name: 'yt-dlp')
    monkeypatch.setattr(
        scrape,
        'resolve_one',
        lambda url, fmt, token, ytdlp_available=True: resolved[url],
    )

    assert scrape.resolve_direct_urls(source, fmt='mp4', jobs=2) == [
        'https://cdn.example.com/a.mp4',
        'https://cdn.example.com/b.mp4',
    ]


def test_resolve_direct_urls_all_redgifs_can_skip_ytdlp(monkeypatch):
    source = ['https://redgifs.com/watch/a', 'https://redgifs.com/watch/b']
    calls = []

    def fake_resolve(url, fmt, token, ytdlp_available=True):
        calls.append((url, fmt, token, ytdlp_available))
        return url.replace('https://redgifs.com/watch/', 'https://media.redgifs.com/') + '.mp4'

    monkeypatch.setattr(shutil, 'which', lambda name: None)
    monkeypatch.setattr(scrape, '_redgifs_token', lambda: 'token-123')
    monkeypatch.setattr(scrape, 'resolve_one', fake_resolve)

    assert scrape.resolve_direct_urls(source, fmt='mp4', jobs=2) == [
        'https://media.redgifs.com/a.mp4',
        'https://media.redgifs.com/b.mp4',
    ]
    assert calls
    assert all(call[2:] == ('token-123', False) for call in calls)


def test_resolve_direct_urls_requires_ytdlp_for_unhandled_urls(monkeypatch):
    monkeypatch.setattr(shutil, 'which', lambda name: None)
    monkeypatch.setattr(scrape, '_redgifs_token', lambda: 'token-123')

    with pytest.raises(SystemExit, match='yt-dlp not found'):
        scrape.resolve_direct_urls(['https://streamable.com/abc'], fmt='mp4', jobs=1)


def scrape_args(tmp_path, **overrides):
    defaults = dict(
        download=None,
        terms=['query'],
        term=None,
        subreddit='x',
        limit=10,
        playlist_dir=str(tmp_path),
        format='mp4',
        jobs=4,
        output_dir=None,
        play=False,
        grid=False,
        grid_mode='3x1',
        no_resolve=False,
        limit_mode='posts',
        max_pages=None,
        cookies=None,
        solver='off',   # unit tests never hit the network for the challenge
        source='reddit',
        flaresolverr=None,
        no_translate=True,   # ...nor for the translate endpoint
        new_only=False,
        history=False,       # tests opt in with an explicit tmp db
        db=None,
        download_archive=None,
        output_template=None,
    )
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def test_cmd_scrape_writes_resolved_playlist(monkeypatch, tmp_path):
    page_urls = ['https://redgifs.com/watch/a', 'https://streamable.com/b']
    direct_urls = ['https://media.redgifs.com/A.mp4', 'https://cdn.example.com/B.mp4']
    seen = {}

    def fake_resolve_pairs(urls, fmt, jobs):
        seen['resolve'] = (urls, fmt, jobs)
        return list(zip(urls, direct_urls, strict=True))

    monkeypatch.setattr(
        scrape, 'scrape',
        lambda subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
        source='reddit', flaresolverr=None: page_urls,
    )
    monkeypatch.setattr(scrape, 'resolve_url_pairs', fake_resolve_pairs)

    scrape.cmd_scrape(scrape_args(tmp_path))

    playlists = list(tmp_path.glob('*.m3u'))
    assert len(playlists) == 1
    assert playlists[0].read_text(encoding='utf-8').splitlines() == direct_urls
    assert seen['resolve'] == (page_urls, 'mp4', 4)


def test_cmd_scrape_no_resolve_writes_page_urls(monkeypatch, tmp_path):
    page_urls = ['https://redgifs.com/watch/a', 'https://streamable.com/b']

    monkeypatch.setattr(
        scrape, 'scrape',
        lambda subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
        source='reddit', flaresolverr=None: page_urls,
    )
    monkeypatch.setattr(
        scrape,
        'resolve_url_pairs',
        lambda urls, fmt, jobs: pytest.fail('resolver should not run in --no-resolve mode'),
    )

    scrape.cmd_scrape(scrape_args(tmp_path, no_resolve=True))

    playlists = list(tmp_path.glob('*.m3u'))
    assert len(playlists) == 1
    assert playlists[0].read_text(encoding='utf-8').splitlines() == page_urls


def test_cmd_scrape_posts_mode_max_pages_zero_means_uncapped(monkeypatch, tmp_path):
    page_urls = ['https://redgifs.com/watch/a']
    seen = {}

    def fake_scrape(subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
                    source='reddit', flaresolverr=None):
        seen['max_pages'] = max_pages
        return page_urls

    monkeypatch.setattr(scrape, 'scrape', fake_scrape)
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs: [(urls[0], 'https://media/a.mp4')])

    scrape.cmd_scrape(scrape_args(tmp_path, max_pages=0))

    assert seen['max_pages'] is None


def test_cmd_scrape_live_mode_writes_live_direct_urls(monkeypatch, tmp_path):
    direct_urls = ['https://media/a.mp4', 'https://media/b.mp4']
    source_urls = ['https://redgifs.com/watch/a', 'https://redgifs.com/watch/b']
    seen = {}

    def fake_scrape_live(subreddit, search_term, limit, fmt, jobs, max_pages=None,
                         source='reddit', on_direct=None, cookies=None, flaresolverr=None):
        seen['call'] = (subreddit, search_term, limit, fmt, jobs, max_pages)
        if on_direct:
            for url in direct_urls:
                on_direct(url)
        return direct_urls, source_urls, 5

    monkeypatch.setattr(scrape, 'scrape_live', fake_scrape_live)
    monkeypatch.setattr(
        scrape,
        'resolve_url_pairs',
        lambda urls, fmt, jobs: pytest.fail('posts-mode resolver should not run'),
    )

    scrape.cmd_scrape(scrape_args(tmp_path, limit=2, limit_mode='live'))

    playlists = list(tmp_path.glob('*.m3u'))
    assert len(playlists) == 1
    assert playlists[0].read_text(encoding='utf-8').splitlines() == direct_urls
    assert seen['call'] == ('x', 'query', 2, 'mp4', 4, None)


def test_cmd_scrape_live_streams_playlist_before_error(monkeypatch, tmp_path):
    def interrupted_scrape_live(subreddit, search_term, limit, fmt, jobs, max_pages=None,
                                source='reddit', on_direct=None, cookies=None,
                                flaresolverr=None):
        on_direct('https://media/a.mp4')
        raise RuntimeError('interrupted')

    monkeypatch.setattr(scrape, 'scrape_live', interrupted_scrape_live)

    with pytest.raises(RuntimeError, match='interrupted'):
        scrape.cmd_scrape(scrape_args(tmp_path, limit_mode='live'))

    playlists = list(tmp_path.glob('*.m3u'))
    assert len(playlists) == 1
    assert playlists[0].read_text(encoding='utf-8').splitlines() == ['https://media/a.mp4']


def test_cmd_scrape_live_mode_rejects_no_resolve(tmp_path):
    with pytest.raises(SystemExit, match='requires direct URL resolution'):
        scrape.cmd_scrape(scrape_args(tmp_path, limit_mode='live', no_resolve=True))


def test_read_m3u_tolerates_utf8_bom(tmp_path):
    m3u = tmp_path / 'bom.m3u'
    m3u.write_bytes(b'\xef\xbb\xbfhttps://cdn.example.com/a.mp4\n')
    assert media.read_m3u(str(m3u)) == ['https://cdn.example.com/a.mp4']


def test_gather_append_entries_merges_and_filters(tmp_path, monkeypatch):
    folder = tmp_path / 'folder'
    folder.mkdir()
    (folder / 'a.mp4').write_bytes(b'x')
    (folder / 'b.jpg').write_bytes(b'x')
    m3u = tmp_path / 'old.m3u'
    m3u.write_text('https://cdn.example.com/old.mp4\n', encoding='utf-8')

    entries = scrape.gather_append_entries([str(m3u), str(folder)], 'videos')
    assert entries == ['https://cdn.example.com/old.mp4', str(folder / 'a.mp4')]

    # orientation filtering probes only local files; URLs pass through
    seen = {}

    def fake_filter(files, want_portrait, db_path=None):
        seen['files'] = files
        return []

    monkeypatch.setattr(media_db, 'filter_orientation', fake_filter)
    entries = scrape.gather_append_entries([str(m3u), str(folder)], 'videos',
                                           portrait=True)
    assert seen['files'] == [str(folder / 'a.mp4')]
    assert entries == ['https://cdn.example.com/old.mp4']


def test_cmd_scrape_append_builds_combined_playlist(monkeypatch, tmp_path):
    monkeypatch.setattr(scrape, 'scrape',
                        lambda *a, **k: ['https://redgifs.com/watch/a'])
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs:
                        [(urls[0], 'https://media.redgifs.com/A.mp4')])
    launched = {}
    monkeypatch.setattr(scrape, 'launch_detached',
                        lambda cmd: launched.update({'cmd': cmd}))

    folder = tmp_path / 'local'
    folder.mkdir()
    (folder / 'clip.mp4').write_bytes(b'x')
    old = tmp_path / 'playlists'
    old.mkdir()
    old_m3u = old / 'old.m3u'
    # the second entry collides with the scrape result: deduplicated
    old_m3u.write_text('https://cdn.example.com/old.mp4\n'
                       'https://media.redgifs.com/A.mp4\n', encoding='utf-8')

    scrape.cmd_scrape(scrape_args(tmp_path, grid='3x1', terms=['iroha'],
                                  append=[str(old_m3u), str(folder)]))

    combined = [p for p in tmp_path.glob('*_combined_*.m3u')]
    assert len(combined) == 1
    assert combined[0].read_text(encoding='utf-8').splitlines() == [
        '#EXTM3U',
        'https://cdn.example.com/old.mp4',
        'https://media.redgifs.com/A.mp4',
        str(folder / 'clip.mp4'),
    ]
    # the scrape-only playlist is still written on its own
    scrape_only = [p for p in tmp_path.glob('*_scrape_*.m3u')]
    assert len(scrape_only) == 1
    assert scrape_only[0].read_text(encoding='utf-8').splitlines() == [
        'https://media.redgifs.com/A.mp4']
    # ...but the grid opens the combined playlist
    assert str(combined[0]) in launched['cmd']


def test_cmd_scrape_grid_layout_inline_and_term_flag(monkeypatch, tmp_path):
    seen = {}
    launched = {}

    def fake_scrape(subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
                    source='reddit', flaresolverr=None):
        seen['term'] = search_term
        return ['https://redgifs.com/watch/a']

    monkeypatch.setattr(scrape, 'scrape', fake_scrape)
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs: [(urls[0], 'https://media/a.mp4')])
    monkeypatch.setattr(scrape, 'launch_detached',
                        lambda cmd: launched.update({'cmd': cmd}))

    # -g carries the layout inline; --term carries the term
    scrape.cmd_scrape(scrape_args(tmp_path, grid='4x2', terms=[], term='ive wonyoung'))
    assert seen['term'] == 'ive wonyoung'
    assert '4x2' in launched['cmd'] and '-g' in launched['cmd']

    # -g accidentally swallowed a search term: it is reclaimed, layout
    # falls back to --grid-mode
    scrape.cmd_scrape(scrape_args(tmp_path, grid='shuhua', terms=[]))
    assert seen['term'] == 'shuhua'
    assert '3x1' in launched['cmd']


def test_main_scrape_inline_grid_layout_and_trailing_term(monkeypatch):
    """The exact shape that used to die: scrape -g 3x1 -n 99 shuhua."""
    captured = {}
    monkeypatch.setattr(scrape, 'cmd_scrape', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'scrape', '-g', '3x1', '-n', '99', 'shuhua'])

    cli.main()

    assert captured['grid'] == '3x1'      # normalized to a layout in cmd_scrape
    assert captured['limit'] == 99
    assert captured['terms'] == ['shuhua']


def test_main_scrape_folds_positionals_split_around_options(monkeypatch):
    captured = {}
    monkeypatch.setattr(scrape, 'cmd_scrape', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'scrape', 'ive', '-n', '9', 'wonyoung'])

    cli.main()

    assert captured['terms'] == ['ive', 'wonyoung']


def test_main_still_rejects_unknown_options(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'scrape', '--frobnicate', 'shuhua'])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 2
    assert 'unrecognized arguments' in capsys.readouterr().err


def test_main_rejects_scrape_grid_mode_without_grid(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'scrape', '-n', '99', '--limit-mode', 'live',
        'eunha', '--grid-mode', '3x1'])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 2
    assert '--grid-mode only applies with -g/--grid' in capsys.readouterr().err


def test_main_accepts_scrape_grid_mode_with_grid(monkeypatch):
    captured = {}

    monkeypatch.setattr(scrape, 'cmd_scrape', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'scrape', '-g', '--grid-mode', '3x1', 'eunha'])

    cli.main()

    assert captured['grid'] is True
    assert captured['grid_mode'] == '3x1'


def test_cmd_scrape_grid_forwards_display(monkeypatch, tmp_path):
    launched = {}
    monkeypatch.setattr(scrape, 'scrape',
                        lambda *a, **k: ['https://redgifs.com/watch/a'])
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs: [(urls[0], 'https://media/a.mp4')])
    monkeypatch.setattr(scrape, 'launch_detached',
                        lambda cmd: launched.update({'cmd': cmd}))

    scrape.cmd_scrape(scrape_args(tmp_path, grid=True, display=[1, 2]))

    cmd = launched['cmd']
    assert cmd[cmd.index('-D') + 1] == '1,2'


def test_main_rejects_scrape_display_without_play_or_grid(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['coomplexer', 'scrape', '-D', '2', 'eunha'])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 2
    assert '-D/--display only applies' in capsys.readouterr().err


def test_main_rejects_scrape_play_with_multi_monitor_display(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'scrape', '--play', '-D', '1,2', 'eunha'])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 2
    assert 'single monitor index' in capsys.readouterr().err


def test_main_stack_parses_display(monkeypatch):
    captured = {}
    monkeypatch.setattr(stack, 'cmd_stack', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', ['coomplexer', 'stack', '-D', '2', 'a.mp4'])

    cli.main()

    assert captured['display'] == [2]


def test_main_rejects_scrape_append_filters_without_append(monkeypatch, capsys):
    # old habits ('-p' = play, '-t' = term) must fail loudly, not silently
    for argv, hint in ((['-p', 'karina'], '--play'),
                       (['-t', 'videos', 'karina'], '--term'),
                       (['-L', 'karina'], '-a/--append'),
                       (['-r', 'karina'], '-a/--append')):
        monkeypatch.setattr(sys, 'argv', ['coomplexer', 'scrape', *argv])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2
        assert hint in capsys.readouterr().err


def test_main_scrape_append_flags_parse(monkeypatch):
    captured = {}
    monkeypatch.setattr(scrape, 'cmd_scrape', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'scrape', '-g', '3x1', '-a', 'old.m3u', '-a', 'C:\\pics',
        '-t', 'videos', '-p', '-r', 'iroha|이로하'])

    cli.main()

    assert captured['append'] == ['old.m3u', 'C:\\pics']
    assert captured['type'] == 'videos'
    assert captured['portrait'] is True and captured['recursive'] is True
    assert captured['terms'] == ['iroha|이로하']


def test_main_grid_append_inputs_parse(monkeypatch):
    captured = {}
    monkeypatch.setattr(grid, 'cmd_grid', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'grid', '-g', '3x1', '-t', 'videos', '-p', '-D', '2',
        '-a', 'a.m3u', '-a', 'b.m3u', '-a', 'C:\\pics\\iroha'])

    cli.main()

    assert captured['paths'] == []
    assert captured['append'] == ['a.m3u', 'b.m3u', 'C:\\pics\\iroha']
    assert captured['portrait'] is True and captured['type'] == 'videos'


def test_main_grid_append_merges_with_positionals(tmp_path, monkeypatch, capsys):
    folder = tmp_path / 'folder'
    folder.mkdir()
    (folder / 'a.mp4').write_text('x')
    m3u = tmp_path / 'p.m3u'
    m3u.write_text('https://cdn.example.com/b.mp4\n', encoding='utf-8')

    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'grid', str(folder), '-a', str(m3u), '--dry-run',
        '--no-shuffle', '--no-index', '--config', str(tmp_path / 'none.toml')])
    cli.main()

    out = capsys.readouterr().out
    assert str(folder / 'a.mp4') in out
    assert 'https://cdn.example.com/b.mp4' in out


def test_main_grid_no_inputs_means_an_empty_wall(monkeypatch):
    captured = {}
    monkeypatch.setattr(grid, 'cmd_grid', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv',
                        ['coomplexer', 'grid', '-g', '2x2', '-D', '2'])

    cli.main()

    assert captured['paths'] == [] and captured['empty'] is False
    # the flag was not typed, but no input was given either
    assert grid.empty_wall(argparse.Namespace(**captured))


def test_empty_wall_recognizes_flag_and_missing_inputs():
    def args(**kw):
        base = dict(paths=[], append=None, recent=None, empty=False)
        return argparse.Namespace(**{**base, **kw})

    assert grid.empty_wall(args())
    assert grid.empty_wall(args(empty=True))
    assert not grid.empty_wall(args(paths=['C:/videos']))
    assert not grid.empty_wall(args(append=['a.m3u']))
    assert not grid.empty_wall(args(recent=''))       # bare --recent


def test_main_grid_empty_rejects_inputs(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv',
                        ['coomplexer', 'grid', '--empty', 'C:/videos'])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 2
    assert 'cannot be combined with PATH' in capsys.readouterr().err


@pytest.mark.parametrize('flag', ['-t', '--limit', '--no-shuffle', '-n'])
def test_main_grid_empty_rejects_file_flags(monkeypatch, capsys, flag):
    argv = ['coomplexer', 'grid', '-g', '2x2', flag]
    if flag in ('-t', '--limit'):
        argv.append('videos' if flag == '-t' else '5')
    monkeypatch.setattr(sys, 'argv', argv)

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 2
    assert 'nothing to act on' in capsys.readouterr().err


def test_main_rejects_scrape_output_dir_without_download(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'scrape', '-o', 'D:\\downloads', 'eunha'])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 2
    assert '-o/--output-dir only applies with -d/--download' in capsys.readouterr().err


def test_main_rejects_db_export_paths(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'db', 'export', 'C:\\videos'])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 2
    assert 'db export does not take PATH arguments' in capsys.readouterr().err


# ----------------------------------------------------------------- stack

def test_stack_reference_size_uses_display_height_without_rotation(monkeypatch):
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1080, 1920))
    assert stack.stack_reference_size('a.mp4', None) == 1920


def test_stack_reference_size_uses_display_width_after_rotation(monkeypatch):
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1080, 1920))
    assert stack.stack_reference_size('a.mp4', 1) == 1080


def test_stack_reference_size_normalizes_on_width_when_vertical(monkeypatch):
    """A column is scaled to a shared width, which vstack requires."""
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1920, 1080))
    assert stack.stack_reference_size('a.mp4', None, vertical=True) == 1920


def test_stack_reference_size_vertical_takes_the_width_rotation_produced(monkeypatch):
    """transpose swaps the axes, so the column's shared width is the source
    height -- taking the raw width would scale every pane to the wrong size."""
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1920, 1080))
    assert stack.stack_reference_size('a.mp4', 1, vertical=True) == 1080


def test_build_stack_lavfi_scales_each_local_pane():
    lavfi = stack.build_stack_lavfi(None, 1920)
    assert '[vid1]scale=-2:1920,setsar=1[v1]' in lavfi
    assert '[vid2]scale=-2:1920,setsar=1[v2]' in lavfi
    assert '[vid3]scale=-2:1920,setsar=1[v3]' in lavfi
    assert '[v1][v2][v3]hstack=inputs=3[vo]' in lavfi
    assert '[aid1][aid2][aid3]amix=inputs=3[ao]' in lavfi


def test_build_stack_lavfi_mixes_only_panes_that_have_audio():
    """An [aidN] pad for a silent pane is left unconnected, and mpv refuses the
    whole file over it ('Pad aid3 is not connected to anything')."""
    lavfi = stack.build_stack_lavfi(None, 1920, [1, 2])
    assert '[aid1][aid2]amix=inputs=2[ao]' in lavfi
    assert 'aid3' not in lavfi
    # video is unaffected: still a 3-pane stack
    assert '[v1][v2][v3]hstack=inputs=3[vo]' in lavfi


def test_build_stack_lavfi_single_audio_pane_needs_no_mix():
    lavfi = stack.build_stack_lavfi(None, 1920, [2])
    assert '[aid2]anull[ao]' in lavfi
    assert 'amix' not in lavfi


def test_build_stack_lavfi_omits_audio_entirely_when_all_panes_are_silent():
    lavfi = stack.build_stack_lavfi(None, 1920, [])
    assert '[ao]' not in lavfi and 'aid' not in lavfi
    assert lavfi.endswith('hstack=inputs=3[vo]')


def test_build_stack_lavfi_rotates_before_scaling():
    lavfi = stack.build_stack_lavfi(1, 1080)
    assert '[vid1]transpose=1,scale=-2:1080,setsar=1[v1]' in lavfi
    assert '[vid2]transpose=1,scale=-2:1080,setsar=1[v2]' in lavfi
    assert '[vid3]transpose=1,scale=-2:1080,setsar=1[v3]' in lavfi


def test_zoom_filter_is_a_centred_crop():
    # x/y omitted -> ffmpeg centres the crop; equal divisors keep the aspect
    assert stack.zoom_filter(1.2) == 'crop=iw/1.2:ih/1.2'
    # no float-repr tail leaking into the filtergraph
    assert stack.zoom_filter(1.1) == 'crop=iw/1.1:ih/1.1'


def test_zoom_filter_is_empty_when_there_is_no_zoom():
    assert stack.zoom_filter(None) == ''
    assert stack.zoom_filter(1) == ''


def test_build_stack_lavfi_crops_before_scaling_back_to_pane_height():
    """Zoom must not disturb the row: crop the centre, then scale back to the
    shared pane height so the layout is identical to an unzoomed stack."""
    lavfi = stack.build_stack_lavfi(None, 1920, [1, 2, 3], 1.2)
    for pane in (1, 2, 3):
        assert (f'[vid{pane}]crop=iw/1.2:ih/1.2,scale=-2:1920,setsar=1[v{pane}]'
                in lavfi)


def test_build_stack_lavfi_zooms_after_rotating():
    lavfi = stack.build_stack_lavfi(1, 1080, [1, 2, 3], 1.2)
    assert '[vid1]transpose=1,crop=iw/1.2:ih/1.2,scale=-2:1080,setsar=1[v1]' in lavfi


def test_build_stack_lavfi_without_zoom_is_unchanged():
    assert (stack.build_stack_lavfi(None, 1920, [1, 2, 3])
            == stack.build_stack_lavfi(None, 1920, [1, 2, 3], None))


def test_build_stack_lavfi_vertical_scales_to_a_shared_width():
    """vstack demands equal widths, so the free axis moves to the height."""
    lavfi = stack.build_stack_lavfi(None, 1920, vertical=True)
    for pane in (1, 2, 3):
        assert f'[vid{pane}]scale=1920:-2,setsar=1[v{pane}]' in lavfi
    assert '[v1][v2][v3]vstack=inputs=3[vo]' in lavfi
    assert 'hstack' not in lavfi


def test_build_stack_lavfi_vertical_keeps_rotation_zoom_and_audio():
    lavfi = stack.build_stack_lavfi(1, 1080, [1, 2], 1.2, vertical=True)
    assert '[vid1]transpose=1,crop=iw/1.2:ih/1.2,scale=1080:-2,setsar=1[v1]' in lavfi
    assert '[v1][v2][v3]vstack=inputs=3[vo]' in lavfi
    assert '[aid1][aid2]amix=inputs=2[ao]' in lavfi
    assert 'aid3' not in lavfi


def test_build_stack_lavfi_defaults_to_a_horizontal_row():
    assert (stack.build_stack_lavfi(None, 1920, [1, 2, 3], None)
            == stack.build_stack_lavfi(None, 1920, [1, 2, 3], None, vertical=False))


def _no_subprocess_run(*a, **kw):
    raise AssertionError('cmd_stack must not run mpv in the foreground')


def _fake_mpv_launch(monkeypatch, captured, pid=4242):
    """Stand-in for the detached mpv launch cmd_stack does.

    Records the command line, and keeps the session manifest out of the real
    user data dir -- cmd_stack writes one now so ctl/stop can find the window.
    """
    class FakeProc:
        pass
    FakeProc.pid = pid

    def popen(cmd, *a, **kw):
        captured['cmd'] = cmd
        return FakeProc()

    monkeypatch.setattr(subprocess, 'Popen', popen)
    monkeypatch.setattr(session, 'prune', lambda: None)
    monkeypatch.setattr(session, 'save',
                        lambda sid, tiles, meta: captured.update(
                            {'session': sid, 'tiles': tiles, 'meta': meta}))


def test_cmd_stack_scales_local_inputs_to_first_height(monkeypatch):
    captured = {}
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1080, 1920))
    monkeypatch.setattr(media, 'has_audio', lambda path: True)
    _fake_mpv_launch(monkeypatch, captured)

    args = argparse.Namespace(
        inputs=['a.mp4', 'b.mp4', 'c.mp4'],
        rotate=None,
        speed=0.4,
        cookies=None)
    stack.cmd_stack(args)

    cmd = captured['cmd']
    lavfi_arg = next(arg for arg in cmd if arg.startswith('--lavfi-complex='))
    assert '[vid1]scale=-2:1920,setsar=1[v1]' in lavfi_arg
    assert '[vid2]scale=-2:1920,setsar=1[v2]' in lavfi_arg
    assert '[vid3]scale=-2:1920,setsar=1[v3]' in lavfi_arg
    assert '--external-files=b.mp4;c.mp4' in cmd
    assert '--start=0' in cmd and '--pause=no' in cmd


def test_cmd_stack_drops_audio_for_silent_panes(monkeypatch):
    """The scrapers produce plenty of silent clips; the stack must still play."""
    captured = {}
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1080, 1920))
    monkeypatch.setattr(media, 'has_audio', lambda path: path != 'c.mp4')
    _fake_mpv_launch(monkeypatch, captured)

    stack.cmd_stack(argparse.Namespace(
        inputs=['a.mp4', 'b.mp4', 'c.mp4'], rotate=None, speed=0.4, cookies=None))

    lavfi_arg = next(a for a in captured['cmd'] if a.startswith('--lavfi-complex='))
    assert '[aid1][aid2]amix=inputs=2[ao]' in lavfi_arg
    assert 'aid3' not in lavfi_arg


def test_cmd_stack_vertical_stacks_local_inputs_into_a_column(monkeypatch):
    """Three 16:9 clips on a portrait monitor: normalized to a shared width
    and vstacked, so the window is one 16:27 column."""
    captured = {}
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1920, 1080))
    monkeypatch.setattr(media, 'has_audio', lambda path: True)
    _fake_mpv_launch(monkeypatch, captured)

    stack.cmd_stack(argparse.Namespace(
        inputs=['a.mp4', 'b.mp4', 'c.mp4'], rotate=None, speed=0.4,
        cookies=None, vertical=True))

    lavfi_arg = next(a for a in captured['cmd'] if a.startswith('--lavfi-complex='))
    for pane in (1, 2, 3):
        assert f'[vid{pane}]scale=1920:-2,setsar=1[v{pane}]' in lavfi_arg
    assert '[v1][v2][v3]vstack=inputs=3[vo]' in lavfi_arg


def test_cmd_stack_without_vertical_still_builds_a_row(monkeypatch):
    """The flag is opt-in: a Namespace that predates it must stay horizontal."""
    captured = {}
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1920, 1080))
    monkeypatch.setattr(media, 'has_audio', lambda path: True)
    _fake_mpv_launch(monkeypatch, captured)

    stack.cmd_stack(argparse.Namespace(
        inputs=['a.mp4', 'b.mp4', 'c.mp4'], rotate=None, speed=0.4, cookies=None))

    lavfi_arg = next(a for a in captured['cmd'] if a.startswith('--lavfi-complex='))
    assert '[v1][v2][v3]hstack=inputs=3[vo]' in lavfi_arg
    assert 'vstack' not in lavfi_arg


def test_cmd_stack_vertical_url_splits_into_a_column(monkeypatch):
    captured = {}
    _fake_mpv_launch(monkeypatch, captured)

    stack.cmd_stack(argparse.Namespace(
        inputs=['https://youtu.be/XXXX'], rotate=None, speed=0.4, zoom=None,
        format=utils.DEFAULT_YTDL_FORMAT, cookies=None, vertical=True))

    vf = next(a for a in captured['cmd'] if a.startswith('--vf='))
    assert vf == '--vf=lavfi=[split=3[a][b:lit][c];[a][b:lit][c]vstack=inputs=3]'


def test_main_stack_parses_vertical(monkeypatch):
    captured = {}
    monkeypatch.setattr(stack, 'cmd_stack', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', ['coomplexer', 'stack', '-V', 'a.mp4'])
    cli.main()
    assert captured['vertical'] is True


def test_main_stack_defaults_to_horizontal(monkeypatch):
    captured = {}
    monkeypatch.setattr(stack, 'cmd_stack', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', ['coomplexer', 'stack', 'a.mp4'])
    cli.main()
    assert captured['vertical'] is False


def test_cmd_stack_zooms_a_url_before_the_split(monkeypatch):
    """All three URL panes are copies of one source, so one crop ahead of the
    split covers the row -- and nothing rescales it back up."""
    captured = {}
    _fake_mpv_launch(monkeypatch, captured)

    stack.cmd_stack(argparse.Namespace(
        inputs=['https://youtu.be/XXXX'], rotate=None, speed=0.4, zoom=1.2,
        format=utils.DEFAULT_YTDL_FORMAT, cookies=None))

    vf = next(a for a in captured['cmd'] if a.startswith('--vf='))
    assert 'lavfi=[crop=iw/1.2:ih/1.2,split=3' in vf


def test_cmd_stack_url_without_zoom_keeps_the_bare_split(monkeypatch):
    captured = {}
    _fake_mpv_launch(monkeypatch, captured)

    stack.cmd_stack(argparse.Namespace(
        inputs=['https://youtu.be/XXXX'], rotate=None, speed=0.4, zoom=None,
        format=utils.DEFAULT_YTDL_FORMAT, cookies=None))

    vf = next(a for a in captured['cmd'] if a.startswith('--vf='))
    assert vf == '--vf=lavfi=[split=3[a][b:lit][c];[a][b:lit][c]hstack=inputs=3]'


def test_cmd_stack_pins_the_playback_state_against_the_user_mpv_conf(monkeypatch):
    """A user mpv.conf can set keep-open, a shared input-ipc-server and
    playlist-rewriting scripts; none of them may reach the stack window."""
    captured = {}
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1080, 1920))
    monkeypatch.setattr(media, 'has_audio', lambda path: True)
    _fake_mpv_launch(monkeypatch, captured)

    stack.cmd_stack(argparse.Namespace(
        inputs=['a.mp4'], rotate=None, speed=0.4, zoom=None, cookies=None))

    cmd = captured['cmd']
    assert '--start=0' in cmd and '--pause=no' in cmd
    assert '--keep-open=no' in cmd
    # loop-PLAYLIST on a single entry: reloads at EOF, so a looping URL wall
    # re-resolves fresh stream URLs instead of reusing ones it may have outlived
    assert '--loop=inf' in cmd and '--loop-file=inf' not in cmd
    assert '--script-opts=autoload-disabled=yes' in cmd
    ipc = next(a for a in cmd if a.startswith('--input-ipc-server='))
    assert 'coomplexer-' in ipc  # private, never the mpv.conf's shared pipe


def test_cmd_stack_detaches_and_records_a_session(monkeypatch):
    """The window outlives the command, so the prompt comes back and ctl/stop
    can reach it: nothing is waited on, and a one-tile manifest is written."""
    captured = {}
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1080, 1920))
    monkeypatch.setattr(media, 'has_audio', lambda path: True)
    # a wait would raise: the launch must not touch the process again
    monkeypatch.setattr(subprocess, 'run', _no_subprocess_run)
    _fake_mpv_launch(monkeypatch, captured, pid=91)

    stack.cmd_stack(argparse.Namespace(
        inputs=['a.mp4'], rotate=None, speed=0.4, cookies=None))

    sid = captured['session']
    assert captured['tiles'] == [{'index': 0, 'pid': 91,
                                  'ipc': session.ipc_path(sid, 0),
                                  'playlist': '', 'geom': ''}]
    assert captured['meta']['layout'] == 'stack row'
    assert captured['meta']['files'] == 1
    # the window carries the session marker, so `stop --all` can sweep it
    assert f'--title=coomplexer stack [{sid}]' in captured['cmd']
    assert f'--input-ipc-server={session.ipc_path(sid, 0)}' in captured['cmd']


def test_cmd_stack_vertical_records_a_column(monkeypatch):
    captured = {}
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1920, 1080))
    monkeypatch.setattr(media, 'has_audio', lambda path: True)
    _fake_mpv_launch(monkeypatch, captured)

    stack.cmd_stack(argparse.Namespace(
        inputs=['a.mp4', 'b.mp4', 'c.mp4'], rotate=None, speed=0.4,
        cookies=None, vertical=True))

    assert captured['meta']['layout'] == 'stack column'
    assert captured['meta']['files'] == 3


def test_cmd_stack_url_mode_uses_mpv_ytdl_hook(monkeypatch):
    """Page URLs go straight to mpv (its ytdl hook forwards the HTTP headers
    googlevideo demands); no yt-dlp -g pre-resolution."""
    captured = {}
    _fake_mpv_launch(monkeypatch, captured)

    args = argparse.Namespace(
        inputs=['https://youtu.be/xyz'],
        rotate=None,
        speed=0.4,
        cookies='firefox',
        format=utils.DEFAULT_YTDL_FORMAT)
    stack.cmd_stack(args)

    cmd = captured['cmd']
    assert 'https://youtu.be/xyz' in cmd
    assert f'--ytdl-format={utils.DEFAULT_YTDL_FORMAT}' in cmd
    assert f'--ytdl-raw-options-append=format-sort={utils.DEFAULT_FORMAT_SORT}' in cmd
    assert '--ytdl-raw-options-append=cookies-from-browser=firefox' in cmd
    assert any(a.startswith('--vf=') and 'split=3' in a for a in cmd)
    # watch_later state must never resume a stack (paused-at-end restore)
    assert '--no-resume-playback' in cmd
    # the load state is forced: start at 0, playing, whatever config/scripts say
    assert '--start=0' in cmd and '--pause=no' in cmd

    # an explicit -f drops the 4K sort cap: manual formats get 8K if asked
    args.format = 'bestvideo+bestaudio'
    stack.cmd_stack(args)
    assert '--ytdl-format=bestvideo+bestaudio' in captured['cmd']
    assert not any('format-sort' in a for a in captured['cmd'])


def test_cmd_stack_url_waits_for_media_urls_to_become_valid(monkeypatch):
    """YouTube URLs can 403 until their available_at; the script holds the
    load. Local files have nothing to wait for."""
    captured = {}
    _fake_mpv_launch(monkeypatch, captured)
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1080, 1920))
    monkeypatch.setattr(media, 'has_audio', lambda path: True)

    stack.cmd_stack(argparse.Namespace(
        inputs=['https://youtu.be/xyz'], rotate=None, speed=0.4,
        cookies=None, format=utils.DEFAULT_YTDL_FORMAT))
    assert f'--script={stack.YTDL_WAIT_SCRIPT}' in captured['cmd']
    assert os.path.isfile(stack.YTDL_WAIT_SCRIPT)

    stack.cmd_stack(argparse.Namespace(
        inputs=['a.mp4'], rotate=None, speed=0.4, cookies=None))
    assert not any(a.startswith('--script=') for a in captured['cmd'])


def test_cmd_stack_verbose_writes_an_mpv_log(monkeypatch, tmp_path):
    captured = {}
    _fake_mpv_launch(monkeypatch, captured)
    monkeypatch.setattr(stack, '_user_dir', lambda: str(tmp_path))
    args = argparse.Namespace(
        inputs=['https://youtu.be/xyz'], rotate=None, speed=0.4,
        cookies=None, format=utils.DEFAULT_YTDL_FORMAT, verbose=True)

    stack.cmd_stack(args)
    assert f'--log-file={tmp_path / "logs" / "stack.log"}' in captured['cmd']
    assert (tmp_path / 'logs').is_dir()

    args.verbose = False
    stack.cmd_stack(args)
    assert not any(a.startswith('--log-file') for a in captured['cmd'])


def test_cmd_grid_empty_launches_idle_tiles(monkeypatch, tmp_path):
    class Mon:
        name, x, y, width, height = 'DISPLAY1', 0, 0, 1920, 1080

    launched = []
    monkeypatch.setattr(grid, 'pick_monitors', lambda display: [Mon])
    monkeypatch.setattr(grid, 'tiling_area', lambda monitor, hidden: Mon)
    monkeypatch.setattr(grid, 'monitor_indices', lambda picked: [1])
    monkeypatch.setattr(grid, 'pin_window', lambda pid, tile: None)
    monkeypatch.setattr(grid, '_session_tmp_dir', lambda: str(tmp_path))
    monkeypatch.setattr(grid.session, 'save',
                        lambda sid, tiles, meta: launched.append((tiles, meta)))
    monkeypatch.setattr(grid.session, 'prune', lambda: None)

    class FakeProc:
        pid = 7

    monkeypatch.setattr(subprocess, 'Popen',
                        lambda cmd, **kw: (launched.append(cmd), FakeProc())[1])

    args = argparse.Namespace(
        paths=[], append=None, recent=None, empty=True, grid=(2, 2), tiles=None,
        display=[2], speed=1.0, volume=0, duration=10, no_loop=False, fit=False,
        log=False, mpv_arg=None, cookies=None, no_split=False, no_shuffle=False,
        hide_taskbar=False, name='')
    grid.cmd_grid(args)

    cmds = [item for item in launched if isinstance(item, list)]
    assert len(cmds) == 4                       # 2x2, not trimmed to 0 files
    for cmd in cmds:
        assert '--idle=yes' in cmd
        assert not any(a.startswith('--playlist=') for a in cmd)
    # no per-tile m3u was written for a wall that plays nothing
    assert list(tmp_path.glob('*.m3u')) == []

    tiles, meta = next(item for item in launched if isinstance(item, tuple))
    assert meta['empty'] is True and meta['files'] == 0
    assert all(t['playlist'] == '' for t in tiles)
    assert [t['geom'] for t in tiles] == ['960x540+0+0', '960x540+960+0',
                                          '960x540+0+540', '960x540+960+540']


def test_cmd_stack_display_fills_and_pins_the_monitor(monkeypatch):
    captured = {}
    monkeypatch.setattr(media, 'probe_dimensions', lambda path: (1080, 1920))
    monkeypatch.setattr(media, 'has_audio', lambda path: True)
    monkeypatch.setattr(grid, 'display_tile',
                        lambda display: grid.Tile(1920, 0, 1280, 720))
    monkeypatch.setattr(grid, 'pin_window',
                        lambda pid, tile: captured.update({'pinned': pid}))
    _fake_mpv_launch(monkeypatch, captured, pid=42)

    args = argparse.Namespace(inputs=['a.mp4'], rotate=None, speed=0.4,
                              cookies=None, display=[2])
    stack.cmd_stack(args)

    cmd = captured['cmd']
    assert '--geometry=1280x720+1920+0' in cmd
    assert '--no-border' in cmd and '--force-window=immediate' in cmd
    assert captured['pinned'] == 42
    # -D is the only case where coomplexer knows where the window went, so it
    # is the only case that records a rect
    assert captured['tiles'][0]['geom'] == '1280x720+1920+0'
    assert captured['meta']['displays'] == [2]


# ----------------------------------------------------------------- config

def test_scan_opt():
    assert config.scan_opt(['grid', '--config', 'x.toml'], '--config') == 'x.toml'
    assert config.scan_opt(['grid', '--config=x.toml'], '--config') == 'x.toml'
    assert config.scan_opt(['grid'], '--config') is None


def make_grid_subparser():
    _, subs = cli.build_parser()
    return subs['grid']


def test_config_defaults_coerces_and_normalizes():
    sp = make_grid_subparser()
    out = config.config_defaults('grid', sp, {'grid': '3x1', 'no-shuffle': True}, 'test')
    assert out == {'grid': (3, 1), 'no_shuffle': True}


def test_config_defaults_rejects_unknown_key():
    sp = make_grid_subparser()
    with pytest.raises(SystemExit):
        config.config_defaults('grid', sp, {'frobnicate': 1}, 'test')


def test_precedence_table_profile_cli(tmp_path, monkeypatch):
    """built-ins < [grid] table < default profile < profile < CLI flag."""
    cfg = tmp_path / 'c.toml'
    cfg.write_text(
        '[grid]\ngrid = "3x1"\nspeed = 0.5\n'
        '[profiles.default]\ngrid = "2x1"\nvolume = 10\n'
        '[profiles.wall]\ngrid = "4x1"\n', encoding='utf-8')
    media_dir = tmp_path / 'media'
    media_dir.mkdir()
    (media_dir / 'a.mp4').write_text('x')

    captured = {}
    monkeypatch.setattr(grid, 'cmd_grid', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'grid', str(media_dir), '--config', str(cfg),
        '--profile', 'wall', '-s', '2.0'])
    cli.main()

    assert captured['grid'] == (4, 1)   # profile beat the [grid] table
    assert captured['speed'] == 2.0     # CLI flag beat everything
    assert captured['volume'] == 10     # automatic default profile applied


def test_grid_applies_default_profile_without_profile_flag(tmp_path, monkeypatch):
    cfg = tmp_path / 'c.toml'
    cfg.write_text(
        '[profiles.default]\ngrid = "3x1"\nspeed = 0.5\nvolume = 0\n',
        encoding='utf-8')
    media_dir = tmp_path / 'media'
    media_dir.mkdir()
    (media_dir / 'a.mp4').write_text('x')

    captured = {}
    monkeypatch.setattr(grid, 'cmd_grid', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', [
        'coomplexer', 'grid', str(media_dir), '--config', str(cfg)])
    cli.main()

    assert captured['grid'] == (3, 1)
    assert captured['speed'] == 0.5
    assert captured['volume'] == 0


def test_load_config_tolerates_bom(tmp_path):
    cfg = tmp_path / 'c.toml'
    cfg.write_bytes(b'\xef\xbb\xbf[grid]\nspeed = 2.0\n')
    assert config.load_config(str(cfg)) == {'grid': {'speed': 2.0}}


def test_load_config_missing_file():
    assert config.load_config('does-not-exist.toml') == {}


# ----------------------------------------------------------------- media db

def test_index_and_select(tmp_path, monkeypatch):
    import os
    db = str(tmp_path / 'test.db')
    dims = {'p.mp4': (720, 1280), 'l.mp4': (1920, 1080), 'i.jpg': (600, 1000)}
    for name in dims:
        (tmp_path / name).write_text('x')
    files = [str(tmp_path / n) for n in dims]
    monkeypatch.setattr(media, 'probe_dimensions',
                        lambda p: dims[os.path.basename(p)])

    portrait = media_db.index_files(files, db_path=db)
    assert portrait[str(tmp_path / 'p.mp4')] is True
    assert portrait[str(tmp_path / 'l.mp4')] is False

    assert media_db.db_select(db, 'videos', want_portrait=True) == [str(tmp_path / 'p.mp4')]
    assert media_db.db_select(db, 'images') == [str(tmp_path / 'i.jpg')]
    assert len(media_db.db_select(db)) == 3
    # db_select has no limit on purpose: the caller truncates after dropping
    # vanished files, so --limit N cannot come back with fewer than N
    assert 'limit' not in inspect.signature(media_db.db_select).parameters

    # a second pass must be served entirely from cache: probing would blow up
    monkeypatch.setattr(media, 'probe_dimensions',
                        lambda p: (_ for _ in ()).throw(AssertionError('re-probed')))
    assert media_db.index_files(files, db_path=db) == portrait


def test_open_db_migrates_old_schema(tmp_path):
    import sqlite3
    db = str(tmp_path / 'old.db')
    conn = sqlite3.connect(db)
    conn.execute('CREATE TABLE media (filepath TEXT PRIMARY KEY, media_type TEXT, '
                 'is_portrait INTEGER, mtime REAL)')
    conn.execute("INSERT INTO media VALUES ('x.mp4', 'video', 1, 0)")
    conn.commit()
    conn.close()
    conn = media_db.open_db(db)
    cols = {row[1] for row in conn.execute('PRAGMA table_info(media)')}
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {'width', 'height'} <= cols
    assert 'scraped' in tables  # history table added alongside the migration
    assert media_db.db_select(db, 'videos', want_portrait=True) == ['x.mp4']


# ------------------------------------------------- multi-monitor grid layout

def test_parse_grid_comma_list_is_one_layout_per_monitor():
    assert grid.parse_grid('3x1,2x2') == [(3, 1), (2, 2)]
    with pytest.raises(argparse.ArgumentTypeError):
        grid.parse_grid('3x1,')


@pytest.mark.parametrize('spec, expected', [
    ('1', [1]),
    ('2', [2]),
    ('1,2', [1, 2]),
    ('2,2,1', [2, 1]),      # duplicates collapse, order kept
    ('all', 'all'),
    ('ALL', 'all'),
])
def test_parse_display_valid(spec, expected):
    assert grid.parse_display(spec) == expected


@pytest.mark.parametrize('spec', ['0', '-1', 'x', '1,x', ''])
def test_parse_display_invalid(spec):
    with pytest.raises(argparse.ArgumentTypeError):
        grid.parse_display(spec)


def test_match_layouts_repeats_one_or_pairs_exactly():
    assert grid.match_layouts([(2, 2)], 3) == [(2, 2)] * 3
    assert grid.match_layouts([(3, 1), (2, 2)], 2) == [(3, 1), (2, 2)]
    with pytest.raises(SystemExit):
        grid.match_layouts([(3, 1), (2, 2)], 3)


def test_layout_list_and_format_layouts():
    assert grid.layout_list((2, 2)) == [(2, 2)]
    assert grid.layout_list([(3, 1)]) == [(3, 1)]
    assert grid.format_layouts([(3, 1), (2, 2)]) == '3x1+2x2'


def test_format_display_round_trips_parse_display():
    for spec in ('2', '1,2', 'all'):
        assert grid.format_display(grid.parse_display(spec)) == spec
    assert grid.format_display(3) == '3'    # bare config.toml int


def test_display_tile_fills_the_monitor(monkeypatch):
    mon = argparse.Namespace(x=1920, y=0, width=1280, height=720)
    monkeypatch.setattr(grid, 'pick_monitors', lambda display: [mon])
    tile = grid.display_tile([2])
    assert (tile.x, tile.y, tile.w, tile.h) == (1920, 0, 1280, 720)


def test_display_tile_rejects_multiple_monitors(monkeypatch):
    monkeypatch.setattr(grid, 'pick_monitors', lambda display: [object(), object()])
    with pytest.raises(SystemExit):
        grid.display_tile([1, 2])


# ------------------------------------------------------------ scrape history

def test_record_and_read_scraped_history(tmp_path):
    db = str(tmp_path / 'h.db')
    media_db.record_scraped([('https://a/page', 'https://a/direct.mp4'),
                             ('https://b/page', None)],
                            term='t', source='reddit', db_path=db)
    assert media_db.scraped_urls(db) == {'https://a/page', 'https://b/page'}

    # re-recording a known URL refreshes it instead of duplicating
    media_db.record_scraped([('https://a/page', 'https://a/new.mp4')], db_path=db)
    conn = media_db.open_db(db)
    rows = dict(conn.execute('SELECT source_url, direct_url FROM scraped'))
    conn.close()
    assert rows['https://a/page'] == 'https://a/new.mp4'
    assert len(rows) == 2


def test_scrape_source_skips_history_urls():
    posts = [{'url': 'https://a.example/1.mp4'}, {'url': 'https://a.example/2.mp4'}]
    urls = scrape.scrape_source(lambda sub, q, cursor: (posts, None), 's', 'q', 10,
                                skip_urls={'https://a.example/1.mp4'})
    assert urls == ['https://a.example/2.mp4']


def test_cmd_scrape_records_history_and_new_only_skips(monkeypatch, tmp_path):
    db = str(tmp_path / 'h.db')
    seen = {}

    def fake_scrape(subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
                    source='reddit', flaresolverr=None, skip_urls=None):
        seen['skip'] = skip_urls
        return ['https://redgifs.com/watch/a']

    monkeypatch.setattr(scrape, 'scrape', fake_scrape)
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs: [(urls[0], 'https://media/a.mp4')])

    scrape.cmd_scrape(scrape_args(tmp_path, history=True, db=db))
    assert seen['skip'] is None  # empty history -> no skip set passed
    assert media_db.scraped_urls(db) == {'https://redgifs.com/watch/a'}

    scrape.cmd_scrape(scrape_args(tmp_path, history=True, db=db, new_only=True))
    assert seen['skip'] == {'https://redgifs.com/watch/a'}


def test_cmd_scrape_no_history_records_nothing(monkeypatch, tmp_path):
    db = str(tmp_path / 'h.db')
    monkeypatch.setattr(
        scrape, 'scrape',
        lambda subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
        source='reddit', flaresolverr=None: ['https://redgifs.com/watch/a'],
    )
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs: [(urls[0], 'https://media/a.mp4')])
    scrape.cmd_scrape(scrape_args(tmp_path, history=False, db=db))
    assert media_db.scraped_urls(db) == set()


# ------------------------------------------------------- download manager

def test_download_one_passes_template_and_archive(monkeypatch):
    seen = {}

    def fake_run(cmd, capture_output, **kwargs):
        seen['cmd'] = cmd
        seen['kwargs'] = kwargs
        return subprocess.CompletedProcess(cmd, 0, '', '')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    url, ok, _ = scrape.download_one('https://x/1', 'dl', 'mp4',
                                     template='%(id)s.%(ext)s', archive='arch.txt')
    assert ok
    cmd = seen['cmd']
    assert cmd[cmd.index('-o') + 1] == '%(id)s.%(ext)s'
    assert cmd[cmd.index('--download-archive') + 1] == 'arch.txt'
    assert cmd[-1] == 'https://x/1'


def test_download_one_default_template_and_no_archive(monkeypatch):
    seen = {}

    def fake_run(cmd, capture_output, **kwargs):
        seen['cmd'] = cmd
        seen['kwargs'] = kwargs
        return subprocess.CompletedProcess(cmd, 0, '', '')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    scrape.download_one('https://x/1', 'dl', 'mp4')
    cmd = seen['cmd']
    assert cmd[cmd.index('-o') + 1] == scrape.DEFAULT_OUTPUT_TEMPLATE
    assert '--download-archive' not in cmd
    # never text=True: that decodes with the console codepage and strict
    # errors, so a yt-dlp line carrying a Korean title raises
    # UnicodeDecodeError in the worker and kills the whole download batch
    assert seen['kwargs'].get('encoding') == 'utf-8'
    assert seen['kwargs'].get('errors') == 'replace'
    assert not seen['kwargs'].get('text')


def test_download_one_reports_non_ascii_yt_dlp_errors_without_crashing(monkeypatch):
    """Real reproduction of the batch-killing decode: yt-dlp echoes the video
    title into stderr, and cp1252 cannot represent hangul."""
    def fake_run(cmd, capture_output, encoding=None, errors=None, **kwargs):
        raw = 'ERROR: [generic] 이로하 unable to download'.encode()
        return subprocess.CompletedProcess(
            cmd, 1, '', raw.decode(encoding or 'utf-8', errors or 'strict'))

    monkeypatch.setattr(subprocess, 'run', fake_run)
    url, ok, msg = scrape.download_one('https://x/1', 'dl', 'mp4')
    assert not ok and 'unable to download' in msg


def test_cmd_scrape_download_archive_defaults_into_target(monkeypatch, tmp_path):
    import os
    seen = {}

    monkeypatch.setattr(
        scrape, 'scrape',
        lambda subreddit, search_term, limit, max_pages=8, on_url=None, cookies=None,
        source='reddit', flaresolverr=None: ['https://redgifs.com/watch/a'],
    )
    monkeypatch.setattr(scrape, 'resolve_url_pairs',
                        lambda urls, fmt, jobs: [(urls[0], 'https://media/a.mp4')])

    def fake_download_all(urls, target, fmt, jobs, template=None, archive=None):
        seen.update(target=target, template=template, archive=archive)
        return 0

    monkeypatch.setattr(scrape, 'download_all', fake_download_all)

    out_dir = str(tmp_path / 'dl')
    scrape.cmd_scrape(scrape_args(tmp_path, download='term', terms=[],
                                  output_dir=out_dir, download_archive='',
                                  output_template='%(id)s.%(ext)s'))
    assert seen['target'] == out_dir
    assert seen['archive'] == os.path.abspath(os.path.join(out_dir, 'archive.txt'))
    assert seen['template'] == '%(id)s.%(ext)s'


def test_main_rejects_download_archive_without_download(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv',
                        ['coomplexer', 'scrape', 'term', '--download-archive'])
    with pytest.raises(SystemExit):
        cli.main()
    assert '--download-archive only applies with -d' in capsys.readouterr().err


def test_main_rejects_output_template_without_download(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv',
                        ['coomplexer', 'scrape', 'term', '--output-template', '%(id)s'])
    with pytest.raises(SystemExit):
        cli.main()
    assert '--output-template only applies with -d' in capsys.readouterr().err


# ----------------------------------------------------------------- doctor

def test_doctor_run_checks_classifies_tools(monkeypatch):
    monkeypatch.setattr(doctor, 'tool_version',
                        lambda cmd: 'v1' if cmd[0] in ('mpv', 'deno') else None)
    monkeypatch.setattr(doctor, 'package_version', lambda module, dist: '2.0')
    checks = {c.name: c for c in doctor.run_checks()}
    assert checks['mpv'].ok and checks['mpv'].detail == 'v1'
    assert checks['yt-dlp'].ok is False and checks['yt-dlp'].failed      # required
    assert checks['ffprobe'].ok is False and not checks['ffprobe'].failed  # optional
    assert checks['pillow'].ok and checks['pillow'].detail == '2.0'
    assert checks['FlareSolverr'].ok is None   # not configured -> skipped


def test_doctor_run_checks_pings_flaresolverr(monkeypatch):
    monkeypatch.setattr(doctor, 'tool_version', lambda cmd: 'v1')
    monkeypatch.setattr(doctor, 'package_version', lambda module, dist: '1')
    monkeypatch.setattr(doctor, 'check_flaresolverr', lambda ep: (True, 'v3.3'))
    checks = {c.name: c for c in doctor.run_checks('http://fs/v1')}
    fs = checks['FlareSolverr']
    assert fs.ok and 'http://fs/v1' in fs.detail and 'v3.3' in fs.detail


def test_cmd_doctor_exits_nonzero_when_required_missing(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(doctor, 'tool_version', lambda cmd: None)
    monkeypatch.setattr(doctor, 'package_version', lambda module, dist: None)
    args = argparse.Namespace(flaresolverr=None, config=str(tmp_path / 'nope.toml'))
    with pytest.raises(SystemExit) as exc:
        doctor.cmd_doctor(args)
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert 'mpv' in out and 'MISSING' in out


def test_cmd_doctor_passes_when_required_present(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(doctor, 'tool_version',
                        lambda cmd: 'v1' if cmd[0] in ('mpv', 'yt-dlp') else None)
    monkeypatch.setattr(doctor, 'package_version',
                        lambda module, dist: '1' if module == 'screeninfo' else None)
    args = argparse.Namespace(flaresolverr=None, config=str(tmp_path / 'nope.toml'))
    doctor.cmd_doctor(args)   # must not raise
    assert 'All required tools present' in capsys.readouterr().out


# ---------------------------------------------------------------- robustness
# Regression tests for the bug sweep: each of these reproduces a real failure
# that reached daily-use paths.


def test_streaming_playlist_discard_removes_the_file(tmp_path):
    """A scrape opens its playlist before collecting anything, so a run that
    finds nothing used to leave a 0-byte file whose auto-generated name still
    advertised the requested entry count."""
    path = tmp_path / '260727_scrape_x_term_n10_1.m3u'
    writer = utils.StreamingPlaylist(str(path))
    assert path.exists()
    assert writer.discard() is True
    assert not path.exists()
    writer.close()          # close after discard must not raise
    assert writer.discard() is False   # already gone


def test_cmd_scrape_leaves_no_empty_playlist_when_nothing_is_found(
        monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(scrape, 'scrape', lambda *a, **kw: [])
    args = scrape_args(tmp_path, terms=['nothingfound'])
    with pytest.raises(SystemExit):
        scrape.cmd_scrape(args)
    assert list(tmp_path.glob('*.m3u')) == []


def test_index_files_survives_an_unprobeable_file(tmp_path, monkeypatch):
    """One raising probe used to re-raise out of future.result(), skipping the
    commit and throwing away every result collected so far."""
    good = tmp_path / 'good.mp4'
    bad = tmp_path / 'bad.mp4'
    for f in (good, bad):
        f.write_text('x')

    def probe(path):
        if path.endswith('bad.mp4'):
            raise ValueError('corrupt exif')
        return 1080, 1920

    monkeypatch.setattr(media, 'probe_dimensions', probe)
    db_path = str(tmp_path / 'index.db')
    portrait = media_db.index_files([str(good), str(bad)], workers=2, db_path=db_path)

    assert portrait == {str(good): True}
    # the good row was committed, not discarded along with the failure
    assert media_db.db_select(db_path) == [str(good)]


def test_cmd_grid_does_not_probe_remote_urls_for_orientation(monkeypatch, tmp_path):
    """Probing a URL costs a network round trip each and caches a useless
    mtime=0 row that re-probes on every later run."""
    local = tmp_path / 'a.mp4'
    local.write_text('x')
    url = 'https://x.com/b.mp4'
    seen = {}

    def fake_filter(files, want_portrait, workers=16, db_path=None):
        seen['files'] = list(files)
        return list(files)

    monkeypatch.setattr(media_db, 'filter_orientation', fake_filter)
    monkeypatch.setattr(grid, 'launch_grid', lambda files, args: seen.update(played=files))

    parser, _ = cli.build_parser()
    args = parser.parse_args(['grid', str(local), url, '-p', '--no-shuffle'])
    grid.cmd_grid(args)

    assert seen['files'] == [str(local)]        # URL never reached the prober
    assert url in seen['played']                # but still plays, unfiltered


@pytest.mark.parametrize('argv, message', [
    (['scrape', '-j', '0', 'term'], '1 or greater'),
    (['scrape', '-n', '-5', 'term'], '1 or greater'),
    (['grid', '.', '--tiles', '0'], '1 or greater'),
    (['grid', '.', '-v', '9999'], 'between 0 and 100'),
    (['grid', '.', '-s', '-3'], 'greater than 0'),
    (['scrape', '--max-pages', '-1', 'term'], '0 or greater'),
])
def test_out_of_range_numeric_options_are_rejected(argv, message, capsys):
    parser, _ = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(argv)
    assert message in capsys.readouterr().err


def test_max_pages_still_accepts_zero_meaning_uncapped():
    parser, _ = cli.build_parser()
    assert parser.parse_args(['scrape', '--max-pages', '0', 'term']).max_pages == 0


def test_documented_download_archive_example_keeps_the_search_term():
    """Two adjacent nargs='?' options let the term be swallowed as the archive
    filename; the README example puts the term first."""
    parser, _ = cli.build_parser()
    args = parser.parse_args(
        ['scrape', 'search term', '--new-only', '-n', '25', '-d', '--download-archive'])
    assert args.terms == ['search term']
    assert args.download == '' and args.download_archive == ''


def _fake_curl_cffi(monkeypatch, html, calls):
    """Install a fake curl_cffi whose Session records every request."""
    class FakeCookie:
        def __init__(self, name, value):
            self.name, self.value = name, value

    class FakeJar:
        jar = [FakeCookie('token_v2', 'T')]

    class FakeSession:
        def __init__(self, impersonate=None):
            self.cookies = FakeJar()

        def get(self, url, **kwargs):
            calls.append((url, kwargs))
            return types.SimpleNamespace(text=html)

        def close(self):
            calls.append(('closed', {}))

    fake_creq = types.SimpleNamespace(Session=FakeSession)
    monkeypatch.setitem(sys.modules, 'curl_cffi',
                        types.SimpleNamespace(requests=fake_creq))
    monkeypatch.setitem(sys.modules, 'curl_cffi.requests', fake_creq)


def test_authenticate_times_out_and_closes_the_session(monkeypatch):
    """An untimed reddit request hangs the whole scrape with no way out but
    Ctrl-C, and the session was never closed."""
    calls = []
    _fake_curl_cffi(monkeypatch, '<html>no challenge here</html>', calls)

    jar = solver.authenticate('kpopfap', 'term')
    assert jar == {'token_v2': 'T'}

    requests = [c for c in calls if c[0] != 'closed']
    assert requests, 'expected at least one request'
    assert all(kw.get('timeout') == solver.CHALLENGE_TIMEOUT for _, kw in requests)
    assert calls[-1][0] == 'closed'


def test_authenticate_closes_the_session_even_when_the_solve_fails(monkeypatch):
    calls = []
    # a challenge page with no token/action makes authenticate raise
    _fake_curl_cffi(monkeypatch, '<html>js_challenge</html>', calls)
    monkeypatch.setattr(solver, 'compute_solution', lambda *a, **kw: 'sol')

    with pytest.raises(RuntimeError):
        solver.authenticate('kpopfap', 'term')
    assert calls[-1][0] == 'closed'


# ------------------------------------------------------------------ verbosity


@pytest.fixture
def restore_logging():
    """setup_logging mutates the package logger; put it back afterwards."""
    saved = (term.log.handlers[:], term.log.level, term.log.propagate, term.QUIET)
    yield
    term.log.handlers[:], term.log.level, term.log.propagate, term.QUIET = saved


def test_importing_the_package_does_not_configure_logging():
    """basicConfig at import time made verbosity impossible to set later
    (it is a no-op once the root logger has a handler) and leaked this
    program's formatting into anything that merely imported the package.
    Checked in a clean interpreter: pytest installs root handlers of its own."""
    probe = ('import logging, coomplexer;'
             'print(bool(logging.getLogger().handlers),'
             'bool(logging.getLogger("coomplexer").handlers))')
    out = subprocess.run([sys.executable, '-c', probe],
                         capture_output=True, text=True, check=True).stdout
    assert out.split() == ['False', 'False']


@pytest.mark.parametrize('verbose, quiet, level', [
    (False, False, 'INFO'), (True, False, 'DEBUG'), (False, True, 'WARNING')])
def test_setup_logging_sets_the_level(verbose, quiet, level, restore_logging):
    import logging
    term.setup_logging(verbose=verbose, quiet=quiet)
    assert term.log.level == getattr(logging, level)
    assert len(term.log.handlers) == 1
    assert term.QUIET is quiet


def test_quiet_silences_progress_but_never_failures(capsys, restore_logging):
    term.setup_logging(quiet=True)
    term.tlog('routine progress')
    term.print_box('a heading')
    term.tlog('something failed', important=True)
    out = capsys.readouterr().out
    assert 'routine progress' not in out and 'a heading' not in out
    assert 'something failed' in out


def test_default_verbosity_prints_progress(capsys, restore_logging):
    term.setup_logging()
    term.tlog('routine progress')
    assert 'routine progress' in capsys.readouterr().out


def test_verbose_records_why_a_file_could_not_be_probed(tmp_path, caplog):
    """The cause used to vanish into a bare `except Exception: pass`, leaving
    'N match orientation filter' as the only clue that a file was dropped."""
    broken = tmp_path / 'broken.mp4'
    broken.write_text('not a video')
    with caplog.at_level('DEBUG', logger='coomplexer'):
        assert media.probe_dimensions(str(broken)) == (0, 0)
    assert any('broken.mp4' in r.message for r in caplog.records)


def test_verbose_and_quiet_are_mutually_exclusive(capsys):
    parser, _ = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(['grid', '.', '--verbose', '--quiet'])
    assert 'not allowed with' in capsys.readouterr().err


@pytest.mark.parametrize('command', ['grid', 'db', 'stop', 'scrape', 'stack',
                                     'config', 'doctor'])
def test_every_subcommand_takes_the_verbosity_flags(command):
    parser, _ = cli.build_parser()
    argv = {'grid': ['grid', '.'], 'scrape': ['scrape', 'term'],
            'stack': ['stack', 'a.mp4']}.get(command, [command])
    assert parser.parse_args([*argv, '--verbose']).verbose is True
    assert parser.parse_args([*argv, '-q']).quiet is True


def test_grid_still_reads_dash_v_as_volume():
    """--verbose is long-only precisely because -v is grid's --volume."""
    parser, _ = cli.build_parser()
    args = parser.parse_args(['grid', '.', '-v', '50'])
    assert args.volume == 50 and args.verbose is False


# ------------------------------------------------------------------ sessions


@pytest.fixture
def session_dir(tmp_path, monkeypatch):
    d = tmp_path / 'sessions'
    monkeypatch.setattr(session, 'SESSION_DIR', str(d))
    return d


def _tiles(*pids):
    return [{'index': i, 'pid': pid, 'ipc': f'pipe-{i}', 'playlist': f'p{i}.m3u'}
            for i, pid in enumerate(pids)]


def test_session_save_load_roundtrip(session_dir):
    session.save('abc', _tiles(101, 102), {'layout': '2x1', 'files': 7})
    data = session.load('abc')
    assert data['id'] == 'abc' and data['files'] == 7
    assert [t['pid'] for t in data['tiles']] == [101, 102]


def test_session_load_missing_returns_none(session_dir):
    assert session.load('nope') is None


def test_all_sessions_is_newest_first(session_dir):
    session.save('old', _tiles(1))
    session.save('new', _tiles(2))
    # save() stamps time.time(); force a deterministic gap
    path = session.manifest_path('old')
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    data['created'] -= 100
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    assert [s['id'] for s in session.all_sessions()] == ['new', 'old']


def test_live_sessions_ignores_walls_whose_tiles_are_gone(session_dir, monkeypatch):
    session.save('dead', _tiles(1, 2))
    session.save('alive', _tiles(3))
    monkeypatch.setattr(session, 'pid_alive', lambda pid: pid == 3)
    assert [s['id'] for s in session.live_sessions()] == ['alive']
    assert session.latest_live()['id'] == 'alive'


def test_pid_alive_says_yes_to_this_process_and_no_to_a_free_pid():
    assert session.pid_alive(os.getpid()) is True
    assert session.pid_alive(0) is False


def test_prune_drops_only_dead_sessions_past_the_ttl(session_dir, monkeypatch):
    session.save('dead', _tiles(1))
    session.save('recent', _tiles(2))
    monkeypatch.setattr(session, 'pid_alive', lambda pid: False)
    # nothing is old enough yet: a wall launching right now must survive
    assert session.prune() == 0
    assert session.prune(ttl=-1) == 2


def test_ipc_path_is_a_named_pipe_on_windows_and_a_socket_elsewhere():
    path = session.ipc_path('abc', 2)
    assert 'coomplexer-abc-2' in path
    if sys.platform == 'win32':
        assert path.startswith('\\\\.\\pipe')
    else:
        assert path.endswith('.sock')


class FakeIPC:
    """Stands in for one mpv IPC endpoint."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.written = []

    def write(self, payload):
        self.written.append(json.loads(payload.decode('utf-8')))

    def readline(self):
        return self.replies.pop(0).encode('utf-8') if self.replies else b''

    def close(self):
        pass


def test_send_skips_event_lines_and_returns_the_reply(monkeypatch):
    """mpv interleaves asynchronous events with command replies."""
    fake = FakeIPC(['{"event":"file-loaded"}\n', '{"error":"success","data":1.5}\n'])
    monkeypatch.setattr(session, '_connect', lambda path: fake)
    reply = session.send('pipe', ['get_property', 'speed'])
    assert reply == {'error': 'success', 'data': 1.5}
    assert fake.written == [{'command': ['get_property', 'speed']}]


def test_send_returns_none_when_the_tile_is_gone(monkeypatch):
    monkeypatch.setattr(session, '_connect', lambda path: None)
    assert session.send('pipe', ['quit']) is None


def test_broadcast_counts_only_tiles_that_accepted(monkeypatch):
    def fake_send(path, command):
        return {'error': 'success'} if path == 'pipe-0' else None
    monkeypatch.setattr(session, 'send', fake_send)
    assert session.broadcast({'tiles': _tiles(1, 2)}, ['cycle', 'pause']) == (1, 2)


# ----------------------------------------------------------------- grid ctl


@pytest.mark.parametrize('action, value, expected', [
    ('pause', None, ['set_property', 'pause', True]),
    ('resume', None, ['set_property', 'pause', False]),
    ('toggle', None, ['cycle', 'pause']),
    ('next', None, ['playlist-next', 'force']),
    ('prev', None, ['playlist-prev', 'force']),
    ('speed', '1.5', ['set_property', 'speed', 1.5]),
    ('volume', '40', ['set_property', 'volume', 40]),
    ('mute', None, ['set_property', 'mute', True]),
])
def test_build_ctl_command(action, value, expected):
    assert grid.build_ctl_command(action, value) == expected


def test_ctl_value_actions_require_a_number():
    with pytest.raises(SystemExit, match='needs a value'):
        grid.build_ctl_command('speed', None)
    with pytest.raises(SystemExit, match='takes a number'):
        grid.build_ctl_command('volume', 'loud')
    with pytest.raises(SystemExit, match='takes no value'):
        grid.build_ctl_command('pause', '1')


def _mpv_args():
    return argparse.Namespace(speed=1.0, volume=0, duration=10, no_loop=False,
                              fit=False, cookies=None, log=False, mpv_arg=None)


def test_build_mpv_command_carries_the_session_id_and_ipc_endpoint():
    cmd = grid.build_mpv_command('p.m3u', grid.Tile(0, 0, 100, 100), _mpv_args(), 3,
                                 session_id='abc123', ipc='pipe-3')
    assert '--title=coomplexer grid 3 [abc123]' in cmd
    assert '--input-ipc-server=pipe-3' in cmd


def test_build_mpv_command_without_a_session_keeps_the_old_title():
    cmd = grid.build_mpv_command('p.m3u', grid.Tile(0, 0, 100, 100), _mpv_args(), 0)
    assert '--title=coomplexer grid 0' in cmd
    assert not any(a.startswith('--input-ipc-server') for a in cmd)


def test_stop_closes_only_the_newest_wall(session_dir, monkeypatch, capsys):
    """The whole point: a second wall on another monitor is not collateral."""
    session.save('older', _tiles(11))
    session.save('newer', _tiles(22, 23))
    monkeypatch.setattr(session, 'pid_alive', lambda pid: pid in {11, 22, 23})
    monkeypatch.setattr(session, 'latest_live', lambda: session.load('newer'))
    quits = []
    monkeypatch.setattr(session, 'send', lambda path, cmd: quits.append(path))
    monkeypatch.setattr(grid, '_kill_pid', lambda pid: None)
    swept = []
    monkeypatch.setattr(grid, '_sweep_all_tiles', lambda: swept.append(True) or 0)

    grid.cmd_stop(argparse.Namespace(list=False, all=False, session=None))

    out = capsys.readouterr().out
    assert 'session newer' in out
    assert not swept, 'a targeted stop must not sweep every tile on the machine'
    assert quits == ['pipe-0', 'pipe-1']       # asked politely over IPC first
    assert session.load('newer') is None       # manifest cleaned up
    assert session.load('older') is not None   # the other wall is untouched


def test_stop_all_sweeps_every_tile(session_dir, monkeypatch, capsys):
    session.save('a', _tiles(1))
    monkeypatch.setattr(session, 'pid_alive', lambda pid: True)
    monkeypatch.setattr(grid, '_sweep_all_tiles', lambda: 4)
    grid.cmd_stop(argparse.Namespace(list=False, all=True, session=None))
    assert 'Closed 4 grid tile(s)' in capsys.readouterr().out
    assert session.load('a') is None


def test_stop_falls_back_to_the_sweep_when_nothing_is_recorded(
        session_dir, monkeypatch, capsys):
    """A wall from before 1.9 carries no manifest; claiming success would lie."""
    monkeypatch.setattr(grid, '_sweep_all_tiles', lambda: 2)
    grid.cmd_stop(argparse.Namespace(list=False, all=False, session=None))
    assert 'untracked' in capsys.readouterr().out


def test_stop_rejects_an_unknown_session(session_dir):
    with pytest.raises(SystemExit, match='No running wall matches'):
        grid.cmd_stop(argparse.Namespace(list=False, all=False, session='ghost'))


def test_stop_list_shows_running_walls(session_dir, monkeypatch, capsys):
    session.save('s1', _tiles(1, 2), {'layout': '2x1', 'files': 9})
    monkeypatch.setattr(session, 'pid_alive', lambda pid: True)
    grid.cmd_stop(argparse.Namespace(list=True, all=False, session=None))
    out = capsys.readouterr().out
    assert 's1' in out and '2/2 tiles' in out and '9 files' in out


def test_ctl_reports_when_no_tile_answers(session_dir, monkeypatch):
    session.save('s', _tiles(1))
    monkeypatch.setattr(session, 'latest_live', lambda: session.load('s'))
    monkeypatch.setattr(session, 'broadcast', lambda data, cmd: (0, 1))
    with pytest.raises(SystemExit, match='answered'):
        grid.cmd_ctl(argparse.Namespace(action='pause', value=None, session=None))


def test_ctl_sends_the_right_command_to_the_session(session_dir, monkeypatch, capsys):
    session.save('s', _tiles(1, 2))
    monkeypatch.setattr(session, 'latest_live', lambda: session.load('s'))
    sent = {}

    def fake_broadcast(data, command):
        sent['command'] = command
        return 2, 2

    monkeypatch.setattr(session, 'broadcast', fake_broadcast)
    grid.cmd_ctl(argparse.Namespace(action='speed', value='1.5', session=None))
    assert sent['command'] == ['set_property', 'speed', 1.5]
    assert 'all 2 tiles' in capsys.readouterr().out


# ---------------------------------------------------------------- playlists


def _make_playlists(directory, names):
    directory.mkdir(exist_ok=True)
    for i, name in enumerate(names):
        f = directory / name
        f.write_text('#EXTM3U\n', encoding='utf-8')
        os.utime(f, (1000 + i * 100, 1000 + i * 100))
    return directory


def test_describe_parses_a_self_describing_playlist_name(tmp_path):
    f = tmp_path / '260702_scrape_kpopfap_eunha_n99_1782978416.m3u'
    f.write_text('x', encoding='utf-8')
    entry = playlists.describe(str(f))
    assert entry.kind == 'scrape'
    assert entry.count == 99
    assert entry.label == 'kpopfap eunha'


def test_describe_falls_back_for_a_hand_made_playlist(tmp_path):
    f = tmp_path / 'MASTER.m3u'
    f.write_text('x', encoding='utf-8')
    entry = playlists.describe(str(f))
    assert entry.kind == '' and entry.count is None
    assert entry.label == 'MASTER.m3u'


def test_find_returns_newest_first_and_honours_the_filter(tmp_path):
    d = _make_playlists(tmp_path / 'pl', [
        '260101_scrape_alpha_n5_1.m3u',
        '260102_scrape_beta_n6_2.m3u',
        '260103_grid_alpha_n7_3.m3u',
    ])
    assert [p.name for p in playlists.find(str(d))][0] == '260103_grid_alpha_n7_3.m3u'
    assert len(playlists.find(str(d), pattern='alpha')) == 2
    assert len(playlists.find(str(d), limit=2)) == 2
    assert playlists.most_recent(str(d), 'beta').name == '260102_scrape_beta_n6_2.m3u'


def test_find_ignores_non_playlists_and_a_missing_directory(tmp_path):
    d = _make_playlists(tmp_path / 'pl', ['a_n1_1.m3u'])
    (d / 'notes.txt').write_text('x', encoding='utf-8')
    assert len(playlists.find(str(d))) == 1
    assert playlists.find(str(tmp_path / 'gone')) == []


def test_cmd_playlists_lists_and_can_print_bare_paths(tmp_path, capsys):
    d = _make_playlists(tmp_path / 'pl', ['260101_scrape_eunha_n99_1.m3u'])
    args = argparse.Namespace(playlist_dir=str(d), filter=None, limit=20, paths=False)
    playlists.cmd_playlists(args)
    out = capsys.readouterr().out
    assert 'eunha' in out and '99 entries' in out

    args.paths = True
    playlists.cmd_playlists(args)
    assert capsys.readouterr().out.strip().endswith('260101_scrape_eunha_n99_1.m3u')


def test_cmd_playlists_says_so_when_there_are_none(tmp_path, capsys):
    args = argparse.Namespace(playlist_dir=str(tmp_path / 'empty'), filter=None,
                              limit=20, paths=False)
    playlists.cmd_playlists(args)
    assert 'No playlists' in capsys.readouterr().out


def test_grid_recent_opens_the_newest_saved_playlist(tmp_path, monkeypatch, capsys):
    d = _make_playlists(tmp_path / 'pl', [
        '260101_scrape_old_n1_1.m3u', '260102_scrape_new_n1_2.m3u'])
    (tmp_path / 'a.mp4').write_text('x', encoding='utf-8')
    (d / '260102_scrape_new_n1_2.m3u').write_text(
        f'#EXTM3U\n{tmp_path / "a.mp4"}\n', encoding='utf-8')
    monkeypatch.setattr(playlists, 'DEFAULT_PLAYLIST_DIR', str(d))

    parser, _ = cli.build_parser()
    args = parser.parse_args(['grid', '--recent', '-n'])
    grid.cmd_grid(args)
    assert 'a.mp4' in capsys.readouterr().out


def test_grid_recent_with_no_match_says_what_to_do(tmp_path, monkeypatch):
    monkeypatch.setattr(playlists, 'DEFAULT_PLAYLIST_DIR', str(tmp_path / 'none'))
    parser, _ = cli.build_parser()
    args = parser.parse_args(['grid', '--recent', 'ghost', '-n'])
    with pytest.raises(SystemExit, match='No saved playlist'):
        grid.cmd_grid(args)


def test_grid_accepts_recent_as_its_only_input():
    """--recent is an input, so it must satisfy the 'needs an input' check."""
    parser, subs = cli.build_parser()
    args = parser.parse_args(['grid', '--recent'])
    cli.validate_args(args, subs['grid'], ['--recent'])   # must not raise


# ------------------------------------------------------------------ db verbs


def _seed_db(tmp_path, monkeypatch, rows):
    """rows: {name: (w, h)}. Returns the db path; every file exists on disk."""
    db_path = str(tmp_path / 'test.db')
    for name in rows:
        (tmp_path / name).write_text('x', encoding='utf-8')
    monkeypatch.setattr(media, 'probe_dimensions',
                        lambda p: rows[os.path.basename(p)])
    media_db.index_files([str(tmp_path / n) for n in rows], db_path=db_path)
    return db_path


def test_db_export_limit_counts_only_files_that_still_exist(tmp_path, monkeypatch,
                                                            capsys):
    """--limit was applied in SQL, before the existence filter, so it could
    return far fewer entries than asked for."""
    db_path = _seed_db(tmp_path, monkeypatch,
                       {'a.mp4': (100, 200), 'b.mp4': (100, 200),
                        'c.mp4': (100, 200), 'd.mp4': (100, 200)})
    os.remove(tmp_path / 'a.mp4')
    os.remove(tmp_path / 'b.mp4')
    out_file = tmp_path / 'out.m3u'
    args = argparse.Namespace(action='export', db=db_path, type='mixed',
                              portrait=False, landscape=False, limit=2,
                              order='path', search=None, min_height=None,
                              save=str(out_file), paths=[], recursive=False,
                              dry_run=False)
    media_db.cmd_db(args)
    assert 'Exported 2 entries' in capsys.readouterr().out
    assert len(out_file.read_text(encoding='utf-8').strip().splitlines()) == 3


def test_db_select_min_height_ignores_unprobed_rows(tmp_path, monkeypatch):
    db_path = _seed_db(tmp_path, monkeypatch,
                       {'big.mp4': (1920, 1080), 'small.mp4': (320, 240),
                        'unknown.mp4': (0, 0)})
    kept = media_db.db_select(db_path, min_height=1080)
    assert [os.path.basename(p) for p in kept] == ['big.mp4']


def test_db_select_search_matches_on_path(tmp_path, monkeypatch):
    db_path = _seed_db(tmp_path, monkeypatch,
                       {'kazuha.mp4': (100, 200), 'other.mp4': (100, 200)})
    kept = media_db.db_select(db_path, search='KAZU')     # case-insensitive
    assert [os.path.basename(p) for p in kept] == ['kazuha.mp4']


def test_db_select_orders_by_size(tmp_path, monkeypatch):
    db_path = _seed_db(tmp_path, monkeypatch,
                       {'small.mp4': (320, 240), 'big.mp4': (1920, 1080)})
    assert os.path.basename(
        media_db.db_select(db_path, order='largest')[0]) == 'big.mp4'
    assert os.path.basename(
        media_db.db_select(db_path, order='smallest')[0]) == 'small.mp4'


def test_db_prune_removes_only_vanished_entries(tmp_path, monkeypatch):
    db_path = _seed_db(tmp_path, monkeypatch,
                       {'here.mp4': (100, 200), 'gone.mp4': (100, 200)})
    os.remove(tmp_path / 'gone.mp4')

    # a dry run reports without touching anything
    assert [os.path.basename(p)
            for p in media_db.prune_missing(db_path, dry_run=True)] == ['gone.mp4']
    assert len(media_db.db_select(db_path)) == 2

    assert len(media_db.prune_missing(db_path)) == 1
    assert [os.path.basename(p)
            for p in media_db.db_select(db_path)] == ['here.mp4']


def test_db_search_reports_matches(tmp_path, monkeypatch, capsys):
    db_path = _seed_db(tmp_path, monkeypatch,
                       {'kazuha.mp4': (720, 1280), 'other.mp4': (100, 200)})
    args = argparse.Namespace(action='search', db=db_path, paths=['kazuha'],
                              limit=None, type='mixed', portrait=False,
                              landscape=False, order='path', search=None,
                              min_height=None, save=None, recursive=False,
                              dry_run=False)
    media_db.cmd_db(args)
    out = capsys.readouterr().out
    assert '1 match' in out and 'kazuha.mp4' in out and '720x1280' in out


def test_db_search_needs_something_to_look_for(tmp_path):
    args = argparse.Namespace(action='search', db=None, paths=[], limit=None)
    with pytest.raises(SystemExit, match='needs something to look for'):
        media_db.cmd_db(args)


# -------------------------------------------------- scrape -g inheritance


def test_scrape_grid_child_gets_this_runs_settings():
    """The child is a fresh process, so this run's config/cookies/db have to
    be handed to it explicitly or they are lost."""
    args = argparse.Namespace(config='C:/cfg.toml', profile=None,
                              cookies='firefox', db=None, append=['extra.m3u'])
    opts = scrape._grid_child_options(args)
    assert opts[:2] == ['--config', 'C:/cfg.toml']
    assert '--cookies' in opts and 'firefox' in opts
    assert '--no-shuffle' in opts        # -a ordered the playlist deliberately


def test_scrape_grid_child_inherits_the_default_profile():
    """[profiles.default] is the wall's house style -- speed, volume, layout --
    and applies to every grid launch, including one a scrape starts. Passing
    --no-profile here made 'scrape -g' ignore a configured speed."""
    args = argparse.Namespace(config='C:/cfg.toml', profile=None,
                              cookies=None, db=None, append=None)
    assert '--no-profile' not in scrape._grid_child_options(args)


def test_scrape_grid_child_forwards_an_explicit_profile():
    args = argparse.Namespace(config=None, profile='wall', cookies=None,
                              db='other.db', append=None)
    opts = scrape._grid_child_options(args)
    assert '--profile' in opts and 'wall' in opts
    assert '--no-profile' not in opts
    assert '--db' in opts and 'other.db' in opts
    assert '--no-shuffle' not in opts


def test_no_profile_suppresses_the_automatic_default_profile(tmp_path, monkeypatch):
    """What --no-profile is for: the config's [profiles.default] must not
    reach a grid launched on the scrape's behalf."""
    cfg = tmp_path / 'c.toml'
    cfg.write_text('[profiles.default]\nspeed = 0.5\ngrid = "3x1"\n', encoding='utf-8')
    (tmp_path / 'a.mp4').write_text('x', encoding='utf-8')

    captured = {}
    monkeypatch.setattr(grid, 'cmd_grid', lambda a: captured.update(vars(a)))

    monkeypatch.setattr(sys, 'argv',
                        ['coomplexer', 'grid', str(tmp_path), '--config', str(cfg)])
    cli.main()
    assert captured['speed'] == 0.5          # profile applies normally

    captured.clear()
    monkeypatch.setattr(sys, 'argv',
                        ['coomplexer', 'grid', str(tmp_path), '--config', str(cfg),
                         '--no-profile'])
    cli.main()
    assert captured['speed'] == 1.0          # ...but not with --no-profile


# ------------------------------------------------------------- quickstart


def test_bare_coomplexer_prints_a_quickstart_not_an_argparse_error(
        monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['coomplexer'])
    cli.main()                                # must not raise SystemExit
    out = capsys.readouterr().out
    assert 'coomplexer grid --recent' in out
    assert 'coomplexer ctl pause' in out
    assert '--verbose' in out


def test_native_ffmpeg_logging_follows_the_verbosity_flags():
    """PyAV logs from libav straight to stderr, underneath python logging, so
    -q could not silence 'moov atom not found'."""
    if not media.PYAV_AVAILABLE:
        pytest.skip('PyAV not installed')
    import av
    media.set_native_log_level(quiet=True)
    assert av.logging.get_level() == av.logging.FATAL
    media.set_native_log_level(verbose=True)
    assert av.logging.get_level() == av.logging.VERBOSE
    media.set_native_log_level()
    assert av.logging.get_level() == av.logging.ERROR


# -------------------------------------------------------- taskbar / geometry


class FakeMonitor:
    def __init__(self, x=0, y=0, width=3840, height=2400, name='FAKE'):
        self.x, self.y, self.width, self.height, self.name = x, y, width, height, name


def test_grid_default_layout_is_3x1():
    parser, _ = cli.build_parser()
    assert parser.parse_args(['grid', '.']).grid == (3, 1)


def test_tile_entries_deal_round_robin_by_default():
    files = ['a', 'b', 'c', 'd', 'e']
    dealt = [grid.tile_entries(files, 3, i) for i in range(3)]
    assert dealt == [['a', 'd'], ['b', 'e'], ['c']]
    # the whole wall is the input exactly once: no gaps, no duplicates
    assert sorted(f for share in dealt for f in share) == files


def test_no_split_hands_every_tile_the_whole_list(monkeypatch):
    files = ['a', 'b', 'c', 'd']
    monkeypatch.setattr(grid.random, 'shuffle', lambda seq: seq.reverse())
    every = [grid.tile_entries(files, 3, i, split=False) for i in range(3)]
    assert all(sorted(share) == files for share in every)
    assert all(share == ['d', 'c', 'b', 'a'] for share in every)  # shuffled per tile
    assert files == ['a', 'b', 'c', 'd']            # the caller's list is untouched
    # --no-shuffle: the tiles mirror one order instead of finding their own
    assert grid.tile_entries(files, 3, 1, split=False, shuffle=False) == files


def test_no_split_fills_every_tile_even_with_fewer_files_than_tiles(
        session_dir, tmp_path, monkeypatch):
    """A round-robin deal trims the wall to the file count, or the extra tiles
    would come up empty. With the whole list in each tile there is nothing to
    trim: two files still fill a 3x1."""
    monkeypatch.setattr(grid, 'pick_monitors', lambda d: [FakeMonitor()])
    monkeypatch.setattr(grid, 'monitor_work_area', lambda m: None)
    monkeypatch.setattr(grid, 'hide_taskbar_for_wall',
                        lambda requested, monitors=(): (False, None))
    monkeypatch.setattr(grid, 'pin_window', lambda pid, tile: None)
    monkeypatch.setattr(grid.subprocess, 'Popen',
                        lambda *a, **kw: types.SimpleNamespace(pid=7))
    args = argparse.Namespace(display=[1], grid=(3, 1), tiles=None, speed=1.0,
                              volume=0, duration=10, no_loop=False, fit=False,
                              cookies=None, log=False, mpv_arg=None,
                              hide_taskbar=False, no_split=True, no_shuffle=True)
    files = [str(tmp_path / 'a.mp4'), str(tmp_path / 'b.mp4')]
    grid.launch_grid(files, args)

    saved = session.all_sessions()[0]
    assert len(saved['tiles']) == 3
    for tile in saved['tiles']:
        written = pathlib.Path(tile['playlist']).read_text(encoding='utf-8')
        assert written.splitlines() == ['#EXTM3U', *files]


def test_grid_no_split_flag_and_config_key(tmp_path, monkeypatch):
    parser, _ = cli.build_parser()
    assert parser.parse_args(['grid', '.']).no_split is False
    assert parser.parse_args(['grid', '.', '--no-split']).no_split is True

    cfg = tmp_path / 'c.toml'
    cfg.write_text('[grid]\nno-split = true\n', encoding='utf-8')
    (tmp_path / 'a.mp4').write_text('x', encoding='utf-8')
    captured = {}
    monkeypatch.setattr(grid, 'cmd_grid', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', ['coomplexer', 'grid', str(tmp_path),
                                      '--config', str(cfg), '--no-profile'])
    cli.main()
    assert captured['no_split'] is True


def test_tiles_avoid_the_taskbar_strip_when_it_is_visible(monkeypatch):
    """Measuring against the full screen pushed the bottom row under the
    taskbar, so the wall came up a strip short and the rows misaligned."""
    monitor = FakeMonitor(height=2400)
    monkeypatch.setattr(grid, 'monitor_work_area',
                        lambda m: grid.Area(0, 0, 3840, 2280))   # 120px taskbar

    area = grid.tiling_area(monitor, taskbar_hidden=False)
    assert (area.height, area.width) == (2280, 3840)
    tiles = grid.make_tiles(area, 1, 2)
    assert tiles[-1].y + tiles[-1].h == 2280      # nothing under the taskbar


def test_tiles_use_the_whole_screen_once_the_taskbar_is_hidden(monkeypatch):
    monitor = FakeMonitor(height=2400)
    monkeypatch.setattr(grid, 'monitor_work_area',
                        lambda m: grid.Area(0, 0, 3840, 2280))
    area = grid.tiling_area(monitor, taskbar_hidden=True)
    assert area.height == 2400
    tiles = grid.make_tiles(area, 1, 2)
    assert tiles[-1].y + tiles[-1].h == 2400


def test_tiling_falls_back_to_the_full_rect_when_the_work_area_is_unknown(
        monkeypatch):
    """Non-Windows, or a monitor Windows will not report on."""
    monkeypatch.setattr(grid, 'monitor_work_area', lambda m: None)
    area = grid.tiling_area(FakeMonitor(), taskbar_hidden=False)
    assert (area.width, area.height) == (3840, 2400)


def test_tiles_tile_the_area_exactly_with_no_gaps(monkeypatch):
    """Every row/column edge must meet its neighbour: rounding that leaves a
    pixel between tiles is visible as a seam across the wall."""
    monkeypatch.setattr(grid, 'monitor_work_area', lambda m: None)
    area = grid.tiling_area(FakeMonitor(width=1919, height=1079), False)
    tiles = grid.make_tiles(area, 3, 2)
    xs = sorted({t.x for t in tiles})
    for x in xs[1:]:
        left = [t for t in tiles if t.x + t.w == x]
        assert left, f'gap before column at x={x}'
    assert max(t.x + t.w for t in tiles) == area.x + area.width
    assert max(t.y + t.h for t in tiles) == area.y + area.height


def test_hide_taskbar_is_a_no_op_when_not_requested(monkeypatch):
    called = []
    monkeypatch.setattr(grid, 'set_taskbar_visible', lambda v: called.append(v))
    assert grid.hide_taskbar_for_wall(False) == (False, None)
    assert not called


def test_hide_taskbar_warns_instead_of_pretending_off_windows(monkeypatch, caplog):
    monkeypatch.setattr(grid.sys, 'platform', 'linux')
    with caplog.at_level('WARNING', logger='coomplexer'):
        assert grid.hide_taskbar_for_wall(True) == (False, None)
    assert any('Windows-only' in r.message for r in caplog.records)


def test_hide_taskbar_reports_hidden_even_if_it_was_already_hidden(monkeypatch):
    """Already hidden still counts as hidden for tiling and for the session
    record; only the restore decision cares who hid it."""
    monkeypatch.setattr(grid.sys, 'platform', 'win32')
    monkeypatch.setattr(grid, 'set_taskbar_visible', lambda visible: 0)
    monkeypatch.setattr(grid, 'get_work_area', lambda: (0, 0, 3840, 2280))
    monkeypatch.setattr(grid, 'set_work_area', lambda rect, notify=True: True)
    hidden, saved = grid.hide_taskbar_for_wall(True, [FakeMonitor()])
    assert hidden is True
    assert saved == [0, 0, 3840, 2280]      # recorded so stop can hand it back


def test_stop_restores_the_taskbar_when_the_last_wall_using_it_closes(
        session_dir, monkeypatch, capsys):
    session.save('w1', _tiles(10), {'taskbar_hidden': True})
    monkeypatch.setattr(session, 'pid_alive', lambda pid: pid == 10)
    monkeypatch.setattr(session, 'latest_live', lambda: session.load('w1'))
    monkeypatch.setattr(session, 'send', lambda path, cmd: None)
    monkeypatch.setattr(grid, '_kill_pid', lambda pid: None)
    restored = []
    monkeypatch.setattr(grid, 'set_taskbar_visible',
                        lambda visible: restored.append(visible) or 1)

    grid.cmd_stop(argparse.Namespace(list=False, all=False, session=None))
    assert restored == [True]


def test_stop_leaves_the_taskbar_hidden_while_another_wall_wants_it(
        session_dir, monkeypatch):
    session.save('keep', _tiles(20), {'taskbar_hidden': True})
    session.save('going', _tiles(21), {'taskbar_hidden': True})
    monkeypatch.setattr(session, 'pid_alive', lambda pid: pid in {20, 21})
    monkeypatch.setattr(session, 'latest_live', lambda: session.load('going'))
    monkeypatch.setattr(session, 'send', lambda path, cmd: None)
    monkeypatch.setattr(grid, '_kill_pid', lambda pid: None)
    restored = []
    monkeypatch.setattr(grid, 'set_taskbar_visible',
                        lambda visible: restored.append(visible) or 1)

    grid.cmd_stop(argparse.Namespace(list=False, all=False, session=None))
    assert restored == [], 'the surviving wall still wants the taskbar hidden'


def test_stop_all_always_restores_the_taskbar(session_dir, monkeypatch):
    """--all is the escape hatch for a taskbar stranded by a wall that was
    closed some other way."""
    monkeypatch.setattr(grid, '_sweep_all_tiles', lambda: 0)
    restored = []
    monkeypatch.setattr(grid, 'set_taskbar_visible',
                        lambda visible: restored.append(visible) or 1)
    grid.cmd_stop(argparse.Namespace(list=False, all=True, session=None))
    assert restored == [True]


def test_hide_taskbar_flag_and_config_key(tmp_path, monkeypatch):
    parser, _ = cli.build_parser()
    assert parser.parse_args(['grid', '.']).hide_taskbar is False
    assert parser.parse_args(['grid', '.', '--hide-taskbar']).hide_taskbar is True
    assert parser.parse_args(['grid', '.', '--no-hide-taskbar']).hide_taskbar is False

    cfg = tmp_path / 'c.toml'
    cfg.write_text('[grid]\nhide-taskbar = true\n', encoding='utf-8')
    (tmp_path / 'a.mp4').write_text('x', encoding='utf-8')
    captured = {}
    monkeypatch.setattr(grid, 'cmd_grid', lambda a: captured.update(vars(a)))
    monkeypatch.setattr(sys, 'argv', ['coomplexer', 'grid', str(tmp_path),
                                      '--config', str(cfg), '--no-profile'])
    cli.main()
    assert captured['hide_taskbar'] is True


def test_launch_records_whether_it_hid_the_taskbar(session_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(grid, 'pick_monitors', lambda d: [FakeMonitor()])
    monkeypatch.setattr(grid, 'monitor_work_area', lambda m: None)
    monkeypatch.setattr(grid, 'hide_taskbar_for_wall',
                        lambda requested, monitors=(): (requested, [0, 0, 100, 90]))
    monkeypatch.setattr(grid, 'pin_window', lambda pid, tile: None)

    class FakeProc:
        pid = 4321

    monkeypatch.setattr(grid.subprocess, 'Popen', lambda *a, **kw: FakeProc())
    args = argparse.Namespace(display=[1], grid=(1, 1), tiles=None, speed=1.0,
                              volume=0, duration=10, no_loop=False, fit=False,
                              cookies=None, log=False, mpv_arg=None,
                              hide_taskbar=True)
    grid.launch_grid([str(tmp_path / 'a.mp4')], args)
    saved = session.all_sessions()[0]
    assert saved['taskbar_hidden'] is True
    assert saved['work_area'] == [0, 0, 100, 90]
    assert saved['tiles'][0]['pid'] == 4321


def test_claiming_the_work_area_must_not_broadcast_the_change(monkeypatch):
    """Measured on Windows: with WM_SETTINGCHANGE broadcast, the taskbar
    re-registers its appbar and takes the strip straight back, leaving
    --hide-taskbar tiles clamped to the old work area. Notify on restore,
    never on claim."""
    monkeypatch.setattr(grid.sys, 'platform', 'win32')
    monkeypatch.setattr(grid, 'get_work_area', lambda: (0, 0, 3840, 2280))
    monkeypatch.setattr(grid, 'set_taskbar_visible', lambda visible: 1)
    calls = []
    monkeypatch.setattr(grid, 'set_work_area',
                        lambda rect, notify=True: calls.append((rect, notify)))

    grid.hide_taskbar_for_wall(True, [FakeMonitor(width=3840, height=2400)])
    assert calls == [((0, 0, 3840, 2400), False)]

    calls.clear()
    grid.restore_work_area([0, 0, 3840, 2280])
    assert calls == [((0, 0, 3840, 2280), True)], 'restore must notify'


def test_primary_full_rect_prefers_the_flagged_primary_monitor():
    primary = FakeMonitor(x=-1920, y=0, width=1920, height=1080)
    primary.is_primary = True
    other = FakeMonitor(x=0, y=0, width=3840, height=2400)
    other.is_primary = False
    assert grid._primary_full_rect([other, primary]) == (-1920, 0, 0, 1080)
    # with no flag at all, the monitor at the origin is the primary one
    plain = FakeMonitor(x=0, y=0, width=3840, height=2400)
    assert grid._primary_full_rect([plain]) == (0, 0, 3840, 2400)


def test_committed_example_config_matches_what_init_generates():
    """config.example.toml is checked in so the repo shows the real defaults.
    It is generated by `config --init`, so it silently goes stale whenever a
    new key is added to SAMPLE_CONFIG unless something checks."""
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    example = repo_root / 'config.example.toml'
    assert example.exists(), 'config.example.toml is missing from the repo root'
    assert example.read_text(encoding='utf-8') == config.SAMPLE_CONFIG, (
        'config.example.toml has drifted from SAMPLE_CONFIG -- regenerate it:\n'
        '  coomplexer config --init --force --config config.example.toml')


def test_example_config_is_valid_and_every_key_is_accepted():
    """A sample nobody can load is worse than no sample: parse it and push
    every table through the same validation real config goes through."""
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    cfg = config.load_config(str(repo_root / 'config.example.toml'))
    assert set(cfg) >= {'scrape', 'grid', 'db', 'stack', 'profiles'}

    _, subs = cli.build_parser()
    for command in ('scrape', 'grid', 'db', 'stack'):
        config.config_defaults(command, subs[command], cfg[command], 'example')

    # every shipped profile must load against the command it documents, or
    # --profile fails on a bundle the sample itself suggested
    for profile, command in (('default', 'grid'), ('portrait-wall', 'grid'),
                             ('quick-look', 'scrape')):
        config.config_defaults(command, subs[command],
                               cfg['profiles'][profile], f'profile {profile}')


def test_readme_version_badge_matches_the_package_version():
    """The README's release badge is hand-written, so it drifts silently on
    every version bump unless something checks."""
    from coomplexer import __version__
    readme = (pathlib.Path(__file__).resolve().parent.parent / 'README.md')
    text = readme.read_text(encoding='utf-8')
    badges = re.findall(r'img\.shields\.io/badge/release-v([\d.]+)-', text)
    assert badges, 'no release badge found in README.md'
    assert badges == [__version__] * len(badges), (
        f'README release badge says {badges} but __version__ is {__version__}; '
        f'update the badge in README.md')


# ------------------------------------------------- the playlists launch picker


@pytest.mark.parametrize('answer, expected', [
    ('1', (1, [])),
    ('  3  ', (3, [])),
    ('2 -g 2x2', (2, ['-g', '2x2'])),
    ('2 -g 2x2 -s 0.5 --no-shuffle', (2, ['-g', '2x2', '-s', '0.5', '--no-shuffle'])),
    ('1 --mpv-arg "--vo=gpu-next"', (1, ['--mpv-arg', '--vo=gpu-next'])),
])
def test_parse_selection_reads_a_number_and_grid_flags(answer, expected):
    assert playlists.parse_selection(answer, 20) == expected


@pytest.mark.parametrize('answer', ['q', 'Q', 'quit', 'exit', 'q -g 2x2'])
def test_parse_selection_quit_words(answer):
    assert playlists.parse_selection(answer, 20) is None


@pytest.mark.parametrize('answer, message', [
    ('', 'Enter a number'),
    ('abc', 'not a playlist number'),
    ('0', 'between 1 and 5'),
    ('6', 'between 1 and 5'),
    ('-1', 'between 1 and 5'),
    ('2 "unclosed', 'Could not read that'),
])
def test_parse_selection_rejects_bad_input_with_a_usable_message(answer, message):
    with pytest.raises(ValueError, match=message):
        playlists.parse_selection(answer, 5)


def test_grid_options_are_read_from_the_real_parser():
    """Hand-listing the flags would go stale the next time grid gains one."""
    options = playlists.grid_options()
    assert '--grid' in options and '-g' in options
    assert '--hide-taskbar' in options        # added in 1.9, never listed here
    assert '-h' not in options and '--help' not in options
    assert options['-t'] == ['images', 'videos', 'mixed']   # choices come through
    assert options['-g'] == list(playlists.LAYOUT_SUGGESTIONS)


@pytest.mark.parametrize('text, expected_head', [
    ('', '1'),
    ('1', '1'),
    ('2 ', '--append'),
    ('2 --gr', '--grid'),
])
def test_completions_follow_the_cursor_position(text, expected_head):
    got = playlists.completions_for(text, 20)
    assert got and got[0] == expected_head


def test_completions_offer_a_flags_own_values():
    assert playlists.completions_for('2 -t ', 20) == ['images', 'videos', 'mixed']
    assert playlists.completions_for('2 -t v', 20) == ['videos']
    assert playlists.completions_for('2 -g ', 20) == list(playlists.LAYOUT_SUGGESTIONS)


def test_completions_offer_numbers_only_while_on_the_first_word():
    numbers = playlists.completions_for('', 3)
    assert numbers == ['1', '2', '3', 'q']
    assert '--grid' not in numbers


def _entries(n=3):
    return [playlists.Playlist(path=f'/pl/{i}.m3u', name=f'{i}.m3u', mtime=i)
            for i in range(1, n + 1)]


def test_choose_playlist_returns_the_entry_and_its_flags(capsys):
    entries = _entries()
    chosen, extra = playlists.choose_playlist(entries, reader=lambda: '2 -g 2x2')
    assert chosen is entries[1]
    assert extra == ['-g', '2x2']


def test_choose_playlist_reprompts_instead_of_dying_on_bad_input(capsys):
    answers = iter(['nope', '9', '1'])
    chosen, extra = playlists.choose_playlist(_entries(), reader=lambda: next(answers))
    assert chosen.name == '1.m3u' and extra == []
    out = capsys.readouterr().out
    assert 'not a playlist number' in out and 'between 1 and 3' in out


@pytest.mark.parametrize('reader', [
    lambda: 'q',
    lambda: (_ for _ in ()).throw(EOFError),
    lambda: (_ for _ in ()).throw(KeyboardInterrupt),
])
def test_choose_playlist_backs_out_cleanly(reader):
    """Ctrl-C and Ctrl-D at the prompt mean 'never mind', not a traceback."""
    assert playlists.choose_playlist(_entries(), reader=reader) is None


def test_launch_playlist_goes_back_through_the_cli(monkeypatch, capsys):
    """Launching via `coomplexer grid` rather than cmd_grid keeps config.toml
    layering, profiles and flag validation."""
    seen = {}

    def fake_run(command, *a, **kw):
        seen['command'] = command
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(playlists.subprocess, 'run', fake_run)
    entry = playlists.Playlist(path='/pl/a.m3u', name='a.m3u', mtime=1)
    assert playlists.launch_playlist(entry, ['-g', '2x2']) == 0
    assert seen['command'][1:] == ['-m', 'coomplexer', 'grid', '/pl/a.m3u', '-g', '2x2']
    assert seen['command'][0] == sys.executable


def test_launch_playlist_reports_a_missing_launcher(monkeypatch, capsys):
    def boom(command, *a, **kw):
        raise FileNotFoundError
    monkeypatch.setattr(playlists.subprocess, 'run', boom)
    entry = playlists.Playlist(path='/pl/a.m3u', name='a.m3u', mtime=1)
    assert playlists.launch_playlist(entry, []) == 1
    assert 'Could not start' in capsys.readouterr().out


@pytest.mark.parametrize('flag, stdin_tty, stdout_tty, expected', [
    (True, False, False, True),      # explicit --interactive wins
    (False, True, True, False),      # explicit --no-interactive wins
    (None, True, True, True),        # auto: both terminals
    (None, True, False, False),      # `playlists | less` must not prompt
    (None, False, True, False),      # no keyboard to answer with
])
def test_interactive_is_auto_but_overridable(monkeypatch, flag, stdin_tty,
                                             stdout_tty, expected):
    monkeypatch.setattr(playlists.sys, 'stdin',
                        types.SimpleNamespace(isatty=lambda: stdin_tty))
    monkeypatch.setattr(playlists.sys, 'stdout',
                        types.SimpleNamespace(isatty=lambda: stdout_tty))
    args = argparse.Namespace(interactive=flag)
    assert playlists.interactive_wanted(args) is expected


def test_cmd_playlists_without_a_terminal_lists_and_exits(tmp_path, capsys):
    d = _make_playlists(tmp_path / 'pl', ['260101_scrape_aurora_n9_1.m3u'])
    args = argparse.Namespace(playlist_dir=str(d), filter=None, limit=20,
                              paths=False, interactive=False)
    playlists.cmd_playlists(args)          # must not raise SystemExit or prompt
    out = capsys.readouterr().out
    assert 'aurora' in out and 'grid --recent' in out


def test_cmd_playlists_launches_the_choice(tmp_path, monkeypatch, capsys):
    d = _make_playlists(tmp_path / 'pl', ['260101_scrape_aurora_n9_1.m3u'])
    monkeypatch.setattr(playlists, 'choose_playlist',
                        lambda entries: (entries[0], ['-g', '3x1']))
    launched = {}
    monkeypatch.setattr(playlists, 'launch_playlist',
                        lambda entry, extra: launched.update(name=entry.name,
                                                             extra=extra) or 0)
    args = argparse.Namespace(playlist_dir=str(d), filter=None, limit=20,
                              paths=False, interactive=True)
    with pytest.raises(SystemExit) as exc:
        playlists.cmd_playlists(args)
    assert exc.value.code == 0
    assert launched == {'name': '260101_scrape_aurora_n9_1.m3u',
                        'extra': ['-g', '3x1']}


def test_prompt_falls_back_to_input_without_prompt_toolkit(monkeypatch):
    """The picker still works when the optional extra is not installed; it
    just loses completion."""
    monkeypatch.setitem(sys.modules, 'prompt_toolkit', None)
    monkeypatch.setattr('builtins.input', lambda prompt='': '2 -g 2x2')
    assert playlists._prompt_with_completion(5) == '2 -g 2x2'


# --------------------------------------------------------- named wall groups


def _named(session_id, name, pids, displays=(1,), created=0.0):
    return {'id': session_id, 'name': name, 'created': created,
            'displays': list(displays),
            'tiles': [{'index': i, 'pid': p, 'ipc': f'pipe-{session_id}-{i}'}
                      for i, p in enumerate(pids)]}


def _live(monkeypatch, sessions):
    monkeypatch.setattr(session, 'live_sessions', lambda: sessions)
    monkeypatch.setattr(session, 'pid_alive', lambda pid: True)


def test_groups_bucket_walls_by_name_with_unnamed_last(monkeypatch):
    walls = [_named('a', 'office', [1], created=3),
             _named('b', '', [2], created=2),
             _named('c', 'office', [3], created=1)]
    _live(monkeypatch, walls)
    buckets = session.groups()
    assert list(buckets) == ['office', session.UNNAMED]
    assert [w['id'] for w in buckets['office']] == ['a', 'c']


def test_resolve_matches_id_then_name_then_prefix(monkeypatch):
    walls = [_named('6a66dec792f4', 'office', [1]),
             _named('6a66e0673928', 'office', [2]),
             _named('7b00112233', 'lounge', [3])]
    _live(monkeypatch, walls)

    assert [w['id'] for w in session.resolve('6a66dec792f4')] == ['6a66dec792f4']
    # a name is the whole group, which is the point of naming walls
    assert [w['id'] for w in session.resolve('office')] == ['6a66dec792f4', '6a66e0673928']
    assert [w['id'] for w in session.resolve('OFFICE')] == ['6a66dec792f4', '6a66e0673928']
    assert [w['id'] for w in session.resolve('7b00')] == ['7b00112233']
    assert session.resolve('nope') == []
    assert session.resolve('') == []


def test_an_exact_id_wins_over_a_name_that_looks_like_one(monkeypatch):
    """A wall named after another wall's id must not hijack it."""
    walls = [_named('abc123', '', [1]), _named('def456', 'abc123', [2])]
    _live(monkeypatch, walls)
    assert [w['id'] for w in session.resolve('abc123')] == ['abc123']


def test_launch_records_the_name_and_the_displays(session_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(grid, 'pick_monitors', lambda d: [FakeMonitor()])
    monkeypatch.setattr(grid, 'monitor_indices', lambda picked: [2])
    monkeypatch.setattr(grid, 'monitor_work_area', lambda m: None)
    monkeypatch.setattr(grid, 'hide_taskbar_for_wall',
                        lambda requested, monitors=(): (False, None))
    monkeypatch.setattr(grid, 'pin_window', lambda pid, tile: None)
    monkeypatch.setattr(grid.subprocess, 'Popen',
                        lambda *a, **kw: types.SimpleNamespace(pid=99))
    args = argparse.Namespace(display=[2], grid=(1, 1), tiles=None, speed=1.0,
                              volume=0, duration=10, no_loop=False, fit=False,
                              cookies=None, log=False, mpv_arg=None,
                              hide_taskbar=False, name='office')
    grid.launch_grid([str(tmp_path / 'a.mp4')], args)
    saved = session.all_sessions()[0]
    assert saved['name'] == 'office'
    assert saved['displays'] == [2]


def test_format_displays_reads_naturally():
    assert grid.format_displays([1]) == 'display 1'
    assert grid.format_displays([1, 2]) == 'displays 1,2'
    assert grid.format_displays([]) == ''
    assert grid.format_displays(None) == ''


def test_listing_shows_the_group_its_displays_and_its_size(monkeypatch, capsys):
    walls = [_named('a', 'office', [1, 2], displays=[1], created=2),
             _named('b', 'office', [3], displays=[2], created=1)]
    _live(monkeypatch, walls)
    assert grid.print_wall_listing() is True
    out = capsys.readouterr().out
    assert 'office' in out
    assert 'displays 1,2' in out          # the group spans both screens
    assert '2 walls' in out and '3 tiles' in out
    assert 'display 1' in out and 'display 2' in out   # and each wall's own


def test_listing_says_so_when_nothing_runs(monkeypatch, capsys):
    monkeypatch.setattr(session, 'live_sessions', lambda: [])
    assert grid.print_wall_listing() is False
    assert 'No grid sessions are running' in capsys.readouterr().out


def test_ctl_list_prints_the_grouped_listing(monkeypatch, capsys):
    _live(monkeypatch, [_named('a', 'office', [1])])
    grid.cmd_ctl(argparse.Namespace(action='list', value=None, session=None, all=False))
    out = capsys.readouterr().out
    assert 'office' in out and 'ctl pause -S office' in out


def test_ctl_broadcasts_to_every_wall_in_a_group(monkeypatch, capsys):
    walls = [_named('a', 'office', [1, 2]), _named('b', 'office', [3])]
    _live(monkeypatch, walls)
    sent = []

    def fake_broadcast(data, command):
        sent.append((data['id'], command))
        return len(data['tiles']), len(data['tiles'])

    monkeypatch.setattr(session, 'broadcast', fake_broadcast)
    grid.cmd_ctl(argparse.Namespace(action='pause', value=None,
                                    session='office', all=False))
    assert [s[0] for s in sent] == ['a', 'b']
    assert sent[0][1] == ['set_property', 'pause', True]
    out = capsys.readouterr().out
    assert "group 'office' (2 walls)" in out and 'all 3 tiles' in out


def test_ctl_all_targets_every_wall(monkeypatch, capsys):
    _live(monkeypatch, [_named('a', 'office', [1]), _named('b', 'lounge', [2])])
    monkeypatch.setattr(session, 'broadcast', lambda data, cmd: (1, 1))
    grid.cmd_ctl(argparse.Namespace(action='toggle', value=None,
                                    session=None, all=True))
    assert '2 walls' in capsys.readouterr().out


def test_ctl_stop_closes_a_whole_group_at_once(monkeypatch, capsys):
    walls = [_named('a', 'office', [1, 2]), _named('b', 'office', [3])]
    _live(monkeypatch, walls)
    closed = []
    monkeypatch.setattr(grid, '_stop_session',
                        lambda data: closed.append(data['id']) or len(data['tiles']))
    monkeypatch.setattr(grid, 'restore_taskbar_if_unused', lambda saved=None: None)
    grid.cmd_ctl(argparse.Namespace(action='stop', value=None,
                                    session='office', all=False))
    assert closed == ['a', 'b']
    assert "group 'office' (2 walls)" in capsys.readouterr().out


def test_ctl_rejects_an_unknown_selector(monkeypatch):
    _live(monkeypatch, [_named('a', 'office', [1])])
    with pytest.raises(SystemExit, match='No running wall matches'):
        grid.cmd_ctl(argparse.Namespace(action='pause', value=None,
                                        session='ghost', all=False))


def test_stop_by_group_name_closes_every_wall_in_it(monkeypatch, capsys):
    walls = [_named('a', 'office', [1]), _named('b', 'office', [2]),
             _named('c', 'lounge', [3])]
    _live(monkeypatch, walls)
    closed = []
    monkeypatch.setattr(grid, '_stop_session',
                        lambda data: closed.append(data['id']) or 1)
    monkeypatch.setattr(grid, 'restore_taskbar_if_unused', lambda saved=None: None)
    grid.cmd_stop(argparse.Namespace(list=False, all=False, session='office'))
    assert closed == ['a', 'b'], 'the lounge wall must be left alone'


def test_ctl_list_and_stop_take_no_value():
    """`list` and `stop` are handled by cmd_ctl, never sent to mpv."""
    assert 'list' in grid.CTL_ACTIONS and 'stop' in grid.CTL_ACTIONS
    assert 'list' not in grid.CTL_COMMANDS and 'stop' not in grid.CTL_COMMANDS


def test_ctl_parser_accepts_the_new_actions_and_targets():
    parser, _ = cli.build_parser()
    assert parser.parse_args(['ctl', 'list']).action == 'list'
    assert parser.parse_args(['ctl', 'stop', '-S', 'office']).session == 'office'
    assert parser.parse_args(['ctl', 'pause', '--all']).all is True
    assert parser.parse_args(['grid', '.', '--name', 'office']).name == 'office'


def test_ctl_session_and_all_are_mutually_exclusive(capsys):
    parser, _ = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(['ctl', 'pause', '-S', 'office', '--all'])
    assert 'not allowed with' in capsys.readouterr().err


# ------------------------------------------------------- rearranging a wall

def _wall(*geoms, session_id='w1'):
    """A live wall whose tile i sits at geoms[i]."""
    return {'id': session_id, 'name': '', 'created': 100.0,
            'tiles': [{'index': i, 'pid': 100 + i, 'ipc': f'pipe-{i}',
                       'playlist': f'p{i}.m3u', 'geom': g}
                      for i, g in enumerate(geoms)]}


ROW = ('480x270+0+0', '480x270+500+0', '480x270+1000+0')          # a 3x1
BLOCK = ('480x270+0+0', '480x270+500+0',                          # a 2x2
         '480x270+0+300', '480x270+500+300')


def _pairs(*geoms):
    """(record, Tile) pairs straight from geometries, skipping the liveness
    filter -- visual_order and neighbour are pure and deserve pure tests."""
    return [(record, grid.Tile.parse(record['geom']))
            for record in _wall(*geoms)['tiles']]


def _ns(action, value=None, value2=None):
    return argparse.Namespace(action=action, value=value, value2=value2,
                              session=None, all=False)


def _moved(monkeypatch, data, args):
    """Run a rearrangement, capturing what would have been pinned."""
    pinned = []
    monkeypatch.setattr(grid, 'pin_window',
                        lambda pid, tile: pinned.append((pid, tile.geometry)))
    monkeypatch.setattr(session, 'pid_alive', lambda pid: True)
    monkeypatch.setattr(session, 'save', lambda *a, **k: None)
    monkeypatch.setattr(sys, 'platform', 'win32')
    grid.cmd_layout(args, [data])
    return dict(pinned)


def test_tile_geometry_round_trips():
    tile = grid.Tile(x=12, y=34, w=560, h=780)
    assert grid.Tile.parse(tile.geometry) == tile
    assert grid.Tile.parse('480x270+-8+-8') == grid.Tile(x=-8, y=-8, w=480, h=270)
    with pytest.raises(ValueError):
        grid.Tile.parse('not a rect')


def test_visual_order_is_reading_order():
    ordered = [r['index'] for r, _ in grid.visual_order(_pairs(*BLOCK))]
    assert ordered == [0, 1, 2, 3]
    # scrambled input, same answer
    scrambled = grid.visual_order(_pairs(*reversed(BLOCK)))
    assert [t.geometry for _, t in scrambled] == list(BLOCK)


@pytest.mark.parametrize('index, direction, expected', [
    (1, 'left', 0), (1, 'right', 2), (0, 'left', None), (2, 'right', None),
    (0, 'up', None), (0, 'down', None),          # a 3x1 has no rows to cross
])
def test_neighbour_in_a_row(index, direction, expected):
    assert grid.neighbour(_pairs(*ROW), index, direction) == expected


@pytest.mark.parametrize('index, direction, expected', [
    (0, 'right', 1), (0, 'down', 2), (3, 'up', 1), (3, 'left', 2),
    (0, 'up', None), (1, 'right', None),
])
def test_neighbour_in_a_block_never_goes_diagonal(index, direction, expected):
    assert grid.neighbour(_pairs(*BLOCK), index, direction) == expected


def test_swap_two_tiles_by_index(monkeypatch):
    data = _wall(*ROW)
    pinned = _moved(monkeypatch, data, _ns('swap', '1', '2'))
    assert pinned == {101: ROW[2], 102: ROW[1]}
    # the manifest now describes the new arrangement
    assert [t['geom'] for t in data['tiles']] == [ROW[0], ROW[2], ROW[1]]


def test_swap_with_a_direction(monkeypatch):
    """The gesture from a tile: 'trade places with the one on my left'."""
    data = _wall(*ROW)
    pinned = _moved(monkeypatch, data, _ns('swap', '2', 'left'))
    assert pinned == {102: ROW[1], 101: ROW[2]}


def test_swap_at_the_edge_is_refused(monkeypatch):
    monkeypatch.setattr(session, 'pid_alive', lambda pid: True)
    monkeypatch.setattr(sys, 'platform', 'win32')
    with pytest.raises(SystemExit, match='no neighbour to the left'):
        grid.cmd_layout(_ns('swap', '0', 'left'), [_wall(*ROW)])


def test_swapping_a_tile_with_itself_moves_nothing(monkeypatch, capsys):
    pinned = _moved(monkeypatch, _wall(*ROW), _ns('swap', '1', '1'))
    assert pinned == {}
    assert 'Nothing moved' in capsys.readouterr().out


def test_promote_brings_a_tile_to_the_first_slot(monkeypatch):
    data = _wall(*ROW)
    pinned = _moved(monkeypatch, data, _ns('promote', '2'))
    assert pinned == {102: ROW[0], 100: ROW[2]}


def test_rotate_shifts_every_tile_one_place(monkeypatch):
    data = _wall(*ROW)
    pinned = _moved(monkeypatch, data, _ns('rotate'))
    # tile 1 takes slot 0, tile 2 takes slot 1, tile 0 wraps to slot 2
    assert pinned == {101: ROW[0], 102: ROW[1], 100: ROW[2]}


def test_rotate_backwards(monkeypatch):
    pinned = _moved(monkeypatch, _wall(*ROW), _ns('rotate', '-1'))
    assert pinned == {102: ROW[0], 100: ROW[1], 101: ROW[2]}


def test_rotate_a_full_turn_moves_nothing(monkeypatch):
    assert _moved(monkeypatch, _wall(*ROW), _ns('rotate', '3')) == {}


def test_rearranging_keeps_the_wall_at_its_original_age(monkeypatch):
    """A swap must not make the wall look freshly launched: 'created' orders
    the session list and gates pruning."""
    data = _wall(*ROW)
    saved = {}
    monkeypatch.setattr(grid, 'pin_window', lambda pid, tile: None)
    monkeypatch.setattr(session, 'pid_alive', lambda pid: True)
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(session, 'save',
                        lambda sid, tiles, meta: saved.update(meta))
    grid.cmd_layout(_ns('swap', '0', '1'), [data])
    assert saved['created'] == 100.0


def test_dead_tiles_are_left_out_of_the_arrangement(monkeypatch):
    data = _wall(*ROW)
    monkeypatch.setattr(session, 'pid_alive', lambda pid: pid != 101)
    assert [r['index'] for r, _ in grid.live_tiles(data)] == [0, 2]


def test_a_wall_without_geometry_is_reported_not_crashed(monkeypatch, capsys):
    """Walls launched before geometry was persisted cannot be rearranged."""
    data = {'id': 'old', 'created': 1.0,
            'tiles': [{'index': 0, 'pid': 1, 'ipc': 'p'}]}
    monkeypatch.setattr(session, 'pid_alive', lambda pid: True)
    monkeypatch.setattr(sys, 'platform', 'win32')
    grid.cmd_layout(_ns('swap', '0', '1'), [data])
    assert 'Nothing moved' in capsys.readouterr().out


def test_rearranging_is_refused_off_windows(monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'linux')
    with pytest.raises(SystemExit, match='Windows-only'):
        grid.cmd_layout(_ns('swap', '0', '1'), [_wall(*ROW)])


def test_swap_rejects_an_unknown_tile(monkeypatch):
    monkeypatch.setattr(session, 'pid_alive', lambda pid: True)
    monkeypatch.setattr(sys, 'platform', 'win32')
    with pytest.raises(SystemExit, match='No live tile 9'):
        grid.cmd_layout(_ns('swap', '9', '0'), [_wall(*ROW)])
    with pytest.raises(SystemExit, match='needs a second tile index'):
        grid.cmd_layout(_ns('swap', '0', None), [_wall(*ROW)])


def test_layout_actions_are_not_sent_to_mpv():
    for action in grid.LAYOUT_ACTIONS:
        assert action in grid.CTL_ACTIONS
        assert action not in grid.CTL_COMMANDS


def test_ctl_parser_accepts_the_rearrangement_actions():
    parser, _ = cli.build_parser()
    args = parser.parse_args(['ctl', 'swap', '1', '2'])
    assert (args.action, args.value, args.value2) == ('swap', '1', '2')
    args = parser.parse_args(['ctl', 'swap', '2', 'left', '-S', 'office'])
    assert (args.value, args.value2, args.session) == ('2', 'left', 'office')
    assert parser.parse_args(['ctl', 'rotate']).value is None
    assert parser.parse_args(['ctl', 'promote', '2']).value == '2'


def test_a_second_value_is_refused_for_ordinary_actions(monkeypatch):
    monkeypatch.setattr(session, 'live_sessions', lambda: [_wall(*ROW)])
    monkeypatch.setattr(session, 'pid_alive', lambda pid: True)
    with pytest.raises(SystemExit, match='takes at most one value'):
        grid.cmd_ctl(_ns('speed', '1.5', 'extra'))


# ------------------------------------------------------- youtube shorts source

YT_PAGE = '''<html><script>var ytInitialData = {
  "videoId":"aaaaaaaaaaa","videoId":"bbbbbbbbbbb","videoId":"ccccccccccc",
  "continuationCommand":{"token":"TOKEN1","request":"X"}};
  "INNERTUBE_API_KEY":"AIzaKEY123","INNERTUBE_CLIENT_VERSION":"2.20260101.00.00",
  "visitorData":"VISITOR123"</script></html>'''

YT_CONTINUATION = ('{"videoId":"ddddddddddd","videoId":"eeeeeeeeeee",'
                   '"continuationCommand":{"token":"TOKEN2"}}')


def test_youtube_first_page_returns_shorts_urls_and_a_cursor(monkeypatch):
    monkeypatch.setattr(site_youtube, 'http_get_text', lambda url, **kw: YT_PAGE)
    posts, cursor = scrape.fetch_page_youtube(None, '카즈하')
    assert [p['url'] for p in posts] == [
        'https://www.youtube.com/shorts/aaaaaaaaaaa',
        'https://www.youtube.com/shorts/bbbbbbbbbbb',
        'https://www.youtube.com/shorts/ccccccccccc']
    assert cursor == {'key': 'AIzaKEY123', 'version': '2.20260101.00.00',
                      'visitor': 'VISITOR123', 'token': 'TOKEN1'}


def test_youtube_hashtag_url_is_percent_encoded(monkeypatch):
    seen = {}
    monkeypatch.setattr(site_youtube, 'http_get_text',
                        lambda url, **kw: seen.setdefault('url', url) and YT_PAGE or YT_PAGE)
    scrape.fetch_page_youtube(None, '#카즈하')
    assert seen['url'].startswith('https://www.youtube.com/hashtag/')
    assert seen['url'].endswith('/shorts')
    assert '카즈하' not in seen['url'], 'the tag must be percent-encoded'
    assert '%23' not in seen['url'], 'a leading # is stripped, not encoded'


def test_youtube_continuation_advances_the_token(monkeypatch):
    monkeypatch.setattr(site_youtube, '_youtube_browse', lambda state: YT_CONTINUATION)
    cursor = {'key': 'K', 'version': 'V', 'visitor': 'VIS', 'token': 'TOKEN1'}
    posts, following = scrape.fetch_page_youtube(None, 'x', cursor)
    assert [p['youtube_id'] for p in posts] == ['ddddddddddd', 'eeeeeeeeeee']
    assert following == {**cursor, 'token': 'TOKEN2'}


def test_youtube_stops_when_a_page_has_no_continuation(monkeypatch):
    monkeypatch.setattr(site_youtube, '_youtube_browse',
                        lambda state: '{"videoId":"fffffffffff"}')
    posts, following = scrape.fetch_page_youtube(
        None, 'x', {'key': 'K', 'version': 'V', 'visitor': None, 'token': 'T'})
    assert len(posts) == 1 and following is None


def test_youtube_needs_a_search_term():
    """It searches hashtags, so an empty term has nothing to look for."""
    with pytest.raises(RuntimeError, match='needs a search term'):
        scrape.fetch_page_youtube('somesub', '')


def test_youtube_browse_retries_a_transient_500(monkeypatch):
    """InnerTube answers good requests with sporadic 500s; one must not end
    pagination the way it did before retries were added."""
    calls = {'n': 0}

    class FakeResponse:
        def __init__(self, status, text):
            self.status_code, self.text = status, text

    def fake_post(url, **kw):
        calls['n'] += 1
        return FakeResponse(500 if calls['n'] == 1 else 200, YT_CONTINUATION)

    monkeypatch.setitem(sys.modules, 'curl_cffi',
                        types.SimpleNamespace(requests=types.SimpleNamespace(post=fake_post)))
    monkeypatch.setitem(sys.modules, 'curl_cffi.requests',
                        types.SimpleNamespace(post=fake_post))
    monkeypatch.setattr(site_youtube.time, 'sleep', lambda s: None)
    blob = site_youtube._youtube_browse({'key': 'K', 'version': 'V',
                                   'visitor': 'VIS', 'token': 'T'})
    assert 'ddddddddddd' in blob
    assert calls['n'] == 2, 'should have retried exactly once'


def test_youtube_browse_gives_up_on_a_4xx(monkeypatch):
    class FakeResponse:
        status_code, text = 403, ''

    def fake_post(url, **kw):
        return FakeResponse()

    monkeypatch.setitem(sys.modules, 'curl_cffi',
                        types.SimpleNamespace(requests=types.SimpleNamespace(post=fake_post)))
    monkeypatch.setitem(sys.modules, 'curl_cffi.requests',
                        types.SimpleNamespace(post=fake_post))
    with pytest.raises(scrape.HTTPStatusError):
        site_youtube._youtube_browse({'key': 'K', 'version': 'V',
                                'visitor': None, 'token': 'T'})


# ----------------------------------------------------------- passthrough links


@pytest.mark.parametrize('url', [
    'https://www.youtube.com/shorts/abc12345678',
    'https://youtube.com/watch?v=abc12345678',
    'https://m.youtube.com/shorts/abc12345678',
    'https://youtu.be/abc12345678',
    'http://www.youtube.com/shorts/abc12345678',
])
def test_youtube_links_are_never_resolved(url):
    """The whole point: YouTube's direct media URLs are short-lived and bound
    to the client that fetched them, so a resolved playlist rots. These go
    into the .m3u untouched for mpv's ytdl hook to open on demand."""
    assert scrape.needs_no_resolver(url)
    assert scrape.resolve_one(url, 'mp4', None) == url


@pytest.mark.parametrize('url', [
    'https://redgifs.com/watch/abc',
    'https://streamable.com/abc',
    'https://notyoutube.com/shorts/x',
    'https://example.com/youtube.com/x',
])
def test_other_page_urls_still_get_resolved(url):
    assert not scrape.needs_no_resolver(url)


def test_a_playlist_of_youtube_links_needs_no_yt_dlp(monkeypatch):
    """yt-dlp is only required for URLs something has to resolve up front."""
    monkeypatch.setattr(scrape.shutil, 'which', lambda name: None)
    urls = ['https://www.youtube.com/shorts/abc12345678',
            'https://i.imgur.com/x.mp4']
    scrape._check_direct_resolver_requirements(urls, None, False)  # must not exit


def test_yt_dlp_is_still_required_for_urls_that_need_resolving(monkeypatch):
    monkeypatch.setattr(scrape.shutil, 'which', lambda name: None)
    with pytest.raises(SystemExit, match='yt-dlp not found'):
        scrape._check_direct_resolver_requirements(
            ['https://streamable.com/abc'], None, False)


@pytest.mark.parametrize('entries, expected', [
    (['https://www.youtube.com/shorts/abc12345678'], True),
    (['https://i.imgur.com/x.mp4'], False),
    ([r'C:\videos\a.mp4'], False),
    (['https://i.imgur.com/x.mp4', 'https://youtu.be/abc12345678'], True),
    ([], False),
])
def test_entries_need_ytdl_decides_whether_mpv_keeps_its_hook(entries, expected):
    """mpv is told --ytdl=no for a fully resolved playlist, but passthrough
    links are page URLs precisely so the hook can open them; turning it off
    would make every YouTube entry fail to load."""
    assert scrape.entries_need_ytdl(entries) is expected


def test_youtube_is_registered_as_a_source_without_translation():
    assert 'youtube' in scrape.SOURCES
    assert scrape.parse_sources('youtube') == ['youtube']
    assert 'youtube' in scrape.parse_sources('all')
    # hashtags are language-agnostic; a piped term names both scripts instead
    assert 'youtube' not in scrape.SOURCE_LANGS
    label, fetch = scrape._sources('youtube')[0]
    assert label == 'youtube.com/shorts' and fetch is scrape.fetch_page_youtube


# ------------------------------------------------------------ site registry


def test_every_site_module_exports_a_well_formed_site():
    from coomplexer import sites
    for name, site in sites.SITES.items():
        assert site.name == name, 'the registry key must match Site.name'
        chain = site.chain(None, None)
        assert chain, f'{name} has an empty fetcher chain'
        for label, fetch in chain:
            assert isinstance(label, str) and label
            assert callable(fetch)


def test_registry_drives_the_source_list_and_the_langs():
    from coomplexer import sites
    assert sites.names() == ['kgirls', 'kkzz', 'reddit', 'youtube']
    assert scrape.SOURCES is sites.SITES
    assert sites.langs() == {'kkzz': 'ko', 'kgirls': 'ko'}
    # only youtube declares passthrough links today
    assert len(sites.passthrough_patterns()) == 1


def test_adding_a_site_needs_no_change_outside_the_registry(monkeypatch):
    """The point of the split: register a Site and the CLI, the source
    parser and the passthrough rule all pick it up."""
    from coomplexer import sites
    from coomplexer.sites.base import Site

    fake = Site(name='example',
                chain=lambda cookies, flaresolverr: (('example.com', lambda *a: ([], None)),),
                lang='ja',
                passthrough=re.compile(r'^https?://example\.com/'))
    monkeypatch.setitem(sites.SITES, 'example', fake)

    assert 'example' in sites.names()
    assert scrape.parse_sources('example') == ['example']
    assert 'example' in scrape.parse_sources('all')
    assert sites.langs()['example'] == 'ja'
    assert scrape.needs_no_resolver('https://example.com/watch/1')
    assert [label for label, _ in scrape._sources('example')] == ['example.com']


def test_unknown_source_error_lists_the_registered_ones():
    with pytest.raises(argparse.ArgumentTypeError, match='kgirls, kkzz, reddit, youtube'):
        scrape.parse_sources('nope')


def test_scrape_still_re_exports_the_moved_names():
    """scrape is the facade the rest of the suite addresses; the split must
    not force every caller to learn the new module layout."""
    for name in ('fetch_page_reddit', 'fetch_page_arctic', 'fetch_page_kkzz',
                 'fetch_page_kgirls', 'fetch_page_youtube', 'http_get_text',
                 'http_get_json', 'flaresolverr_get_text', 'translate_term',
                 'term_for_source', 'split_term', 'HTTPStatusError'):
        assert hasattr(scrape, name), f'scrape.{name} disappeared in the split'


def test_site_modules_do_not_import_scrape():
    """A site importing the module that imports it is the circular-import
    trap this layout exists to avoid."""
    import pathlib
    site_dir = pathlib.Path(scrape.__file__).parent / 'sites'
    for path in site_dir.glob('*.py'):
        text = path.read_text(encoding='utf-8')
        assert 'import scrape' not in text, f'{path.name} imports scrape'
        assert 'from ..scrape' not in text, f'{path.name} imports scrape'


# ----------------------------------------------------- db launch + master


def _db_args(db_path, action='export', **over):
    base = dict(action=action, db=db_path, type='mixed', portrait=False,
                landscape=False, limit=None, order='path', search=None,
                min_height=None, save=None, paths=[], recursive=False,
                dry_run=False, grid=None, play=False, display=None,
                config=None, profile=None)
    base.update(over)
    return argparse.Namespace(**base)


def test_db_export_accepts_grid_flags(capsys):
    """`db export -t videos -p -g 3x1 -D all` used to die with
    'unrecognized arguments: -g -D all'."""
    parser, _ = cli.build_parser()
    args = parser.parse_args(['db', 'export', '-t', 'videos', '-p',
                              '-g', '3x1', '-D', 'all'])
    assert args.grid == '3x1' and args.display == 'all'
    assert parser.parse_args(['db', 'export', '-g']).grid is True
    assert parser.parse_args(['db', 'export']).grid is None


def test_db_export_launches_what_it_wrote(tmp_path, monkeypatch):
    db_path = _seed_db(tmp_path, monkeypatch, {'a.mp4': (100, 200)})
    launched = {}
    monkeypatch.setattr(playlists, 'run_grid',
                        lambda path, extra, label=None:
                        launched.update(path=path, extra=extra) or 0)
    out = tmp_path / 'out.m3u'
    args = _db_args(db_path, save=str(out), grid='3x1', display=[1, 2])
    with pytest.raises(SystemExit) as exc:
        media_db.cmd_db(args)
    assert exc.value.code == 0
    assert launched['path'] == str(out)
    assert launched['extra'][:2] == ['-g', '3x1']
    assert '-D' in launched['extra'] and '1,2' in launched['extra']


def test_db_export_without_grid_does_not_launch(tmp_path, monkeypatch, capsys):
    db_path = _seed_db(tmp_path, monkeypatch, {'a.mp4': (100, 200)})
    monkeypatch.setattr(playlists, 'run_grid',
                        lambda *a, **kw: pytest.fail('should not launch'))
    media_db.cmd_db(_db_args(db_path, save=str(tmp_path / 'o.m3u')))
    assert 'Exported' in capsys.readouterr().out


def test_bare_dash_g_leaves_the_layout_to_grid(tmp_path, monkeypatch):
    """A bare -g means 'use my configured default', so no -g is forwarded."""
    db_path = _seed_db(tmp_path, monkeypatch, {'a.mp4': (100, 200)})
    launched = {}
    monkeypatch.setattr(playlists, 'run_grid',
                        lambda path, extra, label=None:
                        launched.update(extra=extra) or 0)
    with pytest.raises(SystemExit):
        media_db.cmd_db(_db_args(db_path, save=str(tmp_path / 'o.m3u'), grid=True))
    assert '-g' not in launched['extra']


def test_master_name_is_stable_and_describes_its_filters(tmp_path, monkeypatch):
    monkeypatch.setattr(media_db, 'DEFAULT_PLAYLIST_DIR', str(tmp_path))
    assert os.path.basename(media_db.master_path(_db_args(None))) == 'master.m3u'
    assert os.path.basename(media_db.master_path(
        _db_args(None, type='videos'))) == 'master_videos.m3u'
    assert os.path.basename(media_db.master_path(
        _db_args(None, type='videos', portrait=True))) == 'master_videos_portrait.m3u'
    assert os.path.basename(media_db.master_path(
        _db_args(None, min_height=1080))) == 'master_1080p.m3u'
    # the same filters must always produce the same path -- that is what makes
    # it a master rather than another timestamped export
    a = media_db.master_path(_db_args(None, type='videos'))
    b = media_db.master_path(_db_args(None, type='videos'))
    assert a == b
    assert media_db.master_path(_db_args(None, save='D:/x.m3u')) == 'D:/x.m3u'


def test_master_creates_then_updates_the_same_file(tmp_path, monkeypatch, capsys):
    db_path = _seed_db(tmp_path, monkeypatch,
                       {'a.mp4': (100, 200), 'b.mp4': (100, 200)})
    out = tmp_path / 'master.m3u'
    args = _db_args(db_path, action='master', save=str(out))

    media_db.cmd_db(args)
    first = capsys.readouterr().out
    assert 'Created' in first and '2 entries' in first
    assert len(media_db.read_playlist_entries(str(out))) == 2

    media_db.cmd_db(args)
    again = capsys.readouterr().out
    assert 'Updated' in again and '(+0 new, -0 gone)' in again

    # a file appearing in the index shows up as new on the next refresh
    (tmp_path / 'c.mp4').write_text('x', encoding='utf-8')
    monkeypatch.setattr(media, 'probe_dimensions', lambda p: (100, 200))
    media_db.index_files([str(tmp_path / 'c.mp4')], db_path=db_path)
    media_db.cmd_db(args)
    assert '(+1 new, -0 gone)' in capsys.readouterr().out


def test_master_reports_entries_that_vanished(tmp_path, monkeypatch, capsys):
    db_path = _seed_db(tmp_path, monkeypatch,
                       {'a.mp4': (100, 200), 'b.mp4': (100, 200)})
    out = tmp_path / 'master.m3u'
    args = _db_args(db_path, action='master', save=str(out))
    media_db.cmd_db(args)
    capsys.readouterr()

    os.remove(tmp_path / 'b.mp4')       # gone from disk, still in the index
    media_db.cmd_db(args)
    assert '(+0 new, -1 gone)' in capsys.readouterr().out


def test_master_on_an_empty_index_says_what_to_do(tmp_path):
    with pytest.raises(SystemExit, match='db index'):
        media_db.cmd_db(_db_args(str(tmp_path / 'empty.db'), action='master',
                                 save=str(tmp_path / 'm.m3u')))


def test_master_is_a_db_action():
    parser, _ = cli.build_parser()
    assert parser.parse_args(['db', 'master']).action == 'master'
    assert parser.parse_args(['db', 'master', '-g', '-D', 'all']).grid is True
