"""`--check` 與 `--require-declared` 的判定。只回傳錯誤訊息，結束碼由命令列決定。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dev.contracts.checkpoint import CHECKPOINT_LABELS
from dev.graphdoc.facts import collect
from dev.graphdoc.invariants import regressions
from dev.graphdoc.project import GraphDocProject
from dev.graphdoc.render import render
from dev.graphdoc.text import dump_json


def generate(project: GraphDocProject) -> tuple[str, str, dict[str, Any]]:
    """(markdown, facts JSON 文字, facts)。"""
    facts = collect(project)
    return render(facts, project), dump_json(facts), facts


def check_files(md_path: Path, json_path: Path, md: str, json_text: str,
                facts: dict[str, Any]) -> list[str]:
    """逐位元比對版控中的兩份，另查不變量回歸。回歸讀上一份 facts JSON 的狀態欄。"""
    errors: list[str] = []
    for path, expected in ((md_path, md), (json_path, json_text)):
        if not path.is_file():
            errors.append(f"{path}：不存在，先不帶 --check 跑一次產生")
        elif path.read_bytes() != expected.encode("utf-8"):
            errors.append(f"{path}：與程式產出不同，宣告或圖改了而文件沒重產")
    if json_path.is_file():
        previous = json.loads(json_path.read_text(encoding="utf-8"))
        for inv_id in regressions(previous.get("invariants", []), facts["invariants"]):
            errors.append(f"不變量回歸：{inv_id} 上次 PASS，這次 VIOLATED")
    return errors


def undeclared_errors(facts: dict[str, Any]) -> list[str]:
    """任何節點、tool、檢查點、節點標籤是「未宣告」就回錯誤。「無法判定」不算。"""
    und = facts["undeclared"]
    errors = [f"節點未宣告（缺 @node_io 或 mark_node）：{n}" for n in und["nodes"]]
    errors += [f"tool 未宣告（缺 @domain_tool(effect=)）：{t}" for t in und["tools"]]
    errors += [
        f"檢查點未宣告（從程式推不出，節點上沒有 @implements，設定檔也沒列為非節點、不適用或部分）："
        f"{CHECKPOINT_LABELS[c][0]} {CHECKPOINT_LABELS[c][1]}"
        for c in und["checkpoints"]
    ]
    flow = facts["flowchart"]
    if flow["required"]:   # 只在設定了 node_labels 時算：沒設定的既有項目升級後不會因此變紅
        errors += [f"節點標籤未宣告（{flow['labels_file']} 沒有這一節）：{n}" for n in flow["undeclared"]]
        errors += [f"路由判斷未宣告（{flow['labels_file']} 沒有 [routes.{r}]）：{r}"
                   for r in flow["undeclared_routes"]]
        errors += [f"工具的領域名稱未宣告（{flow['labels_file']} 沒有 [tools.{t}]）：{t}"
                   for t in flow.get("undeclared_tool_labels", [])]
    return errors


def group_errors(facts: dict[str, Any]) -> list[str]:
    """標籤檔有節點寫了 group，每個圖節點都要寫：漏一個，畫面就少一個框而沒有錯誤訊息。
    一個都沒寫的檔沒有 `ungrouped`，不檢查。"""
    flow = facts["flowchart"]
    return [f"節點沒有寫區（{flow['labels_file']} 有節點寫了 group，每個圖節點都要寫）：{n}"
            for n in flow.get("ungrouped", [])]
