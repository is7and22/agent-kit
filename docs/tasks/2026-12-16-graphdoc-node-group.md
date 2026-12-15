---
type: ticket
status: closed
repo: agent-kit
maps_to: [賦能]
session: backend-ak-node-group
dispatched_at: 2026-12-15T11:41:40
closed_at: 2026-12-15T11:46:50
closed_sha: d29f925
---
# graphdoc：節點標注加選填的 group 欄（節點屬於哪一區）

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`graphdoc/dev/graphdoc/labels.py`（`_FIELDS`、解析）、`flowchart_facts` 與 facts 輸出、`check.py`（`--require-declared`）、`render.py`（說明文件 .md）、測試、graphdoc README；不改其他子套件
契約：新增選填欄位，既有標籤檔不寫 group 照舊可讀、輸出不變；要改既有介面就停下來回報
對應：賦能（共用層，使用者看不到；第一個用的項目另外開單）
風險：低（說明文件的產生器，不碰執行時行為、金額與權限）
舊版 app 相容：不適用，函式庫

authorized: 「應該記錄在 agent 代碼的標注上」「畫面只是呈現」「要」（2026-12-16，使用者對 mini-16 (3)；「要」回「要不要先派一張 agent-kit 的單，開放節點的 group 欄？」）
解讀（可駁回）：group 是節點標注的一欄，與 label、domain 同層；畫面（各項目的文件頁）只讀 facts 呈現，不自己分組。

## 一句話

節點多的 agent 流程圖一張畫不清楚，各項目要能「先看幾個區、再看每區的節點」。區的歸屬是設計資訊，要記在節點標注上，由 graphdoc 輸出到 facts，畫面只讀。現在 `[nodes]` 只收 label、domain，多一欄整份讀不進來。

## 這一步要改

1. `[nodes.<id>]` 接受選填 `group`（字串，區的名稱）；`[routes]` 不加（判斷節點的區由來源節點推，畫面端的事）
2. facts：標籤段每個節點帶 `group`（沒寫為 null）；另輸出一份依標注順序整理的區清單（區名、所屬節點 id），key 名自定寫進 README
3. 一致性：同一個標籤檔只要有一個節點寫了 group，就要每個圖節點都寫；`--check` 對漏寫的節點逐一報錯（一個都沒寫的檔不檢查，舊項目照舊綠）
4. 說明文件 .md 的節點表多一欄「區」（有 group 時才出）
5. README 的標籤檔格式段補 group；版本號照慣例升 minor，CHANGELOG 有就寫

實際路徑：項目在 nodes 標籤檔寫 group → graphdoc 產 facts 與 .md → 項目的文件頁讀 facts 畫各區
寫入端：group 只由標籤檔寫，graphdoc 讀、不改
驗收分派：執行者自驗，不開 qa
手冊：不適用（函式庫，沒有使用者介面）
資源：手機 無；頻道 無；併主幹 收尾規則；閘門 無；等 無

## 最容易漏的地方

- 只開放 `_FIELDS` 沒進 facts：標籤檔讀得進來、畫面拿不到，不會有錯誤訊息
- 部分節點寫了 group 而 `--check` 沒擋：畫面少一個框，不會有錯誤訊息
- 既有不寫 group 的標籤檔輸出變了（多出空的區清單或欄位順序改變）：引用的項目重產 facts 會出現無關的差異

## 不要做

- 不打 tag（協調決定）
- 不在 graphdoc 裡畫分區的流程圖、不做展開收合
- 範例與測試不寫任何項目的節點名或業務名詞（本 repo 公開）

## 驗收

1. 帶 group 的標籤檔：facts 的節點有 group、區清單與標注一致（貼片段）。會紅：區清單少節點或順序亂
2. 拿掉其中一個節點的 group，`--check` 紅並指名那個節點（貼輸出）。會紅：不擋
3. 不寫 group 的既有 fixture：facts 與改前逐字相同（測試比對）。會紅：舊項目重產出現差異
4. 寫了 `[routes.x] group` 照舊報不認得的欄位
5. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠

## 進度
- 11:41 session-window：派出 backend-ak-node-group
- 11:46 backend-ak-node-group：完成。`[nodes.*]` 收選填 `group`；facts `flowchart` 在有 group 的檔多 `labels.*.group`（沒寫為 null）、`groups`（區名＋節點 id，依標籤檔順序）、`ungrouped`；一個都沒寫的檔不出這些鍵，既有 golden（`sample_agent_labeled.*`、v0.6.0）逐字不變；`[routes.*] group` 照舊報不認得的欄位。測試 `graphdoc/tests/test_graphdoc_groups.py`
- 11:46 backend-ak-node-group：暫定：漏寫 group 的錯誤在帶 `--check` 或 `--require-declared` 時都報（單子這一點兩處寫法不同：驗收寫 `--check`，範圍寫 `--require-declared`；兩個都報能滿足兩邊，要收窄只改 `cli.py` 一行）
- 11:46 backend-ak-node-group：暫定：.md 原本沒有以標籤為主的節點表（3.1 矩陣只列最外層節點），改成在流程圖段下加一張「節點與區」表（節點、名稱、區），只在有 group 時出
- 11:46 backend-ak-node-group：暫定：版本號不升。各子套件 pyproject 一直是 0.1.0，repo 版本只靠 tag，也沒有 CHANGELOG；tag 由協調打
- 11:46 backend-ak-node-group：驗證：Python 3.11、3.14 皆 635 passed／30 skipped；lint-imports、mypy、pre-commit --all-files 綠。會紅：拿掉 cli 的 group 檢查，`test_missing_group_turns_check_red_and_names_the_node` 紅。--check 輸出：`節點沒有寫區（node_labels.toml 有節點寫了 group，每個圖節點都要寫）：request:ask_missing`，結束碼 1
- 11:46 backend-ak-node-group：diff 審查：風險低，依規定不開審查子代理；python-expert skill 這台載不到（skills 與 plugins 都找不到），照現有程式風格寫
- 11:46 session-window：結案 backend-ak-node-group @ d29f925
