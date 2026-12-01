# kai

kai 是在終端機裡和本地／雲端模型對話、並能開出多個 agent 的 TUI。這份詞彙表定義專案內 domain 概念的唯一叫法。

## 對話紀錄

**Session**：
一段正在進行的對話，屬於某一個 Agent，各 Agent 的 session 互相獨立；可以帶一個名稱。
_Avoid_：history（指對話時）、conversation、chat log

**Archive**：
一段已結束、被封存起來的 session，之後可以被 resume。產生 archive 的動作稱為「封存」。
_Avoid_：歸檔、歸檔 session、snapshot、backup

**Resumed session**：
從某個 archive 複製回來、尚未新增任何對話的 session；一送出新訊息就變回一般 session。
_Avoid_：restored session

## Agent

**Agent**：
一個執行中、可以對話的個體，擁有自己的 session。main chat 也是一個 Agent。
_Avoid_：bot、assistant、subagent（指 Agent 本身時）

**Main agent**：
main chat 那個 Agent；沒有 agent definition，隨 app 啟動而存在、不能關閉。
_Avoid_：主 chat（指 Agent 時）、default agent

**Agent definition**：
磁碟上描述一個 Agent 該長什麼樣的設定（模型、system prompt、暱稱、語音等）；開啟或 reload 時套用到 Agent 上。
_Avoid_：agent config、agent（指磁碟上的設定時）

**Agent tab**：
顯示某個非 main 的 Agent 的 tab；一個 Agent definition 同時最多開一個 Agent tab。
_Avoid_：subagent tab、agent（指 tab 時）

## 對話流程

**Turn**：
從一則 user 訊息送出，到最終回覆（或結束原因）為止，包含中間所有 step。
_Avoid_：round、一輪 chat（指程式概念時）

**Step**：
turn 裡的一次模型呼叫，產出文字和（或）tool calls。
_Avoid_：generation（Langfuse 用語，只在 tracing 裡用）

**Reply**：
turn 結束時 Agent 給使用者的最終文字回覆，不含中間的 tool calls。
_Avoid_：generate-response、answer、output（指最終回覆時）

## Eval

**Eval case**：
一道固定的測驗題：給 Agent 的 user 訊息、它所在的固定環境，以及判定是否通過的標準。
_Avoid_：test case、task、題目（指程式概念時）

**類別**：
eval case 的分類，固定四種：`tool`（工具使用）、`routing`（委派路由）、`proofread`（校稿）、`no_tool`（不該用工具）。以 `evals/dataset.py` 的 `Category` 為準。
_Avoid_：delegation（指類別時）

**Dataset**：
一組 eval case 的集合，是所有 experiment 共用的同一份考卷。
_Avoid_：benchmark、test suite

**Trial**：
某個 eval case 在某個模型上跑一次 turn 的結果；同一題通常跑多次 trial。
_Avoid_：run（單指一次作答時）、attempt、sample

**Experiment**：
用一個模型把整份 dataset 的每個 eval case 各跑若干次 trial 的一次完整測驗，是比較表裡的一列。
_Avoid_：eval run、benchmark run、dataset run（Langfuse 用語，只在 Langfuse 裡用）

**Grader**：
判定一個 trial 某一面向是否合格的規則；分成看行為與數據的 program grader，與讀 reply 下判斷的 judge。
_Avoid_：evaluator、scorer、metric

**Judge**：
用模型讀 eval case 與 reply，判斷 reply 是否正確、有無幻覺的 grader；可由多個 judge 組成評審團共同判定。
_Avoid_：LLM-as-a-judge（指元件時）、critic

**Score**：
grader 對一個 trial 給出的一項結果。
_Avoid_：grade、mark

**Pass**：
一個 trial 的所有 grader 都合格。
_Avoid_：success（指單一 trial 時）

**Fixture agent**：
eval 自帶、內容固定的 agent definition，只給 eval case 使用，與使用者本機的 agent definition 無關。
_Avoid_：mock agent、test agent
