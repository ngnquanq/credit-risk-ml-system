-- One feature group has landed for an application.
-- Returns 0 PENDING, 1 READY_FIRST_TIME, 2 ALREADY_READY (ready or timed out earlier).
-- KEYS: groups set, pending zset, watch zset, dispatched marker, inflight zset
-- ARGV: group, now (epoch s), key ttl (s), id, groups needed
local groups, pending, watch, marker = KEYS[1], KEYS[2], KEYS[3], KEYS[4]
local group, now, ttl, id, needed = ARGV[1], ARGV[2], tonumber(ARGV[3]), ARGV[4], tonumber(ARGV[5])

if redis.call('EXISTS', marker) == 1 then
  return 2
end
redis.call('SADD', groups, group)
redis.call('EXPIRE', groups, ttl)
if redis.call('ZADD', pending, 'NX', now, id) == 1 then
  redis.call('ZADD', watch, 'NX', now, id)
end
if redis.call('SCARD', groups) >= needed then
  if redis.call('SET', marker, 'dispatching:' .. now, 'NX', 'EX', ttl) then
    redis.call('ZREM', pending, id)
    redis.call('ZREM', watch, id)
    redis.call('ZADD', KEYS[5], now, id)
    return 1
  end
  return 2
end
return 0
