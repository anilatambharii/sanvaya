"""Nothing is reachable beyond this machine until a person has approved it.

An approval is a local file. It guards against accidents and unattended scripts. It is not
proof of a person: a program running as the same user could write the same file.
"""

from sanvaya.exposure.approval import (
    MAX_LIFETIME,
    MAX_STATEMENT_LENGTH,
    Approval,
    new_approval,
)
from sanvaya.exposure.chain import (
    APPROVED,
    NOT_SAVED,
    REVOKED,
    SERVER_STARTED,
    SERVER_STOPPED,
    record_in_chain,
)
from sanvaya.exposure.errors import ExposureError
from sanvaya.exposure.guard import ExposureGuard, utc_now
from sanvaya.exposure.store import ApprovalStore, Verdict
from sanvaya.exposure.surface import Surface, listen_address, needs_approval, surface_of

__all__ = [
    "APPROVED",
    "MAX_LIFETIME",
    "MAX_STATEMENT_LENGTH",
    "NOT_SAVED",
    "REVOKED",
    "SERVER_STARTED",
    "SERVER_STOPPED",
    "Approval",
    "ApprovalStore",
    "ExposureError",
    "ExposureGuard",
    "Surface",
    "Verdict",
    "listen_address",
    "needs_approval",
    "new_approval",
    "record_in_chain",
    "surface_of",
    "utc_now",
]
