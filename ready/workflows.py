"""What the host's own workflows hold that stops the runner's pull requests.

Also what a start of the runner would set off there, and whether they use GitHub's
machines at all. This reads the files' text and asks GitHub nothing itself.
"""

import re
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TypedDict

from blocks import Node, read
from pins import REVIEW_APP_SLUG

DIRECTORY = ".github/workflows"
# The runner's own workflow.
OWN = "24dev.yml"
# Claude's action, which ends a job red that a bot off its list started.
ACTION = "anthropics/claude-code-action"
# The labels of the machines that GitHub has for everyone.
STANDARD = re.compile(r"(?:ubuntu|windows|macos)-", re.IGNORECASE)
EXPRESSION = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)


class Place(TypedDict):
    """A line of a workflow file."""

    file: str
    line: int


class ShutOut(Place):
    """A job that runs Claude's action, whose list of bots leaves the runner's out.

    Whether the base requires it is None where that cannot be told.
    """

    job: str
    required: bool | None


@dataclass
class Found:
    """What the files hold, and why there may be more than that."""

    shut_out: list[ShutOut] = field(default_factory=list[ShutOut])
    untyped_dispatch: list[Place] = field(default_factory=list[Place])
    jobs: int = 0
    standard: bool = False
    # A file that could not be read leaves every question open.
    unread: list[str] = field(default_factory=list[str])
    bots_unsure: list[str] = field(default_factory=list[str])
    machines_unsure: list[str] = field(default_factory=list[str])


def judge(texts: Mapping[str, str], required: Collection[str] | None) -> Found:
    """Look through the workflow files *texts*, each by its path.

    *required* names the checks that the base requires, None where that is unknown.
    """
    found = Found()
    for file, text in texts.items():
        try:
            workflow = read(text)
        except (ValueError, RecursionError):
            found.unread.append(f"`{file}` could not be read as YAML")
            continue
        _dispatch(file, workflow, found)
        for name, job in workflow.get("jobs").fields.items():
            _machine(file, name, job, found)
            _bots(file, name, job, required, found)
    return found


def _dispatch(file: str, workflow: Node, found: Found) -> None:
    """Note the file where every `repository_dispatch` there is starts it."""
    on = workflow.get("on")
    events = {event.text: event for event in [on, *on.items]} | on.fields
    event = events.get("repository_dispatch")
    if event is not None and "types" not in event.fields:
        found.untyped_dispatch.append({"file": file, "line": event.line})


def _machine(file: str, name: str, job: Node, found: Found) -> None:
    """Note whether *job* asks for a machine that GitHub has for everyone."""
    found.jobs += 1
    if "runs-on" not in job.fields:
        # A workflow of this repo that it calls is read as a file of its own.
        if not job.get("uses").text.startswith("./"):
            found.machines_unsure.append(
                f"the job `{name}` of `{file}` runs what is in another repo"
            )
        return
    on = job.fields["runs-on"]
    asked = on.fields.get("labels", on)
    labels = [label.text for label in [asked, *asked.items] if label.text]
    if "self-hosted" in labels:
        return
    if any(map(STANDARD.match, labels)):
        found.standard = True
    elif not labels or any(map(EXPRESSION.search, labels)):
        found.machines_unsure.append(
            f"the job `{name}` of `{file}` names no label of its machine"
        )


def _bots(
    file: str, name: str, job: Node, required: Collection[str] | None, found: Found
) -> None:
    """Note each step of *job* whose list of bots leaves the runner's App out."""
    for uses, bots in _lists(job):
        named = bots.text.strip()
        if EXPRESSION.search(named):
            found.bots_unsure.append(
                f"the job `{name}` of `{file}` takes its list of bots off an expression"
            )
            continue
        # As the action compares them (its `actor.ts`, read on 2026-12-29).
        listed = {bot.strip().lower().removesuffix("[bot]") for bot in named.split(",")}
        if named == "*" or REVIEW_APP_SLUG in listed:
            continue
        needed = None if required is None else _required(name, job, required)
        # A job with no list takes no bot, by choice: told unless it is not required.
        if named or needed is not False:
            at: ShutOut = {
                "file": file,
                "line": (bots if named else uses).line,
                "job": name,
                "required": needed,
            }
            found.shut_out.append(at)


def _lists(job: Node) -> Iterator[tuple[Node, Node]]:
    """Give each step of *job* that is Claude's action, beside its list of bots."""
    for step in job.get("steps").items:
        uses = step.get("uses")
        if uses.text.partition("@")[0].lower() == ACTION:
            given = step.get("with").fields
            yield uses, given.get("allowed_bots", Node(uses.line))


def _required(id_: str, job: Node, required: Collection[str]) -> bool | None:
    """Say whether *job* reports one of the *required* checks, None if it may."""
    name = job.get("name").text or id_
    spelled = ".*".join(map(re.escape, EXPRESSION.split(name)))
    # One of a matrix adds its values, and one of a called workflow its caller's name.
    many = r"(?: \(.*\))?" if "strategy" in job.fields else ""
    if not any(re.fullmatch(rf"(?:.* / )?{spelled}{many}", one) for one in required):
        return False
    return None if EXPRESSION.search(name) else True
