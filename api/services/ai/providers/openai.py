"""Any service with an OpenAI-style chat API, in the cloud or local (Ollama, llama.cpp, ...).

Request format: POST {base}/chat/completions with `response_format` json_schema.
Some local models ignore that, so the JSON is also read out of plain text.
"""
from ..errors import AIError
from ..http import post_json
from ..schema import for_api
from . import Provider, finish

class OpenAIProvider(Provider):
    name = "openai"
    def __init__(self, url: str, model: str, api_key: str = "", timeout: float = 120, max_tokens: int = 4096):
        self.url = url.rstrip("/") + "/chat/completions"
        self.model, self.api_key, self.timeout, self.max_tokens = model, api_key, timeout, max_tokens
    def __repr__(self): return f"OpenAIProvider(model={self.model!r})"  # never the key

    def complete(self, prompt: str, schema: dict, check_schema: dict | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "answer", "strict": True,
                                                "schema": for_api(schema, all_required=True)}},
        }
        data = post_json(self.url, headers, body, timeout=self.timeout)
        try:
            choice = data["choices"][0]
            text = choice["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise AIError("bad_answer", "unexpected answer shape")
        if choice.get("finish_reason") == "length":
            raise AIError("bad_answer", "the answer was cut off")
        return finish(text, check_schema or schema, nullable_optionals=True)
