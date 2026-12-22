**繁體中文** | [English](guide.en.md)

# PR-React-Bot 使用指南

這份指南補充 [README](../README.md) 沒寫的細節。第一次用的話，看 README 就夠了；遇到問題，
或想知道某個行為背後的原因，再回來查這裡。

## 名詞對照

| 名詞 | 白話解釋 |
|---|---|
| daemon | 在背景一直跑的小管家，佇列和進度都歸它管 |
| dashboard / TUI | 終端機上的畫面，只是 daemon 的螢幕，關掉不影響工作 |
| bot / 總 dashboard | 一個 bot 就是一個工作目錄的 daemon；總 dashboard（`-a`）像總控台，把你所有的 bot 列在一起 |
| `ai_cli` | 你要用的 AI CLI。支援 `codex`、`claude`、`pi`、`opencode`，也接受 `codex-personal` 這種後面加了 `-xxx` 的名字 |
| agent | 實際去審某一個 PR 的 AI process |
| `pr-discover` | 另一個 CLI，這個工具靠它搜尋 PR |
| `prompt.md` | 給 agent 的審查指示，整個檔案就是 prompt |
| 一輪（loop） | 找一次 PR、把該審的都審完，算一輪 |
| marker | agent 審完後留在 PR 上的隱藏留言，像書籤一樣記下審到哪個 commit |
| `Full` / `Incremental` / `Skip` / `Unknown` | 這一輪對某個 PR 的判斷：還沒審過 / 審過，但之後 head 變了 / 目前的 head 已經審過 / 讀不到這個 PR，所以沒有判斷 |
| cooldown | 撞到用量上限後，整輪先停下來等的那段時間 |
| 換班（recycle） | daemon 定期把工作交給一個新的 daemon |
| process group | 一個 process 和它開出來的子 process，要砍就一起砍 |

## 安裝做了哪些事

`make install` 會先跑 `uv tool install .`，把 `pr-react-bot` 放上 `PATH`。
接著在 `~/.bashrc.d/pr-react-bot` 放一個 symlink，裡面定義了一個同名的 shell
function，要開新的 shell 才會載入它。

為什麼需要這個 function？因為你的 `ai_cli` 可能是一個 bash function，而不是執行檔。這個
shell function 就是所謂的 wrapper，它會用 `BASH_FUNC_<name>%%` 把你選的那個 function
匯出去，daemon 開出來的 process 才叫得到它。

每個 PR 的 AI 都在 `bash -ic` 裡跑（`tests/test_config_parity.py` 會檢查這件事）。
`bash -ic` 會先載入 `~/.bashrc` 再叫 `ai_cli`，所以就算沒經過 wrapper，`~/.bashrc`
裡定義的 function 還是叫得到。兩件事要記得：

- `~/.bashrc` 裡如果也定義了同名的 function，它會蓋掉 wrapper 匯出的那份。
- 你的 shell 啟動時印出來的東西，也會出現在 PR 的 log 裡。

所有 make 指令：

| 指令 | 做什麼 |
|---|---|
| `make` | 跑 `uv sync`，只把依賴裝進本地的 `.venv` |
| `make install` | 裝 CLI 和 shell wrapper。重裝（用這個或其他方式）前，先在 dashboard 按 `q` 停掉 daemon：還在跑的 daemon 是舊程式，下次換班會用新裝的檔案開接班的 daemon，對不上的話換班就會失敗，daemon 也跟著結束，原因寫在 `daemon.log` |
| `make uninstall` | 移除上面兩樣，連 daemon 的 socket 目錄一起刪。daemon 還在跑的話它會拒絕，請先在 dashboard 按 `q` 或跑 `pr-react-bot --kill-all`，或加 `FORCE=1` 強制執行。它不會動 `.tmp/pr-react-bot/`；symlink 也只有在還指向這個 repo 時才刪 |
| `make test` | 在 uv 環境裡跑測試 |
| `make clean` | 刪掉 `.venv`、`__pycache__` 和產生出來的 `requirements.txt` |
| `make requirements` | 選用：從 `uv.lock` 產生版本鎖死的 `requirements.txt` |

從原始碼安裝 `pr-discover` 時，可以使用 `references/pr-discover` 裡鎖定版本的子模組。
你需要 Python 3.10 以上、uv，以及能存取此 GitHub repo 的 SSH 別名 `github.com-scott1028`。
在 PR-React-Bot 的根目錄執行下列指令，裝完 `pr-discover` 就在 `PATH` 上了。

```bash
git submodule update --init -- references/pr-discover
make -C references/pr-discover install
```

要在 Linux 遠端部署並設定開機自啟，請看 [Bot 設定指南](bot-setup.md)。

## 從 pr-review-bot 升級

這個工具以前叫 PR-Review-Bot，現在改名 PR-React-Bot，指令從 `pr-review-bot` 換成
`pr-react-bot`。新版不會留下舊指令，所以以前裝過的話，要照這一節換一次。

| 項目 | 以前 | 現在 |
|---|---|---|
| 指令 | `pr-review-bot` | `pr-react-bot` |
| Python 模組 | `python3 -m pr_review_bot` | `python3 -m pr_react_bot` |
| shell wrapper | `~/.bashrc.d/pr-review-bot` | `~/.bashrc.d/pr-react-bot` |
| socket 目錄 | `/tmp/auto-review-pr-dashboard-<uid>/` | `/tmp/pr-react-bot-<uid>/` |
| Releases 檔名 | `pr-review-bot-<version>-…` | `pr-react-bot-<version>-…` |
| 工作目錄的紀錄 | `.tmp/auto-review-pr-dashboard/` | `.tmp/pr-react-bot/`。舊目錄不搬，下次換班清掉；loop 序號從 1 重新開始 |

用 `make install` 裝的，在還沒 `git pull` 的舊 repo 裡依序執行：

```bash
pr-review-bot --kill-all   # 停掉舊版的 daemon；0.3.0 之前沒有這個 flag，改到各個 dashboard 按 q
make uninstall             # 舊的 Makefile 會移除 pr-review-bot 和它的 wrapper
git pull
make install               # 裝上 pr-react-bot，裝完開一個新的 shell
```

已經先 `git pull` 了？舊的 Makefile 不在了，就手動移除：

```bash
make install                                  # 裝上 pr-react-bot
pr-react-bot --kill-all                       # 舊版開的 daemon 它也認得，一起停掉
uv tool uninstall pr-review-bot
rm -f ~/.bashrc.d/pr-review-bot
rm -rf /tmp/auto-review-pr-dashboard-$(id -u)
```

三件事要記得：

- 舊版開的 daemon，新版接不回去：`-l` 不會列出它，`-r` 會回
  `daemon metadata does not belong to this working directory`，在同一個目錄啟動也會被擋，
  訊息裡有舊 daemon 的 pid。用 `pr-react-bot --kill <dir>` 或 `--kill-all` 停掉再啟動就好。
- 你自己的啟動腳本、cron、tmux 設定裡寫的 `pr-review-bot`，要換成 `pr-react-bot`。
- 用 Releases 打包版的話，下載 `pr-react-bot-` 開頭的新檔換掉舊檔；如果你把它放成
  `~/.local/bin/pr-review-bot`，記得改名成 `pr-react-bot`。

## 每一輪 loop 做什麼

每一輪都照同樣的四個步驟走：

1. **找 PR**：交給 `pr-discover`。工具每一輪跑它一次，啟動時也先跑一次來檢查範圍。
   - 範圍由 `pr-discover` 檢查。`--repo-url` 可以填 `owner/repo`、GitHub 的 https url
     （可以帶 `.git`），或 `git@github.com:owner/repo.git` 這種 ssh remote；填成 PR 的
     url 會被擋下來，提醒你改用 `--pr-url`。範圍有錯的話，工具會印出 `pr-discover`
     給的原因，以 exit 1 結束，這時還沒開 daemon，也還沒建 `prompt.md`。
   - 工具從來不加 `--`，所以每次都是 dry run：它不派工，也不寫自己的狀態檔。
   - 搜尋、Draft 和標題有 `[WIP]` / `WIP:` 的判斷都由它做。每個 `--reviewer` 會用
     `review-requested:` 和 `reviewed-by:` 各查一次。
   - 同時給了 `--author` 和 `--reviewer` 的話，PR 要兩邊都符合；`--pr-url` 指定的 PR
     一律留下。
   - `--pr-discover-exclude-branch PATTERN` 會原樣變成 `pr-discover --exclude-branch PATTERN`：
     head branch 完整符合 PATTERN 的 PR 直接從結果拿掉，表上看不到。只有 `*` 是萬用字元，
     其他字元照字面比對、分大小寫；`--pr-url` 指定的 PR 一律留下。PATH 上的 `pr-discover`
     太舊、不認得這個 flag 時，啟動會停在範圍檢查。
   - `--dry-run` 的表和詳情頁上的 `matched:`，是它回報的 `matched_axes`，也就是哪些
     搜尋條件找到這個 PR。舊版的 `pr-discover` 沒有這個欄位，這一行就是空的（詳情頁
     顯示 `-`）。
   - 整次 `pr-discover` 最多跑 `DISCOVER_TIMEOUT_SEC`（120 秒，在 `discover.py`），
     這是整次執行的上限，不是每個 `gh` 呼叫各自算。
2. **判斷要不要審**：每個 PR 都跑一次
   `gh pr view --json title,author,headRefOid,comments`，標題、作者和 head 都以這次的
   結果為準。
   - `pr-discover` 判成 Draft 或 WIP 的 PR，直接是 `Skip (WIP)`。
   - 其他的看 gh 帳號自己貼的最新一則 review summary
     （`<!-- pr-review-findings-summary: schema=v1 ... -->`）。`Skip` 的 PR 一樣看得到，
     只是不會派 agent。

     | 狀況 | 判斷 |
     |---|---|
     | 沒有任何 marker | `Full` |
     | `reviewed-head` 跟現在的 head 不同 | `Incremental` |
     | head 相同，`discussion-scanned-through` 之後有新討論 | `Incremental` |
     | head 相同，沒有新討論 | `Skip` |

   - 新討論是別人新增或編輯、內文不是空的 issue comment、review 或 inline comment
     （含 thread 回覆）。gh 帳號自己，和 GitHub 標成 `Bot` 的帳號都不算。
     `discussion-scanned-through=none` 時，任何一則都算新討論。
   - 有些 CI 帳號在 GitHub 上是一般使用者，每次 build 都留言。agent 不把這種留言當討論，
     PR 就會每輪重跑。加上 `--ignore-comment-author LOGIN`（可重複，不分大小寫），它的
     issue comment、review 和 inline comment 就都不算新討論。`--gate eyes` 和
     `--gate pass` 不看這個參數。
   - 別人的 review 內文也有這個限制：如果 agent 沒把 `discussion-scanned-through` 推過
     那則 review 的時間，這個 PR 會每輪重跑，直到時間點推過去為止。
   - head 相同時才會多跑一個 `gh api graphql` 查討論，只看最新 100 則留言和 100 則
     review。只按 Resolve、沒有留言的話偵測不到。
   - 沒有 summary 時，改看最新一則舊的 `<!-- review-pr-branches: head=<sha> -->` marker：
     SHA 不同是 `Incremental`，相同是 `Skip`，不看討論。
   - 加了 `--gate eyes` 就不看 marker，改用兩個 `gh api graphql` 查 issue comment 和
     review（含 inline comment 與 thread 回覆）：有任何一則帶 gh 帳號的 eyes 反應就是
     `Full`，沒有就是 `Skip`。查詢失敗時，跟下面一樣只有那個 PR 變成 `failed`。
   - 加了 `--gate pass` 也不看 marker，改用一個 `gh api graphql` 查 gh 帳號自己貼的
     review summary。恰好一則，而且 marker 的 `pr`、`reviewed-head`、`verdict` 各出現一次，
     分別等於這個 PR、現在的 head 和 `pass`，才是 `Full`，其他都是 `Skip`。最後編輯
     summary 的是其他使用者，或那個帳號已刪除、查不到，也是 `Skip`；GitHub 標成 `Bot` 的
     app 自動編輯（例如補上 ticket 連結）不影響。你已經 approve、request changes、有還沒送出的
     草稿 review，或 review 被人撤回，也是 `Skip`；只有因為新 push 而自動失效的 approve 不算。只看最新 100 則留言。
     approve 由 agent 照 `prompt.md` 送出，pr-react-bot 自己不會 approve，「貼了什麼」也
     不會算到它。
   - 某個 PR 的 `gh` 查詢失敗或回傳異常時，只有它變成 `failed`，判斷顯示 `Unknown`；
     `pr-discover` 已經跳過的 PR 則維持 skip。
   - 每個 `gh` 呼叫最多等 `GH_TIMEOUT_SEC`（120 秒，在 `gate.py`）。
3. **審**：剩下的 PR 每個派一個 agent，同時最多 `--parallel` 個，審查指示來自
   `prompt.md`。`--pr-timeout` 算的是 agent 本身；agent 結束後，輸出最多再收
   `OUTPUT_DRAIN_SEC`（2 秒，在 `runner.py`），然後整個 process group 收到 SIGKILL，
   所以 agent 留在背景的子 process 拖不住這個 PR。
4. **記下貼了什麼**：每次跑之前和之後，各記一次 PR 上所有留言的 id，
   兩邊一比就知道新貼了什麼。這是以 GitHub 上的資料為準，不去解析 agent 的輸出。只有帶
   `review-pr-branches` marker 的留言才算數，所以隊友在中途貼的留言不會算進來。

## agent 撞到用量上限時

agent 撞到用量上限之後，每個 PR 都會很快失敗。不停下來的話，剩下的佇列幾秒內就燒光了，
所以工具會偵測這種情況，讓整輪先停下來等。

偵測只看**失敗**的 run，所以正常的審查不會誤觸。符合下面任一條就算撞到：

- 失敗輸出的最後一段對得上 quota 的樣式，例如 `usage limit`、`429`、`quota`。
- 不管錯誤訊息寫什麼，連續失敗兩次。這條也能抓到登入過期、CLI 壞掉、網路斷線這類問題。

撞到之後，那個 PR 會以 `queued` 狀態回到佇列**最前面**，整輪 loop 停在一個 banner 後面，等
`--cooldown` 分鐘。已經在跑的 `--parallel` agents 會先跑完，它們如果也失敗，就算在同一次
cooldown 裡。幾種特殊情況：

- 已經貼過留言的 run，或是留言快照失敗、沒人知道到底貼了沒有的 run，會改標成 `failed`，
  不會重排，因為重跑可能會重複貼。
- 同一輪 cooldown 滿 3 次，這一輪就放棄，等 `--interval` 之後的下一輪再來。
- 每次失敗，agent 最後的輸出都會記在那個 PR 的 `error` 欄位，方便你事後查。

## daemon 換班和 socket 的細節

socket 所在的目錄權限是 `0700`。旁邊有一個 `.lock`，讓同時發生的啟動排隊；每次啟動、
換班（recycle）、停止時，都會清掉沒人在用的 `.lock`/`.sock`。

能不能啟動，在跑 `pr-discover` 的 preflight 之前就會先查，被拒絕就不用等探索跑完；拿到
`.lock` 之後還會再查一次。這三種情況會拒絕：這個目錄的 socket 還連得上；目錄裡
`daemon.json` 記的 socket 還連得上（例如換了路徑寫法，或舊版在 `TMPDIR` 開的 daemon），
這時會印出它的 pid；`.tmp/pr-react-bot/` 屬於別的使用者。只有第一種可以直接
`--resume`。socket 不放 `TMPDIR`，是因為各個 shell 的 `TMPDIR` 可能不一樣，macOS 的
`TMPDIR` 又長到會讓 socket 路徑超過 104 bytes 的上限。

`--kill` 和 `--kill-all` 送 SIGTERM 給 daemon，停法跟按 `q` 一樣，然後最多等
`STOP_TIMEOUT_SEC`（15 秒，在 `daemon.py`）。剛好碰上換班的話，接班的新 daemon 也會一起
停掉。時間到還沒停的會標成 `still stopping`；有這種 daemon，或指定的目錄沒有 daemon，
exit code 就是 1。

TUI 接上時要先握手確認（handshake），daemon 會核對 protocol version、run id、cwd，
三個都對才接受。client 收得太慢也是 daemon 負責處理：每秒一次的 tick 不附 snapshot，buffer
積超過 1 MiB 的 client，daemon 會直接斷掉它。

總 dashboard（`-a`）只是探頭看一眼，不握手：它每 2 秒對每個 daemon 開一條新連線，第一則
訊息送 `status`，daemon 回一份 snapshot 就關掉連線，不把它當成 client。比這個功能舊的
daemon 會回錯誤，那一列就顯示 `-`。按 `enter` 進入某個 bot 時才真的握手接上，這時跟
`--resume` 一樣，會把別處開著的 dashboard 擠掉。

換班時，`run_forever` 會返回。舊 daemon 先拿住 `.lock`，清空 `.tmp/`（`state.json`
會寫回去），再把 loop 狀態從 stdin 交給接班的新 daemon。TUI 會等 `daemon.json` 出現新的
`run_id`，再自動接上去。

## 限制和特殊情況

- daemon 裡出了例外而崩潰時，一樣會停掉每個 agent，並把 traceback 寫進 `daemon.log`。
  daemon 如果沒機會收尾就死掉（例如被 SIGKILL），它開的 agents 會繼續跑。下次啟動時，
  工具會照 `daemon.json` 裡的 `agent_groups` 砍掉那些 process group，pid 已經被別的
  process 重用的會跳過。如果某個子孫 process 自己呼叫過 `setsid`，就管不到它了。
- log 面板只是記憶體裡的顯示，有上限，完整內容在 `.log` 檔裡。超過 2000 字元的行只顯示前
  2000 個字元，後面接 `(+N chars)`。
- 面板最多留最後 2000 行，而且只有正在跑的 PR 會一直 buffer。`.log` 檔裡如果有超過 64KiB
  都沒換行的輸出，會硬切成好幾行。

## 跑測試和發新版

```bash
make test                               # 283 個測試,不連網
python3 -m unittest discover -s tests   # 同上,不用 uv
```

要發新版，改 `pyproject.toml` 的 `[project].version`，然後 push 到 `master`。Release
workflow 會拿它跟已經發布過的版本比，只有比較高才會發布，流程是：跑測試 → 打包 Linux
AppImage（x86_64/aarch64）和
macOS bundle（aarch64）→ 發 GitHub Release。

想手動發的話，到 Actions → Release → Run workflow，這樣不會檢查版本。tag 的格式是
`v<version>-<commit 前 8 字>`。改版本時記得跑 `uv lock`，並把 `uv.lock` 一起 commit。
