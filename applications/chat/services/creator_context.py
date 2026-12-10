"""Extract generated suggestions and resolve them against published platform options."""
import re
import asyncio

from applications.wrq.agent.services.skill_class_service import (
    class_options, normalize_class_name, stage_options,
)


def extract_context(header, body=''):
    metadata = header.get('metadata')
    metadata = metadata if isinstance(metadata, dict) else {}
    nested = metadata.get('suggested_context')
    source = {**header, **metadata, **(nested if isinstance(nested, dict) else {})}
    aliases = {
        'class_id': ('class_id', 'skill_class_id'),
        'class_name': ('class_name', 'skill_class_name', 'skill_class', '技能大类', '所属技能大类'),
        'test_stage_id': ('test_stage_id',),
        'test_stage_name': ('test_stage_name', 'test_stage', '测试阶段'),
    }
    result = {}
    for field, keys in aliases.items():
        for key in keys:
            value = source.get(key)
            if type(value) is int and 0 < value <= 2147483647:
                result[field] = value
                break
            if isinstance(value, str) and value.strip() and len(value.strip()) <= 128:
                result[field] = value.strip()
                break
    # Older packages sometimes describe the recommendation in Markdown instead of metadata.
    for field, labels in (('class_name', '所属技能大类|所属大类|技能大类'),
                          ('test_stage_name', '所属测试阶段|测试所属阶段|测试阶段')):
        if field not in result:
            match = re.search(rf'^\s*(?:[-*#]+\s*)?(?:{labels})\s*[*：:\s]+([^\n|]+)', body, re.M)
            if match:
                value = match[1].strip().strip('`*').strip()
                if 0 < len(value) <= 128:
                    result[field] = value
    return result


def select_option(options, identifier, name):
    if type(identifier) in (str, int):
        matches = [row for row in options if str(row['id']) == str(identifier).strip()]
        if len(matches) == 1:
            return matches[0]
    if isinstance(name, str) and name.strip():
        key = normalize_class_name(name)
        matches = [row for row in options if key in {
            normalize_class_name(row['name']), normalize_class_name(row.get('code') or '')}]
        if len(matches) == 1:
            return matches[0]
    return None


async def resolve_context(hints, classes=None, stages=None):
    classes = await class_options() if classes is None else classes
    stages = await stage_options() if stages is None else stages
    result = {key: value for key, value in hints.items()
              if key in {'name', 'application_paso'} and isinstance(value, str)}
    klass = select_option(classes, hints.get('class_id'), hints.get('class_name'))
    if klass:
        result.update(class_id=klass['id'], class_name=klass['name'])
        # A model-supplied stage cannot override the published class association.
        stage = select_option(stages, klass.get('test_stage_id'), None)
    else:
        stage = select_option(stages, hints.get('test_stage_id'), hints.get('test_stage_name'))
    if stage:
        result.update(test_stage_id=stage['id'], test_stage_name=stage['name'])
    return result


def merge_contexts(*contexts):
    result = {}
    for context in contexts:
        if context.get('class_id'):
            for key in ('class_id', 'class_name', 'test_stage_id', 'test_stage_name'):
                result.pop(key, None)
        elif context.get('test_stage_id') and context['test_stage_id'] != result.get('test_stage_id'):
            result.pop('class_id', None)
            result.pop('class_name', None)
        result.update(context)
    return result


def mentioned_option(text, options):
    positive = []
    normalized = normalize_class_name(text)
    for row in options:
        name = normalize_class_name(row['name'])
        for match in re.finditer(re.escape(name), normalized):
            prefix = normalized[max(0, match.start() - 12):match.start()]
            if not re.search(r'(?:不是|不要|不用|不选|取消|排除|并非|不属于)\s*[“「\"\s]*$', prefix):
                positive.append(row)
                break
    return positive[0] if len(positive) == 1 else None


async def dialog_context(task, user_id, classes, stages):
    from applications.chat.models.chat_model import ChatConversation, ChatMessage, ChatTask
    from applications.chat.models.creator_model import ChatUserQuestion
    from .history_files import history_store

    conversation = await ChatConversation.get_or_none(id=task.conversation_id, user_id=user_id)
    if not conversation:
        return {}
    messages = await ChatMessage.filter(conversation_id=conversation.id, generation=task.generation,
        role='user', id__lte=task.user_message_id).order_by('id').values('id', 'created_time')
    try:
        contents = await asyncio.to_thread(history_store().message_contents,
                                           user_id, conversation.id, task.generation)
    except FileNotFoundError:
        contents = {}
    events = [(row['created_time'], contents.get(row['id'], '')) for row in messages]
    tasks = {row['id']: row['execution_epoch'] for row in await ChatTask.filter(
        conversation_id=conversation.id, generation=task.generation,
        user_message_id__lte=task.user_message_id, id__lte=task.id).values('id', 'execution_epoch')}
    for question in await ChatUserQuestion.filter(task_id__in=list(tasks), user_id=user_id,
            status__in=['submitted', 'delivered']).order_by('created_at', 'id'):
        if question.execution_epoch == tasks.get(question.task_id):
            # The question itself may list several stages; only submitted answer values are evidence.
            events.append((question.submitted_at or question.created_at,
                           '\n'.join(str(value) for value in (question.answers or {}).values())))
    result = {}
    for _, text in sorted(events, key=lambda event: event[0]):
        klass, stage = mentioned_option(text, classes), mentioned_option(text, stages)
        hints = {}
        if klass and (stage is None or stage['id'] == klass.get('test_stage_id')):
            hints['class_id'] = klass['id']
        if stage:
            hints['test_stage_id'] = stage['id']
        result = merge_contexts(result, await resolve_context(hints, classes, stages))
    return result


async def package_suggestions(task, user_id, generated, initial):
    classes, stages = await class_options(), await stage_options()
    supplied = await resolve_context(initial, classes, stages)
    inferred = await resolve_context(generated, classes, stages)
    dialog = await dialog_context(task, user_id, classes, stages)
    return merge_contexts(supplied, inferred, dialog)
