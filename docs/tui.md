# TUI (`app.py`, `widgets/`, `mixins/`)

Textual 介面層的版面、元件職責與寫法規則。`core/` 不得 import 這一層（見 `CLAUDE.md` 的 Architecture）。

## Layout

```
┌─ FileTree ─┬─── CenterTabs ───────────────────┬─ Sidebar ─┐
│ RightClick │  Chat tab  │  file tabs (×)       │ cwd       │
│ Tree       │  messages  │  FileViewer          │ model     │
│            │            │  (syntax highlight)  │ context   │
│            ├────────────┴──────────────────────┤ git       │
│            │  cap-bar (Think / MCP badges)     │ MCP tools │
│            │  PromptBar: 📎 #prompt (History…) │           │
└────────────┴───────────────────────────────────┴───────────┘
```

## Key widgets

| Widget | File | Purpose |
|--------|------|---------|
| `ChatApp` | app.py | root App, composes all mixins, event handlers |
| `PromptBar` | widgets/prompt_bar.py | input row: 📎 attach button + `HistoryInput`; owns Up/Down history (`.kai/.prompt_history`), marker expansion, mouse-debris filter; mounts `ChatAutoComplete` on the screen; posts `PromptBar.Submitted(text)` — `ChatApp.on_prompt_bar_submitted` only dispatches (`!` / `/` / chat) |
| `CenterTabs` | widgets/center_tabs.py | `TabbedContent` subclass: opens / dedups file tabs (`open_file`), adds agent tabs (`add_agent_tab`, id from `AgentRegistry`), closes tabs (`request_close`: `ConfirmCloseScreen` for unsaved files, “×” click), moves tabs (`move_active`), finds a tab's `ChatLog` (`messages_for`); posts `ActiveChanged(tab_id)` (App sets `active_tab` + active agent). Before removing a pane it calls `before_close(tab_id)` synchronously: `ChatApp._forget_tab` cancels the tab's turns and drops an agent tab from the registry, so no agent outlives its `ChatLog` |
| `HistoryInput` | widgets/input.py | single-line input: long-text / multiline paste → marker, Ctrl+Z undo, ghost-text prediction; Up/Down post `HistoryInput.Navigate` to `PromptBar` |
| `ChatAutoComplete` | widgets/input.py | slash command / path autocomplete |
| `FileTree` | widgets/tree.py | lazy-loading dir tree; double-click opens file tab; Ctrl+click / Space multi-select for batch delete; 2s deep fs watcher |
| `RightClickTree` | widgets/tree.py | Tree subclass; intercepts right-click + Ctrl+click; Space/Ctrl+A/Escape key bindings |
| `TreeContextMenu` | widgets/tree.py | ModalScreen right-click menu; shows "刪除選取 (N 項)" when multi-selected |
| `FileViewer` | widgets/chat.py | TextArea with syntax highlighting + WSL-aware Ctrl+C multi-line copy; mtime polling for external change detection; Ctrl+S save, F2 save-as |
| `ChatLog` | widgets/chat_log.py | one tab's message stream (`#messages` for Chat, `msgs-{tab_id}` for agent tabs). Everything shown in a chat goes through its `add_*` / `render_history` methods; a turn draws through `start_reply(agent, debug=, on_phase=)` → `ReplySink` (thinking, 0.1s-throttled bubble, tool cards, notices, stats). Owns the "auto-scroll only when already at the bottom" rule. Don't `mount` into it from mixins |
| `AIMessage` | widgets/chat.py | AI response widget; Static stream-view during streaming, Markdown md-view on final |
| `Sidebar` | widgets/sidebar.py | cwd / model / git status / MCP tools |
| `ResizeHandle` | widgets/sidebar.py | drag-to-resize handle between file tree and center |
| `ChatCommands` | widgets/commands.py | Ctrl+P command palette: clear, switch model |
| `AgentsScreen` | widgets/agents_screen.py | ModalScreen DataTable for /list-agents selection |
| `MCPListScreen` | widgets/mcp_list.py | ModalScreen showing connected MCP servers + tools |
| `ResumeScreen` | widgets/resume.py | ModalScreen session archive browser with inline rename |
| `ConfigScreen` | widgets/config_screen.py | ModalScreen runtime config viewer; Space toggle keys, L→local G→global export |

## Slash commands

The full list is the `@slash(...)` decorators in `mixins/commands.py`; user docs in `docs/usage.md`.

Adding a slash command: write `async def _cmd_xxx(self, arg: str) -> None` in `mixins/commands.py` with `@slash("/xxx", "說明", needs_arg=..., presets=...)`. Prompt submit, autocomplete and the Ctrl+P palette all read the same table; `needs_arg=True` makes the palette fill the prompt instead of running. Dispatch stays in that table: `on_prompt_bar_submitted` has no per-command branches.

Prompt input reaches the App only as `PromptBar.Submitted(text)` (marker already expanded, history already recorded). Don't handle `Input.Submitted` on the App or read `HistoryInput`'s `_multiline_*` fields from outside; to put text into the prompt use `PromptBar.attach(path)` or set `prompt.value`.

Prompt spinner: use `PromptSpinner(prompt, label, visible=...).start()` and `stop()` in `finally`; change `spinner.label` to update the phase text. `stop()` restores the idle title itself. Don't hand-roll `set_interval` tick closures.

## Reactive UI state

State that is drawn on screen lives in `ChatApp` reactives; widgets bind to it in `compose()` via `data_bind` and redraw in their own `watch_*`:

| Reactive | Bound by | Drives |
|----------|----------|--------|
| `debug_tools` | `PromptBar.debug_mark` → `HistoryInput.debug_mark` | prompt idle title / spinner debug mark |
| `think_override` | (`watch_think_override` → `refresh_agent_view`) | thinking on/off |
| `agent_view: AgentView` | `Sidebar.view`, `CapBar.view`; `ChatApp.watch_agent_view` | sidebar model + MCP, cap-bar think/vision, subtitle, prompt placeholder |
| `active_tab` / `busy_jobs` → computed `prompt_locked` | `PromptBar.locked` → `HistoryInput.locked` | prompt `disabled` + `.streaming` class; unlock restores idle title + focus |

`AgentView` (`core/app_state.py`) is a frozen snapshot of the active agent. Agents are mutated in place by core code, so after changing anything it shows (model switch, nickname, tab switch, reload-agent, rename/resume/cd, MCP ready) call `self.refresh_agent_view()` — equal snapshots don't trigger redraws. Don't write to `#sb-model` / `#cap-think` / `sub_title` / prompt `border_title` directly.

Long-running work in a tab (streaming, agent dispatch, greeting, `/create-agent`, `!bash`) wraps itself in `self.mark_busy(tab_id)` … `finally: self.unmark_busy(tab_id)` and gives its `PromptSpinner` `visible=lambda: self.active_tab == tab_id`. Never set `prompt.disabled` or the `streaming` class by hand; tab switches lock/unlock automatically. `busy_jobs` holds one `(tab_id, cancel)` entry per job (a multiset), so overlapping jobs on one tab unlock only when all finish.

## `!` bash commands

Any input starting with `!` runs as a shell command via `/bin/bash -c` (supports brace expansion, `$((expr))`, `[[` etc.).
Special case:
- `!cd <path>` — intercepted, calls `os.chdir` (subprocess `cd` has no effect on parent process)
- After every bash command: file tree and git sidebar auto-refresh

## File tree filesystem watcher

`FileTree._check_external_change` runs every 2 seconds in a background thread (via `run_worker(thread=True)`). It does a deep `os.walk` (skipping `_HIDDEN_DIRS`) comparing all file/dir mtimes. Any external change (VSCode delete, `touch`, etc.) triggers `refresh_tree`. The scan is off the event loop to prevent render glitches.

## FileViewer external change detection

`FileViewer._check_external_change` polls the file's `st_mtime` every 1 second. If changed externally (and not modified locally), it reloads content and shows a toast. `action_save` updates `_mtime` after write to suppress false triggers.

## Streaming rendering

During streaming (`update_content(final=False)`): text is written to a `Static(markup=False)` widget using `RichText(overflow="fold")` — no markdown parsing, O(1) cost regardless of length.

On completion (`update_content(final=True)`): `stream-view` is hidden, `md-view` (Markdown widget) is shown and rendered once. This prevents the slowdown where long responses got progressively slower to render.

## Clickable non-Button widgets

Avoid using `Button` for single-line or inline clickable labels. Textual's `Button` has a `border: tall` default that causes initial layout miscalculation (compositor renders 3-line height before CSS `border: none` takes effect), producing display corruption on first render that only resolves on focus.

Use `Static` with `@on(events.Click, "#widget-id")` instead. Always call `event.stop()` in the handler so the click doesn't bubble on to ancestor click handlers (e.g. `CenterTabs.on_click`, which closes a tab on its “×”). Use `event.widget` to find what was clicked; don't call `screen.get_widget_at` — if a modal was just pushed in the same handler, that screen's compositor is not yet initialized and crashes.

## Markdown rendering fixes

- `MarkdownTableCellContents.with_tooltip` is patched to no-op in `ChatApp.__init__` to prevent Tooltip widgets accumulating on Screen's `_tooltips` layer.
- `_wrap_box_drawing()` in `widgets/utils.py` auto-detects lines with ≥3 box-drawing characters (U+2500–U+257F range) and wraps them in a code fence before Markdown render, preventing word-wrap from destroying ASCII diagrams.

## Directory switching (`_do_cd`)

When changing directory (via `/cd` or `!cd`):
1. Save current `history.json` to old cwd
2. `os.chdir(target)`
3. `agent.reset_history()` — clears and reloads from new cwd's `history.json`
4. Clears chat UI
5. Refreshes file tree and sidebar

## Session history (`/cls` and `/resume`)

All archive lifecycle lives in `core/session_store.py` (`SessionStore(history_file)`); mixins and `ResumeScreen` only notify and re-render. Terms (Session, Archive, Resumed session) are defined in `GLOSSARY.md`; UI text uses the noun "archive" and the verb「封存」, not「歸檔」. State is disk-only, next to each history file (main and every agent tab are independent): `.history/history_<ts>[_N].json`, `.names.json`, `.current_name`, `.resumed_from`, `.session_id` (persistent observability ID of the current session), `.session_ids.json` (archive → session ID, restored on `/resume`). Don't mirror it in UI state.

`/cls` → `close()`: archives `history.json` to `.history/history_YYYYMMDD_HHMMSS[_N].json`; a resumed session with no new messages is discarded instead of re-archived. A resumed session whose source archive no longer exists is treated as a normal session (archived, never silently deleted).

`/resume` → `resume(archive)`: closes the current session first (auto-archive if it has new messages), then copies the archive in and marks it resumed. Any non-ephemeral new message — typed by the user (`_send`), saved via `/save`, or dispatched from another agent (`_dispatch_to_agent`) — must call `mark_active()`, which ends the resumed state and carries the archive's name over.

`ResumeScreen` lists archives (timestamp, name, message count, last user message) with inline rename / delete via the same module.

## Multiline paste (`HistoryInput`)

When pasting multiline text into the prompt:
- Intercepts in `on_paste`; shows compact `[N 行] preview…` marker in input
- If pasted from `FileViewer` copy, auto-wraps with ` ```lang filename:lines` context
- On submit, `PromptBar` calls `HistoryInput.take_submission()`, which replaces the marker with the full content while preserving any surrounding typed text

## Clipboard (WSL)

`_copy_to_clipboard()` in `widgets/utils.py` tries `xclip` first, then `clip.exe` with UTF-16-LE + BOM (`\xff\xfe`). BOM is required for `clip.exe` to treat input as Unicode; without it CJK characters become mojibake. All `subprocess.run` clipboard calls have `timeout=3` to prevent blocking app shutdown.
