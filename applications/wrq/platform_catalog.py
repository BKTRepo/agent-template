"""One application provider: mock the real contract now; POST to the portal later."""
import hashlib
import json
import math
import time
from pathlib import Path
import httpx
import redis.asyncio as redis
from redis.exceptions import RedisError
from configure import LOGGER, PROJECT_CONFIG

_cache_key = None
_cache_rows = []
_expires_at = 0


def normalize_applications(payload, *, skip_incomplete=False):
    if not isinstance(payload, dict) or payload.get('retCd') != '000000' or not isinstance(payload.get('data'), list):
        raise ValueError('应用目录接口返回失败或数据格式不正确')
    rows, seen = [], {}
    incomplete = 0
    for item in payload['data']:
        if not isinstance(item, dict):
            raise ValueError('应用目录中存在无效记录')
        identifier, name = item.get('subApplicationIdentify'), item.get('subApplicationName')
        if not isinstance(identifier, str) or not identifier.strip() or not isinstance(name, str) or not name.strip():
            if skip_incomplete:
                incomplete += 1
                continue
            raise ValueError('应用目录缺少应用标识或应用名称')
        identifier, name = identifier.strip(), name.strip()
        if identifier == '*' or len(identifier) > 100 or (identifier in seen and seen[identifier] != name):
            raise ValueError('应用目录标识无效或重复冲突')
        if identifier not in seen:
            rows.append(dict(id=identifier, paso=identifier, name=name))
            seen[identifier] = name
    if incomplete:
        if not rows:
            raise ValueError('应用目录全部记录缺少有效的应用标识或应用名称')
        LOGGER.warning('应用目录跳过 {} 条缺少有效标识或名称的记录，保留 {} 个应用', incomplete, len(rows))
    return rows


def _key():
    return (PROJECT_CONFIG.APPLICATION_CATALOG_MODE, PROJECT_CONFIG.APPLICATION_CATALOG_URL)


def _mock():
    return normalize_applications(json.loads((Path(__file__).parent/'data/mock_applications.json').read_text(encoding='utf8')))


def _redis_key(key):
    # 环境/目录地址隔离；不在 Redis 键名暴露完整接口地址。
    digest = hashlib.sha256(json.dumps(key).encode()).hexdigest()
    return 'wrq:application-catalog:v1:' + digest


def _redis_client():
    return redis.Redis.from_url(PROJECT_CONFIG.REDIS_URL or PROJECT_CONFIG.build_redis_url(db=0),
        decode_responses=True, socket_connect_timeout=0.3, socket_timeout=0.3, retry_on_timeout=False)


def _remember(key, rows, age=0):
    global _cache_key, _cache_rows, _expires_at
    _cache_key, _cache_rows = key, [dict(row) for row in rows]
    now = time.monotonic()
    _expires_at = now + max(0, PROJECT_CONFIG.APPLICATION_CATALOG_CACHE_SECONDS - age)


async def _shared_catalog(key):
    try:
        async with _redis_client() as client:
            raw = await client.get(_redis_key(key))
        if not raw:
            return None
        sample = json.loads(raw)
        stamp = sample['fetched_at']
        if not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
            return None
        age = time.time() - stamp
        if age < 0 or age >= PROJECT_CONFIG.APPLICATION_CATALOG_CACHE_SECONDS or not isinstance(sample['rows'], list):
            return None
        # 共享数据也须符合原应用目录合同，损坏缓存不能成为选择或校验依据。
        rows = normalize_applications({'retCd':'000000', 'data':[
            {'subApplicationIdentify':row['id'], 'subApplicationName':row['name']}
            for row in sample['rows']]})
        return rows, age
    except (RedisError, OSError, ValueError, KeyError, TypeError) as exc:
        LOGGER.warning('读取应用目录共享缓存失败: {}', type(exc).__name__)
        return None


async def _store_catalog(key, rows):
    ttl = PROJECT_CONFIG.APPLICATION_CATALOG_CACHE_SECONDS
    if ttl <= 0:
        return
    try:
        async with _redis_client() as client:
            # SET 与 EX 原子更新。只在上游查询及格式校验成功后执行，命中/失败不续期。
            await client.set(_redis_key(key), json.dumps({'fetched_at':time.time(), 'rows':rows},
                ensure_ascii=False), ex=ttl)
    except (RedisError, OSError, ValueError) as exc:
        LOGGER.warning('写入应用目录共享缓存失败: {}', type(exc).__name__)


async def cached_application_catalog(*, include_all=False):
    """只供只读页面降级展示；不续期，不用于保存时的应用校验。"""
    key = _key()
    shared = await _shared_catalog(key) if key[0] == 'remote' else None
    if shared is not None:
        rows, age = shared
        _remember(key, rows, age)
    elif _cache_key == key and time.monotonic() < _expires_at:
        rows = _cache_rows
    else:
        return None
    options = [dict(row) for row in rows]
    return ([dict(id='*', paso='*', name='全应用适用')] if include_all else []) + options


async def application_catalog(*, include_all=False, force_refresh=False):
    key = _key()
    if key[0] == 'mock':
        rows = _mock()
    else:
        shared = await _shared_catalog(key) if not force_refresh else None
        if shared is not None and shared[1] < PROJECT_CONFIG.APPLICATION_CATALOG_CACHE_SECONDS:
            rows, age = shared
            _remember(key, rows, age)
        elif not force_refresh and shared is None and _cache_key == key and time.monotonic() < _expires_at:
            rows = _cache_rows
        else:
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                response = await client.post(key[1], json={})
                response.raise_for_status()
                rows = normalize_applications(response.json(), skip_incomplete=True)
            _remember(key, rows)
            await _store_catalog(key, rows)
    options = [dict(row) for row in rows]
    return ([dict(id='*', paso='*', name='全应用适用')] if include_all else []) + options


async def application_catalog_display(*, include_all=False, force_refresh=False, loader=None):
    """页面查询可降级；保存校验仍调用严格的 application_catalog。"""
    status = 'ready'
    try:
        rows = await loader() if loader is not None and not force_refresh else await application_catalog(
            include_all=include_all, force_refresh=force_refresh)
    except (httpx.HTTPError, ValueError) as exc:
        rows = await cached_application_catalog(include_all=include_all)
        status = 'cached' if rows is not None else 'unavailable'
        LOGGER.warning('应用目录展示查询失败，状态 {}，异常 {}', status, type(exc).__name__)
    return {'applications': rows if rows is not None else [], 'applications_status': status,
            'applications_message': '' if status == 'ready' else '应用列表暂不可用'}


def applications():
    """Synchronous compatibility for the legacy form adapter; never does network IO."""
    rows = _mock() if PROJECT_CONFIG.APPLICATION_CATALOG_MODE == 'mock' else (
        _cache_rows if _cache_key == _key() and time.monotonic() < _expires_at else [])
    return [row['id'] for row in rows]


def validate_application(value, *, allow_all=False):
    if value is None or (allow_all and value == "*"):
        return
    if value not in applications():
        raise ValueError("请选择应用目录中存在的应用")


async def validate_application_async(value, *, allow_all=False):
    if not value or (allow_all and value == '*'):
        return
    if value not in {row['id'] for row in await application_catalog()}:
        raise ValueError('请选择应用目录中存在的应用')
