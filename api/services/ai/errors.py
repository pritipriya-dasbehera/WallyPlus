"""One error type for every provider. Messages never hold keys, prompts or answers."""

# What went wrong, in terms Wally can show the user.
CODES = (
    "not_configured",  # settings incomplete or AI off
    "auth",            # the service refused the key
    "rate_limit",      # too many requests or the plan's limit
    "timeout",
    "unavailable",     # network error or a 5xx that kept happening
    "bad_answer",      # not JSON, or JSON that fails the schema
    "failed",          # anything else
)

class AIError(Exception):
    def __init__(self, code: str, message: str = ""):
        if code not in CODES:
            code = "failed"
        self.code = code
        self.message = message or code
        super().__init__(f"{code}: {self.message}")
