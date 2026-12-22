"""What this package asks `gh` about a PR it already knows, once pr-discover found it.

Everything here is deterministic - head SHA, marker lookup, and the before/after
comment diff. None of it needs an AI, so the dashboard can show a full verdict table
before spending a single token.

The summary marker follows the pr-review-loop skill; the older `head=` marker follows
the review-pr-branches skill.
"""

from __future__ import annotations

import json
import re
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from .models import Classification, PostedComment, PostKind, SkipReason, Verdict

GH_TIMEOUT_SEC = 120

# `<!-- review-pr-branches: head=<sha> -->`; the passed-reply marker carries
# `passed-comment=` before `head=`, so this pattern must not match it.
REVIEW_MARKER_RE = re.compile(
    r"<!--[\s]*review-pr-branches:[\s]*head=([0-9a-fA-F]{7,40})[\s]*-->"
)
PASSED_MARKER_RE = re.compile(
    r"<!--[\s]*review-pr-branches:[\s]*passed-comment=\d+[\s]+head="
)
# The pr-review-loop skill writes this marker at the top of its one summary comment.
SUMMARY_MARKER_RE = re.compile(
    r"<!-- pr-review-findings-summary: schema=v1 ([^>]*)-->"
)
CLASSIFICATION_RE = re.compile(r"^\s*\*\*(blocking|non-blocking|blocking-question)\*\*")


class GhError(RuntimeError):
    """A gh call failed, timed out, or returned output we cannot use."""


def run_gh(args: list[str], label: str | None = None) -> str:
    """`label` stands in for the args in error text, e.g. to hide a long query."""
    command = label or " ".join(args)
    try:
        process = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_SEC,
        )
    except FileNotFoundError as error:
        raise GhError("gh not found on PATH") from error
    except OSError as error:
        raise GhError(f"cannot run gh: {error}") from error
    except subprocess.TimeoutExpired as error:
        raise GhError(
            f"gh {command} timed out after {GH_TIMEOUT_SEC}s"
        ) from error
    if process.returncode != 0:
        detail = (process.stderr or process.stdout).strip().splitlines()
        raise GhError(
            f"gh {command} failed: {detail[-1] if detail else 'no output'}"
        )
    return process.stdout


def run_gh_json(args: list[str], label: str | None = None):
    output = run_gh(args, label).strip()
    if not output:
        return None
    try:
        return json.loads(output)
    except json.JSONDecodeError as error:
        raise GhError(
            f"gh {label or ' '.join(args)} returned non-JSON output: {error}"
        ) from error


@contextmanager
def reading_reply(command: str):
    """Only a GhError stays with one PR; any other error would end the daemon."""
    try:
        yield
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise GhError(f"gh {command} returned an unexpected reply: {error!r}") from error


def get_marker_sha(comment_bodies: list[str]) -> str | None:
    """Latest `<!-- review-pr-branches: head=<sha> -->` in chronological comments."""
    for body in reversed(comment_bodies):
        match = REVIEW_MARKER_RE.search(body or "")
        if match:
            return match.group(1)
    return None


def decide_verdict(head_sha: str, marker_sha: str | None) -> Verdict:
    if marker_sha is None:
        return Verdict.FULL
    if marker_sha.lower() == head_sha.lower():
        return Verdict.SKIP
    return Verdict.INCREMENTAL


@dataclass
class GateSnapshot:
    title: str
    author: str
    head_sha: str
    marker_sha: str | None
    # How far my review summary read the discussion; None = the marker is an older one.
    scanned_through: str | None = None


def get_gate_snapshot(url: str) -> GateSnapshot:
    """Title, author, head sha, and the latest review marker, in one gh call.

    My review summary goes before the older marker, whichever came last.
    """
    payload = run_gh_json(
        ["pr", "view", url, "--json", "title,author,headRefOid,comments"]
    )
    with reading_reply(f"pr view {url}"):
        comments = payload.get("comments") or []
        author = payload.get("author") or {}
        marker_sha = get_marker_sha([comment.get("body", "") for comment in comments])
        scanned_through = None
        for comment in comments:
            match = SUMMARY_MARKER_RE.search(comment.get("body", ""))
            if match and comment["viewerDidAuthor"]:
                fields = dict(
                    field.partition("=")[::2] for field in match.group(1).split()
                )
                marker_sha = fields.get("reviewed-head")
                scanned_through = fields.get("discussion-scanned-through", "none")
        return GateSnapshot(
            title=payload.get("title", ""),
            author=author.get("login", ""),
            head_sha=payload["headRefOid"],
            marker_sha=marker_sha,
            scanned_through=scanned_through,
        )


def query_pull_request(repo: str, number: int, query: str, label: str) -> dict:
    """The `pullRequest` of a one-page GraphQL query; read it in `reading_reply`."""
    owner, name = repo.split("/", 1)
    payload = run_gh_json(
        [
            "api",
            "graphql",
            "-f",
            f"owner={owner}",
            "-f",
            f"repo={name}",
            "-F",
            f"number={number}",
            "-f",
            f"query={query}",
        ],
        label=label,
    )
    return payload["data"]["repository"]["pullRequest"]


# Not updatedAt: GitHub also moves it when nobody edited the text, so the gate would
# start agents for nothing. Not createdAt: a draft inline comment keeps its draft time.
POST_FIELDS = "viewerDidAuthor author { __typename login } body publishedAt lastEditedAt"
# last: 100 is one page: an edit to an older comment or review goes unnoticed.
DISCUSSION_QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      comments(last: 100) { nodes { %s } }
      reviews(last: 100) { nodes { %s comments(first: 100) { nodes { %s } } } }
    }
  }
}""" % (POST_FIELDS, POST_FIELDS, POST_FIELDS)


def get_has_new_discussion(
    repo: str, number: int, scanned_through: str, ignored_authors: list[str]
) -> bool:
    """Whether someone else wrote or edited text after `scanned_through`.

    `ignored_authors` are automation accounts GitHub does not type as a Bot. Thread
    replies are inline comments of a review. Resolving a thread is not text, so it is not
    seen here.
    """
    ignored_logins = {login.lower() for login in ignored_authors}
    label = "api graphql (discussion query)"
    with reading_reply(label):
        pull_request = query_pull_request(repo, number, DISCUSSION_QUERY, label)
        posts = list(pull_request["comments"]["nodes"])
        for review in pull_request["reviews"]["nodes"]:
            posts += [review, *review["comments"]["nodes"]]
        post_times = [
            max(
                _parse_time(time)
                for time in (post["publishedAt"], post["lastEditedAt"])
                if time
            )
            for post in posts
            if not post["viewerDidAuthor"]
            # A deleted account has no author; it still counts as someone else.
            and not (
                post["author"]
                and (
                    post["author"]["__typename"] == "Bot"
                    or post["author"]["login"].lower() in ignored_logins
                )
            )
            and post["body"].strip()
        ]
    if scanned_through == "none":
        return bool(post_times)
    try:
        return any(time > _parse_time(scanned_through) for time in post_times)
    except (TypeError, ValueError) as error:
        raise GhError(
            f"unreadable discussion-scanned-through in my summary: {scanned_through}"
        ) from error


def _parse_time(text: str) -> datetime:
    # Python 3.10 cannot read the `Z` GitHub writes.
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


# Same two queries as the fix-pr skill's Detect step; change them together.
# Not timelineItems: a review that only replies to an existing thread is missing
# from the timeline, and so would its eyes.
EYES_QUERY_TEMPLATE = """
query($owner: String!, $repo: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      %s(first: 100, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { %s }
      }
    }
  }
}"""
MARK_FIELDS = "id reactionGroups { content viewerHasReacted }"
EYES_QUERIES = {
    "comments": EYES_QUERY_TEMPLATE % ("comments", MARK_FIELDS),
    "reviews": EYES_QUERY_TEMPLATE
    % ("reviews", f"{MARK_FIELDS} comments(first: 100) {{ nodes {{ {MARK_FIELDS} }} }}"),
}
# One line per issue comment, review, or inline comment carrying my eyes.
MY_EYES_JQ = (
    ".data.repository.pullRequest[].nodes[] | ., .comments.nodes[]?"
    ' | select(any(.reactionGroups[]?; .content == "EYES" and .viewerHasReacted))'
    " | .id"
)


def get_pending_eyes_count(repo: str, number: int) -> int:
    """How many comments, reviews, and inline comments carry the gh login's eyes."""
    owner, name = repo.split("/", 1)
    count = 0
    for connection, query in EYES_QUERIES.items():
        output = run_gh(
            [
                "api",
                "graphql",
                "--paginate",
                "-f",
                f"owner={owner}",
                "-f",
                f"repo={name}",
                "-F",
                f"number={number}",
                "-f",
                f"query={query}",
                "--jq",
                MY_EYES_JQ,
            ],
            label=f"api graphql ({connection} query)",
        )
        count += len(output.split())
    return count


# last: 100 is one page: a PR with 100 newer comments hides its summary and is skipped.
PASS_QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      comments(last: 100) {
        nodes {
          viewerDidAuthor author { login } editor { __typename login } lastEditedAt body
        }
      }
      reviews(last: 100, states: [PENDING, APPROVED, CHANGES_REQUESTED, DISMISSED]) {
        nodes { id viewerDidAuthor state }
      }
      timelineItems(last: 100, itemTypes: [REVIEW_DISMISSED_EVENT]) {
        nodes {
          ... on ReviewDismissedEvent {
            review { id }
            pullRequestCommit { commit { oid } }
          }
        }
      }
    }
  }
}"""


def get_pass_skip_reason(repo: str, number: int, head_sha: str) -> SkipReason | None:
    """Why this PR must not be approved for the gh login now; None = approve it."""
    label = "api graphql (pass query)"
    # Everything is read before anything is decided, so a broken reply never decides.
    with reading_reply(label):
        pull_request = query_pull_request(repo, number, PASS_QUERY, label)
        summaries = [
            (comment, match.group(1).split())
            for comment in pull_request["comments"]["nodes"]
            if comment["viewerDidAuthor"]
            for match in SUMMARY_MARKER_RE.finditer(comment["body"])
        ]
        has_pass_verdict = len(summaries) == 1 and _get_is_pass_summary(
            *summaries[0],
            [f"pr={repo}#{number}", f"reviewed-head={head_sha}", "verdict=pass"],
        )
        my_reviews = [
            (review["id"], review["state"])
            for review in pull_request["reviews"]["nodes"]
            if review["viewerDidAuthor"]
        ]
        # A push that makes an approval stale is named in the event. Without that
        # commit, a person withdrew it (or the base changed): not ours to redo.
        stale_ids = {
            event["review"]["id"]
            for event in pull_request["timelineItems"]["nodes"]
            if event["review"] and event["pullRequestCommit"]
        }

    if my_reviews:
        review_id, state = my_reviews[-1]
        if state != "DISMISSED" or review_id not in stale_ids:
            return SkipReason.REVIEW_ALREADY_DECIDED
    return None if has_pass_verdict else SkipReason.NO_PASS_VERDICT


def _get_is_pass_summary(comment: dict, fields: list[str], expected: list[str]) -> bool:
    """`expected` is sorted; each of its keys must appear once, with that value."""
    # Anyone with write access can edit my comment, so another user must not be its last
    # editor. A Bot may: the Jira app links ticket ids seconds after I post. `editor` is
    # null when that account was deleted.
    last_writer = comment["editor"] if comment["lastEditedAt"] else comment["author"]
    if last_writer is None or (
        last_writer["login"] != comment["author"]["login"]
        and last_writer["__typename"] != "Bot"
    ):
        return False
    keys = {field.partition("=")[0] for field in expected}
    return sorted(field for field in fields if field.partition("=")[0] in keys) == expected


def _paginated(args: list[str]) -> list[dict]:
    """`gh api --paginate --slurp` returns an array of pages; flatten it."""
    pages = run_gh_json(args) or []
    if pages and isinstance(pages[0], list):
        return [item for page in pages for item in page]
    return pages


def snapshot_comments(repo: str, number: int) -> dict:
    """Every comment currently on the PR, keyed by id, for before/after diffing."""
    review_comments = _paginated(
        [
            "api",
            "--paginate",
            "--slurp",
            f"repos/{repo}/pulls/{number}/comments?per_page=100",
        ]
    )
    issue_comments = _paginated(
        [
            "api",
            "--paginate",
            "--slurp",
            f"repos/{repo}/issues/{number}/comments?per_page=100",
        ]
    )
    return {
        "review": {comment["id"]: comment for comment in review_comments},
        "issue": {comment["id"]: comment for comment in issue_comments},
    }


def get_headline(body: str) -> str:
    for line in (body or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def classify_new_posts(before: dict, after: dict) -> list[PostedComment]:
    """Comments that appeared while the AI ran, restricted to ones this skill writes.

    Anything else on the PR (a teammate replying mid-run) is ignored, so the
    counters never credit someone else's comment to this loop.
    """
    posts: list[PostedComment] = []

    for comment_id, comment in sorted(after.get("review", {}).items()):
        if comment_id in before.get("review", {}):
            continue
        body = comment.get("body", "")
        if comment.get("in_reply_to_id") and PASSED_MARKER_RE.search(body):
            posts.append(
                PostedComment(
                    kind=PostKind.REPLY,
                    comment_id=comment_id,
                    url=comment.get("html_url", ""),
                    headline=get_headline(body),
                )
            )
            continue
        match = CLASSIFICATION_RE.match(body)
        if not match:
            continue
        posts.append(
            PostedComment(
                kind=PostKind.INLINE,
                comment_id=comment_id,
                url=comment.get("html_url", ""),
                classification=Classification(match.group(1)),
                headline=get_headline(body),
            )
        )

    for comment_id, comment in sorted(after.get("issue", {}).items()):
        if comment_id in before.get("issue", {}):
            continue
        body = comment.get("body", "")
        if not REVIEW_MARKER_RE.search(body):
            continue
        posts.append(
            PostedComment(
                kind=PostKind.SUMMARY,
                comment_id=comment_id,
                url=comment.get("html_url", ""),
                headline=get_headline(body),
            )
        )

    return posts
