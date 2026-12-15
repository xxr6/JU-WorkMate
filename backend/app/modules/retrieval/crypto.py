import hashlib
import hmac

from cryptography.fernet import Fernet, InvalidToken

from app.core.errors import SecurityError


class EvidenceCipher:
    def __init__(self, settings):
        try:
            if settings.audit_encryption_key is None:
                raise ValueError
            self.key = settings.audit_encryption_key.get_secret_value().encode()
            self.cipher = Fernet(self.key)
        except (ValueError, TypeError):
            raise SecurityError("AUDIT_ENCRYPTION_UNAVAILABLE", 503) from None

    def encrypt(self, text):
        return self.cipher.encrypt(text.encode())

    def decrypt(self, value):
        try:
            return self.cipher.decrypt(value).decode()
        except (InvalidToken, ValueError):
            raise SecurityError("AUDIT_EVIDENCE_UNAVAILABLE", 503) from None

    def digest(self, text):
        return hmac.new(self.key, text.encode(), hashlib.sha256).hexdigest()
