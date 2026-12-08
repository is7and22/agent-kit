"""提示詞檔：一支一個 `<名稱>.prompt`，載入成 `Prompt`。

檔案形狀沿用 Dotprompt：開頭一段 YAML（`---` 包住），欄位 `name`、`model`、`config`、
`input` 全部選填；其後是本文。本文只做 `{{變數}}` 代入，不支援 Handlebars 的其他語法，
不認得的 `{{...}}`（例 `{{#if x}}`）原樣留著。

## 指紋算在哪

`fingerprint()` 算在**代入前的整份原檔**上（YAML 段加本文，去掉 BOM、換行統一成 `\\n`）。

- 不算在代入後的文字：每個使用者、每天的日期都會產生不同指紋，trace 按版本篩就失效，
  而且不會有任何錯誤訊息
- YAML 段也算進去：改 `model` 或 `config` 一樣會改變行為，鎖檔要看得到

鎖檔、graphdoc 文件、trace 用的都是這一個值。
"""
from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

import yaml
from langchain_core.messages import SystemMessage

SUFFIX = ".prompt"

#: trace 屬性名（LangChain metadata 的鍵）。callbacks 接的匯出器把 metadata 放上 LLM span
META_NAME = "prompt.name"
META_SHA = "prompt.sha"

_FENCE = "---"
_VARIABLE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")


def fingerprint(text: str) -> str:
    """sha256 的前 16 碼。文件與鎖檔只放指紋，不放原文。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class PromptFileError(ValueError):
    """提示詞檔的形狀不對：YAML 段沒收尾、不是對照表、`name` 跟檔名不同。"""


class MissingVariablesError(KeyError):
    """代入時缺變數。不留空：留空的提示詞照樣送得出去，模型會靜靜地答錯。"""

    def __init__(self, prompt: str, missing: list[str]) -> None:
        self.prompt = prompt
        self.missing = missing
        super().__init__(f"提示詞 {prompt} 缺變數：{', '.join(missing)}")

    def __str__(self) -> str:  # KeyError 預設會把訊息加引號
        return str(self.args[0])


def normalize(text: str) -> str:
    """算指紋前的正規化：去掉 UTF-8 BOM、換行統一成 `\\n`。載入、鎖檔、graphdoc 共用這一支。"""
    return text.removeprefix("\ufeff").replace("\r\n", "\n")


def _split(name: str, text: str) -> tuple[dict[str, Any], str]:
    """原檔 → (YAML 段, 本文)。沒有 YAML 段時整份都是本文。"""
    lines = text.split("\n")
    if not lines or lines[0].strip() != _FENCE:
        return {}, text.strip("\n")
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == _FENCE:
            meta = yaml.safe_load("\n".join(lines[1:i])) or {}
            if not isinstance(meta, dict):
                raise PromptFileError(f"提示詞 {name} 的 YAML 段要是對照表，收到 {type(meta).__name__}")
            return meta, "\n".join(lines[i + 1:]).strip("\n")
    raise PromptFileError(f"提示詞 {name} 的 YAML 段開了 --- 沒有收尾")


@dataclass(frozen=True)
class RenderedPrompt:
    """代入後的提示詞。`sha` 是原檔的指紋，不是代入後文字的指紋（理由見模組 docstring）。"""

    name: str
    sha: str
    text: str

    @property
    def metadata(self) -> dict[str, str]:
        return {META_NAME: self.name, META_SHA: self.sha}

    def message(self) -> SystemMessage:
        return SystemMessage(content=self.text)

    def traced(self, runnable: Any) -> Any:
        """`runnable.with_config(metadata=…)`：這次模型呼叫的 trace 帶上提示詞名稱與指紋。

        LangChain 只從 config 把 metadata 帶進模型呼叫，訊息本身帶不過去；直接呼叫
        模型的地方不經這裡，trace 就沒有指紋。metadata 跟 LangGraph 節點的 metadata
        合併，不會蓋掉。
        """
        with_config = getattr(runnable, "with_config", None)  # 動態取值：任何 LangChain Runnable
        if with_config is None:
            raise TypeError(f"{type(runnable).__name__} 沒有 with_config，不是 LangChain Runnable")
        return with_config(metadata=self.metadata)


@dataclass(frozen=True)
class Prompt:
    """一支提示詞檔。`template` 是本文（未代入），`sha` 是整份原檔的指紋。"""

    name: str
    template: str
    sha: str
    source: str = ""
    model: str | None = None
    config: Mapping[str, Any] = field(default_factory=dict)
    input: Mapping[str, Any] = field(default_factory=dict)

    @property
    def variables(self) -> frozenset[str]:
        return frozenset(_VARIABLE.findall(self.template))

    @property
    def metadata(self) -> dict[str, str]:
        return {META_NAME: self.name, META_SHA: self.sha}

    def render(self, **values: object) -> RenderedPrompt:
        """代入 `{{變數}}`。缺任何一個就 raise `MissingVariablesError`；多給的不理。"""
        missing = sorted(self.variables - values.keys())
        if missing:
            raise MissingVariablesError(self.name, missing)
        text = _VARIABLE.sub(lambda m: str(values[m.group(1)]), self.template)
        return RenderedPrompt(name=self.name, sha=self.sha, text=text)

    def message(self, **values: object) -> SystemMessage:
        return self.render(**values).message()

    def traced(self, runnable: Any) -> Any:
        """見 `RenderedPrompt.traced`。"""
        return RenderedPrompt(self.name, self.sha, self.template).traced(runnable)


def parse_prompt(name: str, text: str, *, source: str = "") -> Prompt:
    """原檔文字 → `Prompt`。`name` 是檔名去掉 `.prompt`；YAML 段寫了 `name` 就要相同。"""
    if not _NAME.match(name):
        raise PromptFileError(f"提示詞名稱只能用英數、底線、點、連字號：{name!r}")
    raw = normalize(text)
    meta, body = _split(name, raw)
    declared = meta.get("name")
    if declared is not None and declared != name:
        raise PromptFileError(f"提示詞 {name} 的 YAML 段寫 name: {declared}，跟檔名不同")
    model = meta.get("model")
    return Prompt(
        name=name,
        template=body,
        sha=fingerprint(raw),
        source=source,
        model=str(model) if model is not None else None,
        config=dict(meta.get("config") or {}),
        input=dict(meta.get("input") or {}),
    )


Directory = str | os.PathLike[str] | Traversable


def _as_dir(directory: Directory) -> Traversable:
    if isinstance(directory, (str, os.PathLike)):
        return Path(directory)
    return directory


def load_prompt(name: str, directory: Directory) -> Prompt:
    """`directory` 底下的 `<name>.prompt`。

    `directory` 可以是路徑，也可以是 `importlib.resources.files(...)` 拿到的套件資源：
    隨套件發行的提示詞用後者，從 wheel 安裝後也找得到。
    """
    path = _as_dir(directory).joinpath(name + SUFFIX)
    if not path.is_file():
        raise FileNotFoundError(f"找不到提示詞 {name}：{path}")
    return parse_prompt(name, path.read_text(encoding="utf-8"), source=str(path))


def prompt_names(directory: Directory) -> list[str]:
    """`directory` 底下（不含子目錄）所有提示詞的名稱，排序。"""
    root = _as_dir(directory)
    return sorted(p.name[: -len(SUFFIX)] for p in root.iterdir()
                  if p.is_file() and p.name.endswith(SUFFIX))


class PromptLibrary:
    """綁定一個目錄的載入器：`PROMPTS = PromptLibrary(Path(__file__).parent / "prompts")`。"""

    def __init__(self, directory: Directory) -> None:
        self.directory = _as_dir(directory)

    def load(self, name: str) -> Prompt:
        return load_prompt(name, self.directory)

    def names(self) -> list[str]:
        return prompt_names(self.directory)
