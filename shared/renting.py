"""How a job asks 24dev's renting service, whatever it asks (`rent/`, `end/`).

Each ask is one request with a proof of its own and its body's hash, never sent
again by itself, and it waits its turn after the one before. What counts as an
answer differs from ask to ask, so whoever asks says how to read one.

This is the standard library and `step.py` alone, for Python 3.10 and on.
"""

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Generic, TypeVar

from step import Answer, NoAnswerError, StepError, call, prove, say

T = TypeVar("T")

AUDIENCE = "24dev-rentals"
# The most seconds until the service's whole answer is here, connecting included,
# to an ask that has it do something.
ANSWER_S = 130
# From the end of one ask to the next.
BETWEEN_S = 60


@dataclass(frozen=True)
class Asked(Generic[T]):
    """One ask of the service: what came of it, None for no answer, and when.

    The times are of `time.monotonic`. One that had no proof to send counts as
    sent when it would have been.
    """

    heard: T | None
    sent: float
    ended: float


class Service:
    """The renting service, asked one thing at a time."""

    def __init__(self, url: str) -> None:
        """Ask it at *url*."""
        self._url = url
        self._free = time.monotonic()

    def ask(
        self,
        what: str,
        read: Callable[[Answer], T | None],
        *,
        held: Mapping[str, str] | None = None,
        wait_s: float = ANSWER_S,
    ) -> Asked[T]:
        """Send the ask *what* once, no sooner than the one before allows.

        *held* goes along with it. *read* makes of an answer what was heard, or
        None if it is none to this ask.
        """
        time.sleep(max(0, self._free - time.monotonic()))
        say(f"Asking the renting service: {what}.")
        proof = None
        try:
            proof = prove(AUDIENCE)
        except StepError as why:
            say(str(why))
        sent = time.monotonic()
        heard = None
        if proof is not None:
            said = {"ask": what, "proof": proof, **(held or {})}
            heard = self._send(said, read, wait_s)
        ended = time.monotonic()
        self._free = ended + BETWEEN_S
        return Asked(heard, sent, ended)

    def _send(
        self,
        said: Mapping[str, str],
        read: Callable[[Answer], T | None],
        wait_s: float,
    ) -> T | None:
        body = json.dumps(said).encode()
        hashed = {"x-amz-content-sha256": hashlib.sha256(body).hexdigest()}
        try:
            answer = call("POST", self._url, headers=hashed, body=body, wait_s=wait_s)
        except NoAnswerError as lost:
            say(f"It gave no answer ({lost}).")
            return None
        heard = read(answer)
        known = ", which is no answer to this" if heard is None else ""
        say(f"It answered {answer.status}{known}.")
        return heard
