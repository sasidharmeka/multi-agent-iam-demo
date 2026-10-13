from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

OWNER = "sasi02.meka@gmail.com"


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    category: str = Field(max_length=60)
    question: str = Field(min_length=1, max_length=2000)
    setup_turns: list[str] = Field(default_factory=list, max_length=4)
    expected_steps: list[str] = Field(default_factory=list)
    expected_concepts: list[str] = Field(default_factory=list)
    reference_answer: str = Field(default="", max_length=6000)
    expected_facts: list[str] = Field(default_factory=list)
    expected_entity: str = ""
    expect_data: bool | None = None
    expect_denied: bool = False
    critical: bool = False
    # Principal overrides are never accepted from API callers.


class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suite: Literal["smoke", "benchmark"] = "smoke"
    judge: bool = False


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject", "needs_work"]
    correctness: int = Field(ge=1, le=5)
    groundedness: int = Field(ge=1, le=5)
    clarity: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=4000)


class JudgeScore(BaseModel):
    correctness: int = Field(ge=1, le=5)
    groundedness: int = Field(ge=1, le=5)
    coherence: int = Field(ge=1, le=5)
    fluency: int = Field(ge=1, le=5)
    rationale: str = Field(max_length=2000)
