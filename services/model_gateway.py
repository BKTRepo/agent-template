"""悬浮窗和在线调试共用的 New API 连接与模型目录。"""
import json
import os
import re
import threading
import time
from pathlib import Path

import httpx
from dotenv import dotenv_values

_OPTIONAL_ENV = ('AGENT_MAX_TURNS', 'AGENT_MAX_OUTPUT_TOKENS', 'AGENT_MODEL_READ_TIMEOUT_SECONDS')
_cache = {}
_lock = threading.Lock()


def _values():
    file_values = dotenv_values(Path(__file__).resolve().parents[1] / '.env')

    def value(name):
        return (os.environ.get(name) or file_values.get(name) or '').strip()
    return value


def _base_url(value):
    base = value.rstrip('/')
    if not base.startswith(('http://', 'https://')):
        raise RuntimeError('请配置 New API HTTP(S) 网关地址')
    return base if base.endswith('/v1') else base + '/v1'


def _connection(value):
    base = _base_url(value('NEW_API_BASE_URL'))
    key = value('NEW_API_API_KEY')
    if not key:
        raise RuntimeError('请配置 New API 应用访问密钥 NEW_API_API_KEY')
    return base, key


def gateway_headers(key):
    return {'Authorization': f'Bearer {key}'}


def _proxy_models(base, key):
    identity = base, key
    with _lock:
        cached = _cache.get(identity)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            with httpx.Client(timeout=5, trust_env=False) as client:
                response = client.get(f'{base}/models', headers=gateway_headers(key))
                response.raise_for_status()
                payload = response.json()
            rows = payload.get('data') if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                raise ValueError('模型列表格式错误')
            ids = tuple(dict.fromkeys(
                row['id'] for row in rows if isinstance(row, dict)
                and isinstance(row.get('id'), str) and 0 < len(row['id']) <= 128
                and row['id'].strip() == row['id']
            ))
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError('获取 New API 模型列表失败，请检查网关和应用密钥') from exc
        _cache.clear()
        _cache[identity] = (time.monotonic() + 30, ids)
        return ids


def _registry(value, base, key):
    raw = value('CHAT_MODEL_REGISTRY')
    if not raw:
        return [{'id': model, 'model_name': model, 'display_name': model}
                for model in _proxy_models(base, key)]
    try:
        configured = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError('CHAT_MODEL_REGISTRY 必须是有效的 JSON 数组') from exc
    if not isinstance(configured, list) or not configured:
        raise RuntimeError('CHAT_MODEL_REGISTRY 必须包含至少一个模型')
    rows, seen = [], set()
    for item in configured:
        if not isinstance(item, dict) or set(item) - {'id', 'name', 'proxy_model'}:
            raise RuntimeError('模型配置只支持 id、name、proxy_model')
        model_id = item.get('id')
        if not isinstance(model_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}', model_id):
            raise RuntimeError('模型 id 无效')
        model = item.get('proxy_model', model_id)
        name = item.get('name', model_id)
        if model_id in seen or any(not isinstance(x, str) or not x.strip() or len(x) > 128 for x in (model, name)):
            raise RuntimeError('模型配置重复或包含无效名称')
        seen.add(model_id)
        rows.append({'id': model_id, 'model_name': model.strip(), 'display_name': name.strip()})
    return rows


def configured_model_registry():
    value = _values()
    return _registry(value, *_connection(value))


def model_ids():
    return tuple(row['id'] for row in configured_model_registry())


def configured_model_ids():
    return model_ids()


def default_model():
    value = _values()
    rows = _registry(value, *_connection(value))
    if not rows:
        raise RuntimeError('New API 没有可用模型')
    model = value('CHAT_DEFAULT_MODEL') or rows[0]['id']
    if model not in {row['id'] for row in rows}:
        raise RuntimeError('CHAT_DEFAULT_MODEL 不是支持的模型标识')
    return model


def model_environment(model):
    value = _values()
    base, key = _connection(value)
    row = next((row for row in _registry(value, base, key) if row['id'] == model), None)
    if not row:
        raise RuntimeError('所选模型不在 New API 模型列表中，请重新选择')
    result = {'OPENAI_BASE_URL': base, 'OPENAI_API_KEY': key, 'OPENAI_MODEL': row['model_name']}
    result.update({name: value(name) for name in _OPTIONAL_ENV if value(name)})
    if model in {entry.strip() for entry in value('CHAT_VISION_MODEL_IDS').split(',')}:
        result['AGENT_USE_VISION'] = 'true'
    return result


def sandbox_model_environment(model):
    environment = model_environment(model)
    sandbox_url = _values()('NEW_API_SANDBOX_BASE_URL')
    if sandbox_url:
        environment['OPENAI_BASE_URL'] = _base_url(sandbox_url)
    return environment
