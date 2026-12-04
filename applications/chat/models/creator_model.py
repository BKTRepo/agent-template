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


class SkillEvaluationReport(models.Model):
    id = fields.CharField(max_length=32, pk=True, default=record_id)
    owner_user_id = fields.BigIntField(index=True)
    skill_id = fields.IntField(index=True)
    skill_version_id = fields.IntField()
    skill_revision = fields.IntField()
    version_label = fields.CharField(max_length=32, null=True)
    source_task_id = fields.BigIntField(unique=True)
    snapshot_key = fields.CharField(max_length=512)
    manifest_hash = fields.CharField(max_length=64)
    # Legacy presentation columns remain nullable for non-destructive upgrades.
    # New report content (including scores/summaries) is written only to files.
    class_snapshot = fields.JSONField(null=True)
    creator_version = fields.CharField(max_length=64)
    model = fields.CharField(max_length=128, null=True)
    scorecard_snapshot = fields.JSONField(null=True)
    evaluation_level = fields.CharField(max_length=24, null=True)
    score = fields.DecimalField(max_digits=5, decimal_places=2, null=True)
    verdict = fields.CharField(max_length=24, null=True)
    summary = fields.TextField(null=True)
    report_key = fields.CharField(max_length=512)
    report_hash = fields.CharField(max_length=64)
    schema_version = fields.CharField(max_length=16, default="1")
    created_at = fields.DatetimeField(auto_now_add=True)

    class Meta:
        table = "skill_evaluation_reports"
        indexes = (("owner_user_id", "skill_id", "created_at"),)


class SkillOptimizationRecord(models.Model):
    id = fields.CharField(max_length=32, pk=True, default=record_id)
    owner_user_id = fields.BigIntField(index=True)
    report_id = fields.CharField(max_length=32, index=True)
    skill_id = fields.IntField()
    base_version_id = fields.IntField()
    base_revision = fields.IntField()
    task_id = fields.BigIntField(null=True, unique=True)
    conversation_id = fields.CharField(max_length=64, null=True)
    report_key = fields.CharField(max_length=512, null=True)
    report_hash = fields.CharField(max_length=64, null=True)
    context_key = fields.CharField(max_length=512, null=True)
    context_hash = fields.CharField(max_length=64, null=True)
    package_id = fields.CharField(max_length=32, null=True)
    change_summary = fields.TextField(default="")
    applied_version_id = fields.IntField(null=True)
    applied_revision = fields.IntField(null=True)
    status = fields.CharField(max_length=16, default="pending")
    client_request_id = fields.CharField(max_length=64)
    created_at = fields.DatetimeField(auto_now_add=True)
    applied_at = fields.DatetimeField(null=True)

    class Meta:
        table = "skill_optimization_records"
        unique_together = (("owner_user_id", "client_request_id"),)
