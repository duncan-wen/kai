"""Program graders：只看 trial 的行為與數據（reason、工具呼叫、step 數）。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from core.turn import DoneReason

from .dataset import GraderConfig, ToolExpectation


@dataclass(frozen=True)
class ToolCallRecord:
    name: str
    args: dict
    is_error: bool
    exit_code: int | None
    output: str


@dataclass(frozen=True)
class TrialOutcome:
    """grader 看得到的 trial 結果。"""

    reason: DoneReason
    reply: str
    steps: int
    tool_calls: list[ToolCallRecord] = field(default_factory=list)


def grade(config: GraderConfig, outcome: TrialOutcome) -> dict[str, bool]:
    """回傳每個宣告的 grader 的 score；沒宣告的不出現。"""
    scores: dict[str, bool] = {}
    if config.reason is not None:
        scores["reason"] = outcome.reason == config.reason
    if config.expect_tools is not None:
        scores["expect_tools"] = all(
            any(_matches(want, call) for call in outcome.tool_calls)
            for want in config.expect_tools
        )
    if config.forbid_tools is not None:
        forbidden = set(config.forbid_tools)
        scores["forbid_tools"] = not any(
            c.name in forbidden for c in outcome.tool_calls
        )
    if config.no_tool_errors:
        scores["no_tool_errors"] = not any(c.is_error for c in outcome.tool_calls)
    if config.max_steps is not None:
        scores["max_steps"] = outcome.steps <= config.max_steps
    return scores


def _matches(want: ToolExpectation, call: ToolCallRecord) -> bool:
    """名稱相同，且每個列出的參數都存在並符合 regex（非字串參數先轉成 JSON 字串）。"""
    if call.name != want.name:
        return False
    for key, pattern in want.args.items():
        if key not in call.args:
            return False
        value = call.args[key]
        text = (
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        )
        if not re.search(pattern, text):
            return False
    return True


def passed(scores: dict[str, bool]) -> bool:
    """Pass：所有宣告的 grader 都合格。"""
    return all(scores.values())
