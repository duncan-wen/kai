"""Experiment JSONL 的格式：第一行 `ExperimentHeader`，其後每行一個 `TrialRecord`。

`run` 寫入與 `report` 讀取都經過這裡的 model，欄位只在這裡定義。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Literal

from core.turn import DoneReason
from pydantic import BaseModel, ConfigDict, Field

from .dataset import Category


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, populate_by_name=True)

    def to_line(self) -> str:
        return json.dumps(
            self.model_dump(mode="json", by_alias=True), ensure_ascii=False
        )


class GitState(_Record):
    sha: str | None
    # 是否有未 commit 的追蹤檔變更；不在 git repo 時為 None
    dirty: bool | None


class DatasetInfo(_Record):
    path: str
    hash: str
    cases: int


class ExperimentHeader(_Record):
    kind: Literal["header"] = "header"
    model: str
    profile: dict
    git: GitState
    dataset: DatasetInfo
    # EvalSettings：eval 釘住的設定
    settings: dict
    # 沒有釘住、跟著 .env / 環境變數走的設定：只記錄，比較 experiment 時用來看差異
    env_settings: dict
    repeat: int
    # 含時區、到微秒：同一模型連跑時 report 才分得出哪個 experiment 最新
    started_at: datetime


class ToolCallLog(_Record):
    name: str
    args: dict
    is_error: bool
    exit_code: int | None
    # 截斷過的工具輸出
    output: str


class Tokens(_Record):
    gen: int | None
    prompt: int | None

    @property
    def total(self) -> int | None:
        if self.gen is None or self.prompt is None:
            return None
        return self.gen + self.prompt


class TrialError(_Record):
    kind: str
    message: str


class TrialRecord(_Record):
    kind: Literal["trial"] = "trial"
    case_id: str
    category: Category
    trial: int
    reason: DoneReason
    reply: str
    tool_calls: list[ToolCallLog]
    steps: int
    elapsed: float
    tokens: Tokens
    error: TrialError | None
    scores: dict[str, bool]
    # JSON 欄名是 pass（Python 保留字），程式裡用 passed
    passed: bool = Field(validation_alias="pass", serialization_alias="pass")


def append_record(path: Path, record: _Record) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(record.to_line() + "\n")


def read_experiment(path: Path) -> tuple[ExperimentHeader, list[TrialRecord]]:
    """第一行必須是 header；格式不符時丟 ValueError（pydantic.ValidationError 是其子類）。"""
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
    if not lines or lines[0].get("kind") != "header":
        raise ValueError(f"{path.name} 第一行不是 experiment header")
    header = ExperimentHeader.model_validate(lines[0])
    trials = [TrialRecord.model_validate(x) for x in lines[1:]]
    return header, trials
