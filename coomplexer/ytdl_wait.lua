-- Loaded by 'coomplexer stack' for URL input. YouTube can issue media URLs
-- that answer 403 until a few seconds after they were minted; yt-dlp reports
-- that moment as available_at and sleeps until then when it downloads, but
-- mpv's ytdl hook opens the URL at once and fails. Hold the load instead.

local utils = require 'mp.utils'

-- a bogus timestamp must not be able to hang the window
local MAX_WAIT = 60

local function available_at()
    local result = mp.get_property_native('user-data/mpv/ytdl/json-subprocess-result')
    local info = type(result) == 'table' and result.stdout
        and utils.parse_json(result.stdout)
    if type(info) ~= 'table' then
        return 0
    end
    local latest = tonumber(info.available_at) or 0
    for _, format in ipairs(info.requested_formats or {}) do
        latest = math.max(latest, tonumber(format.available_at) or 0)
    end
    return latest
end

-- mpv's own ytdl hook resolves the page at priority 10; higher runs later
mp.add_hook('on_load', 20, function(hook)
    local wait = math.min(available_at() - os.time(), MAX_WAIT)
    if wait <= 0 then
        return
    end
    mp.msg.info(('media URLs become valid in %d s, waiting'):format(wait))
    hook:defer()
    mp.add_timeout(wait, function() hook:cont() end)
end)
