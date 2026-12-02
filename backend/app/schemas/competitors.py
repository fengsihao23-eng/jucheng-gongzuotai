"""Common fields used by the tender and operations competitor forms."""
from datetime import date
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

from app.core.response import bad_request

CompetitorName = Annotated[str, StringConstraints(min_length=1, max_length=128)]
CompetitorUpdateText = Annotated[str, StringConstraints(max_length=6000)]


class CompetitorFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    school_name: Annotated[str, StringConstraints(max_length=128)] = ""
    signed_on: date | None = None
    expires_on: date | None = None

    @field_validator("school_name", mode="before")
    @classmethod
    def blank_school(cls, value):
        return "" if value is None else value


def validate_competitor_dates(fields, existing=None):
    signed = fields.get("signed_on", getattr(existing, "signed_on", None))
    expires = fields.get("expires_on", getattr(existing, "expires_on", None))
    if signed and expires and expires < signed:
        raise bad_request("到期时间不能早于签订合同时间")
