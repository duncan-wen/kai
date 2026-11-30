"""evals：透過 `main(argv)` 跑 experiment，模型換成 FakeModel，不打真模型、不需網路。"""

import json
import textwrap
from pathlib import Path
from typing import Callable

from evals.cli import main
from tests.fake_model import FakeModel, Scripted, reply, tool_step

MODEL = "qwen3.5:4b"


def write_dataset(tmp_path: Path, cases_yaml: str) -> Path:
    path = tmp_path / "data" / "dataset.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(cases_yaml), encoding="utf-8")
    return path


def add_fixture(dataset: Path, name: str, files: dict[str, str]) -> None:
    root = dataset.parent / "fixtures" / name
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


ONE_CASE = """
cases:
  - id: hello
    category: tool
    message: 說聲嗨
    graders:
      reason: complete
"""


def scripted(*steps: Scripted) -> Callable[[str], FakeModel]:
    """每個 trial 拿到一份新的同腳本 FakeModel。"""
    return lambda _model: FakeModel(list(steps))


def run(
    tmp_path: Path,
    dataset: Path,
    factory: Callable[[str], FakeModel],
    *extra: str,
) -> tuple[dict, list[dict]]:
    out = tmp_path / "out"
    code = main(
        ["run", "--model", MODEL, *extra],
        model_factory=factory,
        out_dir=out,
        dataset=dataset,
    )
    assert code == 0
    [path] = list(out.glob("*.jsonl"))
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    return lines[0], lines[1:]


def test_repeat_writes_one_trial_line_per_case_and_trial(tmp_path):
    dataset = write_dataset(
        tmp_path,
        """
        cases:
          - id: a
            category: tool
            message: 嗨
            graders: {reason: complete}
          - id: b
            category: tool
            message: 你好
            graders: {reason: complete}
        """,
    )

    header, trials = run(tmp_path, dataset, scripted(reply("嗨")), "--repeat", "2")

    assert header["repeat"] == 2
    assert sorted((t["case_id"], t["trial"]) for t in trials) == [
        ("a", 0),
        ("a", 1),
        ("b", 0),
        ("b", 1),
    ]
    assert all(t["reply"] == "嗨" and t["pass"] for t in trials)


def test_repeat_defaults_to_three(tmp_path):
    dataset = write_dataset(tmp_path, ONE_CASE)

    header, trials = run(tmp_path, dataset, scripted(reply("嗨")))

    assert header["repeat"] == 3
    assert len(trials) == 3


def one_case(tmp_path: Path, graders: str, fixture: str = "") -> Path:
    return write_dataset(
        tmp_path,
        f"""
        cases:
          - id: c
            category: tool
            message: 列出 Python 檔
            {fixture}
            graders: {graders}
        """,
    )


def only_trial(tmp_path: Path, dataset: Path, *steps: Scripted) -> dict:
    _, trials = run(tmp_path, dataset, scripted(*steps), "--repeat", "1")
    [trial] = trials
    return trial


LS = tool_step(("bash_exec", {"command": "ls *.py"}))


def test_reason_grader_fails_when_turn_ends_otherwise(tmp_path):
    dataset = one_case(tmp_path, "{reason: complete}")

    trial = only_trial(tmp_path, dataset, reply("<next>還有嗎</next>"))

    assert trial["reason"] == "empty"
    assert trial["scores"] == {"reason": False}
    assert trial["pass"] is False


def test_expect_tools_passes_when_name_and_arg_regex_match(tmp_path):
    dataset = one_case(
        tmp_path, "{expect_tools: [{name: bash_exec, args: {command: '\\.py'}}]}"
    )

    trial = only_trial(tmp_path, dataset, LS, reply("好"))

    assert trial["scores"] == {"expect_tools": True}
    assert trial["tool_calls"][0]["name"] == "bash_exec"
    assert trial["pass"] is True


def test_expect_tools_fails_when_arg_regex_does_not_match(tmp_path):
    dataset = one_case(
        tmp_path, "{expect_tools: [{name: bash_exec, args: {command: 'find'}}]}"
    )

    trial = only_trial(tmp_path, dataset, LS, reply("好"))

    assert trial["scores"] == {"expect_tools": False}


def test_expect_tools_fails_when_tool_not_called(tmp_path):
    dataset = one_case(tmp_path, "{expect_tools: [{name: bash_exec}]}")

    trial = only_trial(tmp_path, dataset, reply("我猜有 a.py"))

    assert trial["scores"] == {"expect_tools": False}


def test_forbid_tools_fails_only_when_forbidden_tool_called(tmp_path):
    dataset = one_case(tmp_path, "{forbid_tools: [web_search]}")
    search = tool_step(("web_search", {"query": "x"}))

    clean = only_trial(tmp_path / "1", dataset, LS, reply("好"))
    dirty = only_trial(tmp_path / "2", dataset, search, reply("好"))

    assert clean["scores"] == {"forbid_tools": True}
    assert dirty["scores"] == {"forbid_tools": False}


def test_no_tool_errors_fails_when_a_tool_result_is_error(tmp_path):
    dataset = one_case(tmp_path, "{no_tool_errors: true}", "fixture: py")
    add_fixture(dataset, "py", {"a.py": ""})
    bad_json = tool_step(("bash_exec", "{不是 JSON"))

    ok = only_trial(tmp_path / "1", dataset, LS, reply("好"))
    bad = only_trial(tmp_path / "2", dataset, bad_json, reply("好"))

    assert ok["tool_calls"][0]["output"] == "a.py"
    assert ok["scores"] == {"no_tool_errors": True}
    assert bad["tool_calls"][0]["is_error"] is True
    assert bad["scores"] == {"no_tool_errors": False}


def test_max_steps_counts_model_calls(tmp_path):
    dataset = one_case(tmp_path, "{max_steps: 2}")

    two = only_trial(tmp_path / "1", dataset, LS, reply("好"))
    three = only_trial(tmp_path / "2", dataset, LS, LS, reply("好"))

    assert (two["steps"], two["scores"]) == (2, {"max_steps": True})
    assert (three["steps"], three["scores"]) == (3, {"max_steps": False})


def test_pass_requires_every_declared_grader(tmp_path):
    dataset = one_case(
        tmp_path,
        "{reason: complete, expect_tools: [{name: bash_exec}], max_steps: 1}",
    )

    trial = only_trial(tmp_path, dataset, LS, reply("好"))

    assert trial["scores"] == {
        "reason": True,
        "expect_tools": True,
        "max_steps": False,
    }
    assert trial["pass"] is False


def test_each_trial_gets_its_own_fixture_copy_deleted_afterwards(tmp_path):
    dataset = one_case(tmp_path, "{reason: complete}", "fixture: py")
    add_fixture(dataset, "py", {"a.py": "print(1)", "sub/b.py": ""})
    leave_mark = tool_step(("bash_exec", {"command": "ls; touch mark; pwd"}))

    _, trials = run(tmp_path, dataset, scripted(leave_mark, reply("好")))

    outputs = [t["tool_calls"][0]["output"].splitlines() for t in trials]
    sandboxes = [Path(out[-1]) for out in outputs]
    # ls 在 touch 之前：看不到別的 trial 留下的 mark
    assert all(out[:-1] == ["a.py", "sub"] for out in outputs)
    assert len(set(sandboxes)) == 3
    assert not any(p.exists() for p in sandboxes)
    assert not (dataset.parent / "fixtures" / "py" / "mark").exists()


def test_header_records_model_settings_dataset_and_git(tmp_path):
    dataset = write_dataset(tmp_path, ONE_CASE)

    header, _ = run(tmp_path, dataset, scripted(reply("嗨")), "--repeat", "2")

    assert header["kind"] == "header"
    assert header["model"] == MODEL
    assert header["profile"]["name"] == MODEL
    assert header["profile"]["num_ctx"] == 16384
    # qwen3.5:4b 的 profile 預設；max_tool_calls 由 eval 釘住
    assert header["settings"] == {
        "max_tool_calls": 15,
        "num_ctx": 16384,
        "think": True,
    }
    assert header["repeat"] == 2
    assert header["dataset"]["cases"] == 1
    assert len(header["dataset"]["hash"]) == 64
    assert len(header["git"]["sha"]) == 40
    assert isinstance(header["git"]["dirty"], bool)
    assert header["started_at"]


def test_settings_ignore_local_overrides(tmp_path, monkeypatch):
    monkeypatch.setattr("core.config.MAX_TOOL_CALLS", 40)
    monkeypatch.setattr("core.config.NUM_CTX", 2048)
    dataset = one_case(tmp_path, "{reason: tool_limit}")
    seen: list[tuple[int, int]] = []

    def factory(_model: str) -> FakeModel:
        import core.config as cfg

        seen.append((cfg.MAX_TOOL_CALLS, cfg.NUM_CTX))
        return FakeModel([LS] * 16)

    header, [trial] = run(tmp_path, dataset, factory, "--repeat", "1")

    assert seen == [(15, 16384)]
    assert trial["reason"] == "tool_limit"
    assert header["settings"]["max_tool_calls"] == 15
    import core.config as cfg

    assert (cfg.MAX_TOOL_CALLS, cfg.NUM_CTX) == (40, 2048)  # 跑完還原


def dataset_hash_of(tmp_path: Path, dataset: Path) -> str:
    header, _ = run(tmp_path, dataset, scripted(reply("嗨")), "--repeat", "1")
    return header["dataset"]["hash"]


def test_dataset_hash_changes_with_yaml_and_fixture_content(tmp_path):
    dataset = one_case(tmp_path, "{reason: complete}", "fixture: py")
    add_fixture(dataset, "py", {"a.py": "1"})

    base = dataset_hash_of(tmp_path / "1", dataset)
    same = dataset_hash_of(tmp_path / "2", dataset)
    add_fixture(dataset, "py", {"a.py": "2"})
    fixture_changed = dataset_hash_of(tmp_path / "3", dataset)
    dataset.write_text(dataset.read_text().replace("列出", "找出"), encoding="utf-8")
    yaml_changed = dataset_hash_of(tmp_path / "4", dataset)

    assert base == same
    assert len({base, fixture_changed, yaml_changed}) == 3


def test_unknown_model_is_rejected(tmp_path):
    dataset = write_dataset(tmp_path, ONE_CASE)

    code = main(
        ["run", "--model", "no-such-model"],
        model_factory=scripted(reply("嗨")),
        out_dir=tmp_path / "out",
        dataset=dataset,
    )

    assert code == 2
    assert not (tmp_path / "out").exists()


def test_evals_does_not_import_textual():
    import subprocess
    import sys

    # 另開 process：測試 session 裡別的測試早就 import 過 Textual
    code = (
        "import sys, evals.cli  # noqa\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in ('textual', 'widgets', 'mixins')]\n"
        "assert not bad, bad"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_finished_trials_are_kept_when_a_later_trial_crashes(tmp_path):
    dataset = write_dataset(tmp_path, ONE_CASE)
    calls: list[str] = []

    def factory(model: str) -> FakeModel:
        calls.append(model)
        if len(calls) == 2:
            raise RuntimeError("基礎設施壞了")
        return FakeModel([reply("嗨")])

    out = tmp_path / "out"
    try:
        main(
            ["run", "--model", MODEL],
            model_factory=factory,
            out_dir=out,
            dataset=dataset,
        )
    except RuntimeError:
        pass
    [path] = list(out.glob("*.jsonl"))
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]

    assert [x["kind"] for x in lines] == ["header", "trial"]


def test_reason_grader_rejects_unknown_reason(tmp_path):
    dataset = one_case(tmp_path, "{reason: compelte}")

    code = main(
        ["run", "--model", MODEL],
        model_factory=scripted(reply("嗨")),
        out_dir=tmp_path / "out",
        dataset=dataset,
    )

    assert code == 2


def test_header_records_env_derived_settings(tmp_path, monkeypatch):
    monkeypatch.setattr("core.config.TEMPERATURE", 0.3)
    dataset = write_dataset(tmp_path, ONE_CASE)

    header, _ = run(tmp_path, dataset, scripted(reply("嗨")), "--repeat", "1")

    assert header["env_settings"]["temperature"] == 0.3
    assert {"top_k", "top_p", "bash_timeout", "username"} <= set(header["env_settings"])


# ── report ───────────────────────────────────────────────────────────────

THREE_CASES = """
cases:
  - id: t1
    category: tool
    message: 嗨
    graders: {reason: complete}
  - id: t2
    category: tool
    message: 你好
    graders: {reason: complete}
  - id: n1
    category: no_tool
    message: 哈囉
    graders: {reason: complete}
"""

PASS = reply("嗨", gen_tokens=10, prompt_tokens=100)
FAIL = reply("<next>還有嗎</next>", gen_tokens=50, prompt_tokens=100)
ERROR = RuntimeError("模型掛了")


def trial_by_trial(*items: Scripted | BaseException) -> Callable[[str], FakeModel]:
    """第 i 個 trial 拿到 items[i]（cases 依序、每題 trial 依序）。"""
    queue = list(items)
    return lambda _model: FakeModel([queue.pop(0)])


def run_model(
    tmp_path: Path,
    dataset: Path,
    model: str,
    factory: Callable[[str], FakeModel],
    repeat: int = 3,
) -> None:
    code = main(
        ["run", "--model", model, "--repeat", str(repeat)],
        model_factory=factory,
        out_dir=tmp_path / "out",
        dataset=dataset,
    )
    assert code == 0


def report(tmp_path: Path, dataset: Path, capsys) -> tuple[dict[str, dict], str]:
    """跑 report，回傳 {模型: {欄名: 儲存格}} 與 stderr；並確認終端機與檔案內容相同。"""
    capsys.readouterr()
    md_path = tmp_path / "docs" / "results.md"
    code = main(
        ["report"], out_dir=tmp_path / "out", dataset=dataset, report_path=md_path
    )
    out, err = capsys.readouterr()
    assert code == 0
    markdown = md_path.read_text(encoding="utf-8")
    assert markdown.strip() in out
    rows = [
        [c.strip() for c in line.strip().strip("|").split("|")]
        for line in markdown.splitlines()
        if line.startswith("|")
    ]
    header, _sep, *body = rows
    return {row[0]: dict(zip(header, row)) for row in body}, err


def test_report_compares_models_side_by_side(tmp_path, capsys):
    dataset = write_dataset(tmp_path, THREE_CASES)
    # t1: P P P；t2: P F E；n1: P P F
    run_model(
        tmp_path,
        dataset,
        "qwen3.5:4b",
        trial_by_trial(PASS, PASS, PASS, PASS, FAIL, ERROR, PASS, PASS, FAIL),
    )
    run_model(tmp_path, dataset, "deepseek-flash", trial_by_trial(*[PASS] * 9))

    table, err = report(tmp_path, dataset, capsys)

    qwen, deepseek = table["qwen3.5:4b"], table["deepseek-flash"]
    assert qwen["成功率"] == "67% (6/9)"
    assert qwen["pass^3"] == "33% (1/3)"
    assert qwen["工具"] == "67% (4/6)"
    assert qwen["不該用工具"] == "67% (2/3)"
    assert qwen["委派路由"] == "—"
    assert qwen["校稿"] == "—"
    # 出錯的 trial 沒有 token 數，不列入平均：(6×110 + 2×150) / 8
    assert qwen["平均 tokens"] == "120"
    assert qwen["錯誤數"] == "1"
    assert deepseek["成功率"] == "100% (9/9)"
    assert deepseek["pass^3"] == "100% (3/3)"
    assert deepseek["平均 tokens"] == "110"
    assert deepseek["錯誤數"] == "0"
    assert err == ""


def test_report_uses_only_the_latest_experiment_per_model(tmp_path, capsys):
    dataset = write_dataset(tmp_path, THREE_CASES)
    run_model(tmp_path, dataset, MODEL, trial_by_trial(*[FAIL] * 3), repeat=1)
    run_model(tmp_path, dataset, MODEL, trial_by_trial(PASS, PASS, FAIL), repeat=1)

    table, _ = report(tmp_path, dataset, capsys)

    assert list(table) == [MODEL]
    assert table[MODEL]["成功率"] == "67% (2/3)"
    assert table[MODEL]["pass^1"] == "67% (2/3)"


def test_report_warns_and_excludes_other_dataset_hash(tmp_path, capsys):
    dataset = write_dataset(tmp_path, THREE_CASES)
    run_model(
        tmp_path, dataset, "deepseek-flash", trial_by_trial(*[PASS] * 3), repeat=1
    )
    dataset.write_text(dataset.read_text().replace("哈囉", "早安"), encoding="utf-8")
    run_model(tmp_path, dataset, MODEL, trial_by_trial(*[PASS] * 3), repeat=1)

    table, err = report(tmp_path, dataset, capsys)

    assert list(table) == [MODEL]
    assert "deepseek-flash" in err and "dataset hash" in err


def test_report_averages_response_time(tmp_path, capsys):
    import time

    dataset = write_dataset(tmp_path, ONE_CASE)
    slow = reply("嗨", on_start=lambda: time.sleep(0.3))
    run_model(tmp_path, dataset, MODEL, trial_by_trial(slow, slow), repeat=2)

    table, _ = report(tmp_path, dataset, capsys)

    seconds = float(table[MODEL]["平均回應時間"].removesuffix("s"))
    assert 0.3 <= seconds < 1.0


def test_report_without_experiments_fails_and_writes_nothing(tmp_path):
    dataset = write_dataset(tmp_path, ONE_CASE)
    md_path = tmp_path / "results.md"

    code = main(
        ["report"], out_dir=tmp_path / "out", dataset=dataset, report_path=md_path
    )

    assert code == 1
    assert not md_path.exists()
