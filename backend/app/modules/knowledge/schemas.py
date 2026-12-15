from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.modules.organization.schemas import Input


class UploadMetadata(Input):
    access_department_id: UUID | None = None
    include_descendants: bool = False
    external_processing_allowed: bool = False
    title: str = Field(min_length=1, max_length=300)
    owning_company_id: UUID
    owning_department_id: UUID | None = None
    classification: int = Field(default=0, ge=0, le=3)
    visibility: Literal["TENANT", "COMPANY", "DEPARTMENT", "TARGETED", "PRIVATE"] = "TENANT"
    effective_from: datetime | None = None
    effective_until: datetime | None = None

    @field_validator("effective_from", "effective_until")
    @classmethod
    def aware(cls, value):
        if value is not None and value.utcoffset() is None:
            raise ValueError("A timezone is required")
        return value

    @model_validator(mode="after")
    def interval(self):
        if (
            self.effective_from
            and self.effective_until
            and self.effective_until <= self.effective_from
        ):
            raise ValueError("Invalid effective interval")
        if (
            self.visibility == "DEPARTMENT"
            and self.owning_department_id is None
            and self.access_department_id is None
        ):
            raise ValueError("Department visibility requires an owning department")
        return self


class Decision(Input):
    reason: str = Field(default="", max_length=1000)


class Publish(Input):
    expected_current_version_id: UUID | None
    schedule_future: bool = False
