from uuid import UUID

from pydantic import Field

from app.modules.organization.schemas import Input


class Search(Input):
    query: str = Field(min_length=1, max_length=2000)
    kb_ids: list[UUID] = Field(default_factory=list, max_length=20)
    top_k: int = Field(default=6, ge=1, le=12)
    use_external: bool = False
    query_classification: int = Field(default=3, ge=0, le=3)


class Chat(Search):
    conversation_id: UUID | None = None


class ModelPolicy(Input):
    enabled: bool = False
    providers: list[str] = Field(default_factory=list, max_length=2)
    regions: list[str] = Field(default_factory=list, max_length=30)
    max_classification: int = Field(default=0, ge=0, le=3)
