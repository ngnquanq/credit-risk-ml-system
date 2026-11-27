-- The producer confirmed delivery: move the marker from its in-flight state to its final state.
-- Returns 1 if the marker was changed.
-- KEYS: dispatched marker, inflight zset
-- ARGV: final value, key ttl (s), id
if redis.call('EXISTS', KEYS[1]) == 0 then
  redis.call('ZREM', KEYS[2], ARGV[3])
  return 0
end
redis.call('SET', KEYS[1], ARGV[1], 'XX', 'EX', tonumber(ARGV[2]))
redis.call('ZREM', KEYS[2], ARGV[3])
return 1
