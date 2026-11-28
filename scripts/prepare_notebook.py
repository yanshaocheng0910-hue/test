"""Convert the pinned official NautilusTrader quickstart into a local notebook.

This prepares, but does not execute, the notebook. Upstream files stay untouched.
Use D:\\quant1\\.venv\\Scripts\\python.exe to run this script after dependencies install.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import textwrap
from datetime import datetime, timezone
from uuid import uuid4

import nbformat


ROOT = Path(__file__).resolve().parent.parent
REPOSITORY = ROOT / "nautilus_trader"
SOURCE = REPOSITORY / "docs" / "getting_started" / "quickstart.py"
TARGET = ROOT / "notebooks" / "01_official_quickstart.ipynb"
COMMIT = "27a8e54e7ac3c57d6cbf8891f0283dfbaee97317"
VERSION = "1.231.0"
SOURCE_SHA256 = "1eb84628d010f68408171c54e6dd93e72315b0ecc900a29d3a8d723423f5257c"


def atomic_write(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        shutil.copy2(path, path.with_name(path.name + ".bak-" + stamp))
    temporary = path.with_name("." + path.name + ".tmp-" + uuid4().hex)
    try:
        with temporary.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def official_cells(source: str) -> list:
    """Translate percent-cell markers, preserving the official executable code."""
    cells = []
    kind = None
    lines: list[str] = []
    start_line = 1

    def flush() -> None:
        if kind is None:
            if any(line.strip() for line in lines):
                raise ValueError("Unexpected content before the first official cell")
            return
        content = "".join(lines).rstrip("\r\n")
        if kind == "markdown":
            content = "\n".join(
                line[2:] if line.startswith("# ") else line[1:] if line.startswith("#") else line
                for line in content.splitlines()
            )
            cell = nbformat.v4.new_markdown_cell(content)
        else:
            cell = nbformat.v4.new_code_cell(content)
        cell.metadata = {
            "tags": ["official-source"],
            "upstream": {"path": "docs/getting_started/quickstart.py", "start_line": start_line},
        }
        cells.append(cell)

    for number, line in enumerate(source.splitlines(keepends=True), start=1):
        if re.match(r"^# %%", line):
            flush()
            kind = "markdown" if "[markdown]" in line else "code"
            lines = []
            start_line = number + 1
        else:
            lines.append(line)
    flush()
    original_ast = ast.dump(ast.parse(source), include_attributes=False)
    converted_ast = ast.dump(
        ast.parse("\n\n".join(cell.source for cell in cells if cell.cell_type == "code")),
        include_attributes=False,
    )
    if original_ast != converted_ast:
        raise ValueError("Official executable code changed during notebook conversion")
    return cells


def wrapper_cell(source: str):
    cell = nbformat.v4.new_code_cell(textwrap.dedent(source).strip())
    cell.metadata["tags"] = ["local-wrapper", "not-upstream"]
    return cell


def main() -> None:
    head = subprocess.check_output(
        ["git", "-C", str(REPOSITORY), "rev-parse", "HEAD"], text=True,
    ).strip()
    if head != COMMIT:
        raise ValueError(f"Expected pinned repository {COMMIT}; found {head}")
    source_bytes = SOURCE.read_bytes()
    actual_hash = hashlib.sha256(source_bytes).hexdigest()
    if actual_hash != SOURCE_SHA256:
        raise ValueError("Official quickstart source differs from the audited pinned version")
    upstream = official_cells(source_bytes.decode("utf-8"))
    dispose_indices = [
        i for i, cell in enumerate(upstream)
        if cell.cell_type == "code" and cell.source.strip() == "engine.dispose()"
    ]
    if len(dispose_indices) != 1:
        raise ValueError("Could not uniquely identify the official engine.dispose() cell")

    intro = nbformat.v4.new_markdown_cell(textwrap.dedent(f"""
        # NautilusTrader 官方 Quickstart · 本机浏览器运行

        **这不是另写的量化工作台 UI。** 以下保留官方 `quickstart.py` 的全部代码与英文讲解，
        仅把 `# %%` 分节转成 Jupyter Notebook；本机额外说明和导出步骤会明确标注。

        - 固定版本：`{VERSION}`；仓库提交：`{COMMIT}`。
        - 官方源文件：`{SOURCE.as_posix()}`（未修改）。
        - 数据：官方随机游走生成的 **10,000 根 EUR/USD 一分钟合成 K 线，随机种子 42**。
        - 策略／环境：官方 EMA 示例、`SIM` 模拟场所、USD 保证金模拟账户；**没有真实订单、交易凭证或行情联网请求**。
        - **不是加密货币真实行情，不是现货 PRD 成品，不代表收益能力或实盘验证。**
        - 这里先跑通上游原版，再决定需要的 PRD 二次开发范围；不修改 `D:\\quant` 旧项目。

        在 JupyterLab 选择本机专用 Python 内核，然后使用 **Run → Run All Cells**。
        原生账户、持仓和成交报告位于 “Review results”；官方交互式 Tearsheet 在释放引擎前导出，
        使用内嵌 Plotly，不依赖远程 CDN。下方导出结果只在实际执行后产生。

        本 Notebook 是对官方示例的分节转换和本机包装；上游代码的归属及许可保持不变。
    """).strip())
    intro.metadata["tags"] = ["local-wrapper", "not-upstream"]
    guard = wrapper_cell(f"""
        # 本机包装：只核对运行环境和来源，不修改官方策略或回测参数。
        from pathlib import Path as _Path
        import hashlib as _hashlib
        import importlib.metadata as _metadata

        _quant_root = _Path({str(ROOT)!r})
        _official_source = _Path({str(SOURCE)!r})
        _engine_version = _metadata.version("nautilus_trader")
        if _engine_version != {VERSION!r}:
            raise RuntimeError(f"需要 NautilusTrader {VERSION}，当前是 {{_engine_version}}；请切换专用内核")
        if _hashlib.sha256(_official_source.read_bytes()).hexdigest() != {SOURCE_SHA256!r}:
            raise RuntimeError("官方源文件已变化，停止运行；请重新审核和生成 Notebook")
        print("官方原版示例已核对：NautilusTrader", _engine_version)
        print("数据：合成 EUR/USD，10,000 根一分钟 K 线，seed=42；不是加密行情或实盘。")
    """)

    export_heading = nbformat.v4.new_markdown_cell(
        "## 本机包装：导出官方交互式 Tearsheet 与真实运行摘要\n\n"
        "下面调用上游 `create_tearsheet`，不手写图表或绩效结果。"
        "仅增加保存路径、合成数据标题、来源信息与原子写入。"
        "摘要中的计数均读取本次完成的引擎／原生报告；失败会直接报错，不生成假成功。",
    )
    export_heading.metadata["tags"] = ["local-wrapper", "not-upstream"]
    export = wrapper_cell(f"""
        # 本机包装：在官方 engine.dispose() 前保存原生结果。
        import json as _json
        import os as _os
        import re as _re
        import shutil as _shutil
        from datetime import datetime as _datetime, timezone as _timezone
        from uuid import uuid4 as _uuid4
        from IPython.display import display as _display, Markdown as _Markdown
        from nautilus_trader.analysis.tearsheet import create_tearsheet

        def _atomic_artifact(_target, _raw):
            _target.parent.mkdir(parents=True, exist_ok=True)
            if _target.exists():
                _stamp = _datetime.now(_timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                _shutil.copy2(_target, _target.with_name(_target.name + ".bak-" + _stamp))
            _temporary = _target.with_name("." + _target.name + ".tmp-" + _uuid4().hex)
            try:
                with _temporary.open("xb") as _stream:
                    _stream.write(_raw)
                    _stream.flush()
                    _os.fsync(_stream.fileno())
                _os.replace(_temporary, _target)
            finally:
                _temporary.unlink(missing_ok=True)

        _native_result = engine.get_result()
        _account_report = engine.trader.generate_account_report(SIM)
        _positions_report = engine.trader.generate_positions_report()
        _order_fills_report = engine.trader.generate_order_fills_report()
        _fills_report = engine.trader.generate_fills_report()
        # 上游 API 在 output_path=None 时返回 fig.to_html()；Plotly JS 默认内嵌。
        _html = create_tearsheet(
            engine,
            output_path=None,
            title="Official Quickstart | SYNTHETIC EUR/USD | seed 42 | NOT LIVE",
        )
        if not isinstance(_html, str) or "Plotly.newPlot" not in _html:
            raise RuntimeError("官方 Tearsheet 未返回可识别的交互式 HTML")
        if _re.search(r"<script\\b[^>]*\\bsrc\\s*=", _html, _re.I):
            raise RuntimeError("发现外链脚本，拒绝把该报告标为离线自包含")
        _report_path = _quant_root / "reports" / "official_tearsheet.html"
        _html_bytes = _html.encode("utf-8")
        _atomic_artifact(_report_path, _html_bytes)
        _summary = {{
            "schema_version": 1,
            "completed_at_utc": _datetime.now(_timezone.utc).isoformat(),
            "engine": "NautilusTrader",
            "engine_version": _engine_version,
            "source_commit": {COMMIT!r},
            "source_path": str(_official_source),
            "source_sha256": {SOURCE_SHA256!r},
            "data_kind": "official_synthetic_random_walk",
            "instrument_id": str(EURUSD.id),
            "bar_type": str(bar_type),
            "random_seed": 42,
            "bars_loaded": len(bars),
            "dataframe_rows": len(bars_df),
            "data_start_utc": str(bars_df.index.min()),
            "data_end_utc": str(bars_df.index.max()),
            "mode": "backtest_only",
            "real_market_data": False,
            "live_trading": False,
            "prd_complete": False,
            "run_id": str(_native_result.run_id),
            "iterations": int(_native_result.iterations),
            "total_events": int(_native_result.total_events),
            "total_orders": int(_native_result.total_orders),
            "total_positions": int(_native_result.total_positions),
            "account_report_rows": len(_account_report),
            "positions_report_rows": len(_positions_report),
            "order_fills_report_rows": len(_order_fills_report),
            "fills_report_rows": len(_fills_report),
            "final_account_report_row": _account_report.tail(1).reset_index().to_dict("records"),
            "tearsheet_path": str(_report_path),
            "tearsheet_sha256": _hashlib.sha256(_html_bytes).hexdigest(),
            "tearsheet_bytes": len(_html_bytes),
            "external_script_tags": 0,
            "notes": "官方合成 EUR/USD 原版示例；非加密行情，非 PRD 成品，未进行实盘或绩效承诺。",
        }}
        _summary_path = _quant_root / "reports" / "quickstart-result.json"
        _atomic_artifact(
            _summary_path,
            (_json.dumps(_summary, ensure_ascii=False, indent=2, default=str, allow_nan=False) + "\\n").encode("utf-8"),
        )
        _display(_Markdown("**官方报告已由本次回测生成。**\\n\\n"
            "- 交互报告：`" + str(_report_path) + "`\\n"
            "- 运行摘要：`" + str(_summary_path) + "`\\n\\n"
            "[在浏览器打开官方交互报告](http://127.0.0.1:8788/official_tearsheet.html)"))
        _summary
    """)

    index = dispose_indices[0]
    cells = [intro, guard] + upstream[:index] + [export_heading, export] + upstream[index:]
    notebook = nbformat.v4.new_notebook(
        cells=cells,
        metadata={
            "kernelspec": {"display_name": "Python (quant1 NautilusTrader)", "language": "python", "name": "quant1-nautilus"},
            "language_info": {"name": "python", "file_extension": ".py", "mimetype": "text/x-python", "pygments_lexer": "ipython3"},
            "upstream": {"commit": COMMIT, "version": VERSION, "source": str(SOURCE), "sha256": SOURCE_SHA256},
            "quant1_wrapper": {"synthetic_data": True, "live_trading": False, "official_code_preserved": True},
        },
    )
    nbformat.validate(notebook)
    for cell in notebook.cells:
        if cell.cell_type == "code":
            ast.parse(cell.source)
    atomic_write(TARGET, (nbformat.writes(notebook) + "\n").encode("utf-8"))
    print(json.dumps({"notebook": str(TARGET), "cells": len(cells), "official_cells": len(upstream), "source_sha256": actual_hash, "executed": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()
