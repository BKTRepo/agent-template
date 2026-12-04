from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

RecordId = str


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


class OptimizeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    client_request_id: str = Field(pattern=r"^[A-Za-z0-9-]{16,64}$")
    direction_ids: list[str] | None = Field(default=None, max_length=100)
    additional_request: str = Field(default="", max_length=10000)


class OptimizationApply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    optimization_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class ReportFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(min_length=1, max_length=64)
    priority: Literal["P0", "P1", "P2", "P3"]
    title: str = Field(min_length=1, max_length=500)
    detail: str = Field(default="", max_length=30000)
    issue_ids: list[str] = Field(default_factory=list, max_length=100)


class ReportDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=80)
    score: float | None = Field(default=None, ge=0, le=100)
    verdict: Literal["pass", "fail", "not_verifiable", "not_applicable"]
    evidence: list[str] = Field(min_length=1, max_length=100)


class EvaluationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evaluation_level: Literal["structural", "executed"]
    summary: str = Field(min_length=1, max_length=10000)
    dimensions: list[ReportDimension] = Field(min_length=1, max_length=20)
    issues: list[ReportFinding | str] = Field(default_factory=list, max_length=100)
    suggestions: list[ReportFinding | str] = Field(default_factory=list, max_length=100)
    limitations: list[str] = Field(default_factory=list, max_length=100)
    critical_failures: list[str] = Field(default_factory=list, max_length=100)
    test_cases: list[dict] = Field(default_factory=list, max_length=200)
    evidence_files: list[str] = Field(default_factory=list, max_length=200)


class OptimizationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=1, max_length=10000)
    changes: list[ReportFinding] = Field(default_factory=list, max_length=100)
    limitations: list[str] = Field(default_factory=list, max_length=100)
    regression_results: list[dict[str, str]] = Field(default_factory=list, max_length=200)
