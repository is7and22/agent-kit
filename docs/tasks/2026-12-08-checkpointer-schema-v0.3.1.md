# open_postgres_checkpointer 加 schema 參數（v0.3.1）

主題歸：mini-16（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`infra/dev/infra/checkpointer.py` 與它的測試、README 的說明；其他子套件不動
契約：不用改，因為只在既有函式加一個選填參數，預設行為不變

## 一句話

引用端要把 checkpoint 表放在獨立的 Postgres schema 時，現在得自己先 `CREATE SCHEMA` 再在 conninfo 塞 `options=-c search_path=...`，每個項目寫一份。把這段收進 `open_postgres_checkpointer` 的選填參數 `schema=`，不給時行為與現在完全相同。

authorized: 「要，一起收」（2026-12-08，使用者對協調 mini-16）
協調解讀（可駁回）：使用者同意把引用端「建 schema 與設 search_path」這段收進 kit，引用端只留讀設定；kit 照舊不讀環境變數。

## 這一步要改

1. `open_postgres_checkpointer(conninfo, *, max_size=10, setup=True, schema=None)`：給了 `schema` 時，開連線池前用一條 autocommit 連線 `CREATE SCHEMA IF NOT EXISTS`（識別字要用 `psycopg.sql.Identifier`），連線池每條連線的 search_path 指向它，`setup()` 建的表落在該 schema
2. `schema` 只收小寫英文、數字、底線開頭非數字（`[a-z_][a-z0-9_]*`），不合就 `ValueError`，訊息寫出收什麼
3. conninfo 本身已帶 `options=-c search_path=` 又給 `schema` 時：`ValueError`，不默默二選一
4. README 的 infra 段補一行用法

實際路徑：引用端組裝根 → `open_postgres_checkpointer(conninfo, schema=...)` → 建 schema → 連線池（search_path）→ `AsyncPostgresSaver.setup()`
寫入端：schema 與表只由這個函式建
驗收分派：執行者自驗，不開 qa
手冊：不適用（共用程式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 有 Postgres 的測試：給 `schema="kit_test_xxx"` 開完後，checkpoint 的表在那個 schema、不在 public；不給時照舊在 public
2. 不合規的 schema 名稱與「conninfo 已有 search_path 又給 schema」各一條測試，都是 `ValueError`
3. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠
4. 不打 tag（協調打 v0.3.1）

## 最容易漏的地方

- 只在第一條連線設 search_path：連線池換新連線後表跑回 public，**不會有錯誤訊息**，要在連線池的每條連線設（conninfo 的 options 或 `configure` 回呼）
- `CREATE SCHEMA` 用字串拼接：名稱要經 `sql.Identifier`
- 測試用的 schema 沒清掉：每次跑用不重複的名字，結束時 `DROP SCHEMA ... CASCADE`

## 進度
