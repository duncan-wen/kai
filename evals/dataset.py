"""Dataset：git 裡的 YAML，每個 eval case 有 id、類別、user 訊息、sandbox fixture、grader 設定。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from core.turn import DoneReason
from pydantic import BaseModel, ConfigDict, Field, model_validator

Category = Literal["tool", "routing", "proofread", "no_tool"]


class ToolExpectation(BaseModel):
    """期望出現的一次工具呼叫：名稱相同，且每個列出的參數都符合 regex（re.search）。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    args: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _valid_regex(self) -> "ToolExpectation":
        for key, pattern in self.args.items():
            try:
                re.compile(pattern)
            except re.error as e:
                raise ValueError(f"{self.name}.{key} 的 regex 無效：{e}") from e
        return self


class GraderConfig(BaseModel):
    """這個 eval case 宣告的 program graders；沒寫的不評。"""

    model_config = ConfigDict(extra="forbid")

    reason: DoneReason | None = None
    expect_tools: list[ToolExpectation] | None = None
    forbid_tools: list[str] | None = None
    # 只能宣告 true（false 等於沒宣告，容易誤以為有評）
    no_tool_errors: Literal[True] | None = None
    max_steps: int | None = Field(default=None, ge=1)


class EvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    category: Category
    message: str
    # dataset 目錄下 fixtures/<名稱>/；None 表示空的 sandbox
    fixture: str | None = None
    graders: GraderConfig

    @model_validator(mode="after")
    def _has_grader(self) -> "EvalCase":
        if not self.graders.model_dump(exclude_none=True):
            raise ValueError(f"eval case {self.id} 沒有宣告任何 grader")
        return self


class Dataset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cases: list[EvalCase]

    @model_validator(mode="after")
    def _unique_ids(self) -> "Dataset":
        ids = [c.id for c in self.cases]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise ValueError(f"eval case id 重複：{', '.join(sorted(dup))}")
        return self


def load_dataset(path: Path) -> Dataset:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    dataset = Dataset.model_validate(data)
    for case in dataset.cases:
        if case.fixture and not fixture_dir(path, case.fixture).is_dir():
            raise ValueError(f"eval case {case.id} 的 fixture 不存在：{case.fixture}")
    return dataset


def fixture_dir(dataset_path: Path, name: str) -> Path:
    return dataset_path.parent / "fixtures" / name
