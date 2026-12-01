"""Agent 指定工作目錄（cwd）：{CWD}、notes 根目錄、bash_exec 都跟著它走，不動 process cwd。"""

import asyncio
import os
from pathlib import Path

from core.agent import Agent
from core.turn import Done, ToolEvent, TurnRequest, run_turn
from tests.fake_model import FakeModel, reply, tool_step


def make(tmp_path: Path, cwd: Path | None = None, **kw) -> Agent:
    return Agent(
        model="qwen3.5:4b", history_file=tmp_path / "history.json", cwd=cwd, **kw
    )


async def _turn(agent: Agent, script: list) -> tuple[Done, list]:
    agent.model_stream = FakeModel(script)
    events: list = []

    async def sink(ev: object) -> None:
        events.append(ev)

    done = await run_turn(
        agent,
        TurnRequest({"role": "user", "content": "跑"}, persist="none"),
        sink,
        None,
    )
    return done, events


def sent_system_prompt(agent: Agent) -> str:
    """跑一個 turn，回傳模型實際收到的 system prompt。"""
    asyncio.run(_turn(agent, [reply("好")]))
    fake = agent.model_stream
    assert isinstance(fake, FakeModel)
    return fake.calls[0].messages[0]["content"]


def sandbox_with_notes(tmp_path: Path) -> Path:
    work = tmp_path / "sandbox"
    (work / ".kai").mkdir(parents=True)
    (work / ".kai" / "notes.md").write_text("沙箱專屬記憶", encoding="utf-8")
    return work


def test_custom_prompt_cwd_placeholder_shows_agent_cwd(tmp_path):
    work = tmp_path / "sandbox"
    work.mkdir()
    agent = make(tmp_path, cwd=work, system_prompt="你在 {CWD} 工作")

    prompt = sent_system_prompt(agent)

    assert f"你在 {work} 工作" in prompt
    assert os.getcwd() not in prompt


def test_notes_root_follows_agent_cwd(tmp_path):
    agent = make(tmp_path, cwd=sandbox_with_notes(tmp_path))

    assert "沙箱專屬記憶" in sent_system_prompt(agent)


def test_notes_root_follows_agent_cwd_with_custom_prompt(tmp_path):
    agent = make(tmp_path, cwd=sandbox_with_notes(tmp_path), system_prompt="hi")

    assert "沙箱專屬記憶" in sent_system_prompt(agent)


async def _bash_turn(agent: Agent, command: str) -> tuple[Done, list[ToolEvent]]:
    done, events = await _turn(
        agent, [tool_step(("bash_exec", {"command": command})), reply("完成")]
    )
    return done, [e for e in events if isinstance(e, ToolEvent)]


def test_bash_exec_runs_in_agent_cwd_without_touching_process_cwd(tmp_path):
    work = tmp_path / "sandbox"
    work.mkdir()
    before = os.getcwd()
    agent = make(tmp_path, cwd=work)

    done, tools = asyncio.run(_bash_turn(agent, "pwd"))

    assert done.reason == "complete"
    assert tools[0].result.output == str(work)
    assert os.getcwd() == before


def test_concurrent_agents_bash_stay_in_their_own_cwd(tmp_path):
    a_dir, b_dir = tmp_path / "a", tmp_path / "b"
    a_dir.mkdir()
    b_dir.mkdir()
    a = make(tmp_path, cwd=a_dir)
    b = make(tmp_path, cwd=b_dir)
    cmd = "touch mine && sleep 0.2 && pwd && ls"

    async def both() -> tuple[tuple[Done, list[ToolEvent]], ...]:
        return await asyncio.gather(_bash_turn(a, cmd), _bash_turn(b, cmd))

    (_, a_tools), (_, b_tools) = asyncio.run(both())

    assert a_tools[0].result.output == f"{a_dir}\nmine"
    assert b_tools[0].result.output == f"{b_dir}\nmine"


def test_without_cwd_agent_follows_process_cwd(tmp_path, monkeypatch):
    work = tmp_path / "proc"
    work.mkdir()
    agent = make(tmp_path, system_prompt="在 {CWD}")
    monkeypatch.chdir(work)

    _, tools = asyncio.run(_bash_turn(agent, "pwd"))

    fake = agent.model_stream
    assert isinstance(fake, FakeModel)
    sent_system = fake.calls[0].messages[0]["content"]
    assert f"在 {work}" in sent_system
    assert tools[0].result.output == str(work)


def _skill_dir(base: Path) -> None:
    d = base / "demo-skill"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: 示範技能\n---\n# 步驟\n", encoding="utf-8"
    )


def test_skills_disabled_agent_hides_skill_index_and_tools(tmp_path, monkeypatch):
    import core.skills as skills

    _skill_dir(tmp_path / "skills")
    monkeypatch.setattr(skills, "local_skills_dir", lambda: tmp_path / "skills")
    on = make(tmp_path)
    off = make(tmp_path, skills=False)

    assert "demo-skill" in sent_system_prompt(on)
    assert "demo-skill" not in sent_system_prompt(off)
    names = {t["function"]["name"] for t in off.tool_schemas()}
    assert "use_skill" not in names and "list_skills" not in names
    assert "use_skill" not in off.tools_map
