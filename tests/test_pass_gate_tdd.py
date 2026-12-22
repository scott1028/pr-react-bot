"""--gate pass: a PR gets an agent only when my review summary says verdict=pass."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import __main__ as cli
from pr_react_bot import gate, runner
from pr_react_bot.app import DetailScreen
from pr_react_bot.config import RunConfig
from pr_react_bot.models import PrItem, PrState, SkipReason, Verdict
from pr_react_bot.store import Store
from tests.test_main import START
from tests.test_runner import HEAD, OLD_HEAD, make_found, make_snapshot


def make_comment(body, is_mine=True, editor=None, editor_type="User"):
    """An issue comment; `editor` is the login of whoever edited it last."""
    return {
        "viewerDidAuthor": is_mine,
        "author": {"login": "me" if is_mine else "other"},
        "editor": editor and {"__typename": editor_type, "login": editor},
        "lastEditedAt": editor and "2026-12-21T08:00:00Z",
        "body": body,
    }


def make_marker(fields):
    return f"<!-- pr-review-findings-summary: schema=v1 {fields} -->\n\n# Summary\n"


def make_summary(
    verdict="pass", head=HEAD, is_mine=True, number=1, editor=None, editor_type="User"
):
    """A review summary comment; verdict=None is one written before the field existed."""
    verdict_field = "" if verdict is None else f" verdict={verdict}"
    return make_comment(
        make_marker(
            f"pr=o/r#{number} reviewed-head={head} "
            f"discussion-scanned-through=none{verdict_field}"
        ),
        is_mine,
        editor,
        editor_type,
    )


def make_review(state, review_id="R1", is_mine=True):
    return {"id": review_id, "viewerDidAuthor": is_mine, "state": state}


def make_dismissal(review_id="R1", is_by_push=False):
    """GitHub names the commit only when a push made the approval stale."""
    commit = {"commit": {"oid": HEAD}} if is_by_push else None
    return {"review": {"id": review_id}, "pullRequestCommit": commit}


def make_output(comments, reviews=(), dismissals=()):
    return json.dumps({"data": {"repository": {"pullRequest": {
        "comments": {"nodes": list(comments)},
        "reviews": {"nodes": list(reviews)},
        "timelineItems": {"nodes": list(dismissals)},
    }}}})


class PassGateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "state")

    def build_items(self, found, gh_outputs, snapshot=None):
        loop_runner = runner.LoopRunner(
            RunConfig("codex-test-stub", "approve", repos=["o/r"], gate="pass"),
            self.store,
        )
        with (
            patch.object(runner, "discover_prs", return_value=found),
            patch.object(
                gate, "get_gate_snapshot", return_value=snapshot or make_snapshot()
            ),
            patch.object(gate, "run_gh", side_effect=gh_outputs) as run_gh,
        ):
            items = loop_runner.build_items()
        self.gh_calls = [call.args[0] for call in run_gh.call_args_list]
        return items

    def build_item(self, comments, reviews=(), dismissals=(), snapshot=None):
        [item] = self.build_items(
            [make_found(1)], [make_output(comments, reviews, dismissals)], snapshot
        )
        return item

    def assert_queued(self, item):
        self.assertEqual(item.state, PrState.QUEUED)
        self.assertEqual(item.verdict, Verdict.FULL)
        self.assertIsNone(item.skip_reason)

    def assert_skipped(self, item, reason):
        self.assertEqual(item.state, PrState.SKIP)
        self.assertEqual(item.verdict, Verdict.SKIP)
        self.assertEqual(item.skip_reason, reason)

    def test_my_pass_summary_for_this_head_gets_an_agent(self):
        self.assert_queued(self.build_item([make_summary()]))

        self.assertEqual(len(self.gh_calls), 1)
        [args] = self.gh_calls
        self.assertEqual(args[:2], ["api", "graphql"])
        for expected in ("owner=o", "repo=r", "number=1"):
            self.assertIn(expected, args)

    def test_the_review_marker_does_not_matter(self):
        self.assert_queued(
            self.build_item([make_summary()], snapshot=make_snapshot(HEAD))
        )

    def test_anything_but_one_pass_summary_of_mine_for_this_head_skips(self):
        cases = {
            "no summary": [make_comment("LGTM, verdict=pass")],
            "fail": [make_summary("fail")],
            "not the fixed keyword": [make_summary("mergeable")],
            "longer than the keyword": [make_summary("passed")],
            "written before the field": [make_summary(None)],
            "older head": [make_summary(head=OLD_HEAD)],
            "two summaries": [make_summary(), make_summary()],
            "someone else's": [make_summary(is_mine=False)],
        }
        for name, comments in cases.items():
            with self.subTest(name):
                self.assert_skipped(self.build_item(comments), "no-pass-verdict")

    def test_each_checked_field_must_appear_once_and_match(self):
        pr, head, verdict = "pr=o/r#1", f"reviewed-head={HEAD}", "verdict=pass"
        cases = {
            "another PR": ["pr=o/r#2", head, verdict],
            "another repo": ["pr=o/other#1", head, verdict],
            "no pr": [head, verdict],
            "two prs": [pr, "pr=o/r#2", head, verdict],
            "no head": [pr, verdict],
            "two heads": [pr, f"reviewed-head={OLD_HEAD}", head, verdict],
            "two verdicts": [pr, head, "verdict=fail", verdict],
            "the same verdict twice": [pr, head, verdict, verdict],
        }
        for name, fields in cases.items():
            with self.subTest(name):
                comment = make_comment(make_marker(" ".join(fields)))
                self.assert_skipped(self.build_item([comment]), "no-pass-verdict")

    def test_a_summary_i_edited_last_still_counts(self):
        self.assert_queued(self.build_item([make_summary(editor="me")]))

    def test_a_summary_an_app_edited_last_still_counts(self):
        # The Jira app links ticket ids in a comment seconds after it is posted.
        self.assert_queued(
            self.build_item([make_summary(editor="atlassian", editor_type="Bot")])
        )

    def test_a_summary_another_user_edited_last_skips(self):
        # GitHub clears `editor` when that account is deleted, not `lastEditedAt`.
        by_a_deleted_account = make_summary(editor="gone") | {"editor": None}
        for comment in (make_summary(editor="other"), by_a_deleted_account):
            with self.subTest(editor=comment["editor"]):
                self.assert_skipped(self.build_item([comment]), "no-pass-verdict")

    def test_someone_elses_summary_does_not_block_mine(self):
        self.assert_queued(
            self.build_item([make_summary("fail", is_mine=False), make_summary()])
        )

    def test_my_own_decision_is_never_overridden(self):
        dismissed = make_review("DISMISSED")
        cases = {
            "approved": ([make_review("APPROVED")], []),
            "requested changes": ([make_review("CHANGES_REQUESTED")], []),
            "still writing a review": ([make_review("PENDING")], []),
            "withdrawn by a person": ([dismissed], [make_dismissal()]),
            "dismissed, reason out of reach": ([dismissed], []),
            "only the latest counts": (
                [dismissed, make_review("APPROVED", "R2")],
                [make_dismissal(is_by_push=True)],
            ),
            "stale once, then withdrawn": (
                [dismissed, make_review("DISMISSED", "R2")],
                [make_dismissal(is_by_push=True), make_dismissal("R2")],
            ),
        }
        for name, (reviews, dismissals) in cases.items():
            with self.subTest(name):
                self.assert_skipped(
                    self.build_item([make_summary()], reviews, dismissals),
                    "review-already-decided",
                )

    def test_an_approval_a_push_made_stale_gets_an_agent(self):
        self.assert_queued(
            self.build_item(
                [make_summary()],
                [make_review("DISMISSED")],
                [make_dismissal(is_by_push=True)],
            )
        )

    def test_someone_elses_decision_does_not_count_as_mine(self):
        self.assert_queued(
            self.build_item(
                [make_summary()], [make_review("CHANGES_REQUESTED", is_mine=False)]
            )
        )

    def test_an_unexpected_reply_fails_only_that_pr(self):
        summary = make_summary()
        approved = make_review("APPROVED")
        cases = {
            "empty": "",
            "a list": "[]",
            "no PR": '{"data": {"repository": {"pullRequest": null}}}',
            "null comment": make_output([None, summary]),
            "null review": make_output([summary], [None]),
            "null event": make_output([summary], [], [None]),
            "null comment on a decided PR": make_output([None], [approved]),
            "null event on a decided PR": make_output([summary], [approved], [None]),
            "comments without nodes": make_output([]).replace("nodes", "edges", 1),
        }
        for node, build in (
            (summary, lambda broken: make_output([broken])),
            (approved, lambda broken: make_output([summary], [broken])),
            (make_dismissal(), lambda broken: make_output([summary], [], [broken])),
        ):
            for name in node:
                broken = {key: value for key, value in node.items() if key != name}
                if name == "editor":
                    broken["lastEditedAt"] = "2026-12-21T08:00:00Z"
                cases[f"{'/'.join(node)} without {name}"] = build(broken)
        no_type = make_summary(editor="other")
        del no_type["editor"]["__typename"]
        cases["editor without __typename"] = make_output([no_type])
        for name, output in cases.items():
            with self.subTest(name):
                items = self.build_items(
                    [make_found(1), make_found(2)],
                    [output, make_output([make_summary(number=2)])],
                )
                self.assertEqual(items[0].state, PrState.FAILED)
                self.assertEqual(items[0].verdict, Verdict.UNKNOWN)
                self.assertIn(
                    "pass check failed: gh api graphql (pass query) "
                    "returned an unexpected reply",
                    items[0].error,
                )
                self.assert_queued(items[1])

    def test_a_failed_query_fails_only_that_pr(self):
        items = self.build_items(
            [make_found(1), make_found(2)],
            [gate.GhError("gh api graphql (pass query) failed: boom")]
            + [make_output([make_summary(number=2)])],
        )

        self.assertEqual(items[0].state, PrState.FAILED)
        self.assertEqual(items[0].verdict, Verdict.UNKNOWN)
        self.assertEqual(
            items[0].error,
            "pass check failed: gh api graphql (pass query) failed: boom",
        )
        self.assert_queued(items[1])

    def test_a_draft_is_skipped_without_a_query(self):
        [item] = self.build_items([make_found(1, SkipReason.DRAFT)], [])

        self.assertEqual(item.skip_reason, SkipReason.DRAFT)
        self.assertEqual(self.gh_calls, [])

    def test_a_gh_failure_names_the_query_instead_of_printing_it(self):
        failed = subprocess.CompletedProcess(["gh"], 1, "", "gh: no such repo\n")
        garbled = subprocess.CompletedProcess(["gh"], 0, "<html>", "")
        loop_runner = runner.LoopRunner(
            RunConfig("codex-test-stub", "approve", repos=["o/r"], gate="pass"),
            self.store,
        )
        for process, expected in (
            (failed, "gh api graphql (pass query) failed: gh: no such repo"),
            (garbled, "gh api graphql (pass query) returned non-JSON output"),
        ):
            with (
                self.subTest(expected),
                patch.object(runner, "discover_prs", return_value=[make_found(1)]),
                patch.object(gate, "get_gate_snapshot", return_value=make_snapshot()),
                patch.object(gate.subprocess, "run", return_value=process),
            ):
                [item] = loop_runner.build_items()
                self.assertEqual(item.state, PrState.FAILED)
                self.assertIn(expected, item.error)
                self.assertNotIn("pullRequest", item.error)


class PassGateCliTest(unittest.TestCase):
    def test_the_flag_accepts_pass(self):
        self.assertIn("pass", cli.GATE_MODES)
        self.assertEqual(cli.parse_args(START + ["--gate", "pass"]).gate, "pass")

    def test_detail_says_why_no_agent_started(self):
        for reason, expected in (
            ("no-pass-verdict", "no summary of yours says verdict=pass for this head"),
            ("review-already-decided", "you already approved or requested changes"),
        ):
            with self.subTest(reason):
                self.assertIn(reason, [member.value for member in SkipReason])
                item = PrItem("o/r", 1, "u", "t", "me", HEAD)
                item.state = PrState.SKIP
                item.verdict = Verdict.SKIP
                item.skip_reason = SkipReason(reason)
                text = str(DetailScreen(item.key).get_no_change_reason(item))
                self.assertIn(expected, text)


if __name__ == "__main__":
    unittest.main()
