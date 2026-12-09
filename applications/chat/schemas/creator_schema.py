from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from applications.conversation.services.artifact_documents import MAX_PARAGRAPHS, ParagraphEdit
from applications.conversation.services.artifact_formats import MAX_TEXT_LENGTH
from applications.conversation.services.artifact_spreadsheet import CellEdit


class CreatorFileRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    package_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    file_key: str = Field(min_length=1, max_length=255)
    package_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    base_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class CreatorSaveText(CreatorFileRevision):
    text: str = Field(max_length=MAX_TEXT_LENGTH)


class CreatorSaveWord(CreatorFileRevision):
    paragraphs: list[ParagraphEdit] = Field(min_length=1, max_length=MAX_PARAGRAPHS)


class CreatorSaveSheet(CreatorFileRevision):
    cells: list[CellEdit] = Field(min_length=1, max_length=5000)

class CreatorOpen(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["create"] = "create"
    skill_id: int | None = Field(default=None, gt=0, le=2147483647)
    suggested_context: dict = Field(default_factory=dict)


class QuestionAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    answers: dict[str, str | list[str]] = Field(default_factory=dict)
    response: str = Field(default="", max_length=10000)


class CreatorImport(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    package_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    name: str = Field(min_length=1, max_length=128)
    class_id: int = Field(gt=0, le=2147483647)
    application_paso: str = Field(min_length=1, max_length=100)
    test_stage_id: int = Field(gt=0)
