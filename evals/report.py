"""Report：讀每個模型最新的 experiment，產出 Markdown 模型比較表。

只並排 dataset hash 與目前 dataset 相同的 experiment；其餘列為排除並說明原因。
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import get_args

from .dataset import Category

# 比較表的類別欄名（順序即欄位順序）
CATEGORY_LABELS: dict[str, str] = {
    "tool": "工具",
    "routing": "委派路由",
    "proofread": "校稿",
    "no_tool": "不該用工具",
}
assert set(CATEGORY_LABELS) == set(get_args(Category)), "CATEGORY_LABELS 要涵蓋所有類別"

EMPTY = "—"


@dataclass(frozen=True)
class Experiment:
    path: Path
    header: dict
    trials: list[dict]

    @property
    def model(self) -> str:
        return self.header["model"]

    @property
    def dataset_hash(self) -> str:
        return self.header["dataset"]["hash"]

    @property
    def repeat(self) -> int:
        return self.header["repeat"]

    @property
    def started_at(self) -> datetime:
        """含時區；以時間比較，不比字串（時區位移不同時字串順序不可靠）。"""
        return datetime.fromisoformat(self.header["started_at"])

    @property
    def expected_trials(self) -> int:
        return self.header["dataset"]["cases"] * self.repeat


def load_experiment(path: Path) -> Experiment:
    """讀一個 experiment JSONL；第一行必須是 header。"""
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
    if not lines or lines[0].get("kind") != "header":
        raise ValueError(f"{path.name} 第一行不是 experiment header")
    return Experiment(
        path, lines[0], [x for x in lines[1:] if x.get("kind") == "trial"]
    )


def latest_per_model(experiments: list[Experiment]) -> list[Experiment]:
    """每個模型只留開始時間最晚的 experiment，依模型名稱排序。"""
    latest: dict[str, Experiment] = {}
    for exp in experiments:
        cur = latest.get(exp.model)
        if cur is None or exp.started_at > cur.started_at:
            latest[exp.model] = exp
    return [latest[m] for m in sorted(latest)]


def _ratio(n: int, total: int) -> str:
    if total == 0:
        return EMPTY
    return f"{round(100 * n / total)}% ({n}/{total})"


def _pass_k(trials: list[dict]) -> str:
    """每題所有 trial 都 Pass 的題數比例。"""
    by_case: dict[str, list[bool]] = defaultdict(list)
    for t in trials:
        by_case[t["case_id"]].append(t["pass"])
    return _ratio(sum(all(v) for v in by_case.values()), len(by_case))


def _avg_tokens(trials: list[dict]) -> str:
    """gen + prompt tokens 的平均；沒有 token 數的 trial（例如出錯）不列入。"""
    known = [
        t["tokens"]["gen"] + t["tokens"]["prompt"]
        for t in trials
        if t["tokens"]["gen"] is not None and t["tokens"]["prompt"] is not None
    ]
    return f"{round(sum(known) / len(known))}" if known else EMPTY


def _avg_elapsed(trials: list[dict]) -> str:
    if not trials:
        return EMPTY
    return f"{sum(t['elapsed'] for t in trials) / len(trials):.1f}s"


def _row(exp: Experiment) -> list[str]:
    trials = exp.trials
    cats = [
        _ratio(
            sum(t["pass"] for t in trials if t["category"] == c),
            sum(t["category"] == c for t in trials),
        )
        for c in CATEGORY_LABELS
    ]
    return [
        exp.model,
        _ratio(sum(t["pass"] for t in trials), len(trials)),
        _pass_k(trials),
        *cats,
        _avg_tokens(trials),
        _avg_elapsed(trials),
        str(sum(t["reason"] == "error" for t in trials)),
    ]


def _pass_k_label(experiments: list[Experiment]) -> str:
    repeats = {e.repeat for e in experiments}
    return f"pass^{repeats.pop()}" if len(repeats) == 1 else "pass^k"


@dataclass(frozen=True)
class Report:
    markdown: str
    warnings: list[str]


def build_report(results_dir: Path, dataset_hash: str) -> Report | None:
    """讀 results_dir 下所有 experiment；沒有可並排的 experiment 時回傳 None。"""
    warnings: list[str] = []
    experiments: list[Experiment] = []
    for path in sorted(results_dir.glob("*.jsonl")):
        try:
            experiments.append(load_experiment(path))
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            warnings.append(f"略過無法讀取的 {path.name}：{e}")

    included: list[Experiment] = []
    for exp in latest_per_model(experiments):
        if exp.dataset_hash != dataset_hash:
            warnings.append(
                f"排除 {exp.model}（{exp.path.name}）：dataset hash "
                f"{exp.dataset_hash[:12]} 與目前的 {dataset_hash[:12]} 不同，請重跑"
            )
        elif not exp.trials:
            warnings.append(f"排除 {exp.model}（{exp.path.name}）：沒有任何 trial")
        else:
            if len(exp.trials) < exp.expected_trials:
                warnings.append(
                    f"{exp.model}（{exp.path.name}）未跑完："
                    f"{len(exp.trials)}/{exp.expected_trials} 個 trial"
                )
            included.append(exp)
    if not included:
        return None

    header = [
        "模型",
        "成功率",
        _pass_k_label(included),
        *CATEGORY_LABELS.values(),
        "平均 tokens",
        "平均回應時間",
        "錯誤數",
    ]
    lines = [
        "# Kai eval 模型比較",
        "",
        f"Dataset hash：`{dataset_hash[:12]}`",
        "",
        "| " + " | ".join(header) + " |",
        "|" + "|".join("---" for _ in header) + "|",
        *("| " + " | ".join(_row(e)) + " |" for e in included),
        "",
        "平均 tokens 為每個 trial 的 gen + prompt tokens，沒有 token 數的 trial（例如出錯）不列入；"
        "平均回應時間含所有 trial。",
        "",
        "## Experiment",
        "",
    ]
    for exp in included:
        git = exp.header.get("git") or {}
        sha = (git.get("sha") or "?")[:7] + ("（dirty）" if git.get("dirty") else "")
        lines.append(
            f"- {exp.model}：`{exp.path.name}`，{exp.header['started_at']}，"
            f"commit {sha}，每題 {exp.repeat} 個 trial"
        )
    if warnings:
        lines += ["", "## 注意", "", *(f"- {w}" for w in warnings)]
    return Report("\n".join(lines) + "\n", warnings)
