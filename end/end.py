"""Tell 24dev's renting service that this run is over, so its machine goes back.

Run by `action.yml` beside it, on GitHub's own machine, once the run's other jobs
have ended, however they did. The service knows by GitHub's proof which run says
so, and what that run rented.

This never fails: a run's result is what its work left it, and a machine that
nobody told of goes back by the service's own watch, only later.

This is the standard library and `shared/` alone, for Python 3.10 and on.
"""

import http.client
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "shared"))

from renting import Service
from step import Answer, StepError, address, provable, run, say

# The most times it is said.
TELLS = 3
# What each answer to it means.
HEARD = {
    http.client.OK: "Nothing that this run rented is left.",
    http.client.ACCEPTED: "It knows that the run is over, and returns the rest itself.",
}


def heard(answer: Answer) -> str | None:
    """Return what *answer* says became of it, or None if it is no answer to this."""
    return HEARD.get(answer.status) if "rental" in answer.body else None


def end() -> None:
    service = Service(address("service"))
    provable()
    for _ in range(TELLS):
        told = service.ask("return", heard).heard
        if told is not None:
            say(told)
            return
    msg = (
        "The renting service did not say that it knows this run is over. There is"
        " nothing to do: a machine that is left goes back by itself, only later."
    )
    raise StepError(msg)


def main() -> int:
    return run(end, green=True)


if __name__ == "__main__":
    sys.exit(main())
