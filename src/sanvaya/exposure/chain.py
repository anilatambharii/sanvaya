"""Put what happens to exposure approvals into the audit chain.

This is in addition to the plain exposure log. It needs a store to be configured, because
that is what says where the chain is.
"""

from sanvaya._brand import SLUG
from sanvaya.audit import SERVER_TENANT, AuditChain
from sanvaya.exposure.approval import Approval

APPROVED = "exposure.approved"
NOT_SAVED = "exposure.approval_not_saved"
REVOKED = "exposure.revoked"
SERVER_STARTED = "exposure.server_started"
SERVER_STOPPED = "exposure.server_stopped"


def record_in_chain(
    chain: AuditChain,
    event: str,
    approval: Approval | None,
    *,
    by: str | None = None,
    detail: str = "",
) -> None:
    """Append one entry, or raise ``StoreError``. ``by`` is whoever caused the event."""
    payload: dict[str, str | None] = {"detail": detail, "approval_id": None}
    if approval is not None:
        payload |= {
            "approval_id": approval.approval_id,
            "method": approval.method,
            "fingerprint": approval.fingerprint,
            "approved_by": approval.approved_by,
            "os_user": approval.os_user,
            "approved_at": approval.approved_at.isoformat(),
            "expires_at": approval.expires_at.isoformat(),
        }
    chain.append(SERVER_TENANT, event, by or SLUG, payload)
