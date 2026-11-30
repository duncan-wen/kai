"""CLI：`python -m evals run --model <名稱> [--repeat N]`，寫出一個 experiment 的 JSONL。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from core import config as _cfg
from core.models import REGISTRY, get_profile

from .dataset import Dataset, fixture_dir, load_dataset
from .report import build_report
from .harness import (
    EvalSettings,
    ModelFactory,
    TrialResult,
    default_settings,
    pinned_config,
    run_trial,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATASET = Path(__file__).resolve().parent / "dataset.yaml"
DEFAULT_OUT_DIR = Path(__file__).resolve().parent / "results"
DEFAULT_REPORT = _REPO_ROOT / "docs" / "eval" / "results.md"


def dataset_hash(path: Path, dataset: Dataset) -> str:
    """YAML 內容 + 引用到的 fixture 檔案（相對路徑與內容）的 sha256。"""
    h = hashlib.sha256(path.read_bytes())
    for name in sorted({c.fixture for c in dataset.cases if c.fixture}):
        root = fixture_dir(path, name)
        for f in sorted(p for p in root.rglob("*") if p.is_file()):
            h.update(f"\0{name}/{f.relative_to(root).as_posix()}\0".encode())
            h.update(f.read_bytes())
    return h.hexdigest()


def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(_REPO_ROOT), *args],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout.strip()


def git_state() -> dict:
    """目前 commit 與是否有未 commit 的追蹤檔變更（未追蹤檔不算，dataset 變動由 hash 反映）。"""
    sha = _git("rev-parse", "HEAD")
    status = _git("status", "--porcelain", "--untracked-files=no")
    return {"sha": sha, "dirty": bool(status) if status is not None else None}


def env_settings() -> dict:
    return {
        "temperature": _cfg.TEMPERATURE,
        "top_k": _cfg.TOP_K,
        "top_p": _cfg.TOP_P,
        "bash_timeout": _cfg.BASH_TIMEOUT,
        "username": _cfg.USERNAME,
    }


def _append(path: Path, record: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _header(
    model: str,
    dataset_path: Path,
    dataset: Dataset,
    settings: EvalSettings,
    repeat: int,
    started: datetime,
) -> dict:
    return {
        "kind": "header",
        "model": model,
        "profile": asdict(get_profile(model)),
        "git": git_state(),
        "dataset": {
            "path": str(dataset_path),
            "hash": dataset_hash(dataset_path, dataset),
            "cases": len(dataset.cases),
        },
        "settings": asdict(settings),
        # 沒有釘住、跟著 .env / 環境變數走的設定：只記錄，比較 experiment 時用來看差異
        "env_settings": env_settings(),
        "repeat": repeat,
        # 微秒：同一模型連跑時 report 才分得出哪個 experiment 最新
        "started_at": started.isoformat(timespec="microseconds"),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kai eval", description="Kai 的 eval")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="用一個模型跑整份 dataset，寫出一個 experiment")
    run.add_argument("--model", required=True, help="core/models.py 的 REGISTRY 名稱")
    run.add_argument(
        "--repeat", type=int, default=3, help="每個 eval case 跑幾個 trial（預設 3）"
    )
    sub.add_parser(
        "report",
        help="每個模型最新的 experiment 並排成比較表，寫入 docs/eval/results.md",
    )
    return parser


async def _run_experiment(
    model: str,
    dataset_path: Path,
    dataset: Dataset,
    settings: EvalSettings,
    repeat: int,
    model_factory: ModelFactory | None,
    out_path: Path,
) -> list[TrialResult]:
    """依序跑每個 trial，跑完一個就 append 一行，中途中斷也保留已完成的 trial。"""
    results: list[TrialResult] = []
    with pinned_config(settings):
        for case in dataset.cases:
            for i in range(repeat):
                result = await run_trial(
                    case,
                    i,
                    model=model,
                    dataset_path=dataset_path,
                    settings=settings,
                    model_factory=model_factory,
                )
                mark = "PASS" if result.passed else "FAIL"
                print(f"[{mark}] {case.id} #{i} ({result.done.reason})", flush=True)
                await asyncio.to_thread(_append, out_path, result.to_json())
                results.append(result)
    return results


def _out_path(out_dir: Path, model: str, started: datetime) -> Path:
    """同一秒內同模型已有 experiment 時加序號，不 append 到別人的檔案。"""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", model)
    stem = f"{safe}-{started.strftime('%Y%m%d-%H%M%S')}"
    path = out_dir / f"{stem}.jsonl"
    n = 1
    while path.exists():
        path = out_dir / f"{stem}-{n}.jsonl"
        n += 1
    return path


def main(
    argv: list[str],
    *,
    model_factory: ModelFactory | None = None,
    out_dir: Path | None = None,
    dataset: Path | None = None,
    report_path: Path | None = None,
) -> int:
    """CLI 進入點。`model_factory(model_name) -> ModelStream` 是測試 seam；None 時接真模型。

    `out_dir` 是 experiment 目錄（run 寫入、report 讀取）；`report_path` 是比較表輸出檔。
    """
    args = _parser().parse_args(argv)
    if args.command == "report":
        return _report(
            dataset or DEFAULT_DATASET,
            out_dir or DEFAULT_OUT_DIR,
            report_path or DEFAULT_REPORT,
        )
    return _run(args, model_factory, out_dir, dataset)


def _load(dataset_path: Path) -> Dataset | None:
    try:
        return load_dataset(dataset_path)
    except (OSError, ValueError) as e:
        print(f"讀取 dataset 失敗：{e}", file=sys.stderr)
        return None


def _report(dataset_path: Path, results_dir: Path, report_path: Path) -> int:
    dataset_path = dataset_path.resolve()
    data = _load(dataset_path)
    if data is None:
        return 2
    report = build_report(results_dir, dataset_hash(dataset_path, data))
    if report is None:
        print(f"{results_dir} 沒有可並排的 experiment", file=sys.stderr)
        return 1
    for w in report.warnings:
        print(f"警告：{w}", file=sys.stderr)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report.markdown, encoding="utf-8")
    print(report.markdown)
    print(f"比較表寫入 {report_path}")
    return 0


def _run(
    args: argparse.Namespace,
    model_factory: ModelFactory | None,
    out_dir: Path | None,
    dataset: Path | None,
) -> int:
    if args.model not in REGISTRY:
        print(f"未知模型：{args.model}（可用：{', '.join(REGISTRY)}）", file=sys.stderr)
        return 2
    if args.repeat < 1:
        print("--repeat 至少要 1", file=sys.stderr)
        return 2
    dataset_path = (dataset or DEFAULT_DATASET).resolve()
    data = _load(dataset_path)
    if data is None:
        return 2

    settings = default_settings(args.model)
    started = datetime.now().astimezone()
    path = _out_path(out_dir or DEFAULT_OUT_DIR, args.model, started)
    path.parent.mkdir(parents=True, exist_ok=True)
    _append(
        path, _header(args.model, dataset_path, data, settings, args.repeat, started)
    )
    results = asyncio.run(
        _run_experiment(
            args.model, dataset_path, data, settings, args.repeat, model_factory, path
        )
    )
    n_pass = sum(r.passed for r in results)
    print(f"Pass {n_pass}/{len(results)}；結果寫入 {path}")
    return 0
