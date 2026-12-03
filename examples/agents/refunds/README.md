# The refunds example agent

A small agent for trying agent runs. It looks up an order and can issue a refund. **Nothing it
does is real.** The orders are a fixed table in [tools.py](tools.py), and a refund is a line in a
list in memory. Read [docs/AGENTS.md](../../../docs/AGENTS.md) first.

| File | What it is |
|---|---|
| [tools.py](tools.py) | Two tools. `lookup_order` only reads. `issue_refund` is a write, and carries an id so that sending the same refund twice cannot refund twice |
| [policy/refunds.rego](policy/refunds.rego) | A refund goes ahead if what the order has been refunded in all, with this one, is up to `auto_refund_limit`. Up to `max_refund` it waits for a person, and more is refused. The refunds may never add up to more than the order. Anything else is refused. Judging the total, not each call, is what stops many small refunds from getting around the limits |
| [sanvaya.yaml](sanvaya.yaml) | The settings. The limits are 50 and 500 |

## Run it

You need a model server that can call tools, on this machine, for example Ollama. Nothing in
this repository has been tried against a real model. Put its model name in `sanvaya.yaml`, then:

```bash
uv run sanvaya check --config examples/agents/refunds/sanvaya.yaml
uv run sanvaya up --config examples/agents/refunds/sanvaya.yaml
```

In another terminal:

```bash
curl http://127.0.0.1:8080/v1/agent-runs -H "Content-Type: application/json" \
  -d '{"agent": "refunds", "goal": "Refund 120 on order A-1002."}'
```

A refund of 120 is above 50, so the run stops with `approval_pending`. As a person, in a terminal:

```bash
uv run sanvaya approvals list --config examples/agents/refunds/sanvaya.yaml
uv run sanvaya approvals approve <approval-id> --config examples/agents/refunds/sanvaya.yaml
```

Then resume the run, and read what it recorded:

```bash
curl -X POST http://127.0.0.1:8080/v1/agent-runs/<run-id>/resume \
  -H "Content-Type: application/json" -d '{}'
uv run sanvaya passport list --config examples/agents/refunds/sanvaya.yaml
uv run sanvaya passport verify <run-id> --config examples/agents/refunds/sanvaya.yaml
uv run sanvaya passport replay <run-id> --config examples/agents/refunds/sanvaya.yaml
```

The tests run this same agent, with the same files, against a simulated model.
