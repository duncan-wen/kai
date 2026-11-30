import asyncio
import json
import os
import re
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

from loguru import logger

from . import config as _cfg
from .backends import openai_client
from .config import (
    HISTORY_FILE,
    HISTORY_KEEP,
    get_nickname,
)
from .skills import discover_skills, skills_index_text
from .models import REGISTRY, ModelProfile, get_profile
from .model_stream import ModelStream, make_model_stream
from .langfuse_client import generation
from .tools import (
    BASH_TOOL,
    DIFY_RETRIEVE_TOOL,
    FETCH_URLS_TOOL,
    LIST_SKILLS_TOOL,
    OPEN_AGENT_TOOL,
    SEARCH_TOOL,
    ToolResult,
    USE_SKILL_TOOL,
    bash_exec,
    dify_retrieve,
    fetch_urls,
    list_skills,
    use_skill,
    web_search,
)

try:
    from .mcp_client import MCPClient
except ImportError:
    MCPClient = None  # type: ignore

if TYPE_CHECKING:
    from .agent_factory import AgentDefinition


# /compact 未設 COMPACT_MODEL 時的預設模型；必須是 REGISTRY 內的現行名稱
# （DeepSeek 曾把 deepseek-v4-flash 更名為 deepseek-flash，寫死舊名會讓 /compact 失敗）
COMPACT_FALLBACK_DEEPSEEK = "deepseek-flash"
COMPACT_FALLBACK_GEMINI = "gemini-2.5-flash"


class Agent:
    def __init__(
        self,
        model: str,
        history_file: "Path | None" = None,
        agent_dir: "Path | None" = None,
        system_prompt: str | None = None,
        cwd: "Path | None" = None,
        skills: bool = True,
    ):
        self.profile: ModelProfile = get_profile(model)
        self.history: list[dict] = []
        # 工具對映表：新工具只需在這裡登記
        self.tools_map: dict = {
            "web_search": web_search,
            "fetch_urls": fetch_urls,
            "bash_exec": self._bash_in_work_dir,
            "dify_retrieve": dify_retrieve,
        }
        # skills：False 時不掃 skill 目錄（eval 用，避免本機 skills 改變 system prompt 與工具清單）
        self._skills_enabled: bool = skills
        if skills:
            self.tools_map["use_skill"] = use_skill
            self.tools_map["list_skills"] = list_skills
        self.datasets: list[
            str
        ] = []  # 此 agent 可查的 Dify KB ID 清單（空 = 不啟用 RAG）
        self._dify_table: str = ""  # fetch_dify_datasets
        self.turn_lock: asyncio.Lock = asyncio.Lock()  # 同一個 agent 的 turn 依序執行
        # app-level tools（由 ChatApp._inject_app_tools 注入，只有 main agent 有）
        self.extra_tools: list[dict] = []
        self.extra_tools_map: dict = {}
        self.extra_tools_note: str = ""  # app tools 使用規則，由 _inject_app_tools 設定
        if _cfg.NUM_CTX:
            self.profile.num_ctx = _cfg.NUM_CTX
        self.model_stream: ModelStream = make_model_stream(self.profile)
        self.mcp_client: "MCPClient | None" = None
        self.mcp_context: str = ""
        self.tts_config: dict | None = (
            None  # 由 apply_definition 設定；None 表示不啟用 TTS
        )
        self.nickname: str | None = (
            None  # agent tab 的顯示暱稱；不寫 os.environ 以免污染 main agent
        )
        self.mcp_enabled: bool = True  # definition 的 mcp_servers 設為 {} 時為 False
        self._in_turn: bool = False  # turn 執行中（見 turn_scope）
        self._pending_model: str | None = None  # turn 中途要求換的模型，turn 結束後生效
        # agent 專屬目錄（存 history.json / notes.md；None 表示用 work_dir/.kai）
        self._agent_dir: "Path | None" = agent_dir
        # 工作目錄：None 表示跟著 process cwd（TUI 的 /cd 會改它）；
        # 指定時 {CWD}、notes 根目錄、bash_exec 都用它，不動 process cwd（eval 並行 trial 用）
        self._cwd: "Path | None" = Path(cwd).resolve() if cwd else None
        self._history_file: Path = history_file or HISTORY_FILE
        # 固定 system prompt（agent factory 建立的 agent 用此代替通用重建邏輯）
        self._custom_system_prompt: str | None = system_prompt
        self.history_keep: int = HISTORY_KEEP
        self._rebuild_system_prompt()
        self._load_history()

    def _resolve_prompt(self, prompt: str, base_dir: Path) -> str:
        """展開 prompt 中的模板變數與 {{include:file}} 指令。
        {AGENT_DIR} → agent 目錄絕對路徑
        {CWD}       → 目前工作目錄
        {DATE}      → 今天日期 YYYY-MM-DD
        {{include:filename}} → 載入 base_dir/filename 的文字內容
        """
        agent_dir_str = str(base_dir.resolve())
        now = datetime.now().strftime("%Y-%m-%d")

        def _do_include(m: re.Match) -> str:
            fname = m.group(1).strip()
            fpath = base_dir / fname
            try:
                return fpath.read_text(encoding="utf-8")
            except Exception:
                return f"[include not found: {fname}]"

        # include 先展開，被包含檔裡的 {AGENT_DIR}/{DATE} 等變數才能被接下來的 replace 處理到
        result = re.sub(r"\{\{include:([^}]+)\}\}", _do_include, prompt)
        result = result.replace("{AGENT_DIR}", agent_dir_str)
        result = result.replace("{CWD}", str(self.work_dir))
        result = result.replace("{DATE}", now)
        result = result.replace("{DIFY_DATASETS}", self._dify_table)
        return result

    def _rebuild_system_prompt(self):
        """重建 history[0] system message（日期、cwd、MCP context 每次都可能變）。
        若有 _custom_system_prompt（agent factory 建立的 agent），直接使用，不走通用邏輯。
        """
        skills_idx = skills_index_text() if self._skills_enabled else ""
        if self._custom_system_prompt is not None:
            notes_root = self._notes_root
            notes_path = notes_root / "notes.md"
            notes = (
                notes_path.read_text(encoding="utf-8").strip()
                if notes_path.exists()
                else ""
            )
            now = datetime.now().strftime("%Y-%m-%d")
            date_line = f"目前時間是 {now}（台灣時區 UTC+8）。使用者的名字是 {_cfg.USERNAME}。\n\n"
            content = date_line + self._resolve_prompt(
                self._custom_system_prompt, notes_root
            )
            if notes:
                content += f"\n\n## 📝 專案記憶\n{notes}\n\n以上規則必須嚴格遵守。"
            if skills_idx:
                content += f"\n\n## 🧩 可用技能（Skills）\n{skills_idx}"
            if self.extra_tools_note:
                content += self.extra_tools_note
            msg = {"role": "system", "content": content}
            if self.history and self.history[0]["role"] == "system":
                self.history[0] = msg
            else:
                self.history.insert(0, msg)
            return
        now = datetime.now().strftime("%Y-%m-%d")
        tool_names: set[str] = self.mcp_client.tool_names if self.mcp_client else set()
        has_mcp = bool(tool_names)
        has_playwright = bool(
            tool_names & {"browser_navigate", "browser_click", "browser_snapshot"}
        )
        has_filesystem = bool(
            tool_names & {"read_file", "write_file", "list_directory"}
        )
        has_repomapper = bool(tool_names & {"repo_map", "search_identifiers"})
        cwd = str(self.work_dir)
        notes_path = self._notes_root / "notes.md"
        notes = (
            notes_path.read_text(encoding="utf-8").strip()
            if notes_path.exists()
            else ""
        )

        # 動態生成已連線 server 清單
        if has_mcp and self.mcp_client:
            server_parts = [
                f"{name}（{count} 個工具）"
                for name, count in self.mcp_client.server_summary.items()
            ]
            mcp_server_desc = "、".join(server_parts)
        else:
            mcp_server_desc = ""

        nickname = self.display_name
        nickname_line = (
            f"你的名字是「{nickname}」。" if nickname != self.profile.name else ""
        )

        system_msg = {
            "role": "system",
            "content": (
                f"目前時間是 {now}（台灣時區 UTC+8）。"
                f"使用者的名字是 {_cfg.USERNAME}。"
                + nickname_line
                + "若對話歷史有舊的時間記錄一律作廢。"
                + (
                    f"你是 {self.profile.name}，由 DeepSeek 開發的 AI 助手。你不是 Claude，不是 ChatGPT，也不是任何其他 AI。"
                    if self.profile.backend == "deepseek"
                    else ""
                )
                + (
                    f"\n\n## 📝 專案記憶\n{notes}\n\n以上規則必須嚴格遵守。"
                    if notes
                    else ""
                )
                + "\n\n每次回覆末尾附上 <next>預測用戶下一句（15字以內）</next>，不解釋此標籤。"
                + (
                    "遇到任何不確定的事實、日期、新聞、時事，必須直接呼叫 web_search 工具。"
                    "**嚴禁說「我要搜尋」或「請稍等」，請直接呼叫工具。**"
                    "只有在 100% 確定時才直接回答，其他情況一律先搜尋。"
                    if self.profile.supports_tools
                    else ""
                )
                + (
                    f"\n\n你已連接以下 MCP server：{mcp_server_desc}。工具清單已內建，無需重複列舉。"
                    + (f"\n- {self.mcp_context.strip()}" if self.mcp_context else "")
                    + f"\n\n## 📁 工作目錄\n- 目前工作目錄：{cwd}"
                    + "\n\n## 🚫 工具優先順序與嚴格限制（違反將導致任務失敗）"
                    + (
                        lambda rules: (
                            "\n"
                            + "\n".join(f"{i + 1}. {r}" for i, r in enumerate(rules))
                        )
                    )(
                        (
                            [
                                "瀏覽器操作：僅限使用 Playwright MCP 工具（如 browser_navigate, browser_click）。嚴禁用 bash 執行 node / npx / playwright CLI。",
                            ]
                            if has_playwright
                            else []
                        )
                        + (
                            [
                                "檔案讀寫：僅限使用 FileSystem MCP 工具（如 read_file, write_file, list_directory）。嚴禁用 bash 執行 cat / ls / cp。",
                            ]
                            if has_filesystem
                            else []
                        )
                        + [
                            "系統指令：bash_exec 僅限用於 MCP 無法涵蓋的純系統操作（如 git, uv, ping）。",
                        ]
                        + (
                            [
                                "環境安全：**絕對禁止**用 bash 執行 npm install / npx / node，嚴禁在專案目錄安裝任何 npm 套件。",
                            ]
                            if has_playwright
                            else []
                        )
                        + [
                            f"檔案輸出：截圖、下載或建立新檔案時，必須儲存於「目前工作目錄」（{cwd}），並於回覆中提供明確的絕對路徑。",
                        ]
                    )
                    + "\n\n## 🛠️ 執行與排錯 SOP"
                    + (
                        f"\n- 程式碼探索：需要了解專案結構或函數定義時，**優先呼叫 `repo_map` 工具**（傳入 project_root=`{cwd}`）取得整體地圖；需定位特定函數或類別時用 `search_identifiers`。嚴禁用 bash cat 逐檔讀取來理解專案架構。"
                        if has_repomapper
                        else ""
                    )
                    + (
                        "\n- 逐步執行：複雜任務請分步進行。網頁操作需確認目標元素已存在於頁面結構中，再進行點擊或截圖。"
                        "\n- 嚴禁盲目重試：當 browser 操作因 selector 找不到元素失敗時，**嚴禁用相同 selector 重試**。必須立即呼叫 `browser_snapshot`（不帶 filename 參數），讀取回傳的頁面結構，找出正確的 ref 或描述後再繼續。"
                        '\n- 參數限制：`browser_take_screenshot` 的 `type` 參數僅接受 "png" 或 "jpeg"，不需要時請省略。'
                        if has_playwright
                        else ""
                    )
                    + "\n- 嚴禁捏造：回答必須基於工具回傳的真實資料，工具失敗時誠實告知。"
                    "\n- 任務收尾：完成任務後，必須用文字清楚總結最終結果與狀態，不得無聲結束對話。"
                    if has_mcp
                    else ""
                )
            ),
        }
        if skills_idx:
            system_msg["content"] += f"\n\n## 🧩 可用技能（Skills）\n{skills_idx}"
        if self.extra_tools_note:
            system_msg["content"] += self.extra_tools_note
        if self.history and self.history[0]["role"] == "system":
            self.history[0] = system_msg
        else:
            self.history.insert(0, system_msg)

    def switch_model(self, model: str) -> bool:
        """在原物件上換模型：只替換 profile，其他欄位（history、注入的工具、definition 設定）全部保留。

        turn 進行中（例如 AI 透過工具要求換模型）時延後到 turn 結束才生效，
        避免同一個 turn 的 messages 混用兩種 backend 格式。回傳 True 表示立即生效。
        """
        if model not in REGISTRY:
            raise ValueError(f"未知模型：{model}")
        if self._in_turn:
            self._pending_model = model
            return False
        self._apply_model(model)
        return True

    def _apply_model(self, model: str) -> None:
        self.profile = get_profile(model)
        if _cfg.NUM_CTX:
            self.profile.num_ctx = _cfg.NUM_CTX
        self.model_stream = make_model_stream(self.profile)
        self._rebuild_system_prompt()

    @contextmanager
    def turn_scope(self) -> Iterator[None]:
        """turn 期間：switch_model 延後到 turn 結束才生效（同一個 turn 不混用兩種 backend）。"""
        self._in_turn = True
        try:
            yield
        finally:
            self._in_turn = False
            if self._pending_model:
                model, self._pending_model = self._pending_model, None
                self._apply_model(model)

    def tool_schemas(self) -> list[dict]:
        """這個 agent 目前送給模型的工具 schema；模型不支援工具時為空。"""
        if not self.profile.supports_tools:
            return []
        tools: list[dict] = []
        if self.tools_map:
            tools.extend([SEARCH_TOOL, FETCH_URLS_TOOL, BASH_TOOL])
            if "open_agent" in self.tools_map:
                tools.append(OPEN_AGENT_TOOL)
            if _cfg.DIFY_API_KEY and self.datasets:
                tools.append(DIFY_RETRIEVE_TOOL)
            if self._skills_enabled and discover_skills():
                tools.extend([USE_SKILL_TOOL, LIST_SKILLS_TOOL])
        if self.mcp_client:
            tools.extend(self.mcp_client.tools)
        tools.extend(self.extra_tools)
        return tools

    async def commit(self, messages: list[dict]) -> None:
        """把 turn 產生的訊息寫進 history（rotate 後存檔；寫檔在 thread 裡做）。"""
        self.history.extend(messages)
        self._rotate_history()
        payload = self._history_payload()
        await asyncio.to_thread(self._write_history, payload)

    async def prepare_turn(self) -> None:
        """turn 開始前：抓 Dify dataset 清單、重建 system prompt（讀 notes / skills，丟 thread）。"""
        if self.datasets:
            from .tools.dify import fetch_dify_datasets

            self._dify_table = await fetch_dify_datasets(self.datasets)
        await asyncio.to_thread(self._rebuild_system_prompt)

    def messages_for(self, user_msg: dict) -> list[dict]:
        """這個 turn 要送給模型的訊息：裁切過的 history + 新的 user 訊息。"""
        return self._trim_history(self.history + [user_msg])

    def apply_definition(self, defn: "AgentDefinition") -> list[str]:
        """把 agent definition 套用到這個 Agent 上（開啟與 reload 共用）。

        所有 per-agent 欄位只在這裡設定；definition 沒寫的欄位回到預設值。
        回傳變更清單，供 UI 顯示。
        """
        changes: list[str] = []
        if defn.system_prompt != self._custom_system_prompt:
            changes.append("system_prompt")
        if defn.display_name != self.nickname:
            changes.append("nickname")
        if defn.tts != self.tts_config:
            changes.append("tts")
        if defn.model != self.profile.name:
            if defn.model in REGISTRY:
                applied = self.switch_model(defn.model)
                changes.append(
                    f"model → {defn.model}"
                    + ("" if applied else "（這則回覆結束後生效）")
                )
            else:
                changes.append(f"⚠️ 未知模型：{defn.model}，保留 {self.profile.name}")

        self._custom_system_prompt = defn.system_prompt
        self.nickname = defn.display_name
        self.tts_config = defn.tts
        self.history_keep = (
            defn.history_keep if defn.history_keep is not None else HISTORY_KEEP
        )
        self.datasets = list(defn.datasets)
        self.mcp_enabled = defn.mcp_servers != {}
        if not self.mcp_enabled:
            self.mcp_client = None
            self.mcp_context = ""
        self._rebuild_system_prompt()
        return changes

    @property
    def agent_dir(self) -> "Path | None":
        """agent 專屬目錄；main agent 為 None（用 work_dir/.kai）。"""
        return self._agent_dir

    async def _bash_in_work_dir(self, command: str, timeout: int = 0) -> ToolResult:
        """bash_exec 在本 agent 的工作目錄執行（不開放模型改 cwd）；未指定時沿用 process cwd。"""
        return await bash_exec(command, timeout=timeout, cwd=self._cwd)

    @property
    def _notes_root(self) -> Path:
        """notes.md 所在目錄：agent 專屬目錄，否則為 work_dir/.kai。"""
        return self._agent_dir if self._agent_dir else self.work_dir / ".kai"

    @property
    def work_dir(self) -> Path:
        """工作目錄：建立時指定的 cwd，沒指定就是當下的 process cwd。"""
        return self._cwd if self._cwd else Path(os.getcwd())  # noqa: TID251 — work_dir 唯一的 fallback

    @property
    def history_file(self) -> Path:
        return self._history_file

    @property
    def system_prompt(self) -> str:
        """目前的 system message 內容（沒有就是空字串）。"""
        return next(
            (
                str(m.get("content") or "")
                for m in self.history
                if m.get("role") == "system"
            ),
            "",
        )

    @property
    def display_name(self) -> str:
        """顯示名稱：agent tab 用 nickname，main agent 用 get_nickname（讀 env/.env）。"""
        return self.nickname or get_nickname(self.profile.name)

    # 時間相關的關鍵字，匹配到即視為時間問答訊息
    _TIME_KEYWORDS = ("現在時間", "幾點", "幾点", "時間是", "時區", "UTC")

    def _is_time_message(self, msg: dict) -> bool:
        """判斷訊息是否與時間查詢相關，避免舊時間沙染新對話。"""
        content = msg.get("content", "")
        return any(kw in content for kw in self._TIME_KEYWORDS)

    def _load_history(self):
        """啟動時嘗試從 _history_file 載入過往對話，自動過濾時間問答。"""
        if self._history_file.exists():
            try:
                saved = json.loads(self._history_file.read_text(encoding="utf-8"))
                non_system = [m for m in saved if m.get("role") != "system"]

                # 成對過濾：user 問時間 + 對應的 assistant 回覆一起移除
                filtered, skip_next = [], False
                for msg in non_system:
                    if skip_next:
                        skip_next = False
                        continue
                    if msg.get("role") == "user" and self._is_time_message(msg):
                        skip_next = True  # 一併跳過後面的 assistant 回覆
                        logger.debug(f"過濾舊時間問答：{msg['content'][:30]}...")
                        continue
                    filtered.append(msg)

                self.history.extend(filtered)
                logger.debug(
                    f"載入 {len(filtered)} 則歷史訊息，來自 {self._history_file}"
                )
            except Exception as e:
                logger.warning(f"載入歷史失敗：{e}")

    def _rotate_history(self):
        """記憶條數超過 history_keep * 2 則時自動移除最舊的非-system 訊息。"""
        keep = self.history_keep if self.history_keep else HISTORY_KEEP
        system = [m for m in self.history if m["role"] == "system"]
        rest = [m for m in self.history if m["role"] != "system"]
        if len(rest) > keep * 2:
            rest = rest[-(keep * 2) :]
            self.history = system + rest
            logger.debug(f"歷史 rotate，保留 {len(rest)} 則")

    def reset_history(self) -> None:
        """切換工作目錄後清空並重新載入新 cwd 的 history.json。"""
        self.history = []
        self._rebuild_system_prompt()
        self._load_history()

    def save_history(self) -> None:
        """將對話歷史寫入 _history_file，只存最近 history_keep 個 pair。"""
        self._write_history(self._history_payload())

    def _history_payload(self) -> list[dict]:
        keep = self.history_keep if self.history_keep else HISTORY_KEEP
        system = [m for m in self.history if m["role"] == "system"]
        rest = [m for m in self.history if m["role"] != "system"]
        return system + rest[-(keep * 2) :]

    def _write_history(self, to_save: list[dict]) -> None:
        try:
            self._history_file.parent.mkdir(parents=True, exist_ok=True)
            self._history_file.write_text(
                json.dumps(to_save, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            logger.debug(f"對話已存入 {self._history_file}，共 {len(to_save)} 則")
        except Exception as e:
            logger.warning(f"儲存歷史失敗：{e}")

    def compact_available(self) -> bool:
        """有 Gemini 或 DeepSeek API key 才能 compact。"""
        return bool(openai_client("gemini") or openai_client("deepseek"))

    async def compact_history(self) -> str:
        """用 Gemini / DeepSeek 摘要現有 history，壓縮 context。回傳摘要文字。"""
        _gemini = openai_client("gemini")
        _deepseek = openai_client("deepseek")
        _compact_client = _gemini or _deepseek
        if not _compact_client:
            raise RuntimeError(
                "需要 GEMINI_API_KEY 或 DEEPSEEK_API_KEY 才能使用 compact"
            )

        parts = []
        for msg in self.history:
            role = msg.get("role")
            content = msg.get("content") or ""
            if role == "system":
                continue
            if isinstance(content, list):
                content = next(
                    (p.get("text", "") for p in content if p.get("type") == "text"), ""
                )
            if content:
                label = "使用者" if role == "user" else "助理"
                parts.append(f"[{label}]\n{content}")

        if not parts:
            return ""

        conversation = "\n\n---\n\n".join(parts)
        prompt = (
            "請將以下對話歷史精簡摘要，繁體中文輸出，保留：\n"
            "1. 使用者的主要目標與需求\n"
            "2. 重要決策、結論、已完成的事\n"
            "3. 關鍵程式碼片段或技術細節\n"
            "4. 待辦事項或未完成的工作\n\n"
            f"對話歷史：\n\n{conversation}"
        )

        _compact_model = _cfg.COMPACT_MODEL or (
            COMPACT_FALLBACK_DEEPSEEK
            if not _gemini and _deepseek
            else COMPACT_FALLBACK_GEMINI
        )
        with generation(
            name="compact-history",
            model=_compact_model,
            input={"conversation": conversation[:1500]},
        ) as _gen:
            resp = await _compact_client.chat.completions.create(
                model=_compact_model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1,
            )
            summary = resp.choices[0].message.content or ""
            if _gen is not None:
                _usage = resp.usage
                _gen.update(
                    output={"summary": (summary or "")[:1000]},
                    usage_details={
                        "input": getattr(_usage, "prompt_tokens", 0) or 0,
                        "output": getattr(_usage, "completion_tokens", 0) or 0,
                    }
                    if _usage is not None
                    else None,
                )

        system = [m for m in self.history if m["role"] == "system"]
        self.history = system + [
            {"role": "assistant", "content": f"[對話摘要]\n{summary}"}
        ]
        self.save_history()
        logger.info(f"compact_history 完成，history 壓縮至 {len(self.history)} 則")
        return summary

    def _trim_history(self, history: list[dict] | None = None) -> list[dict]:
        """保留 system message + 最近 history_keep 個 pair 送給 AI（預設用 self.history）。"""
        if history is None:
            history = self.history
        keep = self.history_keep if self.history_keep else HISTORY_KEEP
        system = [m for m in history if m["role"] == "system"]
        rest = [m for m in history if m["role"] != "system"]
        kept = system + rest[-(keep * 2) :]
        return [{k: v for k, v in m.items() if not k.startswith("_")} for m in kept]

    def trim_tool_result(self, content: str) -> str:
        """HTML 去標簽；超長截斷。"""
        if re.search(r"<html|<!doctype", content[:200], re.IGNORECASE):
            content = re.sub(r"<[^>]+>", " ", content)
            content = re.sub(r"\s+", " ", content).strip()
        if len(content) > _cfg.MAX_SEARCH_CHARS:
            content = (
                content[: _cfg.MAX_SEARCH_CHARS]
                + f"\n...[已截斷，共 {len(content)} 字元]"
            )
        return content
