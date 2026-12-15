from datetime import datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.modules.authorization.policy import AbacRules
from app.modules.identity.security import hasher, verify_password
from app.modules.organization.schemas import Assignment, Binding, Grant


def test_argon2_verification_and_unusable_hash():
    encoded = hasher.hash("isolated-unit-test-password")
    assert encoded.startswith("$argon2id$")
    assert verify_password("isolated-unit-test-password", encoded)
    assert not verify_password("wrong-password", encoded)
    assert not verify_password("any", "malformed-hash")


@pytest.mark.parametrize(
    "rule", [{"exec": "x"}, {"allowed_regions": "cn"}, {"required_position_ids": ["not-a-uuid"]}]
)
def test_abac_dsl_rejects_unknown_operators_and_invalid_types(rule):
    with pytest.raises(ValidationError):
        AbacRules.model_validate(rule)


def test_acl_subject_scope_and_assignment_timezone_are_unambiguous():
    with pytest.raises(ValidationError):
        Grant(effect="ALLOW", member_id=uuid4(), company_id=uuid4())
    with pytest.raises(ValidationError):
        Binding(member_id=uuid4(), role_id=uuid4(), scope_type="TENANT", company_id=uuid4())
    with pytest.raises(ValidationError):
        Assignment(
            member_id=uuid4(),
            company_id=uuid4(),
            department_id=uuid4(),
            starts_at=datetime(2026, 12, 15),
        )
