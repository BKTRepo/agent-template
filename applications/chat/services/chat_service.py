"""会话权限、资源选择与清空的共享业务规则。"""

from fastapi import HTTPException
from tortoise.expressions import RawSQL
from tortoise.fields import DatetimeField
from tortoise.transactions import in_transaction

from applications.chat.models.chat_model import ChatCleanup, ChatConversation, ChatMessage, ChatTask
from applications.chat.services.history_files import delete_history_for_cleanup
from applications.knowledge_base.services.platform_service import KnowledgeError, KnowledgeService
from applications.wrq.agent.services.developer_skill_crud import DeveloperError
from applications.wrq.agent.services.skill_catalog_service import SkillCatalogService
from configure import LOGGER

_ACTIVITY_TIME_FIELD = DatetimeField()


def with_conversation_activity(query):
    """Use the latest message of the visible generation, including for existing conversations."""
    # The conversation/generation/id index supports this lookup without scanning the message history.
    return query.annotate(activity_time=RawSQL('''COALESCE((
        SELECT cm.created_time FROM chat_messages AS cm
        WHERE cm.conversation_id = chat_conversations.id AND cm.generation = chat_conversations.generation
        ORDER BY cm.id DESC LIMIT 1
    ), chat_conversations.created_time)'''))


async def require_conversation(conversation_id, user_id, *, connection=None):
    query = ChatConversation.filter(id=conversation_id, user_id=user_id, state=0)
    if connection is not None:
        query = query.using_db(connection).select_for_update()
    conversation = await query.first()
    if not conversation:
        raise HTTPException(404, "会话不存在或无权访问")
    return conversation


async def validate_resources(user, skills, knowledge_bases):
    skills = list(dict.fromkeys(skills))
    knowledge_bases = list(dict.fromkeys(knowledge_bases))
    if any(value <= 0 for value in skills + knowledge_bases):
        raise HTTPException(400, "技能和知识库编号必须为正整数")
    try:
        for skill_id in skills:
            await SkillCatalogService().published(skill_id, online=True)
        for kb_id in knowledge_bases:
            await KnowledgeService().require(kb_id, user)
    except DeveloperError as exc:
        raise HTTPException(getattr(exc, "status_code", 400), str(exc)) from exc
    except KnowledgeError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    return skills, knowledge_bases


async def clear_conversation(conversation_id, user_id, *, delete=False):
    async with in_transaction() as conn:
        conversation = await require_conversation(conversation_id, user_id, connection=conn)
        generation = conversation.generation
        from applications.chat.services.task_diagnostics import record_event
        affected = await ChatTask.filter(conversation_id=conversation.id, generation=generation,
            status__in=['pending', 'running', 'waiting_input', 'recovering']).using_db(conn).values_list('id', flat=True)
        for task_id in affected:
            record_event(task_id, 'conversation_clear_requested', user_id=user_id,
                         conversation_id=conversation.id, generation=generation, delete=delete)
        cleanup, _ = await ChatCleanup.get_or_create(conversation_id=conversation.id, generation=generation, using_db=conn)
        await ChatTask.filter(conversation_id=conversation.id, generation=generation,
                              status="pending").using_db(conn).update(status="cancelled")
        # 运行中的容器需退出后才能清理目录；执行器负责把 cancelling 更新为 cancelled。
        await ChatTask.filter(conversation_id=conversation.id, generation=generation,
                              status__in=["running", "waiting_input"]).using_db(conn).update(status="cancelling")
        await ChatMessage.filter(conversation_id=conversation.id, generation=generation,
                                 unread=True).using_db(conn).update(unread=False)
        conversation.generation += 1
        from applications.chat.models.creator_model import ChatUserQuestion
        task_ids = await ChatTask.filter(conversation_id=conversation.id, generation=generation).using_db(conn).values_list("id", flat=True)
        await ChatUserQuestion.filter(task_id__in=task_ids, status__in=["pending", "submitted"]).using_db(conn).update(status="cancelled")
        conversation.system_skills = []
        conversation.workflow_context = None
        conversation.skills = []
        conversation.knowledge_bases = []
        conversation.model = None
        conversation.summary_message_id = None
        if delete:
            conversation.state = 1
            conversation.favorite = False
        await conversation.save(using_db=conn)
    if delete:
        try:
            await delete_history_for_cleanup(cleanup)
        except Exception:
            LOGGER.exception('会话已删除，历史文件由清理任务重试: conversation_id={}, cleanup_id={}',
                             conversation.id, cleanup.id)
    return conversation


async def conversation_data(conversation):
    unread = await ChatMessage.filter(conversation_id=conversation.id, generation=conversation.generation,
                                      role="assistant", unread=True).count()
    activity_time = getattr(conversation, 'activity_time', None)
    if activity_time is None:
        times = await with_conversation_activity(ChatConversation.filter(id=conversation.id)).values_list('activity_time', flat=True)
        activity_time = times[0] if times else conversation.created_time
    return {"id": conversation.id, "title": conversation.title, "favorite": conversation.favorite,
            "generation": conversation.generation, "skills": conversation.skills,
            "system_skills": conversation.system_skills or [], "workflow_context": conversation.workflow_context,
            "knowledge_bases": conversation.knowledge_bases, "model": conversation.model,
            "unread_count": unread, "created_time": conversation.created_time,
            "updated_time": conversation.updated_time, "activity_time": _ACTIVITY_TIME_FIELD.to_python_value(activity_time)}
