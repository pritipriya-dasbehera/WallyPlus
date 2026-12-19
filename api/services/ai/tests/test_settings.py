from api.services.ai import settings as S

def env(**k): return {f"WALLY_{n}": v for n, v in k.items()}
TOKEN = "a" * 40

def test_empty_is_off_with_no_problems():
    s = S.load({})
    assert not s.enabled and s.problems == () and s.public()["provider"] == ""

def test_unknown_provider():
    assert "WALLY_AI_PROVIDER" in S.load(env(AI_PROVIDER="gpt")).problems[0]

def test_openai_needs_url_and_model_key_optional():
    assert len(S.load(env(AI_PROVIDER="openai")).problems) == 2
    s = S.load(env(AI_PROVIDER="openai", AI_URL="http://localhost:11434/v1", AI_MODEL="llama3"))
    assert s.enabled and not s.public()["key_set"]
    assert S.load(env(AI_PROVIDER="openai", AI_URL="ftp://x", AI_MODEL="m")).problems

def test_anthropic_needs_key_and_model():
    p = S.load(env(AI_PROVIDER="anthropic")).problems
    assert any("API_KEY" in x for x in p) and any("MODEL" in x for x in p)
    assert S.load(env(AI_PROVIDER="anthropic", AI_API_KEY="k", AI_MODEL="m")).enabled

def test_claude_code_needs_people_and_strong_token():
    p = S.load(env(AI_PROVIDER="claude-code")).problems
    assert any("PEOPLE" in x for x in p) and any("HELPER_TOKEN" in x for x in p)
    weak = S.load(env(AI_PROVIDER="claude-code", AI_PEOPLE="ann", AI_HELPER_TOKEN="short"))
    assert not weak.enabled and "secrets.token_urlsafe" in weak.problems[0]
    ok = S.load(env(AI_PROVIDER="claude-code", AI_PEOPLE=" Ann , bob ", AI_HELPER_TOKEN=TOKEN))
    assert ok.enabled and ok.people == ("ann", "bob")
    assert ok.allows("ANN") and not ok.allows("eve")

def test_other_providers_are_not_limited_by_people():
    s = S.load(env(AI_PROVIDER="openai", AI_URL="http://x", AI_MODEL="m"))
    assert s.allows("anyone")

def test_no_value_ever_shown():
    secret_key, short = "sk-SECRET-KEY-VALUE", "shorttoken"
    s = S.load(env(AI_PROVIDER="anthropic", AI_API_KEY=secret_key, AI_MODEL="m", AI_HELPER_TOKEN=short, MCP_TOKEN="mcpshort"))
    blob = repr(s) + str(s.public()) + " ".join(s.problems + s.mcp_problems)
    for v in (secret_key, short, "mcpshort"): assert v not in blob
    assert s.public()["key_set"] is True and "api_key" not in s.public()

def test_mcp_token():
    assert not S.load({}).mcp_enabled
    assert S.load(env(MCP_TOKEN="x" * 40)).mcp_enabled
    s = S.load(env(MCP_TOKEN="short"))
    assert not s.mcp_enabled and s.mcp_problems

def test_tokens_match_constant_time_api():
    assert S.tokens_match("abc", "abc")
    assert not S.tokens_match("abc", "abd") and not S.tokens_match("", "") and not S.tokens_match("a", "")

def test_build_provider():
    import pytest
    from api.services.ai.errors import AIError
    s = S.load(env(AI_PROVIDER="openai", AI_URL="http://x/v1", AI_MODEL="m", AI_API_KEY="k"))
    p = S.build_provider(s)
    assert p.name == "openai" and "k" not in repr(p).replace("OpenAIProvider(model='m')", "")
    assert S.build_provider(S.load(env(AI_PROVIDER="anthropic", AI_API_KEY="k", AI_MODEL="m"))).name == "anthropic"
    with pytest.raises(AIError): S.build_provider(S.load({}))
    assert S.build_provider(S.load(env(AI_PROVIDER="claude-code", AI_PEOPLE="a", AI_HELPER_TOKEN=TOKEN))).name == "claude-code"

import pytest

@pytest.mark.parametrize("name", ["AI_API_KEY", "AI_URL"])
@pytest.mark.parametrize("bad", ["abc\ndef" + "x" * 40, "abc def" + "x" * 40, "k\u00e9y" + "x" * 40, "tab\t" + "x" * 40, "a\x00b" + "x" * 40])
def test_odd_characters_turn_ai_off_without_showing_the_value(name, bad):
    e = env(AI_PROVIDER="openai", AI_URL="http://x/v1", AI_MODEL="m")
    e["WALLY_" + name] = bad
    s = S.load(e)
    assert not s.enabled
    blob = repr(s) + str(s.public()) + " ".join(s.problems)
    assert "WALLY_" + name in blob and "xxxxxxxx" not in blob and "abc" not in blob

def test_mcp_token_with_odd_characters():
    s = S.load(env(MCP_TOKEN="a b" + "x" * 40))
    assert not s.mcp_enabled and s.mcp_problems and "xxxx" not in " ".join(s.mcp_problems)

def test_repr_hides_url_key_and_tokens():
    s = S.load(env(AI_PROVIDER="openai", AI_URL="http://user:pass@host/secretpath", AI_MODEL="m", AI_API_KEY="KEYVALUE",
                   AI_HELPER_TOKEN="H" * 40, MCP_TOKEN="M" * 40))
    r = repr(s)
    for hidden in ("user:pass", "secretpath", "KEYVALUE", "H" * 10, "M" * 10): assert hidden not in r
    assert "openai" in r


def test_a_bad_value_only_matters_to_the_provider_that_uses_it():
    bad = "abc\ndef" + "x" * 40
    # a bad helper token does not turn off providers that do not use it, and is not kept
    s = S.load(env(AI_PROVIDER="openai", AI_URL="http://x/v1", AI_MODEL="m", AI_HELPER_TOKEN=bad))
    assert s.enabled and s.helper_token == ""
    s = S.load(env(AI_PROVIDER="anthropic", AI_API_KEY="k", AI_MODEL="m", AI_HELPER_TOKEN=bad))
    assert s.enabled
    # a bad key does not matter to claude-code or to an open local model
    assert S.load(env(AI_PROVIDER="claude-code", AI_PEOPLE="ann", AI_HELPER_TOKEN=TOKEN, AI_API_KEY=bad)).enabled
    assert S.load(env(AI_PROVIDER="claude-code", AI_PEOPLE="ann", AI_HELPER_TOKEN=TOKEN, AI_URL=bad)).enabled
    # but it does for the provider that uses it
    assert not S.load(env(AI_PROVIDER="claude-code", AI_PEOPLE="ann", AI_HELPER_TOKEN=bad)).enabled
    assert not S.load(env(AI_PROVIDER="anthropic", AI_API_KEY=bad, AI_MODEL="m")).enabled
    assert S.load(env(AI_PROVIDER="claude-code", AI_PEOPLE="ann", AI_HELPER_TOKEN=TOKEN)).helper_token == TOKEN
