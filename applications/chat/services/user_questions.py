"""Durable question/answer rendezvous. Redis notifications assist SQL reconciliation."""
import asyncio
import json
from datetime import timedelta
from tortoise.timezone import now
from fastapi import HTTPException
from tortoise.transactions import in_transaction
from applications.chat.models.chat_model import ChatConversation, ChatMessage, ChatTask
from applications.chat.models.creator_model import ChatUserQuestion
from applications.chat.services.prompt_guard import check_answers
from configure import PROJECT_CONFIG

ACTIVE = ['pending', 'running', 'waiting_input', 'cancelling', 'recovering']


def notification_client():
    import redis.asyncio as redis
    return redis.from_url(PROJECT_CONFIG.REDIS_URL or PROJECT_CONFIG.build_redis_url(db=0),
                          socket_connect_timeout=0.3, socket_timeout=0.3)


async def signal_answer(question_id):
    client = None
    try:
        client = notification_client()
        await client.set('chat:answer:' + question_id, '1', ex=PROJECT_CONFIG.CHAT_QUESTION_WAIT_SECONDS)
    except Exception:
        pass  # SQL reconciliation also works when Redis is temporarily unavailable.
    finally:
        if client is not None:
            await client.aclose()


def validate_questions(questions):
    if not isinstance(questions, list) or not 1 <= len(questions) <= 4:
        raise ValueError('澄清问题数量无效')
    seen = set()
    for question in questions:
        text = question.get('question') if isinstance(question, dict) else None
        if not isinstance(text, str) or not text.strip() or len(text) > 2000 or text in seen:
            raise ValueError('澄清问题格式无效')
        seen.add(text)
        options = question.get('options', [])
        if not isinstance(options, list) or len(options) > 8:
            raise ValueError('澄清选项无效')
        labels = []
        for option in options:
            if not isinstance(option, dict) or not isinstance(option.get('label'), str) or not option['label'].strip():
                raise ValueError('澄清选项格式无效')
            labels.append(option['label'])
        if len(set(labels)) != len(labels):
            raise ValueError('澄清选项重复')
    if len(json.dumps(questions, ensure_ascii=False)) > 30000:
        raise ValueError('澄清问题过长')
    return questions


async def create_question(task, user_id, tool_use_id, questions):
    questions = validate_questions(questions)
    async with in_transaction() as db:
        current = await ChatTask.filter(id=task.id).using_db(db).select_for_update().first()
        conversation = await ChatConversation.get(id=current.conversation_id).using_db(db)
        if current.status not in ['running', 'waiting_input'] or conversation.state or conversation.generation != current.generation:
            raise HTTPException(409, '任务已结束，不能继续提问')
        row, created = await ChatUserQuestion.get_or_create(task_id=task.id, tool_use_id=tool_use_id, using_db=db,
            defaults={'user_id': user_id, 'questions': questions, 'execution_epoch': current.execution_epoch,
                      'expires_at': now() + timedelta(seconds=PROJECT_CONFIG.CHAT_QUESTION_WAIT_SECONDS)})
        if row.questions != questions:
            raise HTTPException(409, '问题标识冲突')
        if row.status == 'pending':
            await ChatTask.filter(id=task.id, status='running').using_db(db).update(status='waiting_input', waiting_since=now())
            if created and current.assistant_message_id is not None:
                await ChatMessage.filter(id=current.assistant_message_id).using_db(db).update(unread=True)
    return row


async def owned_question(question_id, user):
    row = await ChatUserQuestion.get_or_none(id=question_id, user_id=user.id)
    if not row:
        raise HTTPException(404, '问题不存在或无权回答')
    task = await ChatTask.get_or_none(id=row.task_id)
    conversation = await ChatConversation.get_or_none(id=task.conversation_id) if task else None
    if not task or not conversation or conversation.user_id != user.id or conversation.state or conversation.generation != task.generation:
        raise HTTPException(409, '问题所属会话已结束')
    if task.execution_epoch != row.execution_epoch:
        raise HTTPException(409, '问题所属执行轮次已失效，请刷新当前任务')
    return row, task


def normalize_answers(row, answers, response):
    known = {q['question']: q for q in row.questions}
    if set(answers) - set(known):
        raise HTTPException(422, '回答包含不属于当前问题的内容')
    normalized = {}
    for text, answer in answers.items():
        if isinstance(answer, list):
            if not known[text].get('multiSelect') or not answer or len(answer) > 8:
                raise HTTPException(422, '多选回答格式无效')
            labels = {item['label'] for item in known[text].get('options', [])}
            if any(not isinstance(value, str) or value not in labels for value in answer):
                raise HTTPException(422, '回答选项无效')
            normalized[text] = ', '.join(dict.fromkeys(answer))
        elif isinstance(answer, str) and answer.strip() and len(answer) <= 10000:
            normalized[text] = answer.strip()
        else:
            raise HTTPException(422, '回答不能为空')
    if response.strip():
        # Free text responds to the current question batch, never to an unrelated task.
        for text in known:
            if not normalized.get(text):
                normalized[text] = response.strip()
    if set(normalized) != set(known):
        raise HTTPException(422, '请回答全部问题，或补充文字说明')
    return normalized


async def submit_answer(body, user, attachment_refs=None):
    row, task = await owned_question(body.question_id, user)
    check_answers(body.answers, body.response)
    answers = normalize_answers(row, body.answers, body.response)
    async with in_transaction() as db:
        current_task = await ChatTask.filter(id=task.id).using_db(db).select_for_update().first()
        current = await ChatUserQuestion.filter(id=row.id).using_db(db).select_for_update().first()
        conversation = await ChatConversation.get(id=task.conversation_id).using_db(db)
        if conversation.state or conversation.generation != task.generation or current_task.status not in ['running', 'waiting_input']:
            raise HTTPException(409, '任务已结束，回答不会恢复执行')
        if current_task.execution_epoch != current.execution_epoch:
            raise HTTPException(409, '问题所属执行轮次已失效，回答不会恢复执行')
        if current.status in ['submitted', 'delivered']:
            if current.answers != answers:
                raise HTTPException(409, '该问题已经提交，不能重复更改答案')
            return {'question_id': current.id, 'status': current.status}
        if current.status != 'pending' or current.expires_at < now():
            raise HTTPException(410, '问题已失效，请重新发起任务')
        current.answers, current.attachment_refs = answers, attachment_refs or []
        current.status, current.submitted_at = 'submitted', now()
        await current.save(using_db=db)
    await signal_answer(row.id)
    return {'question_id': row.id, 'status': 'submitted'}


async def pending_questions(task_id):
    return [{'id': q.id, 'questions': q.questions, 'status': q.status, 'answers': q.answers,
             'created_at': q.created_at, 'expires_at': q.expires_at}
            for q in await ChatUserQuestion.filter(task_id=task_id).order_by('created_at')]


async def wait_answer(question_id, process, input_dir, task):
    while True:
        current = await ChatTask.get(id=task.id)
        row = await ChatUserQuestion.get(id=question_id)
        if current.status not in ['running', 'waiting_input'] or current.execution_epoch != row.execution_epoch:
            raise RuntimeError('澄清任务已取消或执行器已失效')
        if row.expires_at < now():
            await ChatUserQuestion.filter(id=row.id, status='pending').update(status='expired')
            raise RuntimeError('等待回答已超时，请重新发起任务')
        if row.status in ['submitted', 'delivered']:
            answers = dict(row.answers or {})
            if row.attachment_refs:
                extra = '\n本次补充文件：' + json.dumps(row.attachment_refs, ensure_ascii=False)
                for key in answers:
                    answers[key] += extra
            process.stdin.write((json.dumps({'type': 'question_answer', 'question_id': row.tool_use_id,
                                             'answers': answers}, ensure_ascii=False) + '\n').encode())
            await process.stdin.drain()
            return
        # Shared Redis notification is an accelerator only; reconcile durable SQL after outages.
        client = None
        try:
            client = notification_client()
            notified = await client.get('chat:answer:' + question_id)
        except Exception:
            notified = False
        finally:
            if client is not None:
                await client.aclose()
        await asyncio.sleep(0.05 if notified else 0.5)


async def acknowledge_answer(task_id, tool_use_id):
    async with in_transaction() as db:
        task = await ChatTask.filter(id=task_id).using_db(db).select_for_update().first()
        if task.status not in ['waiting_input', 'running']:
            return
        row = await ChatUserQuestion.filter(task_id=task_id, tool_use_id=tool_use_id).using_db(db).first()
        if row and row.execution_epoch != task.execution_epoch:
            return  # A late acknowledgement from an older executor cannot resume this round.
        if not row or row.status not in ['submitted', 'delivered']:
            raise RuntimeError('问题答案未登记')
        await ChatUserQuestion.filter(id=row.id).using_db(db).update(status='delivered', delivered_at=now())
        elapsed = max(0, int((now() - task.waiting_since).total_seconds() * 1000)) if task.waiting_since else 0
        await ChatTask.filter(id=task_id).using_db(db).update(status='running', waiting_since=None,
            waiting_duration_ms=task.waiting_duration_ms + elapsed)
