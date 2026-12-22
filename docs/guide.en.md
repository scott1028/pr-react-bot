[繁體中文](guide.md) | **English**

# PR-React-Bot guide

This guide covers the details the [README](../README.en.md) leaves out. For a first run,
the README is enough; come back here when something goes wrong or you want to know why the
tool behaves a certain way.

## Glossary

| Term | In plain words |
|---|---|
| daemon | the caretaker running in the background; it owns the queue and the progress |
| dashboard / TUI | the screen in your terminal; it's only the daemon's screen, so closing it stops nothing |
| bot / bot list | one bot is one working directory's daemon; the bot list (`-a`) is the control room that lists all of yours |
| `ai_cli` | the AI CLI you use. `codex`, `claude`, `pi`, and `opencode` are supported, and so are names with a `-xxx` suffix such as `codex-personal` |
| agent | the AI process that actually reviews one PR |
| `pr-discover` | a separate CLI this tool uses to search for PRs |
| `prompt.md` | the review instructions for the agent; the whole file is the prompt |
| round (loop) | one pass: find PRs, then review everything that needs it |
| marker | a hidden comment the agent leaves on the PR when it finishes, like a bookmark recording which commit was reviewed |
| `Full` / `Incremental` / `Skip` / `Unknown` | this round's call on a PR: never reviewed / reviewed, but the head has moved since / current head already reviewed / the PR could not be read, so there is no call |
| cooldown | the time the whole round waits after hitting a usage limit |
| shift change (recycle) | the daemon periodically hands its work to a fresh daemon |
| process group | a process plus the child processes it started; they get killed together |

## What install does

`make install` first runs `uv tool install .`, which puts `pr-react-bot` on
`PATH`. Then it leaves a symlink at `~/.bashrc.d/pr-react-bot` that defines a
shell function of the same name; a new shell is what loads it.

Why the function? Your `ai_cli` may be a bash function rather than a binary. This shell
function, the wrapper, exports the function you picked through `BASH_FUNC_<name>%%`, so
the processes the daemon starts can call it.

Each PR's AI runs under `bash -ic` (`tests/test_config_parity.py` checks this). `bash -ic`
loads `~/.bashrc` before calling `ai_cli`, so a function defined in `~/.bashrc` still
works even when the wrapper is bypassed. Two things to keep in mind:

- If `~/.bashrc` also defines a function with the same name, it shadows the one the
  wrapper exported.
- Whatever your shell prints at startup also shows up in the PR log.

Every make target:

| Target | What it does |
|---|---|
| `make` | runs `uv sync`: dependencies only, into the local `.venv` |
| `make install` | installs the CLI and the shell wrapper. Before this or any other reinstall, press `q` in the dashboard to stop the daemon: a running daemon keeps its old code, its next shift change starts the successor from the newly installed files, and if the two don't fit, the shift change fails and the daemon ends, with the reason in `daemon.log` |
| `make uninstall` | removes both, including the daemon socket directory. It refuses while the daemon is running, so press `q` in the dashboard or run `pr-react-bot --kill-all` first, or force it with `FORCE=1`. It leaves `.tmp/pr-react-bot/` alone, and removes the symlink only if it still points at this repo |
| `make test` | runs the tests in the uv environment |
| `make clean` | removes `.venv`, `__pycache__`, and the generated `requirements.txt` |
| `make requirements` | optional: generates a pinned `requirements.txt` from `uv.lock` |

To install `pr-discover` from source, use the pinned Git submodule at
`references/pr-discover`. You need Python 3.10 or newer, uv, and the SSH host alias
`github.com-scott1028` configured with access to the GitHub repo.
Run these commands from the PR-React-Bot repo root to put `pr-discover` on your `PATH`.

```bash
git submodule update --init -- references/pr-discover
make -C references/pr-discover install
```

## Upgrading from pr-review-bot

This tool used to be PR-Review-Bot. It is now PR-React-Bot, and the command changed from
`pr-review-bot` to `pr-react-bot`. The new version leaves no old command behind, so if you
installed it before, switch over once with this section.

| Item | Before | Now |
|---|---|---|
| Command | `pr-review-bot` | `pr-react-bot` |
| Python module | `python3 -m pr_review_bot` | `python3 -m pr_react_bot` |
| Shell wrapper | `~/.bashrc.d/pr-review-bot` | `~/.bashrc.d/pr-react-bot` |
| Socket directory | `/tmp/auto-review-pr-dashboard-<uid>/` | `/tmp/pr-react-bot-<uid>/` |
| Releases file names | `pr-review-bot-<version>-…` | `pr-react-bot-<version>-…` |
| Records in the working directory | `.tmp/auto-review-pr-dashboard/` | `.tmp/pr-react-bot/`. The old directory is not moved and goes at the next shift change; loop numbers restart at 1 |

Installed with `make install`? Run these in order in your old repo, before `git pull`:

```bash
pr-review-bot --kill-all   # stop the old daemons; before 0.3.0 there is no such flag, so press q in each dashboard
make uninstall             # the old Makefile removes pr-review-bot and its wrapper
git pull
make install               # installs pr-react-bot; open a new shell afterwards
```

Already pulled? The old Makefile is gone, so remove the old install by hand:

```bash
make install                                  # installs pr-react-bot
pr-react-bot --kill-all                       # it finds the old version's daemons too
uv tool uninstall pr-review-bot
rm -f ~/.bashrc.d/pr-review-bot
rm -rf /tmp/auto-review-pr-dashboard-$(id -u)
```

Three things to remember:

- The new version cannot attach to a daemon the old one started: `-l` does not list it,
  `-r` answers `daemon metadata does not belong to this working directory`, and a new start in
  that directory is refused with the old daemon's pid. Stop it with `pr-react-bot --kill <dir>`
  or `--kill-all`, then start again.
- Replace `pr-review-bot` with `pr-react-bot` in your own start scripts, cron lines, and tmux
  setup.
- Using a Releases binary? Download the new file starting with `pr-react-bot-` in place of the
  old one. If you kept it as `~/.local/bin/pr-review-bot`, rename it to `pr-react-bot`.

## What each loop round does

Every round follows the same four steps:

1. **Find PRs.** `pr-discover` does this. The tool runs it once per round, and once at
   startup to check the scope.
   - `pr-discover` checks the scope. `--repo-url` takes `owner/repo`, the repo's GitHub
     https url (`.git` allowed), or an ssh remote like `git@github.com:owner/repo.git`;
     give it a PR url and it refuses, telling you to use `--pr-url` instead. With a bad
     scope, the tool prints `pr-discover`'s reason and exits 1, before any daemon starts
     and before `prompt.md` is created.
   - The tool never passes `--`, so every run is a dry run: it dispatches nothing and
     never writes its own state.
   - The search, Drafts, and `[WIP]` / `WIP:` titles are all its call. Each `--reviewer`
     is searched once with `review-requested:` and once with `reviewed-by:`.
   - With both `--author` and `--reviewer`, a PR has to match both; a PR named by
     `--pr-url` is always kept.
   - The `matched:` line in the `--dry-run` table and on the detail page is its
     `matched_axes`: the search conditions that found the PR. An older `pr-discover`
     without that field leaves the line empty (`-` on the detail page).
   - The whole `pr-discover` run gets `DISCOVER_TIMEOUT_SEC` (120s, in `discover.py`).
     That limit covers the entire run, not each `gh` call.
2. **Decide whether to review.** Every PR gets one
   `gh pr view --json title,author,headRefOid,comments`, and its title, author, and head
   come from that.
   - A PR `pr-discover` called a Draft or WIP becomes `Skip (WIP)` right away.
   - For the rest, the tool reads the newest review summary the gh login posted
     (`<!-- pr-review-findings-summary: schema=v1 ... -->`). `Skip` PRs still show up; they
     just never get an agent.

     | Situation | Verdict |
     |---|---|
     | no marker at all | `Full` |
     | `reviewed-head` differs from the current head | `Incremental` |
     | same head, new discussion after `discussion-scanned-through` | `Incremental` |
     | same head, no new discussion | `Skip` |

   - New discussion is an issue comment, review, or inline comment (thread replies
     included) with text that someone else added or edited. The gh login itself and
     accounts GitHub types as `Bot` don't count. With `discussion-scanned-through=none`,
     any of them is new.
   - Some CI accounts are ordinary users to GitHub and comment on every build. The agent
     doesn't treat those comments as discussion, so the PR would run again every round.
     With `--ignore-comment-author LOGIN` (repeatable, case-insensitive), that account's
     issue comments, reviews, and inline comments are not new discussion. `--gate eyes`
     and `--gate pass` don't use this flag.
   - Someone else's review text has the same limit: if the agent doesn't move
     `discussion-scanned-through` past that review, the PR runs again every round until it
     does.
   - Only a matching head costs one more `gh api graphql` query for the discussion, and it
     reads the latest 100 comments and 100 reviews. Resolving a thread without a comment
     goes unnoticed.
   - Without a summary, the tool falls back to the newest older marker,
     `<!-- review-pr-branches: head=<sha> -->`: a different SHA means `Incremental`, the
     same one means `Skip`, and discussion is not read.
   - With `--gate eyes` the marker is ignored. Two `gh api graphql` queries read issue
     comments and reviews (inline comments and thread replies included): any of them
     carrying the gh login's eyes reaction means `Full`, none means `Skip`. A failed query
     fails only that PR, as below.
   - `--gate pass` ignores the marker too. One `gh api graphql` query reads the review
     summary the gh login posted. Exactly one summary, whose marker has `pr`,
     `reviewed-head`, and `verdict` once each and equal to this PR, the current head, and
     `pass`, means `Full`; anything else means `Skip`, and so does a summary last edited
     by another user or by a deleted account. An edit by an app GitHub types as `Bot`,
     such as one that links ticket ids, is fine. An approval, a change request, or an
     unsent draft review of yours, or one a person withdrew, also means `Skip`; only an
     approval that a new push made stale does not count. Only the latest 100 comments are
     read. The agent approves, following `prompt.md`; pr-react-bot never approves by
     itself, and an approval is not counted as posted.
   - When a `gh` query for one PR fails or returns something unexpected, only that PR
     fails, and its verdict shows `Unknown`; a PR `pr-discover` already skipped stays
     skipped.
   - Each `gh` call gets `GH_TIMEOUT_SEC` (120s, in `gate.py`).
3. **Review.** Each remaining PR gets its own agent, at most `--parallel` at a time,
   following `prompt.md`. `--pr-timeout` covers the agent itself; once it exits, its
   output gets `OUTPUT_DRAIN_SEC` (2s, in `runner.py`) to drain, then the whole process
   group gets SIGKILL, so a child the agent left behind can't hold the PR up.
4. **Record what was posted.** Before and after each run, the tool snapshots the ids of
   every comment on the PR; comparing the two shows what's new. This trusts GitHub, not
   the agent's output. Only comments carrying the `review-pr-branches` marker count, so
   comments a teammate posts mid-run aren't recorded.

## When an agent hits a usage limit

Once an agent hits a usage limit, every PR after it fails fast. Without a pause, the rest
of the queue would burn through in seconds, so the tool detects this and makes the whole
round stop and wait.

Detection only looks at **failed** runs, so a normal review never trips it. Either of
these counts:

- The tail of the failed output matches a quota pattern, such as `usage limit`, `429`, or
  `quota`.
- Two failures in a row, whatever the error says. This also catches an expired login, a
  broken CLI, or a dead network.

After that, the PR goes back to the **front** of the queue as `queued`, and the round
waits behind a banner for `--cooldown` minutes. Agents already running under `--parallel`
finish first, and if they fail too, those failures count toward the same cooldown. A few
special cases:

- A run that already posted comments, or whose comment snapshot failed so nobody knows
  what it posted, is marked `failed` instead of requeued, since a rerun might post
  duplicates.
- After 3 cooldowns in one round, the round gives up and waits for the next one,
  `--interval` later.
- Every failure records the agent's last output in that PR's `error` field, so you can
  look at it afterwards.

## Shift changes and the socket

The socket's directory is mode `0700`. A `.lock` next to it makes simultaneous startups
wait their turn, and every start, shift change (recycle), and stop clears unclaimed
`.lock`/`.sock` pairs.

Whether a start may go ahead is checked before the `pr-discover` preflight, so a refused
start doesn't wait for discovery, and checked again once it holds `.lock`. It is refused
when this directory's socket still answers; when the socket recorded in the directory's
`daemon.json` still answers (a different spelling of the path, or a daemon an older
version opened under `TMPDIR`), with that daemon's pid in the message; or when
`.tmp/pr-react-bot/` belongs to another user. Only the first can simply
`--resume`. The socket stays out of `TMPDIR` because shells can disagree on it, and
macOS's is long enough to push a socket path past the 104-byte limit.

`--kill` and `--kill-all` send the daemon SIGTERM, which stops it the same way `q` does,
then wait up to `STOP_TIMEOUT_SEC` (15s, in `daemon.py`). A daemon caught mid shift change
hands over to a successor, and that one is stopped too. A daemon that hasn't exited by
then shows as `still stopping`; that, or a named directory without a daemon, exits 1.

When the TUI attaches, it first does a handshake, a quick check that both sides belong
together: the daemon compares the protocol version, run id, and cwd, and accepts only if
all three match. Slow clients are the daemon's job too: the once-a-second tick carries no
snapshot, and the daemon drops any client whose buffer passes 1 MiB.

The bot list (`-a`) only peeks and never handshakes: every 2 seconds it opens a new
connection to each daemon and sends `status` as its first message; the daemon answers
with one snapshot and closes the connection without making it the client. A daemon older
than this feature answers with an error, and its row shows `-`. Pressing `enter` on a bot
is what really attaches, so, like `--resume`, it replaces a dashboard open elsewhere.

At a shift change, `run_forever` returns. The old daemon takes `.lock`, clears `.tmp/`
(writing `state.json` back), and hands the loop state to its successor via stdin. The TUI
waits for a new `run_id` in `daemon.json`, then reattaches on its own.

## Limits and edge cases

- A daemon that crashes on an exception still stops every agent and writes the traceback
  to `daemon.log`. If the daemon dies without a chance to clean up (a SIGKILL, say), its
  agents keep running. On the next start, the tool kills those process groups using
  `agent_groups` in `daemon.json`, skipping any pid that another process has since
  reused. A descendant that called `setsid` itself is out of reach.
- The log panel is an in-memory view with limits; the full text is in the `.log` file. A
  line over 2000 characters shows only its first 2000, followed by `(+N chars)`.
- The panel keeps the last 2000 lines, and only running PRs keep buffering. In the `.log`
  file, output that runs past 64KiB without a newline gets hard-wrapped into several
  lines.

## Tests and releases

```bash
make test                               # 283 tests, no network
python3 -m unittest discover -s tests   # same, without uv
```

To ship a release, bump `[project].version` in `pyproject.toml` and push to `master`. The
Release workflow compares it against every published version and publishes only if it's
higher: tests → Linux AppImages (x86_64/aarch64) +
a macOS bundle (aarch64) → GitHub Release.

To publish by hand, go to Actions → Release → Run workflow; that skips the version check.
The tag looks like `v<version>-<first 8 chars of commit>`. When you bump the version, run
`uv lock` and commit `uv.lock` too.
