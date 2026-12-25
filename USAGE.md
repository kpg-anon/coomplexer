# coomplexer — Usage Reference

Complete reference for every command, flag, and config key. For a quick overview see [README.md](README.md).

```
coomplexer <command> [options] [arguments]

commands:  grid | db | stop | ctl | playlists | scrape | stack | config | doctor
```

Installed via pip/pipx the suite is the `coomplexer` command; from a checkout, substitute `python -m coomplexer`. All commands support `--help` and the verbosity flags:

| Flag | Meaning |
|------|---------|
| `--verbose` | explain what is happening, including the cause of every failure that is otherwise handled quietly — a source falling back to the next one, a retried request, a file that could not be probed, a URL yt-dlp gave up on. This is the first thing to reach for when a scrape returns less than expected. Long-only: `-v` is `grid`'s `--volume` |
| `-q, --quiet` | only warnings, errors and final results; silences progress output. Failures still print |

`grid`, `db`, `scrape` and `stack` also support:

| Flag | Meaning |
|------|---------|
| `--profile NAME` | apply a `[profiles.NAME]` bundle from config.toml |
| `--config PATH`  | use an alternate config file (see the config section for the default lookup order) |

---

## grid — tile mpv players across a monitor

```
coomplexer grid [options] [PATH ...]
```

Splits one or more monitors into `COLS x ROWS` grids and launches one borderless, always-on-top mpv player per tile. The input files are dealt round-robin across the tiles (no duplicates between tiles), each tile looping its own playlist; `--no-split` turns that off and gives every tile the whole playlist instead. On Windows the windows are pinned pixel-exact via the Win32 API, correcting for DWM's invisible frame.

`-D` picks the monitor(s): a 1-based index (`-D 2`), a comma list (`-D 1,2`), or `all` to span every monitor. One `-g` layout repeats on each selected monitor; a comma list of layouts (`-g 3x1,2x2`) pairs one layout per monitor, in `-D` order. Files are dealt round-robin across the combined wall.

`-S/--size` keeps only files of at least that many megabytes, as a cheap
stand-in for "long or high quality" — `-S 100` drops everything under 100 MB. It
is a `stat`, not a probe, so it runs *before* the `-p/-L` orientation filter and
every file it drops is one the probe never has to open. A megabyte here is
1024×1024 bytes, matching what a file manager shows. URLs have no local size and
pass through unmeasured (the count is logged); a local file that cannot be
measured is dropped, since it would fail to open in mpv anyway.

`PATH` can be any mix of:

- **folders** — scanned for media (add `-r` to recurse)
- **media files** — images and videos by extension
- **`.m3u` / `.m3u8` playlists** — local paths and URLs inside are honored
- **URLs** — passed through to mpv (which resolves them with its embedded yt-dlp)

Inputs can also (or only) be given as `-a/--append PATH` flags — identical to the positionals, just repeatable anywhere in the command line. This is the easy way to combine several already-generated playlists (and folders) into one wall; add `-o` to also save the merged playlist. Give grid no input at all and the wall comes up empty instead, as described next.

Given **no input** (no `PATH`, no `-a/--append`, no `--recent`), grid opens the tiles with nothing loaded: `coomplexer grid -g 2x2 -D 2` puts four idle mpv windows on monitor 2, ready for you to drag video files onto by hand. `--empty` asks for the same thing explicitly. A plain drop replaces that tile's playlist and a Shift+drop appends to it, which is mpv's own drag-and-drop behaviour. The tiles are pinned, sized and controllable exactly like a normal wall, so `ctl` and `stop` work on them as usual. Because there is no file list, the flags that pick or reshape one (`-t`, `-r`, `-p`, `-L`, `--limit`, `-o`, `-n`, `--no-split`, `--no-shuffle`) are refused rather than silently ignored.

### Options

| Flag | Default | Description |
|------|---------|-------------|
| `-g, --grid CxR` | `3x1` | grid layout as COLSxROWS (e.g. `3x1`, `4x2`), or one layout per `-D` monitor as a comma list (`3x1,2x2`) |
| `-a, --append PATH` | — | additional input PATH, same as the positionals (repeatable) |
| `--recent [TEXT]` | — | use the most recently saved playlist instead of naming one; with TEXT, the newest whose filename contains it. Counts as an input |
| `-s, --speed N` | `1.0` | video playback speed |
| `-v, --volume N` | `0` | volume 0–100 (0 = muted) |
| `-d, --duration N` | `10` | seconds each image is shown |
| `-D, --display N` | `1` | monitor(s): 1-based index, comma list (`1,2`), or `all` |
| `-t, --type X` | `mixed` | `images`, `videos`, or `mixed` |
| `-r, --recursive` | off | scan folders recursively |
| `-p, --portrait` | off | keep only portrait media (probes dimensions, cached) |
| `-L, --landscape` | off | keep only landscape media (probes dimensions, cached) |
| `--no-shuffle` | off | keep sorted order instead of shuffling |
| `--empty` | off | open the tiles with nothing loaded, as drop targets for dragging files in by hand (implied when no `PATH`, `-a/--append` or `--recent` is given) |
| `--no-split` | off | don't deal the results round-robin: every tile plays the whole playlist, reshuffled per tile (`--no-shuffle` makes them mirror one order) |
| `--no-loop` | off | don't loop each tile's playlist |
| `--fit` | off | letterbox media instead of crop-to-fill |
| `-S, --size MB` | — | keep only files of at least MB megabytes — a cheap stand-in for long or high-quality. URLs pass through unmeasured |
| `--limit N` | — | play at most N files |
| `-o, --save [FILE.m3u]` | — | also write the final playlist to a file; a bare `-o` auto-names it into the playlists dir |
| `-n, --dry-run` | off | list what would play, then exit |
| `--name NAME` | — | label the wall so `ctl`/`stop` can find it by name; walls sharing a name form a group acted on together |
| `--hide-taskbar` | off | Windows: hide the taskbar so tiles use the whole screen instead of the work area; restored by `coomplexer stop` |
| `--log` | off | write per-tile mpv log files to the user data dir |
| `--mpv-arg ARG` | — | extra raw mpv argument (repeatable) |
| `--index` / `--no-index` | on | index every scanned local file into the media db |
| `--db FILE` | `media_cache.db` | alternate media index database |
| `--no-profile` | off | don't apply the automatic `[profiles.default]` bundle |

### Examples

```console
# Everything in a folder, default 3x1 wall
coomplexer grid C:\videos

# Multiple input roots are merged, deduped, shuffled, and dealt across tiles
coomplexer grid C:\videos D:\more-videos favorites.m3u

# Same thing with -a flags: combine saved playlists + a folder's portrait
# videos into one 3x1 wall on monitor 2
coomplexer grid -g 3x1 -t videos -p -D 2 -a old1.m3u -a old2.m3u -a C:\pics\iroha

# 3 wide x 2 tall on the second monitor, 30% volume
coomplexer grid C:\videos -g 3x2 -D 2 -v 30

# One 3x1 wall on every monitor
coomplexer grid C:\videos -D all

# Every tile draws from the whole playlist instead of a sixth of it, each
# window in its own random order
coomplexer grid favorites.m3u -g 3x2 --no-split

# Only the substantial files: anything under 100 MB is dropped
coomplexer grid C:\videos -S 100

# ...combined with the other filters, and saved as a playlist to reuse
coomplexer grid C:\videos -t videos -p -S 250 -o

# Monitors 1 and 2, each with its own layout (paired in -D order)
coomplexer grid C:\videos -D 1,2 -g 3x1,2x2

# Four empty players on monitor 2, to drag files onto yourself
coomplexer grid -g 2x2 -D 2

# The same, said out loud
coomplexer grid --empty -g 2x2 -D 2

# With [profiles.default] configured, this can be a 3x1 muted half-speed wall
coomplexer grid playlists\260702_scrape_kpopfap_eunha_n99_1782978416.m3u

# 3x1 wall from an existing playlist by passing flags explicitly
coomplexer grid playlists\260702_scrape_kpopfap_eunha_n99_1782978416.m3u -g 3x1

# 3x1 muted half-speed wall from an existing playlist
coomplexer grid playlists\karina.m3u -g 3x1 -v 0 -s 0.5 --no-shuffle

# Recursive image slideshow wall, 5 seconds per picture
coomplexer grid C:\pics -t images -r -d 5

# Portrait videos only, from two folders plus a playlist
coomplexer grid C:\a C:\b favs.m3u -t videos -p

# Landscape-only clips, letterboxed instead of crop-to-fill
coomplexer grid C:\videos -t videos -L --fit

# Dry-run a prospective wall and print the exact playlist order
coomplexer grid C:\videos -t videos --limit 25 --no-shuffle --dry-run

# Build a master playlist of a library's portrait videos without launching
# anything (bare -o auto-names it, e.g. 260702_grid_kpics_videos_portrait_n563_<epoch>.m3u)
coomplexer grid C:\Users\me\Pictures\kpics -t videos -p -r --no-shuffle --dry-run -o

# Save to a specific playlist path instead of launching
coomplexer grid C:\videos -t videos -r --dry-run -o D:\playlists\all_videos.m3u

# Use a secondary media index while scanning
coomplexer grid E:\archive -t videos -r --db D:\indexes\archive.db

# Pass raw mpv flags through to every tile
coomplexer grid C:\videos --mpv-arg=--vo=gpu-next --mpv-arg=--brightness=5

# Disable indexing for this run
coomplexer grid C:\temp --no-index
```

### Stopping a wall

```console
coomplexer stop
```

Closes the tiles of **one** wall — by default the most recently launched one, so a second wall on another monitor keeps playing. Each launch records a session (its tiles, their pids and their IPC endpoints) under the user data dir; `stop` asks those tiles to quit over IPC first and kills only what ignores it.

| Flag | Meaning |
|------|---------|
| *(none)* | close the most recent wall |
| `--list` | list running walls (id, live tiles, start time, layout) and exit |
| `--all` | close every coomplexer tile on the machine, including walls with no session record (e.g. launched before 1.9) |
| `-S, --session NAME\|ID` | close one wall by id or id prefix, or a whole group by name |

With no session recorded at all, `stop` falls back to the old behaviour: a sweep for every mpv carrying the `--title=coomplexer grid` marker, which also catches tiles whose window never materialized. Per-tile playlist files are written under `%TEMP%/coomplexer/` and pruned after a week; session records are pruned once their processes are gone.

### The taskbar and tile geometry

Tiles are measured against each monitor's **work area** — the screen minus whatever the shell reserves for the taskbar and any docked toolbars. That is what keeps the bottom row from sliding underneath the taskbar and leaving the wall short a strip.

To use the entire screen instead, hide the taskbar for the duration of the wall:

```console
coomplexer grid C:\videos --hide-taskbar
```

The taskbar is restored by `coomplexer stop` — a wall outlives the command that launched it, so `grid` cannot undo the hiding itself. `stop --all` always restores it, which is the escape hatch if a wall was ever closed some other way. `hide-taskbar = true` under `[grid]` makes it the default, and `--no-hide-taskbar` overrides that for one run.

Windows only: elsewhere the flag warns and does nothing, and tile placement is left to your window manager.

### Orientation probing and the media index

`-p` / `-L` need actual pixel dimensions, so files are probed on first use — Pillow for images, PyAV for videos, `ffprobe` as fallback — with EXIF and rotation metadata respected. Results land in the master media index `media_cache.db` (SQLite, keyed by path + mtime, storing type, orientation, and dimensions), so repeat runs are instant. By default **every** grid scan of local media feeds the index, even without an orientation filter (`--no-index` opts out; `index` in `[grid]` config controls the default). The `db` command works with the index directly — see below.

---

## db — the master media index

```
coomplexer db [stats|index|export|search|info|prune] [options]
```

Every local file a grid scan touches is indexed automatically, so the index grows into a master catalog of your libraries. From it you can generate new playlists with any filter combination without rescanning or re-probing anything:

| Action | What it does |
|--------|--------------|
| `stats` *(default)* | summary: entries, videos/images, portrait/landscape |
| `index PATH...` | scan folders/files into the index without launching anything (`-r` to recurse) |
| `export` | write a fresh `.m3u` from the index using `-t images|videos|mixed`, `-p`/`-L`, `--limit N`, `--order`, `--search`, `--min-height` |
| `search TEXT` | find indexed files whose path contains TEXT, with their dimensions and orientation |
| `info [TEXT]` | show what is recorded for the matching entries (all of them if TEXT is omitted) |
| `master [-o FILE]` | create or refresh a **stable** playlist for these filters, rewriting the same file each time (`master_videos_portrait.m3u`), and report what changed |
| `prune` | drop entries whose file no longer exists (`-n` to preview). URLs are kept: checking one costs a network round trip |

Export options:

| Flag | Default | Description |
|------|---------|-------------|
| `--limit N` | — | at most N entries; applied *after* dropping entries whose file has vanished, so N really means N |
| `--order X` | `path` | `path`, `random`, `newest`, `oldest`, `largest`, `smallest` (the last two by pixel count) |
| `--search TEXT` | — | only entries whose path contains TEXT |
| `--min-height N` | — | only entries at least N pixels tall, from the recorded dimensions — no re-probing |
| `-g, --grid [CxR]` | — | open what was just written as a wall; a bare `-g` uses your configured default layout |
| `--play` | off | open it in a single mpv window instead |
| `-D, --display N` | — | monitor(s) for `-g`/`--play`: index, comma list, or `all` |

`--db FILE` points any action at a secondary database; `db` in the `[db]`/`[grid]` config tables sets it permanently. Exports skip entries whose files have vanished from disk and report how many were dropped — `db prune` clears those out for good.

```console
coomplexer db                              # what's indexed, at a glance
coomplexer db index C:\pics C:\videos -r   # build/extend the master index
coomplexer db export -t videos -p          # portrait videos -> auto-named .m3u
coomplexer db export -t images -o all_pics.m3u
coomplexer db export -L --limit 50 --db other.db
coomplexer db search kazuha                # where is that file indexed?
coomplexer db prune -n                     # preview the dead entries
coomplexer db export --order random --limit 50    # 50 at random
coomplexer db export --min-height 1080 -t videos  # 1080p and up
```

### Master playlists

`db master` keeps one playlist per set of filters and rewrites it in place, so
it is a file you can point at forever rather than another timestamped export:

```console
coomplexer db master                       # -> playlists/master.m3u
coomplexer db master -t videos -p          # -> playlists/master_videos_portrait.m3u
coomplexer db master -t videos -g -D all   # refresh it, then shuffle it across every screen
```

The name is derived from the filters and is stable, so re-running the command
updates the same file and reports the drift:

```
Updated .../playlists/master_videos_portrait.m3u
  642 entries  (+12 new, -3 gone)
```

`-o FILE` picks the path explicitly. Since `grid` shuffles by default,
`db master -g` is the one-liner for "rebuild the catalogue and shuffle
everything".

### DB Export Recipes

```console
# Existing default media_cache.db: all indexed videos -> auto-named playlist
coomplexer db export -t videos

# Existing default media_cache.db: first 99 portrait videos -> auto-named playlist
coomplexer db export -t videos -p --limit 99

# Existing default media_cache.db: landscape images to a chosen file
coomplexer db export -t images -L -o D:\playlists\landscape_images.m3u

# Existing default media_cache.db: mixed media, capped, explicit output
coomplexer db export -t mixed --limit 250 -o D:\playlists\mixed_250.m3u

# Existing default media_cache.db: export, then play that playlist in a wall
coomplexer db export -t videos -p --limit 99 -o D:\playlists\portrait99.m3u
coomplexer grid D:\playlists\portrait99.m3u -g 3x1 -v 0 -s 0.5 --no-shuffle

# Secondary DB: inspect it, index into it, export from it
coomplexer db --db D:\indexes\archive.db
coomplexer db index E:\archive -r --db D:\indexes\archive.db
coomplexer db export -t videos -L --limit 50 --db D:\indexes\archive.db

# Use config.toml defaults for db exports, then override one flag at the CLI
coomplexer db export --profile portrait-wall
coomplexer db export --profile portrait-wall --limit 25
```

### Legacy ss.conf profiles

`grid --profile NAME` first looks for `[profiles.NAME]` in `config.toml`; if absent, it falls back to a `[NAME]` section in the old `ss.conf` format (`mode`, `speed`, `volume`, `display`, `duration`, `type`, `portrait`, `recursive` keys).

---

## ctl — control a running wall

```
coomplexer ctl ACTION [VALUE] [VALUE2] [-S ID]
```

Sends a command to every tile of a running wall over mpv's IPC channel, so a wall can be paused, skipped or re-tuned without clicking into its windows. A `stack` window counts as a one-tile wall and answers the same commands. Targets the most recently launched wall unless `-S` names another (`coomplexer stop --list` shows the ids).

| Action | Effect |
|--------|--------|
| `list` | show every running wall, grouped by name, with the display each is on |
| `stop` | close the targeted wall(s) |
| `pause` / `resume` / `toggle` | pause, resume, or flip whichever it currently is |
| `next` / `prev` | skip forward or back in every tile's playlist |
| `speed N` | playback speed (e.g. `1.5`, `0.5`) |
| `volume N` | volume 0–100 |
| `mute` / `unmute` | mute state |
| `swap A B` | trade the positions of two tiles |
| `swap A DIRECTION` | trade with the tile `left`, `right`, `up` or `down` of A |
| `promote A` | move tile A to the first slot |
| `rotate [N]` | shift every tile N places (default 1; negative goes back) |

```console
coomplexer ctl toggle           # pause/resume the wall you just opened
coomplexer ctl speed 1.5
coomplexer ctl volume 40
coomplexer ctl next -S 6a66dec  # a specific wall, by id or id prefix
```

### Rearranging a wall

The last four actions move **windows**, not content. Nothing reloads, nothing
re-seeks, and audio never gaps — the tiles keep playing untouched while their
frames trade places.

```console
coomplexer ctl swap 1 2         # in a 3x1: middle <-> right
coomplexer ctl swap 2 left      # the same thing, said from tile 2
coomplexer ctl promote 2        # bring tile 2 to the first slot
coomplexer ctl rotate           # shift the whole wall one place
coomplexer ctl rotate -1        # ...the other way
```

A **tile index** is the number in each window's title (`coomplexer grid 2 [...]`),
counting from 0. It stays with the tile as it moves, so `swap 1 2` means the same
two tiles however the wall is currently arranged.

Directions resolve geometrically against the tile's current position: `left`
finds the nearest tile in the same row band, so in a `3x2` wall it never picks
the one diagonally above. Asking for a neighbour that does not exist is an error
rather than a silent no-op:

```console
$ coomplexer ctl swap 0 left
Tile 0 has no neighbour to the left.
```

Tiles of different sizes can be swapped — a wall built with `-D 1,2 -g 3x1,2x2`
has cells of two shapes, and a swap resizes both windows as it moves them.

Windows-only: elsewhere the window manager owns tile placement, and the command
says so instead of pretending. Walls launched before this feature shipped recorded
no tile geometry; they report `Nothing moved` and must be relaunched before they
can be rearranged.

### Doing it from the wall itself

An optional mpv script, [`extras/coomplexer.lua`](extras/README.md), turns this
into a keypress: focus a tile and press
<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>&larr;</kbd> to trade places with the tile
beside it. The script reads its own role and session id out of the window title,
so it needs no configuration, and it binds nothing outside a coomplexer window.
It also binds <kbd>Ctrl</kbd>+<kbd>0</kbd> to reset the view — `video-zoom` and
`video-pan-x/y` back to 0, undoing a pinch-zoom and a pan — and, in a `stack`
window, <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>=</kbd> / <kbd>-</kbd> to change
the source zoom `-z` sets at launch without reopening the source. Everything is
also reachable over IPC:

```console
script-message-to coomplexer swap left
script-message-to coomplexer promote
script-message-to coomplexer rotate 1
script-message-to coomplexer zoom 1.5     # a stack: straight to 1.5x
script-message-to coomplexer zoom +0.25   # ...or step from where it is
script-message-to coomplexer reset-view
```

### Named groups

`grid --name NAME` labels a wall. Walls sharing a name are one **group**, and
`-S NAME` targets all of them at once — so several screens can be driven or
closed with a single command:

```console
coomplexer grid ~/videos -D 1 --name office
coomplexer grid ~/clips  -D 2 --name office

coomplexer ctl list             # what is running, grouped, with displays
coomplexer ctl pause -S office  # both walls at once
coomplexer ctl stop  -S office  # close both at once
coomplexer ctl pause --all      # every wall on the machine
```

`ctl list` shows the group, the displays it spans, and each wall inside it:

```
Running walls (newest first):
  lounge            display 3  1 wall  1 tile
      6a66ffdb7318  1/1 tiles  started 02:51  1x1  1 files  display 3
  office            displays 1,2  2 walls  3 tiles
      6a66ffda89e0  1/1 tiles  started 02:51  1x1  1 files  display 2
      6a66ffd87b84  2/2 tiles  started 02:51  2x1  2 files  display 1
```

`-S` resolves in order: an exact session id, then a group name, then an
unambiguous id prefix. `stop -S NAME` closes a whole group the same way.

Walls launched before 1.9 have no IPC channel and must be relaunched to be controllable. `ctl` reports how many tiles accepted the command, so a partially dead wall is visible rather than silently ignored.

---

## playlists — find a saved playlist again

```
coomplexer playlists [-n N] [--filter TEXT] [--paths]
```

Generated playlist filenames are self-describing (`260702_scrape_kpopfap_eunha_n99_1782978416.m3u`), which is excellent for an archive and unhelpful when you want to reopen the wall you made ten minutes ago. This lists them newest first with the date, kind, entry count and search term parsed back out.

| Flag | Default | Description |
|------|---------|-------------|
| `-n, --limit N` | `20` | show at most N |
| `--filter TEXT` | — | only playlists whose filename contains TEXT |
| `--paths` | off | print bare paths only, one per line (for scripts) |
| `--interactive` / `--no-interactive` | auto | ask which playlist to open after listing; on by default when stdin *and* stdout are a terminal |
| `--playlist-dir DIR` | the usual playlists dir | where to look |

### Picking one to open

On a terminal, the listing is followed by a prompt:

```
open> 2 -g 2x2 -s 0.5
```

The first word is the playlist number; everything after it is passed to `grid` verbatim, so any grid flag works. The launch runs as a real `coomplexer grid` command, which means `config.toml` defaults, `[profiles.default]` and flag validation apply exactly as if you had typed it.

**Tab** completes at every position: playlist numbers on the first word, then grid flag names, then a flag's own values (`-t ` offers `images videos mixed`, `-g ` offers common layouts). The flag list is read from the grid parser itself, so it is never out of date.

`q`, `quit`, Ctrl-C or Ctrl-D back out without launching anything. A bad answer re-asks rather than exiting.

Completion and inline history suggestions need [prompt_toolkit](https://python-prompt-toolkit.readthedocs.io/) (`pip install "coomplexer[tui]"`). Without it the prompt still works, using plain line input — and on POSIX, readline editing.

```console
coomplexer playlists                  # what have I made lately?
coomplexer playlists --filter eunha
coomplexer grid --recent              # just open the newest one
coomplexer grid --recent eunha        # newest one matching 'eunha'
```

---

## scrape — multi-site video scraper / player / downloader

```
coomplexer scrape [options] [SEARCH TERM...]
```

Collects video URLs from one or more scraping sources picked with `--source` — reddit subreddits by default; kkzz.kr and kgirls.net tag search; several at once with a comma list or `all` — matching a search term (auto-translated to hangul for the Korean boards), or simply the newest posts when no term is given. Results are resolved to live direct media URLs by default and written to a self-describing `.m3u` playlist (default location: `./playlists` next to the script, or the per-user data dir when pip-installed). Playlist filenames follow the schema `{yymmdd}_{command}_{tags}_n{count}_{epoch}.m3u` — e.g. `260702_scrape_kpopfap_itzy_yuna_n99_1782972363.m3u` — so a folder of playlists stays legible: date, source, options that shaped the selection, entry count, and a unique epoch suffix. Static images, reddit galleries, and permalinks are filtered out before resolution; dead links are dropped.

`-n/--limit` has two explicit modes:

- `--limit-mode posts` *(default)*: inspect the newest N candidate submission URLs, then resolve that batch. If some are dead, the written direct-URL playlist can contain fewer than N entries.
- `--limit-mode live`: keep scraping and resolving pages until N live direct URLs are written, or until the source runs out of pages.

Two design notes worth knowing:

- **`--source` picks the site(s); each source is a fallback chain.** `--source reddit` (default) is the subreddit pipeline described below. `--source kkzz` tag-searches **kkzz.kr** (a WordPress gif board): the search list and post pages are plain server-rendered HTML, each post embeds its clips as imgur mp4s, and those are rewritten to `i.imgur.com` direct files — so no bot-wall, no cookies, and no yt-dlp round trip during resolution. `--source kgirls` tag-searches **kgirls.net**, which hosts its own clips; its search list sits behind Cloudflare, so it needs a FlareSolverr endpoint (see below). `-s/--subreddit`, `--solver`, and `--cookies` are reddit-only and are ignored for other sources. New sites plug in as new fetchers in `scrape.SOURCES`.
- **Several sources can be scraped in one run, and the search term is auto-translated per source.** `--source reddit,kkzz,kgirls` (any comma list) or `--source all` searches every listed site in one run: `-n` is split evenly between them (a source that comes up short passes its leftover share to the next), and everything lands in one combined playlist. The Korean boards (kkzz, kgirls) tag their posts in hangul, so a non-hangul search term is translated to Korean automatically — `scrape --source all shuhua` searches reddit for `shuhua` and kkzz/kgirls for `슈화` — via Google Translate's keyless web endpoint (one request per run, only when a Korean source is in play). A term that already contains hangul is used verbatim, and a failed translation falls back to the original term with a warning. `--no-translate` turns the translation off; passing the hangul term yourself works exactly as before. Note the translator translates *meaning*, so idol names transliterate cleanly (`shuhua` → `슈화`, `karina` → `카리나`) but phrases that parse as English can go sideways (`ive wonyoung` → `나 원영이야`, "I'm Wonyoung") — pass the hangul directly in those cases, or give both scripts yourself with a **piped term**: `"iroha|이로하"` makes reddit search `iroha` and the Korean boards `이로하`, with no translation request made at all (each source picks the alternative in its own script; order doesn't matter).
- **kgirls.net needs FlareSolverr for its Cloudflare-guarded search.** kgirls' search/list pages return a Cloudflare `403` "Just a moment…" challenge to any plain client, so `--source kgirls` routes those pages through a [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) instance — a headless browser that clears the challenge and returns the rendered HTML — set with `--flaresolverr URL` (e.g. `--flaresolverr http://host:8191/v1`) or the `[scrape] flaresolverr` config key. FlareSolverr's `cf_clearance` cookie is bound to *its* IP and browser fingerprint, so it can't be handed back to the local fetcher; the list fetch itself goes through FlareSolverr, typically running on a seedbox/VPS. The individual post pages and the media files serve directly, so only the list pages pay the FlareSolverr round trip. Without an endpoint, `--source kgirls` fails fast with a message telling you to set one.
- **Submissions come straight from reddit first, with an archive fallback.** The primary source is old.reddit's public JSON (`search.json` for a term, the `new.json` listing for a whole subreddit) — no API key needed. When reddit refuses the request or returns nothing (banned/private subreddits), the scrape automatically falls back to the Arctic Shift archive on photon-reddit.com, a third-party index that also preserves content live reddit can no longer serve. The output tells you which source was used.
- **Reddit gates its JSON behind a JavaScript bot-wall, cleared headlessly by default.** Unauthenticated requests to `search.json`/`new.json` get a `403` HTML block page: reddit serves a tiny page whose inline script computes a `solution` from a server-issued seed, submits it to mint a `token_v2` cookie, and only then serves JSON (which additionally requires same-origin XHR headers). By default `scrape` clears this itself with `--solver auto`: it fetches the challenge, runs the challenge script with **Deno** (executing reddit's actual code under a minimal DOM shim, so it survives reddit changing the math), submits the solution, and reuses the resulting cookies — no browser needed. `--solver python` replicates the current operation without Deno (works today, but brittle if reddit changes it); `--solver off` disables the bypass and relies on the archive fallback. As an alternative to solving, `--cookies firefox` (or a `cookies.txt` path) lends the scraper a browser jar that already cleared the challenge — Firefox's store is read directly (stdlib), while Chrome/Edge cookies are encrypted and must be exported to a `cookies.txt`. The solver needs `curl_cffi` (the `[net]` extra); if it can't run, the scrape falls through to the archive.
- **The playlist stores direct media URLs by default.** Redgifs links are resolved through the Redgifs API with one temporary token; other hosts use `yt-dlp -g`. The written playlist is deduplicated after resolution and dead links are dropped, so mpv can prefetch without invoking yt-dlp at play time. Direct CDN URLs can expire, so use `--no-resolve` when you want an archival page-URL playlist instead.
- **The playlist is streamed to disk as links arrive.** `scrape` prints a `Streaming playlist:` path near the start of the run. In live mode, each resolved direct URL is appended and flushed immediately; if the process is killed, that file still contains the live URLs collected so far. On graceful completion the file may be renamed so its `n<count>` component matches the final entry count.
- **Gfycat is treated as an archive cutoff.** Gfycat is defunct, so when a scrape reaches a `gfycat.com` URL it stops paginating, keeps links collected before that point, and writes whatever live direct URLs were already resolved.
- **Interactive scrapes can be stopped with `q`.** Press `q` in the terminal to stop after the current page/resolution batch and proceed with the links collected so far.
- **Every run is remembered, and `--new-only` skips what you already have.** Each playlist URL a scrape writes is recorded in a `scraped` table inside the media index (`media_cache.db`; `--db FILE` selects another, `--no-history` opts a run out). `--new-only` loads that history first and silently skips known URLs during collection, so repeating a scrape of the same term only surfaces posts that appeared since the last run — dead links are deliberately *not* recorded, so a transient failure gets retried next time. `db stats` shows the history size.
- **Downloads can skip finished files across runs.** `-d --download-archive` hands yt-dlp a [download archive](https://github.com/yt-dlp/yt-dlp#video-selection) (bare flag: `archive.txt` inside the download dir; or name a file to share one archive across scrapes): every completed download is recorded there and skipped on repeat runs. `--output-template` overrides the output filename template (default `%(title)s [%(id)s].%(ext)s`). Combined with `--new-only`, a repeated `scrape -d` of the same term becomes an incremental sync.
- **`-a/--append` merges existing playlists and local media into one combined playlist.** Each `-a PATH` (repeatable) names an `.m3u` playlist, a folder, or a media file whose entries are placed *ahead of* the fresh scrape results in a second, `combined`-named playlist; the scrape-only `.m3u` is still written on its own, and `--play`/`-g` open the combined one. Local `-a` entries can be filtered like a grid scan: `-t/--type` by media type, `-p/--portrait` / `-L/--landscape` by orientation (probed once, cached in the media db), `-r/--recursive` for folder scans — URLs inside appended playlists pass through unfiltered (probing them would cost a network round trip each). Note the flag reshuffle in 1.8.0: **`-p` now means `--portrait` and `-t` means `--type`** (matching `grid`/`db`); playing is `--play`, and the term flag is `--term`. To combine already-saved playlists *without* scraping anything new, use `grid` directly — it accepts several playlists/folders at once (positionally or as `-a` flags) and `-o` saves the merged result: `coomplexer grid -a a.m3u -a b.m3u -g 3x1 -o`.

### YouTube Shorts

`--source youtube` searches `https://www.youtube.com/hashtag/<term>/shorts`, taking the first batch from the page itself and paging further through the same InnerTube endpoint the page calls (36 videos per page).

Its links are written to the playlist as **YouTube page URLs, unresolved on purpose**:

```
https://www.youtube.com/shorts/yCIICULTinI
https://www.youtube.com/shorts/AZZh295Y_go
```

Every other source resolves to a direct media URL at scrape time. YouTube cannot be treated that way: its media URLs are short-lived and tied to the client that requested them, so a resolved playlist starts failing almost immediately. Leaving the page URLs in place lets mpv's own yt-dlp hook resolve each one at the moment a tile reaches it — fresh, and only for what actually gets played.

Three consequences worth knowing:

- `--ytdl=no`, which coomplexer normally passes to mpv for a fully resolved playlist, is **not** passed when the playlist contains these links. Otherwise every YouTube entry would fail to load.
- The term is not auto-translated for this source. YouTube hashtags are language-agnostic, so `카즈하` and `kazuha` are simply different tags; a piped term (`"kazuha|카즈하"`) names both.
- `--source all` now includes youtube, so `-n` splits four ways rather than three.

Because nothing is resolved, `-d/--download` still works normally — yt-dlp downloads from the page URLs directly.

### Options

| Flag | Default | Description |
|------|---------|-------------|
| `--source SRC[,SRC...]` | `reddit` | site(s) to scrape, comma-separated or `all`: `reddit` (subreddits, with archive fallback), `kkzz` (kkzz.kr tag search), `kgirls` (kgirls.net tag search, needs `--flaresolverr`), `youtube` (Shorts by #hashtag, links left unresolved); multiple sources split `-n` between them |
| `--no-translate` | off | keep the search term verbatim everywhere; by default a non-hangul term is translated to Korean for `kkzz`/`kgirls` while reddit gets the original |
| `--flaresolverr URL` | — | FlareSolverr endpoint (e.g. `http://host:8191/v1`) used to clear Cloudflare for sources that need it (`kgirls`); set once via `[scrape] flaresolverr` in config |
| `-s, --subreddit NAME` | `kpopfap` | subreddit to scrape (reddit source only) |
| `-n, --limit N` | `100` | count used by `--limit-mode`: candidate posts or live direct URLs |
| `--limit-mode posts/live` | `posts` | `posts` inspects the newest N candidates; `live` targets N resolved direct URLs |
| `--max-pages N` | mode-dependent | maximum source pages to inspect; `0` = no cap. Unset means 8 pages in posts mode and no cap in live mode |
| `--play` | off | open the playlist in mpv when done (was `-p` before 1.8.0) |
| `-g, --grid [CxR]` | off | tile the playlist with the `grid` command when done; optionally carries the layout inline (`-g 3x1`) |
| `--term TERM` | — | search term as a flag, same as the positional; quote multi-word terms (was `-t` before 1.8.0) |
| `--grid-mode CxR` | `3x1` | grid layout used by `-g` when no layout is given inline; invalid without `-g/--grid` |
| `-D, --display N` | — | monitor(s) to show the result on: forwarded to the grid with `-g` (index, comma list, or `all`), or the single monitor the `--play` mpv window fills; invalid without `--play`/`-g` |
| `-a, --append PATH` | — | merge PATH (`.m3u` playlist, folder, or media file) into a combined playlist after the scrape (repeatable); `--play`/`-g` open the combined one |
| `-t, --type images/videos/mixed` | `mixed` | media type filter for local `-a` entries; invalid without `-a` |
| `-p, --portrait` / `-L, --landscape` | off | keep only local `-a` files of that orientation (probed once, cached in the media db); invalid without `-a` |
| `-r, --recursive` | off | scan `-a` folders recursively; invalid without `-a` |
| `--solver auto/deno/python/off` | `auto` | clear reddit's JS bot-wall headlessly: `auto` (Deno if installed, else Python), `deno`, `python`, or `off`; ignored when `--cookies` is set |
| `--cookies firefox\|FILE` | — | use a browser's reddit cookies instead of the solver: `firefox` (read directly) or a `cookies.txt` path |
| `--new-only` | off | skip URLs already collected by earlier runs (recorded in the media db scrape history) |
| `--history` / `--no-history` | on | record playlist URLs in the media db scrape history so `--new-only` can skip them later |
| `--db FILE` | `media_cache.db` | alternate media index database for the scrape history |
| `-d, --download [TERM]` | off | download everything with yt-dlp (TERM may carry the search term) |
| `--download-archive [FILE]` | — | with `-d`: yt-dlp download archive so finished videos are skipped on repeat runs; bare flag = `archive.txt` inside the download dir |
| `--output-template TMPL` | `%(title)s [%(id)s].%(ext)s` | with `-d`: yt-dlp output filename template |
| `-j, --jobs N` | `8` | concurrent downloads |
| `-o, --output-dir DIR` | `./<search term>` | download destination |
| `-f, --format SEL` | `mp4` | yt-dlp format selector (used for resolution and download) |
| `--playlist-dir DIR` | `./playlists` | where the `.m3u` playlist is written |
| `--no-resolve` | off | write original page URLs instead of live direct media URLs |

### Examples

```console
# Scrape to a playlist in ./playlists
coomplexer scrape "search term"

# Tag search on kkzz.kr instead of reddit (imgur clips, no bot-wall)
coomplexer scrape --source kkzz 슈화
coomplexer scrape --source kkzz -g 3x1 -n 30 슈화

# All three sites in one run: -n is split between them, reddit searches
# "shuhua" and the Korean boards search the auto-translated "슈화"
coomplexer scrape --source all -n 30 shuhua
coomplexer scrape --source reddit,kkzz shuhua

# Tag search on kgirls.net (self-hosted clips, needs a FlareSolverr endpoint)
coomplexer scrape --source kgirls --flaresolverr http://host:8191/v1 슈화
# ...or set it once so you can omit the flag:
coomplexer config --init   # then edit [scrape] flaresolverr = "http://host:8191/v1"
coomplexer scrape --source kgirls 슈화

# Inspect the latest 99 candidate posts; dead links may reduce the output count
coomplexer scrape -s kpopfap -n 99 karina

# Keep scraping until 99 live direct URLs are written, or the source runs out
coomplexer scrape -s kpopfap -n 99 --limit-mode live karina

# If Gfycat is reached or you press q, the playlist is written with what exists
coomplexer scrape -n 99 --limit-mode live eunha

# Same live-target mode, but cap the search to the first 12 source pages
coomplexer scrape -s kpopfap -n 99 --limit-mode live --max-pages 12 karina

# ...and immediately play it in mpv
coomplexer scrape --play "search term"

# ...or tile it into a 3x1 grid instead (-g takes the layout inline)
coomplexer scrape -g 3x1 "search term"

# -D picks the monitor(s): grid on monitors 1+2, or play on monitor 3
coomplexer scrape -g 3x1 -D 1,2 "search term"
coomplexer scrape --play -D 3 "search term"

# Terms can sit anywhere, or ride the --term flag
coomplexer scrape -g 3x1 -n 99 shuhua
coomplexer scrape -n 99 --term "ive wonyoung"

# Piped term: explicit per-script alternatives, no translation request --
# reddit searches iroha, kkzz/kgirls search 이로하
coomplexer scrape --source all -n 30 "iroha|이로하"

# Append an old playlist and a folder's portrait videos to the scrape
# results: the scrape .m3u is written normally, then everything lands in
# one combined playlist that the 3x1 grid opens
coomplexer scrape -g 3x1 -n 999 -D 3 --source reddit,kkzz,kgirls "iroha|이로하" ^
    -a D:\playlists\260714_scrape_iroha_n51.m3u ^
    -a C:\pics\groups\illit\iroha -t videos -p

# Combine already-saved playlists without scraping: that's grid's job
coomplexer grid a.m3u b.m3u C:\pics\iroha -t videos -p -g 3x1 -o

# Reddit's JS bot-wall is cleared headlessly by default (Deno solver)
coomplexer scrape -n 99 shuhua
# ...or force the pure-Python solver, or lend it browser cookies instead
coomplexer scrape -n 99 --solver python shuhua
coomplexer scrape -n 99 --cookies firefox shuhua

# Invalid: --grid-mode alone does not launch grid
coomplexer scrape -n 99 --limit-mode live eunha --grid-mode 3x1

# Correct after a scrape has already saved a playlist:
coomplexer grid playlists\260702_scrape_kpopfap_eunha_n99_1782978416.m3u -g 3x1

# Correct one-step scrape-and-grid:
coomplexer scrape -n 99 --limit-mode live -g 3x1 eunha

# Scrape only; then launch with full grid controls like speed and volume
coomplexer scrape -s kpopfap -n 99 --limit-mode live --playlist-dir D:\playlists karina
coomplexer grid D:\playlists\260702_scrape_kpopfap_karina_n99_1782972363.m3u -g 3x1 -v 0 -s 0.5 --no-shuffle --mpv-arg=--ytdl=no

# Repeat a scrape but only keep what earlier runs haven't collected
coomplexer scrape --new-only "search term"

# Incremental download sync: skip known URLs while scraping AND let yt-dlp
# skip files it already finished (archive.txt lands in the download dir)
coomplexer scrape "search term" --new-only -d --download-archive

# Custom download filenames via a yt-dlp output template
coomplexer scrape -d --output-template "%(id)s.%(ext)s" "search term"

# Download the 25 newest matches with 4 parallel workers
coomplexer scrape -n 25 -j 4 -d "search term"

# -d can carry the term itself; pick a custom destination and format
coomplexer scrape -d "search term" -o D:\downloads -f "bestvideo+bestaudio"

# Any subreddit works
coomplexer scrape -s videos -n 50 "cats"

# No search term at all: the subreddit's newest submissions
coomplexer scrape -s videos --play

# Or send playlists somewhere else entirely
coomplexer scrape --playlist-dir D:\playlists "search term"

# Archival playlist: store page URLs and let mpv/yt-dlp resolve later
coomplexer scrape --no-resolve "search term"

# Uncapped posts-mode archive scrape; useful when you explicitly want page URLs
coomplexer scrape --no-resolve --max-pages 0 -n 500 "search term"
```

---

## stack — stack videos into one mpv window, in a row or a column

```
coomplexer stack [options] INPUT [INPUT INPUT]
```

Plays videos stacked in a single mpv window using its built-in filtergraph, looping forever. Takes **exactly 1 input** (tripled across the stack) **or 3 inputs**. By default the panes go side by side in a row; `-V/--vertical` stacks them one above the next in a column instead. The input can also be a single YouTube/page URL, which is resolved to direct streams with yt-dlp first.

`-z` is not a decision you are stuck with: with
[`extras/coomplexer.lua`](extras/README.md) installed,
<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>=</kbd> / <kbd>-</kbd> change the zoom of a
stack that is already playing. It rewrites the crop in the running filtergraph,
so the source is never reopened — a URL keeps playing rather than being
re-resolved by yt-dlp — and <kbd>Ctrl</kbd>+<kbd>0</kbd> puts it back to the
value `-z` launched with.

The window is launched detached, the way `grid` launches a wall: the prompt comes back immediately and the stack keeps playing until you close it. It is recorded as a one-tile session, so `coomplexer ctl` drives it (`ctl pause`, `ctl speed 1.5`, `ctl volume 40`) and `coomplexer stop` closes it from the terminal. `ctl list` shows it alongside any walls, labelled `stack row` or `stack column`. The rearranging actions (`swap`, `promote`, `rotate`) do not apply — there is one window and nothing to trade places with.

Local panes are normalized to the first input's display size on the axis the stack requires — a shared **height** for a row (`hstack`), a shared **width** for a column (`vstack`) — so mixed resolutions can be stacked together. The measurement happens after `-r`, since rotation swaps the two axes.

### Choosing a direction

A row of three 16:9 clips is 48:9 (≈5.33), which suits an ultrawide or a landscape monitor. A column of three is 16:27 (≈0.59), which is within a few percent of a 1200×1920 portrait panel — so `-V -D N` fills a rotated monitor with only a thin pillarbox at the sides.

### Options

| Flag | Default | Description |
|------|---------|-------------|
| `-V, --vertical` | off | stack the panes into a column instead of a row |
| `-r, --rotate {1,3}` | — | rotate every pane: `1` = 90°, `3` = 270° |
| `-z, --zoom FACTOR` | `1` | zoom into the centre of the source before stacking; `1.2` keeps the middle 1/1.2 of each axis. Must be ≥ 1 |
| `-s, --speed N` | `0.4` | playback speed |
| `-D, --display N` | — | 1-based monitor to fill with the stack window, borderless and pinned like a grid tile (default: a normal mpv window placed by the OS) |

### Examples

```console
# One file tripled side-by-side (slow motion by default)
coomplexer stack clip.webm

# Three files as a vertical column, filling portrait monitor 3
coomplexer stack -V -D 3 a.mp4 b.mp4 c.mp4

# One clip tripled down a portrait monitor
coomplexer stack -V -D 3 clip.webm

# A YouTube link tripled, filling monitor 3
coomplexer stack -D 3 https://youtu.be/XXXX

# Same, zoomed 20% into the centre of the source
coomplexer stack -D 3 -z 1.2 https://youtu.be/XXXX

# The prompt returns straight away; drive or close the window from there
coomplexer stack -D 3 -r 1 https://youtu.be/XXXX
coomplexer ctl speed 1.0
coomplexer stop

# One file tripled at half speed
coomplexer stack -s 0.5 clip.webm

# Three different files, each rotated 90 degrees
coomplexer stack -r 1 a.webm b.webm c.webm

# Three different files, no rotation, normal speed
coomplexer stack -s 1.0 a.webm b.webm c.webm

# A YouTube link tripled, rotated 270 degrees, at normal speed
coomplexer stack -r 3 -s 1.0 https://youtu.be/XXXX
```

---

## config — defaults and profiles

```
coomplexer config [--init] [--edit] [--force] [--path]
```

| Flag | Description |
|------|-------------|
| *(none)* | show the active config file |
| `--init` | write a fully commented starter `config.toml` |
| `--edit` | open the config in your editor (creates it first if missing) |
| `--force` | with `--init`, overwrite an existing file |
| `--path` | print the config file location and exit |

### The config file

> A copy of exactly what `--init` writes is committed as
> [`config.example.toml`](config.example.toml) in the repo root, so the full
> schema can be read without generating one.

`config.toml` is looked up in two places: the repo root first (portable/checkout usage), then the per-user config directory — `%APPDATA%\coomplexer` on Windows, `~/.config/coomplexer` on Linux, `~/Library/Application Support/coomplexer` on macOS — which is where it is created for a pip-installed copy. `coomplexer config --path` prints the active location, and `--config PATH` overrides it per-invocation. The file is entirely optional — the suite runs fine without it. Keys are the **long option names** of each command; dashes and underscores are interchangeable, and TOML types map naturally:

```toml
# Per-command defaults
[scrape]
subreddit = "videos"
limit = 50
limit-mode = "posts"           # posts = newest candidates; live = target live URLs
max-pages = 0                  # 0 = no cap
playlist-dir = "D:/playlists"
no-resolve = true              # archival playlists: write page URLs instead

[grid]
grid = "3x2"                  # COLSxROWS as a string
volume = 20
recursive = true
mpv-arg = ["--vo=gpu-next"]   # list options are TOML arrays

[stack]
speed = 1.0
vertical = true               # stack into a column instead of a row

# Named option bundles, applied with '--profile NAME' on any command.
# A profile's keys must be valid for the command you use it with. For grid,
# [profiles.default] is applied automatically when present.
[profiles.default]
grid = "3x1"
speed = 0.5
volume = 0

[profiles.portrait-wall]
grid = "3x1"
portrait = true
type = "videos"

[profiles.quick-look]
limit = 25
play = true
```

```console
coomplexer grid C:\videos --profile portrait-wall
coomplexer grid C:\path\playlist.m3u          # uses [profiles.default] if present
coomplexer scrape "search term" --profile quick-look
coomplexer scrape "search term" --config D:\configs\coomplexer.toml
coomplexer db export --profile portrait-wall
coomplexer stack clip.webm --profile slow-stack
```

### Config Commands

```console
# Show the active config file contents
coomplexer config

# Print the active config path
coomplexer config --path

# Create a starter config, refusing to overwrite an existing one
coomplexer config --init

# Overwrite the starter config deliberately
coomplexer config --init --force

# Create the config if needed and open it in your editor
coomplexer config --edit

# Inspect an alternate config file
coomplexer config --config D:\configs\coomplexer.toml
```

### Precedence

Lowest to highest — later layers override earlier ones:

1. built-in defaults
2. the `[command]` table in config.toml
3. `[profiles.default]` for `grid` only
4. the `--profile NAME` bundle
5. explicit CLI flags

### Validation

Unknown keys fail fast with the list of valid keys for that command:

```
profile 'bad': 'frobnicate' is not a grid option.
Valid keys: display, dry_run, duration, fit, grid, landscape, limit, ...
```

Malformed TOML reports the line and column. Files saved with a UTF-8 BOM (Notepad, PowerShell) are handled fine.

---

## doctor — check the environment

```
coomplexer doctor [--flaresolverr URL] [--config PATH]
```

One report covering everything the suite depends on, instead of discovering a missing tool mid-run:

- **external tools** on `PATH` with their versions: `mpv` and `yt-dlp` (required), `deno` and `ffprobe` (optional — the reddit solver has a Python fallback, probing has Pillow/PyAV)
- **python packages**: `screeninfo` (required by grid), `curl_cffi` (`[net]` extra), `pillow` / `av` (`[probe]` extras)
- **services**: the FlareSolverr endpoint is pinged when one is configured — via `--flaresolverr` or the `[scrape] flaresolverr` config key — reporting its version or the connection error
- **state**: the active config file, the media index (with entry counts), and the playlists directory

Exits `0` when every required tool is present, `1` otherwise, so it can gate scripts:

```console
coomplexer doctor && coomplexer scrape --source all -n 30 "search term"
```

### Options

| Flag | Default | Description |
|------|---------|-------------|
| `--flaresolverr URL` | from config | FlareSolverr endpoint to ping |
| `--config PATH` | auto | alternate config.toml to read the endpoint from |

---

## Troubleshooting

Start with `coomplexer doctor` — it checks every tool, package and service below in one pass. Then re-run the failing command with `--verbose`: every failure the suite handles quietly (a source falling back, a retried request, a file that could not be probed, a URL yt-dlp gave up on) is reported there with its cause and a traceback.

| Symptom | Fix |
|---------|-----|
| anything silently returning less than expected | re-run with `--verbose` — the causes are logged there rather than swallowed |
| a `stack` window closes by itself | re-run with `--verbose` and read the mpv log at the path it prints; if YouTube asks for a login, add `--cookies firefox` |
| `mpv not found on PATH` | install mpv and ensure the folder containing `mpv.exe` is on `PATH` |
| `The 'grid' command needs the screeninfo package` | `pip install screeninfo` |
| `-p`/`-L` filters everything out | probing failed — install `pillow`/`av` or ensure `ffprobe` is on `PATH`, then delete `media_cache.db` and retry |
| grid tiles misplaced / wrong monitor | check `-D` (1-based); the error message lists detected monitors |
| scrape returns 0 links | the archive had no matches for that term/subreddit; try a broader term or a higher `-n` |
| scrape writes fewer live URLs than requested | the source ran out, reached the defunct Gfycat cutoff, or you pressed `q`; the playlist still contains the live direct URLs collected so far |
| scrape was force-stopped | open the path printed as `Streaming playlist:`; entries appended before the stop are flushed to disk |
| scrape direct resolution fails | install/update `yt-dlp`, or use `--no-resolve` to write archival page URLs |
| scrape downloads fail | yt-dlp couldn't handle those hosts — failures are reported per-URL with the reason |
| stale results in a grid after files changed | orientation cache keys on path + mtime and self-heals; delete `media_cache.db` to force a full re-probe |
