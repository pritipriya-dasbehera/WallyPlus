"""AI settings from environment variables only. Nothing here is saved, logged or shown with its value."""
import hmac
import os
from dataclasses import dataclass, field

PROVIDERS = ("claude-code", "openai", "anthropic")
MIN_TOKEN = 32
DEFAULT_DAILY_ROWS = 500   # rows that may be sent to a model in one day
MAKE_TOKEN = 'python3 -c "import secrets; print(secrets.token_urlsafe(32))"'

@dataclass(frozen=True)
class Settings:
    provider: str = ""
    url: str = field(default="", repr=False)  # may hold a password or a path secret
    model: str = ""
    api_key: str = field(default="", repr=False)
    people: tuple = ()
    helper_token: str = field(default="", repr=False)
    mcp_token: str = field(default="", repr=False)
    problems: tuple = ()  # plain sentences naming variables, never values
    mcp_problems: tuple = ()
    daily_rows: int = DEFAULT_DAILY_ROWS

    @property
    def enabled(self) -> bool:
        return bool(self.provider) and not self.problems

    @property
    def mcp_enabled(self) -> bool:
        return bool(self.mcp_token) and not self.mcp_problems

    def allows(self, person: str) -> bool:
        """Only claude-code is limited to named people (it runs on one person's plan)."""
        if self.provider != "claude-code": return True
        return person.strip().lower() in self.people

    def public(self) -> dict:
        """What Settings and API answers may show: no key, no token, no address credentials."""
        return {"enabled": self.enabled, "provider": self.provider, "model": self.model,
                "key_set": bool(self.api_key), "problems": list(self.problems), "daily_rows": self.daily_rows,
                "mcp_enabled": self.mcp_enabled, "mcp_problems": list(self.mcp_problems)}

def clean_problem(name: str, value: str) -> str:
    """A key, token or address must be plain printable ASCII with no spaces. The value is never shown."""
    if value and not (value.isascii() and value.isprintable() and not any(c.isspace() for c in value)):
        return f"{name} has a line break, space or unusual character in it; re-enter it without any"
    return ""

def token_problem(name: str, value: str) -> str:
    if len(value) < MIN_TOKEN:
        return f"{name} must be at least {MIN_TOKEN} characters. Make one with: {MAKE_TOKEN}"
    return ""

def tokens_match(given: str, expected: str) -> bool:
    """Constant-time comparison. An empty expected token never matches."""
    if not expected or not given: return False
    return hmac.compare_digest(given.encode(), expected.encode())

def load(env=None) -> Settings:
    env = os.environ if env is None else env
    get = lambda k: (env.get(k) or "").strip()
    provider = get("WALLY_AI_PROVIDER").lower()
    url, model, key = get("WALLY_AI_URL"), get("WALLY_AI_MODEL"), get("WALLY_AI_API_KEY")
    people = tuple(sorted({p.strip().lower() for p in get("WALLY_AI_PEOPLE").split(",") if p.strip()}))
    helper, mcp = get("WALLY_AI_HELPER_TOKEN"), get("WALLY_MCP_TOKEN")
    problems: list[str] = []
    uses = {"openai": (("WALLY_AI_API_KEY", key), ("WALLY_AI_URL", url)), "anthropic": (("WALLY_AI_API_KEY", key),),
            "claude-code": (("WALLY_AI_HELPER_TOKEN", helper),)}
    for name, value in uses.get(provider, ()):  # a bad value only matters to the provider that uses it
        p = clean_problem(name, value)
        if p: problems.append(p)

    if provider and provider not in PROVIDERS:
        problems.append(f"WALLY_AI_PROVIDER must be one of: {', '.join(PROVIDERS)}")
    elif provider == "openai":
        if not url: problems.append("WALLY_AI_URL is not set")
        elif not url.lower().startswith(("http://", "https://")): problems.append("WALLY_AI_URL must start with http:// or https://")
        if not model: problems.append("WALLY_AI_MODEL is not set")
    elif provider == "anthropic":
        if not key: problems.append("WALLY_AI_API_KEY is not set")
        if not model: problems.append("WALLY_AI_MODEL is not set")
    elif provider == "claude-code":
        if not people: problems.append("WALLY_AI_PEOPLE is not set (it names who may use your Claude plan)")
        if not helper: problems.append("WALLY_AI_HELPER_TOKEN is not set")
        else:
            p = token_problem("WALLY_AI_HELPER_TOKEN", helper)
            if p: problems.append(p)
    mcp_problems = []
    if clean_problem("WALLY_MCP_TOKEN", mcp): mcp_problems.append(clean_problem("WALLY_MCP_TOKEN", mcp))
    elif mcp:
        p = token_problem("WALLY_MCP_TOKEN", mcp)
        if p: mcp_problems.append(p)
    try: daily = int(get("WALLY_AI_DAILY_ROWS") or DEFAULT_DAILY_ROWS)
    except ValueError: daily = DEFAULT_DAILY_ROWS
    return Settings(daily_rows=min(max(daily, 1), 100000), provider=provider, url=url, model=model, api_key=key, people=people,
                    helper_token=helper if provider == "claude-code" else "", mcp_token=mcp, problems=tuple(problems), mcp_problems=tuple(mcp_problems))

def build_provider(s: Settings):
    """The provider for these settings. The `claude-code` one hands each prompt to the helper through Wally's queue."""
    from .errors import AIError
    if not s.enabled: raise AIError("not_configured", "; ".join(s.problems) or "AI is off")
    if s.provider == "openai":
        from .providers.openai import OpenAIProvider
        return OpenAIProvider(s.url, s.model, s.api_key)
    if s.provider == "anthropic":
        from .providers.anthropic import AnthropicProvider
        return AnthropicProvider(s.model, s.api_key)
    from .providers.claude_code import ClaudeCodeProvider
    return ClaudeCodeProvider()
