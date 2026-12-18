---
type: ticket
status: closed
session: backend-ak-ci-red
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-18T09:48:29
closed_at: 2026-12-18T09:53:32
closed_sha: c6342a5
---
# CI 修紅：graphdoc 測試在 GitHub Actions 被彩色 log 行打紅

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`graphdoc/tests/test_graphdoc_groups.py`；必要時同目錄其他用同樣方式過濾 stderr 的測試。不改 `dev.chat` 的 log 行為、不改 CI workflow 的觸發條件
契約：不適用（只改測試）
對應：賦能（使用者看不到：main 的 CI 從 2026-12-16 起連續 60 次紅，每張單的 CI 都沒有在把關）
風險：低（只改測試，不改產品程式）
authorized: 「要，派單修 CI 紅的測試」（2026-12-18，使用者對協調 mini-16 (3)）

## 一句話

`test_missing_group_turns_check_red_and_names_the_node` 用 `" | INFO " not in line` 濾掉 log 行，再比對 graphdoc 的錯誤訊息。在 GitHub Actions 上 loguru 會上色，log 行變成 `\x1b[1mINFO    \x1b[0m`，濾不掉，於是 stderr 多一行而斷言失敗。本機沒有 TTY 不上色，所以本機綠。

## 已經知道的

- CI run 50203701910（f21d55a）：3.11 與 3.14 都是 1 failed, 1081 passed，就是這一條
- 最早查到的紅：2026-12-16 05:30 那次 run，同一條
- 混進來的那行：`dev.chat.intent_router:_build` 的 `[IntentRouter] compiled ...` INFO

## 這一步要改

1. 讓測試只比對 graphdoc 自己的錯誤行，不受別的套件 log 與上色影響。做法由你選，進度寫明選哪個與理由，例如：子行程 env 設 `NO_COLOR=1`、比對前去掉 ANSI 碼、或改成斷言「錯誤訊息那一行存在且只有一行」
2. 掃一次全 repo 測試有沒有同樣用字串濾 log 行的寫法（`grep -rn '| INFO' */tests`），有就一起改
3. 本機用 `FORCE_COLOR=1`（或能讓 loguru 上色的方式）跑一次那支測試，先確認改之前會紅、改之後會綠

## 最容易漏的地方

- 只在本機跑綠就宣稱修好：本機本來就綠。一定要用上色的條件重現一次紅，並看 push 後 main 的 CI 結果
- 把 `dev.chat` 的 INFO 關掉來過關：那是改產品行為遮測試，不做

## 不要做

- 不改 `dev.chat`、`dev.infra` 的 log 設定
- 不 skip 或 xfail 這支測試

實際路徑：push main → GitHub Actions ci.yml → pytest 跑到 graphdoc 測試
寫入端：無（只改測試）
驗收分派：執行者自驗
手冊：不適用（理由：只改測試）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 上色條件下，改之前那支測試紅、改之後綠（附指令與輸出）
2. push 後 main 的 CI run 綠（附 run id）；docflow 若同時併進來導致紅，分清楚是哪一條
3. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠

收尾：照 agent-kit 收尾規則，併 main 並 push；打 tag 由協調決定。
技術 skill：`python-expert`

## 落點

（結案時照 dev-checks ticket-format 填）

## 進度
- 09:48 session-window：派出 backend-ak-ci-red
- 09:50 backend-ak-ci-red：做法選「比對前去掉 ANSI 色碼」（理由：保留原斷言「stderr 除了 INFO log 只剩這一行錯誤」的嚴格度；NO_COLOR 只修子行程環境、換別種上色方式又會紅；只斷言存在會放過多出來的錯誤行）。全 repo 掃 `| INFO` 只有這一處，其他測試用 `in result.stderr` 不受影響
- 09:50 backend-ak-ci-red：上色重現 `FORCE_COLOR=1 uv run --python 3.11 pytest graphdoc/tests/test_graphdoc_groups.py -k missing_group`：改前 1 failed（errors[0] 是 `\x1b[32m2026-… | \x1b[1mINFO …[IntentRouter] compiled`，同 CI），改後 1 passed（3.11、3.14 皆是）
- 09:50 backend-ak-ci-red：全測 3.11、3.14 各 1018 passed, 64 skipped（一般與 FORCE_COLOR=1 皆綠）；`pre-commit run --all-files` 綠。風險低，不開 diff 審查
- 09:53 backend-ak-ci-red：push 後 main CI run 50204578907（b0492f4）綠：test 3.11、3.14、pre-commit 皆 success；這次沒有 docflow 同時併入
- 09:53 session-window：結案 backend-ak-ci-red @ c6342a5
