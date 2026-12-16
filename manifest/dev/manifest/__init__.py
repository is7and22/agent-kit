"""`dev.manifest`：agent 宣告（manifest）。

格式規範在本子套件的 README；型別是手寫的唯一來源（`model`），JSON Schema 由它產生、隨套件發布
（`schema`）。`build_manifest` 從已編譯圖＋標籤檔產生，`make_manifest` 給自己組的 agent 用，兩者
產完都過驗證。依版本存檔見 `archive`，端點見 `router`。
"""

from __future__ import annotations

from dev.manifest.archive import InMemoryManifestArchive, ManifestArchive, archive_manifest
from dev.manifest.build import build_manifest, node_id
from dev.manifest.domain import domain_lines, step_from_event
from dev.manifest.framework import EFFECT_LABELS, ROUTE_LABELS
from dev.manifest.labels import LabelFile, parse_label_file, read_label_file
from dev.manifest.flowread import OPEN_EXIT_MARKER
from dev.manifest.model import (
    SCHEMA_VERSION,
    SUPPORTED_SCHEMA_VERSIONS,
    TECHNICAL,
    Edge,
    EdgeData,
    EffectLabel,
    Group,
    Manifest,
    Node,
    NodeMetadata,
    Outcome,
    ToolLabel,
    compute_version,
    make_manifest,
    validate_manifest,
)
from dev.manifest.router import build_manifest_router
from dev.manifest.schema import generate_schema, load_schema, schema_path

__all__ = [
    "EFFECT_LABELS",
    "OPEN_EXIT_MARKER",
    "ROUTE_LABELS",
    "TECHNICAL",
    "EffectLabel",
    "ToolLabel",
    "domain_lines",
    "step_from_event",
    "SCHEMA_VERSION",
    "SUPPORTED_SCHEMA_VERSIONS",
    "Edge",
    "EdgeData",
    "Group",
    "InMemoryManifestArchive",
    "LabelFile",
    "Manifest",
    "ManifestArchive",
    "Node",
    "NodeMetadata",
    "Outcome",
    "archive_manifest",
    "build_manifest",
    "build_manifest_router",
    "compute_version",
    "generate_schema",
    "load_schema",
    "make_manifest",
    "node_id",
    "parse_label_file",
    "read_label_file",
    "schema_path",
    "validate_manifest",
]
