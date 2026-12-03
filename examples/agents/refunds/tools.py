"""The tools of the refunds example agent. Nothing here touches a real system.

Orders are a fixed table, and a refund is a line in a list in memory. The tools show what a
real agent's tools declare: what each one needs, whether it only reads or can change things,
and the facts that the policy decides on. Keelgate runs them only through its tool gate, after
the grant, the policy and, where the policy asks, a person.
"""

from datetime import UTC, datetime

from keelgate.tools import SideEffect, ToolRegistry, tool
from pydantic import BaseModel, Field

# The orders as of this moment. An agent that is asked about an earlier date does not see them.
PUBLISHED = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
ORDERS = {
    "A-1001": {"customer": "Casey", "total": 40.0},
    "A-1002": {"customer": "Robin", "total": 180.0},
}
# The refunds "issued". The list is lost when the server stops. It is shared by every caller:
# a real tool would keep this per customer account, in the system that holds the orders.
PAPER_REFUNDS: list[dict[str, object]] = []


def already_refunded(order_id: str) -> float:
    return sum(float(r["amount"]) for r in PAPER_REFUNDS if r["order_id"] == order_id)  # type: ignore[arg-type]


def refund_facts(args: "RefundIn") -> dict[str, object]:
    """What the policy decides on. The policy sees the refunds already made for the order, so
    that many small refunds do not add up to a large one that nobody was asked about."""
    order = ORDERS.get(args.order_id)
    return {
        "order_id": args.order_id,
        "amount": args.amount,
        "already_refunded": already_refunded(args.order_id),
        "order_total": None if order is None else float(order["total"]),
    }


class LookupIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)


class LookupOut(BaseModel):
    order_id: str
    customer: str
    total: float
    published_at: datetime


class RefundIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    amount: float = Field(gt=0, allow_inf_nan=False)
    # Sending the same refund twice must not refund twice. The tool gate uses this to see that.
    refund_id: str = Field(min_length=1, max_length=64)


class RefundOut(BaseModel):
    refund_id: str
    status: str


@tool(capability="orders:read", side_effect=SideEffect.READ)
def lookup_order(args: LookupIn) -> LookupOut:
    """Look up an order: its customer and total."""
    order = ORDERS.get(args.order_id)
    if order is None:
        raise KeyError("no such order")
    return LookupOut(
        order_id=args.order_id,
        customer=str(order["customer"]),
        total=float(order["total"]),
        published_at=PUBLISHED,
    )


@tool(
    capability="refunds:paper_issue",
    side_effect=SideEffect.WRITE,
    idempotency_key=lambda a: a.refund_id,
    # What the policy reads as input.resource.
    resource=refund_facts,
)
def issue_refund(args: RefundIn) -> RefundOut:
    """Issue a refund for an order. In this example it is a note in a list, nothing more."""
    order = ORDERS.get(args.order_id)
    if order is None or already_refunded(args.order_id) + args.amount > float(order["total"]):
        # Checked again here, as the tool runs, because the policy decided on earlier facts.
        raise ValueError("the refunds for this order would be more than its total")
    PAPER_REFUNDS.append(args.model_dump())
    return RefundOut(refund_id=args.refund_id, status="paper refund recorded")


def build_tools() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(lookup_order)
    registry.register(issue_refund)
    return registry
