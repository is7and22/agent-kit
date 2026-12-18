"""實測腳本能跑，而且抓得到「全文進 state」：對照組的 checkpoint 要遠大於正式的圖。"""
from __future__ import annotations

import argparse

from dev.docflow.bench_nodes import main_async


async def test_bench_runs_and_full_text_variant_is_much_larger() -> None:
    rows = {r.name: r for r in await main_async(argparse.Namespace(
        items=120, latency=0.0, repeat=1, pg_url=None, sqlite=None))}

    assert set(rows) == {"3", "12", "full"}
    assert len({r.model_calls for r in rows.values()}) == 1     # 三組做的事一樣多
    assert rows["full"].bytes > 10 * rows["12"].bytes
