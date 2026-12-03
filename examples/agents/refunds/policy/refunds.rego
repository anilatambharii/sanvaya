# refunds: the policy of the refunds example agent.
#
# It follows the rules of Keelgate's shipped packs:
#   1. conditions are stated positively, and a deny rule is "not <positive rule>", because in
#      Rego a comparison with a missing value does not fire and would let an action through;
#   2. reasons never repeat text that the model wrote;
#   3. whatever is not allowed is refused.
#
# Keelgate asks a policy about tools that can change things (PROPOSE and WRITE). A tool that
# only reads needs a grant and nothing more, so it never reaches this file.
#
# Input, built by Keelgate and never by the model:
#   input.action    {tool, side_effect, capability, args}
#   input.resource  {order_id, amount, already_refunded, order_total}, from the validated
#                   arguments of the tool and the refunds made so far. The limits apply to the
#                   amount of this refund plus what was already refunded for the order
#   input.context   {as_of, execution_mode, limits}: as_of is the server's clock, and the rest
#                   come from the settings of the agent

# METADATA
# title: refunds
# description: Small refunds go ahead, larger ones wait for a person, the largest are refused. The amounts are totals for the order, so splitting a refund does not get around the limits.
package sanvaya_example.refunds

import rego.v1

modes := {"paper", "simulation"}

default decision := {
	"effect": "DENY",
	"reasons": ["no rule allows this action"],
	"approval_tier": null,
}

decision := {
	"effect": "DENY",
	"reasons": sort(deny),
	"approval_tier": null,
} if {
	count(deny) > 0
}

decision := {
	"effect": "REQUIRE_APPROVAL",
	"reasons": ["the refund is above the limit that needs no approval"],
	"approval_tier": "ONE_CLICK",
} if {
	count(deny) == 0
	total_after > input.context.limits.auto_refund_limit
}

decision := {
	"effect": "ALLOW",
	"reasons": ["the refund is within the limit that needs no approval"],
	"approval_tier": null,
} if {
	count(deny) == 0
	total_after <= input.context.limits.auto_refund_limit
}

# The only action this pack understands.
shape_ok if {
	input.action.capability == "refunds:paper_issue"
	input.action.side_effect == "WRITE"
}

mode_ok if input.context.execution_mode in modes

limits_ok if {
	limits := input.context.limits
	is_number(limits.auto_refund_limit)
	is_number(limits.max_refund)
	limits.auto_refund_limit >= 0
	limits.max_refund >= limits.auto_refund_limit
}

# What this order has been refunded, with this refund. A fact that is left out counts as none.
already := object.get(input.resource, "already_refunded", 0)

total_after := input.resource.amount + already

already_ok if {
	is_number(already)
	already >= 0
}

# The order's total is optional. If it is given, the refunds may not add up to more than it.
order_total := object.get(input.resource, "order_total", null)

within_order if order_total == null

within_order if {
	is_number(order_total)
	total_after <= order_total
}

amount_ok if {
	is_number(input.resource.amount)
	input.resource.amount > 0
}

deny contains "this action is not allowed by the refunds policy" if not shape_ok

deny contains "live execution is forbidden: the mode must be paper or simulation" if not mode_ok

deny contains "the refund limits are missing or malformed" if not limits_ok

deny contains "the amount must be a positive number" if not amount_ok

deny contains "the refunds already made are not a valid amount" if not already_ok

deny contains "the refunds for this order would be more than its total" if {
	amount_ok
	already_ok
	not within_order
}

deny contains "the refund is above the largest that may be issued" if {
	limits_ok
	amount_ok
	already_ok
	total_after > input.context.limits.max_refund
}
