"""Agent runtime: one Claude tool-use loop per agent, over the designteam tool API.

A manual loop (not the SDK tool runner) because every model turn and tool call is written to a transcript, the
tool list is built from the role's permissions, and the loop ends on a validated ``submit`` call. The process
around the agents is plain code; an agent only ever acts through its tools (principle P1).

Requires the ``anthropic`` package and credentials (``ANTHROPIC_API_KEY``, or an ``ant auth login`` profile).
"""
from __future__ import annotations
import datetime, hashlib, json, os
from dataclasses import dataclass
from typing import Any, Callable

from .providers import ANTHROPIC_MODEL as MODEL, ProviderError, make_client
FALLBACK_BETA = "server-side-fallback-2026-07-01"
WEB_TOOLS = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 12},
             {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 12}]
RESULT_LIMIT = 40000                                         # characters of one tool result shown to the model
HERE = os.path.dirname(os.path.abspath(__file__))


class AgentError(RuntimeError):
    pass


@dataclass
class ToolSpec:
    name: str
    description: str
    schema: dict
    fn: Callable[..., Any]                                    # fn(**input) -> JSON-serialisable
    wants_run: bool = False                                   # also pass _run, the run's shared state

    def definition(self):
        return dict(name=self.name, description=self.description,
                    input_schema=dict(type="object", additionalProperties=False, **self.schema))


def obj(required=(), **props):
    return dict(properties=props, required=list(required))


def load_profile(role):
    """System prompt for a role: its profile plus its methods and lessons memory. Returns (text, version)."""
    base = os.path.join(HERE, role)
    with open(os.path.join(base, "profile.md")) as f:
        parts = [f.read().strip()]
    dirs = [os.path.join(root, store) for store in ("methods", "lessons") for root in (os.path.join(HERE, "_shared"), base)]
    for d in dirs:
        for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if name.endswith(".md"):
                with open(os.path.join(d, name)) as f:
                    parts.append(f"<memory file=\"{os.path.basename(d)}/{name}\">\n{f.read().strip()}\n</memory>")
    text = "\n\n".join(parts)
    return text, hashlib.sha256(text.encode()).hexdigest()[:12]


def compact(value):
    """Tool output as text for the model. Chart series are dropped (named, not silently) and an over-long result
    is refused with advice, never cut off part-way."""
    dropped = []

    def walk(v, path=""):
        if isinstance(v, dict):
            out = {}
            for k, x in v.items():
                if k in ("charts", "chart", "range_speed", "payload_range") and isinstance(x, (dict, list)):
                    dropped.append(f"{path}{k}")
                else:
                    out[k] = walk(x, f"{path}{k}.")
            return out
        if isinstance(v, list):
            return [walk(x, path) for x in v]
        return round(v, 6) if isinstance(v, float) else v
    walked = walk(value)
    text = json.dumps(dict(result=walked, omitted_chart_data=dropped) if dropped else walked)
    if len(text) > RESULT_LIMIT:
        return None, f"The result is {len(text)} characters, above the {RESULT_LIMIT} limit. Ask for less " \
                     f"(fewer sweep values, a narrower tool such as polar or mission)."
    return text, None


def _dump(block):
    if hasattr(block, "model_dump"):
        return block.model_dump(mode="json", exclude_none=True)
    return dict(vars(block)) if not isinstance(block, dict) else block


def _urls(block):
    """URLs the web tools actually returned in this block."""
    found, t = [], getattr(block, "type", None)
    content = getattr(block, "content", None)
    if t == "web_search_tool_result" and isinstance(content, list):      # an error result is an object, not a list
        found += [getattr(r, "url", None) for r in content]
    elif t == "web_fetch_tool_result":
        found.append(getattr(content, "url", None))
    return [u for u in found if u]


def _create(client, refusal_fallback, **kw):
    try:
        return _send(client, refusal_fallback, **kw)
    except TypeError as exc:                                  # the SDK raises this when it finds no credentials
        if "authentication" not in str(exc):
            raise
        raise AgentError("No Anthropic API credentials found. Set ANTHROPIC_API_KEY in this shell "
                         "(export ANTHROPIC_API_KEY=...), then run the command again.") from None


def _send(client, refusal_fallback, **kw):
    if refusal_fallback:                                      # server-side fallback on a safety refusal
        return client.beta.messages.create(betas=[FALLBACK_BETA], extra_body={"fallbacks": "default"}, **kw)
    return client.messages.create(**kw)


def run_agent(role, task, tools, submit, data_dir, client=None, model=None, effort="high", max_turns=40,
              web=False, refusal_fallback=True, label=""):
    """Run one agent to a validated submission.

    ``tools`` are ToolSpecs the agent may call; ``submit`` is the ToolSpec that ends the run: its fn validates the
    deliverable and returns it, or raises ValueError with what to fix (shown to the agent, which may try again).
    Returns dict(run_id, deliverable, turns, usage, seen_urls, transcript_path, ...).
    """
    if client is None:
        try:
            client, default_model, _ = make_client()
        except ProviderError as exc:
            raise AgentError(str(exc)) from None
        model = model or default_model
    model = model or getattr(client, "model", None) or MODEL
    hosted_web = web and getattr(client, "provider", "anthropic") == "anthropic"
    system, version = load_profile(role)
    specs = {t.name: t for t in [*tools, submit]}
    api_tools = [t.definition() for t in specs.values()] + (WEB_TOOLS if hosted_web else [])
    messages = [{"role": "user", "content": f"{task}\n\nYou have at most {max_turns} turns; finish with {submit.name}."}]
    usage = dict(input_tokens=0, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0, cost=0.0)
    seen_urls, deliverable, calls, stop, nudged = [], None, [], None, False
    state = dict(seen_urls=seen_urls)                         # visible to tool fns that want it (the dossier check)

    turns = 0
    while turns < max_turns and deliverable is None:
        turns += 1
        try:
            resp = _create(client, refusal_fallback, model=model, max_tokens=16000,
                           system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                           thinking={"type": "adaptive"}, output_config={"effort": effort},
                           tools=api_tools, messages=messages)
        except ProviderError as exc:
            raise AgentError(f"{role} agent: {exc}") from None
        for k in usage:
            usage[k] += getattr(resp.usage, k, 0) or 0
        stop = resp.stop_reason
        for b in resp.content:
            seen_urls += _urls(b)
        messages.append({"role": "assistant", "content": resp.content})
        if stop == "refusal":
            break
        if stop == "pause_turn":                              # a server tool paused: re-send to resume
            continue
        if stop == "max_tokens":
            messages.append({"role": "user", "content": "Your reply was cut off at the output limit. Continue, "
                                                         "more briefly, and call tools one step at a time."})
            continue
        uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
        if not uses:
            if nudged:
                break
            nudged = True
            messages.append({"role": "user", "content": f"Finish by calling the {submit.name} tool."})
            continue
        results = []
        for u in uses:                                        # all results go back in one user message
            spec, err, text = specs.get(u.name), None, None
            try:
                if spec is None:
                    raise ValueError(f"unknown tool {u.name}")
                missing = [k for k in spec.schema.get("required", []) if k not in u.input]
                if missing:
                    raise ValueError(f"missing required field(s): {', '.join(missing)}")
                out = spec.fn(**dict(u.input), **({"_run": state} if u.name == submit.name or spec.wants_run else {}))
                text, err = compact(out)
                if u.name == submit.name and err is None:
                    deliverable = out
            except (ValueError, KeyError, TypeError, RuntimeError) as exc:
                err = f"{type(exc).__name__}: {exc}"
            calls.append(dict(turn=turns, tool=u.name, input=dict(u.input), ok=err is None, error=err))
            results.append({"type": "tool_result", "tool_use_id": u.id, "content": err or text,
                            **({"is_error": True} if err else {})})
        left = max_turns - turns
        if deliverable is None and left in (8, 4, 2, 1):         # weaker models need telling that the budget is finite
            results.append({"type": "text", "text": f"You have {left} turn{'s' if left > 1 else ''} left. "
                            + (f"Call {submit.name} now with what you have." if left <= 4 else
                               f"Start wrapping up: {submit.name} must be called before the turns run out.")})
        messages.append({"role": "user", "content": results})

    run_id = "A" + hashlib.sha256(json.dumps([role, task, datetime.datetime.now().isoformat()]).encode()).hexdigest()[:12]
    out_dir = os.path.join(data_dir, "agents")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, run_id + ".json")
    record = dict(run_id=run_id, role=role, label=label, model=model, effort=effort, profile_version=version,
                  started=datetime.datetime.now().isoformat(timespec="seconds"), turns=turns, stop_reason=stop,
                  completed=deliverable is not None, usage=usage, tool_calls=calls, seen_urls=sorted(set(seen_urls)),
                  deliverable=deliverable, task=task,
                  messages=[dict(role=m["role"], content=m["content"] if isinstance(m["content"], str)
                                 else [_dump(b) for b in m["content"]]) for m in messages])
    with open(path, "w") as f:
        json.dump(record, f, indent=1, default=str)
    if deliverable is None:
        why = "the model declined the request" if stop == "refusal" else \
              f"no valid {submit.name} within {max_turns} turns" if turns >= max_turns else \
              f"the agent stopped without calling {submit.name}"
        raise AgentError(f"{role} agent did not finish: {why} (transcript {path})")
    return {k: record[k] for k in ("run_id", "role", "model", "profile_version", "turns", "usage", "tool_calls",
                                   "seen_urls", "deliverable")} | dict(transcript_path=path)
