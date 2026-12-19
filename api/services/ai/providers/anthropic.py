"""The Claude API with a key. Plain HTTPS to the fixed official host, no SDK.

Request format: POST /v1/messages with `output_config.format` json_schema; the JSON
comes back as text in `content`.
"""
from ..errors import AIError
from ..http import post_json
from ..schema import for_api
from . import Provider, finish

API_URL = "https://api.anthropic.com/v1/messages"  # fixed: the key is only ever sent here
API_VERSION = "2023-06-01"

class AnthropicProvider(Provider):
    name = "anthropic"
    def __init__(self, model: str, api_key: str, timeout: float = 120, max_tokens: int = 4096, url: str = API_URL):
        self.model, self.api_key, self.timeout, self.max_tokens, self.url = model, api_key, timeout, max_tokens, url
    def __repr__(self): return f"AnthropicProvider(model={self.model!r})"

    def complete(self, prompt: str, schema: dict, check_schema: dict | None = None) -> dict:
        if not self.api_key:
            raise AIError("not_configured", "no API key is set")
        headers = {"x-api-key": self.api_key, "anthropic-version": API_VERSION}
        body = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {"format": {"type": "json_schema", "schema": for_api(schema)}},
        }
        data = post_json(self.url, headers, body, timeout=self.timeout)
        if not isinstance(data, dict) or not isinstance(data.get("content"), list):
            raise AIError("bad_answer", "unexpected answer shape")
        if data.get("stop_reason") in ("max_tokens", "refusal"):
            raise AIError("bad_answer", f"the model stopped early ({data['stop_reason']})")
        text = "".join(b.get("text", "") for b in data["content"] if isinstance(b, dict) and b.get("type") == "text")
        return finish(text, check_schema or schema)
