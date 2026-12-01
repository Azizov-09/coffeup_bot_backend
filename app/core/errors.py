from typing import Any


class DomainError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, **details: Any):
        self.code = code
        self.message = message
        self.status = status
        self.details = details
        super().__init__(message)


def require(condition: bool, code: str, message: str, status: int = 400) -> None:
    if not condition:
        raise DomainError(code, message, status)
