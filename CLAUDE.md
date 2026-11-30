# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Install (all extras = local TTS engines kokoro / melotts + Langfuse observability)
uv sync --all-extras

# Run the Textual TUI
uv run python app.py

# Lint
uv run ruff check .
uv run ruff format .

# Run tests (tests/test_tui_smoke.py drives the real ChatApp headless via run_test() + Pilot)
uv run pytest tests/

# Typecheck the eval harness (CI runs this too)
uv run pyright evals

# Run an eval experiment (writes evals/results/<model>-<time>.jsonl)
uv run python -m evals run --model qwen3.5:4b [--repeat 3]

# Compare each model's latest experiment (same dataset hash only) → prints + writes docs/eval/results.md
uv run python -m evals report

# Start SearXNG + Valkey (default)
docker compose up -d

# Start all services (TTS + DB included)
docker compose --profile tts --profile db up -d
```

## Reference docs

- `docs/configuration.md`: read before changing agent `config.json` fields, system-prompt template variables, TTS settings, env vars / `.kai/config.json`, MCP server config, or SearXNG.
- `docs/usage.md`: user-facing slash commands, `!` bash, file tree, key bindings.
- `docs/tui.md`: read before changing `app.py`, `widgets/` or `mixins/`: layout, widget roles, slash-command table, reactive state and `mark_busy`, streaming render, `/cls` / `/resume` archive lifecycle, clipboard, paste.
- Logs: `.kai/agent_tui.log` (loguru); `.kai/tool_calls.log` when `DEBUG_TOOLS=1`.

## Architecture

Single entry point (`app.py`) on top of a UI-independent core:

```
app.py              → Textual TUI; ChatApp composes all mixins
core/
  agent.py          → Agent class: history, system prompt, model switch, tool schemas, commit
  turn.py           → run_turn: the tool-call loop as typed events (ThinkingDone / Token / ToolEvent / Done …)
  model_stream.py   → ModelStream seam: CancelToken, Delta, ToolCall, Usage, AssistantStep, make_model_stream
  agent_factory.py  → /create-agent, /load-agent, /list-agents logic (AI-based agent design)
  agent_registry.py → AgentRegistry: sole owner of main agent + agent tabs (tab ids, active agent, name lookup, MCP distribution); ChatApp.agent = agents.active
  backends.py       → OllamaStream / OpenAICompatStream adapters (wire format, lazy SDK clients, Langfuse generation)
  app_state.py      → ChatApp state dataclasses (InputState, SessionState, UIState, TabState) + AgentView display snapshot; agent tabs live in AgentRegistry, not here
  session_store.py  → SessionStore: /cls, /resume, session naming, archive list/rename/delete (disk-only state)
  tools/            → built-in tools: web.py (web_search / fetch_urls), bash.py (bash_exec), dify.py (RAG), dispatch.py (run_tool)
  models.py         → ModelProfile dataclass + REGISTRY
  config.py         → all env-var constants (loaded once at import)
  config_registry.py → single source of truth for every configurable key
  mcp_client.py     → MCP server lifecycle + tool dispatch
  tts.py            → TTS engine abstraction (edge-tts, melotts, kokoro-api, kokoro-onnx)
  tool_log.py       → tool call debug log (append to .kai/tool_calls.log, only when DEBUG_TOOLS=1)
mixins/             → ChatApp behaviour split into focused mixins (all inherit _MixinBase = ChatApp)
  agents.py         → AgentsMixin: /create-agent, /load-agent, /list-agents, /reload-agent, /delete-agent
  app_tools.py      → AppToolsMixin: 22 AI-callable app tools (load/create/delete agent, model switch, TTS, MCP…)
  bash.py           → BashMixin: ! command execution
  commands.py       → CommandsMixin: every slash-command handler (`@slash`) + `run_slash` dispatch
  mcp.py            → MCPMixin: /mcp-list, /mcp-reload, /mcp-add, /mcp-del
  session.py        → SessionMixin: /cd, /compact, /cls, /resume, /model, /rename, /nickname, /reload-config, /init-config
  streaming.py      → StreamingMixin: _send worker, _turn_sink (shared by all turn consumers), TTS playback (run_in_executor thread)
evals/              → eval harness（UI-independent like core/; evals/ruff.toml bans Textual / widgets / mixins）
  cli.py            → `python -m evals run|report`; `main(argv, …)` with an injected `model_factory` is the only test seam
  records.py        → experiment JSONL format (ExperimentHeader / TrialRecord); `run` writes and `report` reads only through these
  harness.py        → run_trial: fresh Agent(cwd=sandbox, skills=False) + run_turn(persist="none"); EvalSettings pins max_tool_calls / num_ctx / think
  dataset.py        → dataset YAML schema (pydantic) + fixture lookup (evals/fixtures/<name>/)
  report.py         → `report`: latest experiment per model → Markdown 比較表; excludes other dataset hashes with a warning
  graders.py        → program graders (reason / expect_tools / forbid_tools / no_tool_errors / max_steps); Pass = all declared graders pass
  dataset.yaml      → the dataset; results go to evals/results/ (gitignored)
widgets/
  input.py          → HistoryInput, ChatAutoComplete, PromptSpinner (border_title spinner)
  center_tabs.py    → CenterTabs(TabbedContent): file tabs, close (unsaved confirm, “×” click), move, messages_for(tab_id) → ChatLog; calls before_close(tab_id) synchronously, posts ActiveChanged
  chat_log.py       → ChatLog(VerticalScroll): one tab's message stream (add_user / add_inbox / add_notice / add_error / add_output / render_history); start_reply → ReplySink renders turn events; format_stats, error_text
  prompt_bar.py     → PromptBar: input row (📎 + HistoryInput + autocomplete); owns prompt history, posts PromptBar.Submitted
  slash.py          → slash command table (SlashCommand, @slash); single source for dispatch / autocomplete / palette
  tree.py           → RightClickTree, TreeContextMenu, FileTree
  sidebar.py        → ResizeHandle, Sidebar
  chat.py           → ImageBubble, FileViewer, CopyButton, CapBar, AIMessage
  commands.py       → ChatCommands (command palette provider)
  agents_screen.py  → AgentsScreen ModalScreen (DataTable agent selector)
  mcp_list.py       → MCPListScreen ModalScreen (MCP server / tool listing)
  resume.py         → ResumeScreen ModalScreen (session archive browser + rename)
  config_screen.py  → ConfigScreen ModalScreen (runtime config viewer + interactive export)
  utils.py          → shared TUI utilities: _copy_to_clipboard, file icons, _line_height, _wrap_box_drawing
```

`core/` must not import `widgets/` or Textual (`core/ruff.toml` bans them). `widgets/` may import `core/`. Both layers use relative imports internally.

## Agent (`core/agent.py`)

### Turn (`core/turn.py`)

`run_turn(agent, TurnRequest(user_msg, persist, think), sink, cancel) -> Done` runs one turn:

1. Takes `agent.turn_lock` and `agent.turn_scope()` (a mid-turn `switch_model` applies after the turn); `agent.prepare_turn()` rebuilds the system prompt
2. Each step calls `agent.model_stream.step(...)`; tool calls run concurrently, results go back as `tool` messages
3. Events go to `sink`: `ThinkingStarted` / `ThinkingDone`, `Token` (text already stripped of `<next>`), `StepReset`, `ToolEvent`, `Compacting` / `Compacted`, then exactly one `Done(reason, reply, stats, prediction, error, new_messages)`; a reply that is empty after stripping `<next>` ends as `empty` and is not committed
4. History is committed once at the end (`persist`: `all` / `reply_only` / `none`); errors and cancels leave it untouched
5. Model/backend errors never raise — they become `Done(reason="error", error=TurnError(kind))`, kind `overflow` / `timeout` / `quota` / `other`; overflow triggers one compact + retry of the same message, continuing from the tool steps already done (tools are not re-run). An empty reply whose prompt hit `num_ctx` (Ollama truncates silently instead of erroring) also ends as `overflow`, without compacting
6. Bad tool-argument JSON is returned to the model as an error `ToolResult`; `MAX_TOOL_CALLS` ends with `Done(tool_limit)`
7. Cancel during tool execution waits for the batch, still emits its `ToolEvent`s, then ends with `Done(cancelled)`

Backend differences live behind the `ModelStream` seam (`core/model_stream.py`); the turn uses a neutral message format and adapters in `core/backends.py` convert it to wire format. Tests swap in `tests/fake_model.py::FakeModel` via `agent.model_stream = FakeModel([...])`.

UI consumers (`_send`, `_dispatch_to_agent`, `_trigger_greeting`) call `run_turn` with the same sink, `StreamingMixin._turn_sink(log, agent, spinner)`: `ChatLog.start_reply` draws it, the wrapper refreshes file tree / git. Consumers only add what is theirs (TTS and prediction in `_send`, inbox bubble and error toast in dispatch). Each turn's `CancelToken` is registered with `mark_busy(tab_id, cancel)` / `unmark_busy(tab_id, cancel)`; Esc calls `cancel_turns(active_tab)`. `/ask` uses `persist="none"` and `/save` calls `await agent.commit(done.new_messages)`. Call `mark_busy` immediately before the `try` whose `finally` unmarks it (`tests/test_conventions.py` enforces this, and that every `classes=` name has a style).

### History

`HISTORY_FILE = Path(".kai/history.json")` — relative to cwd at runtime. Each project directory has its own history. Archives go to `.kai/.history/` (gitignored).

### history vs messages distinction

| | `self.history` | `messages` (current turn) |
|---|---|---|
| Content | user + assistant final replies | includes tool_calls + tool_results |
| Persisted | written to history.json | exists only during run_turn() |
| Next turn | rebuilt via `_trim_history()` | discarded |

### Adding a new model

Add one entry to `REGISTRY` in `core/models.py`. `get_profile()` returns a `dataclasses.replace()` copy to avoid mutating REGISTRY. `NUM_CTX` in `.env` overrides all profiles at runtime.

### Adding a new tool

1. Define the Ollama tool schema (like `SEARCH_TOOL` in `core/tools/web.py`)
2. Implement `async def my_tool(...) -> str`
3. Register in `Agent.tools_map` in `core/agent.py`
4. Add the schema in `Agent.tool_schemas()`

## Conventions

See `CONVENTIONS.md` for the full style guide. Key points:
- All code comments, log messages, UI text, and error messages use **Traditional Chinese** (繁體中文). Avoid PRC variants: 「專案」not「項目」, 「程式碼」not「代碼」, 「函式」not「函數」.
- All public functions and methods require type hints including return type.
- I/O operations are `async def`; blocking calls go through `asyncio.to_thread()`.
- Pure data structures use `@dataclass`; cross-boundary inputs use `pydantic.BaseModel`.

## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues (`duncan-wen/kai`), managed via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-role vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` + `docs/adr/` at the repo root (created lazily). See `docs/agents/domain.md`.
