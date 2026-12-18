"""原始碼不得出現業務名詞。

本 repo 公開，又是多個項目共用的機制層：業務名詞出現在這裡，代表某個項目的
領域知識滲進了共用層，或是內部資料被帶進公開的地方。識別字、字串、docstring、
註解、測試資料、README 一律要掃，只清識別字不夠。

比對單位是「詞」：識別字依 snake_case 與 camelCase 拆開後逐詞比對，所以
`order_id`、`customerName` 會中，`border`、`OrderedDict` 不會。沒有歧義的詞幹
（consent、crisis、intake 等）改比對整個識別字的子字串，連 `reconsented` 這類複合詞
與詞形變化一起擋。

不掃的路徑：`docs/`（派工單要寫出被禁的詞才能交代規則）、根目錄 `CLAUDE.md` 與
`.pre-commit-config.yaml`（兩者在描述這條規則本身）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# 整詞相符就算中（比對前一律轉小寫）
FORBIDDEN_WORDS = frozenset(
    {
        "order",
        "orders",
        "customer",
        "customers",
        "intake",
        "crisis",
        "consent",
        "fresh",
        "assessment",
        "assessments",
        "shop",
        "shops",
        "procurement",
        "scale",
        "scales",
        "agency",
        "agencies",
    }
)
# 開頭相符就算中：clinic、clinical、clinician 都要擋
FORBIDDEN_PREFIXES = ("clin",)
# 整個識別字（轉小寫、不拆詞）含這些子字串就算中：詞形變化與複合詞
FORBIDDEN_SUBSTRINGS = ("consent", "crisis", "crises", "intake", "procurement", "agenc")
# 含底線的整段識別字（轉小寫）含這些子字串就算中。拆詞後只剩通用詞（get、ctx、main、api）
# 擋不了，所以照原樣比對。create_order、clin_observation 已由 order 與 clin 擋住，不重列
FORBIDDEN_IDENTIFIERS = ("_get_ctx", "main_api")
# 中文沒有詞界，直接比對子字串
FORBIDDEN_ZH = (
    "訂單",
    "客戶",
    "初訪",
    "危機",
    "知情同意",
    "量表",
    "生鮮",
    "採購",
    "機構",
    "預約",
    "個案",
    "諮詢",
    "小程序",
)

# 含禁用字、但本身不是業務名詞的詞，比對前先拿掉（「客戶端」是 client side）
ALLOWED_ZH = ("客戶端",)

SCANNED_DIRS = ("chat", "contracts", "docflow", "eval", "graphdoc", "infra", "tests", ".github")
SCANNED_SUFFIXES = {
    ".py", ".md", ".toml", ".yml", ".yaml", ".json", ".cfg", ".ini", ".txt",
    ".sh", ".sql", ".html", ".js", ".j2", "",
}
SCANNED_ROOT_FILES = ("README.md", "pyproject.toml", ".importlinter")
SELF = Path(__file__).resolve()

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_IDENT = re.compile(r"[A-Za-z0-9_]+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")


def _words(line: str) -> list[str]:
    out: list[str] = []
    for token in _WORD.findall(line):
        out.extend(part.lower() for part in _CAMEL.findall(token))
    return out


def find_terms(text: str) -> list[tuple[int, str]]:
    """回傳 `(行號, 命中的詞)`，行號從 1 起算。"""
    hits: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for word in _words(line):
            if word in FORBIDDEN_WORDS or word.startswith(FORBIDDEN_PREFIXES):
                hits.append((lineno, word))
        for token in _WORD.findall(line):
            lowered = token.lower()
            hits.extend((lineno, s) for s in FORBIDDEN_SUBSTRINGS if s in lowered)
        for ident in _IDENT.findall(line):
            lowered = ident.lower()
            hits.extend((lineno, s) for s in FORBIDDEN_IDENTIFIERS if s in lowered)
        zh_line = line
        for allowed in ALLOWED_ZH:
            zh_line = zh_line.replace(allowed, "")
        hits.extend((lineno, zh) for zh in FORBIDDEN_ZH if zh in zh_line)
    return hits


def _scanned_files() -> list[Path]:
    files: list[Path] = [ROOT / name for name in SCANNED_ROOT_FILES if (ROOT / name).is_file()]
    for top in SCANNED_DIRS:
        base = ROOT / top
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.is_file() and path.suffix in SCANNED_SUFFIXES and path.resolve() != SELF:
                if not any(part.startswith(".venv") or part in {"__pycache__", ".mypy_cache"} for part in path.parts):
                    files.append(path)
    return sorted(files)


def test_source_has_no_business_terms() -> None:
    files = _scanned_files()
    assert files, "沒有掃到任何檔案，SCANNED_DIRS 與 repo 結構對不上"
    report = [
        f"{path.relative_to(ROOT)}:{lineno}: {word}"
        for path in files
        for lineno, word in find_terms(path.read_text(encoding="utf-8"))
    ]
    assert not report, "出現業務名詞：\n" + "\n".join(report)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("order_id = 1", ["order"]),
        ("customerName = ''", ["customer"]),
        ("clinicalNote", ["clinical"]),
        ("呼叫端建立訂單", ["訂單"]),
        ("客戶端與客戶", ["客戶"]),
        ("border = OrderedDict()", []),
        ("refreshed escalate declined", []),
        ("_runner_auto_reconsented", ["consent"]),
        ("crises intakes", ["crises", "intake"]),
        ("def create_order():", ["order"]),
        ("clin_observation = 1", ["clin"]),
        ("ctx = self._get_ctx()", ["_get_ctx"]),
        ("from app.main_api import x", ["main_api"]),
        ("get_context main api", []),
    ],
)
def test_matcher(line: str, expected: list[str]) -> None:
    assert [word for _, word in find_terms(line)] == expected
