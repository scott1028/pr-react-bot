"""Eyes gate: count the comments, reviews, and inline comments carrying my eyes."""

import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import gate

MY_EYES = {"content": "EYES", "viewerHasReacted": True}
MY_ROCKET = {"content": "ROCKET", "viewerHasReacted": True}
OTHERS_EYES = {"content": "EYES", "viewerHasReacted": False}
# What gh really prints on stderr for a repo it cannot see.
NO_REPO_STDERR = "gh: Could not resolve to a Repository with the name 'o/r'.\n"
NO_REPO_ERROR = (
    "gh api graphql (comments query) failed: "
    "gh: Could not resolve to a Repository with the name 'o/r'."
)


def get_connections(query):
    """Connection fields in nesting order, e.g. ["reviews", "comments"]."""
    return re.findall(r"(\w+)\(first: 100", query)


def get_flat_query(query):
    return " ".join(query.split())


class PendingEyesCountTest(unittest.TestCase):
    def test_reads_issue_comments_then_reviews_and_sums_the_ids(self):
        with patch.object(
            gate, "run_gh", side_effect=["IC_1\n", "PRRC_2\nPRR_3\n"]
        ) as run_gh:
            count = gate.get_pending_eyes_count("o/r", 7)

        self.assertEqual(count, 3)
        calls = [call.args[0] for call in run_gh.call_args_list]
        self.assertEqual(len(calls), 2)
        for args in calls:
            self.assertEqual(args[:3], ["api", "graphql", "--paginate"])
            for expected in ("owner=o", "repo=r", "number=7"):
                self.assertIn(expected, args)
            self.assertEqual(args[-2:], ["--jq", gate.MY_EYES_JQ])
        queries = [arg for args in calls for arg in args if arg.startswith("query=")]
        issue_query, review_query = (get_flat_query(query) for query in queries)
        # Issue comments come straight off the PR, paginated.
        self.assertEqual(get_connections(issue_query), ["comments"])
        self.assertIn(
            "pullRequest(number: $number) { comments(first: 100, after: $endCursor) {",
            issue_query,
        )
        # Reviews, paginated, each with its own inline comments: a thread reply
        # lives in the nested comments of a review the timeline leaves out.
        self.assertEqual(get_connections(review_query), ["reviews", "comments"])
        self.assertIn(
            "pullRequest(number: $number) { reviews(first: 100, after: $endCursor) {",
            review_query,
        )
        self.assertIn(
            "comments(first: 100) { nodes { id reactionGroups { content viewerHasReacted } } }",
            review_query,
        )
        self.assertFalse(any("timelineItems" in query for query in queries))

    def test_no_eyes_is_zero(self):
        with patch.object(gate, "run_gh", return_value=""):
            self.assertEqual(gate.get_pending_eyes_count("o/r", 7), 0)

    def test_a_gh_failure_names_the_query_and_keeps_only_the_stderr_tail(self):
        failed = subprocess.CompletedProcess(["gh"], 1, "", NO_REPO_STDERR)
        with patch.object(gate.subprocess, "run", return_value=failed):
            with self.assertRaises(gate.GhError) as raised:
                gate.get_pending_eyes_count("o/r", 7)

        # Shown on the dashboard, in --dry-run, and in the loop record.
        self.assertEqual(str(raised.exception), NO_REPO_ERROR)

    def test_a_failed_reviews_query_is_named_too(self):
        passed = subprocess.CompletedProcess(["gh"], 0, "", "")
        failed = subprocess.CompletedProcess(["gh"], 1, "", NO_REPO_STDERR)
        with patch.object(gate.subprocess, "run", side_effect=[passed, failed]):
            with self.assertRaises(gate.GhError) as raised:
                gate.get_pending_eyes_count("o/r", 7)

        self.assertEqual(
            str(raised.exception),
            "gh api graphql (reviews query) failed: "
            "gh: Could not resolve to a Repository with the name 'o/r'.",
        )

    def test_a_timed_out_query_is_one_short_line(self):
        timed_out = subprocess.TimeoutExpired(["gh"], gate.GH_TIMEOUT_SEC)
        with patch.object(gate.subprocess, "run", side_effect=timed_out):
            with self.assertRaises(gate.GhError) as raised:
                gate.get_pending_eyes_count("o/r", 7)

        self.assertEqual(
            str(raised.exception),
            f"gh api graphql (comments query) timed out after {gate.GH_TIMEOUT_SEC}s",
        )

    @unittest.skipUnless(shutil.which("jq"), "jq is not installed")
    def test_jq_prints_only_my_eyes_including_a_thread_reply(self):
        issue_comments = {"data": {"repository": {"pullRequest": {"comments": {
            "nodes": [
                {"id": "C1", "reactionGroups": [MY_EYES]},
                {"id": "C2", "reactionGroups": [OTHERS_EYES]},
            ]
        }}}}}
        reviews = {"data": {"repository": {"pullRequest": {"reviews": {"nodes": [
            {"id": "R1", "reactionGroups": [], "comments": {"nodes": [
                {"id": "P1", "reactionGroups": [MY_ROCKET]},
            ]}},
            # Holds only a reply to an existing thread.
            {"id": "R2", "reactionGroups": [], "comments": {"nodes": [
                {"id": "P2", "reactionGroups": [MY_EYES]},
            ]}},
            # Half-swapped: still has my eyes, so it still needs a run.
            {"id": "R3", "reactionGroups": [MY_EYES, MY_ROCKET],
             "comments": {"nodes": []}},
        ]}}}}}

        def run_jq(payload):
            return subprocess.run(
                ["jq", "-r", gate.MY_EYES_JQ],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split()

        self.assertEqual(run_jq(issue_comments), ["C1"])
        self.assertEqual(run_jq(reviews), ["P2", "R3"])


if __name__ == "__main__":
    unittest.main()
