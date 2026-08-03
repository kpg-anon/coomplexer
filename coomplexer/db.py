"""The master media index: probe results cached in SQLite, populated by
grid scans and the 'db index' action, exported back out as .m3u playlists."""
from __future__ import annotations

import os
import random
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import media
from .paths import DB_PATH, DEFAULT_PLAYLIST_DIR
from .term import NC, RED, log
from .utils import is_url, playlist_name, slugify


def open_db(db_path: str | None = None) -> sqlite3.Connection:
    """Open a media index database, creating or migrating it as needed."""
    path = db_path or DB_PATH
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute('''CREATE TABLE IF NOT EXISTS media (
                        filepath TEXT PRIMARY KEY, media_type TEXT,
                        is_portrait INTEGER, mtime REAL,
                        width INTEGER DEFAULT 0, height INTEGER DEFAULT 0)''')
    cols = {row[1] for row in conn.execute('PRAGMA table_info(media)')}
    for col in ('width', 'height'):  # migrate a pre-1.2 database in place
        if col not in cols:
            conn.execute(f'ALTER TABLE media ADD COLUMN {col} INTEGER DEFAULT 0')
    # scrape history: every playlist URL a scrape run wrote, so later runs
    # can skip what was already collected (scrape --new-only).
    conn.execute('''CREATE TABLE IF NOT EXISTS scraped (
                        source_url TEXT PRIMARY KEY, direct_url TEXT,
                        term TEXT, source TEXT, ts REAL)''')
    conn.commit()
    return conn


def record_scraped(pairs: list[tuple[str, str | None]], term: str = '',
                   source: str = '', db_path: str | None = None) -> None:
    """Record scraped (source_url, direct_url) pairs in the history table.
    Re-scraping a known URL refreshes its direct URL and timestamp."""
    if not pairs:
        return
    conn = open_db(db_path)
    now = time.time()
    conn.executemany('''INSERT INTO scraped (source_url, direct_url, term, source, ts)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(source_url) DO UPDATE SET
                            direct_url=excluded.direct_url, ts=excluded.ts''',
                     [(src, direct, term, source, now) for src, direct in pairs])
    conn.commit()
    conn.close()


def scraped_urls(db_path: str | None = None) -> set[str]:
    """Source URLs already collected by earlier scrape runs (--new-only)."""
    conn = open_db(db_path)
    urls = {row[0] for row in conn.execute('SELECT source_url FROM scraped')}
    conn.close()
    return urls


def index_files(files: list[str], workers: int = 16,
                db_path: str | None = None) -> dict[str, bool]:
    """Probe dimensions for files and upsert them into the media index
    (keyed by path + mtime, so changed files re-probe automatically).
    Returns {path: is_portrait} for every indexed file."""
    conn = open_db(db_path)
    cached = {row[0]: (row[1], bool(row[2]))
              for row in conn.execute('SELECT filepath, mtime, is_portrait FROM media')}

    portrait: dict[str, bool] = {}
    to_probe: list[tuple[str, float]] = []
    for f in files:
        mtime = 0.0
        if not is_url(f):
            try:
                mtime = os.path.getmtime(f)
            except OSError:
                continue
        if f in cached and cached[f][0] == mtime:
            portrait[f] = cached[f][1]
        else:
            to_probe.append((f, mtime))

    rows: list[tuple] = []
    try:
        if to_probe:
            log.info(f'Probing {len(to_probe)} new files ({len(portrait)} cached)...')
            show_progress = sys.stdout.isatty()
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(media.probe_dimensions, f): (f, mtime)
                           for f, mtime in to_probe}
                for i, future in enumerate(as_completed(futures), 1):
                    f, mtime = futures[future]
                    try:
                        w, h = future.result()
                    except Exception as exc:
                        # one unreadable file must not cost the whole run:
                        # skip it and keep every other probe result
                        log.warning(f'Could not probe {f}: {exc}')
                        w = h = 0
                    if w > 0 and h > 0:
                        is_p = (w / h) <= media.PORTRAIT_MAX_RATIO
                        portrait[f] = is_p
                        rows.append((f, media.media_kind(f), int(is_p), mtime, w, h))
                    if show_progress:
                        sys.stdout.write(f'\rProbed {i}/{len(to_probe)}')
                        sys.stdout.flush()
            if show_progress:
                print()
    finally:
        # commit in a finally so an interrupt part-way through still banks
        # everything probed so far instead of throwing the work away
        if rows:
            conn.executemany('''INSERT INTO media (filepath, media_type, is_portrait,
                                                   mtime, width, height)
                                VALUES (?, ?, ?, ?, ?, ?)
                                ON CONFLICT(filepath) DO UPDATE SET
                                    media_type=excluded.media_type,
                                    is_portrait=excluded.is_portrait,
                                    mtime=excluded.mtime,
                                    width=excluded.width,
                                    height=excluded.height''', rows)
            conn.commit()
        conn.close()
    return portrait


# How 'db export --order' maps onto SQL. 'random' is dealt in python instead,
# so the pick stays uniform over the rows that survive the existence filter.
ORDER_CLAUSES = {
    'path': 'filepath COLLATE NOCASE',
    'newest': 'mtime DESC',
    'oldest': 'mtime ASC',
    'largest': 'width * height DESC',
    'smallest': 'width * height ASC',
}


def db_select(db_path: str | None, type_filter: str = 'mixed',
              want_portrait: bool | None = None, order: str = 'path',
              search: str | None = None,
              min_height: int | None = None) -> list[str]:
    """Pull entries back out of the media index with the same filters the
    grid command uses (media type, orientation), plus optional substring
    search, minimum height and ordering.

    There is deliberately no `limit`: cmd_db drops rows whose file has since
    vanished, so a SQL LIMIT would silently return fewer than asked for. The
    caller truncates after that filter instead.
    """
    conn = open_db(db_path)
    query = 'SELECT filepath FROM media'
    conds, params = [], []
    if type_filter != 'mixed':
        conds.append('media_type = ?')
        params.append('image' if type_filter == 'images' else 'video')
    if want_portrait is not None:
        conds.append('is_portrait = ?')
        params.append(int(want_portrait))
    if search:
        conds.append('filepath LIKE ? COLLATE NOCASE')
        params.append(f'%{search}%')
    if min_height:
        # a 0 height means 'probed before the columns existed', not 'tiny'
        conds.append('height >= ? AND height > 0')
        params.append(int(min_height))
    if conds:
        query += ' WHERE ' + ' AND '.join(conds)
    query += ' ORDER BY ' + ORDER_CLAUSES.get(order, ORDER_CLAUSES['path'])
    rows = [r[0] for r in conn.execute(query, params)]
    conn.close()
    if order == 'random':
        random.shuffle(rows)
    return rows


def filter_orientation(files: list[str], want_portrait: bool, workers: int = 16,
                       db_path: str | None = None) -> list[str]:
    """Keep only portrait (or landscape) files, probing uncached ones in parallel."""
    portrait = index_files(files, workers, db_path)
    return [f for f in files if portrait.get(f) == want_portrait]


def db_rows(db_path: str | None, search: str | None = None,
            limit: int | None = None) -> list[tuple]:
    """Full rows (path, type, portrait, mtime, w, h) for search/info."""
    conn = open_db(db_path)
    query = ('SELECT filepath, media_type, is_portrait, mtime, width, height '
             'FROM media')
    params: list = []
    if search:
        query += ' WHERE filepath LIKE ? COLLATE NOCASE'
        params.append(f'%{search}%')
    query += ' ORDER BY filepath COLLATE NOCASE'
    if limit:
        query += f' LIMIT {int(limit)}'
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return rows


def prune_missing(db_path: str | None, dry_run: bool = False) -> list[str]:
    """Entries whose file is gone. Removes them unless dry_run. URLs are kept:
    they cannot be checked without a network round trip."""
    conn = open_db(db_path)
    paths = [r[0] for r in conn.execute('SELECT filepath FROM media')]
    gone = [p for p in paths if not is_url(p) and not os.path.exists(p)]
    if gone and not dry_run:
        conn.executemany('DELETE FROM media WHERE filepath = ?',
                         [(p,) for p in gone])
        conn.commit()
    conn.close()
    return gone


def _format_row(row) -> str:
    path, kind, portrait, mtime, width, height = row
    shape = 'portrait' if portrait else 'landscape'
    size = f'{width}x{height}' if width and height else 'unknown'
    when = time.strftime('%Y-%m-%d', time.localtime(mtime)) if mtime else '-'
    missing = '' if is_url(path) or os.path.exists(path) else f'  {RED}[missing]{NC}'
    return f'  {when}  {kind or "?":<5}  {size:>11}  {shape:<9}  {path}{missing}'


def filter_tags(args) -> list[str]:
    """The filters that shaped a selection, as filename-safe tags."""
    tags = [args.type] if args.type != 'mixed' else []
    if getattr(args, 'portrait', False):
        tags.append('portrait')
    elif getattr(args, 'landscape', False):
        tags.append('landscape')
    if getattr(args, 'search', None):
        tags.append(str(args.search))
    if getattr(args, 'min_height', None):
        tags.append(f'{args.min_height}p')
    return tags


def master_path(args) -> str:
    """Where a master playlist for these filters lives.

    Deliberately *stable*, unlike an export's timestamped auto-name: a master
    is a file you keep pointing at, so re-running the command has to rewrite
    the same path rather than leave a pile of near-identical playlists.
    """
    if args.save:
        return args.save
    tags = filter_tags(args)
    name = '_'.join(['master', *(slugify(t) for t in tags)]) + '.m3u'
    os.makedirs(DEFAULT_PLAYLIST_DIR, exist_ok=True)
    return os.path.join(DEFAULT_PLAYLIST_DIR, name)


def read_playlist_entries(path: str) -> list[str]:
    """Existing entries of a playlist, for reporting what an update changed."""
    try:
        with open(path, encoding='utf-8-sig', errors='replace') as f:
            return [ln.strip() for ln in f
                    if ln.strip() and not ln.startswith('#')]
    except OSError:
        return []


def write_playlist(path: str, entries: list[str]) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('#EXTM3U\n')
        f.writelines(item + '\n' for item in entries)


def _launch_options(args) -> list[str]:
    """Flags to hand the grid that `-g`/`--play` opens."""
    extra: list[str] = []
    grid_value = getattr(args, 'grid', None)
    if isinstance(grid_value, str) and grid_value:
        extra += ['-g', grid_value]
    display = getattr(args, 'display', None)
    if display is not None:
        from . import grid as grid_mod
        extra += ['-D', grid_mod.format_display(display)]
    config_path = getattr(args, 'config', None)
    if config_path:
        extra += ['--config', config_path]
    profile = getattr(args, 'profile', None)
    if profile:
        extra += ['--profile', profile]
    return extra


def maybe_launch(args, path: str) -> None:
    """Open the playlist just written, if -g/--play asked for it."""
    if not (getattr(args, 'grid', None) or getattr(args, 'play', False)):
        return
    from . import playlists
    extra = _launch_options(args)
    if getattr(args, 'play', False) and not getattr(args, 'grid', None):
        extra += ['--tiles', '1']       # --play is a single window
    raise SystemExit(playlists.run_grid(path, extra))


def cmd_db(args) -> None:
    db_path = args.db or DB_PATH

    if args.action == 'search':
        needle = ' '.join(args.paths) if args.paths else None
        if not needle:
            sys.exit("db search needs something to look for, e.g. "
                     "'coomplexer db search kazuha'.")
        rows = db_rows(db_path, needle, args.limit)
        if not rows:
            sys.exit(f'Nothing in the index matches {needle!r}.')
        print(f'{len(rows)} match(es) for {needle!r}:')
        for row in rows:
            print(_format_row(row))
        return

    if args.action == 'info':
        rows = db_rows(db_path, ' '.join(args.paths) if args.paths else None)
        if not rows:
            sys.exit('No matching entries in the database.')
        for row in rows[:args.limit or 20]:
            print(_format_row(row))
        if args.limit is None and len(rows) > 20:
            print(f'  ... and {len(rows) - 20} more '
                  f'(use --limit N, or db search for a narrower match)')
        return

    if args.action == 'prune':
        gone = prune_missing(db_path, dry_run=args.dry_run)
        if not gone:
            print('Nothing to prune: every indexed file is still there.')
            return
        for path in gone[:20]:
            print(f'  {path}')
        if len(gone) > 20:
            print(f'  ... and {len(gone) - 20} more')
        verb = 'would remove' if args.dry_run else 'removed'
        print(f'{verb} {len(gone)} vanished entr'
              f'{"y" if len(gone) == 1 else "ies"} from {db_path}')
        return

    if args.action == 'index':
        if not args.paths:
            sys.exit('db index needs at least one folder or file.')
        files = [f for f in media.gather_inputs(args.paths, args.type, args.recursive)
                 if not is_url(f)]
        if not files:
            sys.exit('No local media found in the given paths.')
        log.info(f'Found {len(files)} files')
        index_files(files, db_path=db_path)

    elif args.action == 'export':
        want = True if args.portrait else False if args.landscape else None
        rows = db_select(db_path, args.type, want, order=args.order,
                         search=args.search, min_height=args.min_height)
        files = [f for f in rows if is_url(f) or os.path.exists(f)]
        vanished = len(rows) - len(files)
        if not files:
            sys.exit('No matching entries in the database.')
        # apply the limit only now: doing it in SQL would count rows that the
        # existence check then drops, so --limit 50 could return far fewer
        if args.limit:
            files = files[:args.limit]
        out = args.save
        if not out:
            tags = [os.path.splitext(os.path.basename(db_path))[0], args.type]
            if args.portrait:
                tags.append('portrait')
            elif args.landscape:
                tags.append('landscape')
            os.makedirs(DEFAULT_PLAYLIST_DIR, exist_ok=True)
            out = os.path.join(DEFAULT_PLAYLIST_DIR,
                               playlist_name('db', tags, len(files)))
        write_playlist(out, files)
        note = (f' ({vanished} vanished entries skipped; '
                f'clear them with: coomplexer db prune)' if vanished else '')
        print(f'Exported {len(files)} entries{note} -> {out}')
        maybe_launch(args, out)
        return

    elif args.action == 'master':
        want = True if args.portrait else False if args.landscape else None
        rows = db_select(db_path, args.type, want, order=args.order,
                         search=args.search, min_height=args.min_height)
        files = [f for f in rows if is_url(f) or os.path.exists(f)]
        if args.limit:
            files = files[:args.limit]
        if not files:
            sys.exit('No matching entries in the database. '
                     "Run 'coomplexer db index PATH' to fill it first.")

        out = master_path(args)
        previous = read_playlist_entries(out)
        added = len(set(files) - set(previous))
        gone = len(set(previous) - set(files))
        write_playlist(out, files)

        verb = 'Updated' if previous else 'Created'
        change = f'  (+{added} new, -{gone} gone)' if previous else ''
        print(f'{verb} {out}\n  {len(files)} entries{change}')
        maybe_launch(args, out)
        return

    # stats: the default action, also shown after an index run
    conn = open_db(db_path)
    total = conn.execute('SELECT COUNT(*) FROM media').fetchone()[0]
    by_type = dict(conn.execute('SELECT media_type, COUNT(*) FROM media '
                                'GROUP BY media_type'))
    portrait = conn.execute('SELECT COUNT(*) FROM media '
                            'WHERE is_portrait = 1').fetchone()[0]
    scraped = conn.execute('SELECT COUNT(*) FROM scraped').fetchone()[0]
    conn.close()
    print(f'Media index: {db_path}\n'
          f'  entries:    {total}\n'
          f"  videos:     {by_type.get('video', 0)}   images: {by_type.get('image', 0)}\n"
          f'  portrait:   {portrait}   landscape: {total - portrait}\n'
          f'  scrape history: {scraped} URLs')
