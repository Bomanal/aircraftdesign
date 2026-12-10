"""Model providers for the agent runtime.

The runtime speaks the Anthropic Messages shape. Two providers satisfy it:

- Anthropic (the ``anthropic`` SDK), when ANTHROPIC_API_KEY or an ``ant`` profile is present;
- OpenRouter, when OPENROUTER_API_KEY is set: ``OpenRouterClient`` translates each request to OpenRouter's
  chat-completions API and the reply back. The model comes from OPENROUTER_MODEL.

Keys are read from the environment or from ``DesignTeam/.env`` (not tracked by git), never from code.
"""
from __future__ import annotations
import http.client, json, os, time, urllib.error, urllib.request
from types import SimpleNamespace as NS

ENV_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
ANTHROPIC_MODEL = "claude-opus-5-5"


class ProviderError(RuntimeError):
    pass


def load_env(path=ENV_FILE):
    """KEY=VALUE lines from .env into the environment, without overriding what is already set."""
    if os.path.isfile(path):
        with open(path) as f:
            for line in f:
                k, sep, v = line.strip().partition("=")
                if sep and k and not k.startswith("#"):
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def make_client():
    """(client, model, provider name) for whichever provider has credentials. OpenRouter wins if both are set."""
    load_env()
    if os.environ.get("OPENROUTER_API_KEY"):
        model = os.environ.get("OPENROUTER_MODEL")
        if not model:
            raise ProviderError("OPENROUTER_API_KEY is set but OPENROUTER_MODEL is not")
        return OpenRouterClient(os.environ["OPENROUTER_API_KEY"], model), model, "openrouter"
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        import anthropic
        return anthropic.Anthropic(), ANTHROPIC_MODEL, "anthropic"
    raise ProviderError("No model credentials found. Put OPENROUTER_API_KEY and OPENROUTER_MODEL, or "
                        "ANTHROPIC_API_KEY, in the environment or in DesignTeam/.env.")


def _text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(getattr(b, "text", "") if not isinstance(b, dict) else b.get("text", "") for b in content
                     if (getattr(b, "type", None) or (isinstance(b, dict) and b.get("type"))) == "text")


def to_openai_messages(system, messages):
    out = []
    if system:
        out.append({"role": "system", "content": _text_of(system)})
    for m in messages:
        c = m["content"]
        if isinstance(c, str):
            out.append({"role": m["role"], "content": c})
        elif m["role"] == "assistant":
            calls = [{"id": b.id, "type": "function",
                      "function": {"name": b.name, "arguments": json.dumps(b.input)}}
                     for b in c if getattr(b, "type", None) == "tool_use"]
            msg = {"role": "assistant", "content": _text_of(c) or ""}        # some providers reject a null content
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
        else:                                                 # tool results
            for r in c:
                if r.get("type") == "tool_result":
                    out.append({"role": "tool", "tool_call_id": r["tool_use_id"],
                                "content": ("ERROR: " if r.get("is_error") else "") + (str(r["content"]) or "(empty)")})
                elif r.get("type") == "text":
                    out.append({"role": "user", "content": r["text"]})
    return out


def to_openai_tools(tools):
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["input_schema"]}}
            for t in tools or [] if "input_schema" in t]     # provider-hosted tools have no schema: not portable


class OpenRouterClient:
    """Looks like ``anthropic.Anthropic()`` to the runtime: ``.messages.create`` and ``.beta.messages.create``."""
    provider = "openrouter"

    def __init__(self, api_key, model, timeout=240, retries=4):
        self.api_key, self.model, self.timeout, self.retries = api_key, model, timeout, retries
        self.messages = NS(create=self.create)
        self.beta = NS(messages=self.messages)

    def post(self, body):
        req = urllib.request.Request(OPENROUTER_URL, json.dumps(body).encode(), {
            "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"})
        last = None
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = json.load(r)
                if "error" in data and "choices" not in data:
                    raise ProviderError(f"OpenRouter error: {data['error'].get('message', data['error'])}")
                return data
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode(errors="replace")[:500]
                if exc.code in (401, 403):
                    raise ProviderError(f"OpenRouter rejected the API key ({exc.code}).") from None
                if exc.code in (400, 404, 422):
                    raise ProviderError(f"OpenRouter refused the request ({exc.code}): {detail}") from None
                last = f"HTTP {exc.code}: {detail}"
            except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError, json.JSONDecodeError) as exc:
                last = f"{type(exc).__name__}: {exc}"
            time.sleep(min(2 ** attempt * 2, 30))
        raise ProviderError(f"OpenRouter request failed after {self.retries + 1} attempts: {last}")

    def create(self, model=None, max_tokens=8000, system=None, messages=(), tools=None, **_ignored):
        body = {"model": self.model, "max_tokens": min(max_tokens, 8000),
                "messages": to_openai_messages(system, messages)}
        oa_tools = to_openai_tools(tools)
        if oa_tools:
            body["tools"] = oa_tools
        data = self.post(body)
        choice = data["choices"][0]
        msg, blocks = choice["message"], []
        if msg.get("content"):
            blocks.append(NS(type="text", text=msg["content"]))
        for i, tc in enumerate(msg.get("tool_calls") or []):
            raw = tc["function"].get("arguments") or "{}"
            try:
                inp = json.loads(raw)
                if not isinstance(inp, dict):
                    raise ValueError
            except ValueError:
                inp = {"invalid_json_arguments": raw[:300]}   # the tool call fails and the model is told why
            blocks.append(NS(type="tool_use", id=tc.get("id") or f"call_{i}", name=tc["function"]["name"], input=inp))
        finish = choice.get("finish_reason")
        stop = "tool_use" if any(b.type == "tool_use" for b in blocks) else \
               "max_tokens" if finish == "length" else "refusal" if finish == "content_filter" else "end_turn"
        u = data.get("usage") or {}
        return NS(content=blocks, stop_reason=stop, annotations=msg.get("annotations") or [],
                  usage=NS(input_tokens=u.get("prompt_tokens", 0), output_tokens=u.get("completion_tokens", 0),
                           cache_read_input_tokens=0, cache_creation_input_tokens=0, cost=u.get("cost")))
