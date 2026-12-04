"""Allowlisted database error metadata: never stringify database exceptions."""
import errno
import re


def error_metadata(exc: BaseException) -> str:
    pending = [exc]
    seen: set[int] = set()
    errors = []
    while pending:
        current = pending.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        errors.append(current)
        pending.extend(item for item in (
            getattr(current, "orig", None), current.__cause__, current.__context__
        ) if isinstance(item, BaseException))
    sqlstate = next((value for item in errors if isinstance(
        value := getattr(item, "sqlstate", None) or getattr(item, "pgcode", None), str
    ) and re.fullmatch(r"[0-9A-Z]{5}", value)), None)
    os_error = next((item for item in errors if isinstance(item, OSError)), None)
    number = os_error.errno if os_error and isinstance(os_error.errno, int) else None
    if sqlstate:
        category = "postgresql-permission" if sqlstate == "42501" else "postgresql"
    elif os_error and os_error.filename:
        category = "local-filesystem"
    elif number in {errno.EACCES, errno.EPERM}:
        category = "os-permission"  # A socket denial is not a PostgreSQL GRANT failure.
    elif os_error or any(isinstance(item, TimeoutError) for item in errors):
        category = "network-or-os"
    else:
        category = "configuration-or-client"
    kind = type(errors[-1]).__name__
    kind = kind if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", kind) else "Exception"
    return f"category={category} exception={kind} errno={number} sqlstate={sqlstate}"
