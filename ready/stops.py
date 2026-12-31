"""What stops every merge of the runner's, or every start, said to the operator.

Each is a line that says what to do about it, worked out of the report's facts.
"""

import os
from collections.abc import Iterator, Sequence
from typing import TypedDict

from pins import REVIEW_APP_SLUG, REVIEW_CHECK, Check
from workflows import DIRECTORY, OWN, Place, ShutOut

# The runner's config in a host repo.
CONFIG = ".24dev/config.toml"
# Where the operator finds each kind of rule.
RULES_AT = {
    "ruleset": "Settings → Rules → Rulesets",
    "classic": "Settings → Branches",
}


class CodeOwners(TypedDict):
    """Whether the base asks for a code owner's review, and what has no owner."""

    required: bool | None
    unowned: list[str] | None


class Workflows(TypedDict):
    """What the host's own workflows hold that is in the runner's way."""

    shut_out: list[ShutOut] | None
    untyped_dispatch: list[Place] | None
    own_machines_only: bool | None


class Organization(TypedDict):
    """What an owner of the organization alone sets, and may alone see."""

    name: str
    self_hosted_runners: bool | None
    machine_budget: int | str | None


def gate_stops(
    signed: Sequence[str] | None,
    queue: object,
    checks: Sequence[Check] | None,
    owners: CodeOwners,
) -> Iterator[str]:
    """Say which rules of the base let none of the runner's pull requests merge."""
    for kind in signed or ():
        yield (
            "The base asks for signed commits, and the runner signs none, so each of"
            " its pull requests would stay blocked with every check green: under"
            f" {RULES_AT[kind]}, untick Require signed commits in the rule of the base."
        )
    required = any(check["name"] == REVIEW_CHECK for check in checks or ())
    if required and queue in ("ruleset", "classic"):
        yield (
            f"The base has a merge queue and requires `{REVIEW_CHECK}`, which the"
            " runner reports on a pull request and never on a queue's merge group, so"
            " nothing would merge: take the queue off, or take that check out of the"
            f" rule and out of `ci.required_checks` in `{CONFIG}`."
        )
    if owners["unowned"]:
        paths = ", ".join(f"`{path}`" for path in owners["unowned"])
        yield (
            "The base asks for a code owner's review, and CODEOWNERS leaves"
            f" {paths}, or a file each could hold, without an owner, so the runner does"
            " not start: give each a line with an owner and no `/` at its end."
        )


def workflow_stops(found: Workflows) -> Iterator[str]:
    """Say which of the host's workflows to change."""
    for at in found["shut_out"] or ():
        weight = {
            True: "It is a required check, so nothing of the runner's can merge",
            None: "If it is a required check, nothing of the runner's can merge",
            False: "It is no required check itself, so it stops a merge only where a"
            " required one asks for its result",
        }[at["required"]]
        yield (
            f"The job `{at['job']}` in `{at['file']}`, line {at['line']}, runs Claude's"
            f" action, whose `allowed_bots` does not name the runner. {weight}: add"
            f" `{REVIEW_APP_SLUG}[bot]` to its `allowed_bots`."
        )
    for at in found["untyped_dispatch"] or ():
        yield (
            f"`{at['file']}` listens for every `repository_dispatch`, line"
            f" {at['line']}, so it would run each time 24dev starts the runner: make"
            " `repository_dispatch:` a key under `on:`, and under it add the line"
            " `types: [<the events you send it>]`."
        )
    if found["own_machines_only"]:
        yield (
            "No job of yours asks for one of GitHub's standard machines, such as"
            " `ubuntu-latest`. The jobs that rent and give back the runner's machine"
            f" need them, in `{DIRECTORY}/{OWN}`, as"
            " your token must not lie where a pull request's tests run: if a setting or"
            " a test of yours forbids them, make that one file an exception."
        )


def organization_stops(found: Organization | None) -> Iterator[str]:
    """Say which settings of the organization to change."""
    if found is None:
        return
    if found["self_hosted_runners"] is False:
        yield (
            f"The organization {found['name']} lets this repo have no self-hosted"
            f" runner, which is what the rented machine is: {runners_page(found)}"
        )
    if found["machine_budget"] == 0:
        yield (
            f"A budget of the organization {found['name']} stops GitHub's own machines"
            " once the plan's free use is spent, and nothing is rented from then on:"
            f" {budgets_page(found)}"
        )


def pages(found: Organization | None) -> list[str]:
    """Name each page to look at for what GitHub did not tell."""
    if found is None:
        return []
    lines: list[str] = []
    only = f"Only an owner of the organization {found['name']} sees"
    if found["self_hosted_runners"] is None:
        lines.append(
            f"{only} whether it lets this repo have a self-hosted runner, which is what"
            f" the rented machine is: {runners_page(found)}"
        )
    if found["machine_budget"] is None:
        lines.append(
            f"{only} whether it has a budget for GitHub's own machines, which the jobs"
            f" that rent run on: {budgets_page(found)}"
        )
    return lines


def runners_page(found: Organization) -> str:
    """Say where the organization lets its repos have self-hosted runners."""
    return (
        f"{_settings(found)}/actions (Settings → Actions → General → Runners), where"
        " this repo has to be allowed."
    )


def budgets_page(found: Organization) -> str:
    """Say where the organization's budgets are."""
    return (
        f"{_settings(found)}/billing/budgets (Settings → Billing & Licensing → Budgets"
        " and alerts), where Actions needs a budget above 0, or none that stops it."
    )


def _settings(found: Organization) -> str:
    return f"{os.environ['GITHUB_SERVER_URL']}/organizations/{found['name']}/settings"
