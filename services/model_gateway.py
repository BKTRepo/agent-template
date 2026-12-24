"""悬浮窗和在线调试的模型目录、直连及 CCR 配置。"""
import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

from configure import LOGGER
from services.sandbox_agents import gateway_unavailable, model_candidates, model_route_priority, safe_error_text

_ROUTE_FILE = Path('/data/model_route.conf')
_OPTIONAL_ENV = ('AGENT_MAX_TURNS', 'AGENT_MAX_OUTPUT_TOKENS', 'AGENT_MODEL_READ_TIMEOUT_SECONDS')
_cache = {}
_lock = threading.Lock()


def _values():
    file_values = dotenv_values(Path(__file__).resolve().parents[1] / '.env')

    def value(name):
        return (os.environ.get(name) or file_values.get(name) or '').strip()
    return value


def _route_priority(default):
    # 新任务和自动重选时读取，单轮请求内的故障转移沿用本轮配置。
    try:
        override = _ROUTE_FILE.read_text(encoding='utf-8-sig').strip()
        if override:
            return model_route_priority(override)
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError, RuntimeError) as exc:
        LOGGER.warning('无法使用模型路由文件 {}，回退到环境配置，原因={}', _ROUTE_FILE, type(exc).__name__)
    return model_route_priority(default)


def _base_url(value):
    base = value.rstrip('/')
    url = urlsplit(base)
    if (url.scheme not in {'http', 'https'} or not url.hostname or url.username is not None
            or url.query or url.fragment):
        raise RuntimeError('模型服务基础地址必须是 HTTP(S) URL')
    return base if base.endswith('/v1') else base + '/v1'


def _connection(value):
    base = _base_url(value('CHAT_CCR_BASE_URL'))
    auth = value('CHAT_CCR_AUTH_MODE').lower() or 'bearer'
    key = value('CHAT_CCR_API_KEY')
    if auth not in {'bearer', 'api_key', 'none'} or (auth != 'none' and not key):
        raise RuntimeError('CCR 鉴权配置无效，请检查 CHAT_CCR_AUTH_MODE 和 CHAT_CCR_API_KEY')
    return base, auth, key


def _direct_connection(value):
    address = value('CHAT_DIRECT_BASE_URL') or value('INTRANET_OPENAI_BASE_URL')
    key = value('CHAT_DIRECT_API_KEY') or value('INTRANET_MODEL_API_KEY')
    if address and key:
        return _base_url(address), key
    return None


def _connections(value):
    direct = _direct_connection(value)
    try:
        ccr = _connection(value)
    except RuntimeError:
        if direct is None:
            raise
        ccr = None
    return direct, ccr


def _ccr_models(base, auth, key):
    identity = base, auth, key
    with _lock:
        cached = _cache.get(identity)
        if cached and cached[0] > time.monotonic():
            return cached[1], cached[2]
        headers = {'Authorization': f'Bearer {key}'} if auth == 'bearer' else {'x-api-key': key} if auth == 'api_key' else {}
        try:
            with httpx.Client(timeout=5, trust_env=False) as client:
                response = client.get(f'{base}/models', headers=headers)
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
            if not gateway_unavailable(exc):
                raise RuntimeError('获取 CCR 模型列表失败，请检查网关和应用密钥') from exc
            ids = cached[1] if cached else ()
            _cache[identity] = (time.monotonic() + 5, ids, False)
            return ids, False
        _cache.clear()
        _cache[identity] = (time.monotonic() + 30, ids, True)
        return ids, True


def _registry(value, direct, ccr):
    raw = value('CHAT_MODEL_REGISTRY')
    if not raw:
        upstream = value('INTRANET_CHAT_MODEL')
        try:
            ids, ccr_available = _ccr_models(*ccr) if ccr else ((), False)
        except RuntimeError:
            if not (upstream and direct):
                raise
            ids, ccr_available = (), False
        if (not ccr_available or not ids) and upstream and direct:
            if not any(model.partition('/')[2] == upstream or model == upstream for model in ids):
                ids = (*ids, upstream)
        return [{'id': model, 'ccr_model': model, 'display_name': model.partition('/')[2] or model,
                 'direct_models': [model if model == upstream else model.partition('/')[2] or model]}
                for model in ids]

    try:
        configured = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError('CHAT_MODEL_REGISTRY 必须是有效的 JSON 数组') from exc
    if not isinstance(configured, list) or not configured:
        raise RuntimeError('CHAT_MODEL_REGISTRY 必须包含至少一个模型')
    rows, seen = [], set()
    for item in configured:
        if not isinstance(item, dict) or set(item) - {'id', 'name', 'ccr_model', 'proxy_model', 'direct_model'}:
            raise RuntimeError('模型配置只支持 id、name、ccr_model、proxy_model、direct_model')
        model_id = item.get('id')
        if not isinstance(model_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}', model_id):
            raise RuntimeError('模型 id 无效')
        ccr_model = item.get('ccr_model', item.get('proxy_model', model_id))
        name = item.get('name', model_id)
        direct_models = item.get('direct_model', '')
        if isinstance(direct_models, str):
            direct_models = [direct_models] if direct_models.strip() else []
        if not isinstance(direct_models, list):
            raise RuntimeError('direct_model 必须是模型名或模型名数组')
        if model_id in seen or any(
            not isinstance(x, str) or not x.strip() or len(x) > 256 for x in (ccr_model, name, *direct_models)
        ):
            raise RuntimeError('模型配置重复或包含无效名称')
        seen.add(model_id)
        rows.append({'id': model_id, 'ccr_model': ccr_model.strip(), 'display_name': name.strip(),
                     'direct_models': [name.strip() for name in direct_models]})
    return rows


def configured_model_registry():
    value = _values()
    return [{'id': row['id'], 'model_name': row['ccr_model'], 'display_name': row['display_name']}
            for row in _registry(value, *_connections(value))]


def model_ids():
    return tuple(row['id'] for row in configured_model_registry())


def configured_model_ids():
    return model_ids()


def default_model():
    value = _values()
    rows = _registry(value, *_connections(value))
    if not rows:
        raise RuntimeError('当前没有可用模型，请检查 CCR 或配置直连模型')
    preferred = value('CHAT_DEFAULT_MODEL')
    return next((row['id'] for row in rows if row['id'] == preferred), rows[0]['id'])


def vision_model_ids(value=None):
    value = value or _values()
    return {entry.strip() for entry in value('CHAT_VISION_MODEL_IDS').split(',') if entry.strip()}


def model_environment(model, *, for_probe=False, direct_order=None):
    value = _values()
    priority = _route_priority(value('CHAT_MODEL_ROUTE_PRIORITY'))
    direct, ccr = _connections(value)
    registry = _registry(value, direct, ccr)
    row = next((item for item in registry if item['id'] == model), None)
    if not row:
        raise RuntimeError('所选模型不在当前模型列表中，请重新选择')
    result = {'OPENAI_MODEL': row['ccr_model'], 'CHAT_MODEL_ROUTE_PRIORITY': priority}
    if ccr:
        base, auth, key = ccr
        result.update(OPENAI_BASE_URL=base, OPENAI_API_KEY=key, AGENT_CCR_AUTH_MODE=auth)
    result.update({name: value(name) for name in _OPTIONAL_ENV if value(name)})
    for name, legacy in (('AGENT_MAX_TURNS', 'CLAUDE_MAX_TURNS'), ('AGENT_MAX_OUTPUT_TOKENS', 'CLAUDE_CODE_MAX_OUTPUT_TOKENS')):
        if name not in result and value(legacy):
            result[name] = value(legacy)

    vision_ids = vision_model_ids(value)
    use_vision = model in vision_ids
    if use_vision:
        result['AGENT_USE_VISION'] = 'true'
    upstream = value('INTRANET_CHAT_MODEL')

    def mapped_names(candidate):
        ccr_model = candidate['ccr_model']
        names = candidate['direct_models']
        if not names and upstream and upstream in {ccr_model, ccr_model.partition('/')[2]}:
            return [upstream]
        return names

    if for_probe:
        # 只探测本条目的首个映射，不借用其他模型。
        direct_models = mapped_names(row)[:1]
    else:
        mappings = {item['id']: mapped_names(item) for item in registry}
        order = mappings if direct_order is None else direct_order
        if model not in order:
            raise RuntimeError(f'所选模型 {model} 当前不可用，请切换模型或稍后重试')
        candidates = [model, *(key for key in order if key != model and key in mappings
                              and (not use_vision or key in vision_ids))]
        if direct_order is None:
            direct_models = list(dict.fromkeys(name for key in candidates for name in mappings[key]))
        else:
            # 显式模型池可能重复列出其他条目的首选模型，不能绕过健康过滤或抢排。
            registered = {names[0] for names in mappings.values() if names}
            primary = [mappings[key][0] for key in candidates if mappings[key]]
            extras = [name for key in candidates for name in mappings[key][1:] if name not in registered]
            direct_models = list(dict.fromkeys(primary + extras))
    if for_probe and priority == 'direct' and direct and not direct_models:
        raise RuntimeError('当前模型未配置直连映射')
    if direct_models and direct:
        result.update(AGENT_FALLBACK_BASE_URL=direct[0], AGENT_FALLBACK_API_KEY=direct[1],
                      AGENT_FALLBACK_MODELS=json.dumps(direct_models))
    elif ccr is None:
        raise RuntimeError('所选模型没有可用直连候选，请检查模型映射和行内模型配置')
    return result


def sandbox_model_environment(model, *, direct_order=None):
    value = _values()
    environment = model_environment(model, direct_order=direct_order)
    if 'OPENAI_BASE_URL' in environment and (sandbox_url := value('CHAT_CCR_SANDBOX_BASE_URL')):
        environment['OPENAI_BASE_URL'] = _base_url(sandbox_url)
    if 'AGENT_FALLBACK_MODELS' in environment and (sandbox_url := value('CHAT_DIRECT_SANDBOX_BASE_URL')):
        environment['AGENT_FALLBACK_BASE_URL'] = _base_url(sandbox_url)
    return environment


def initial_model_fields(environment):
    model = environment['OPENAI_MODEL']
    candidates = model_candidates(model, environment)
    route, name = candidates[0] if candidates else (None, None)
    return dict(model_route=route, actual_model=name, fallback_count=0, fallback_reason=None)


def fallback_model_fields(event, count, *, secrets=()):
    """只接受沙箱切换通知中的指定字段，失败但未切换的请求不计数。"""
    if not isinstance(event, dict):
        return None
    route, name = event.get('route'), event.get('model')
    if route not in ('direct', 'ccr') or not isinstance(name, str) or not name.strip() or len(name) > 256:
        return None
    reason = safe_error_text(str(event.get('reason') or ''), limit=2000, secrets=secrets)
    return dict(model_route=route, actual_model=name, fallback_count=count + 1, fallback_reason=reason)
