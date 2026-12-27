"""Parser registry: picks an adapter by extension and runs it (isolated if required)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from .base import ParseResult, ParserAdapter, Span  # noqa: F401  (re-exported)

__all__ = ["ParseResult", "ParserAdapter", "Span", "ADAPTERS", "adapter_status", "choose_adapter", "get_adapter",
           "is_supported_format", "parse_file"]
from .csvp import CsvAdapter
from .docx import DocxAdapter
from .optional import DoclingAdapter, IfcAdapter, MarkItDownAdapter, OpenpyxlAdapter, PypdfAdapter, missing_package
from .text import TextAdapter

# Order matters: first available adapter for an extension wins.
ADAPTERS: list = [TextAdapter(), CsvAdapter(), DocxAdapter(), DoclingAdapter(),
                  PypdfAdapter(), OpenpyxlAdapter(), IfcAdapter(), MarkItDownAdapter()]

# Formats we explicitly do not parse in v1 (reported as unsupported, not "empty").
KNOWN_UNSUPPORTED = {
    ".dwg": "DWG 為專有格式，第一版不直接解析；請匯出 CSV",
    ".rvt": "RVT 為專有格式，第一版不直接解析；請匯出 CSV",
    ".nwd": "NWD 為專有格式，第一版不直接解析；請匯出 CSV",
    ".doc": "舊版 .doc 不支援；請另存為 .docx",
    ".xls": "舊版 .xls 不支援；請另存為 .csv",
}


def get_adapter(name: str):
    for a in ADAPTERS:
        if a.name == name:
            return a
    raise KeyError(name)


def is_supported_format(path: str) -> bool:
    """Some adapter can read this format, whether or not its package is installed here.

    "unsupported" for such a file means "not read yet"; for any other file it is final.
    Decided from the extension, so it also holds for rows stored by earlier versions.
    """
    ext = Path(path).suffix.lower()
    return ext not in KNOWN_UNSUPPORTED and any(ext in a.extensions for a in ADAPTERS)


def adapter_status() -> list[dict]:
    out = []
    for a in ADAPTERS:
        ok, reason = a.available()
        problem = a.install_problem() if ok and hasattr(a, "install_problem") else ""
        if problem:
            ok, reason = False, problem
        out.append({"name": a.name, "extensions": list(a.extensions), "optional": a.optional,
                    "isolated": a.isolated, "available": ok, "reason": reason})
    return out


def choose_adapter(path: str):
    ext = Path(path).suffix.lower()
    reasons, install = [], None
    for a in ADAPTERS:
        if ext in a.extensions:
            ok, reason = a.available()
            if ok:
                return a, None
            reasons.append(f"{a.name}：{reason}")
            if install is None and hasattr(a, "install_command") and missing_package(a):
                install = (f"缺少套件 {a.name}。請在專案資料夾執行「{a.install_command}」，"
                           "安裝後重新匯入同一個檔案")
    if ext in KNOWN_UNSUPPORTED:
        return None, KNOWN_UNSUPPORTED[ext]
    if install:
        return None, install
    if reasons:
        return None, "可解析此格式的選配解析器不可用：" + "；".join(reasons)
    return None, f"不支援的檔案格式：{ext or '（無副檔名）'}"


def parse_file(path: str, timeout_s: float = 120.0) -> ParseResult:
    adapter, reason = choose_adapter(path)
    if adapter is None:
        return ParseResult("unsupported", "none", "-", error=reason)
    if not adapter.isolated:
        try:
            return adapter.parse(path)
        except Exception as exc:
            return ParseResult("failed", adapter.name, adapter.version(),
                               error=f"{type(exc).__name__}: {str(exc)[:200]}")
    return _parse_isolated(adapter, path, timeout_s)


def _parse_isolated(adapter, path: str, timeout_s: float) -> ParseResult:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["HF_HUB_OFFLINE"] = "1"
    pkg_root = str(Path(__file__).resolve().parents[2])
    env["PYTHONPATH"] = pkg_root + os.pathsep + env.get("PYTHONPATH", "")
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "impact_radar.parsers.worker", adapter.name, path],
            capture_output=True, timeout=max(1.0, timeout_s), env=env, cwd=pkg_root,
        )
    except subprocess.TimeoutExpired:
        return ParseResult("failed", adapter.name, adapter.version(),
                           error=f"解析逾時（>{timeout_s:.0f} 秒），已終止子程序")
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        return ParseResult("failed", adapter.name, adapter.version(),
                           error=f"解析子程序異常結束（exit {proc.returncode}）：{tail[0][:200]}")
    try:
        return ParseResult.from_dict(json.loads(proc.stdout.decode("utf-8")))
    except (ValueError, KeyError, TypeError) as exc:
        return ParseResult("failed", adapter.name, adapter.version(), error=f"解析子程序輸出無法讀取：{exc}")
