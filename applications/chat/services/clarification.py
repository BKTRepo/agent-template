"""Validation and Redis exchange for clarification requests."""

import json

from applications.chat.services.model_health import _get_redis

WAIT_SECONDS = 1800


def _key(task_id):
    return f'chat:clarification:{task_id}'


async def publish(task_id, request_id, questions):
    value = json.dumps({'id': request_id, 'questions': validate_questions(questions)}, ensure_ascii=False)
    client = _get_redis()
    await client.delete(_key(task_id))
    await client.hset(_key(task_id), mapping={'request': value})
    await client.expire(_key(task_id), WAIT_SECONDS + 60)


async def pending(task_id):
    data = await _get_redis().hgetall(_key(task_id))
    if not data or 'answer' in data:
        return None
    return json.loads(data['request'])


async def submit(task_id, request_id, answers):
    client = _get_redis()
    raw = await client.hget(_key(task_id), 'request')
    if not raw:
        return False
    request = json.loads(raw)
    if request.get('id') != request_id:
        return False
    cleaned = validate_answers(request['questions'], answers)
    script = """if redis.call('hget',KEYS[1],'request') ~= ARGV[1] or redis.call('hexists',KEYS[1],'answer') == 1 then return 0 end
    redis.call('hset',KEYS[1],'answer',ARGV[2]); return 1"""
    return bool(await client.eval(script, 1, _key(task_id), raw, json.dumps(cleaned, ensure_ascii=False)))


async def read_answer(task_id):
    raw = await _get_redis().hget(_key(task_id), 'answer')
    return json.loads(raw) if raw else None


async def clear(task_id):
    await _get_redis().delete(_key(task_id))


def validate_questions(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 4:
        raise ValueError('澄清问题数量无效')
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError('澄清问题格式无效')
        question = item.get('question')
        options = item.get('options', [])
        header = item.get('header', '')
        multi = item.get('multiSelect', False)
        if (not isinstance(question, str) or not question.strip() or len(question) > 1000
                or question in seen or not isinstance(header, str) or len(header) > 100
                or not isinstance(multi, bool) or not isinstance(options, list) or len(options) > 10):
            raise ValueError('澄清问题格式无效')
        seen.add(question)
        clean_options = []
        for option in options:
            if not isinstance(option, dict):
                raise ValueError('澄清选项格式无效')
            label, description = option.get('label'), option.get('description', '')
            if (not isinstance(label, str) or not label.strip() or len(label) > 200
                    or not isinstance(description, str) or len(description) > 1000):
                raise ValueError('澄清选项格式无效')
            clean_options.append({'label': label, 'description': description})
        result.append({'question': question, 'header': header, 'options': clean_options, 'multiSelect': multi})
    return result


def validate_answers(questions, answers):
    if not isinstance(answers, dict) or set(answers) != {item['question'] for item in questions}:
        raise ValueError('请回答全部澄清问题')
    if any(not isinstance(value, str) or not value.strip() or len(value) > 4000 for value in answers.values()):
        raise ValueError('澄清回答不能为空且不能超过4000字')
    return {key: value.strip() for key, value in answers.items()}
