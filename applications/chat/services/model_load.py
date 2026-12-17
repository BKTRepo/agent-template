"""按平台模型 ID 统计悬浮窗和在线调试的在途任务，进程异常退出后自动过期。"""

import asyncio
import time
from contextlib import asynccontextmanager

from redis.exceptions import RedisError


_TTL = 90
# 候选已经按同负载时的优先级排序。计数和占位必须原子执行，否则并发请求会选中同一个模型。
_CHOOSE = """
local now = tonumber(redis.call('TIME')[1])
local best, minimum = 1, math.huge
for i, key in ipairs(KEYS) do
    redis.call('ZREMRANGEBYSCORE', key, '-inf', now)
    local n = redis.call('ZCARD', key)
    if n < minimum then best, minimum = i, n end
end
if ARGV[1] ~= '' then
    redis.call('ZADD', KEYS[best], now + tonumber(ARGV[2]), ARGV[1])
    redis.call('EXPIRE', KEYS[best], ARGV[2])
end
return best
"""


def _key(model):
    return f'chat:{{model-load}}:{model}'


class ModelLoad:
    def __init__(self, get_redis):
        self._redis = get_redis
        self._local = {}

    async def choose(self, ordered, reservation):
        """返回任务最少的模型。Redis 不可用时只统计本进程的任务。"""
        # 排队和实际执行可能不在同一进程，定期清掉本地未被续期的占位。
        now = time.monotonic()
        self._local = {k: v for k, v in self._local.items() if v[1] > now}
        try:
            index = await self._redis().eval(_CHOOSE, len(ordered), *map(_key, ordered), reservation or '', _TTL)
            model = ordered[index - 1]
        except (RedisError, OSError):
            counts = dict.fromkeys(ordered, 0)
            for name, _ in self._local.values():
                if name in counts:
                    counts[name] += 1
            model = min(ordered, key=counts.get)
        if reservation:
            self._local[reservation] = (model, time.monotonic() + _TTL)
        return model

    async def release(self, model, reservation):
        self._local.pop(reservation, None)
        try:
            await self._redis().zrem(_key(model), reservation)
        except (RedisError, OSError):
            pass  # Redis 中未释放的占位会自行过期。

    @asynccontextmanager
    async def track(self, model, reservation):
        """相同任务重复登记只续期，兼容手动选模、重试及其他进程接管任务。"""
        if not model:
            yield
            return

        async def renew():
            while True:
                await asyncio.sleep(_TTL / 3)
                await self.choose([model], reservation)

        await self.choose([model], reservation)
        heartbeat = asyncio.create_task(renew())
        try:
            yield
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            await self.release(model, reservation)
