# 設定 PR-React-Bot

這份指南帶你在 Linux 上安裝 Bot、確認審查範圍，並設定重開機後自動啟動。

## 安裝並登入

用之後要執行 Bot 的帳號登入主機。從原始碼安裝需要 Git、Python 3.10 以上和 uv。
取得專案原始碼後，在專案根目錄執行下列指令。

```bash
make install
export PATH="$HOME/.local/bin:$PATH"
```

依 [安裝說明](../README.md#安裝) 把 `pr-discover` 放上 `PATH`。接著安裝並登入要用的
AI CLI，下文以 Codex 為例。用同一個帳號確認以下命令都能執行，且 `gh` 能讀取要審查的 repo。

```bash
pr-react-bot --help
pr-discover --help
gh auth status --hostname github.com
bash -ic 'codex login status'
```

若 `gh` 還沒登入，執行 `gh auth login --hostname github.com`。

## 建立工作目錄並試跑

Bot 從目前目錄讀取 `prompt.md`，並把審查狀態寫到同一個目錄。
設定一個固定的工作目錄，手動啟動、開機自啟和 `--resume` 都從這裡執行。

```text
~/workspace/reviewing/
|-- prompt.md
|-- start-pr-react-bot.sh
|-- cron.log
`-- .tmp/auto-review-pr-dashboard/
    `-- daemon.log
```

`cron.log` 會在排程執行時建立，`.tmp/` 會在 Bot 啟動後建立。

```bash
mkdir -p "$HOME/workspace/reviewing"
cd "$HOME/workspace/reviewing"
```

把審查指示存成這裡的 `prompt.md`，再把下面的範例存成 `start-pr-react-bot.sh`。

```bash
#!/bin/bash
set -e

export PATH="$HOME/.local/bin:$PATH"
cd "$HOME/workspace/reviewing"

if [[ ! -s prompt.md ]]; then
  echo "Missing or empty prompt: $PWD/prompt.md" >&2
  exit 1
fi

exec pr-react-bot codex \
  --repo-url owner/repo \
  --author github-login \
  "$@"
```

把 `owner/repo` 和 `github-login` 換成實際值。要審單一 PR 時，可以改用
`--pr-url https://github.com/owner/repo/pull/123`。
如果工具裝在其他位置，請把對應目錄加到腳本的 `PATH`。
若 `pr-discover` 是 AppImage，而主機沒有 FUSE，請在 `exec` 前加上
`export APPIMAGE_EXTRACT_AND_RUN=1`。

```bash
chmod +x start-pr-react-bot.sh
./start-pr-react-bot.sh --dry-run
```

確認 dry run 列出的 PR 範圍後，執行 `./start-pr-react-bot.sh` 開始審查。
按 dashboard 的 `d` 可關閉畫面，讓 daemon（背景程序）繼續跑。
要再打開畫面，從同一個目錄執行 `pr-react-bot -r`（`--resume`）。

## 設定重開機後自動啟動

cron 是 Linux 的排程服務，`@reboot` 會在服務啟動時執行一次。tmux 提供 dashboard
需要的終端機，讓 Bot 可以在你登入前啟動。

```text
cron          | run @reboot job
tmux          |       `--> open terminal in ~/workspace/reviewing
PR-React-Bot  |                 `--> read prompt.md and start daemon
```

重開機後會用啟動腳本的設定開始新的一輪。等 daemon 啟動後，再用 `--resume` 接回畫面。

確認主機裝了 tmux，且支援 `@reboot` 的 cron 服務已啟用。用部署帳號執行
`crontab -e`，加入下面這一行。它會等 30 秒讓網路先起來。若 `command -v tmux`
顯示另一個路徑，請把 `/usr/bin/tmux` 換成實際路徑。

```cron
@reboot /bin/sleep 30; PATH=/usr/local/bin:/usr/bin:/bin /usr/bin/tmux new-session -d -s pr-react-bot -c "$HOME/workspace/reviewing" /bin/bash -c './start-pr-react-bot.sh; exec /bin/bash -i' >>"$HOME/workspace/reviewing/cron.log" 2>&1
```

想在重開機前測試，先在 dashboard 按 `q` 停止手動啟動的 daemon，若正在審查則選
**Yes, quit** 確認；回到總 dashboard 後再按一次 `q` 離開。再把上面從 `PATH=...`
開始的命令貼到 shell 執行一次。

## 重開機後確認 Bot 在跑

```bash
"$HOME/.local/bin/pr-react-bot" -l
tmux attach -t pr-react-bot
```

`-l` 應該會列出 `~/workspace/reviewing` 的實際路徑。tmux 裡的 Bot 如果啟動失敗，
同一個窗格會留下錯誤訊息和 shell，你可以從那裡重跑 `./start-pr-react-bot.sh`。
要離開 tmux 又讓畫面繼續留著，按 `Ctrl-b` 再按 `d`。

| 看到的狀況 | 要查哪裡 |
|---|---|
| 沒有 tmux 工作階段 | 查 `crontab -l`、cron 服務狀態和 `~/workspace/reviewing/cron.log`。 |
| tmux 有畫面，但 Bot 沒啟動 | 看窗格內的錯誤，確認 `prompt.md`、`PATH`、`gh` 登入和 `pr-discover`。若是開機時網路還沒好，調長等待時間後再試。 |
| Bot 啟動後退出 | 查工作目錄下的 `.tmp/auto-review-pr-dashboard/daemon.log`。 |

要關閉開機自啟，從 `crontab -e` 移除該行，再到 dashboard 按 `q` 並確認停止現有 daemon。
更多操作細節見 [使用指南](guide.md)。
