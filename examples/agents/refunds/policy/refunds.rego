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
#   input.resource  {order_id, amount}, from the validated arguments of the tool
#   input.context   {as_of, execution_mode, limits}: as_of is the server's clock, and the rest
#                   come from the settings of the agent

# METADATA
# title: refunds
# description: Small refunds go ahead, larger ones wait for a person, the largest are refused.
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
	input.resource.amount > input.context.limits.auto_refund_limit
}

decision := {
	"effect": "ALLOW",
	"reasons": ["the refund is within the limit that needs no approval"],
	"approval_tier": null,
} if {
	count(deny) == 0
	input.resource.amount <= input.context.limits.auto_refund_limit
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

amount_ok if {
	is_number(input.resource.amount)
	input.resource.amount > 0
}

deny contains "this action is not allowed by the refunds policy" if not shape_ok

deny contains "live execution is forbidden: the mode must be paper or simulation" if not mode_ok

deny contains "the refund limits are missing or malformed" if not limits_ok

deny contains "the amount must be a positive number" if not amount_ok

deny contains "the refund is above the largest that may be issued" if {
	limits_ok
	amount_ok
	input.resource.amount > input.context.limits.max_refund
}
