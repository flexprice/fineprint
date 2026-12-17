"""Unit tests for the provider call layer — attempt-gating by capability and reasoning defaults.

These are the fixes for the watch loop's "eval failed (exit 1) — all provider calls errored": a
model whose OpenRouter ``supported_parameters`` lacks ``structured_outputs`` must NOT waste (and, for
a slow reasoner, time out on) a doomed strict ``json_schema`` attempt-1, and a reasoning model with
no explicit effort must get a conservative default so it can't over-reason into the timeout.

No network: capabilities are passed on the model dict, and the OpenAI client is mocked.
"""
import json
import types
from unittest.mock import MagicMock

import pytest

from fineprint import providers as P


def _kinds(attempts):
    return [a["response_format"]["type"] if a.get("response_format") else "prompt" for a in attempts]


_BASE = {"model": "x", "messages": [{"role": "system", "content": "S"}]}


def test_plan_attempts_unknown_caps_tries_everything():
    assert _kinds(P._plan_attempts(_BASE, "U", None)) == ["json_schema", "json_object", "prompt"]


def test_plan_attempts_full_support_keeps_strict_first():
    caps = {"structured_outputs", "response_format"}
    assert _kinds(P._plan_attempts(_BASE, "U", caps)) == ["json_schema", "json_object", "prompt"]


def test_plan_attempts_no_structured_outputs_skips_strict():
    # The ox-alpha / deepseek-vision case: response_format but no structured_outputs.
    caps = {"response_format", "reasoning_effort"}
    assert _kinds(P._plan_attempts(_BASE, "U", caps)) == ["json_object", "prompt"]


def test_plan_attempts_no_response_format_is_prompt_only():
    assert _kinds(P._plan_attempts(_BASE, "U", set())) == ["prompt"]


def test_supported_params_reads_model_dict_without_network():
    m = {"provider": "openrouter", "openrouter_id": "x/y", "supported_parameters": ["response_format"]}
    assert P.supported_params(m) == {"response_format"}


def test_supported_params_unknown_when_non_openrouter():
    assert P.supported_params({"provider": "openai", "id": "gpt"}) is None


def _fake_resp():
    resp = MagicMock()
    resp.choices[0].message.content = json.dumps({
        "fields": [{"field": "currency", "value": "USD", "confidence": "HIGH",
                    "line_ids": [], "reasoning": "r", "doubt": None}],
        "open_items": [],
    })
    resp.usage.prompt_tokens = 1000
    resp.usage.completion_tokens = 200
    resp.usage.completion_tokens_details = types.SimpleNamespace(reasoning_tokens=50)
    return resp


@pytest.fixture
def mock_client(monkeypatch):
    calls = []

    def create(**kw):
        calls.append(kw)
        return _fake_resp()

    client = MagicMock()
    client.chat.completions.create.side_effect = create
    monkeypatch.setitem(P._CLIENTS, "openrouter", client)
    return calls


def test_call_skips_strict_and_sends_reasoner_controls(mock_client):
    # A resolved reasoner (fineprint.eval wires effort=low + a max_tokens cap) with no
    # structured_outputs must skip the doomed strict attempt and go straight to json_object.
    model = {"id": "ox-alpha", "openrouter_id": "stealth/ox-alpha", "provider": "openrouter",
             "supported_parameters": ["response_format", "reasoning_effort", "reasoning", "max_tokens"],
             "effort": "low", "max_tokens": P.REASONING_MAX_TOKENS, "price_in": 0.0, "price_out": 0.0}
    fields, usage, _ = P.call(model, "USER")
    assert len(mock_client) == 1                                   # no doomed strict attempt
    assert mock_client[0]["response_format"]["type"] == "json_object"
    assert mock_client[0]["reasoning_effort"] == "low"
    assert mock_client[0]["max_tokens"] == P.REASONING_MAX_TOKENS
    assert len(fields) == 1 and usage["in"] == 1000


def test_call_keeps_strict_for_structured_output_model(mock_client):
    model = {"id": "deepseek-v4-flash", "openrouter_id": "deepseek/deepseek-v4-flash",
             "provider": "openrouter",
             "supported_parameters": ["structured_outputs", "response_format", "reasoning_effort"],
             "effort": None, "price_in": 0.08, "price_out": 0.16}
    P.call(model, "USER")
    assert mock_client[0]["response_format"]["type"] == "json_schema"  # no regression for good models


def test_call_does_not_invent_reasoning_controls(mock_client):
    # call() must send ONLY what the model dict carries — no effort/max_tokens invented from caps.
    # Guards curated Claude/Gemini (effort=None by config) from silently gaining reasoning_effort.
    model = {"id": "claude", "openrouter_id": "anthropic/claude", "provider": "openrouter",
             "supported_parameters": ["structured_outputs", "response_format", "reasoning_effort"],
             "effort": None, "price_in": 5.0, "price_out": 25.0}
    P.call(model, "USER")
    assert "reasoning_effort" not in mock_client[0]
    assert "max_tokens" not in mock_client[0]


def test_call_drops_effort_from_model_lacking_the_param(mock_client):
    # A model whose caps lack reasoning_effort never receives it, even if the dict carries one.
    model = {"id": "noeffort", "openrouter_id": "lab/noeffort", "provider": "openrouter",
             "supported_parameters": ["structured_outputs", "response_format"],
             "effort": "low", "max_tokens": P.REASONING_MAX_TOKENS, "price_in": 1.0, "price_out": 1.0}
    P.call(model, "USER")
    assert "reasoning_effort" not in mock_client[0]
    assert "max_tokens" not in mock_client[0]


def test_call_falls_through_when_first_attempt_errors(mock_client):
    # A 400/param-rejection on attempt-1 must fall through to the next attempt, not raise.
    outcomes = [RuntimeError("400 bad response_format"), _fake_resp()]

    def create(**kw):
        mock_client.append(kw)
        r = outcomes.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    P._CLIENTS["openrouter"].chat.completions.create.side_effect = create
    model = {"id": "m", "openrouter_id": "lab/m", "provider": "openrouter",
             "supported_parameters": ["structured_outputs", "response_format"],
             "effort": None, "price_in": 1.0, "price_out": 1.0}
    fields, _, _ = P.call(model, "USER")
    assert len(fields) == 1                       # recovered on the second attempt
    assert len(mock_client) == 2


# ── one-time direct-provider routing ─────────────────────────────────────────
# The re-baseline may bill first-party labs directly, but EVERY model added afterwards must go
# through OpenRouter or the board splits into two incomparable measurement regimes again. So
# direct routing is opt-in per call and never ambient: the default is OpenRouter, always.
_ALL_KEYS = {"OPENAI_API_KEY": "sk-o", "ANTHROPIC_API_KEY": "sk-a", "GEMINI_API_KEY": "sk-g"}


@pytest.fixture(autouse=True)
def _no_signed_in_plans(monkeypatch, tmp_path):
    """Routing must not depend on which subscription CLIs the test machine has signed in."""
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(P.shutil, "which", lambda _: None)


def _m(brand, orid):
    return {"id": orid.split("/", 1)[1], "brand": brand, "provider": "openrouter", "openrouter_id": orid}


def test_default_route_is_openrouter_even_with_every_direct_key_present(monkeypatch):
    for k, v in _ALL_KEYS.items():
        monkeypatch.setenv(k, v)
    for brand, orid in [("openai", "openai/gpt-5.5"), ("anthropic", "anthropic/claude-fable-5.1"),
                        ("google", "google/gemini-3.5-flash"), ("deepseek", "deepseek/deepseek-v3.2")]:
        assert P.route_for(_m(brand, orid)) == "openrouter"


def test_direct_opt_in_routes_first_party_to_their_own_api(monkeypatch):
    for k, v in _ALL_KEYS.items():
        monkeypatch.setenv(k, v)
    assert P.route_for(_m("openai", "openai/gpt-5.5"), direct=True) == "openai"
    assert P.route_for(_m("anthropic", "anthropic/claude-fable-5.1"), direct=True) == "anthropic"
    assert P.route_for(_m("google", "google/gemini-3.5-flash"), direct=True) == "google"


def test_direct_prefers_a_signed_in_subscription_over_the_labs_key(monkeypatch, tmp_path):
    for k, v in _ALL_KEYS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(P.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    assert P.route_for(_m("openai", "openai/gpt-5.5"), direct=True) == "openai"  # codex not logged in
    (tmp_path / "auth.json").write_text("{}")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat")
    assert P.route_for(_m("anthropic", "anthropic/claude-fable-5.1"), direct=True) == "claude_plan"
    assert P.route_for(_m("openai", "openai/gpt-5.5"), direct=True) == "codex_plan"
    assert P.route_for(_m("google", "google/gemini-3.5-flash"), direct=True) == "antigravity_plan"
    assert P.route_for(_m("xai", "x-ai/grok-4.5"), direct=True) == "grok_plan"
    assert P.route_for(_m("anthropic", "anthropic/claude-fable-5.1")) == "openrouter"


def test_direct_opt_in_still_sends_third_party_models_via_openrouter(monkeypatch):
    for k, v in _ALL_KEYS.items():
        monkeypatch.setenv(k, v)
    assert P.route_for(_m("deepseek", "deepseek/deepseek-v3.2"), direct=True) == "openrouter"
    assert P.route_for(_m("xai", "x-ai/grok-4.6"), direct=True) == "openrouter"


def test_direct_falls_back_to_openrouter_when_that_labs_key_is_missing(monkeypatch):
    """A missing key must degrade to OpenRouter, not fail every call — that is how a whole model
    ends up with 2 successful runs out of 174 and still publishes."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-o")
    assert P.route_for(_m("anthropic", "anthropic/claude-fable-5.1"), direct=True) == "openrouter"
    assert P.route_for(_m("openai", "openai/gpt-5.5"), direct=True) == "openai"


def test_wire_id_is_the_openrouter_slug_or_the_bare_model_name():
    m = _m("openai", "openai/gpt-5.5")
    assert P._api_model(m, "openrouter") == "openai/gpt-5.5"
    assert P._api_model(m, "openai") == "gpt-5.5"


def test_anthropic_direct_ids_use_hyphens_not_dots():
    """OpenRouter says anthropic/claude-fable-5.1; Anthropic's own API serves claude-fable-5-1.
    Sending the dotted form direct 404s every call — which is how this exact model would have
    landed a third 0%-reliability row on the board."""
    m = _m("anthropic", "anthropic/claude-fable-5.1")
    assert P._api_model(m, "openrouter") == "anthropic/claude-fable-5.1"
    assert P._api_model(m, "anthropic") == "claude-fable-5-1"
    assert P._api_model(_m("anthropic", "anthropic/claude-opus-4.8"), "anthropic") == "claude-opus-4-8"


def test_other_labs_direct_ids_are_left_alone():
    """Verified against the live catalogues: OpenAI and Gemini serve the dotted names as-is."""
    assert P._api_model(_m("google", "google/gemini-3.5-flash"), "google") == "gemini-3.5-flash"
    assert P._api_model(_m("openai", "openai/gpt-5.6-luna"), "openai") == "gpt-5.6-luna"


def test_retries_keep_the_max_tokens_cap(monkeypatch):
    """After a failed attempt the fallback ladder strips reasoning controls — but it must NOT drop
    max_tokens. Without the cap the retry asks for the model's whole window (65536 tokens), and
    OpenRouter rejects on the credit reservation: 'requires more credits, or fewer max_tokens'.
    That turned a recoverable first failure into a guaranteed 402 on every retry."""
    sent = []
    class FakeCompletions:
        def create(self, **kw):
            sent.append(kw)
            if len(sent) == 1:
                raise RuntimeError("first attempt fails")
            msg = types.SimpleNamespace(content='{"fields":[{"field":"f","value":"v",'
                                                '"confidence":"HIGH","line_ids":[],'
                                                '"reasoning":"r","doubt":null}]}')
            usage = types.SimpleNamespace(prompt_tokens=1, completion_tokens=1,
                                          completion_tokens_details=None)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=usage)
    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=FakeCompletions()))
    monkeypatch.setattr(P, "_client", lambda route: client)
    monkeypatch.setattr(P, "supported_params", lambda m: None)

    P.call({"id": "m", "brand": "x", "openrouter_id": "lab/m",
            "effort": "low", "max_tokens": 16000}, "prompt")

    assert len(sent) >= 2, "expected a retry"
    assert sent[1].get("max_tokens") == 16000, "the cap was stripped from the retry"
    assert "reasoning_effort" not in sent[1], "reasoning controls should still be stripped"


def test_openai_direct_uses_max_completion_tokens(monkeypatch):
    """OpenAI's newer models reject max_tokens outright: 'Unsupported parameter: max_tokens is not
    supported with this model. Use max_completion_tokens instead.' OpenRouter accepts the old name
    and translates, so this only bites on the direct route."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-o")
    sent = []
    class FakeCompletions:
        def create(self, **kw):
            sent.append(kw)
            msg = types.SimpleNamespace(content='{"fields":[{"field":"f","value":"v",'
                                                '"confidence":"HIGH","line_ids":[],'
                                                '"reasoning":"r","doubt":null}]}')
            usage = types.SimpleNamespace(prompt_tokens=1, completion_tokens=1,
                                          completion_tokens_details=None)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=usage)
    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=FakeCompletions()))
    monkeypatch.setattr(P, "_client", lambda route: client)
    monkeypatch.setattr(P, "supported_params", lambda m: None)

    P.call({"id": "gpt-5.5", "brand": "openai", "openrouter_id": "openai/gpt-5.5",
            "max_tokens": 16000}, "prompt", direct=True)

    assert sent[0].get("max_completion_tokens") == 16000
    assert "max_tokens" not in sent[0]


def test_openrouter_keeps_the_classic_max_tokens_name(monkeypatch):
    sent = []
    class FakeCompletions:
        def create(self, **kw):
            sent.append(kw)
            msg = types.SimpleNamespace(content='{"fields":[{"field":"f","value":"v",'
                                                '"confidence":"HIGH","line_ids":[],'
                                                '"reasoning":"r","doubt":null}]}')
            usage = types.SimpleNamespace(prompt_tokens=1, completion_tokens=1,
                                          completion_tokens_details=None)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=usage)
    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=FakeCompletions()))
    monkeypatch.setattr(P, "_client", lambda route: client)
    monkeypatch.setattr(P, "supported_params", lambda m: None)

    P.call({"id": "gpt-5.5", "brand": "openai", "openrouter_id": "openai/gpt-5.5",
            "max_tokens": 16000}, "prompt")

    assert sent[0].get("max_tokens") == 16000
    assert "max_completion_tokens" not in sent[0]


# ── subscription CLIs ────────────────────────────────────────────────────────
# Each plan route runs the lab's own CLI. These pin what goes on its command line (model name,
# schema, no API key to bill instead of the plan) and how its output becomes (fields, usage).
_ENVELOPE = {"fields": [{"field": "currency", "value": "USD", "confidence": "HIGH", "line_ids": ["2"],
                         "reasoning": "r", "doubt": None}], "open_items": []}


def _fake_cli(monkeypatch, stdout, returncode=0, on_run=None):
    """Stand in for subprocess.run; returns what the route passed to it."""
    seen = {}

    def run(args, **kw):
        seen.update(kw, args=args)
        if on_run:
            on_run(args)
        return P.subprocess.CompletedProcess(args, returncode, stdout, "cli stderr")
    monkeypatch.setattr(P.subprocess, "run", run)
    return seen


def _flag(args, name):
    return args[args.index(name) + 1]


def test_claude_plan_sends_the_schema_and_bills_the_plan_not_the_key(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-a")
    seen = _fake_cli(monkeypatch, json.dumps({
        "structured_output": _ENVELOPE,
        "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 500,
                  "output_tokens": 40, "output_tokens_details": {"thinking_tokens": 10}}}))

    fields, usage, _ = P.call(_m("anthropic", "anthropic/claude-fable-5.1"), "USER", direct=True)

    assert [(f.field, f.value) for f in fields] == [("currency", "USD")]
    assert usage == {"in": 1502, "out": 40, "reasoning": 10}
    assert _flag(seen["args"], "--model") == "claude-fable-5-1"
    assert json.loads(_flag(seen["args"], "--json-schema")) == P._SCHEMA["schema"]
    assert _flag(seen["args"], "--system-prompt") == P.SYSTEM
    assert seen["input"] == "USER"
    assert "ANTHROPIC_API_KEY" not in seen["env"]


def test_claude_plan_raises_the_clis_own_error(monkeypatch):
    _fake_cli(monkeypatch, json.dumps({"is_error": True, "result": "model not found"}), returncode=1)
    with pytest.raises(RuntimeError, match="model not found"):
        P._call_claude_plan(_m("anthropic", "anthropic/claude-nope-1"), "USER")


def test_codex_plan_sends_the_schema_file_and_bills_the_plan_not_the_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-o")
    monkeypatch.setenv("CODEX_API_KEY", "sk-c")
    schemas = []

    def answer(args):
        schemas.append(json.loads(open(_flag(args, "--output-schema")).read()))
        open(_flag(args, "-o"), "w").write(json.dumps(_ENVELOPE))
    seen = _fake_cli(monkeypatch, "\n".join(json.dumps(e) for e in [
        {"type": "thread.started"},
        {"type": "turn.completed", "usage": {"input_tokens": 900, "cached_input_tokens": 100,
                                             "output_tokens": 50, "reasoning_output_tokens": 20}}]),
        on_run=answer)

    fields, usage, _ = P._call_codex_plan({**_m("openai", "openai/gpt-5.5"), "effort": "medium"}, "USER")

    assert [(f.field, f.value) for f in fields] == [("currency", "USD")]
    assert usage == {"in": 900, "out": 50, "reasoning": 20}
    assert schemas == [P._SCHEMA["schema"]]
    assert _flag(seen["args"], "-m") == "gpt-5.5"
    assert _flag(seen["args"], "-c") == "model_reasoning_effort=medium"
    assert _flag(seen["args"], "--sandbox") == "read-only"
    assert seen["args"][-1] == "-" and seen["input"] == P.SYSTEM + "\n\nUSER"
    assert not {"OPENAI_API_KEY", "CODEX_API_KEY"} & set(seen["env"])


def test_codex_plan_raises_the_failed_turn(monkeypatch):
    _fake_cli(monkeypatch, json.dumps({"type": "turn.failed", "error": {"message": "usage limit reached"}}),
              returncode=1)
    with pytest.raises(RuntimeError, match="usage limit reached"):
        P._call_codex_plan(_m("openai", "openai/gpt-5.5"), "USER")


def test_antigravity_plan_sends_the_schema_and_prompt(monkeypatch):
    seen = _fake_cli(monkeypatch, json.dumps({
        "status": "SUCCESS", "structured_output": _ENVELOPE,
        "usage": {"input_tokens": 800, "output_tokens": 40, "thinking_tokens": 10, "cache_read_tokens": 0}}))

    fields, usage, _ = P._call_antigravity_plan(_m("google", "google/gemini-3.5-flash"), "USER")

    assert [(f.field, f.value) for f in fields] == [("currency", "USD")]
    assert usage == {"in": 800, "out": 40, "reasoning": 10}
    assert _flag(seen["args"], "-p") == P.SYSTEM + "\n\nUSER"
    assert json.loads(_flag(seen["args"], "--json-schema")) == P._SCHEMA["schema"]
    assert _flag(seen["args"], "--model") == "gemini-3.5-flash"


def test_antigravity_plan_raises_the_clis_own_error(monkeypatch):
    _fake_cli(monkeypatch, json.dumps({"status": "ERROR", "error": "authentication required"}), returncode=1)
    with pytest.raises(RuntimeError, match="authentication required"):
        P._call_antigravity_plan(_m("google", "google/gemini-3.5-flash"), "USER")


def test_grok_plan_asks_for_json_in_the_prompt_and_reads_it_back(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-k")
    seen = _fake_cli(monkeypatch, "```json\n" + json.dumps(_ENVELOPE) + "\n```")

    fields, usage, _ = P._call_grok_plan(_m("xai", "x-ai/grok-4.5"), "USER")

    assert [(f.field, f.value) for f in fields] == [("currency", "USD")]
    assert usage == {"in": 0, "out": 0, "reasoning": 0}
    assert _flag(seen["args"], "-p") == P.SYSTEM + "\n\nUSER\n\n" + P._SCHEMA_HINT
    assert _flag(seen["args"], "-m") == "grok-4.5"
    assert _flag(seen["args"], "--sandbox") == "read-only"
    assert "XAI_API_KEY" not in seen["env"]


def test_grok_plan_raises_the_clis_own_error(monkeypatch):
    _fake_cli(monkeypatch, "", returncode=1)
    with pytest.raises(RuntimeError, match="cli stderr"):
        P._call_grok_plan(_m("xai", "x-ai/grok-4.5"), "USER")
