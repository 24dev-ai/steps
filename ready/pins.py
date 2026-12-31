"""What ties each check that a base requires to the one App that reports it.

A required check with no App set counts from anyone who may write a check, the
runner among them. The change is one ruleset of its own beside the operator's,
which are left as they are: GitHub holds a pull request to every ruleset on its
base, and deleting this one undoes it all. This works the change out and asks
GitHub nothing itself.
"""

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, TypedDict

NAME = "24dev: required checks"
# The runner's own review, a required check once onboarding is over, and no test.
REVIEW_CHECK = "24dev-review"
# The provider's one public App, which the run reports its review as.
REVIEW_APP = 6480711
REVIEW_APP_SLUG = "24dev-ai"
# GitHub's id for the role "Repository admin".
ADMIN = 5
BY_HAND = "set its source yourself in the rule that requires it."


class Check(TypedDict):
    """A check the base requires, and the App that must report it, None for any."""

    name: str
    app_id: int | None
    by: str


class Tied(TypedDict):
    """A check, and the App the change ties it to."""

    name: str
    app_id: int
    app: str


class Change(TypedDict):
    """The change an operator can ask for, by its code."""

    code: str
    checks: list[Tied]
    ruleset: dict[str, object]


class Pins(TypedDict):
    """Whether a base's checks are tied, and if not, what ties them or stops it."""

    pinned: bool
    change: Change | None
    blocked: list[str]


@dataclass(frozen=True)
class Poster:
    """Who posted a commit status."""

    name: str
    # None for a person, and for an App that GitHub does not show the job.
    app_id: int | None
    is_app: bool


class Host(Protocol):
    """What is asked of the host repo."""

    def has_ruleset(self, name: str) -> bool:
        """Say whether the repo has a ruleset called *name*, in force or not."""
        ...

    def reporters(self, check: str) -> Iterable[Mapping[int, str]]:
        """Give the Apps with a check run named *check*, commit by commit.

        The base comes first. Each App is its slug by its id.
        """
        ...

    def posters(self, check: str) -> Iterable[Poster]:
        """Give who posted *check* as a commit status, on those same commits."""
        ...


def judge(
    host: Host,
    base: str,
    checks: Sequence[Check],
    *,
    plan: bool,
    queued: Callable[[], bool],
) -> Pins:
    """Work out what ties each of *checks*, and the runner's review, on *base*.

    *plan* says whether the repo can hold rules, and *queued*, asked only where
    something is left to tie, whether *base* has a merge queue.
    """
    sources = _sources(checks)
    names = dict.fromkeys(check["name"] for check in checks)
    loose = [name for name in names if name not in sources and name != REVIEW_CHECK]
    review = {"name": REVIEW_CHECK, "app_id": REVIEW_APP, "by": "ruleset"} in checks
    wrong = _wrong(sources)
    if review and not loose and not wrong:
        return {"pinned": True, "change": None, "blocked": []}
    # First, as a ruleset of ours that is there may well be right otherwise.
    blocked = wrong or _blocked(host, plan=plan, queued=queued)
    tied: list[Tied] = []
    # A repo that cannot hold the rule is not asked who reports what.
    if not blocked:
        for name in loose:
            source = _source(host, name)
            if isinstance(source, str):
                blocked.append(source)
            else:
                tied.append(source)
    if blocked:
        return {"pinned": False, "change": None, "blocked": blocked}
    if not review:
        tied.append(
            {"name": REVIEW_CHECK, "app_id": REVIEW_APP, "app": REVIEW_APP_SLUG}
        )
    ruleset = _ruleset(tied)
    change: Change = {
        "code": _code(base, ruleset),
        "checks": tied,
        "ruleset": ruleset,
    }
    return {"pinned": False, "change": change, "blocked": []}


def asked_for(code: str, found: Pins | None) -> Change | str | None:
    """Return the change that *code* names, or why none is to be made for it.

    None: nothing is left to change.
    """
    if found is None:
        why = "GitHub did not tell all that the change rests on"
    elif found["pinned"]:
        return None
    elif found["change"] is None:
        why = "This repo is not ready for it"
    elif found["change"]["code"] == code:
        return found["change"]
    else:
        why = (
            "The input `pin` is not the code of the change this repo needs now, which"
            f" is {found['change']['code']}: read that change in this log first"
        )
    return f"{why}. Nothing was changed."


def _source(host: Host, name: str) -> Tied | str:
    """Find the one App that reports the check *name*, or say why none is picked."""
    # The runner's App may write any check, so it is no word on whose this one is.
    posters = [by for by in host.posters(name) if by.app_id != REVIEW_APP]
    if not posters:
        apps = _last(host.reporters(name))
        if len(apps) != 1:
            return _unsure(name, sorted(apps.values()))
        ((app, slug),) = apps.items()
        return {"name": name, "app_id": app, "app": slug}
    # Each commit is looked through, not the last report alone: a job of a pull
    # request may bear the name of what another App posts on the base.
    runs: dict[int, str] = {}
    for apps in host.reporters(name):
        runs |= _others(apps)
    if any(
        not by.is_app or by.name != slug for by in posters for slug in runs.values()
    ):
        return _mixed(name, posters, sorted(runs.values()))
    newest = posters[0]
    # An App that GitHub does not show by its name may have a check run that does.
    app = newest.app_id or next(iter(runs), None)
    if app is None:
        return _untied(name, newest)
    return {"name": name, "app_id": app, "app": newest.name}


def _last(reports: Iterable[Mapping[int, str]]) -> dict[int, str]:
    """Return the Apps of the first commit in *reports* that has any to count."""
    for apps in reports:
        if others := _others(apps):
            return others
    return {}


def _others(apps: Mapping[int, str]) -> dict[int, str]:
    """Return *apps* without the runner's.

    It may write any check, so it is no word on whose this one is.
    """
    return {id_: slug for id_, slug in apps.items() if id_ != REVIEW_APP}


def _sources(checks: Sequence[Check]) -> dict[str, set[int]]:
    """Map each check that a rule ties to an App to the Apps it is tied to.

    One that a second rule ties is tied, as a pull request must meet both.
    """
    sources: dict[str, set[int]] = {}
    for check in checks:
        if check["app_id"] is not None:
            sources.setdefault(check["name"], set()).add(check["app_id"])
    return sources


def _wrong(sources: Mapping[str, set[int]]) -> list[str]:
    """Say which rule takes a check from an App that must not be its reporter."""
    wrong = [
        f"a rule here takes `{REVIEW_CHECK}` from the App {app}, which is not the"
        f" runner's: take that check out of the rule."
        for app in sorted(sources.get(REVIEW_CHECK, set()) - {REVIEW_APP})
    ]
    wrong.extend(
        f"a rule here takes `{name}` from the runner's own App, which could then"
        " turn it green itself: set its source to the App that runs it."
        for name, apps in sources.items()
        if name != REVIEW_CHECK and apps == {REVIEW_APP}
    )
    return wrong


def _blocked(host: Host, *, plan: bool, queued: Callable[[], bool]) -> list[str]:
    """Say what about the repo itself keeps the change from being made."""
    if not plan:
        no_rules = (
            "its GitHub plan holds no rules on a private repo, so no check can be"
            " required: upgrade the plan or make the repo public."
        )
        return [no_rules]
    blocked: list[str] = []
    if queued():
        blocked.append(
            "its base has a merge queue, where the runner reports no review, so"
            f" nothing could merge once `{REVIEW_CHECK}` is required: take the queue"
            " off."
        )
    if host.has_ruleset(NAME):
        blocked.append(
            f"it has a ruleset `{NAME}` already, which does not tie every check:"
            " delete that one, then check again."
        )
    return blocked


def _unsure(name: str, apps: Sequence[str]) -> str:
    """Say why nobody can be picked to report the check *name*."""
    if apps:
        many = ", ".join(apps)
        return f"`{name}` was reported by more than one App ({many}): {BY_HAND}"
    return (
        f"nobody was seen to report `{name}` on the base or its last pull requests,"
        f" as a check or as a commit status: have it run once, or {BY_HAND}"
    )


def _mixed(name: str, posters: Sequence[Poster], apps: Sequence[str]) -> str:
    """Say that a commit status and another's check run both have *name*."""
    by = ", ".join(sorted({poster.name for poster in posters}))
    return (
        f"`{name}` is both a commit status, posted by {by}, and a check run of"
        f" {', '.join(apps)}, and only you know which one counts: {BY_HAND}"
    )


def _untied(name: str, poster: Poster) -> str:
    """Say why the commit status *name* cannot be tied to who posted it."""
    if poster.is_app:
        return (
            f"`{name}` is a commit status of the App {poster.name}, whose id GitHub"
            f" does not show: {BY_HAND}"
        )
    return (
        f"`{name}` is a commit status posted by {poster.name}, and a rule takes a"
        " check from an App or from anyone, never from a person: have an App report"
        " it, or take it out of the rule that requires it."
    )


def _ruleset(checks: Sequence[Tied]) -> dict[str, object]:
    """Spell the ruleset as GitHub's REST takes it."""
    return {
        "name": NAME,
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
        # The runner reviews its own pull requests alone, so without this one of
        # the operator's could not merge.
        "bypass_actors": [
            {
                "actor_id": ADMIN,
                "actor_type": "RepositoryRole",
                "bypass_mode": "pull_request",
            }
        ],
        "rules": [
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": False,
                    "required_status_checks": [
                        {"context": check["name"], "integration_id": check["app_id"]}
                        for check in checks
                    ],
                },
            }
        ],
    }


def _code(base: str, ruleset: Mapping[str, object]) -> str:
    """Name this very change, so that a yes to it is a yes to no other."""
    text = json.dumps([base, ruleset], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:12]
