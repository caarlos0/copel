"""Exceptions raised by the library. The CLI turns them into an exit message."""


class CopelError(Exception):
    """Base class for every error the library raises on purpose."""


class CopelAPIError(CopelError):
    """Copel answered with an unexpected status or body. `status` is the HTTP
    status and `body` a leading slice of the response, when there is one."""

    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


class CopelAuthError(CopelError):
    """Login was refused (wrong CPF or password, or no credentials given)."""

    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body
