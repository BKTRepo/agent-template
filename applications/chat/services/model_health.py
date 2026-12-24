"""模型健康状态共享缓存；过期后异步刷新，Redis 故障时降级到进程内缓存。"""
import asyncio
import hashlib
import json
import math
import time
import uuid
from contextlib import AsyncExitStack
from datetime import datetime, timezone

import httpx
import redis.asyncio as redis
from openai import APIError

from applications.chat.services.model_load import ModelLoad
from configure import PROJECT_CONFIG
from services.model_gateway import configured_model_ids, default_model, initial_model_fields, model_environment, vision_model_ids
from services.sandbox_agents import openai_client

# 数据保留一小时供刷新期间展示；是否可用于路由由 fresh_until 决定。
_RETAIN_SECONDS = 3600
_LOCK_SECONDS = 20
_REDIS_RETRY_SECONDS = 5
_RELEASE_LOCK = "if redis.call('get',KEYS[1]) == ARGV[1] then return redis.call('del',KEYS[1]) end return 0"
_local = {}
_refreshing = {}
_client = None
_client_loop = None
_redis_down_until = 0.0


def _get_redis():
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    if _client is None or _client_loop is not loop:
        url = PROJECT_CONFIG.REDIS_URL or PROJECT_CONFIG.build_redis_url(db=0)
        _client = redis.Redis.from_url(url, decode_responses=True, socket_connect_timeout=0.3,
                                      socket_timeout=0.3, retry_on_timeout=False)
        _client_loop = loop
    return _client


model_load = ModelLoad(_get_redis)


def _identity(model, config):
    # 配置变化后不能继续使用旧服务或旧凭证的健康结果；不保存凭证明文。
    value = '\0'.join(config.get(key, '') for key in (
        'OPENAI_BASE_URL', 'OPENAI_MODEL', 'OPENAI_API_KEY', 'AGENT_CCR_AUTH_MODE', 'CHAT_MODEL_ROUTE_PRIORITY',
        'AGENT_FALLBACK_BASE_URL', 'AGENT_FALLBACK_MODELS', 'AGENT_FALLBACK_API_KEY'))
    digest = hashlib.sha256(value.encode()).hexdigest()[:20]
    return f'chat:model-health:v3:{model}:{digest}'


def _unconfigured(model):
    return {'model': model, 'status': 'unconfigured', 'latency_ms': None, 'http_status': None,
            'checked_at': None, 'stale': False, 'refreshing': False}


def _checking(model):
    return {'model': model, 'status': 'checking', 'latency_ms': None, 'http_status': None,
            'checked_at': None, 'stale': True, 'refreshing': True}


def _public(sample, *, stale, refreshing):
    return {key: sample.get(key) for key in ('model', 'status', 'latency_ms', 'http_status', 'checked_at')} | {
        'stale': stale, 'refreshing': refreshing,
    }


def _valid(sample, model):
    return (isinstance(sample, dict) and sample.get('model') == model
            and sample.get('status') in {'healthy', 'busy', 'unavailable'}
            and isinstance(sample.get('fresh_until'), (int, float))
            and math.isfinite(sample['fresh_until'])
            and (sample['status'] != 'healthy' or
                 (isinstance(sample.get('latency_ms'), (int, float))
                  and math.isfinite(sample['latency_ms']) and sample['latency_ms'] >= 0)))


async def _read(key, model):
    global _redis_down_until
    sample = None
    if time.monotonic() >= _redis_down_until:
        try:
            raw = await _get_redis().get(key)
            if raw:
                candidate = json.loads(raw)
                if _valid(candidate, model):
                    sample = candidate
                    _local[key] = sample
        except Exception:
            _redis_down_until = time.monotonic() + _REDIS_RETRY_SECONDS
    if sample is None:
        sample = _local.get(key)
    if not _valid(sample, model):
        return None
    # 限制进程内降级缓存的最长保留时间，不能无限返回陈旧状态。
    if sample.get('fresh_until', 0) < time.time() - _RETAIN_SECONDS:
        _local.pop(key, None)
        return None
    return sample


async def probe(model, config):
    # 单次、非流式请求，不经过业务的路由切换或 Agent 重试。
    names = json.loads(config.get('AGENT_FALLBACK_MODELS') or '[]')
    direct = bool(names) and (config['CHAT_MODEL_ROUTE_PRIORITY'] == 'direct' or not config.get('OPENAI_BASE_URL'))
    target = names[0] if direct else config['OPENAI_MODEL']
    started = time.monotonic()
    try:
        async with asyncio.timeout(15):
            async with openai_client(config, direct=direct, read_timeout=6) as client:
                response = await client.chat.completions.create(
                    model=target, messages=[{'role': 'user', 'content': 'Hi'}], max_tokens=32, stream=False)
                if not getattr(response, 'choices', None) or not response.choices[0].message:
                    raise ValueError('模型探测响应缺少消息')
        sample = {'model': model, 'status': 'healthy', 'latency_ms': round((time.monotonic() - started) * 1000),
                  'http_status': 200}
    except (APIError, httpx.HTTPError, TimeoutError, ValueError) as error:
        status = getattr(error, 'status_code', None)
        sample = {'model': model, 'status': 'busy' if status == 429 else 'unavailable',
                  'latency_ms': None, 'http_status': status}
    now = time.time()
    ttl = (PROJECT_CONFIG.CHAT_MODEL_HEALTH_TTL_SECONDS if sample['status'] == 'healthy'
           else PROJECT_CONFIG.CHAT_MODEL_HEALTH_FAILURE_TTL_SECONDS)
    sample['checked_at'] = datetime.fromtimestamp(now, timezone.utc).isoformat()
    sample['fresh_until'] = now + ttl
    return sample

async def _refresh(key, model, config):
    global _redis_down_until
    client = None
    token = uuid.uuid4().hex
    locked = False
    try:
        if time.monotonic() >= _redis_down_until:
            try:
                client = _get_redis()
                locked = bool(await client.set(key + ':lock', token, nx=True, ex=_LOCK_SECONDS))
                if not locked:
                    return
                # 双重检查：另一个进程可能刚刚刷新完毕。
                raw = await client.get(key)
                existing = json.loads(raw) if raw else None
                if _valid(existing, model) and existing['fresh_until'] > time.time():
                    _local[key] = existing
                    return
            except Exception:
                _redis_down_until = time.monotonic() + _REDIS_RETRY_SECONDS
                client = None
        sample = await probe(model, config)
        _local[key] = sample
        if client is not None and locked:
            try:
                await client.set(key, json.dumps(sample, ensure_ascii=False), ex=_RETAIN_SECONDS)
            except Exception:
                _redis_down_until = time.monotonic() + _REDIS_RETRY_SECONDS
    finally:
        if client is not None and locked:
            try:
                await client.eval(_RELEASE_LOCK, 1, key + ':lock', token)
            except Exception:
                pass


def _schedule(key, model, config):
    existing = _refreshing.get(key)
    if existing is not None and not existing.done():
        return
    task = asyncio.create_task(_refresh(key, model, config), name=f'model-health-{model}')
    _refreshing[key] = task
    def finished(done):
        if _refreshing.get(key) is done:
            _refreshing.pop(key, None)
        if not done.cancelled():
            done.exception()  # 消费异常；下次请求会重新触发探测。
    task.add_done_callback(finished)


async def _status(model, *, refresh=True):
    try:
        config = await asyncio.to_thread(model_environment, model, for_probe=True)
    except RuntimeError:
        return _unconfigured(model)
    key = _identity(model, config)
    sample = await _read(key, model)
    if sample and sample['fresh_until'] > time.time():
        return _public(sample, stale=False, refreshing=False)
    if refresh:
        _schedule(key, model, config)
    if sample:
        return _public(sample, stale=True, refreshing=refresh)
    return _checking(model)


async def health(*, refresh=True):
    models = await asyncio.to_thread(configured_model_ids)
    return await asyncio.gather(*(_status(model, refresh=refresh) for model in models))


def eligible(sample):
    # 失败记录过期只允许重新检测，不能把上次失败当成首次检测。
    return sample['status'] in ('healthy', 'checking')


async def manual_model_error(model):
    sample = await _status(model)
    if not eligible(sample):
        reason = '繁忙' if sample['status'] == 'busy' else '不可用'
        return f'所选模型 {model} 当前{reason}，请切换到自动或其他模型，或稍后重试'


def direct_order(samples):
    """健康候选优先，同组按注册顺序。具体模型名由网关配置映射。"""
    candidates = [item for item in samples if eligible(item)]
    return [item['model'] for item in sorted(candidates, key=lambda item: item['stale'])]


async def select_model(*, reservation=None, samples=None):
    # 缓存失效只触发后台探测，发送请求不等待探测完成。
    if samples is None:
        samples = await health()
    available = [item for item in samples if not item['stale'] and item['status'] == 'healthy']
    if available:
        ordered = [item['model'] for item in sorted(available, key=lambda item: item['latency_ms'])]
    else:
        ordered = [item['model'] for item in samples if eligible(item)]
        if not ordered:
            return None
        preferred = await asyncio.to_thread(default_model)
        ordered.sort(key=lambda name: name != preferred)
    return await model_load.choose(ordered, reservation)


def _retry_pool(samples, failed, previous, vision):
    """同一健康等级内优先选择本任务还没失败的链路和模型，不改变全局健康状态。"""
    if vision:
        vision_ids = vision_model_ids()
        samples = [s for s in samples if s['model'] in vision_ids]
    fresh = [s for s in samples if s['status'] == 'healthy' and not s['stale']]
    pool = fresh or [s for s in samples if eligible(s)]
    preferred = []
    for sample in pool:
        try:
            fields = initial_model_fields(model_environment(sample['model'], for_probe=True))
        except RuntimeError:
            continue
        if (fields['model_route'], fields['actual_model']) not in failed:
            preferred.append(sample)
    return preferred or [s for s in pool if s['model'] != previous] or pool


class ModelReservation:
    """一个任务只占用一个平台模型名额。延迟重试重新选模时同步转移占位。"""

    def __init__(self, model, reservation):
        self.current = model
        self.reservation = reservation
        self.loads = AsyncExitStack()

    async def __aenter__(self):
        await self.loads.enter_async_context(model_load.track(self.current, self.reservation))
        return self

    async def __aexit__(self, *exc):
        await self.loads.aclose()

    async def reselect(self, failed, build_environment, *, vision=False):
        samples = await health()
        preferred = await asyncio.to_thread(_retry_pool, samples, failed, self.current, vision)
        await self.loads.aclose()
        selected = await select_model(samples=preferred, reservation=self.reservation)
        if selected is None:
            return None
        await self.loads.enter_async_context(model_load.track(selected, self.reservation))
        self.current = selected
        return await asyncio.to_thread(build_environment, selected, direct_order=direct_order(samples))


async def close_health_cache():
    global _client, _client_loop, _redis_down_until
    tasks = list(_refreshing.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _refreshing.clear()
    if _client is not None:
        await _client.aclose()
    _client = None
    _client_loop = None
    _redis_down_until = 0.0
    _local.clear()
