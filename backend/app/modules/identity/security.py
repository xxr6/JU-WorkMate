import hashlib
import hmac
from datetime import timedelta
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import Settings
from app.core.errors import SecurityError

hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
DUMMY_HASH = hasher.hash("not-an-account-" + uuid4().hex)


def verify_password(password: str, encoded: str) -> bool:
    try:
        return hasher.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False


def digest(value: str, settings: Settings) -> str:
    return hmac.new(
        settings.jwt_secret.get_secret_value().encode(), value.encode(), hashlib.sha256
    ).hexdigest()


def access_token(settings: Settings, user_id, tenant_id, member_id, session_id, version, now):
    return jwt.encode(
        {
            "sub": str(user_id),
            "tid": str(tenant_id),
            "mid": str(member_id),
            "sid": str(session_id),
            "ver": version,
            "typ": "access",
            "jti": uuid4().hex,
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "iat": now,
            "nbf": now,
            "exp": now + timedelta(minutes=settings.access_token_minutes),
        },
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def decode_access(token: str, settings: Settings):
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={
                "require": [
                    "sub",
                    "tid",
                    "mid",
                    "sid",
                    "ver",
                    "typ",
                    "jti",
                    "iss",
                    "aud",
                    "iat",
                    "nbf",
                    "exp",
                ]
            },
        )
        if claims["typ"] != "access" or type(claims["ver"]) is not int or claims["ver"] < 1:
            raise ValueError
        for name in ("sub", "tid", "mid", "sid"):
            claims[name] = UUID(claims[name])
        return claims
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError):
        raise SecurityError("UNAUTHENTICATED", 401) from None
