-- Sweep for incomplete and stuck applications. Every claim is atomic, so replicas never double-claim.
-- Returns a list of entries {kind, id, first_seen, missing_csv}; kind is soft, timeout or ready.
--   soft     older than the soft timeout, warned once (no claim)
--   timeout  older than the hard timeout, claimed now (marker timing_out)
--   ready    marker stuck in dispatching/timing_out past the redispatch age: claim bumped, publish again
-- KEYS: pending, watch, inflight
-- ARGV: now, soft_s, hard_s, redispatch_s, key ttl, limit, groups-prefix, marker-prefix, all groups (csv)
local pending, watch, inflight = KEYS[1], KEYS[2], KEYS[3]
local now = tonumber(ARGV[1])
local soft_s, hard_s, redispatch_s = tonumber(ARGV[2]), tonumber(ARGV[3]), tonumber(ARGV[4])
local ttl, limit = tonumber(ARGV[5]), tonumber(ARGV[6])
local groups_prefix, marker_prefix = ARGV[7], ARGV[8]
local all = {}
for g in string.gmatch(ARGV[9], '[^,]+') do all[#all + 1] = g end
local out = {}

local function missing_csv(id)
  local have = {}
  for _, g in ipairs(redis.call('SMEMBERS', groups_prefix .. id)) do have[g] = true end
  local miss = {}
  for _, g in ipairs(all) do if not have[g] then miss[#miss + 1] = g end end
  return table.concat(miss, ',')
end

-- soft: warn once per application
for _, id in ipairs(redis.call('ZRANGEBYSCORE', watch, '-inf', now - soft_s, 'LIMIT', 0, limit)) do
  redis.call('ZREM', watch, id)
  local first = redis.call('ZSCORE', pending, id)
  if first then
    out[#out + 1] = {'soft', id, tostring(first), missing_csv(id)}
  end
end

-- hard: claim the marker, whoever gets it publishes the timeout
for _, id in ipairs(redis.call('ZRANGEBYSCORE', pending, '-inf', now - hard_s, 'LIMIT', 0, limit)) do
  local first = redis.call('ZSCORE', pending, id)
  redis.call('ZREM', pending, id)
  redis.call('ZREM', watch, id)
  if redis.call('SET', marker_prefix .. id, 'timing_out:' .. now .. ':' .. first, 'NX', 'EX', ttl) then
    redis.call('ZADD', inflight, now, id)
    out[#out + 1] = {'timeout', id, first, missing_csv(id)}
  end
end

-- stuck: claimed but delivery never confirmed
for _, id in ipairs(redis.call('ZRANGEBYSCORE', inflight, '-inf', now - redispatch_s, 'LIMIT', 0, limit)) do
  local key = marker_prefix .. id
  local v = redis.call('GET', key)
  if not v then
    redis.call('ZREM', inflight, id)
  elseif string.sub(v, 1, 12) == 'dispatching:' then
    redis.call('SET', key, 'dispatching:' .. now, 'XX', 'EX', ttl)
    redis.call('ZADD', inflight, now, id)
    out[#out + 1] = {'ready', id, '', ''}
  elseif string.sub(v, 1, 11) == 'timing_out:' then
    local first = string.match(v, '^timing_out:[^:]+:(.+)$')
    redis.call('SET', key, 'timing_out:' .. now .. ':' .. first, 'XX', 'EX', ttl)
    redis.call('ZADD', inflight, now, id)
    out[#out + 1] = {'timeout', id, first, missing_csv(id)}
  else
    redis.call('ZREM', inflight, id)
  end
end
return out
