"""自動配置：照約定的環境變數名把 LLM、MCP、checkpointer、JWT 驗證、log 五樣組好。

另有選用的第六樣：派背景工作的 submitter（`dev.contracts.submit.TaskSubmitter`）。它預設
不開，設了 `SUBMIT_BACKEND` 或引用端傳了物件才有，沒設也不報缺值。

`dev.infra` 只有本模組讀環境變數；其他模組照舊由呼叫端給值。本模組不另寫一套建構，
組裝一律經既有的 `llm_spec`、`checkpointer`、`security`、`mcp_protocol`、`log`。

規則：

- 引用端傳了物件，那一樣就不讀環境變數
- 五樣各自可關：`disable={"mcp"}`，或環境變數 `MCP_ENABLED=0`；關掉的那樣不報缺值、回 `None`
- 缺值一次列全：所有開著的那幾樣缺的名字收齊才丟 `InfraConfigError`
- 組好後印一張生效設定表（loguru INFO），密鑰與連線字串的密碼遮掉
- MCP 可以是多個具名伺服器（`MCP_SERVERS`），有 `MCP_GATEWAY_URL` 時經閘道；舊的單一
  `MCP_URL` 照樣可用，組成名為 `default` 的伺服器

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
from collections.abc import AsyncIterator, Callable, Collection, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from loguru import logger

from dev.contracts.submit import TaskSubmitter
from dev.infra.checkpointer import DEFAULT_WARN_BYTES, open_postgres_checkpointer
from dev.infra.llm_fake import FakeToolCallingModel
from dev.infra.llm_guard import ModelGuard
from dev.infra.llm_spec import LlmProvider, LlmSpec, build_llm
from dev.infra.log import configure_logging
from dev.infra.security import JwtVerifier

if TYPE_CHECKING:
    # 選用安裝 dev-infra[mcp]；只在要組 MCP 時才 import，沒裝 [mcp] 也能用其他四樣
    from dev.infra.mcp_factory import McpServers
    from dev.infra.mcp_protocol import IdentitySource, McpProtocolClient

MCP_DEFAULT_TIMEOUT_S = 10.0
#: 舊的單一 `MCP_URL` 組成的伺服器名
MCP_DEFAULT_SERVER = "default"
_MCP_SERVER_NAME = re.compile(r"[a-z][a-z0-9_]*")
#: 不能當伺服器名：`default` 留給 `MCP_URL`；`gateway` 的 `MCP_GATEWAY_URL` 會撞到閘道位址
#: `gateway_api_key` 會撞到生效設定表的閘道金鑰欄
_MCP_RESERVED_NAMES = frozenset({MCP_DEFAULT_SERVER, "gateway", "gateway_api_key"})

Part = Literal["llm", "mcp", "checkpointer", "jwt", "log", "submit"]
PARTS: tuple[Part, ...] = ("llm", "mcp", "checkpointer", "jwt", "log")
#: 選用的幾樣：預設不開、不在 `PARTS` 裡；有設定才出現在生效設定表
OPTIONAL_PARTS: tuple[Part, ...] = ("submit",)
SUBMIT_BACKENDS = ("inprocess", "celery")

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
        for part in (*PARTS, *OPTIONAL_PARTS):
            if part not in self.parts:
                continue
            setting = self.parts[part]
            shown = " ".join(f"{k}={v}" for k, v in setting.shown.items())
            rows.append(f"{part:<13}{setting.source:<8}{shown}".rstrip())
        return "dev.infra 生效設定\n" + "\n".join(rows)


@dataclass(frozen=True)
class Infra:
    """組好的五樣；關掉的那樣是 `None`。

    `mcp` 是名為 `default` 的伺服器（舊的 `MCP_URL`），沒有就是 `None`；
    全部具名伺服器在 `mcp_servers`。
    """

    llm: BaseChatModel | None
    mcp: McpProtocolClient | None
    checkpointer: BaseCheckpointSaver[Any] | None
    jwt: JwtVerifier | None
    log: logging.Logger | None
    settings: InfraSettings
    mcp_servers: McpServers | None = None
    submitter: TaskSubmitter | None = None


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
    retry_overloaded = r.flag("LLM_RETRY_OVERLOADED", False)
    values = {
        "fake": False,
        "provider": provider,
        "model": model,
        "api_key": api_key,
        "api_base": base_url,
        "temperature": temperature,
        "timeout": timeout,
        "max_retries": max_retries,
        "retry_overloaded": retry_overloaded,
    }
    shown = {
        "provider": provider.value,
        "model": model,
        "base_url": mask_conninfo(base_url) if base_url else "(provider 預設)",
        "api_key": mask_secret(api_key),
        "temperature": str(temperature),
        "timeout": str(timeout),
        "max_retries": "(provider 預設)" if max_retries is None else str(max_retries),
        "retry_overloaded": "1" if retry_overloaded else "0",
    }
    return values, shown


def _mcp_timeout(r: _Reader, name: str, default: float) -> float:
    timeout = r.number(name, default)
    if timeout == 0:
        r.invalid.append(f"{name} 要大於 0")
        return default
    return float(timeout)


def _read_mcp(r: _Reader) -> tuple[dict[str, Any], dict[str, str]]:
    """讀 MCP 的伺服器與閘道。

    `values` 形狀：`{"servers": {名稱: {"url", "timeout", "token", "route"}}, "gateway": {...} | None}`；
    `route` 是 `None` 的伺服器直連。舊的 `MCP_URL` 組成 `default`，一律直連；設了 `MCP_URL`
    時 `values` 另保留舊的 `url`、`timeout` 兩個鍵（`resolve_settings()` 的引用端照舊讀得到）。
    """
    legacy_url = r.optional("MCP_URL")
    names = r.names("MCP_SERVERS", ())
    default_timeout = _mcp_timeout(r, "MCP_TIMEOUT", MCP_DEFAULT_TIMEOUT_S)
    if not legacy_url and not names:
        r.missing.append("MCP_URL")  # 兩個都沒設；舊設定的名字照舊報

    gateway_url = r.optional("MCP_GATEWAY_URL")
    gateway = {"url": gateway_url, "api_key": r.required("MCP_GATEWAY_API_KEY")} if gateway_url else None

    servers: dict[str, dict[str, Any]] = {}
    shown: dict[str, str] = {}
    if legacy_url:
        servers[MCP_DEFAULT_SERVER] = {"url": legacy_url, "timeout": default_timeout, "token": "", "route": None}
    for name in names:
        if not _MCP_SERVER_NAME.fullmatch(name):
            r.invalid.append(f"MCP_SERVERS 的 {name!r} 要是小寫英數與底線、英文字母開頭")
            continue
        if name in _MCP_RESERVED_NAMES:
            r.invalid.append(f"MCP_SERVERS 的 {name!r} 是保留名稱（{sorted(_MCP_RESERVED_NAMES)}）")
            continue
        if name in servers:
            r.invalid.append(f"MCP_SERVERS 的 {name!r} 重複")
            continue
        prefix = f"MCP_{name.upper()}_"
        via_gateway = gateway is not None and r.flag(prefix + "GATEWAY", True)
        # 經閘道時位址可不設（閘道依路由轉送）；直連時必填
        url = r.optional(prefix + "URL") if via_gateway else r.required(prefix + "URL")
        servers[name] = {
            "url": url,
            "timeout": _mcp_timeout(r, prefix + "TIMEOUT", default_timeout),
            "token": r.optional(prefix + "TOKEN"),
            "route": (r.optional(prefix + "ROUTE") or name) if via_gateway else None,
        }

    if gateway is not None:
        shown["gateway"] = mask_conninfo(gateway_url)
        shown["gateway_api_key"] = mask_secret(gateway["api_key"])
    for name, v in servers.items():
        where = f"閘道:{v['route']}" if v["route"] else f"直連:{mask_conninfo(v['url']) if v['url'] else v['url']}"
        token = f",token={mask_secret(v['token'])}" if v["token"] and not v["route"] else ""
        shown[name] = f"{where},{v['timeout']:g}s{token}"

    if _mcp_sdk_missing():
        r.invalid.append("MCP 開著但沒裝 mcp SDK：裝 dev-infra[mcp]，或關掉 MCP（MCP_ENABLED=0）")
    values: dict[str, Any] = {"servers": servers, "gateway": gateway}
    if legacy_url:
        values.update(url=legacy_url, timeout=default_timeout)
    return values, shown


def _celery_missing() -> bool:
    import importlib.util

    return importlib.util.find_spec("celery") is None


def _read_submit(r: _Reader, backend: str) -> tuple[dict[str, Any], dict[str, str]]:
    """`SUBMIT_BACKEND=inprocess|celery`；celery 要 `CELERY_BROKER_URL`，`SUBMIT_QUEUES` 是 `類別=佇列,...`。"""
    if backend not in SUBMIT_BACKENDS:
        r.invalid.append(f"SUBMIT_BACKEND={backend!r} 要是 {list(SUBMIT_BACKENDS)} 之一")
        return {"backend": backend}, {}
    if backend == "inprocess":
        return {"backend": backend}, {"backend": backend}
    broker = r.required("CELERY_BROKER_URL")
    result_backend = r.optional("CELERY_RESULT_BACKEND") or None
    queues: dict[str, str] = {}
    for pair in r.names("SUBMIT_QUEUES", ()):
        kind, sep, queue = pair.partition("=")
        if not sep or not kind.strip() or not queue.strip():
            r.invalid.append(f"SUBMIT_QUEUES 的 {pair!r} 要寫成 類別=佇列")
            continue
        queues[kind.strip()] = queue.strip()
    if _celery_missing():
        r.invalid.append("SUBMIT_BACKEND=celery 但沒裝 celery：裝 dev-infra[celery]")
    values = {"backend": backend, "broker": broker, "result_backend": result_backend, "queues": queues}
    shown = {
        "backend": backend,
        "broker": mask_conninfo(broker) if broker else "(空)",
        "result_backend": mask_conninfo(result_backend) if result_backend else "(無)",
        "queues": ",".join(f"{k}={v}" for k, v in queues.items()) or "(Celery 路由)",
    }
    return values, shown


def _read_checkpointer(r: _Reader) -> tuple[dict[str, Any], dict[str, str]]:
    url = r.required("CHECKPOINT_DB_URL")
    schema = r.optional("CHECKPOINT_SCHEMA") or None
    setup = r.flag("CHECKPOINT_SETUP", True)
    max_size = r.number("CHECKPOINT_POOL_MAX_SIZE", 10, int)
    warn_bytes = r.number("CHECKPOINT_WARN_BYTES", DEFAULT_WARN_BYTES, int)
    values = {"conninfo": url, "schema": schema, "setup": setup, "max_size": max_size, "warn_bytes": warn_bytes}
    shown = {
        "db_url": mask_conninfo(url),
        "schema": schema or "(連線預設)",
        "setup": "1" if setup else "0",
        "pool_max_size": str(max_size),
        "warn_bytes": str(warn_bytes) if warn_bytes else "0（關閉）",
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
    unknown = set(disable) - set(PARTS) - set(OPTIONAL_PARTS)
    if unknown:
        raise ValueError(f"disable 只收 {PARTS + OPTIONAL_PARTS}，收到 {sorted(unknown)}")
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
    if "submit" in given:
        parts["submit"] = PartSetting("引用端物件")
    elif "submit" not in disable and (backend := r.optional("SUBMIT_BACKEND").strip().lower()):
        v, shown = _read_submit(r, backend)
        values["submit"] = v
        parts["submit"] = PartSetting("環境變數", shown)
    if r.missing or r.invalid:
        raise InfraConfigError(r.missing, r.invalid)
    return InfraSettings(parts=parts, values=values)


# ── 組裝 ─────────────────────────────────────────────────────────────


def _build_mcp_servers(v: Mapping[str, Any], identity: IdentitySource | None) -> McpServers:
    from dev.infra.mcp_factory import McpGateway, McpServers, McpServerSpec, via_mcp_gateway

    gw = v["gateway"]
    gateway = McpGateway(url=gw["url"], api_key=gw["api_key"]) if gw else None
    specs: dict[str, McpServerSpec] = {}
    for name, s in v["servers"].items():
        headers = {"Authorization": f"Bearer {s['token']}"} if s["token"] else {}
        if s["route"]:
            assert gateway is not None  # _read_mcp 只在有閘道時給 route
            # 經閘道時直連位址可能沒設；先放閘道位址，via_mcp_gateway 會換成路由
            direct = McpServerSpec(url=s["url"] or gateway.url, timeout=s["timeout"], headers=headers)
            specs[name] = via_mcp_gateway(direct, gateway=gateway, route=s["route"])
        else:
            specs[name] = McpServerSpec(url=s["url"], timeout=s["timeout"], headers=headers)
    return McpServers(specs, identity=identity)


def _build_submitter(v: Mapping[str, Any], handlers: Mapping[str, Callable[..., Any]] | None, name: str) -> TaskSubmitter:
    from dev.infra.submit import CelerySubmitter, InProcessSubmitter

    if v["backend"] == "inprocess":
        return InProcessSubmitter(handlers or {})
    from celery import Celery

    app = Celery(name, broker=v["broker"], backend=v["result_backend"])
    return CelerySubmitter(app, queues=v["queues"])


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
            retry_overloaded=v["retry_overloaded"],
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
    mcp_servers: McpServers | None = None,
    mcp_identity: IdentitySource | None = None,
    submitter: TaskSubmitter | None = None,
    submit_handlers: Mapping[str, Callable[..., Any]] | None = None,
    llm_guard: ModelGuard | None = None,
) -> AsyncIterator[Infra]:
    """組好五樣交回引用端；離開時關掉自己開的資源（checkpointer 的連線池）。

    傳了物件的那樣原樣交回、不讀環境變數；`disable` 裡的那樣回 `None`。
    `log` 先組，生效設定表才會跟服務 log 走同一條路。

    MCP：傳 `mcp` 或 `mcp_servers` 任一個就不讀 MCP 的環境變數。`mcp_identity` 是每次
    MCP 呼叫前取這一輪使用者身分的 callable（例：讀呼叫端自己的 ContextVar），交給
    從環境變數組的每個伺服器；不給就不帶身分。

    LLM：`llm_guard` 把從環境變數組的模型包上護欄（個資遮罩、輸出檢查）。

    submitter：傳 `submitter` 就原樣交回；否則看 `SUBMIT_BACKEND`。`inprocess` 用
    `submit_handlers`（工作名稱 → 函式）在行程內同步執行；`celery` 照 `CELERY_BROKER_URL`
    造 Celery app，app 名用 log 的名稱。沒設 `SUBMIT_BACKEND` 時 `Infra.submitter` 是 `None`。
    """
    if mcp_identity is not None and (mcp is not None or mcp_servers is not None):
        raise ValueError("mcp_identity 只給從環境變數組的伺服器；引用端給的 mcp、mcp_servers 自己帶 identity")
    if llm_guard is not None and llm is not None:
        raise ValueError("llm_guard 只包從環境變數組的模型；引用端給的 llm 先用 llm_guard.wrap(llm) 包好再傳")
    objects: dict[Part, Any] = {"llm": llm, "mcp": mcp, "checkpointer": checkpointer, "jwt": jwt, "log": log}
    given = [p for p, obj in objects.items() if obj is not None]
    if mcp_servers is not None and "mcp" not in given:
        given.append("mcp")
    if submitter is not None:
        given.append("submit")
    settings = resolve_settings(env, given=given, disable=disable, log_name=log_name)
    vals = settings.values

    if "log" in vals:
        objects["log"] = configure_logging(vals["log"]["name"], level=vals["log"]["level"], bridge=vals["log"]["bridge"])
    if "llm" in vals:
        objects["llm"] = _build_llm(vals["llm"])
        if llm_guard is not None:
            objects["llm"] = llm_guard.wrap(objects["llm"])
    if "mcp" in vals:
        mcp_servers = _build_mcp_servers(vals["mcp"], mcp_identity)
    if objects["mcp"] is None and mcp_servers is not None and MCP_DEFAULT_SERVER in mcp_servers:
        objects["mcp"] = mcp_servers.get(MCP_DEFAULT_SERVER)
    if "submit" in vals:
        app_name = vals["log"]["name"] if "log" in vals else (log_name or "dev-infra")
        submitter = _build_submitter(vals["submit"], submit_handlers, app_name)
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
                open_postgres_checkpointer(
                    cp["conninfo"],
                    max_size=cp["max_size"],
                    setup=cp["setup"],
                    schema=cp["schema"],
                    warn_bytes=cp["warn_bytes"],
                )
            )
        logger.info("{}", settings.table())
        yield Infra(
            llm=objects["llm"],
            mcp=objects["mcp"],
            checkpointer=objects["checkpointer"],
            jwt=objects["jwt"],
            log=objects["log"],
            settings=settings,
            mcp_servers=mcp_servers,
            submitter=submitter,
        )
