from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, model_validator
from typing import Annotated

from src.constants.workflow import Decision

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Request):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Import(Request):
    name: Name
    csv: Annotated[str, StringConstraints(min_length=1, max_length=1_000_000)]


class RunRequest(Request):
    dataset_id: Annotated[str, StringConstraints(min_length=36, max_length=36)]
    label: Name
    parameter: FiniteFloat
    supplement_quota: Annotated[int | None, Field(ge=0, le=60)] = None


class Measurement(Request):
    sample_id: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    field: Annotated[str, StringConstraints(min_length=1, max_length=32)]
    value: FiniteFloat | None = None
    lo: FiniteFloat | None = None
    hi: FiniteFloat | None = None

    @model_validator(mode="after")
    def _require_reading(self):
        if self.value is None and (self.lo is None or self.hi is None):
            raise ValueError("实测回传需要 value，或同时提供 lo 与 hi。")
        if self.lo is not None and self.hi is not None and self.lo > self.hi:
            raise ValueError("实测区间下界不能大于上界。")
        return self


class FeedbackRequest(Request):
    measurements: Annotated[list[Measurement], Field(min_length=1, max_length=500)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1000)] = ""


class ReviewRequest(Request):
    decision: Decision
    samples: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=120)]], Field(max_length=500)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1000)]
