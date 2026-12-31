"""Read what the 24dev runner needs of this repo and report it to 24dev's site.

Run by `action.yml` beside it, on GitHub's own machine, with everything it
needs in the environment. It makes no pass and asks for no machine. It changes
nothing on the repo but for one thing: given the code of the change it showed, it
makes that change (`pins.py`). A fact that GitHub did not tell is unknown in the
report, with why, and never said to be missing.

The repo is read with the job's own token. The operator's goes to GitHub alone,
to ask about itself and the repo's organization and to make that change, and the
Claude token never comes here.

This is the standard library, `shared/` and the files beside it alone, for Python
3.12 and on, the first that the runner runs on.
"""

import base64
import http.client
import json
import math
import os
import sys
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import TypedDict, TypeVar, cast
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).parent.parent / "shared"))
# `python3 -I` leaves this script's own directory out.
sys.path.insert(0, str(Path(__file__).parent))

from codeowners import covers_all, uncovered
from pins import NAME, REVIEW_CHECK, Change, Check, Pins, Poster, asked_for, judge
from step import (
    Answer,
    NoAnswerError,
    StepError,
    address,
    bearer,
    call,
    fields,
    given,
    keep,
    provable,
    prove,
    run,
    say,
    tell,
)
from stops import (
    CONFIG,
    RULES_AT,
    CodeOwners,
    Organization,
    Workflows,
    gate_stops,
    organization_stops,
    pages,
    workflow_stops,
)
from workflows import DIRECTORY, OWN
from workflows import judge as look_through

T = TypeVar("T")

VERSION = 1
AUDIENCE = "24dev-site"
# How many of the newest pull requests are asked who reports a check.
RECENT = 10
# The runner's labels where a host's config names none.
LABELS = {"ready": "ready-for-agent", "human": "ready-for-human"}
# Where the operator's two secrets lie, as the workflow names it.
ENVIRONMENT = "24dev"
# GitHub has answered with the time of the request, or a minute past it, in place
# of a token's expiry (github.com/orgs/community/discussions/172213). One this
# near is not believed.
NEAR = timedelta(minutes=10)
EXPIRES = "github-authentication-token-expiration"
SETTINGS = """query($owner: String!, $name: String!, $base: String!, $ref: String!) {
  repository(owner: $owner, name: $name) {
    autoMergeAllowed
    mergeCommitAllowed
    mergeQueue(branch: $base) { id }
    ref(qualifiedName: $ref) {
      refUpdateRule {
        requiresLinearHistory
        requiresSignatures
        requiredApprovingReviewCount
        requiresCodeOwnerReviews
      }
    }
  }
}"""
QUERY_FAILED = "GitHub answered the query with an error"
# REST names no poster beside a commit's last statuses, only in a list of every
# status it ever had.
STATUSES = """query($owner: String!, $name: String!, $commit: GitObjectID!) {
  repository(owner: $owner, name: $name) {
    object(oid: $commit) {
      ... on Commit { status { contexts { context creator { __typename login } } } }
    }
  }
}"""


class UnknownError(Exception):
    """GitHub did not tell a fact, said with why."""


class Unknown(dict[str, str]):
    """Why each fact that GitHub did not tell is unknown, by its path in the report."""

    def unless_told(self, read: Callable[[], T], *facts: str) -> T | None:
        """Return what *read* does, or None and *facts* noted as unknown."""
        try:
            return read()
        except UnknownError as why:
            self.update(dict.fromkeys(facts, str(why)))
            return None


def ask(
    method: str, url: str, token: str, body: Mapping[str, object] | None = None
) -> Answer:
    """Ask GitHub, an answer that never came being an unknown."""
    try:
        return call(method, url, headers=bearer(token), body=body)
    except NoAnswerError as lost:
        msg = f"GitHub gave no answer ({lost})"
        raise UnknownError(msg) from None


def told(answer: Answer) -> object:
    """Return what a 200 says, and any other as an unknown."""
    if answer.status != http.client.OK or answer.said is None:
        msg = f"GitHub answered {answer.status}"
        raise UnknownError(msg)
    return answer.said


def listed(said: object) -> list[object]:
    return cast("list[object]", said) if isinstance(said, list) else []


def upgrade(answer: Answer) -> bool:
    """Say whether GitHub refused for the plan, which no private repo has free."""
    message = str(answer.body.get("message", ""))
    return answer.status == http.client.FORBIDDEN and "upgrade to" in message.lower()


def at_repo(path: str) -> str:
    """Return the REST address of *path* of the repo this job runs in."""
    repo = os.environ["GITHUB_REPOSITORY"]
    return f"{os.environ['GITHUB_API_URL']}/repos/{repo}/{path}"


def read(token: str, path: str) -> Answer:
    """Read *path* of the repo this job runs in, with *token*."""
    return ask("GET", at_repo(path), token)


def let_in(kind: object, name: object) -> str:
    """Spell what an environment's rule lets in."""
    return f"the {kind} `{name}`"


class Files:
    """The files on the base, as GitHub shows them, each asked for once."""

    def __init__(self, ask_for: Callable[[str], Answer], base: str) -> None:
        """Read the repo that *ask_for* reads a path of, at its branch *base*."""
        self._ask = ask_for
        self._base = base
        self._said: dict[str, object] = {}

    def _at(self, path: str) -> object:
        """Return what GitHub says is at *path*, None where nothing is."""
        if path not in self._said:
            answer = self._ask(
                f"contents/{quote(path)}?ref={quote(self._base, safe='')}"
            )
            missing = answer.status == http.client.NOT_FOUND
            self._said[path] = None if missing else told(answer)
        return self._said[path]

    def has(self, path: str) -> bool:
        """Say whether there is anything at *path*."""
        return self._at(path) is not None

    def names(self, directory: str) -> list[str]:
        """Name each entry directly under *directory*."""
        return [str(fields(one).get("name")) for one in listed(self._at(directory))]

    def read(self, path: str) -> str:
        """Return the text of the file at *path*, empty where nothing is."""
        found = self._at(path)
        if found is None:
            return ""
        file = fields(found)
        if file.get("encoding") != "base64":
            msg = f"GitHub does not show `{path}` as a file"
            raise UnknownError(msg)
        try:
            return base64.b64decode(str(file.get("content"))).decode()
        except ValueError:
            msg = f"`{path}` is no text"
            raise UnknownError(msg) from None


class Repo:
    """The host repo, read with the job's own token."""

    def __init__(self, token: str, base: str) -> None:
        """Read the repo this job runs in, whose runner merges into *base*."""
        self._token = token
        self._name = os.environ["GITHUB_REPOSITORY"]
        self._base = base
        self.files = Files(self.read, base)
        self._statuses: dict[str, dict[str, Mapping[str, object]]] = {}
        self._apps: dict[str, int | None] = {}

    def read(self, path: str) -> Answer:
        """Read *path* of the repo."""
        return read(self._token, path)

    def rules(self) -> tuple[bool, list[Mapping[str, object]]]:
        """Say whether the plan has rules, and which are on the base.

        A free plan's private repo is told to upgrade, and either read may be
        the one that says so.
        """
        on_base = self.read(f"rules/branches/{quote(self._base, safe='')}?per_page=100")
        rulesets = self.read("rulesets?per_page=1")
        if upgrade(on_base) or upgrade(rulesets):
            return False, []
        told(rulesets)
        return True, [fields(rule) for rule in listed(told(on_base))]

    @cached_property
    def branch(self) -> Mapping[str, object]:
        """The base: its tip, and what classic protection asks of it."""
        return fields(told(self.read(f"branches/{quote(self._base, safe='')}")))

    def has_ruleset(self, name: str) -> bool:
        """Say whether the repo has a ruleset called *name*, in force or not."""
        own = told(self.read("rulesets?includes_parents=false&per_page=100"))
        return any(fields(ruleset).get("name") == name for ruleset in listed(own))

    def reporters(self, check: str) -> Iterator[dict[int, str]]:
        """Give the Apps with a check run named *check*, as `Host` in `pins.py` says.

        The base is asked first, then the newest pull requests into it, as many a
        check never runs on the base. A commit is asked only once it is wanted.
        """
        named = f"check_name={quote(check, safe='')}&per_page=100"
        for commit in self._recent():
            said = fields(told(self.read(f"commits/{commit}/check-runs?{named}")))
            apps = [
                fields(fields(one).get("app")) for one in listed(said.get("check_runs"))
            ]
            yield {
                id_: str(app.get("slug", ""))
                for app in apps
                if isinstance(id_ := app.get("id"), int)
            }

    def posters(self, check: str) -> Iterator[Poster]:
        """Give who posted *check* as a commit status, as `Host` in `pins.py` says."""
        for commit in self._recent():
            creator = self._posted(commit).get(check)
            if creator is None:
                continue
            login = str(creator.get("login", "someone GitHub does not name"))
            is_app = creator.get("__typename") == "Bot"
            yield Poster(login, self._app(login) if is_app else None, is_app)

    def _posted(self, commit: str) -> Mapping[str, Mapping[str, object]]:
        """Return who posted each of the last statuses of *commit*, by its name."""
        if commit not in self._statuses:
            found = self._query(STATUSES, {"commit": commit}).get("object")
            if found is None:
                msg = f"GitHub shows no commit {commit}"
                raise UnknownError(msg)
            status = fields(fields(found).get("status"))
            self._statuses[commit] = {
                str(one.get("context")): fields(one.get("creator"))
                for one in map(fields, listed(status.get("contexts")))
            }
        return self._statuses[commit]

    def _app(self, slug: str) -> int | None:
        """Return the id of the App *slug*, None where GitHub shows no such App."""
        if slug not in self._apps:
            url = f"{os.environ['GITHUB_API_URL']}/apps/{quote(slug, safe='')}"
            answer = ask("GET", url, self._token)
            missing = answer.status == http.client.NOT_FOUND
            id_ = None if missing else fields(told(answer)).get("id")
            self._apps[slug] = id_ if isinstance(id_, int) else None
        return self._apps[slug]

    def _recent(self) -> Iterator[str]:
        """Give the base's tip, and then the head of each of the newest pulls."""
        yield str(fields(self.branch.get("commit")).get("sha"))
        yield from self._heads

    @cached_property
    def _heads(self) -> list[str]:
        """The head of each of the newest pull requests into the base."""
        pulls = self.read(
            f"pulls?state=all&base={quote(self._base, safe='')}"
            f"&sort=updated&direction=desc&per_page={RECENT}"
        )
        return [
            str(fields(fields(pull).get("head")).get("sha"))
            for pull in listed(told(pulls))
        ]

    def classic_checks(self) -> list[Check]:
        """Read the checks that classic branch protection requires of the base."""
        required = fields(self.branch.get("protection")).get("required_status_checks")
        checks = listed(fields(required).get("checks"))
        return [spelled(fields(check), "app_id", "classic") for check in checks]

    def environment(self) -> Mapping[str, object] | None:
        """Read the environment of the operator's secrets, None where none is."""
        answer = self.read(f"environments/{ENVIRONMENT}")
        if answer.status == http.client.NOT_FOUND:
            return None
        return fields(told(answer))

    def takes(self, environment: Mapping[str, object]) -> list[str]:
        """Name what may use *environment*, `every branch` where no rule says."""
        rule = fields(environment.get("deployment_branch_policy"))
        if rule.get("protected_branches"):
            # By GitHub's docs, all may in a repo that protects none.
            return ["every protected branch, or every branch where none is protected"]
        if not rule.get("custom_branch_policies"):
            return ["every branch"]
        path = f"environments/{ENVIRONMENT}/deployment-branch-policies?per_page=100"
        said = fields(told(self.read(path)))
        return [
            let_in(one.get("type"), one.get("name"))
            for one in map(fields, listed(said.get("branch_policies")))
        ]

    @cached_property
    def _config(self) -> Mapping[str, object]:
        """The host's config of the runner, empty where it has none."""
        try:
            return tomllib.loads(self.files.read(CONFIG))
        except tomllib.TOMLDecodeError:
            msg = f"`{CONFIG}` is no valid TOML"
            raise UnknownError(msg) from None

    def label(self, key: str) -> str:
        """Read the runner's label for *key*, its own where none is named."""
        labels = self._config.get("labels", {})
        label = fields(labels).get(key, LABELS[key])
        if not isinstance(labels, dict) or not isinstance(label, str):
            msg = f"`labels.{key}` in `{CONFIG}` is no text"
            raise UnknownError(msg)
        return label

    def hold_paths(self) -> list[str]:
        """Read what the runner holds for the operator, its config always among it."""
        ci = self._config.get("ci", {})
        paths = fields(ci).get("hold_paths", [])
        held = [path for path in listed(paths) if isinstance(path, str)]
        if not isinstance(ci, dict) or held != paths:
            msg = f"`ci.hold_paths` in `{CONFIG}` is no list of texts"
            raise UnknownError(msg)
        return list(dict.fromkeys([*held, CONFIG]))

    def settings(self) -> Mapping[str, object]:
        """Read how a pull request may land on the base, as GraphQL.

        REST shows the settings only to a token that may write, and no queue,
        linear history, signed commits or approvals that classic branch protection
        asks for.
        """
        ref = f"refs/heads/{self._base}"
        repo = self._query(SETTINGS, {"base": self._base, "ref": ref})
        switches = (repo.get("autoMergeAllowed"), repo.get("mergeCommitAllowed"))
        if not all(isinstance(on, bool) for on in switches):
            raise UnknownError(QUERY_FAILED)
        return repo

    def _query(
        self, query: str, variables: Mapping[str, object]
    ) -> Mapping[str, object]:
        """Return the repo as GraphQL answers *query* on it."""
        owner, _, name = self._name.partition("/")
        given = {"owner": owner, "name": name, **variables}
        url = os.environ["GITHUB_GRAPHQL_URL"]
        asked = {"query": query, "variables": given}
        said = fields(told(ask("POST", url, self._token, asked)))
        if said.get("errors"):
            raise UnknownError(QUERY_FAILED)
        return fields(fields(said.get("data")).get("repository"))


def spelled(check: Mapping[str, object], app: str, by: str) -> Check:
    """Spell a required *check*, the id under *app* that of who must report it."""
    at = check.get(app)
    pinned = at if isinstance(at, int) and at > 0 else None
    return {"name": str(check.get("context", "")), "app_id": pinned, "by": by}


def ruled_checks(rules: Sequence[Mapping[str, object]]) -> list[Check]:
    """List each check that *rules* require, one that two rules require once."""
    found: list[Check] = []
    for rule in rules:
        if rule.get("type") != "required_status_checks":
            continue
        for check in listed(
            fields(rule.get("parameters")).get("required_status_checks")
        ):
            one = spelled(fields(check), "integration_id", "ruleset")
            if one not in found:
                found.append(one)
    return found


def forbids(rule: Mapping[str, object]) -> bool:
    """Say whether *rule*, of a ruleset, forbids merge commits, as the runner judges."""
    kind, parameters = rule.get("type"), fields(rule.get("parameters"))
    if kind == "merge_queue":
        return parameters.get("merge_method") != "MERGE"
    if kind == "pull_request":
        # A rule that names no methods allows each.
        methods = parameters.get("allowed_merge_methods")
        return methods is not None and "merge" not in listed(methods)
    return kind == "required_linear_history"


def classic_rule(settings: Mapping[str, object] | None) -> Mapping[str, object]:
    """Return what classic branch protection asks of the base, as *settings* say."""
    return fields(fields((settings or {}).get("ref")).get("refUpdateRule"))


def review_rules(
    rules: Sequence[Mapping[str, object]] | None,
) -> list[Mapping[str, object]]:
    """List what each ruleset asks of a pull request, as its parameters say."""
    return [
        fields(rule.get("parameters"))
        for rule in rules or ()
        if rule.get("type") == "pull_request"
    ]


def untold(
    rules: Sequence[Mapping[str, object]] | None,
    settings: Mapping[str, object] | None,
    unknown: Unknown,
) -> str | None:
    """Say why the base may have a rule that is not seen, None where all are told."""
    if rules is None:
        return unknown["required_checks"]
    if settings is None:
        return unknown["auto_merge"]
    if settings.get("ref") is None:
        return "GitHub shows no such branch"
    return None


def forbidding(
    rules: Sequence[Mapping[str, object]] | None,
    settings: Mapping[str, object] | None,
    queue: str | None,
    unknown: Unknown,
) -> list[dict[str, object]] | None:
    """List each kind of rule that forbids merge commits on the base.

    *rules* and *settings* are None where GitHub did not tell them. One rule
    found settles it, so only an empty list needs all of them told.
    """
    kinds = dict.fromkeys(rule.get("type") for rule in rules or () if forbids(rule))
    found: list[dict[str, object]] = [{"rule": at, "by": "ruleset"} for at in kinds]
    if classic_rule(settings).get("requiresLinearHistory"):
        found.append({"rule": "required_linear_history", "by": "classic"})
    if found:
        return found
    why = untold(rules, settings, unknown)
    if why is None and queue == "classic":
        why = "how a queue of classic branch protection merges is not told"
    if why is None:
        return []
    unknown["merge_commits.forbidden_by"] = why
    return None


def signing(
    rules: Sequence[Mapping[str, object]] | None,
    settings: Mapping[str, object] | None,
    unknown: Unknown,
) -> list[str] | None:
    """List each kind of rule that asks for signed commits on the base."""
    found: list[str] = []
    if any(rule.get("type") == "required_signatures" for rule in rules or ()):
        found.append("ruleset")
    if classic_rule(settings).get("requiresSignatures"):
        found.append("classic")
    why = None if found else untold(rules, settings, unknown)
    if why is None:
        return found
    unknown["signed_commits.required_by"] = why
    return None


def owner_facts(
    repo: Repo, rules: Sequence[Mapping[str, object]] | None, unknown: Unknown
) -> CodeOwners:
    """Name each hold path without an owner, where a ruleset asks for its review.

    That is what a launch refuses, and it reads rulesets alone.
    """
    of_required, of_unowned = "code_owners.required", "code_owners.unowned"
    if rules is None:
        why = unknown["required_checks"]
        unknown.update({of_required: why, of_unowned: why})
        return {"required": None, "unowned": None}
    if not any(rule.get("require_code_owner_review") for rule in review_rules(rules)):
        return {"required": False, "unowned": []}
    unowned = unknown.unless_told(
        lambda: list(uncovered(repo.files, repo.hold_paths())), of_unowned
    )
    return {"required": True, "unowned": unowned}


class Approvals(TypedDict):
    """Which rules ask for approvals, and whether a session's would do."""

    required_by: list[str] | None
    session_can_give: bool | None
    todo: list[str]


def approval_facts(
    repo: Repo,
    rules: Sequence[Mapping[str, object]] | None,
    settings: Mapping[str, object] | None,
    unknown: Unknown,
) -> Approvals:
    """Read whether a session's approval is one that the base asks for.

    GitHub counts the App's on what a person opened. It takes no App as a code
    owner, so an owner's review asked on every path is what a session cannot give.
    """
    of_required, of_session = "approvals.required_by", "approvals.session_can_give"
    asked = review_rules(rules)
    classic = classic_rule(settings)
    by: list[str] = []
    # A rule that asks it of the last push asks for one though its count is 0.
    if any(
        rule.get("required_approving_review_count")
        or rule.get("require_last_push_approval")
        for rule in asked
    ):
        by.append("ruleset")
    if classic.get("requiredApprovingReviewCount"):
        by.append("classic")
    of_owner = classic.get("requiresCodeOwnerReviews") or any(
        rule.get("require_code_owner_review") for rule in asked
    )
    why = untold(rules, settings, unknown)
    if not by:
        if why is None:
            return {"required_by": [], "session_can_give": False, "todo": []}
        unknown.update({of_required: why, of_session: why})
        return {"required_by": None, "session_can_give": None, "todo": []}
    can: bool | None = True
    if of_owner:
        covered = unknown.unless_told(lambda: covers_all(repo.files), of_session)
        can = None if covered is None else not covered
    elif why is not None:
        unknown[of_session] = why
        can = None
    todo = [open_to_sessions(by[0])] if can else []
    return {"required_by": by, "session_can_give": can, "todo": todo}


def open_to_sessions(kind: str) -> str:
    """Say how to have an approval be a person's, by a rule of *kind* on the base."""
    return (
        "A session of the runner's can give an approval that the base asks for, as"
        " GitHub counts the App's on a pull request that a person opened. It stops"
        " nothing, and the runner's own pull requests are not affected. To have a"
        " person approve, give `CODEOWNERS` a line that covers every path, such as"
        " `* @<you or a team>`, with people or teams as owners and no later line"
        f" without one, and under {RULES_AT[kind]}, tick Require review from Code"
        " Owners in the rule of the base; the runner's own pull requests then wait"
        " for an owner too, and an owner's for a second one or a bypass, as GitHub"
        " lets nobody approve their own. Asking for an approval of the most recent push"
        " (`require_last_push_approval`) does not close it, as the App is not the"
        " one who pushed."
    )


def pin_facts(
    repo: Repo,
    plan: bool | None,  # noqa: FBT001 — a fact, not a switch
    checks: Sequence[Check] | None,
    queue: str | None,
    unknown: Unknown,
) -> Pins | None:
    """Work out what ties the base's checks to their Apps, None if not told."""

    def queued() -> bool:
        if queue is None:
            raise UnknownError(unknown["merge_queue"])
        return queue != "none"

    def read() -> Pins:
        if plan is None or checks is None:
            raise UnknownError(unknown["required_checks"])
        return judge(repo, os.environ["BASE"], checks, plan=plan, queued=queued)

    return unknown.unless_told(read, "pins")


class Gates(TypedDict):
    """The gates of the base, and how a pull request lands there."""

    plan: dict[str, bool | None]
    auto_merge: object
    required_checks: list[Check] | None
    test_gate: bool | None
    merge_queue: str | None
    merge_commits: dict[str, object]
    signed_commits: dict[str, list[str] | None]
    code_owners: CodeOwners
    approvals: Approvals
    pins: Pins | None


def repo_facts(repo: Repo, unknown: Unknown) -> Gates:
    """Read the gates of the base, and how a pull request lands there."""
    plan = rules = checks = test_gate = None
    queued = False
    ruled = unknown.unless_told(
        repo.rules, "plan.required_checks", "required_checks", "test_gate"
    )
    if ruled is not None:
        plan, rules = ruled
        checks = ruled_checks(rules)
        queued = any(rule.get("type") == "merge_queue" for rule in rules)
        # The runner reads rulesets alone, so a check that classic branch
        # protection requires gates nothing for it.
        test_gate = any(check["name"] != REVIEW_CHECK for check in checks)
        if plan:
            classic = unknown.unless_told(repo.classic_checks, "required_checks")
            checks = None if classic is None else checks + classic
    settings = unknown.unless_told(repo.settings, "auto_merge", "merge_commits.allowed")
    auto_merge = None if settings is None else settings["autoMergeAllowed"]
    merge_commit = None if settings is None else settings["mergeCommitAllowed"]
    # GitHub sells rules and auto-merge on private repos in the same plans, and
    # a plan without them leaves the setting off, whoever switches it on.
    plan_merges = True if auto_merge and plan is None else plan
    if plan_merges is None:
        unknown["plan.auto_merge"] = unknown["plan.required_checks"]
    queue = None
    if queued:
        queue = "ruleset"
    elif settings is None:
        unknown["merge_queue"] = unknown["auto_merge"]
    elif settings.get("mergeQueue") is None:
        queue = "none"
    elif plan is None:
        unknown["merge_queue"] = "there is one, but not known by which kind of rule"
    else:
        queue = "classic"
    return {
        "plan": {"required_checks": plan, "auto_merge": plan_merges},
        "auto_merge": auto_merge,
        "required_checks": checks,
        "test_gate": test_gate,
        "merge_queue": queue,
        "merge_commits": {
            "allowed": merge_commit,
            "forbidden_by": forbidding(rules, settings, queue, unknown),
        },
        "signed_commits": {"required_by": signing(rules, settings, unknown)},
        "code_owners": owner_facts(repo, rules, unknown),
        "approvals": approval_facts(repo, rules, settings, unknown),
        "pins": pin_facts(repo, plan, checks, queue, unknown),
    }


def workflow_facts(
    repo: Repo, checks: Sequence[Check] | None, unknown: Unknown
) -> Workflows:
    """Look through the workflow files on the base, all but the runner's own.

    What one of them holds is told though another could not be read.
    """
    of_bots = "workflows.shut_out"
    of_dispatch = "workflows.untyped_dispatch"
    of_machines = "workflows.own_machines_only"
    names = unknown.unless_told(
        lambda: repo.files.names(DIRECTORY), of_bots, of_dispatch, of_machines
    )
    if names is None:
        return {"shut_out": None, "untyped_dispatch": None, "own_machines_only": None}
    texts: dict[str, str] = {}
    unread: list[str] = []
    for name in names:
        if name == OWN or not name.endswith((".yml", ".yaml")):
            continue
        file = f"{DIRECTORY}/{name}"
        try:
            texts[file] = repo.files.read(file)
        except UnknownError as why:
            unread.append(str(why))
    required = None if checks is None else {check["name"] for check in checks}
    found = look_through(texts, required)
    unread += found.unread

    def settled(fact: str, told: T, unsure: Sequence[str]) -> T | None:
        """Return *told*, or None where it is nothing and may be more."""
        if told or not unsure:
            return told
        unknown[fact] = unsure[0]
        return None

    unsure = [*unread, *found.machines_unsure]
    standard = settled(of_machines, found.standard, unsure)
    return {
        "shut_out": settled(of_bots, found.shut_out, unread + found.bots_unsure),
        "untyped_dispatch": settled(of_dispatch, found.untyped_dispatch, unread),
        "own_machines_only": None
        if standard is None
        else not standard and found.jobs > 0,
    }


def organization_facts(token: str, unknown: Unknown) -> Organization | None:
    """Ask GitHub what the repo's organization allows, None where a person owns it.

    The operator's *token* is asked, as the job's own can never tell.
    """
    env = os.environ
    if env["OWNER_TYPE"] != "Organization":
        return None
    name, _, _ = env["GITHUB_REPOSITORY"].partition("/")
    return {
        "name": name,
        "self_hosted_runners": unknown.unless_told(
            lambda: takes_runners(token, name), "organization.self_hosted_runners"
        ),
        "machine_budget": unknown.unless_told(
            lambda: machine_budget(token, name), "organization.machine_budget"
        ),
    }


def as_owner(token: str, path: str) -> Mapping[str, object]:
    """Read *path*, which GitHub shows to an organization's owner alone."""
    if not token or not sendable(token):
        msg = "there is no token to ask GitHub with"
        raise UnknownError(msg)
    answer = ask("GET", f"{os.environ['GITHUB_API_URL']}/{path}", token)
    return fields(told(answer))


def takes_runners(token: str, organization: str) -> bool:
    """Say whether *organization* lets this repo have a self-hosted runner."""
    path = f"orgs/{organization}/actions/permissions/self-hosted-runners"
    lets = as_owner(token, path).get("enabled_repositories")
    if lets in ("all", "none"):
        return lets == "all"
    if lets != "selected":
        msg = "GitHub's answer names no repositories"
        raise UnknownError(msg)
    said = as_owner(token, f"{path}/repositories?per_page=100")
    found = [fields(one).get("full_name") for one in listed(said.get("repositories"))]
    if os.environ["GITHUB_REPOSITORY"] in found:
        return True
    if said.get("total_count") != len(found):
        msg = "GitHub lists more repositories than it is asked for"
        raise UnknownError(msg)
    return False


def machine_budget(token: str, organization: str) -> int | str:
    """Return the least budget, in dollars, that stops GitHub's machines here.

    That is `none` where no budget stops them, and `free` on a public repo, whose
    jobs cost nothing on the machines that the workflow asks for.
    """
    if os.environ["PRIVATE"] != "true":
        return "free"
    path = f"organizations/{organization}/settings/billing/budgets?per_page=100"
    said = as_owner(token, path)
    if said.get("has_next_page") or not isinstance(said.get("budgets"), list):
        msg = "GitHub's answer does not list every budget"
        raise UnknownError(msg)
    repo = os.environ["GITHUB_REPOSITORY"]
    amounts: list[int] = []
    for budget in map(fields, listed(said["budgets"])):
        # GitHub's docs have one name in the schema and a list in the example.
        products = [
            budget.get("budget_product_sku"),
            *listed(budget.get("budget_product_skus")),
        ]
        amount = budget.get("budget_amount")
        if not any(products) or not isinstance(amount, int | float):
            msg = "GitHub's answer has a budget without its product or its amount"
            raise UnknownError(msg)
        if (
            budget.get("prevent_further_usage")
            and ("actions" in products or "actions_linux" in products)
            and (
                budget.get("budget_scope") in ("organization", "enterprise")
                or budget.get("budget_entity_name") in (repo, repo.partition("/")[2])
            )
        ):
            amounts.append(math.ceil(amount))
    return min(amounts, default="none")


class Environment(TypedDict):
    """Whether the base alone gets the operator's secrets, and what makes it so."""

    name: str
    present: bool | None
    base_alone: bool | None
    repo_secrets: list[str]
    todo: list[str]


def environment_facts(  # noqa: PLR0913 — two of them say where the secrets lie
    repo: Repo,
    base: str,
    outside: list[str],
    missing: list[str],
    unknown: Unknown,
    *,
    plan: object,
) -> Environment:
    """Read whether *base* alone gets the operator's secrets, and say what to do.

    *outside* names those that a job without the environment sees too, *missing*
    those that no job sees. Where *plan* is False the repo has no environments,
    whatever GitHub still shows.
    """
    facts: Environment = {
        "name": ENVIRONMENT,
        "present": False,
        "base_alone": False,
        "repo_secrets": outside,
        "todo": [],
    }
    todo = facts["todo"]
    if plan is False:
        todo.append(
            "GitHub keeps no environment for a private repo on this plan, so whoever"
            " can push a branch can read your two secrets: take GitHub Pro or Team, or"
            " let nobody push whom you would not have administer the repo."
        )
        return facts
    of_present, of_alone = "environment.present", "environment.base_alone"
    where = "Settings → Environments"
    environment = unknown.unless_told(repo.environment, of_present, of_alone)
    if of_present in unknown:
        facts["present"] = facts["base_alone"] = None
    elif environment is None:
        todo.append(
            f"This repo has no environment `{ENVIRONMENT}`: make it under {where},"
            f" let the branch `{base}` alone use it, and put your two secrets in it."
        )
    else:
        facts["present"] = True
        takes = unknown.unless_told(lambda: repo.takes(environment), of_alone)
        alone = None if takes is None else takes == [let_in("branch", base)]
        facts["base_alone"] = alone
        if alone is False:
            todo.append(
                f"The environment `{ENVIRONMENT}` takes"
                f" {', '.join(takes or ['no branch'])}: under {where} →"
                f" {ENVIRONMENT} → Deployment branches and tags, choose Selected"
                f" branches and tags, and leave one rule there, the branch `{base}`."
            )
    # What makes the environment puts both in it, so it is said once.
    if missing and facts["present"] is not False:
        names = " and ".join(f"`{name}`" for name in missing)
        todo.append(
            f"This repo has no secret {names}: add it to the environment"
            f" `{ENVIRONMENT}` under {where}."
        )
    if outside:
        names = " and ".join(f"`{name}`" for name in outside)
        todo.append(
            f"Every branch can read {names}, kept as a secret of the repo or of its"
            f" organization: add it to the environment `{ENVIRONMENT}` under"
            f" {where}, then delete it where it is now."
        )
    return facts


class Label(TypedDict):
    """A label as the workflow is filled in with it, and as the config names it."""

    workflow: str
    config: str | None
    same: bool | None


def ascii_folded(label: str) -> bytes:
    """Fold the case of *label* as jq's `ascii_downcase` does, which leaves an Ü."""
    return label.encode().lower()


def label_facts(
    repo: Repo, key: str, folded: Callable[[str], object], unknown: Unknown
) -> Label:
    """Hold the workflow's label for *key* against the config's, each *folded*."""
    workflow = given(f"{key}-label")
    config = unknown.unless_told(
        lambda: repo.label(key), f"{key}_label.config", f"{key}_label.same"
    )
    same = None if config is None else folded(config) == folded(workflow)
    return {"workflow": workflow, "config": config, "same": same}


def expiry(viewer: Answer, runners: Answer | None) -> str:
    """Return when the token that got both answers expires, in UTC, or `never`.

    Only two answers without a date make it `never`, as GitHub errs in the date.
    """
    answers = [viewer] if runners is None else [viewer, runners]
    said = [answer.headers[EXPIRES] for answer in answers if EXPIRES in answer.headers]
    if not said:
        if runners is None or runners.status >= http.client.INTERNAL_SERVER_ERROR:
            msg = "one answer of GitHub's had no date, and the other never came"
            raise UnknownError(msg)
        return "never"
    for text in said:
        try:
            at = datetime.strptime(
                text.replace(" UTC", " +0000"), "%Y-%m-%d %H:%M:%S %z"
            )
        except ValueError:
            continue
        if at > datetime.now(UTC) + NEAR:
            return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    msg = "GitHub gave a date that is no expiry, or one within ten minutes"
    raise UnknownError(msg)


def sendable(token: str) -> bool:
    """Say whether a header can hold *token*. A text that none can is no token."""
    return token.isascii() and token.isprintable()


def introduce(token: str) -> Answer | None:
    """Return GitHub's answer to *token*, None where it refuses it."""
    if not token:
        msg = "the secret is missing"
        raise UnknownError(msg)
    if not sendable(token):
        return None
    query = {"query": "query { viewer { login } }"}
    # GraphQL, which had the right expiry where REST had not.
    answer = ask("POST", os.environ["GITHUB_GRAPHQL_URL"], token, query)
    if answer.status == http.client.UNAUTHORIZED:
        return None
    told(answer)
    return answer


def administers(answer: Answer) -> bool:
    """Say whether *answer*, to a list of the runners, went to an administrator.

    That the token may write too, only a write shows.
    """
    message = str(answer.body.get("message", ""))
    if answer.status == http.client.NOT_FOUND or "not accessible by" in message:
        return False
    told(answer)
    return True


def operator_facts(token: str, unknown: Unknown) -> dict[str, object]:
    """Ask GitHub about the operator's own *token*, with that token."""
    accepted = administration = expires = None
    of_accepted, of_administration, of_expires = (
        f"operator_token.{fact}" for fact in ("accepted", "administration", "expires")
    )
    rest = (of_administration, of_expires)
    viewer = unknown.unless_told(lambda: introduce(token), of_accepted, *rest)
    if viewer is not None:
        accepted = True
        runners = unknown.unless_told(
            lambda: read(token, "actions/runners?per_page=1"),
            of_administration,
        )
        if runners is not None:
            administration = unknown.unless_told(
                lambda: administers(runners), of_administration
            )
        expires = unknown.unless_told(lambda: expiry(viewer, runners), of_expires)
    elif of_accepted not in unknown:
        accepted = False
        unknown.update(dict.fromkeys(rest, "GitHub does not accept the token"))
    return {
        "present": bool(token),
        "accepted": accepted,
        "administration": administration,
        "expires": expires,
    }


def facts(token: str) -> dict[str, object]:
    """Read all that the report says."""
    env = os.environ
    claude = env["CLAUDE_TOKEN_PRESENT"]
    there = {
        "TWENTYFOURDEV_OPERATOR_TOKEN": bool(token),
        "TWENTYFOURDEV_CLAUDE_TOKEN": claude == "true",
    }
    unknown = Unknown()
    repo = Repo(env["JOB_TOKEN"], env["BASE"])
    operator = operator_facts(token, unknown)
    gates = repo_facts(repo, unknown)
    checks = gates["required_checks"]
    environment = environment_facts(
        repo,
        env["BASE"],
        env["REPO_SECRETS"].split(),
        [name for name, present in there.items() if not present],
        unknown,
        plan=gates["plan"]["required_checks"],
    )
    workflows = workflow_facts(repo, checks, unknown)
    organization = organization_facts(token, unknown)
    return {
        "version": VERSION,
        "base": env["BASE"],
        "operator_token": operator,
        "claude_token": {"present": claude == "true"},
        # GitHub finds a label by its name in any case.
        "ready_label": label_facts(repo, "ready", str.casefold, unknown),
        # The hourly look finds this one among a pull request's own, by jq.
        "human_label": label_facts(repo, "human", ascii_folded, unknown),
        "environment": environment,
        **gates,
        "workflows": workflows,
        "organization": organization,
        "todo": [
            *gate_stops(
                gates["signed_commits"]["required_by"],
                gates["merge_queue"],
                checks,
                gates["code_owners"],
            ),
            *workflow_stops(workflows),
            *organization_stops(organization),
        ],
        "look_at": pages(organization),
        "unknown": unknown,
    }


def make(change: Change, token: str) -> str:
    """Ask GitHub for *change* with the operator's *token*; return what it said."""
    if not sendable(token):
        return "The secret with your own token holds a text that is no token"
    try:
        answer = ask("POST", at_repo("rulesets"), token, change["ruleset"])
    except UnknownError as lost:
        return str(lost)
    if answer.status == http.client.CREATED:
        env = os.environ
        repo = env["GITHUB_REPOSITORY"]
        rulesets = f"{env['GITHUB_SERVER_URL']}/{repo}/settings/rules"
        tell(
            "notice",
            f"GitHub took the ruleset `{NAME}`. Deleting it undoes the change:"
            f" {rulesets}/{answer.body.get('id')}",
        )
    why = json.dumps([answer.body.get("message"), answer.body.get("errors")])
    return f"GitHub answered {answer.status} {why}"


def pins_of(found: Mapping[str, object]) -> Pins | None:
    """Return what the report *found* says of the pin."""
    return cast("Pins | None", found["pins"])


def pin(
    code: str, found: dict[str, object], token: str
) -> tuple[dict[str, object], str | None]:
    """Make the change that *code* names, where *found* needs it.

    Returns the report of the repo as it is then, and why the step failed.
    """
    change = asked_for(code, pins_of(found))
    if change is None or isinstance(change, str):
        return found, change
    said = make(change, token)
    # Whatever GitHub said, the base tells whether the change holds.
    found = facts(token)
    after = pins_of(found)
    if after is None or not after["pinned"]:
        return found, f"{said}, and the base's checks are not seen to be tied."
    return found, None


def show(found: Pins | None) -> None:
    """Tell the operator what is left to change, on the run's own page."""
    if found is None:
        return
    for why in found["blocked"]:
        tell("warning", f"This repo is not ready: {why}")
    change = found["change"]
    if change is not None:
        ties = ", ".join(
            f"`{tied['name']}` from {tied['app']} (App {tied['app_id']})"
            for tied in change["checks"]
        )
        # The run reports it on the pull requests it reviewed alone.
        shut = (
            f" Once `{REVIEW_CHECK}` is required, a pull request that the runner did"
            " not review, a person's or a bot's, merges only by that bypass."
            if any(tied["name"] == REVIEW_CHECK for tied in change["checks"])
            else ""
        )
        tell(
            "notice",
            f"This repo needs one more ruleset, `{NAME}`, which requires each check"
            f" from its App alone: {ties}. The log has it word for word, under"
            f" `pins`. Admins of the repo can bypass it on a pull request.{shut} To"
            " have it made with your own token,"
            f" run this workflow again with `pin` set to {change['code']}",
        )


def show_labels(ready: Label, human: Label) -> None:
    """Tell the operator where a machine would be rented for nothing to do."""
    for key, found, harm in (
        (
            "ready",
            ready,
            (
                "its workflow rents a machine for issues labelled"
                f" `{ready['workflow']}`, and the runner picks those labelled"
                f" `{ready['config']}`"
            ),
        ),
        (
            "human",
            human,
            (
                "its workflow rents a machine, hour after hour, for a pull request"
                f" that waits for you, unless it is labelled `{human['workflow']}`,"
                f" and the runner labels those `{human['config']}`"
            ),
        ),
    ):
        if found["same"] is False:
            tell(
                "warning",
                f"This repo is not ready: {harm}, its `labels.{key}` in `{CONFIG}`."
                f" Make that one `{found['workflow']}`, or have the workflow filled in"
                f" again for `{found['config']}`.",
            )


def report() -> None:
    env = os.environ
    site = address("site")
    token = env["OPERATOR_TOKEN"].strip()
    # GitHub masks these itself.
    keep(token, env["JOB_TOKEN"])
    provable()
    found = facts(token)
    failed = None
    code = env["PIN"].strip()
    if code:
        found, failed = pin(code, found, token)
    # First, so that a site that does not answer costs the operator nothing.
    say(json.dumps(found, indent=2))
    show(pins_of(found))
    show_labels(
        cast("Label", found["ready_label"]), cast("Label", found["human_label"])
    )
    for line in cast("Environment", found["environment"])["todo"]:
        tell("warning", line)
    for line in cast("Approvals", found["approvals"])["todo"]:
        tell("warning", line)
    for line in cast("list[str]", found["todo"]):
        tell("warning", line)
    for line in cast("list[str]", found["look_at"]):
        tell("notice", line)
    if failed is not None:
        tell("error", failed)
    deliver(site, found)
    if failed is not None:
        msg = "The required checks were not pinned: see the error above."
        raise StepError(msg)


def deliver(site: str, found: Mapping[str, object]) -> None:
    """Send the report to 24dev's *site*, with GitHub's proof of which job sends it."""
    body = {"proof": prove(AUDIENCE), "report": found}
    try:
        answer = call("POST", f"{site}/readiness", body=body)
    except NoAnswerError as lost:
        msg = f"24dev's site gave no answer ({lost}). The report is above."
        raise StepError(msg) from None
    if answer.status != http.client.NO_CONTENT:
        msg = (
            f"24dev's site did not take the report: it answered {answer.status}."
            " The report is above."
        )
        raise StepError(msg)
    say("24dev's site has the report.")


if __name__ == "__main__":
    sys.exit(run(report))
