class SecurityError(Exception):
    def __init__(self, code="FORBIDDEN", status=403, *, tenant_id=None, actor_id=None):
        self.code = code
        self.status = status
        self.tenant_id = tenant_id
        self.actor_id = actor_id
        super().__init__(code)
