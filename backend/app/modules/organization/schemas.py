from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from app.modules.authorization.policy import AbacRules


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Login(Input):
    tenant_id: UUID
    login_name: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=1, max_length=1024)


class Refresh(Input):
    refresh_token: SecretStr = Field(min_length=1, max_length=512)


class Company(Input):
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=200)
    parent_id: UUID | None = None
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    data_region: str = Field(min_length=1, max_length=64)


class Department(Input):
    company_id: UUID
    parent_id: UUID | None = None
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=200)


class Position(Input):
    company_id: UUID
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=200)


class Move(Input):
    parent_id: UUID | None = None


class Member(Input):
    login_name: str = Field(pattern=r"^[a-z0-9_.@-]{3,128}$")
    password: SecretStr = Field(min_length=6, max_length=1024)
    clearance_level: int = Field(default=1, ge=0, le=3)
    allowed_regions: list[str] = Field(min_length=1, max_length=100)
    company_id: UUID | None = None
    department_id: UUID | None = None
    position_id: UUID | None = None
    role_ids: list[UUID] | None = Field(default=None, max_length=30)

    @model_validator(mode="after")
    def organization(self):
        if bool(self.company_id) != bool(self.department_id) or (
            self.position_id and not self.department_id
        ):
            raise ValueError("Company and department are required together")
        return self


class MemberUpdate(Input):
    status: Literal["ACTIVE", "DISABLED"]
    clearance_level: int = Field(ge=0, le=3)
    allowed_regions: list[str] = Field(min_length=1, max_length=100)
    company_id: UUID | None = None
    department_id: UUID | None = None
    position_id: UUID | None = None
    role_ids: list[UUID] | None = Field(default=None, max_length=30)

    @model_validator(mode="after")
    def organization(self):
        if bool(self.company_id) != bool(self.department_id):
            raise ValueError("Company and department are required together")
        return self


class Assignment(Input):
    member_id: UUID
    company_id: UUID
    department_id: UUID
    position_id: UUID | None = None
    is_primary: bool = False
    starts_at: datetime | None = None
    ends_at: datetime | None = None

    @field_validator("starts_at", "ends_at")
    @classmethod
    def aware(cls, value):
        if value is not None and value.utcoffset() is None:
            raise ValueError("A timezone is required")
        return value

    @model_validator(mode="after")
    def interval(self):
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValueError("Invalid interval")
        return self


class Role(Input):
    code: str = Field(pattern=r"^[a-z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=200)
    permissions: list[str] = Field(max_length=100)


class Binding(Input):
    member_id: UUID
    role_id: UUID
    scope_type: Literal["TENANT", "COMPANY", "DEPARTMENT", "KB"]
    company_id: UUID | None = None
    department_id: UUID | None = None
    kb_id: UUID | None = None
    include_descendants: bool = False

    @model_validator(mode="after")
    def scope(self):
        fields = {"COMPANY": self.company_id, "DEPARTMENT": self.department_id, "KB": self.kb_id}
        if self.scope_type == "TENANT":
            valid = not any(fields.values())
        else:
            valid = (
                fields[self.scope_type] is not None
                and sum(v is not None for v in fields.values()) == 1
            )
        if not valid:
            raise ValueError("Invalid scope")
        return self


class KnowledgeBase(Input):
    company_id: UUID
    name: str = Field(min_length=1, max_length=200)
    region: str = Field(min_length=1, max_length=64)
    classification_floor: int = Field(default=0, ge=0, le=3)
    visibility: Literal["LEGACY", "TENANT", "COMPANY", "DEPARTMENT"] = "LEGACY"
    access_department_id: UUID | None = None
    include_descendants: bool = False

    @model_validator(mode="after")
    def department(self):
        if (self.visibility == "DEPARTMENT") != bool(self.access_department_id):
            raise ValueError("Select exactly one target department for department sharing")
        return self


class Grant(Input):
    effect: Literal["ALLOW", "DENY"]
    action: str = "kb.read"
    member_id: UUID | None = None
    company_id: UUID | None = None
    department_id: UUID | None = None
    position_id: UUID | None = None
    role_id: UUID | None = None
    include_descendants: bool = False

    @model_validator(mode="after")
    def subject(self):
        if (
            sum(
                getattr(self, key) is not None
                for key in ("member_id", "company_id", "department_id", "position_id", "role_id")
            )
            != 1
        ):
            raise ValueError("Exactly one ACL subject is required")
        return self


class Check(Input):
    document_id: UUID
    action: Literal[
        "document.metadata",
        "document.read",
        "document.download",
        "document.history.read",
        "document.preview",
    ] = "document.read"


class VersionAccess(Input):
    access_department_id: UUID | None = None
    external_processing_allowed: bool = False
    classification: int = Field(ge=0, le=3)
    visibility: Literal["TENANT", "COMPANY", "DEPARTMENT", "TARGETED", "PRIVATE"]
    include_descendants: bool = False
    abac_rules: AbacRules = Field(default_factory=AbacRules)
    grants: list[Grant] = Field(default_factory=list, max_length=200)
