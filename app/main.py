"""FastAPI application for PV cleaning-verification accounting."""

from __future__ import annotations

import datetime as dt
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator, model_validator

from . import services
from .db import connect, init_db
from .errors import ConflictError, DomainError, NotFoundError


@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = connect()
    try:
        init_db(conn)
    finally:
        conn.close()
    yield


app = FastAPI(
    title="光伏清洗增发核算 API",
    version="1.0.0",
    description=(
        "登记试验组串、候选对照串与逐刻钟电量；按对照组大小枚举全部可比组，"
        "给出单位容量增发电量的上下界及达到边界的组串与刻钟；管理报告的重算与发布。"
        "日期一律为 UTC 日，刻钟索引 0..95（0 = 00:00-00:15 UTC）。"
    ),
    lifespan=lifespan,
)


@app.exception_handler(DomainError)
async def domain_error_handler(request: Request, exc: DomainError):
    status = 409 if isinstance(exc, ConflictError) else 400
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@app.exception_handler(NotFoundError)
async def not_found_handler(request: Request, exc: NotFoundError):
    return JSONResponse(status_code=404, content={"detail": f"not found: {exc}"})


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    errors = []
    for err in exc.errors():
        # Pydantic v2 puts a ValueError instance in ctx, which is not
        # JSON-serialisable; keep the human-readable message only.
        ctx = {k: str(v) for k, v in (err.get("ctx") or {}).items()}
        errors.append(
            {
                "loc": list(err.get("loc", [])),
                "msg": err.get("msg", ""),
                "type": err.get("type", ""),
                **({"ctx": ctx} if ctx else {}),
            }
        )
    return JSONResponse(status_code=422, content={"detail": errors})


def _iso_day(value: str) -> str:
    try:
        parsed = dt.date.fromisoformat(value)
    except ValueError:
        raise ValueError("must be an ISO date (YYYY-MM-DD)")
    if parsed.isoformat() != value:
        raise ValueError("must be a zero-padded ISO date (YYYY-MM-DD)")
    return value


class CandidateIn(BaseModel):
    string_id: str
    rated_kw: float


class TrialIn(BaseModel):
    trial_id: str
    test_string_id: str
    test_rated_kw: float
    before_date: str
    after_date: str
    group_size: int
    min_pairs: int
    candidates: list[CandidateIn]

    @field_validator("before_date", "after_date")
    @classmethod
    def check_day(cls, v: str) -> str:
        return _iso_day(v)

    @model_validator(mode="after")
    def check_shape(self) -> "TrialIn":
        if self.before_date >= self.after_date:
            raise ValueError("before_date must be strictly earlier than after_date")
        if not 1 <= len(self.candidates) <= 12:
            raise ValueError("candidates must hold between 1 and 12 strings")
        ids = [c.string_id.strip() for c in self.candidates]
        if any(not sid for sid in ids):
            raise ValueError("candidate string_id must be non-empty")
        if len(set(ids)) != len(ids):
            raise ValueError("candidate string_id values must be unique")
        if self.test_string_id.strip() in set(ids):
            raise ValueError("test_string_id cannot also be a candidate")
        return self


class ReadingIn(BaseModel):
    reading_date: str
    quarter_index: int
    energy_kwh: float

    @field_validator("reading_date")
    @classmethod
    def check_day(cls, v: str) -> str:
        return _iso_day(v)


class ReadingsIn(BaseModel):
    string_id: str
    readings: list[ReadingIn]


class CleaningIn(BaseModel):
    string_id: str
    cleaned_date: str

    @field_validator("cleaned_date")
    @classmethod
    def check_day(cls, v: str) -> str:
        return _iso_day(v)


class CleaningPatch(BaseModel):
    string_id: str | None = None
    cleaned_date: str | None = None

    @field_validator("cleaned_date")
    @classmethod
    def check_day(cls, v: str | None) -> str | None:
        return None if v is None else _iso_day(v)

    @model_validator(mode="after")
    def at_least_one(self) -> "CleaningPatch":
        if self.string_id is None and self.cleaned_date is None:
            raise ValueError("provide string_id and/or cleaned_date")
        return self


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/trials", status_code=201)
def post_trial(body: TrialIn) -> dict[str, Any]:
    return services.create_trial(body.model_dump())


@app.get("/trials/{trial_id}")
def get_trial(trial_id: str) -> dict[str, Any]:
    return services.get_trial(trial_id)


@app.post("/trials/{trial_id}/readings")
def post_readings(trial_id: str, body: ReadingsIn) -> dict[str, Any]:
    return services.submit_readings(
        trial_id, body.string_id, [r.model_dump() for r in body.readings]
    )


@app.post("/cleanings", status_code=201)
def post_cleaning(body: CleaningIn) -> dict[str, Any]:
    return services.register_cleaning(body.string_id, body.cleaned_date)


@app.delete("/cleanings/{cleaning_id}")
def delete_cleaning(cleaning_id: int) -> dict[str, Any]:
    return services.delete_cleaning(cleaning_id)


@app.patch("/cleanings/{cleaning_id}")
def patch_cleaning(cleaning_id: int, body: CleaningPatch) -> dict[str, Any]:
    return services.update_cleaning(
        cleaning_id, string_id=body.string_id, cleaned_date=body.cleaned_date
    )


@app.post("/trials/{trial_id}/reports", status_code=201)
def post_report(trial_id: str) -> dict[str, Any]:
    return services.create_report(trial_id)


@app.get("/trials/{trial_id}/reports")
def get_trial_reports(trial_id: str) -> list[dict[str, Any]]:
    return services.list_reports(trial_id)


@app.get("/reports/{report_id}")
def get_report(report_id: str) -> dict[str, Any]:
    return services.get_report(report_id)


@app.post("/reports/{report_id}/publish")
def publish(report_id: str) -> dict[str, Any]:
    return services.publish_report(report_id)


@app.post("/admin/seed-demo")
def seed_demo() -> dict[str, Any]:
    return services.seed_demo()
