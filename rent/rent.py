"""Make a pass on this repo and ask 24dev's renting service for a machine.

Run by `action.yml` beside it, on GitHub's own machine, with everything it
needs in the environment. The pass is the registration that attaches one
machine to this repo for one job, the one whose `runs-on` is the pass's label.
It is made with the operator's own token, which goes to GitHub alone, and
handed to the service with GitHub's proof of which job asks.

The machine can start though the answer that says so is lost. So a step that got
none asks how its own rental stands, and asks for a machine again only once
nothing can have come of the last time. A pass lives on unused, so one that no
machine was given for is taken back, whatever ended the step.

A machine can run and never reach GitHub, which the service cannot see. So the
step has one only once GitHub lists its runner as online.

This is the standard library and `shared/` alone, for Python 3.10 and on.
"""

import http.client
import os
import re
import signal
import sys
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).parent.parent / "shared"))

from renting import ANSWER_S, Asked, Service
from step import (
    GITHUB_S,
    Answer,
    NoAnswerError,
    StepError,
    address,
    bearer,
    call,
    cleared,
    fields,
    given,
    keep,
    mask,
    provable,
    run,
    say,
    tell,
)

# The most seconds until the service's whole answer to a `status` is here,
# connecting included.
STATUS_S = 30
# As that, of GitHub's once the step is cancelled: it kills the step 10 s after.
CANCELLED_S = 4
# The most asks for a machine.
RENTS = 3
# From the end of a `rent` without an answer until "no rental" is the last word.
SETTLED_S = 3 * 60
# From the last `rent` until no more is asked about it.
GIVE_UP_S = 20 * 60
# From when a machine runs until its runner has to be online at GitHub, and from
# the end of one look for it to the next.
ONLINE_S = 5 * 60
LOOK_AGAIN_S = 5
# The tries to take a pass back, and the seconds between two.
TAKE_BACKS = 3
TAKE_BACK_AGAIN_S = 10
# How often a wait looks whether the step was cancelled.
WAKE_S = 0.5
# The longest the service can put a next ask off.
DAY_S = 24 * 60 * 60
# What GitHub sends a step it cancels: the first, then the second 7.5 s later.
CANCELS = (signal.SIGINT, signal.SIGTERM)


class Cancelled(BaseException):
    """GitHub cancelled the step."""


@dataclass(frozen=True)
class Pass:
    """A pass GitHub made: its name, which is its label too, its id, and itself."""

    name: str
    id: int
    config: str


@dataclass(frozen=True)
class Heard:
    """An answer of the renting service's."""

    status: int
    rental: str = ""
    error: str = ""
    again_s: int | None = None


def put(**outputs: object) -> None:
    lines = "".join(f"{name}={value}\n" for name, value in outputs.items())
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        out.write(lines)


class Passes:
    """One repo's passes, which GitHub lists among its self-hosted runners."""

    def __init__(self, api: str, repo: str, token: str) -> None:
        """Reach *repo*'s at *api* with *token*, the operator's own."""
        self.repo = repo
        self._url = f"{api}/repos/{repo}/actions/runners"
        self._token = token

    def make(self, name: str) -> Pass:
        """Make a pass that is its *name* and its one label."""
        with cancellable():
            before = self._named(name)
        # Said first, so that a step killed here has left the name.
        say(f"Making the pass {name}.")
        asked = {"name": name, "runner_group_id": 1, "labels": [name]}
        url = f"{self._url}/generate-jitconfig"
        try:
            answer = call("POST", url, headers=bearer(self._token), body=asked)
        except NoAnswerError as lost:
            self._take_back_lost(name, before)
            msg = f"GitHub gave no answer when asked for a pass ({lost})."
            raise StepError(msg) from None
        if answer.status in (401, 403, 404):
            msg = (
                f"GitHub refused to make a pass ({answer.status}): the operator's"
                f" token has expired or lacks Administration on {self.repo}."
            )
            raise StepError(msg)
        made = answer.body
        at = fields(made.get("runner")).get("id")
        config = made.get("encoded_jit_config")
        created = answer.status == http.client.CREATED
        if created and isinstance(at, int) and isinstance(config, str):
            return Pass(name, at, config)
        if created and isinstance(at, int):
            self.take_back(name, at)
        elif created or answer.status >= http.client.INTERNAL_SERVER_ERROR:
            self._take_back_lost(name, before)
        msg = f"GitHub made no pass this step can use: it answered {answer.status}."
        raise StepError(msg)

    def online(self, at: int) -> bool:
        """Wait until the runner of the pass whose id is *at* is online.

        Return False only if GitHub's last word is that it is not. Without a last
        word it counts as online, as GitHub's own trouble must fail no start.
        """
        ends = time.monotonic() + ONLINE_S
        while True:
            online = self._look(at)
            left_s = ends - time.monotonic()
            if online or left_s <= 0:
                break
            time.sleep(min(LOOK_AGAIN_S, left_s))
        if online is None:
            say("GitHub does not say whether the machine reached it: taken as yes.")
        return online is not False

    def _look(self, at: int) -> bool | None:
        """Ask once whether the runner is online, None where GitHub does not say."""
        try:
            answer = call("GET", f"{self._url}/{at}", headers=bearer(self._token))
        except NoAnswerError:
            return None
        if answer.status == http.client.NOT_FOUND:
            return False
        if answer.status != http.client.OK:
            return None
        return {"online": True, "offline": False}.get(str(answer.body.get("status")))

    def take_back(self, name: str, at: int) -> bool:
        """Take back the pass *name*, whose id is *at*, or say that it is left.

        Return whether it is gone. A cancel meanwhile is raised once it has had
        a try of its own.
        """
        say(f"Taking back the pass {name}, id {at}.")
        try:
            with cancellable():
                why = None
                for tried in range(TAKE_BACKS):
                    if tried:
                        time.sleep(TAKE_BACK_AGAIN_S)
                    why = self._remove(at)
                    if why is None:
                        break
        except Cancelled:
            self.take_back_cancelled(name, at)
            raise
        return self._gone(name, at, why)

    def take_back_cancelled(self, name: str, at: int) -> None:
        """Take back the pass as `take_back` does, in the time a cancel leaves."""
        say(f"Cancelled: taking back the pass {name}, id {at}.")
        self._gone(name, at, self._remove(at, wait_s=CANCELLED_S))

    def _remove(self, at: int, *, wait_s: float = GITHUB_S) -> str | None:
        """Try once to remove the pass; return why it may be left, None if gone."""
        url = f"{self._url}/{at}"
        try:
            answer = call("DELETE", url, headers=bearer(self._token), wait_s=wait_s)
        except NoAnswerError as lost:
            return f"no answer, {lost}"
        if answer.status in (http.client.NO_CONTENT, http.client.NOT_FOUND):
            return None
        return f"GitHub answered {answer.status}"

    def _gone(self, name: str, at: int, why: str | None) -> bool:
        if why is not None:
            self._left(f"The pass {name}, id {at}, could not be taken back ({why})")
        return why is None

    def _named(self, name: str) -> set[int] | None:
        """List the ids of the passes called *name*, or None if GitHub does not."""
        url = f"{self._url}?name={quote(name)}"
        try:
            listed = call("GET", url, headers=bearer(self._token)).body.get("runners")
        except NoAnswerError:
            return None
        if not isinstance(listed, list):
            return None
        runners = map(fields, cast("list[object]", listed))
        ids = (runner.get("id") for runner in runners if runner.get("name") == name)
        return {at for at in ids if isinstance(at, int)}

    def _take_back_lost(self, name: str, before: set[int] | None) -> None:
        """Take back the pass *name* if GitHub made it, though its answer was lost.

        Another use of the action in this run gives its pass the same name, and
        that one is not this step's: *before* are those there were already.
        """
        if before is None or (now := self._named(name)) is None:
            self._left(f"The pass {name} could not be looked for, and may be left")
            return
        new = now - before
        for at in new:
            self.take_back(name, at)
        if not new:
            # GitHub may still be making it.
            self._left(f"The pass {name} was not found, and may be left")

    def _left(self, what: str) -> None:
        tell(
            "error",
            f"{what}. Remove it under Settings, Actions, Runners of {self.repo}.",
        )


# The fields each answer has at least, to each ask. All else is no answer.
_BOTH = {200: ("rental",), 503: ("error", "rental"), 403: ("error",)}
ANSWERS: Mapping[str, Mapping[int, tuple[str, ...]]] = {
    "rent": _BOTH,
    "status": _BOTH | {202: ("rental",), 404: ("error",), 500: ("error",)},
}


def hear(what: str, answer: Answer) -> Heard | None:
    """Read *answer* to the ask *what*, or None if the service answers no such."""
    names = ANSWERS[what].get(answer.status)
    if names is None:
        return None
    body = answer.body
    texts = {name: text for name in names if isinstance(text := body.get(name), str)}
    if len(texts) < len(names):
        return None
    rental = texts.get("rental")
    # One line and no secret, as it goes into the step's outputs.
    if rental is not None and (
        not re.fullmatch(r"[\w.-]+", rental) or cleared(rental) != rental
    ):
        return None
    again_s = None
    if answer.status == http.client.SERVICE_UNAVAILABLE and "again_s" in body:
        again_s = body["again_s"]
        # `true` is an `int` too.
        if type(again_s) is not int or not 1 <= again_s <= DAY_S:
            return None
    return Heard(answer.status, **texts, again_s=again_s)


class Exchange:
    """What one job asks the renting service about its one pass."""

    def __init__(self, url: str, *, config: str, token: str) -> None:
        """Ask at *url* for a machine that takes *config*; *token* is the job's."""
        self._service = Service(url)
        self._held = {"pass": config, "token": token}
        # The last `error` it answered.
        self.error = ""

    def ask(self, what: str) -> Asked[Heard]:
        """Send the ask *what*, `rent` or `status`, once."""
        held, wait_s = (self._held, ANSWER_S) if what == "rent" else (None, STATUS_S)
        asked = self._service.ask(
            what, lambda answer: hear(what, answer), held=held, wait_s=wait_s
        )
        if asked.heard is not None and asked.heard.error:
            self.error = asked.heard.error
        return asked


def follow(exchange: Exchange, *, sent: float, lost: float) -> Heard | None:
    """Ask how the rental stands until that is known, or too long after *sent*.

    *lost* is when the last `rent` without an answer ended. "No rental" is the
    word on it only once that is long past: it may still have been on its way.
    """
    while True:
        status = exchange.ask("status")
        heard = status.heard
        if heard is not None and (
            heard.status in (200, 503)
            or (
                heard.status == http.client.NOT_FOUND
                and status.sent - lost >= SETTLED_S
            )
        ):
            return heard
        if time.monotonic() - sent >= GIVE_UP_S:
            return None


def seek(exchange: Exchange) -> Heard | None:
    """Go on with *exchange* until a machine is there or none will be.

    Return the 200 or the 503 that ended it, or None where neither came.
    """
    lost = 0.0
    for turn in range(1, RENTS + 1):
        rent = exchange.ask("rent")
        if rent.heard is None:
            lost = rent.ended
        elif rent.heard.status != http.client.FORBIDDEN:
            return rent.heard
        elif turn == 1:
            msg = (
                f"The renting service said: {rent.heard.error}. Check that this repo"
                " is approved and not paused, that no rental of it is running, and"
                " that this workflow's file is exactly .github/workflows/24dev.yml,"
                " on the default branch and called by no other workflow. If all of"
                " that holds, the fault can be the service's: ask 24dev's support."
            )
            raise StepError(msg)
        # A `rent` that got no answer may have got a machine all the same.
        stands = follow(exchange, sent=rent.sent, lost=lost)
        if stands is None or stands.status != http.client.NOT_FOUND:
            return stands
        if rent.heard is not None:
            break
    return None


def _cancel(_signum: int, _frame: object) -> None:
    # The next one would stop the taking back.
    for sent in CANCELS:
        signal.signal(sent, signal.SIG_IGN)
    raise Cancelled


@contextmanager
def cancellable() -> Generator[None]:
    """Let a cancel through, which `main` keeps waiting anywhere else."""
    # Python only notes a signal that comes just before a read blocks, and acts
    # on it once the read is over or another signal cuts in: the timer's does.
    signal.signal(signal.SIGALRM, lambda _signum, _frame: None)
    signal.setitimer(signal.ITIMER_REAL, WAKE_S, WAKE_S)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, CANCELS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_BLOCK, CANCELS)
        signal.setitimer(signal.ITIMER_REAL, 0)


def attach(passes: Passes, at: int, rental: str) -> None:
    """Wait until GitHub has the machine of *rental*, whose pass has the id *at*."""
    say(f"The rental {rental} runs. Waiting for it at GitHub.")
    if passes.online(at):
        return
    # The run's last job has it returned, and ends the whole run by that.
    msg = (
        f"The machine of the rental {rental} never reached GitHub, and is given"
        " back. Run all jobs again, not the failed ones alone. If it happens"
        " again, give 24dev's support the rental's name."
    )
    raise StepError(msg)


def rent() -> None:
    env = os.environ
    operator_token, url = given("operator-token"), address("service")
    # GitHub masks these itself.
    keep(operator_token, env["JOB_TOKEN"])
    provable()
    passes = Passes(env["GITHUB_API_URL"], env["GITHUB_REPOSITORY"], operator_token)
    label = f"24dev-{env['GITHUB_RUN_ID']}-{env['GITHUB_RUN_ATTEMPT']}"

    made = passes.make(label)
    try:
        mask(made.config)
        exchange = Exchange(url, config=made.config, token=env["JOB_TOKEN"])
        with cancellable():
            end = seek(exchange)
            if end is not None and end.status == http.client.OK:
                attach(passes, made.id, end.rental)
    except Cancelled:
        passes.take_back_cancelled(made.name, made.id)
        raise
    except BaseException:
        passes.take_back(made.name, made.id)
        raise

    if end is not None and end.status == http.client.OK:
        say(f"The rental {end.rental} has the pass. Its label is {label}.")
        put(label=label, rental=end.rental)
        return
    gone = passes.take_back(made.name, made.id)
    if end is None:
        msg = "No answer came from the renting service."
        if exchange.error:
            msg = f"No machine came. The renting service last said: {exchange.error}"
        raise StepError(msg)
    if end.again_s is None or not gone:
        raise StepError(end.error)
    put(again_s=end.again_s)
    tell(
        "notice",
        "The cloud has no room for a machine now, and nothing is wrong. A run"
        f" may ask again after {end.again_s} seconds.",
    )


def main() -> int:
    signal.pthread_sigmask(signal.SIG_BLOCK, CANCELS)
    for sent in CANCELS:
        signal.signal(sent, _cancel)
    try:
        return run(rent)
    except Cancelled:
        say("The step was cancelled.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
