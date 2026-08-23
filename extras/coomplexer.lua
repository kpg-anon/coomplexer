-- coomplexer.lua -- drive a coomplexer window from the window you are looking at.
--
-- coomplexer (https://github.com/kpg-anon/coomplexer) titles each window it
-- opens: "coomplexer grid 2 [68a1f3c0]" for a wall tile, "coomplexer stack
-- [68a1f3c0]" for a stack. This script reads its own role and session id back
-- out of that title, so a window knows what it is without any extra plumbing.
--
-- In a wall tile: Ctrl+Shift+<arrow> trades places with the tile beside it.
-- Only windows are moved -- playback, audio and position are untouched.
--
-- In a stack: Ctrl+Shift+= / Ctrl+Shift+- change the source zoom that -z sets
-- at launch, by rewriting the running filtergraph. The source is never
-- reopened, so a remote URL keeps playing from where it was instead of being
-- re-resolved.
--
-- In either: Ctrl+0 puts the view back where it started -- video-zoom and
-- video-pan-x/y to 0, and in a stack the source zoom back to its -z value.
--
-- Outside a coomplexer window the title does not match and the script disables
-- itself, so it costs nothing in ordinary mpv use.

local msg = require 'mp.msg'
local options = require 'mp.options'

local o = {
    enabled = true,
    -- the coomplexer executable; an absolute path also works
    command = 'coomplexer',
    -- show a short confirmation on the window after a change
    osd = true,
    osd_duration = 1200,
    -- how much one zoom keypress changes the stack's source zoom
    zoom_step = 0.1,
    -- the source zoom is a crop divisor, so it never goes below 1 (no zoom)
    zoom_max = 8.0,
}
options.read_options(o, 'coomplexer')

local kind, tile_index, session_id

-- "coomplexer grid 2 [68a1f3c0]" -> grid, 2; "coomplexer stack [68a1f3c0]" -> stack
local function identify()
    local title = mp.get_property('title')
    if not title then return false end
    local index, id = title:match('^coomplexer grid (%d+) %[(%x+)%]$')
    if index then
        kind, tile_index, session_id = 'grid', tonumber(index), id
        return true
    end
    id = title:match('^coomplexer stack %[(%x+)%]$')
    if id then
        kind, session_id = 'stack', id
        return true
    end
    return false
end

local function notify(text)
    if o.osd then
        mp.osd_message(text, o.osd_duration / 1000)
    end
end

-- Rearranging is coomplexer's job: it owns the tile rects and the Win32 calls
-- that move borderless windows accurately. Run it detached from playback so a
-- slow start-up cannot stall the video.
local function run(args, describe)
    local argv = {o.command}
    for _, a in ipairs(args) do argv[#argv + 1] = a end
    argv[#argv + 1] = '-S'
    argv[#argv + 1] = session_id

    msg.verbose('running: ' .. table.concat(argv, ' '))
    mp.command_native_async({
        name = 'subprocess',
        args = argv,
        playback_only = false,
        capture_stdout = true,
        capture_stderr = true,
    }, function(ok, result, error)
        if not ok or not result then
            msg.error('could not run ' .. o.command .. ': ' .. tostring(error))
            notify('coomplexer: not found on PATH')
            return
        end
        if result.status ~= 0 then
            local why = (result.stderr or ''):match('([^\r\n]+)%s*$')
                     or (result.stdout or ''):match('([^\r\n]+)%s*$')
                     or ('exit ' .. tostring(result.status))
            msg.warn(describe .. ' failed: ' .. why)
            notify(why)
            return
        end
        local out = (result.stdout or ''):match('([^\r\n]+)%s*$')
        if out and out:find('Nothing moved') then
            notify('no tile that way')
        else
            notify(describe)
        end
    end)
end

local function swap(direction)
    run({'ctl', 'swap', tostring(tile_index), direction},
        'swap ' .. direction)
end

local function promote()
    run({'ctl', 'promote', tostring(tile_index)}, 'moved to the first slot')
end

local function rotate(step)
    run({'ctl', 'rotate', tostring(step)},
        step > 0 and 'wall rotated' or 'wall rotated back')
end

-- --------------------------------------------------------------- stack zoom
--
-- coomplexer's -z puts a centred crop at the head of the stack's filtergraph:
-- 'crop=iw/1.5:ih/1.5'. Both filter properties can be rewritten while mpv is
-- playing and only the filter chain is rebuilt -- the demuxer is untouched, so
-- a yt-dlp-resolved stream is not re-fetched. Which property holds the graph
-- depends on how the stack was built:
--
--   URL input   --vf=transpose=1,lavfi=[crop,split=3...]   -> the 'vf' property
--   local files --lavfi-complex=[vid1]transpose,crop,scale -> 'lavfi-complex'
--
-- 'vf' is read and written as a native value on purpose. Its string form
-- length-prefixes the graph ('lavfi=graph=%49%crop=...'), and editing the graph
-- without fixing that byte count hands mpv a truncated filter.

local CROP_PATTERN = 'crop=iw/[%d%.]+:ih/[%d%.]+'
local launch_zoom = 1

-- 1.5 -> "1.5", 2.0 -> "2": ffmpeg reads either, but a bare 2 keeps the graph
-- readable in a log, and a float tail like 1.2000000000000002 never appears
local function num(z)
    local s = ('%.2f'):format(z)
    s = s:gsub('0+$', '')
    s = s:gsub('%.$', '')
    return s
end

-- The graph mpv is running, plus what to hand back to set it again.
local function read_graph()
    local complex = mp.get_property('lavfi-complex', '')
    if complex ~= '' then
        return complex, 'lavfi-complex', nil
    end
    local chain = mp.get_property_native('vf')
    if type(chain) == 'table' then
        for _, entry in ipairs(chain) do
            if entry.name == 'lavfi' and entry.params and entry.params.graph then
                return entry.params.graph, 'vf', chain
            end
        end
    end
    return nil
end

local function write_graph(graph, property, chain)
    if property == 'lavfi-complex' then
        return mp.set_property('lavfi-complex', graph)
    end
    for _, entry in ipairs(chain) do
        if entry.name == 'lavfi' and entry.params and entry.params.graph then
            entry.params.graph = graph
        end
    end
    return mp.set_property_native('vf', chain)
end

local function zoom_of(graph)
    local factor = graph:match('crop=iw/([%d%.]+):ih/')
    return tonumber(factor) or 1
end

-- Put `zoom` into `graph`, adding or removing the crop as needed. Where a new
-- crop goes differs by property: the 'vf' graph is cropped once at the head,
-- before the split; a lavfi-complex graph crops each pane separately, ahead of
-- the scale that normalizes it to the shared pane size.
local function with_zoom(graph, zoom, property)
    local crop = ('crop=iw/%s:ih/%s'):format(num(zoom), num(zoom))
    if graph:find('crop=iw/') then
        if zoom <= 1 then
            return (graph:gsub(CROP_PATTERN .. ',', ''))
        end
        return (graph:gsub(CROP_PATTERN, crop))
    end
    if zoom <= 1 then
        return graph
    end
    if property == 'lavfi-complex' then
        return (graph:gsub('scale=', crop .. ',scale='))
    end
    return crop .. ',' .. graph
end

local function set_zoom(zoom)
    local graph, property, chain = read_graph()
    if not graph then
        notify('no stack filtergraph to zoom')
        msg.warn('neither lavfi-complex nor a vf lavfi filter is set')
        return
    end
    zoom = math.max(1, math.min(o.zoom_max, zoom))
    local current = zoom_of(graph)
    -- 0.001: these are decimal steps off a float accumulator, so an exact
    -- comparison would let a no-op rebuild the whole chain
    if math.abs(zoom - current) < 0.001 then
        notify(('zoom %sx'):format(num(current)))
        return
    end
    local updated = with_zoom(graph, zoom, property)
    local ok, err = write_graph(updated, property, chain)
    if ok == false then
        msg.error('could not set ' .. property .. ': ' .. tostring(err))
        notify('zoom failed: ' .. tostring(err))
        return
    end
    msg.verbose(('zoom %s -> %s (%s)'):format(num(current), num(zoom), property))
    notify(zoom <= 1 and 'zoom off' or ('zoom %sx'):format(num(zoom)))
end

local function nudge_zoom(step)
    local graph = read_graph()
    set_zoom((graph and zoom_of(graph) or 1) + step)
end

-- Ctrl+0. video-zoom and video-pan-x/y are mpv's own view transform -- what a
-- trackpad pinch and a drag-to-pan binding move -- so putting them back to 0 is
-- the whole reset for a wall tile. panscan is deliberately left alone: grid
-- launches its tiles with --panscan=1.0 to crop-to-fill, and zeroing it would
-- letterbox the tile rather than restore it.
local function reset_view()
    mp.set_property_number('video-zoom', 0)
    mp.set_property_number('video-pan-x', 0)
    mp.set_property_number('video-pan-y', 0)
    if kind == 'stack' then
        local graph = read_graph()
        if graph and math.abs(zoom_of(graph) - launch_zoom) >= 0.001 then
            set_zoom(launch_zoom)
            return
        end
    end
    notify('view reset')
end

-- ------------------------------------------------------------------- wiring

if not o.enabled then
    msg.verbose('disabled by script-opts')
    return
end

if not identify() then
    -- not a coomplexer window: stay completely out of the way
    msg.verbose('window title is not a coomplexer window; not binding anything')
    return
end

-- Script bindings, so they never override anything in input.conf.
if kind == 'grid' then
    msg.info(('tile %d of session %s'):format(tile_index, session_id))

    for key, direction in pairs({
        ['Ctrl+Shift+LEFT']  = 'left',
        ['Ctrl+Shift+RIGHT'] = 'right',
        ['Ctrl+Shift+UP']    = 'up',
        ['Ctrl+Shift+DOWN']  = 'down',
    }) do
        mp.add_key_binding(key, 'swap-' .. direction, function() swap(direction) end)
    end

    mp.add_key_binding('Ctrl+Shift+HOME', 'promote', promote)
    mp.add_key_binding('Ctrl+Shift+PGDWN', 'rotate-forward', function() rotate(1) end)
    mp.add_key_binding('Ctrl+Shift+PGUP', 'rotate-back', function() rotate(-1) end)

    -- Also reachable as `script-message-to coomplexer swap left` from
    -- input.conf or over IPC, for anyone who wants different keys.
    mp.register_script_message('swap', swap)
    mp.register_script_message('promote', promote)
    mp.register_script_message('rotate', function(step)
        rotate(tonumber(step) or 1)
    end)
else
    local graph = read_graph()
    launch_zoom = graph and zoom_of(graph) or 1
    msg.info(('stack of session %s, launched at zoom %sx')
             :format(session_id, num(launch_zoom)))

    -- mpv delivers the shifted character rather than Shift+<key> for printable
    -- keys, so Ctrl+Shift+= arrives as Ctrl++ and Ctrl+Shift+- as Ctrl+_ on a
    -- US layout. Every spelling is bound so the chord works whichever one the
    -- keyboard produces; unreachable names simply never fire.
    for i, key in ipairs({'Ctrl+Shift+=', 'Ctrl++', 'Ctrl+='}) do
        mp.add_key_binding(key, 'zoom-in-' .. i,
                           function() nudge_zoom(o.zoom_step) end, {repeatable = true})
    end
    for i, key in ipairs({'Ctrl+Shift+-', 'Ctrl+_', 'Ctrl+-'}) do
        mp.add_key_binding(key, 'zoom-out-' .. i,
                           function() nudge_zoom(-o.zoom_step) end, {repeatable = true})
    end

    -- `script-message-to coomplexer zoom 1.5` sets it outright;
    -- `... zoom +0.25` / `-0.25` steps from wherever it is now.
    mp.register_script_message('zoom', function(value)
        local relative = tostring(value):match('^[+-]')
        local n = tonumber(value)
        if not n then
            msg.warn('zoom needs a number, got ' .. tostring(value))
            return
        end
        if relative then nudge_zoom(n) else set_zoom(n) end
    end)
end

mp.add_key_binding('Ctrl+0', 'reset-view', reset_view)
mp.register_script_message('reset-view', reset_view)
