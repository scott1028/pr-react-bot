"""CLI entry point: `python3 -m pr_react_bot <ai_cli> [<prompt>] [options]`."""

from __future__ import annotations

import argparse
import importlib.metadata
import os
import sys
import time
from pathlib import Path

from .config import (
    GATE_MODES,
    SUPPORTED_AI_CLIS,
    RunConfig,
    UnsupportedAiCliError,
    get_ai_cli_family,
)
from .discover import DiscoverError, discover_prs
from .gate import GhError
from .models import PrState, Verdict

USAGE_EXAMPLES = """prompt file:
  prompt.md in the current working directory is read once at startup.
  When prompt.md is absent, it is created with: code review
  prompt.md is always the prompt source; the positional prompt is ignored.
  Empty or whitespace-only files are rejected; --resume does not reread it.
  Add any custom skill invocation to prompt.md itself, for example:
    /baseline-fe-code-review
    1. Focus on finding bugs.
    2. Treat missing tests as non-blocking; do not hold the feature release.

ai_cli arguments:
  Everything after `--` is passed to <ai_cli> unchanged, after its built-in flags
  and before the prompt.

examples:
  pr-react-bot codex --repo-url https://github.com/owner/repo --author <author-username> --dry-run
  pr-react-bot codex --repo-url https://github.com/<owner>/<repo1> --repo-url https://github.com/<owner>/<repo2> --author <author-username> --reviewer <reviewer-username>
  pr-react-bot codex --pr-url https://github.com/<owner>/<repo>/pull/<pr-number>
  pr-react-bot claude --pr-url https://github.com/<owner>/<repo>/pull/<pr-number>
  pr-react-bot codex --pr-url https://github.com/<owner>/<repo>/pull/<pr-number> -- --yolo
  pr-react-bot -r
  pr-react-bot --resume
  pr-react-bot -l
  pr-react-bot -a
  pr-react-bot --kill <dir> --kill <dir>
  pr-react-bot --kill-all
"""

# The exact argv of flags that must come alone, shared by parse_args and main so
# the "must be used alone" rule and the dispatch cannot drift apart.
LIST_ARGV = (["-l"], ["--list"])
ALL_ARGV = (["-a"], ["--all"])
RESUME_ARGV = (["-r"], ["--resume"])
KILL_ALL_ARGV = ["--kill-all"]

# What d prints, from any dashboard: every bot stays up, and -a lists them.
BACKGROUND_MESSAGE = (
    "pr-react-bot: every bot keeps running in background; "
    "reopen the list with pr-react-bot -a"
)


class PreflightError(RuntimeError):
    """pr-discover is not usable yet, or refused the scope."""


class PromptError(RuntimeError):
    """./prompt.md could not be read, or has nothing in it."""


def get_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pr-react-bot",
        description=(
            "Loop over open PRs and review each one with an AI CLI, one process per PR, "
            "with a dashboard showing progress, per-PR logs, and cancel / resume. Search scope "
            "is specified via --repo-url, --pr-url, --author, and --reviewer flags, which "
            "go to pr-discover unchanged; it must be on PATH."
        ),
        epilog=USAGE_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    # Matches the release tag; the commit exists only in builds that write _build.py.
    version = f"v{importlib.metadata.version('pr-react-bot')}"
    try:
        from ._build import COMMIT

        version = f"{version}-{COMMIT}"
    except ImportError:
        pass
    parser.add_argument("--version", action="version", version=version)
    parser.add_argument(
        "ai_cli",
        nargs="?",
        help=f"{' | '.join(SUPPORTED_AI_CLIS)} (or <name>-* variants, e.g. codex-personal)",
    )
    parser.add_argument(
        "prompt",
        nargs="?",
        help="positional prompt; ignored in favour of ./prompt.md",
    )
    parser.add_argument(
        "-r",
        "--resume",
        action="store_true",
        help="attach to this working directory's background daemon",
    )
    parser.add_argument(
        "-l",
        "--list",
        action="store_true",
        help="list working directories with a live background daemon to --resume",
    )
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="open the bot list: every live background daemon; enter opens one",
    )
    parser.add_argument(
        "--kill",
        action="append",
        default=[],
        metavar="DIR",
        help="stop the background daemon of working directory DIR (may be repeated)",
    )
    parser.add_argument(
        "--kill-all",
        action="store_true",
        help="stop every background daemon you run",
    )
    parser.add_argument(
        "--repo-url",
        action="append",
        default=[],
        metavar="OWNER/REPO|URL",
        help="repository to search, as owner/repo or its GitHub url "
        "(may be repeated; requires --author)",
    )
    parser.add_argument(
        "--pr-url",
        action="append",
        default=[],
        metavar="URL",
        help="explicit PR URL to review (may be repeated; at least one of --repo-url or --pr-url is required)",
    )
    parser.add_argument(
        "--author",
        action="append",
        default=[],
        metavar="LOGIN",
        help="filter by author login (required with --repo-url; may be repeated)",
    )
    parser.add_argument(
        "--reviewer",
        action="append",
        default=[],
        metavar="LOGIN",
        help="filter by reviewer login (optional; may be repeated)",
    )
    parser.add_argument(
        "--pr-discover-exclude-branch",
        action="append",
        default=[],
        metavar="PATTERN",
        help="passed to pr-discover as --exclude-branch: skip PRs whose head branch "
        "fully matches PATTERN; `*` is the only wildcard, e.g. 'TDZ-*' "
        "(may be repeated; --pr-url PRs are always kept)",
    )
    parser.add_argument(
        "--gate",
        choices=GATE_MODES,
        default="marker",
        help="which PRs get an agent: marker = head SHA differs from the last "
        "review marker, or new discussion followed that review (default); eyes = a "
        "comment, review, or inline comment carries the gh login's eyes reaction, "
        "whatever the head SHA; pass = the gh login's review summary says "
        "verdict=pass for the head SHA, and that login has no review decision of its "
        "own on the PR",
    )
    parser.add_argument(
        "--ignore-comment-author",
        action="append",
        default=[],
        metavar="LOGIN",
        help="--gate marker only: what LOGIN writes is not new discussion, e.g. a CI "
        "account GitHub does not mark as a bot (case-insensitive; may be repeated)",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=60,
        metavar="MIN",
        help="minutes between loops (default: 60)",
    )
    parser.add_argument(
        "--pr-timeout",
        type=int,
        default=30,
        metavar="MIN",
        help="kill one PR's AI process after this long (default: 30)",
    )
    parser.add_argument(
        "--cooldown",
        type=int,
        default=30,
        metavar="MIN",
        help="wait this long after a suspected usage limit before retrying (default: 30)",
    )
    parser.add_argument(
        "--parallel",
        type=int,
        default=1,
        metavar="N",
        help="review up to N PRs at once (default: 1)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="discover PRs and print the verdict table, without starting any AI process",
    )
    return parser


def get_prompt() -> str:
    """The whole of ./prompt.md, created with `code review` when absent.

    Called after preflight, so a refused preflight never creates the file.
    """
    prompt_path = Path.cwd() / "prompt.md"
    try:
        prompt = prompt_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        try:
            prompt_path.write_text("code review\n", encoding="utf-8")
            prompt = prompt_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise PromptError(
                f"prompt.md could not be created or read: {error}"
            ) from error
    except (OSError, UnicodeError) as error:
        raise PromptError(f"prompt.md could not be read: {error}") from error

    if not prompt.strip():
        raise PromptError("prompt.md must not be empty or whitespace-only")
    return prompt


def parse_args(argv: list[str] | None = None) -> RunConfig | None:
    parser = get_parser()
    raw_args = list(sys.argv[1:] if argv is None else argv)
    # Everything after the first `--` goes to the AI CLI unchanged.
    ai_cli_args = []
    parser_args = raw_args
    if "--" in raw_args:
        split_index = raw_args.index("--")
        parser_args = raw_args[:split_index]
        ai_cli_args = raw_args[split_index + 1 :]
    args = parser.parse_args(parser_args)

    if args.resume:
        if raw_args not in RESUME_ARGV:
            parser.error("--resume must be used alone")
        return None

    if args.list:
        if raw_args not in LIST_ARGV:
            parser.error("--list must be used alone")
        return None

    if args.all:
        if raw_args not in ALL_ARGV:
            parser.error("--all must be used alone")
        return None

    if args.kill_all:
        if raw_args != KILL_ALL_ARGV:
            parser.error("--kill-all must be used alone")
        return None

    if args.kill:
        # Alone means every other option still holds its default.
        defaults = vars(parser.parse_args([]))
        if ai_cli_args or vars(args) != defaults | {"kill": args.kill}:
            parser.error("--kill must be used alone")
        return None

    if args.ai_cli is None:
        parser.error("ai_cli is required unless using --resume")

    try:
        get_ai_cli_family(args.ai_cli)
    except UnsupportedAiCliError as error:
        parser.error(str(error))

    # Scope values are not validated here: pr-discover checks them and says why.
    if args.interval < 1:
        parser.error("--interval must be a positive integer")
    if args.pr_timeout < 1:
        parser.error("--pr-timeout must be a positive integer")
    if args.cooldown < 1:
        parser.error("--cooldown must be a positive integer")
    if args.parallel < 1:
        parser.error("--parallel must be a positive integer")

    return RunConfig(
        ai_cli=args.ai_cli,
        # main reads prompt.md after preflight: a refused preflight leaves none.
        prompt="",
        repos=args.repo_url,
        urls=args.pr_url,
        authors=args.author,
        reviewers=args.reviewer,
        interval_min=args.interval,
        pr_timeout_min=args.pr_timeout,
        cooldown_min=args.cooldown,
        dry_run=args.dry_run,
        ai_cli_args=ai_cli_args,
        max_parallel=args.parallel,
        pr_discover_exclude_branches=args.pr_discover_exclude_branch,
        gate=args.gate,
        ignore_comment_authors=args.ignore_comment_author,
    )


def run_preflight(config: RunConfig) -> None:
    """Run pr-discover once, so a bad scope or a missing CLI stops the start."""
    try:
        discover_prs(config)
    except DiscoverError as error:
        raise PreflightError(f"pr-discover is not usable: {error}") from error


def print_dry_run(config: RunConfig) -> int:
    """Discover PRs and print the verdict table, without starting any AI process."""
    from .runner import LoopRunner
    from .store import Store

    print()
    print(f"repos     : {', '.join(config.repos) or '(none)'}")
    print(f"authors   : {', '.join(config.authors) or '(none)'}")
    print(f"reviewers : {', '.join(config.reviewers) or '(none)'}")
    print(f"urls      : {', '.join(config.urls) or '(none)'}")
    print(f"excluded  : {', '.join(config.pr_discover_exclude_branches) or '(none)'}")
    print(f"ignored   : {', '.join(config.ignore_comment_authors) or '(none)'}")
    print()

    items = LoopRunner(config, Store()).build_items()
    if not items:
        print("no candidate PR found")
        return 0

    key_width = max(len(item.key) for item in items)
    for item in items:
        title = item.title if len(item.title) <= 48 else item.title[:47] + "\u2026"
        # A failed PR's marker is unknown, so it has no verdict to show.
        is_failed = item.state is PrState.FAILED
        label = PrState.FAILED.value if is_failed else item.verdict_label
        print(f"{item.key:<{key_width}}  {label:<11}  head {item.short_head}  {title}")
        print(f"{'':<{key_width}}  matched: {', '.join(item.matched_axes)}")
        if is_failed:
            print(f"{'':<{key_width}}  {item.error}")

    decided = [item for item in items if item.state is not PrState.FAILED]
    failed = len(items) - len(decided)
    queued = sum(1 for item in decided if item.verdict is not Verdict.SKIP)
    print()
    print(
        f"scanned {len(items)} \u2014 "
        f"Full {sum(1 for i in decided if i.verdict is Verdict.FULL)} / "
        f"Incremental {sum(1 for i in decided if i.verdict is Verdict.INCREMENTAL)} / "
        f"Skip {sum(1 for i in decided if i.verdict is Verdict.SKIP)}; "
        f"{queued} would be reviewed, {failed} failed"
    )
    return 1 if failed else 0


def print_workspaces() -> int:
    """List the working directories whose daemon is still attachable."""
    from .daemon import get_live_workspaces
    from .stats import format_duration

    workspaces = get_live_workspaces()
    if not workspaces:
        print("no live background daemon found; nothing to --resume")
        return 0

    now = time.time()
    cwd_width = max(len(metadata.cwd) for metadata in workspaces)
    print()
    for metadata in workspaces:
        print(
            f"{metadata.cwd:<{cwd_width}}  pid {metadata.pid:<7}  "
            f"up {format_duration(now - metadata.started_at)}"
        )
    print()
    print(
        f"{len(workspaces)} live daemon{'s' if len(workspaces) > 1 else ''} "
        "\u2014 cd into one, then: pr-react-bot --resume"
    )
    return 0


def print_stopped_daemons(cwds: list[Path] | None) -> int:
    """Stop the daemons of `cwds`, or every one, and print what became of each."""
    from .daemon import stop_daemons

    stopped = stop_daemons(cwds)
    stopped_cwds = {cwd for _pid, cwd, _is_stopped in stopped}
    missing_cwds = [cwd for cwd in cwds or () if cwd not in stopped_cwds]
    if not stopped and not missing_cwds:
        print("no live background daemon found; nothing to stop")
        return 0

    rows = [
        ("stopped" if is_stopped else "still stopping", str(cwd), f"pid {pid}")
        for pid, cwd, is_stopped in stopped
    ]
    rows += [("not running", str(cwd), "") for cwd in missing_cwds]
    status_width = max(len(status) for status, _cwd, _pid in rows)
    cwd_width = max(len(cwd) for _status, cwd, _pid in rows)
    print()
    for status, cwd, pid in rows:
        print(f"{status:<{status_width}}  {cwd:<{cwd_width}}  {pid}".rstrip())
    print()
    stopped_count = sum(1 for _pid, _cwd, is_stopped in stopped if is_stopped)
    print(f"{stopped_count} daemon{'' if stopped_count == 1 else 's'} stopped")
    return 0 if stopped_count == len(rows) else 1


def run_bot_manager(
    selected_cwd: str | None = None, hidden_run_ids: frozenset[str] = frozenset()
) -> int:
    """The bot list (-a) and each bot dashboard it opens, in turn, until one quits.

    `selected_cwd` puts the cursor on that bot's row the first time;
    `hidden_run_ids` are bots already stopped with q.
    """
    from .app import PrReactBotApp
    from .client import SessionClient
    from .daemon import SessionError, get_resume_metadata
    from .manager import BotManagerApp
    from .store import Store

    notice: tuple[str, str] | None = None
    stopped_run_ids: set[str] = set(hidden_run_ids)
    while True:
        cwd = BotManagerApp(
            selected_cwd=selected_cwd,
            notice=notice,
            hidden_run_ids=frozenset(stopped_run_ids),
        ).run()
        if cwd is None:
            return 0
        selected_cwd, notice = cwd, None
        try:
            # Store() and a recycle's reattach both work from the cwd.
            os.chdir(cwd)
            store = Store()
            # Read again, not the list's copy: a recycle may have changed the run id.
            metadata = get_resume_metadata(store)
        except (OSError, SessionError) as error:
            notice = (f"{cwd}: {error}", "error")
            continue

        app = PrReactBotApp(
            RunConfig(**metadata.config),
            store=store,
            session=SessionClient(metadata),
            can_go_back=True,
        )
        result = app.run()
        if result == "background":
            print(BACKGROUND_MESSAGE)
            return 0
        if result is None:
            # ctrl+q leaves quietly, as it does from a --resume dashboard.
            return 0
        if result == "stopped":
            # Its daemon still answers while its agents wind down, so hide it.
            # From the app: a recycle swaps its session for one with a new run id.
            stopped_run_ids.add(app.session.metadata.run_id)
        elif result != "back":
            severity = "warning" if result == "replaced" else "error"
            notice = (app.exit_message or result, severity)


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    config = parse_args(raw_args)
    if raw_args in LIST_ARGV:
        return print_workspaces()
    if raw_args in ALL_ARGV:
        return run_bot_manager()
    if raw_args == KILL_ALL_ARGV:
        return print_stopped_daemons(None)
    if config is None and raw_args not in RESUME_ARGV:
        # Only --kill is left; parse_args has checked it came alone.
        kill_dirs = get_parser().parse_args(raw_args).kill
        return print_stopped_daemons([Path(path).resolve() for path in kill_dirs])

    from .client import SessionClient
    from .daemon import (
        SessionError,
        get_resume_metadata,
        get_socket_path,
        get_start_error,
        start_daemon,
    )
    from .store import Store

    store = Store()
    try:
        if config is None:
            # get_resume_metadata has already rejected a config this version
            # cannot rebuild, so this cannot raise.
            metadata = get_resume_metadata(store)
            config = RunConfig(**metadata.config)
        else:
            # Before the preflight, so a refused start does not wait on pr-discover.
            # start_daemon checks again under the lock.
            if not config.dry_run:
                error = get_start_error(store, get_socket_path(Path.cwd()))
                if error:
                    raise SessionError(error)
            run_preflight(config)
            config.prompt = get_prompt()
            if config.dry_run:
                return print_dry_run(config)
            metadata = start_daemon(config, store)
    except (
        PreflightError,
        PromptError,
        GhError,
        DiscoverError,
        SessionError,
        PermissionError,
    ) as error:
        print(f"pr-react-bot: {error}", file=sys.stderr)
        return 1

    from .app import PrReactBotApp

    app = PrReactBotApp(
        config, store=store, session=SessionClient(metadata), can_go_back=True
    )
    result = app.run()
    # ← and q lead to the bot list, as on a dashboard opened from -a.
    if result == "back":
        return run_bot_manager(selected_cwd=metadata.cwd)
    if result == "stopped":
        # Its daemon still answers while its agents wind down, so hide it.
        # From the app: a recycle swaps its session for one with a new run id.
        return run_bot_manager(
            selected_cwd=metadata.cwd,
            hidden_run_ids=frozenset({app.session.metadata.run_id}),
        )
    if result == "background":
        print(BACKGROUND_MESSAGE)
    elif result == "replaced":
        print(
            "pr-react-bot: this dashboard was replaced by a newer --resume"
        )
    elif result in ("connection-error", "disconnected"):
        # The app records why the connection died; only here can it be read.
        print(f"pr-react-bot: {app.exit_message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
