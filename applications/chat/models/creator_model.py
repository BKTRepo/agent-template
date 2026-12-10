"""Creator records survive chat cleanup; trace task IDs deliberately do not cascade."""
import uuid
from tortoise import fields, models


def record_id():
    return uuid.uuid4().hex


class ChatUserQuestion(models.Model):
    id = fields.CharField(max_length=32, pk=True, default=record_id)
    task_id = fields.BigIntField(index=True)
    user_id = fields.BigIntField(index=True)
    tool_use_id = fields.CharField(max_length=128)
    questions = fields.JSONField()
    answers = fields.JSONField(null=True)
    attachment_refs = fields.JSONField(null=True)
    status = fields.CharField(max_length=16, default="pending")
    execution_epoch = fields.IntField(default=0)
    created_at = fields.DatetimeField(auto_now_add=True)
    submitted_at = fields.DatetimeField(null=True)
    delivered_at = fields.DatetimeField(null=True)
    expires_at = fields.DatetimeField()

    class Meta:
        table = "chat_user_questions"
        unique_together = (("task_id", "tool_use_id"),)


class SkillCreatorPackage(models.Model):
    id = fields.CharField(max_length=32, pk=True, default=record_id)
    owner_user_id = fields.BigIntField(index=True)
    source_task_id = fields.BigIntField(index=True)
    purpose = fields.CharField(max_length=16, default="create")
    storage_key = fields.CharField(max_length=512)
    sha256 = fields.CharField(max_length=64)
    manifest = fields.JSONField()
    parsed_metadata = fields.JSONField()
    suggested_context = fields.JSONField(null=True)
    validation_result = fields.JSONField(null=True)
    import_batch_id = fields.CharField(max_length=32, null=True)
    import_item_id = fields.CharField(max_length=32, null=True)
    imported_skill_id = fields.IntField(null=True)
    imported_version_id = fields.IntField(null=True)
    status = fields.CharField(max_length=16, default="ready")
    created_at = fields.DatetimeField(auto_now_add=True)

    class Meta:
        table = "skill_creator_packages"
        unique_together = (("source_task_id", "sha256"),)
