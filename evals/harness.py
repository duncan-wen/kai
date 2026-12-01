"""Harness：每個 trial 用全新、無 UI 的 Agent 跑一次 `run_turn(..., persist="none")`。

- 工作目錄是從 fixture 複製出的臨時 sandbox，trial 結束後整個刪掉
- history 放在 sandbox 旁的臨時檔（空 history，不讀執行目錄的 `.kai/history.json`）
- 不載 skills、Dify、MCP；`max_tool_calls`、`num_ctx`、think 由 `EvalSettings` 釘住
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Generator

from core import config as _cfg
from core.agent import Agent
from core.model_stream import (
    AssistantStep,
    CancelToken,
    ModelStream,
    OnDelta,
    make_model_stream,
)
from core.models import get_profile
from core.turn import Done, ToolEvent, TurnEvent, TurnRequest, run_turn

from .dataset import EvalCase, fixture_dir
from .graders import ToolCallRecord, TrialOutcome, grade, passed
from .records import Tokens, ToolCallLog, TrialError, TrialRecord

ModelFactory = Callable[[str], ModelStream]

# 每輪工具呼叫上限；與 core/config_registry.py 的預設相同，但不受 .env / config.json 影響
MAX_TOOL_CALLS = 15
# JSONL 裡每個工具輸出保留的字數（夠看出做了什麼，又不讓檔案爆量）
OUTPUT_PREVIEW = 500


@dataclass(frozen=True)
class EvalSettings:
    """一個 experiment 的生效設定，寫進 header。"""

    max_tool_calls: int
    num_ctx: int
    think: bool


def default_settings(model: str) -> EvalSettings:
    """think 與 num_ctx 用 profile 預設，不讀 `NUM_CTX` 環境變數。"""
    profile = get_profile(model)
    return EvalSettings(
        max_tool_calls=MAX_TOOL_CALLS,
        num_ctx=profile.num_ctx,
        think=profile.supports_thinking,
    )


@contextmanager
def pinned_config(settings: EvalSettings) -> Generator[None]:
    """experiment 期間把 core.config 的相關設定釘成 eval 的值，結束後還原。"""
    saved = (_cfg.MAX_TOOL_CALLS, _cfg.NUM_CTX)
    _cfg.MAX_TOOL_CALLS = settings.max_tool_calls
    _cfg.NUM_CTX = settings.num_ctx
    try:
        yield
    finally:
        _cfg.MAX_TOOL_CALLS, _cfg.NUM_CTX = saved


class _CountingStream:
    """包住 ModelStream，記錄 step（模型呼叫）次數。"""

    def __init__(self, inner: ModelStream) -> None:
        self._inner = inner
        self.keeps_reasoning = inner.keeps_reasoning
        self.steps = 0

    async def step(
        self,
        messages: list[dict],
        tools: list[dict],
        *,
        think: bool,
        on_delta: OnDelta,
        cancel: CancelToken,
    ) -> AssistantStep:
        self.steps += 1
        return await self._inner.step(
            messages, tools, think=think, on_delta=on_delta, cancel=cancel
        )


@dataclass(frozen=True)
class TrialResult:
    case: EvalCase
    trial: int
    done: Done
    outcome: TrialOutcome
    scores: dict[str, bool]

    @property
    def passed(self) -> bool:
        return passed(self.scores)

    def to_record(self) -> TrialRecord:
        usage = self.done.stats.usage
        error = self.done.error
        return TrialRecord(
            case_id=self.case.id,
            category=self.case.category,
            trial=self.trial,
            reason=self.done.reason,
            reply=self.done.reply,
            tool_calls=[
                ToolCallLog(
                    name=c.name,
                    args=c.args,
                    is_error=c.is_error,
                    exit_code=c.exit_code,
                    output=c.output[:OUTPUT_PREVIEW],
                )
                for c in self.outcome.tool_calls
            ],
            steps=self.outcome.steps,
            elapsed=self.done.stats.elapsed,
            tokens=Tokens(gen=usage.gen_tokens, prompt=usage.prompt_tokens),
            error=TrialError(kind=error.kind, message=error.message) if error else None,
            scores=self.scores,
            passed=self.passed,
        )


def _prepare_sandbox(root: Path, fixture: Path | None) -> Path:
    sandbox = root / "sandbox"
    if fixture is not None:
        shutil.copytree(fixture, sandbox)
    else:
        sandbox.mkdir()
    return sandbox


async def run_trial(
    case: EvalCase,
    trial: int,
    *,
    model: str,
    dataset_path: Path,
    settings: EvalSettings,
    model_factory: ModelFactory | None,
) -> TrialResult:
    """跑一個 trial；sandbox 與臨時 history 在結束後（含例外）一律刪除。"""
    root = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="kai-eval-"))
    try:
        fixture = fixture_dir(dataset_path, case.fixture) if case.fixture else None
        sandbox = await asyncio.to_thread(_prepare_sandbox, root, fixture)
        agent = Agent(
            model=model, history_file=root / "history.json", cwd=sandbox, skills=False
        )
        inner = (
            model_factory(model) if model_factory else make_model_stream(agent.profile)
        )
        stream = _CountingStream(inner)
        agent.model_stream = stream
        tool_events: list[ToolEvent] = []

        async def sink(event: TurnEvent) -> None:
            if isinstance(event, ToolEvent):
                tool_events.append(event)

        done = await run_turn(
            agent,
            TurnRequest(
                {"role": "user", "content": case.message},
                persist="none",
                think=settings.think,
            ),
            sink,
        )
        outcome = TrialOutcome(
            reason=done.reason,
            reply=done.reply,
            steps=stream.steps,
            tool_calls=[
                ToolCallRecord(
                    name=e.name,
                    args=e.args,
                    is_error=e.result.is_error,
                    exit_code=e.result.exit_code,
                    output=e.result.output,
                )
                for e in tool_events
            ],
        )
    finally:
        await asyncio.to_thread(shutil.rmtree, root, ignore_errors=True)
    return TrialResult(case, trial, done, outcome, grade(case.graders, outcome))
