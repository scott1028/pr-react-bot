"""--gate marker reads my review summary: its head, and how far discussion was read."""

import json
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import __main__ as cli
from pr_react_bot import gate, runner
from pr_react_bot.app import DetailScreen
from pr_react_bot.config import RunConfig
from pr_react_bot.models import PrItem, PrState, SkipReason, Verdict
from pr_react_bot.store import Store
from tests.test_main import DRY_RUN, START, MainTestCase
from tests.test_pass_gate_tdd import make_output, make_summary as make_pass_summary
from tests.test_runner import HEAD, OLD_HEAD, make_found

BEFORE = "2026-12-21T07:59:59Z"
SCANNED = "2026-12-21T08:00:00Z"
AFTER = "2026-12-21T08:00:01Z"
OLD_MARKER = f"<!-- review-pr-branches: head={HEAD} -->"
IGNORE = ["--ignore-comment-author", "CI-user", "--ignore-comment-author", "other-ci"]


def make_summary(scanned=SCANNED, head=HEAD, is_mine=True, rest=" verdict=pass"):
    """A review summary as `gh pr view --json comments` returns it."""
    return {
        "viewerDidAuthor": is_mine,
        "body": "<!-- pr-review-findings-summary: schema=v1 pr=o/r#1 "
        f"reviewed-head={head} discussion-scanned-through={scanned}{rest} -->\n",
    }


def make_view(*comments):
    return json.dumps({
        "title": "pr title",
        "author": {"login": "author"},
        "headRefOid": HEAD,
        "comments": list(comments),
    })


def make_post(
    published=AFTER, edited=None, body="why?", is_mine=False, kind="User", login="human"
):
    """One comment or review in the discussion query; kind=None is a deleted account."""
    return {
        "viewerDidAuthor": is_mine,
        "author": kind and {"__typename": kind, "login": login},
        "body": body,
        "publishedAt": published,
        "lastEditedAt": edited,
    }


def make_review(*inline, **review):
    return make_post(**{"body": "", **review}) | {"comments": {"nodes": list(inline)}}


def make_discussion(comments=(), reviews=()):
    return json.dumps({"data": {"repository": {"pullRequest": {
        "comments": {"nodes": list(comments)},
        "reviews": {"nodes": list(reviews)},
    }}}})


class MarkerGateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "state")

    def build_items(self, *gh_outputs, pr_count=1, **overrides):
        # A daemon reads its config back from daemon.json, so these tests do too.
        config = RunConfig("codex-test-stub", "review", repos=["o/r"], **overrides)
        loop_runner = runner.LoopRunner(
            RunConfig(**json.loads(json.dumps(asdict(config)))), self.store
        )
        found = [make_found(number) for number in range(1, pr_count + 1)]
        with (
            patch.object(runner, "discover_prs", return_value=found),
            patch.object(gate, "run_gh", side_effect=gh_outputs) as run_gh,
        ):
            items = loop_runner.build_items()
        # An unused output means a query the gate should have made is missing.
        self.assertEqual(run_gh.call_count, len(gh_outputs))
        self.gh_calls = [call.args[0] for call in run_gh.call_args_list]
        return items

    def assert_verdict(self, item, verdict):
        self.assertIs(item.verdict, verdict)
        is_skip = verdict is Verdict.SKIP
        self.assertIs(item.state, PrState.SKIP if is_skip else PrState.QUEUED)
        self.assertIs(
            item.skip_reason, SkipReason.HEAD_ALREADY_REVIEWED if is_skip else None
        )

    def assert_only_first_failed(self, items, error):
        self.assertIs(items[0].state, PrState.FAILED)
        self.assertIs(items[0].verdict, Verdict.UNKNOWN)
        self.assertIn(error, items[0].error)
        self.assert_verdict(items[1], Verdict.SKIP)

    def test_no_summary_of_mine_is_a_full_review(self):
        for comments in ([], [make_summary(is_mine=False)]):
            with self.subTest(comments):
                [item] = self.build_items(make_view(*comments))
                self.assert_verdict(item, Verdict.FULL)

    def test_another_head_is_incremental_without_reading_discussion(self):
        [item] = self.build_items(make_view(make_summary(head=OLD_HEAD)))

        self.assert_verdict(item, Verdict.INCREMENTAL)
        self.assertEqual(item.last_marker_sha, OLD_HEAD)

    def test_the_same_head_without_new_discussion_skips(self):
        for name, rest in (("with a verdict", " verdict=fail"), ("written before it", "")):
            with self.subTest(name):
                [item] = self.build_items(
                    make_view(make_summary(rest=rest)), make_discussion()
                )
                self.assert_verdict(item, Verdict.SKIP)
                self.assertEqual(item.last_marker_sha, HEAD)

        args = self.gh_calls[1]
        self.assertEqual(args[:2], ["api", "graphql"])
        for expected in ("owner=o", "repo=r", "number=1"):
            self.assertIn(expected, args)

    def test_my_latest_summary_wins(self):
        older = make_summary(head=OLD_HEAD)
        foreign = make_summary(head=OLD_HEAD, is_mine=False)
        [item] = self.build_items(
            make_view(older, make_summary(), foreign), make_discussion()
        )
        self.assert_verdict(item, Verdict.SKIP)

    def test_new_discussion_on_the_same_head_is_incremental(self):
        post = make_post()
        cases = {
            "issue comment": make_discussion([post]),
            "review": make_discussion([], [make_review(body="please split this")]),
            "inline comment or thread reply": make_discussion([], [make_review(post)]),
            "reply in a review of mine": make_discussion(
                [], [make_review(post, is_mine=True)]
            ),
            "edited since": make_discussion([make_post(BEFORE, AFTER)]),
            "from a deleted account": make_discussion([make_post(kind=None)]),
            "not the newest post": make_discussion([post, make_post(is_mine=True)]),
        }
        for name, discussion in cases.items():
            with self.subTest(name):
                [item] = self.build_items(make_view(make_summary()), discussion)
                self.assert_verdict(item, Verdict.INCREMENTAL)

    def test_what_is_not_new_discussion_skips(self):
        cases = {
            "already scanned": make_post(SCANNED),
            "edited before the scan": make_post(BEFORE, SCANNED),
            "mine": make_post(is_mine=True),
            "a bot's": make_post(kind="Bot"),
            "blank": make_post(body=" \n"),
        }
        for name, post in cases.items():
            with self.subTest(name):
                [item] = self.build_items(
                    make_view(make_summary()),
                    make_discussion([post], [make_review(post, body="")]),
                )
                self.assert_verdict(item, Verdict.SKIP)

    def test_ignored_authors_do_not_start_a_review(self):
        by_ci = make_post(login="ci-User")
        cases = {
            "issue comment": make_discussion([by_ci]),
            "review": make_discussion([], [make_review(login="ci-User", body="built")]),
            "inline comment": make_discussion([], [make_review(by_ci)]),
        }
        for scanned in (SCANNED, "none"):
            for name, discussion in cases.items():
                with self.subTest(name, scanned=scanned):
                    [item] = self.build_items(
                        make_view(make_summary(scanned)),
                        discussion,
                        ignore_comment_authors=["x", "CI-user"],
                    )
                    self.assert_verdict(item, Verdict.SKIP)

    def test_only_a_full_login_match_is_ignored(self):
        by_ci = make_post(login="ci-user")
        cases = {
            "someone else also wrote": [by_ci, make_post()],
            "a longer login": [make_post(login="ci-user-2")],
            "a deleted account": [make_post(kind=None)],
        }
        for name, posts in cases.items():
            with self.subTest(name):
                [item] = self.build_items(
                    make_view(make_summary()),
                    make_discussion(posts),
                    ignore_comment_authors=["ci-user"],
                )
                self.assert_verdict(item, Verdict.INCREMENTAL)

    def test_the_other_gates_do_not_use_the_ignored_authors(self):
        # "me" wrote the summary and carries the eyes; ignoring it changes nothing.
        for gate_mode, outputs in (
            ("eyes", ["C1\n", ""]),
            ("pass", [make_output([make_pass_summary()])]),
        ):
            with self.subTest(gate_mode):
                [item] = self.build_items(
                    make_view(), *outputs, gate=gate_mode, ignore_comment_authors=["me"]
                )
                self.assert_verdict(item, Verdict.FULL)

    def test_none_means_every_discussion_is_new(self):
        for post, verdict in (
            (make_post("2020-01-01T00:00:00Z"), Verdict.INCREMENTAL),
            (make_post(is_mine=True), Verdict.SKIP),
            (make_post(kind="Bot"), Verdict.SKIP),
        ):
            with self.subTest(verdict):
                [item] = self.build_items(
                    make_view(make_summary("none")), make_discussion([post])
                )
                self.assert_verdict(item, verdict)

    def test_a_scan_that_reached_the_comment_stops_the_next_round(self):
        discussion = make_discussion([make_post(BEFORE, AFTER)], [make_review()])
        for scanned, verdict in (
            ("none", Verdict.INCREMENTAL),
            (SCANNED, Verdict.INCREMENTAL),
            (AFTER, Verdict.SKIP),
            # The agent writes this time; other spellings of it must not rerun either.
            ("2026-12-21T08:00:01.000Z", Verdict.SKIP),
            ("2026-12-21T16:00:01+08:00", Verdict.SKIP),
        ):
            with self.subTest(scanned):
                [item] = self.build_items(
                    make_view(make_summary(scanned)), discussion
                )
                self.assert_verdict(item, verdict)

    def test_the_old_marker_still_looks_at_the_head_only(self):
        [item] = self.build_items(make_view({"body": OLD_MARKER}))
        self.assert_verdict(item, Verdict.SKIP)

    def test_an_unexpected_discussion_reply_fails_only_that_pr(self):
        cases = {
            "empty": "",
            "no PR": '{"data": {"repository": {"pullRequest": null}}}',
            "null comment": make_discussion([None]),
            "null review": make_discussion([], [None]),
            "null inline comment": make_discussion([], [make_review(None)]),
            "null after a new one": make_discussion([make_post(), None]),
            "no time": make_discussion([make_post(None)]),
            "not a time": make_discussion([make_post("yesterday")]),
        }
        no_login = make_post() | {"author": {"__typename": "User"}}
        cases["author without login"] = make_discussion([no_login])
        for name in make_post():
            broken = {key: value for key, value in make_post().items() if key != name}
            cases[f"without {name}"] = make_discussion([broken])
        for name, output in cases.items():
            with self.subTest(name):
                view = make_view(make_summary())
                items = self.build_items(
                    view, output, view, make_discussion(), pr_count=2
                )
                self.assert_only_first_failed(
                    items,
                    "discussion check failed: gh api graphql (discussion query) "
                    "returned an unexpected reply",
                )

    def test_a_failed_discussion_query_fails_only_that_pr(self):
        view = make_view(make_summary())
        items = self.build_items(
            view, gate.GhError("boom"), view, make_discussion(), pr_count=2
        )
        self.assert_only_first_failed(items, "discussion check failed: boom")

    def test_an_unreadable_scan_time_fails_only_that_pr(self):
        for scanned in ("recently", "2026-12-21T08:00:00"):
            with self.subTest(scanned):
                items = self.build_items(
                    make_view(make_summary(scanned)),
                    make_discussion([make_post()]),
                    make_view(make_summary()),
                    make_discussion(),
                    pr_count=2,
                )
                self.assert_only_first_failed(items, "discussion check failed: ")

    def test_an_unexpected_pr_view_reply_fails_only_that_pr(self):
        for output in ("", "[]", "{}", make_view(None), make_view("text")):
            with self.subTest(output):
                items = self.build_items(
                    output, make_view(make_summary()), make_discussion(), pr_count=2
                )
                self.assert_only_first_failed(items, "gate check failed: gh pr view ")


class MarkerGateTextTest(unittest.TestCase):
    def test_detail_and_help_mention_discussion(self):
        item = PrItem("o/r", 1, "u", "t", "me", HEAD)
        item.state = PrState.SKIP
        item.verdict = Verdict.SKIP
        item.skip_reason = SkipReason.HEAD_ALREADY_REVIEWED
        text = str(DetailScreen(item.key).get_no_change_reason(item))

        self.assertIn("head SHA matches the last marker", text)
        self.assertIn("no new discussion", text)
        self.assertIn(
            "discussion", " ".join(cli.get_parser().format_help().split("--gate")[-1:])
        )


class IgnoreCommentAuthorFlagTest(MainTestCase):
    def test_flag_is_repeatable_and_defaults_to_empty(self):
        self.assertEqual(cli.parse_args(START).ignore_comment_authors, [])
        config = cli.parse_args(START + IGNORE)
        self.assertEqual(config.ignore_comment_authors, ["CI-user", "other-ci"])

    def test_a_saved_config_without_the_field_still_loads(self):
        # daemon.json written before this flag existed.
        config = RunConfig(**{"ai_cli": "codex", "prompt": "p", "repos": ["o/r"]})
        self.assertEqual(config.ignore_comment_authors, [])

    def test_dry_run_header_lists_the_ignored_authors(self):
        for argv, expected in ((IGNORE, "CI-user, other-ci"), ([], "(none)")):
            with self.subTest(expected):
                self.patch(runner, "discover_prs", return_value=[])
                self.patch(gate, "get_gate_snapshot", side_effect=[])
                code, stdout, _ = self.run_main(DRY_RUN + argv)
                self.assertEqual(code, 0)
                self.assertIn(f"ignored   : {expected}\n", stdout)


if __name__ == "__main__":
    unittest.main()
