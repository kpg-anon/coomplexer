# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.12.1] - 2026-12-24

### Fixed
- **`stack` no longer closes itself on YouTube URLs that are not valid yet.**
  YouTube can issue media URLs that answer `403 Forbidden` until a few seconds
  after they were minted. yt-dlp reports that moment as `available_at` and
  sleeps until then when it downloads, but mpv opened the URL at once, got the
  403 and exited. `stack` now loads a small mpv script (`ytdl_wait.lua`) that
  holds the load until the URLs are valid.
- **`stack --verbose` shows why a window closed.** mpv runs detached with its
  output discarded, so its errors were lost. `--verbose` now writes an mpv log
  to `logs/stack.log` in the user data dir and prints the path.

## [1.12.0] - 2026-08-23

### Added
- **`grid -S/--size MB`**: keep only files of at least MB megabytes, as a cheap
  stand-in for "long or high quality" -- `coomplexer grid C:\videos -S 100`
  drops everything under 100 MB. It is a `stat`, not a probe, so it runs before
  the `-p/-L` orientation filter and every file it drops is one the probe never
  has to open. A megabyte is 1024x1024 bytes, matching what a file manager
  shows. URLs have no local size and pass through unmeasured, the way they do
  for the orientation filter; the count is logged. A bare `-o` tags the
  auto-named playlist with the floor (`..._100mb_...`). Note that `-S` is
  `--session` on `stop` and `ctl`; on `grid` it is the size floor.
- **`grid --empty`**: open the tiles with nothing loaded, as drop targets.
  `coomplexer grid -g 2x2 -D 2` now puts four idle mpv windows on monitor 2
  instead of refusing to run, so files can be dragged onto individual tiles by
  hand; `--empty` says the same thing explicitly. Dropping follows mpv's own
  rules -- a plain drop replaces that tile's playlist, Shift+drop appends. The
  wall is a wall like any other: pinned, named with `--name`, and closed by
  `stop`. Giving grid no input used to be a usage error, and the flags that
  select or reshape a file list (`-t`, `-r`, `-p`, `-L`, `--limit`, `-o`, `-n`,
  `--no-split`, `--no-shuffle`) are now refused in this mode rather than
  quietly doing nothing.
- **`ctl swap` / `promote` / `rotate`**: rearrange a running wall without
  closing it. `coomplexer ctl swap 1 2` trades two tiles;
  `coomplexer ctl swap 2 left` says the same thing from a tile's point of view
  and resolves the neighbour geometrically, so `left` in a `3x2` finds the tile
  in its own row rather than the one diagonally above. `promote A` brings a tile
  to the first slot and `rotate [N]` shifts the whole wall. Only **windows**
  move — no reload, no re-seek, no audio gap, because the mpv processes are
  never touched. Cells of different sizes swap correctly, so a
  `-D 1,2 -g 3x1,2x2` wall rearranges too. Windows-only; elsewhere the window
  manager owns placement and the command says so.
- The session manifest now records each tile's **geometry**, rewritten whenever
  a tile moves, so an arrangement survives between commands. Walls launched
  before this release have no geometry recorded and must be relaunched before
  they can be rearranged.
- **`extras/coomplexer.lua` now zooms a running stack.**
  `Ctrl+Shift+=` / `Ctrl+Shift+-` change the source zoom that `stack -z` sets at
  launch, for when you only realise you wanted it once the video is playing. It
  rewrites the crop in the running filtergraph, so **the source is never
  reopened** -- a yt-dlp-resolved URL keeps playing from where it was instead of
  being re-resolved. Both stack shapes are handled: the `vf` property for a URL
  input, `lavfi-complex` for local files. `vf` is read and written as a native
  value, because its string form length-prefixes the graph
  (`lavfi=graph=%49%crop=...`) and editing the graph without fixing that byte
  count hands mpv a truncated filter.
- **`Ctrl+0` resets the view** in any coomplexer window: `video-zoom` and
  `video-pan-x/y` back to 0, undoing a trackpad pinch-zoom and a pan, and in a
  stack the source zoom back to its `-z` value. `panscan` is deliberately left
  alone -- grid launches its tiles with `--panscan=1.0` to crop-to-fill, so
  zeroing it would letterbox the tile rather than restore it.
- The script now recognises `stack` windows as well as wall tiles, and binds
  only what applies to each. New `zoom_step` (0.1) and `zoom_max` (8.0)
  script-opts; the zoom and reset keys run in-process rather than shelling out
  to `coomplexer`, so they respond instantly.
- **`extras/coomplexer.lua`**: an optional mpv script that turns wall
  rearranging into a keypress — focus a tile, press `Ctrl+Shift+Left`, and it
  trades places with the tile beside it. It identifies its own window and
  session from the title, so it needs no configuration, and it binds nothing
  outside a coomplexer window. See `extras/README.md`.

### Changed
- **`stack` no longer holds the terminal.** It launched mpv in the foreground
  and waited, so `coomplexer stack -D 3 -r 1 https://youtu.be/...` blocked the
  shell until the window was closed by hand. It now launches detached like
  `grid` does, and records itself as a one-tile session -- so `ctl pause`,
  `ctl speed 1.5` and `stop` reach the stack window, and `ctl list` shows it as
  `stack row` / `stack column` next to any walls. The window also carries the
  `--title=coomplexer stack [id]` marker, so `stop --all` sweeps an orphaned
  one; that sweep now matches any coomplexer title rather than grid's alone.

  What this costs: mpv's exit status is no longer inspected, so the
  `mpv exited with status 2 -- the stack did not play` message is gone. An
  unreadable input now just closes its window, the same way a failed grid tile
  does.

### Fixed
- **`pin_window` never actually moved a window on 64-bit Windows.**
  `SetWindowPos` is called through `ctypes.windll.user32` with no `argtypes`
  declared, so the Python `int` `-1` for `HWND_TOPMOST` was marshalled as a
  32-bit value. `HWND` is 64-bit, so the callee saw `0x00000000FFFFFFFF`
  instead of all-ones — an invalid `hWndInsertAfter` — and every call returned
  `FALSE` with `ERROR_INVALID_WINDOW_HANDLE` (1400). Passing
  `ctypes.c_void_p(-1)` sign-extends it properly. (`SWP_NOZORDER` is not a
  workaround: Windows validates the handle before honouring the flag.)

  This was invisible because tiles also get `--geometry` on the command line and
  mpv places borderless windows accurately by itself, so the wall looked right
  while the whole pinning pass was silently dead. What was actually lost: the
  DWM invisible-frame correction never ran, and tiles were never really
  `HWND_TOPMOST`.

## [1.11.0] - 2026-08-07

### Added
- **`grid --no-split`**: stop dealing the results round-robin across the
  tiles. Every window gets the whole playlist instead of its own `1/N` share,
  so a 6-tile wall built from 20 clips plays all 20 in each tile rather than
  three or four. Each tile's copy is shuffled independently, so the windows
  draw from the same pool without running in lockstep; with `--no-shuffle`
  they keep the shared order and mirror one another. Because no tile can now
  come up empty, the wall also stops trimming itself to the file count --
  two files still fill a `3x2` layout. Also settable as `no-split = true`
  under `[grid]` in config.toml.

## [1.10.0] - 2026-08-03

First release published to PyPI, so `pipx install coomplexer` and
`pip install coomplexer` work without a clone.

### Added
- **`stack -V/--vertical`**: stack the three panes into a column (`vstack`)
  instead of a row, for a monitor in portrait. Three 16:9 clips make a 16:27
  column, which fills a 1200x1920 panel with only a thin pillarbox --
  `coomplexer stack -V -D 3 a.mp4 b.mp4 c.mp4`. The two directions normalize
  on opposite axes, because that is what each filter demands: `hstack` needs
  every pane at the same height, `vstack` the same width, and either one
  refuses the whole graph when a pane differs. So the reference measurement
  and the `scale` both flip (`scale=-2:H` -> `scale=W:-2`), and rotation is
  still applied first since `transpose` swaps which source axis is which.
  Rotation, `-z/--zoom`, per-pane audio detection and `-D` work unchanged in
  either direction. Also settable as `vertical = true` under `[stack]` in
  config.toml.
- **`stack -z/--zoom FACTOR`**: zoom into the centre of the source before the
  panes are stacked, e.g. `coomplexer stack -D 3 -z 1.2 https://youtu.be/XXXX`.
  Implemented as a centred `crop` (ffmpeg centres the crop when x/y are
  omitted); dividing both axes by the same factor keeps the aspect ratio, so
  local panes scale straight back to the shared pane height and the row's
  geometry is unchanged -- only the framing tightens. Also settable as
  `zoom = 1.2` under `[stack]` in config.toml. Values below 1 are rejected up
  front rather than failing mid-playback inside ffmpeg.
- **`db export -g` / `--play` / `-D`**: an export can open as a wall straight
  away instead of writing a file you then have to feed to `grid` by hand.
  `coomplexer db export -t videos -p -g 3x1 -D all` used to fail with
  `unrecognized arguments: -g -D all`.
- **`db master`**: create or refresh a *stable* playlist for a set of filters,
  rewriting the same file (`master_videos_portrait.m3u`) each time rather than
  leaving another timestamped export behind, and reporting the drift
  (`642 entries (+12 new, -3 gone)`). Since `grid` shuffles by default,
  `db master -g -D all` is the one-liner for "rebuild the catalogue and
  shuffle everything across every screen".

### Changed
- **Each scraping site now lives in its own module** under
  `coomplexer/sites/`, with shared transport in `coomplexer/http.py` and
  search-term translation in `coomplexer/translate.py`. `scrape.py` drops from
  1323 to ~800 lines and no longer knows which sites exist: it reads a
  registry, and the CLI, the config validator and the passthrough rule read it
  too. Adding a site is now one file plus one name in `sites/__init__.py` —
  see `coomplexer/sites/README.md`. `scrape` keeps re-exporting the moved
  names, so nothing outside had to change.

### Fixed
- **An installed (non-editable) `coomplexer` could not start at all.**
  `pyproject.toml` listed its packages by hand as `packages = ["coomplexer"]`,
  so the `coomplexer.sites` subpackage introduced by the per-site split was
  left out of the wheel entirely. Every entry point died on import with
  `ImportError: cannot import name 'sites'` — which reads as a circular
  import but is simply a module that was never shipped. It went unnoticed
  because both CI and the documented dev setup use `pip install -e .`, and an
  editable install resolves imports against the source tree rather than the
  built artifact. Packages are now discovered (`[tool.setuptools.packages.find]`
  with `include = ["coomplexer*"]`) instead of enumerated, and CI builds the
  wheel, installs it into a clean environment and runs the CLI, so a missing
  subpackage fails the build rather than the user's first command.
- **`stack` no longer leaves a dead window that looks "parked at the end".**
  Root-caused live: with `cookies` set for `stack`, yt-dlp resolves the URL as
  the `TVHTML5` player client, and googlevideo then answers mpv's requests for
  *both* the video and audio streams with `403 Forbidden`. mpv is left with no
  media at all (`No media data to loop`, `time-pos` = INT64_MIN), which renders
  as a stopped player with the playhead at the far right — hence "it opens at
  the end and I have to seek to 0 and press play" (the manual seek re-requests
  the segment, which succeeds). It was never watch-later/resume state. `stack`
  now passes `--idle=no`, so a total stream failure exits non-zero and is
  reported instead of sitting there as a window, and `[stack] cookies` is no
  longer switched on by default in config.toml. The cause is a session
  mismatch rather than a header one — yt-dlp mints the URLs inside an
  authenticated session and mpv then fetches them unauthenticated, since
  `--cookies-from-browser` is not forwarded to mpv's own requests — so no
  user-agent or `player_client` override helps; the cookies simply must not be
  sent. Pass `--cookies` per-run for the rare video that needs a login.
- **`stack` pins more of the playback state against the user's `mpv.conf`**:
  `--keep-open=no` (a `keep-open=yes` config parks the window on the last frame
  at EOF), `--script-opts=autoload-disabled=yes` so
  `autoload.lua` cannot append the rest of the folder to the playlist, and a
  private `--input-ipc-server` so a shared endpoint in `mpv.conf` cannot let an
  attached IPC client drive the stack window. `grid` already did the last two.
- **`scrape -g` honours `[profiles.default]` again.** 1.9.0 passed
  `--no-profile` to the grid it launches, on the reasoning that a wall should
  match the command typed rather than a config file. That was the wrong call:
  the default profile is the wall's house style — speed, volume, layout — and
  it is meant to apply to every launch, so `scrape -g` came up at speed 1.0
  while every other way of opening a wall used the configured 0.5. The child
  now inherits it. `grid --no-profile` remains for opting out explicitly.

### Added
- **`--source youtube`: YouTube Shorts by hashtag.** Searches
  `youtube.com/hashtag/<term>/shorts`, taking the first batch from the page
  and paging through the same InnerTube endpoint the page itself calls (36
  per page). Its links are written to the playlist as **YouTube page URLs,
  left unresolved on purpose**: YouTube's direct media URLs are short-lived
  and bound to the client that requested them, so resolving at scrape time
  produces a playlist that is dead within the hour. mpv's own yt-dlp hook
  resolves each one when a tile reaches it — which also means `--ytdl=no`,
  normally passed for a fully resolved playlist, is withheld whenever the
  playlist contains such links. The term is not auto-translated for this
  source (hashtags are language-agnostic; use a piped term for both scripts),
  and `--source all` now covers four sources, so `-n` splits four ways.
- **Named wall groups, and `ctl list`.** `grid --name NAME` labels a wall;
  walls sharing a name are one group. `coomplexer ctl list` shows everything
  running, grouped by name, with the display each wall is on and the displays
  the group spans. `-S` now takes a group name as well as a session id or an
  unambiguous id prefix, so one command drives or closes several walls at
  once: `ctl pause -S office`, `ctl stop -S office`, or `--all` for every wall
  on the machine. `stop -S NAME` closes a whole group the same way. Selector
  resolution is ordered exact id, then name, then prefix, so a wall named
  after another wall's id cannot hijack it.
- **`ctl stop`**, so a wall can be closed from the same command that controls
  it rather than switching to `stop`.
- **`playlists` can open what it lists.** On a terminal the listing is now
  followed by a prompt that takes a playlist number plus any `grid` flags for
  that launch (`2 -g 2x2 -s 0.5`), so reopening a wall no longer means reading
  a filename off the screen and retyping it into another command. **Tab**
  completes at every position — numbers first, then flag names, then a flag's
  own values — with the flag list read from the `grid` parser itself, so it
  cannot fall out of date. `q`/Ctrl-C backs out, a bad answer re-asks, and
  `--no-interactive` (or piping either stream) keeps the old list-and-exit
  behaviour. The launch runs as a real `coomplexer grid` command, so
  config.toml defaults, profiles and flag validation all still apply.
  Completion needs the new `tui` extra (`pip install "coomplexer[tui]"`);
  without it the prompt falls back to plain input, and `doctor` reports which
  you have.
- **`grid --hide-taskbar`** (and `hide-taskbar` under `[grid]` in config):
  hides the Windows taskbar for the wall so tiles use the whole screen.
  Hiding the taskbar window is not enough on its own — Windows keeps the
  strip reserved as the work area and mpv clamps its window to it, which left
  tiles a few percent short in both dimensions — so the reserved strip is
  claimed too. It is claimed *without* broadcasting `WM_SETTINGCHANGE`:
  the taskbar answers that broadcast by re-registering its appbar and taking
  the space straight back. `coomplexer stop` hands the strip back and shows
  the taskbar again, and `stop --all` always restores it, which is the escape
  hatch if a wall is ever closed some other way.

### Fixed
- **Tiles no longer run under the taskbar.** They were measured against the
  full screen, so on a display with a 120px taskbar the bottom row lost that
  strip and the rows sat wrong. Tiles are now dealt across the monitor's
  *work area* unless the taskbar is hidden, in which case the whole screen is
  used.

### Changed
- **The default grid layout is now `3x1`** (was `2x2`).

## [1.9.0] - 2026-07-27

### Added
- **`ctl` — control a wall while it is running.** `coomplexer ctl pause`,
  `resume`, `toggle`, `next`, `prev`, `speed N`, `volume N`, `mute`, `unmute`,
  sent to every tile of a wall over mpv's IPC channel. Walls were
  fire-and-forget until now: the only way to change anything was to close
  them and launch again. `ctl` reports how many tiles accepted the command,
  so a partly dead wall is visible instead of silently ignored. Walls
  launched before 1.9 have no control channel and must be relaunched.
- **`stop` closes one wall, not every wall.** Each launch now records a
  session — its tiles, their pids and their IPC endpoints — so `stop` closes
  only the most recently launched wall and a second wall on another monitor
  keeps playing. `--list` shows what is running, `-S ID` targets one wall,
  and `--all` keeps the old sweep-everything behaviour (also the fallback
  when no session is recorded, e.g. for a wall from an earlier version).
  Tiles are asked to quit over IPC first and killed only if they ignore it.
- **`playlists` — find a saved playlist again.** Lists the generated `.m3u`
  files newest first with the date, kind, entry count and search term parsed
  back out of names like `260702_scrape_kpopfap_eunha_n99_1782978416.m3u`.
  `--filter TEXT` narrows it; `--paths` prints bare paths for scripts.
- **`grid --recent [TEXT]`** opens the most recently saved playlist without
  naming it, optionally the newest one whose filename contains TEXT.
- **`db search TEXT`, `db info`, `db prune`.** The index holds thousands of
  entries and export-then-grid was the only way to reach it: now it can be
  searched by path, inspected, and cleared of entries whose files are gone
  (`-n` previews). URLs are never pruned — checking one costs a round trip.
- **`db export --order`** (`path`, `random`, `newest`, `oldest`, `largest`,
  `smallest`), **`--search TEXT`** and **`--min-height N`**. The recorded
  `width`/`height` columns were written but never read, so size filtering and
  ordering come free of any re-probing.
- **A bare `coomplexer`** prints a short quickstart instead of an argparse
  usage error.
- **`grid --no-profile`** skips the automatic `[profiles.default]` bundle.
- **`--verbose` and `-q/--quiet`, on every command.** The suite handles a lot
  of failure quietly by design — a source falls back to the next one, a
  request is retried, an unprobeable file is skipped, yt-dlp gives up on a
  URL — and until now every one of those causes was discarded, leaving no way
  to find out why a scrape came back with less than expected. `--verbose`
  reports each one with its cause and a traceback; `-q` keeps only warnings,
  errors and final results, silencing progress output (failures still print).
  `--verbose` is long-only on purpose: `-v` is `grid`'s `--volume`, and a
  short flag that means different things per subcommand is worse than one
  spelled out.
- Ctrl-C now prints `Interrupted.` instead of a multi-thread traceback.

### Fixed
- **`scrape -g` inherits this run's settings.** The grid it launches is a
  fresh process, so it lost the scrape's `--config`, `--profile`, `--cookies`
  and `--db` entirely, and reshuffled a playlist that `-a/--append` had
  deliberately ordered. All of those are now handed to it. `[profiles.default]`
  still applies, as it does to every grid launch.
- **`db export --limit N` returns N entries.** The limit was applied in SQL,
  before entries whose files had vanished were dropped, so it could hand back
  far fewer than asked for.
- **`-q/--quiet` now silences ffmpeg too.** PyAV logs from libav straight to
  stderr, underneath python's logging, so a corrupt file printed `moov atom
  not found` even under `-q` while the reason it was skipped stayed invisible
  without `--verbose`. The native log level now follows the verbosity flags.

### Changed
- Logging is configured when a command runs, not when the package is
  imported. `logging.basicConfig` at import time made verbosity impossible to
  set afterwards (it is a no-op once the root logger has a handler) and
  leaked this program's log format into any process that imported the package.

## [1.8.1] - 2026-07-27

### Fixed
- **`stack` no longer fails on videos without an audio track.** The
  filtergraph always wired `[aid1][aid2][aid3]` into `amix`, so a silent pane
  left a pad unconnected and mpv refused the file outright (`Pad aid3 is not
  connected to anything`, exit 2) — including the single-input README example.
  Panes are now probed for audio and only the ones that have it are mixed; if
  nothing has audio the stack plays video only.
- **`stack` reports a failing mpv** instead of discarding its exit status and
  returning 0, which made a hard load failure look like a closed window.
- **Playlists written on one OS are no longer mangled when read on the other.**
  `read_m3u` treats drive-letter, UNC and rooted paths as absolute regardless
  of the host platform: a Windows entry read on Linux used to become
  `/tmp/list/C:bs\c.mp4`, and since Python 3.13 (`ntpath.isabs('/a')` is
  `False`) a POSIX entry read on Windows became `C:\a`.
- **A scrape that collects nothing no longer leaves an empty playlist behind.**
  The `.m3u` is opened up front so entries can stream into it; a run that found
  nothing — or was interrupted with Ctrl-C — left a 0-byte file whose name
  still advertised the requested entry count.
- **Non-ASCII subprocess output no longer kills a download batch.** yt-dlp,
  ffprobe, powershell and pkill output is decoded as UTF-8 with replacement
  instead of `text=True` (console codepage, strict errors), where a yt-dlp
  error line carrying a Korean title raised `UnicodeDecodeError` inside a
  worker and, through `future.result()`, took every other download with it.
- **`grid -p/-L` no longer probes remote URLs.** Orientation filtering opened
  every URL over the network (up to 30s each) and cached a useless `mtime=0`
  row that re-probed on every later run. URLs now pass through unfiltered, as
  they already did for `scrape -a`.
- **One unreadable file no longer destroys an index run.** A raising probe
  propagated out of `future.result()` and skipped the commit, discarding every
  result collected so far; probes are now isolated and results are committed
  even if the run is interrupted.
- **Out-of-range numeric options are rejected** instead of crashing or
  silently misbehaving: `-j 0` reached `ThreadPoolExecutor` and raised
  `max_workers must be greater than 0`, and `-n -5`, `--tiles 0`, `-v 9999`
  and `-s -3` were all accepted.
- **`scrape --solver` requests now time out** (30s) and the HTTP session is
  closed; a hung reddit connection stalled the entire scrape indefinitely.
- **`read_m3u` survives a non-UTF-8 playlist** (cp1252/euc-kr) instead of
  raising `UnicodeDecodeError`.
- **`scan_folder` warns instead of tracebacking** on an unreadable folder in
  non-recursive mode, matching what recursive mode already did.
- **`stop` reports a missing `powershell`/`pkill`** instead of tracebacking.
- **Grid tiles no longer write mpv's status line into the shared terminal**,
  and the temp-dir pruner closes its directory handle before deleting (an open
  handle can block the delete on Windows).

### Documentation
- Corrected the `--download-archive` example: with the search term last, the
  term was consumed as the archive filename (two adjacent optional-value flags),
  so the scrape silently ran with no term at all.

## [1.8.0] - 2026-07-15

### Added
- **Piped search terms: `"iroha|이로하"`.** A term can carry explicit
  per-script alternatives separated by `|`: each source picks the one in its
  own script (reddit the non-hangul one, kkzz/kgirls the hangul one; order
  doesn't matter) and no translation request is made — the fix for names the
  keyless translator mangles. With no alternative in a source's script, the
  first one is used (and translated for the Korean boards as before).
- **`scrape -a/--append PATH`** (repeatable): merge existing `.m3u`
  playlists, folders, or media files with the fresh scrape results into a
  second, `combined`-named playlist (appended entries first). The scrape-only
  `.m3u` is still written, and `--play`/`-g` open the combined one. Local
  appended entries can be filtered like a grid scan: `-t/--type`,
  `-p/--portrait`, `-L/--landscape`, `-r/--recursive`; URLs inside appended
  playlists pass through unfiltered. (To combine saved playlists *without*
  scraping, `grid a.m3u b.m3u -o` already does that.)
- **`grid -a/--append PATH`** (repeatable): identical to the positional
  inputs, so several playlists/folders can be combined into one wall with
  the same flag style as `scrape -a`; positionals are now optional as long
  as at least one input is given either way.

### Changed
- **BREAKING — scrape short flags reshuffled to match `grid`/`db`:** `-p` is
  now `--portrait` and `-t` is now `--type` (both `-a`-only filters); playing
  the playlist is `--play` (long-only), the term flag is `--term` (long-only).
  Old usages fail loudly with a hint (`scrape -p TERM` and `scrape -t TERM`
  are rejected, pointing at `--play`/`--term`), never silently misbehave.

### Fixed
- `.m3u` playlists saved with a UTF-8 BOM (Notepad, PowerShell `Set-Content`)
  no longer lose their first entry: the BOM used to glue itself onto the
  first line and disqualify it as a URL.

## [1.7.0] - 2026-07-14

### Added
- **`-D/--display` for `stack` and `scrape`** (grid already had it).
  `stack -D 3` fills monitor 3 with the stack window — borderless and pinned
  like a grid tile. For `scrape`, `-D` is forwarded to the grid launched by
  `-g` (index, comma list, or `all`) and places the mpv window opened by
  `-p` on a single monitor; using it without `-p`/`-g` is rejected. Both
  accept a `display` key in their config.toml tables.

### Fixed
- `stack` now forces a deterministic load state with `--start=0 --pause=no`:
  the video always begins playback from the start, whatever mpv config
  profiles, scripts, or a transiently failing stream (instant EOF plus a
  user `keep-open` renders as "paused at the very end") would otherwise set.

## [1.6.0] - 2026-07-12

### Added
- **`doctor` command**: one report covering everything the suite depends on —
  external tools on PATH (mpv, yt-dlp, deno, ffprobe) with versions, optional
  python packages (screeninfo, curl_cffi, Pillow, PyAV), a live ping of the
  FlareSolverr endpoint when one is configured, and where the config, media
  index and playlists live. Exits nonzero when a required tool is missing, so
  it can gate scripts.
- **Multi-monitor grids.** `grid -D` now takes a comma list (`-D 1,2`) or
  `all` to span every monitor, and `-g` optionally takes one layout per
  monitor (`-g 3x1,2x2 -D 1,2`); a single layout repeats on each monitor and
  files are dealt round-robin across the whole wall.
- **Scrape history + `--new-only`.** Every playlist URL a scrape run writes
  is recorded in a `scraped` table in the media index (`--no-history` opts
  out, `--db FILE` selects a secondary database); `--new-only` then skips
  everything earlier runs already collected, so repeat scrapes of the same
  term only surface fresh posts. `db stats` reports the history size.
- **Download archive and naming templates.** `scrape -d --download-archive
  [FILE]` hands yt-dlp a download archive (default: `archive.txt` inside the
  download dir) so finished videos are skipped on repeat runs, and
  `--output-template` overrides the yt-dlp output filename template.

### Fixed
- `stack` and `grid` now pass `--no-resume-playback` so mpv ignores saved
  watch-later state — re-running a previously played URL/file no longer
  starts paused at its last saved position (typically the very end).

## [1.5.0] - 2026-07-08

### Added
- **Scrape several sources in one run: `--source reddit,kkzz,kgirls` or
  `--source all`.** `-n` is split evenly between the sources (a source that
  comes up short passes its leftover share to the next) and everything lands
  in one combined playlist. Single-source behavior is unchanged.
- **Per-source search-term translation.** The Korean boards (kkzz, kgirls)
  tag their posts in hangul, so a non-hangul search term is now auto-translated
  to Korean for them — `scrape --source all shuhua` searches reddit for
  `shuhua` and kkzz/kgirls for `슈화` — via Google Translate's keyless web
  endpoint (source language pinned to English; auto-detect misreads short
  romanized names). One request per run, cached across sources; a term that
  already contains hangul passes through untouched, and a failed translation
  falls back to the original term with a warning. `--no-translate` disables it.

## [1.4.0] - 2026-07-08

### Added
- **kgirls.net source (`scrape --source kgirls`)**: tag search on kgirls.net,
  which hosts its own clips (`/files/attach/.../XX.mp4`). Post pages and media
  files serve directly; only the Cloudflare-guarded search list is routed
  through FlareSolverr. An out-of-range page returns empty, which ends
  pagination. Media URLs are already direct, so they pass through resolution
  untouched.
- **FlareSolverr support (`--flaresolverr URL`, `[scrape] flaresolverr`)**: a
  FlareSolverr endpoint (a headless browser that clears Cloudflare's JS
  challenge) used for sources whose pages sit behind Cloudflare. The
  `cf_clearance` cookie it mints is bound to FlareSolverr's own IP and
  fingerprint, so the fetch itself routes through FlareSolverr rather than
  reusing cookies locally — it typically runs on a seedbox/VPS. Only the
  guarded list pages pay the round trip; post pages and media fetch directly,
  falling back to FlareSolverr only if a direct fetch hits the challenge.
  Without an endpoint, `--source kgirls` fails fast with a clear message.

## [1.3.0] - 2026-07-08

### Added
- **Multi-site scraping: `scrape --source reddit|kkzz`.** Sources live in an
  extensible registry (`scrape.SOURCES`) of fallback chains; the CLI choices
  and `[scrape]` config key follow it automatically. New sites plug in as one
  `fetch_page_*` function plus a registry entry.
- **kkzz.kr source**: tag search on the k-pop gif board (`?stag=TERM`,
  16 posts/page, server-rendered — no API, no bot-wall, no cookies). Post
  pages embed imgur clips; they are extracted, deduplicated (desktop+mobile
  markup repeats each clip) and rewritten to direct `i.imgur.com` files.
  Pagination stops via the pagination bar, since the board clamps
  out-of-range pages to the last page instead of returning empty.
- **Headless reddit bot-wall bypass (`--solver`, default `auto`).** reddit now
  403s its public JSON behind a JS challenge that mints an httpOnly `token_v2`
  cookie; `scrape` fetches the challenge page and executes reddit's own
  challenge script with Deno under a minimal DOM shim (`solver.py`), so the
  bypass survives reddit changing the math. `--solver python` replicates the
  current computation without Deno; `--solver off` disables the bypass.
  The `.json` endpoints also require same-origin XHR headers, which
  `fetch_page_reddit` now always sends (via `www.reddit.com`).
- **`--cookies firefox|FILE` on scrape, grid and stack**: lend a browser's
  cookie jar (Firefox sqlite read directly, or any `cookies.txt`) to reddit
  fetches / mpv's ytdl hook instead of the solver. Scoped to reddit for
  scrape — never sent to redgifs or other hosts.
- `-t/--term` flag on scrape as an alternative to the positional search term;
  `-g` accepts an inline grid layout (`scrape -g 3x1 term`); positionals
  split around options are folded back together (`scrape ive -n 9 wonyoung`).

### Changed
- URL resolution passes already-direct media files (`.mp4`/`.webm`/…) through
  untouched — kkzz playlists resolve with zero yt-dlp round trips.
- Pagination end detection moved into each source fetcher (a short page or a
  missing cursor ends the scrape) instead of assuming reddit's page size.
- stack's URL mode hands the page URL to mpv's ytdl hook instead of resolving
  with `yt-dlp -g`: the hook forwards the HTTP headers yt-dlp negotiates,
  which googlevideo now demands (bare `-g` URLs come back 403).
- Remote URLs played through grid and stack cap at 4K on the smaller
  dimension (`format-sort=res:2160`) so portrait clips keep full resolution;
  an explicit `-f/--format` gets exactly what it asks for.
- Grid tiles open their windows immediately (`--force-window=immediate`), so
  pinning works while slow URLs resolve and dead tiles still show a window.

## [1.2.0] - 2026-07-07

### Added
- `db` command for the master media index: `db stats` (entry/type/orientation
  summary), `db index PATH...` (scan libraries in without playback), and
  `db export` (fresh .m3u straight from the index using the same `-t`, `-p`/`-L`
  and `--limit` filters as grid, skipping and counting vanished files).
- Grid scans of local media feed the index automatically; `--no-index` opts
  out and `--db FILE` selects a secondary database (grid and db). The schema
  gained width/height columns and migrates older databases in place.
- Top-level `--help` now ends with a complete flags reference — global flags
  first, then every subcommand's positionals and options — generated from the
  live argparse parsers so it can never drift from the real options.
- Color-coded help output throughout (section headings, flag invocations,
  examples). Tty-aware: colors drop when piped, `NO_COLOR` disables,
  `FORCE_COLOR` forces; native Python 3.14 argparse coloring is disabled so
  only one scheme applies.
- `python -m coomplexer` entry point.
- Self-describing playlist filenames across the suite:
  `{yymmdd}_{command}_{tags}_n{count}_{epoch}.m3u`, where the tags encode the
  options that shaped the selection. Bare `grid -o` auto-names into the
  playlists dir; combined with `--dry-run` it builds a library playlist
  without launching anything.

### Changed
- Project renamed **multiplex → coomplexer** (module, console command, window
  titles, temp/user dirs, docs).
- The single-module script became the `coomplexer/` package (`cli`, `grid`,
  `db`, `scrape`, `stack`, `config`, `media`, `paths`, `term`, `utils`);
  console entry point is `coomplexer.cli:main` and the version is
  single-sourced in `coomplexer.__version__`.
- scrape uses old.reddit's public JSON as the primary source (the original
  kpf.sh methodology) with the Arctic Shift archive (photon-reddit.com) as
  fallback when reddit blocks the request or returns nothing; the output
  reports which source was used.
- scrape's default playlist output moved from the Desktop to `./playlists`
  inside a repo checkout (per-user data dir when pip-installed).

### Fixed
- Grid staggers tile launches by 1s for URL playlists: simultaneous bursts
  tripped redgifs into answering with bogus 410s.
- `stop` matches mpv processes by command line instead of window title,
  catching tiles whose window never materialized.
- stdout/stderr forced to UTF-8 (`errors=replace`) on Windows: piped output
  defaulted to cp1252 and crashed on Korean filenames.
- State files (`media_cache.db`, `config.toml`, playlists) resolve to the
  repo root in checkout mode even when they don't exist yet.
- HTTP fetching fails fast on non-retryable 4xx instead of burning retries
  before reaching the fallback source (422 stays retryable: the archive
  throws it transiently).

## [1.1.0] - 2026-07-02

Released as **multiplex**.

### Added
- Packaging: `pyproject.toml` with a pip/pipx-installable console command and
  optional extras (`[probe]`, `[net]`, `[all]`); ruff + pytest configuration.
- Unit test suite covering input gathering, layout math, scrape filtering and
  the config precedence chain (no mpv or network needed); GitHub Actions CI
  (ruff + pytest on Ubuntu/Windows, Python 3.11–3.14); MIT license.
- `stop` command: close every running grid tile in one go.
- scrape without a search term takes the subreddit's newest submissions.
- `config --edit` opens the config in the default editor.

### Changed
- `config.toml`, `media_cache.db` and logs resolve to per-user directories
  when pip-installed; script-adjacent files still win for checkouts.
- stack resolves video+audio streams with one yt-dlp call instead of two.

### Fixed
- ANSI colors: VT mode enabled on Windows consoles; stripped when piped or
  `NO_COLOR` is set.
- Grid session playlists live under a common temp root and are pruned after
  a week instead of accumulating forever.

## [1.0.0] - 2026-07-02

Released as **multiplex**.

### Added
- Initial unified release: merges `gridshow.py` (grid), `kpf.py` (scrape) and
  `ts.py` (stack) into a single-file CLI suite with shared plumbing.
- Optional `config.toml` layer: per-command defaults and named `--profile`
  bundles, with the precedence chain built-ins < `[command]` table <
  `[profiles.default]` for grid < `--profile` < explicit flags.
- Full documentation: `README.md` overview and `USAGE.md` complete reference.
