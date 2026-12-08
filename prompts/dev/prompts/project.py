"""項目設定、讀檔來源（工作目錄或某個 commit）與 `check` 的比對。

設定檔 `dev-prompts.toml` 放在項目根目錄，路徑都相對於它：

```toml
directories = ["agent/prompts"]   # 放 .prompt 的目錄，不含子目錄
lock = "prompts.lock.json"        # 選填，預設 prompts.lock.json
main_branch = "main"              # 選填，推到這個分支才檢查

[eval]                            # 一支提示詞對一條評估指令
"aide.system" = "uv run python -m tests.aide.run_eval"
```
"""
from __future__ import annotations

import shlex
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from dev.prompts.lock import LockEntry, parse_lock
from dev.prompts.promptfile import SUFFIX, fingerprint, normalize

CONFIG_NAME = "dev-prompts.toml"
_KEYS = frozenset({"directories", "lock", "main_branch", "eval"})


class SettingsError(ValueError):
    """設定檔寫錯。"""


@dataclass(frozen=True)
class Settings:
    root: Path
    directories: tuple[str, ...]
    lock: str = "prompts.lock.json"
    main_branch: str = "main"
    eval_commands: tuple[tuple[str, str], ...] = ()

    def eval_command(self, name: str) -> list[str] | None:
        for key, command in self.eval_commands:
            if key == name:
                return shlex.split(command)
        return None

    @property
    def lock_path(self) -> Path:
        return self.root / self.lock


def load_settings(path: Path) -> Settings:
    if not path.is_file():
        raise SettingsError(f"找不到設定檔 {path}")
    with path.open("rb") as f:
        data = tomllib.load(f)
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        raise SettingsError(f"{path.name} 有不認得的鍵 {unknown}；合法鍵：{sorted(_KEYS)}")
    dirs = data.get("directories")
    if not isinstance(dirs, list) or not dirs or not all(isinstance(d, str) and d.strip() for d in dirs):
        raise SettingsError(f"{path.name} 的 directories 要是非空的字串陣列")
    evals = data.get("eval", {})
    if not isinstance(evals, dict) or not all(isinstance(v, str) and v.strip() for v in evals.values()):
        raise SettingsError(f"{path.name} 的 [eval] 每一項要是非空字串（一條指令）")
    return Settings(
        root=path.parent.resolve(),
        directories=tuple(dirs),
        lock=str(data.get("lock", "prompts.lock.json")),
        main_branch=str(data.get("main_branch", "main")),
        eval_commands=tuple(sorted(evals.items())),
    )


class Source(Protocol):
    """讀項目檔案的地方：工作目錄，或某個 commit。路徑相對於設定檔所在目錄。"""

    def list_prompts(self, directory: str) -> dict[str, str]: ...

    def read(self, path: str) -> str | None: ...


class WorktreeSource:
    def __init__(self, root: Path) -> None:
        self.root = root

    def list_prompts(self, directory: str) -> dict[str, str]:
        base = self.root / directory
        if not base.is_dir():
            return {}
        return {p.name[: -len(SUFFIX)]: p.read_text(encoding="utf-8")
                for p in sorted(base.iterdir()) if p.is_file() and p.name.endswith(SUFFIX)}

    def read(self, path: str) -> str | None:
        target = self.root / path
        return target.read_text(encoding="utf-8") if target.is_file() else None


class GitRefSource:
    """某個 commit 的內容。pre-push 檢查的是要推上去的那個 commit，不是工作目錄：
    `accept` 寫了鎖檔卻沒提交時，工作目錄是綠的，推上去的卻是舊鎖檔。"""

    def __init__(self, root: Path, ref: str) -> None:
        self.ref = ref
        self.root = root
        top = self._git("rev-parse", "--show-toplevel").strip()
        prefix = root.resolve().relative_to(Path(top).resolve()).as_posix()
        self.prefix = "" if prefix == "." else prefix + "/"

    def _git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True,
                              text=True, check=True, encoding="utf-8").stdout

    def list_prompts(self, directory: str) -> dict[str, str]:
        base = f"{self.prefix}{directory.strip('/')}/"
        # --full-tree：路徑從 repo 根算、輸出完整路徑。不加的話 ls-tree 的路徑相對於 cwd
        # （設定檔所在的子目錄），前綴會加兩次，結果一律是空的
        listed = self._git("ls-tree", "--full-tree", "--name-only", self.ref, base).splitlines()
        out: dict[str, str] = {}
        for full in sorted(listed):
            filename = full.rsplit("/", 1)[-1]
            if filename.endswith(SUFFIX):
                out[filename[: -len(SUFFIX)]] = self._git("show", f"{self.ref}:{full}")
        return out

    def read(self, path: str) -> str | None:
        try:
            return self._git("show", f"{self.ref}:{self.prefix}{path}")
        except subprocess.CalledProcessError:
            return None


@dataclass(frozen=True)
class Mismatch:
    name: str
    file_sha: str | None   # None：檔案沒了，鎖檔還有
    lock_sha: str | None   # None：鎖檔沒有這支

    def describe(self) -> str:
        if self.file_sha is None:
            return f"{self.name}：檔案已刪，鎖檔還有（{self.lock_sha}）"
        if self.lock_sha is None:
            return f"{self.name}：鎖檔沒有這支（檔案 {self.file_sha}）"
        return f"{self.name}：檔案 {self.file_sha}，鎖檔 {self.lock_sha}"


def collect(settings: Settings, source: Source) -> dict[str, str]:
    """{名稱: 指紋}。兩個目錄有同名的提示詞直接 raise：load_prompt 會載到哪一支說不準。"""
    found: dict[str, str] = {}
    where: dict[str, str] = {}
    for directory in settings.directories:
        for name, text in source.list_prompts(directory).items():
            if name in found:
                raise SettingsError(f"提示詞 {name} 在 {where[name]} 與 {directory} 都有")
            found[name] = fingerprint(normalize(text))
            where[name] = directory
    return found


def read_lock(settings: Settings, source: Source) -> dict[str, LockEntry]:
    return parse_lock(source.read(settings.lock))


def compare(settings: Settings, source: Source) -> list[Mismatch]:
    files = collect(settings, source)
    lock = read_lock(settings, source)
    out = []
    for name in sorted(files.keys() | lock.keys()):
        file_sha = files.get(name)
        entry = lock.get(name)
        lock_sha = entry.sha if entry else None
        if file_sha != lock_sha:
            out.append(Mismatch(name, file_sha, lock_sha))
    return out
