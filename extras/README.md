# extras/coomplexer.lua — drive a coomplexer window from the window you are looking at

An optional mpv script. It gives the windows coomplexer opens three things they
cannot do on their own:

- **Rearrange a wall.** Focus a tile, press <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>&larr;</kbd>,
  and that tile trades places with the one beside it. Only windows move —
  playback is never interrupted.
- **Re-zoom a stack.** <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>=</kbd> /
  <kbd>-</kbd> change the source zoom `stack -z` sets at launch, for when you
  only realise you wanted it once the video is playing. The source is never
  reopened, so a URL keeps playing instead of being re-resolved by yt-dlp.
- **Reset the view.** <kbd>Ctrl</kbd>+<kbd>0</kbd> puts `video-zoom` and
  `video-pan-x/y` back to 0 — undoing a pinch-zoom and a pan — and in a stack
  also puts the source zoom back to its `-z` value.

Nothing else in coomplexer depends on this; the `ctl` commands work without it.

## Install

Copy both files into your mpv config directory:

| File | Goes in |
|------|---------|
| `coomplexer.lua` | `scripts/` |
| `coomplexer.conf` | `script-opts/` |

```powershell
# Windows, portable mpv (scoop)
$mpv = "$env:USERPROFILE\scoop\persist\mpv-git\portable_config"
Copy-Item extras\coomplexer.lua  "$mpv\scripts\"
Copy-Item extras\coomplexer.conf "$mpv\script-opts\"
```

```bash
# Windows (standard), Linux, macOS
cp extras/coomplexer.lua  "$APPDATA/mpv/scripts/"        # or ~/.config/mpv/scripts/
cp extras/coomplexer.conf "$APPDATA/mpv/script-opts/"    # or ~/.config/mpv/script-opts/
```

mpv loads every script in `scripts/` automatically, so there is nothing to enable.

## Keys

Active only inside a coomplexer window. All are script bindings, so they never
override anything in your `input.conf`.

In a **wall tile** (`coomplexer grid`):

| Key | Does |
|-----|------|
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>&larr;</kbd> / <kbd>&rarr;</kbd> | swap this tile with its neighbour |
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>&uarr;</kbd> / <kbd>&darr;</kbd> | swap across rows |
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>Home</kbd> | move this tile to the first slot |
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>PgDn</kbd> / <kbd>PgUp</kbd> | rotate the whole wall |

In a **stack** (`coomplexer stack`):

| Key | Does |
|-----|------|
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>=</kbd> | zoom the source in one `zoom_step` |
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>-</kbd> | zoom the source out one step, down to 1 (off) |

In **either**:

| Key | Does |
|-----|------|
| <kbd>Ctrl</kbd>+<kbd>0</kbd> | reset the view: `video-zoom` and `video-pan-x/y` to 0, and a stack's source zoom back to its `-z` value |

The zoom chord is also bound as <kbd>Ctrl</kbd>+<kbd>+</kbd> / <kbd>Ctrl</kbd>+<kbd>_</kbd>
and plain <kbd>Ctrl</kbd>+<kbd>=</kbd> / <kbd>Ctrl</kbd>+<kbd>-</kbd>. mpv reports
the shifted *character* rather than Shift plus the key, so which of those a
keyboard actually produces depends on the layout; binding every spelling means
the chord works either way, and a name the keyboard never produces simply never
fires.

Prefer your own keys? The script exposes messages instead:

```
# input.conf
Alt+LEFT script-message-to coomplexer swap left
Alt+HOME script-message-to coomplexer promote
Alt+=    script-message-to coomplexer zoom +0.25   # step from where it is
Alt+3    script-message-to coomplexer zoom 3       # straight to 3x
Alt+0    script-message-to coomplexer reset-view
```

## How it finds its window

coomplexer titles each window it opens — `coomplexer grid 2 [68a1f3c0]` for a
wall tile, `coomplexer stack [68a1f3c0]` for a stack. The script reads its own
role and session id back out of `title` at load. There is no configuration.

Rearranging shells out to `coomplexer ctl ... -S <session>`, because coomplexer
owns the tile rects and the Win32 calls that move borderless windows accurately.
The zoom and reset keys do not: they are ordinary mpv property changes, so they
happen in-process and respond instantly.

Outside a coomplexer window the title does not match, the script binds nothing
and returns immediately, so it is safe to leave installed in your everyday mpv
config.

## How the stack zoom works

`stack -z 1.5` puts a centred crop at the head of the filtergraph
(`crop=iw/1.5:ih/1.5`). Both of the properties that can hold that graph accept a
new value while mpv is playing, and only the filter chain is rebuilt — the
demuxer is never touched, so a yt-dlp-resolved stream is not re-fetched:

| Stack input | Graph lives in | Where the crop goes |
|-------------|----------------|---------------------|
| a URL | the `vf` property (`transpose=1,lavfi=[…]`) | once, at the head, before the split |
| local files | the `lavfi-complex` property | once per pane, ahead of the `scale` that normalizes it |

`vf` is read and written as a *native* value rather than a string. Its string
form length-prefixes the graph (`lavfi=graph=%49%crop=…`), and editing the graph
without fixing that byte count hands mpv a truncated filter.

The zoom is a crop divisor, so 1 means no zoom and the script removes the filter
entirely at that point rather than leaving a no-op `crop=iw/1:ih/1` in the graph.

## Options

`script-opts/coomplexer.conf`:

| Option | Default | Meaning |
|--------|---------|---------|
| `enabled` | `yes` | set to `no` to keep the file but turn the bindings off |
| `command` | `coomplexer` | absolute path if coomplexer is not on mpv's `PATH` (only the rearranging keys use it) |
| `osd` | `yes` | brief confirmation on the window after a change |
| `osd_duration` | `1200` | how long that message stays, in ms |
| `zoom_step` | `0.1` | how much one zoom keypress changes a stack's source zoom |
| `zoom_max` | `8.0` | upper limit for that zoom; the lower limit is always 1 |

## Requirements

- Rearranging a wall is **Windows-only**, as tile placement elsewhere belongs to
  the window manager. The zoom and reset keys work anywhere mpv does.
- `coomplexer` on mpv's `PATH`, or an absolute `command` in the config — for the
  rearranging keys only.
- A wall launched by a version of coomplexer that records tile geometry. Older
  walls report `Nothing moved`; relaunch them.
- A stack launched by a version of coomplexer that titles its window
  (1.12 and later). Older stacks are not recognised and get no bindings.
