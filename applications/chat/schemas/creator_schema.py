from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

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
