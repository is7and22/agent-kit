"""自動配置：照約定的環境變數名把 LLM、MCP、checkpointer、JWT 驗證、log 五樣組好。

`dev.infra` 只有本模組讀環境變數；其他模組照舊由呼叫端給值。本模組不另寫一套建構，
組裝一律經既有的 `llm_spec`、`checkpointer`、`security`、`mcp_protocol`、`log`。

規則：

- 引用端傳了物件，那一樣就不讀環境變數
- 五樣各自可關：`disable={"mcp"}`，或環境變數 `MCP_ENABLED=0`；關掉的那樣不報缺值、回 `None`
- 缺值一次列全：所有開著的那幾樣缺的名字收齊才丟 `InfraConfigError`
- 組好後印一張生效設定表（loguru INFO），密鑰與連線字串的密碼遮掉

    async with autoconfigure(log_name="my_service") as infra:
        app.state.checkpointer = infra.checkpointer
        ...

只要讀設定、不組物件（例：啟動前先檢查）用 `resolve_settings()`。
環境變數名表見 `dev-infra` 的 README。
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import AsyncIterator, Collection, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from loguru import logger

from dev.infra.checkpointer import open_postgres_checkpointer
from dev.infra.llm_fake import FakeToolCallingModel
from dev.infra.llm_spec import LlmProvider, LlmSpec, build_llm
from dev.infra.log import configure_logging
from dev.infra.security import JwtVerifier

if TYPE_CHECKING:
    # 選用安裝 dev-infra[mcp]；只在要組 MCP 時才 import，沒裝 [mcp] 也能用其他四樣
    from dev.infra.mcp_protocol import McpProtocolClient

MCP_DEFAULT_TIMEOUT_S = 10.0

Part = Literal["llm", "mcp", "checkpointer", "jwt", "log"]
PARTS: tuple[Part, ...] = ("llm", "mcp", "checkpointer", "jwt", "log")

# 每一樣的開關變數
ENABLED_ENV: dict[Part, str] = {
    "llm": "LLM_ENABLED",
    "mcp": "MCP_ENABLED",
    "checkpointer": "CHECKPOINT_ENABLED",
    "jwt": "JWT_ENABLED",
    "log": "LOG_ENABLED",
}

_FALSE = {"0", "false", "no", "off"}
_TRUE = {"1", "true", "yes", "on"}

Source = Literal["環境變數", "引用端物件", "關閉"]


class InfraConfigError(RuntimeError):
    """環境變數缺值或值不合法。`missing` 與 `invalid` 列出全部，不是只列第一個。"""

    def __init__(self, missing: list[str], invalid: list[str]) -> None:
        self.missing = missing
        self.invalid = invalid
        lines = []
        if missing:
            lines.append(f"缺環境變數：{', '.join(missing)}")
        if invalid:
            lines.append(f"環境變數的值不合法：{'；'.join(invalid)}")
        lines.append("不用的那一樣可以關掉（<樣>_ENABLED=0 或 autoconfigure(disable=...)）")
        super().__init__("\n".join(lines))


@dataclass(frozen=True)
class PartSetting:
    """一樣的生效設定：來源與給生效設定表看的值（密鑰已遮）。"""

    source: Source
    shown: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class InfraSettings:
    """讀完環境變數、還沒組物件的設定。`values` 是組裝要的原值（含密鑰），不要印它。"""

    parts: dict[Part, PartSetting]
    values: dict[Part, dict[str, Any]]

    def table(self) -> str:
        """生效設定表。密鑰與連線字串的密碼已遮。"""
        rows = [f"{'樣':<13}{'來源':<8}值"]
        for part in PARTS:
            setting = self.parts[part]
            shown = " ".join(f"{k}={v}" for k, v in setting.shown.items())
            rows.append(f"{part:<13}{setting.source:<8}{shown}".rstrip())
        return "dev.infra 生效設定\n" + "\n".join(rows)


@dataclass(frozen=True)
class Infra:
    """組好的五樣；關掉的那樣是 `None`。"""

    llm: BaseChatModel | None
    mcp: McpProtocolClient | None
    checkpointer: BaseCheckpointSaver[Any] | None
    jwt: JwtVerifier | None
    log: logging.Logger | None
    settings: InfraSettings


# ── 遮罩 ─────────────────────────────────────────────────────────────

MASK = "***"
_KV_PASSWORD = re.compile(r"(password\s*=\s*)('(?:[^'\\]|\\.)*'|\S+)", re.IGNORECASE)


def mask_secret(value: str) -> str:
    """密鑰只顯示有沒有設，不顯示任何字元。"""
    return MASK if value else "(空)"


_SECRET_QUERY_KEY = re.compile(r"password|passwd|token|secret|key", re.IGNORECASE)


def mask_conninfo(conninfo: str) -> str:
    """遮連線字串與 URL 裡的密鑰：`user:pw@`、query 裡名字含 password/token/secret/key 的值，
    以及 `key=value` 形式的 `password=`。

    userinfo 用 `://` 之後最後一個 `@` 切，不靠 `urlsplit`：密碼裡沒編碼的 `#`、`/`、`?`
    會讓 `urlsplit` 切錯，整段密碼落進 path 或 fragment 原文印出。
    """
    if "://" not in conninfo:
        return _KV_PASSWORD.sub(lambda m: m.group(1) + MASK, conninfo)
    scheme, _, rest = conninfo.partition("://")
    if "@" in rest:
        userinfo, _, rest = rest.rpartition("@")
        user = userinfo.split(":", 1)[0]
        prefix = f"{scheme}://{user}:{MASK}@" if ":" in userinfo else f"{scheme}://{userinfo}@"
    else:
        prefix = f"{scheme}://"
    parts = urlsplit("x://" + rest)
    query = parts.query
    if query:
        pairs = [
            (k, MASK if _SECRET_QUERY_KEY.search(k) else v) for k, v in parse_qsl(query, keep_blank_values=True)
        ]
        query = urlencode(pairs, safe="*")
    return prefix + urlunsplit(("x", parts.netloc, parts.path, query, parts.fragment))[len("x://") :]


def _mcp_sdk_missing() -> bool:
    import importlib.util

    return importlib.util.find_spec("mcp") is None


# ── 讀環境變數 ───────────────────────────────────────────────────────


class _Reader:
    """從一份環境變數讀值，缺的與不合法的都記下來，最後一次丟。"""

    def __init__(self, env: Mapping[str, str]) -> None:
        self.env = env
        self.missing: list[str] = []
        self.invalid: list[str] = []

    def required(self, name: str) -> str:
        value = self.env.get(name, "")
        if not value:
            self.missing.append(name)
        return value

    def optional(self, name: str, default: str = "") -> str:
        return self.env.get(name) or default

    def flag(self, name: str, default: bool) -> bool:
        raw = self.env.get(name)
        if raw is None or raw == "":
            return default
        lowered = raw.strip().lower()
        if lowered in _TRUE:
            return True
        if lowered in _FALSE:
            return False
        self.invalid.append(f"{name}={raw!r} 要是 1/0、true/false")
        return default

    def number(self, name: str, default: float, kind: type[int] | type[float] = float) -> Any:
        raw = self.env.get(name)
        if raw is None or raw == "":
            return default
        try:
            value = kind(raw)
        except ValueError:
            self.invalid.append(f"{name}={raw!r} 要是數字")
            return default
        if value < 0:
            self.invalid.append(f"{name}={raw!r} 不可為負數")
            return default
        return value

    def names(self, name: str, default: tuple[str, ...]) -> tuple[str, ...]:
        raw = self.env.get(name)
        if not raw:
            return default
        return tuple(x.strip() for x in raw.split(",") if x.strip())


def _read_llm(r: _Reader) -> tuple[dict[str, Any], dict[str, str]]:
    if r.flag("LLM_FAKE", False):
        return {"fake": True}, {"fake": "1"}
    provider_raw = r.optional("LLM_PROVIDER", LlmProvider.OPENAI_COMPATIBLE.value)
    try:
        provider = LlmProvider(provider_raw)
    except ValueError:
        r.invalid.append(f"LLM_PROVIDER={provider_raw!r} 要是 {[p.value for p in LlmProvider]} 之一")
        provider = LlmProvider.OPENAI_COMPATIBLE
    model = r.required("LLM_MODEL")
    api_key = r.required("LLM_API_KEY")
    base_url = r.optional("LLM_BASE_URL") or None
    temperature = r.number("LLM_TEMPERATURE", 0.3)
    timeout = r.number("LLM_TIMEOUT", 60, int)
    retries_raw = r.optional("LLM_MAX_RETRIES")
    max_retries = r.number("LLM_MAX_RETRIES", 0, int) if retries_raw else None
    values = {
        "fake": False,
        "provider": provider,
        "model": model,
        "api_key": api_key,
        "api_base": base_url,
        "temperature": temperature,
        "timeout": timeout,
        "max_retries": max_retries,
    }
    shown = {
        "provider": provider.value,
        "model": model,
        "base_url": mask_conninfo(base_url) if base_url else "(provider 預設)",
        "api_key": mask_secret(api_key),
        "temperature": str(temperature),
        "timeout": str(timeout),
        "max_retries": "(provider 預設)" if max_retries is None else str(max_retries),
    }
    return values, shown


def _read_mcp(r: _Reader) -> tuple[dict[str, Any], dict[str, str]]:
    url = r.required("MCP_URL")
    timeout = r.number("MCP_TIMEOUT", MCP_DEFAULT_TIMEOUT_S)
    if timeout == 0:
        r.invalid.append("MCP_TIMEOUT 要大於 0")
        timeout = MCP_DEFAULT_TIMEOUT_S
    if _mcp_sdk_missing():
        r.invalid.append("MCP 開著但沒裝 mcp SDK：裝 dev-infra[mcp]，或關掉 MCP（MCP_ENABLED=0）")
    return {"url": url, "timeout": timeout}, {"url": mask_conninfo(url) if url else url, "timeout": str(timeout)}


def _read_checkpointer(r: _Reader) -> tuple[dict[str, Any], dict[str, str]]:
    url = r.required("CHECKPOINT_DB_URL")
    schema = r.optional("CHECKPOINT_SCHEMA") or None
    setup = r.flag("CHECKPOINT_SETUP", True)
    max_size = r.number("CHECKPOINT_POOL_MAX_SIZE", 10, int)
    values = {"conninfo": url, "schema": schema, "setup": setup, "max_size": max_size}
    shown = {
        "db_url": mask_conninfo(url),
        "schema": schema or "(連線預設)",
        "setup": "1" if setup else "0",
        "pool_max_size": str(max_size),
    }
    return values, shown


def _read_jwt(r: _Reader) -> tuple[dict[str, Any], dict[str, str]]:
    secret = r.required("JWT_SECRET")
    tenant = r.names("JWT_TENANT_CLAIMS", ("tenant_id",))
    user = r.names("JWT_USER_CLAIMS", ("sub",))
    values = {"secret": secret, "tenant_claims": tenant, "user_claims": user}
    shown = {"secret": mask_secret(secret), "tenant_claims": ",".join(tenant), "user_claims": ",".join(user)}
    return values, shown


def _read_log(r: _Reader, log_name: str | None) -> tuple[dict[str, Any], dict[str, str]]:
    name = log_name or r.required("LOG_NAME")
    level = r.optional("LOG_LEVEL", "INFO").upper()
    if not isinstance(logging.getLevelName(level), int):
        r.invalid.append(f"LOG_LEVEL={level!r} 要是 DEBUG、INFO、WARNING、ERROR、CRITICAL 之一")
        level = "INFO"
    bridge = r.flag("LOG_BRIDGE_LOGURU", True)
    values = {"name": name, "level": level, "bridge": bridge}
    shown = {"name": name, "level": level, "bridge_loguru": "1" if bridge else "0"}
    return values, shown


def resolve_settings(
    env: Mapping[str, str] | None = None,
    *,
    given: Collection[Part] = (),
    disable: Collection[str] = (),
    log_name: str | None = None,
) -> InfraSettings:
    """讀環境變數，回傳每一樣的來源與值；缺值或值不合法時一次列全丟 `InfraConfigError`。

    - `env`：不給就讀 `os.environ`
    - `given`：引用端已給物件的那幾樣，不讀它們的環境變數
    - `disable`：關掉的那幾樣，不讀、不報缺值
    - `log_name`：log 的 logger 名由引用端給時，不讀 `LOG_NAME`
    """
    unknown = set(disable) - set(PARTS)
    if unknown:
        raise ValueError(f"disable 只收 {PARTS}，收到 {sorted(unknown)}")
    r = _Reader(os.environ if env is None else env)
    parts: dict[Part, PartSetting] = {}
    values: dict[Part, dict[str, Any]] = {}
    for part in PARTS:
        if part in given:
            parts[part] = PartSetting("引用端物件")
            continue
        if part in disable or not r.flag(ENABLED_ENV[part], True):
            parts[part] = PartSetting("關閉")
            continue
        if part == "llm":
            v, shown = _read_llm(r)
        elif part == "mcp":
            v, shown = _read_mcp(r)
        elif part == "checkpointer":
            v, shown = _read_checkpointer(r)
        elif part == "jwt":
            v, shown = _read_jwt(r)
        else:
            v, shown = _read_log(r, log_name)
        values[part] = v
        parts[part] = PartSetting("環境變數", shown)
    if r.missing or r.invalid:
        raise InfraConfigError(r.missing, r.invalid)
    return InfraSettings(parts=parts, values=values)


# ── 組裝 ─────────────────────────────────────────────────────────────


def _build_llm(v: Mapping[str, Any]) -> BaseChatModel:
    if v["fake"]:
        return FakeToolCallingModel()
    return build_llm(
        LlmSpec(
            provider=v["provider"],
            model=v["model"],
            api_key=v["api_key"],
            api_base=v["api_base"],
            temperature=v["temperature"],
            timeout=v["timeout"],
            max_retries=v["max_retries"],
        )
    )


@asynccontextmanager
async def autoconfigure(
    *,
    llm: BaseChatModel | None = None,
    mcp: McpProtocolClient | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    jwt: JwtVerifier | None = None,
    log: logging.Logger | None = None,
    log_name: str | None = None,
    disable: Collection[str] = (),
    env: Mapping[str, str] | None = None,
) -> AsyncIterator[Infra]:
    """組好五樣交回引用端；離開時關掉自己開的資源（checkpointer 的連線池）。

    傳了物件的那樣原樣交回、不讀環境變數；`disable` 裡的那樣回 `None`。
    `log` 先組，生效設定表才會跟服務 log 走同一條路。
    """
    objects: dict[Part, Any] = {"llm": llm, "mcp": mcp, "checkpointer": checkpointer, "jwt": jwt, "log": log}
    given = [p for p, obj in objects.items() if obj is not None]
    settings = resolve_settings(env, given=given, disable=disable, log_name=log_name)
    vals = settings.values

    if "log" in vals:
        objects["log"] = configure_logging(vals["log"]["name"], level=vals["log"]["level"], bridge=vals["log"]["bridge"])
    if "llm" in vals:
        objects["llm"] = _build_llm(vals["llm"])
    if "mcp" in vals:
        from dev.infra.mcp_protocol import McpProtocolClient

        objects["mcp"] = McpProtocolClient(url=vals["mcp"]["url"], timeout=vals["mcp"]["timeout"])
    if "jwt" in vals:
        objects["jwt"] = JwtVerifier(
            secret=vals["jwt"]["secret"],
            tenant_claims=vals["jwt"]["tenant_claims"],
            user_claims=vals["jwt"]["user_claims"],
        )

    async with AsyncExitStack() as stack:
        if "checkpointer" in vals:
            cp = vals["checkpointer"]
            objects["checkpointer"] = await stack.enter_async_context(
                open_postgres_checkpointer(cp["conninfo"], max_size=cp["max_size"], setup=cp["setup"], schema=cp["schema"])
            )
        logger.info("{}", settings.table())
        yield Infra(
            llm=objects["llm"],
            mcp=objects["mcp"],
            checkpointer=objects["checkpointer"],
            jwt=objects["jwt"],
            log=objects["log"],
            settings=settings,
        )
