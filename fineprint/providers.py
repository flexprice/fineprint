"""Model-agnostic call layer. One function -> (fields, usage, latency_s).

Runs against OpenAI directly or any model on OpenRouter (same OpenAI-compatible shape, different
base_url + key). Because the sweep spans ~40 models from 10 labs, the call is defensive: it routes
to the right model id, degrades gracefully when a provider does not support strict ``json_schema``
(falls back to ``json_object`` then to prompt-only JSON), and never sends reasoning controls to a
model that would reject them. Run modules from the repo root so ``pipeline`` / ``fineprint`` resolve.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from openai import OpenAI

from pipeline.reasoner import SYSTEM, _SCHEMA, FieldEnvelope
from fineprint.config import OPENAI_API_KEY, OPENROUTER_API_KEY

_CLIENTS: dict[str, OpenAI] = {}
_FIELD_KEYS = ("field", "value", "confidence", "line_ids", "reasoning", "doubt")

_CATALOG_URL = "https://openrouter.ai/api/v1/models"
# Default reasoning_effort for auto-detected reasoning models that carry no explicit effort — heavy
# reasoners left uncapped burn the whole client timeout on a single doomed attempt. "low" keeps the
# call fast and the JSON complete. Applied at resolve time (fineprint.eval) so it is scoped to the
# auto-detected roster only — curated models keep their hand-tuned effort (and their deliberate None)
# untouched, which matters for a reproducible leaderboard.
DEFAULT_REASONING_EFFORT = "low"
# Safety cap on generated tokens for reasoning models so a pathological 32k-token reasoning run can't
# blow the wall-clock timeout. Generous — well above the ~few-thousand tokens this schema needs — so
# it bounds runaway without truncating a normal completion. Also set at resolve time.
REASONING_MAX_TOKENS = 16000

# A textual schema hint appended when a provider can't take a strict json_schema response_format.
_SCHEMA_HINT = (
    "Return ONLY a JSON object of this exact shape (no prose, no markdown fences):\n"
    '{"fields":[{"field":"<name>","value":<string|number|null>,"confidence":"HIGH|MEDIUM|LOW",'
    '"line_ids":[<int>],"reasoning":"<why>","doubt":<string|null>}],"open_items":[<string>]}'
)


# First-party labs that can be billed directly instead of through OpenRouter, as
# ``brand -> (env var holding the key, OpenAI-compatible base_url)``. Every one of these exposes an
# OpenAI-shaped endpoint, so the same client and call path work unchanged.
#
# This exists for ONE job: the re-baseline, where the first-party models are most of the spend and
# the temp keys cover them. It is deliberately opt-in per call (see ``route_for``) and never read
# from ambient config, because every model added after the re-baseline goes through OpenRouter —
# and a board whose rows were measured through different routes is the same class of bug as one
# whose rows were measured on different contracts.
_DIRECT_LABS = {
    "openai":    ("OPENAI_API_KEY",    None),
    "anthropic": ("ANTHROPIC_API_KEY", "https://api.anthropic.com/v1/"),
    "google":    ("GEMINI_API_KEY",    "https://generativelanguage.googleapis.com/v1beta/openai/"),
}

# Subscription routes and the lab whose catalogue and model names each one uses.
PLAN_LABS = {"claude_plan": "anthropic", "codex_plan": "openai", "antigravity_plan": "google",
             "grok_plan": "xai"}


def route_for(model: dict, direct: bool = False) -> str:
    """Which API this model should be called through. OpenRouter unless the caller explicitly asks
    for direct routing AND we hold a key for that lab — a missing key degrades to OpenRouter rather
    than failing every call for that model."""
    if not direct:
        return "openrouter"
    # A signed-in subscription CLI beats the lab's API key: the plan is prepaid.
    brand = model.get("brand")
    if brand == "anthropic" and os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").strip():
        return "claude_plan"
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if brand == "openai" and shutil.which("codex") and (codex_home / "auth.json").exists():
        return "codex_plan"
    # shortcut: agy keeps its sign-in in the OS keyring, so only the binary is checked; an agy never
    # signed in fails each call with "authentication required" instead of falling back.
    if brand == "google" and shutil.which("agy"):
        return "antigravity_plan"
    # shortcut: as with agy, only the binary is checked; a grok never signed in fails each call.
    if brand == "xai" and shutil.which("grok"):
        return "grok_plan"
    env = _DIRECT_LABS.get(brand, (None, None))[0]
    return model["brand"] if env and os.environ.get(env, "").strip() else "openrouter"


def _client(provider: str) -> OpenAI:
    if provider not in _CLIENTS:
        if provider == "openrouter":
            _CLIENTS[provider] = OpenAI(
                api_key=OPENROUTER_API_KEY, base_url="https://openrouter.ai/api/v1",
                max_retries=3, timeout=360,
                default_headers={"HTTP-Referer": "https://fineprint.bench", "X-Title": "FinePrint"})
        elif provider in _DIRECT_LABS:
            env, base_url = _DIRECT_LABS[provider]
            _CLIENTS[provider] = OpenAI(api_key=os.environ.get(env, "").strip(),
                                        base_url=base_url, max_retries=3, timeout=360)
        else:
            _CLIENTS[provider] = OpenAI(api_key=OPENAI_API_KEY, max_retries=3, timeout=360)
    return _CLIENTS[provider]


def build_user(doc, rules: str) -> str:
    """Assemble the user prompt: extraction rules + numbered OCR lines + markdown context."""
    user = f"CLIENT/CUSTOMER EXTRACTION RULES (obey these):\n{rules}\n\n"
    user += f"NUMBERED OCR LINES:\n### DOCUMENT: {doc.stem}\n{doc.numbered_lines_text()}\n\n"
    if doc.markdown:
        user += f"STRUCTURED CONTEXT:\n### MARKDOWN: {doc.stem}\n{doc.markdown}\n"
    return user


def _extract_json(text: str) -> dict:
    """Pull the extraction object out of a raw completion — tolerant of ``` fences and stray prose."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        i, j = text.find("{"), text.rfind("}")
        if i != -1 and j > i:
            return json.loads(text[i:j + 1])
        raise


def _api_model(model: dict, route: str = "openrouter") -> str:
    """The id to send on the wire: the OpenRouter slug via OpenRouter, the lab's own name direct.

    The two namespaces are not the same string. OpenRouter lists ``anthropic/claude-fable-5.1``;
    Anthropic's own API serves ``claude-fable-5-1``. Sending the dotted form direct 404s every call
    for that model — verified against both live catalogues, which is also why OpenAI and Gemini are
    left alone: they serve the dotted names as-is.
    """
    if route in ("anthropic", "claude_plan"):
        return model["id"].replace(".", "-")
    if route != "openrouter":
        return model["id"]
    return model["openrouter_id"] if model.get("openrouter_id") else model["id"]


_CATALOG: dict | None = None
_CAPS: dict[str, set[str] | None] = {}


def _catalog() -> dict:
    """OpenRouter model catalog (public, unauthenticated), fetched once per process."""
    global _CATALOG
    if _CATALOG is None:
        try:
            with urllib.request.urlopen(_CATALOG_URL, timeout=30) as r:
                _CATALOG = {m["id"]: m for m in json.load(r)["data"]}
        except Exception:  # noqa: BLE001 — offline / catalog hiccup: fall back to "unknown"
            _CATALOG = {}
    return _CATALOG


def supported_params(model: dict) -> set[str] | None:
    """The model's OpenRouter ``supported_parameters`` as a set.

    Precedence: an explicit list on the model dict (wired in at resolve/register time) wins; else we
    probe the public catalog once and cache. Returns ``None`` when the capability set is unknown
    (non-OpenRouter model, missing id, or catalog unreachable) — callers then assume full support and
    keep the original try-everything behavior, so nothing regresses when the probe can't answer.
    """
    sp = model.get("supported_parameters")
    if sp is not None:
        return set(sp)
    if model.get("provider") != "openrouter":
        return None
    orid = model.get("openrouter_id")
    if not orid:
        return None
    if orid not in _CAPS:
        entry = _catalog().get(orid)
        _CAPS[orid] = set(entry["supported_parameters"]) if entry and entry.get("supported_parameters") else None
    return _CAPS[orid]


def _plan_attempts(base: dict, user: str, caps: set[str] | None) -> list[dict]:
    """Order the response-format attempts a model actually supports (strict → object → prompt).

    A model whose ``supported_parameters`` lacks ``structured_outputs`` can't honor a strict
    ``json_schema`` request — it silently returns ``{"fields":[]}``, wasting a whole (often very slow,
    for a reasoner) call before the fallback. Skip attempts the model can't do; when ``caps`` is
    unknown (None) keep the full try-everything ladder.
    """
    hint = {"role": "user", "content": user + "\n\n" + _SCHEMA_HINT}
    system = base["messages"][0]
    strict = {**base, "response_format": {"type": "json_schema", "json_schema": _SCHEMA}}
    json_obj = {**base, "response_format": {"type": "json_object"}, "messages": [system, hint]}
    prompt_only = {**base, "messages": [system, hint]}
    attempts = []
    if caps is None or "structured_outputs" in caps:
        attempts.append(strict)
    if caps is None or "response_format" in caps:
        attempts.append(json_obj)
    attempts.append(prompt_only)  # prompt-only always available as the last resort
    return attempts


def _call_claude_plan(model: dict, user: str):
    """One extraction on a Claude subscription through the ``claude`` CLI, the only client Anthropic
    takes a ``claude setup-token`` token from. The CLI enforces the strict schema itself, so there is
    no fallback ladder. Same (fields, usage, latency) shape as ``call``."""
    args = ["claude", "-p", "--output-format", "json", "--model", _api_model(model, "claude_plan"),
            "--tools", "", "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config",
            "--disable-slash-commands", "--system-prompt", SYSTEM,
            "--json-schema", json.dumps(_SCHEMA["schema"])]
    if model.get("effort"):
        args += ["--effort", model["effort"]]
    # An API key in the environment would win over the plan token and bill the key instead.
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    t = time.time()
    proc = subprocess.run(args, input=user, capture_output=True, text=True, timeout=360, env=env)
    latency = time.time() - t
    out = json.loads(proc.stdout) if proc.stdout.strip() else {}
    if proc.returncode or out.get("is_error") or not out.get("structured_output"):
        raise RuntimeError(f"claude plan: {out.get('result') or proc.stderr.strip()[:500]}")
    u = out["usage"]
    usage = {"in": u["input_tokens"] + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0),
             "out": u["output_tokens"],
             "reasoning": u.get("output_tokens_details", {}).get("thinking_tokens", 0)}
    return _envelopes(out["structured_output"]), usage, latency


def _call_codex_plan(model: dict, user: str):
    """One extraction on a ChatGPT subscription through ``codex exec``, signed in with ``codex login``.
    Codex has no system-prompt override, so the system prompt leads the user prompt. Built from the
    Codex docs, untested against a live login."""
    with tempfile.TemporaryDirectory() as tmp:
        schema, last = Path(tmp, "schema.json"), Path(tmp, "last.json")
        schema.write_text(json.dumps(_SCHEMA["schema"]))
        args = ["codex", "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
                "-m", _api_model(model, "codex_plan"), "--output-schema", str(schema), "-o", str(last)]
        if model.get("effort"):
            args += ["-c", f"model_reasoning_effort={model['effort']}"]
        # An API key in the environment could bill the key instead of the ChatGPT plan.
        env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "CODEX_API_KEY")}
        t = time.time()
        proc = subprocess.run(args + ["-"], input=SYSTEM + "\n\n" + user, capture_output=True, text=True,
                              timeout=360, env=env, cwd=tmp)
        latency = time.time() - t
        events = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
        done = next((e for e in reversed(events) if e.get("type") == "turn.completed"), None)
        if proc.returncode or done is None or not last.exists():
            failed = next((e for e in reversed(events) if e.get("type") in ("turn.failed", "error")), {})
            raise RuntimeError(f"codex plan: {failed or proc.stderr.strip()[:500]}")
        data = _extract_json(last.read_text())
    u = done["usage"]
    usage = {"in": u["input_tokens"], "out": u["output_tokens"], "reasoning": u.get("reasoning_output_tokens", 0)}
    return _envelopes(data), usage, latency


def _call_antigravity_plan(model: dict, user: str):
    """One extraction on a Google AI subscription through ``agy -p``, signed in by one interactive
    ``agy`` session. Google's terms allow its headless mode from another tool, never its tokens
    directly. Built from the Antigravity docs, untested against a live login."""
    # shortcut: the prompt rides in argv, which Linux caps at 128 KB per argument; move it to stdin
    # once agy documents reading the prompt from there.
    args = ["agy", "-p", SYSTEM + "\n\n" + user, "--output-format", "json",
            "--json-schema", json.dumps(_SCHEMA["schema"]), "--model", _api_model(model, "antigravity_plan")]
    if model.get("effort"):
        args += ["--effort", model["effort"]]
    t = time.time()
    proc = subprocess.run(args, capture_output=True, text=True, timeout=360)
    latency = time.time() - t
    out = json.loads(proc.stdout) if proc.stdout.strip() else {}
    if proc.returncode or out.get("status") != "SUCCESS" or not out.get("structured_output"):
        raise RuntimeError(f"antigravity plan: {out.get('error') or proc.stderr.strip()[:500]}")
    u = out["usage"]
    usage = {"in": u["input_tokens"], "out": u["output_tokens"], "reasoning": u.get("thinking_tokens", 0)}
    return _envelopes(out["structured_output"]), usage, latency


def _call_grok_plan(model: dict, user: str):
    """One extraction on a Grok subscription through ``grok -p`` (Grok Build, formerly Cursor's CLI),
    signed in with ``grok login``. grok has no schema flag and documents no JSON output fields, so the
    answer is plain text parsed like the prompt-only fallback. Built from the Grok Build docs,
    untested against a live login."""
    # shortcut: the prompt rides in argv (Linux caps one argument at 128 KB), as with agy.
    prompt = SYSTEM + "\n\n" + user + "\n\n" + _SCHEMA_HINT
    # An API key in the environment could bill the key instead of the plan.
    env = {k: v for k, v in os.environ.items() if k != "XAI_API_KEY"}
    with tempfile.TemporaryDirectory() as tmp:
        args = ["grok", "-p", prompt, "--output-format", "plain", "-m", _api_model(model, "grok_plan"),
                "--cwd", tmp, "--sandbox", "read-only", "--permission-mode", "dontAsk", "--no-auto-update"]
        t = time.time()
        proc = subprocess.run(args, capture_output=True, text=True, timeout=360, env=env)
        latency = time.time() - t
    if proc.returncode:
        raise RuntimeError(f"grok plan: {proc.stderr.strip()[:500]}")
    # shortcut: plain output carries no token counts, so usage is zero and the board shows no cost;
    # read them from --output-format json once its fields are documented.
    return _envelopes(_extract_json(proc.stdout)), {"in": 0, "out": 0, "reasoning": 0}, latency


def _envelopes(data: dict) -> list:
    fields = [FieldEnvelope(**{k: f.get(k) for k in _FIELD_KEYS}) for f in data.get("fields", [])]
    if not fields:
        raise ValueError("no fields returned")
    return fields


_PLAN_CALLS = {"claude_plan": _call_claude_plan, "codex_plan": _call_codex_plan,
               "antigravity_plan": _call_antigravity_plan, "grok_plan": _call_grok_plan}


def call(model: dict, user: str, direct: bool = False):
    """Run one extraction. Returns (fields, usage_dict, latency_s).

    Raises on hard API error or unparseable output — the caller records the failure so a single
    bad model never stalls the sweep.

    ``direct`` is the one-time re-baseline escape hatch (see ``route_for``); leaving it False — the
    default everywhere, including the watch loop — routes through OpenRouter.
    """
    route = route_for(model, direct)
    if route in _PLAN_CALLS:
        return _PLAN_CALLS[route](model, user)
    client = _client(route)
    caps = supported_params(model)
    base = dict(model=_api_model(model, route),
                messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}])

    # Send reasoning controls only when the model actually carries them (curated effort, or the
    # conservative effort + token cap that fineprint.eval wires onto auto-detected reasoners) AND the
    # provider advertises the parameter — so we never trip a 400 on a model that rejects it.
    if model.get("effort") and (caps is None or "reasoning_effort" in caps):
        base["reasoning_effort"] = model["effort"]
    if model.get("max_tokens") and (caps is None or "max_tokens" in caps):
        # OpenAI's newer models reject the classic name outright ("Unsupported parameter:
        # 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead").
        # OpenRouter still accepts it and translates, so the split is by route, not by model.
        base["max_completion_tokens" if route == "openai" else "max_tokens"] = model["max_tokens"]

    # Strict json_schema -> json_object -> prompt-only, but only the attempts this model supports, so
    # attempt-1 isn't a guaranteed-empty (and, for a slow reasoner, timeout-burning) call.
    attempts = _plan_attempts(base, user, caps)
    last_err: Exception | None = None
    t = time.time()
    for i, kw in enumerate(attempts):
        try:
            resp = client.chat.completions.create(**kw)
            latency = time.time() - t
            content = resp.choices[0].message.content or ""
            data = _extract_json(content)
            fields = [FieldEnvelope(**{k: f.get(k) for k in _FIELD_KEYS}) for f in data.get("fields", [])]
            if not fields:
                raise ValueError("no fields returned")
            u = resp.usage
            rd = getattr(u, "completion_tokens_details", None)
            usage = {"in": u.prompt_tokens, "out": u.completion_tokens,
                     "reasoning": getattr(rd, "reasoning_tokens", 0) if rd else 0}
            return fields, usage, latency
        except Exception as e:  # noqa: BLE001 — fall through to the next, less strict, attempt
            last_err = e
            # A provider that rejects reasoning controls on one attempt will reject them on the
            # next, so strip those before retrying. max_tokens STAYS: it is near-universally
            # supported, and it is what bounds the credit OpenRouter reserves per in-flight
            # request. Dropping it made every retry ask for the model's full window (65536
            # tokens), which OpenRouter refuses outright — "requires more credits, or fewer
            # max_tokens" — turning one recoverable failure into a guaranteed 402 on all retries.
            for a in attempts[i + 1:]:
                a.pop("reasoning_effort", None)
    raise last_err  # type: ignore[misc]
