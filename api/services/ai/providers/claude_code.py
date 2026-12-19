"""The user's own Claude Code on the server, through the helper (tools/claude-helper).

Nothing here starts a program or reads Claude's login: the prompt waits in Wally's queue, the helper takes it, runs
`claude -p` with no tools, and posts the JSON back. Only the helper's errors are mapped to Wally's."""
from ..errors import AIError
from ..helper import HELPER_ERRORS, QUEUE
from ..schema import check
from . import Provider


class ClaudeCodeProvider(Provider):
    name = "claude-code"

    def __init__(self, queue=QUEUE, timeout: int = 180):
        self.queue, self.timeout = queue, timeout
        self.should_stop = lambda: False      # set by the job, so cancelling stops the wait

    def __repr__(self): return "ClaudeCodeProvider()"

    def complete(self, prompt: str, schema: dict, check_schema: dict | None = None) -> dict:
        if not self.queue.running():
            raise AIError("unavailable", "The Claude helper is not running on the server. Start it, then try again.")
        job = self.queue.submit(prompt, schema, self.timeout)
        result = self.queue.wait(job, self.should_stop)
        if not result["ok"]:
            code, message = HELPER_ERRORS.get(result["error"], HELPER_ERRORS["failed"])
            raise AIError(code, message)
        out = result["output"]
        if not isinstance(out, dict):
            raise AIError("bad_answer", "the answer was not a JSON object")
        return check(out, check_schema or schema)
