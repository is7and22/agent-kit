"""`dev.graphdoc`：由宣告產生 agent 說明文件，`--check` 比對文件與程式有沒有分岔。

檢查點有沒有做先從程式結構推，推不出才看宣告，兩者分開標；做對沒有由 `evidence` 讀測試與評估的
結果檔，另外產一份。沒宣告的地方寫「未宣告」。項目特有的
段落與不變量檢查由項目經 `GraphDocProject` 註冊進來，kit 本身不認得任何項目。

## 分層（`.importlinter` 的 graphdoc-layers 守，上層可 import 下層，反之不行）

| 層 | 模組 |
|---|---|
| 入口 | `__main__` |
| 命令列 | `cli`、`evidence_cli`、`pytest_plugin` |
| 印證 | `evidence_render`，它底下是 `evidence` |
| 判定 | `check` |
| 產出 | `render` |
| 圖與概觀 | `diagrams`、`flowchart`、`overview` |
| 收集 | `facts` |
| 各段事實 | `nodes`、`tools`、`invariants`、`kinds`、`stages`、`context`、`structure`、`inputs` |
| 讀取 | `graphread`、`project`、`flowread`、`labels`、`usage` |
| 底層 | `text` |
"""
from __future__ import annotations

from dev.graphdoc.project import ExtraSection, GraphDocProject, RuleNode, StructureRule

__all__ = ("ExtraSection", "GraphDocProject", "RuleNode", "StructureRule")
