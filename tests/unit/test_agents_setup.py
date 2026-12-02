"""Agent settings, loading, the example policy and the bridge to the model."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator
from keelgate.llm import FinishReason, LLMError, LLMRequest, Message, Role, ToolCall, ToolSchema
from keelgate.loop import StopReason
from keelgate.loop._engine import MAX_STORED_OUTPUT
from keelgate.policy import PolicyContext, RegoEngine
from keelgate.policy._types import PolicyAction, PolicyActor, PolicyInput

from agents import EXAMPLE, agent_config
from sanvaya.config import ConfigError, load_config
from sanvaya.config.agents import AgentConfig
from sanvaya.config.schema import render_schema
from sanvaya.harness import LoadError, load_agent
from sanvaya.harness.llm import chat_body, llm_response, sent_item_ids
from sanvaya.harness.loader import load_entry
from sanvaya.harness.recording import KEELGATE_OUTPUT_LIMIT
from sanvaya.harness.service import status_of, tenant_of
from support import WriteConfig

# ------------------------------------------------------------------------- settings


def problems_of(write_config: WriteConfig, tmp_path: Path, **changes: Any) -> str:
    data = agent_config(tmp_path)
    data.update(changes)
    with pytest.raises(ConfigError) as caught:
        load_config(write_config(data))
    return " ".join(caught.value.problems)


def agent_with(tmp_path: Path, **fields: Any) -> list[dict[str, Any]]:
    agent = agent_config(tmp_path)["agents"][0]
    agent.update(fields)
    return [agent]


def test_the_example_configuration_is_valid_and_fits_the_schema() -> None:
    path = EXAMPLE / "sanvaya.yaml"
    config = load_config(path)
    assert [a.name for a in config.agents] == ["refunds"]
    schema = json.loads(render_schema())
    Draft202012Validator(schema).validate(yaml.safe_load(path.read_text("utf-8")))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"route": "nowhere"}, "route that is not defined"),
        ({"verifier_route": "nowhere"}, "route that is not defined"),
        ({"capabilities": ["Orders:Read"]}, "capabilities"),
        ({"capabilities": ["orders:*"]}, "capabilities"),
        ({"capabilities": []}, "capabilities"),
        ({"capabilities": ["orders:read", "orders:read"]}, "listed twice"),
        ({"policy": {"query": "data.other.rule"}}, "needs a 'pack'"),
        ({"policy": {"query": "not a query", "pack": "x"}}, "query"),
        ({"stop": {"max_iterations": 0}}, "max_iterations"),
        ({"grant": {"ttl_seconds": 10}}, "ttl_seconds"),
        ({"grant": {"ttl_seconds": 10**6}}, "ttl_seconds"),
        ({"tools": "no entry point"}, "tools"),
        ({"approval_ttl_seconds": 1}, "approval_ttl_seconds"),
        ({"verifier_runs": "sometimes"}, "verifier_runs"),
        ({"verifier_runs": "final_answer"}, "needs a 'verifier_route'"),
        ({"surprise": True}, "surprise"),
    ],
)
def test_a_mistake_in_an_agent_is_reported_before_anything_starts(
    write_config: WriteConfig, tmp_path: Path, change: dict[str, Any], message: str
) -> None:
    assert message in problems_of(write_config, tmp_path, agents=agent_with(tmp_path, **change))


def test_agents_need_a_store_and_unique_names(write_config: WriteConfig, tmp_path: Path) -> None:
    data = agent_config(tmp_path)
    del data["store"]
    with pytest.raises(ConfigError, match="need 'store'"):
        load_config(write_config(data))
    twice = agent_with(tmp_path) * 2
    assert "must be unique" in problems_of(write_config, tmp_path, agents=twice)


def test_a_key_may_only_name_agents_that_exist_and_no_team_is_reserved(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    keys = agent_config(tmp_path)["client_keys"]
    keys[0]["agents"] = ["nobody"]
    assert "names an agent that is not defined" in problems_of(
        write_config, tmp_path, client_keys=keys
    )
    keys = agent_config(tmp_path)["client_keys"]
    keys[0]["team"] = "no-team"
    assert "reserved" in problems_of(write_config, tmp_path, client_keys=keys)


# ---------------------------------------------------------------------------- loading


def test_the_example_agent_loads_with_its_tools_and_policy(tmp_path: Path) -> None:
    config = AgentConfig.model_validate(agent_config(tmp_path)["agents"][0])
    parts = load_agent(config, tmp_path)
    assert {t.name: t.side_effect for t in parts.tools_allowed()} == {
        "issue_refund": "WRITE",
        "lookup_order": "READ",
    }
    assert parts.policy_used()[0].version.startswith("sha256:")
    # The same tools describe themselves the same way each time.
    assert parts.tools_allowed() == load_agent(config, tmp_path).tools_allowed()


def entry(tmp_path: Path, source: str, name: str = "build") -> str:
    path = tmp_path / "entry.py"
    path.write_text(source, "utf-8")
    return f"{path}:{name}"


def test_an_entry_point_is_a_file_or_a_module(tmp_path: Path) -> None:
    assert load_entry(entry(tmp_path, "def build():\n    return 3\n"), tmp_path)() == 3
    relative = "entry.py:build"
    assert load_entry(relative, tmp_path)() == 3
    assert load_entry("json:dumps", tmp_path) is json.dumps


@pytest.mark.parametrize(
    ("source", "name"),
    [
        ("def build():\n    return 3\n", "missing"),
        ("build = 4\n", "build"),
        ("raise RuntimeError('words that must not be repeated')\n", "build"),
        ("def build(:\n", "build"),
    ],
)
def test_an_entry_point_that_cannot_be_loaded_says_so_without_the_error_text(
    tmp_path: Path, source: str, name: str
) -> None:
    with pytest.raises(LoadError) as caught:
        load_entry(entry(tmp_path, source, name), tmp_path)
    assert "words that must not be repeated" not in str(caught.value)


def test_a_missing_file_or_module_is_a_load_error(tmp_path: Path) -> None:
    for spec in ("nothing.py:build", "no_such_module_anywhere:build"):
        with pytest.raises(LoadError):
            load_entry(spec, tmp_path)


def agent_over(tmp_path: Path, source: str, **fields: Any) -> AgentConfig:
    changes = {"tools": entry(tmp_path, source), **fields}
    return AgentConfig.model_validate(agent_with(tmp_path, **changes)[0])


TOOL = """
from keelgate.tools import SideEffect, ToolRegistry, tool
from pydantic import BaseModel

class In(BaseModel):
    x: str

class Out(BaseModel):
    y: str

@tool(capability="other:read", side_effect=SideEffect.READ)
def other(args: In) -> Out:
    return Out(y=args.x)

def build():
    registry = ToolRegistry()
    registry.register(other)
    return registry
"""


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (TOOL, "does not list"),
        ("def build():\n    return 'not a registry'\n", "ToolRegistry"),
        (
            "from keelgate.tools import ToolRegistry\ndef build():\n    return ToolRegistry()\n",
            "no tools",
        ),
    ],
)
def test_tools_the_agent_may_not_be_granted_are_a_start_up_error(
    tmp_path: Path, source: str, message: str
) -> None:
    with pytest.raises(LoadError, match=message):
        load_agent(agent_over(tmp_path, source), tmp_path)


def test_a_policy_that_is_missing_or_does_not_compile_is_a_start_up_error(tmp_path: Path) -> None:
    config = agent_config(tmp_path)["agents"][0]
    config["policy"]["pack"] = str(tmp_path / "nowhere")
    with pytest.raises(LoadError, match="policy could not be loaded"):
        load_agent(AgentConfig.model_validate(config), tmp_path)
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "broken.rego").write_text("package x\nthis is not rego {{{\n", "utf-8")
    config["policy"]["pack"] = str(broken)
    with pytest.raises(LoadError, match="policy could not be loaded"):
        load_agent(AgentConfig.model_validate(config), tmp_path)


def test_a_context_source_must_have_a_retrieve_method(tmp_path: Path) -> None:
    sources = tmp_path / "sources.py"
    sources.write_text("def build():\n    return object()\n", "utf-8")
    config = agent_config(tmp_path)["agents"][0]
    config["context_sources"] = [f"{sources}:build"]
    with pytest.raises(LoadError, match="context source"):
        load_agent(AgentConfig.model_validate(config), tmp_path)


# -------------------------------------------------------------------- the example policy


def decide(tool: str, side_effect: str, capability: str, **given: Any) -> str:
    limits = given.get("limits", {"auto_refund_limit": 50, "max_refund": 500})
    engine = RegoEngine(EXAMPLE / "policy", query="data.sanvaya_example.refunds.decision")
    policy_input = PolicyInput(
        action=PolicyAction(
            tool=tool,
            side_effect=side_effect,
            capability=capability,
            args={},  # type: ignore[arg-type]
        ),
        actor=PolicyActor(agent_id="refunds", tenant_id="t", grant_id="g"),
        resource=given.get("resource", {"order_id": "A", "amount": 10}),
        context=PolicyContext(
            as_of=given.get(
                "as_of",
                __import__("datetime").datetime(2026, 10, 5, tzinfo=__import__("datetime").UTC),
            ),
            execution_mode=given.get("mode", "paper"),
            limits=limits,
        ),
    )
    return asyncio.run(engine.decide(policy_input)).effect.value


@pytest.mark.parametrize(
    ("amount", "effect"),
    [
        (0.01, "ALLOW"),
        (50, "ALLOW"),
        (50.01, "REQUIRE_APPROVAL"),
        (500, "REQUIRE_APPROVAL"),
        (500.01, "DENY"),
        (0, "DENY"),
        (-5, "DENY"),
    ],
)
def test_the_example_policy_sorts_refunds_by_amount(amount: float, effect: str) -> None:
    resource = {"order_id": "A", "amount": amount}
    assert decide("issue_refund", "WRITE", "refunds:paper_issue", resource=resource) == effect


@pytest.mark.parametrize(
    "given",
    [
        {"mode": "live"},
        {"mode": ""},
        {"limits": {}},
        {"limits": {"auto_refund_limit": 50}},
        {"limits": {"auto_refund_limit": "50", "max_refund": 500}},
        {"limits": {"auto_refund_limit": 600, "max_refund": 500}},
        {"resource": {"order_id": "A"}},
        {"resource": {"order_id": "A", "amount": "10"}},
    ],
)
def test_the_example_policy_refuses_what_it_cannot_check(given: dict[str, Any]) -> None:
    assert decide("issue_refund", "WRITE", "refunds:paper_issue", **given) == "DENY"


def test_the_example_policy_allows_nothing_it_does_not_know() -> None:
    assert decide("issue_refund", "PROPOSE", "refunds:paper_issue") == "DENY"
    assert decide("delete_order", "WRITE", "orders:delete") == "DENY"
    assert decide("lookup_order", "READ", "orders:read") == "DENY"


# ---------------------------------------------------------------- the bridge to the model


def request(*messages: Message, **fields: Any) -> LLMRequest:
    return LLMRequest(model="whatever", messages=messages, **fields)


def test_a_request_to_the_model_is_sent_to_the_agents_route_not_the_one_it_names() -> None:
    body = chat_body(request(Message(role=Role.USER, content="hi"), max_tokens=77), "assistant")
    assert body == {
        "model": "assistant",
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 77,
    }


def test_tools_temperature_and_a_tool_conversation_are_sent_in_the_openai_shape() -> None:
    call = ToolCall(id="c1", name="lookup_order", arguments={"order_id": "A"})
    body = chat_body(
        request(
            Message(role=Role.ASSISTANT, tool_calls=(call,)),
            Message(role=Role.TOOL, content="{}", tool_call_id="c1"),
            tools=(ToolSchema(name="t", description="d", input_schema={"type": "object"}),),
            temperature=0.2,
        ),
        "assistant",
    )
    assert body["temperature"] == 0.2
    assert body["tools"] == [
        {
            "type": "function",
            "function": {"name": "t", "description": "d", "parameters": {"type": "object"}},
        }
    ]
    assistant, tool = body["messages"]
    assert assistant["tool_calls"][0]["function"] == {
        "name": "lookup_order",
        "arguments": '{"order_id": "A"}',
    }
    assert tool == {"role": "tool", "content": "{}", "tool_call_id": "c1"}


def answer(message: dict[str, Any], finish: Any = "stop", **extra: Any) -> dict[str, Any]:
    return {"choices": [{"message": message, "finish_reason": finish}], **extra}


def test_an_answer_is_read_as_text_or_as_tool_calls() -> None:
    text = llm_response(answer({"content": "Hello"}, model="m" * 500, id="i"), None)
    assert (text.text, text.tool_calls, text.finish_reason) == ("Hello", (), FinishReason.STOP)
    assert len(text.model) == 200
    calls = llm_response(
        answer(
            {
                "content": None,
                "tool_calls": [
                    {"id": "a", "function": {"name": "one", "arguments": '{"x": 1}'}},
                    {"function": {"name": "two", "arguments": {"y": 2}}},
                    {"id": "c", "function": {"name": "three", "arguments": "not json"}},
                    {"id": "d", "function": {"name": "four", "arguments": "[1, 2]"}},
                    {"id": "e", "function": {"name": 7, "arguments": "{}"}},
                    {"id": "f"},
                    "garbage",
                ],
            },
            "tool_calls",
        ),
        None,
    )
    assert calls.text == "" and calls.finish_reason is FinishReason.TOOL_CALLS
    assert [(c.id, c.name, c.arguments) for c in calls.tool_calls] == [
        ("a", "one", {"x": 1}),
        ("call_1", "two", {"y": 2}),
        ("c", "three", {}),
        ("d", "four", {}),
    ]


@pytest.mark.parametrize(
    "value",
    [{}, {"choices": []}, {"choices": "x"}, {"choices": [3]}, {"choices": [{"message": 4}]}],
)
def test_an_answer_that_is_not_one_is_an_llm_error(value: dict[str, Any]) -> None:
    with pytest.raises(LLMError):
        llm_response(value, None)


def test_an_unusual_finish_reason_is_other_and_usage_without_a_charge_is_unknown() -> None:
    response = llm_response(answer({"content": "x"}, "content_filter"), None)
    assert response.finish_reason is FinishReason.OTHER
    assert (response.usage.total_tokens, response.usage.cost_usd) == (0, None)


def test_the_items_in_a_prompt_are_found_by_their_fences() -> None:
    message = Message(
        role=Role.USER,
        content='<untrusted id="obs:a&amp;b" origin="tool:x" published_at="u">\nx\n</untrusted>',
    )
    assert sent_item_ids((message, Message(role=Role.USER, content="plain"))) == ["obs:a&b"]


# ----------------------------------------------------------------------------- small


def test_the_output_limit_matches_what_keelgate_keeps() -> None:
    assert KEELGATE_OUTPUT_LIMIT == MAX_STORED_OUTPUT


def test_the_status_of_a_stop_and_the_tenant_of_a_key() -> None:
    assert status_of(StopReason.GOAL_REACHED) == "completed"
    assert status_of(StopReason.APPROVAL_PENDING) == "paused"
    assert status_of(StopReason.TOKEN_BUDGET) == "paused"
    assert status_of(StopReason.ERROR) == "failed"
    assert status_of(StopReason.VERIFIER_REJECTIONS) == "failed"
    assert tenant_of(None) == "no-team"
