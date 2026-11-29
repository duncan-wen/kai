# Eval 結果以本地檔案為準，Langfuse 只做鏡像

Dataset 以 YAML 放在 git 裡（唯一來源），每個 experiment 的 trial 結果寫成本地 JSONL，比較表一律由本地檔案產生；有設定 Langfuse 金鑰時，才把 dataset 與 experiment 同步成 Langfuse 的 dataset / dataset run 供瀏覽。這樣做的理由：題目的變更要能在 code review 裡看見，沒有網路或沒有 Langfuse 帳號也要能跑 eval、重出表，而 Langfuse 的 UI 留給展示與逐筆追 trace。

## Considered Options

- **只用 Langfuse Dataset / Experiment**：UI 現成，但題目在 Langfuse 上修改沒有版本紀錄，出表也依賴線上 API，與 kai「未設金鑰即零副作用」的原則衝突。
- **只用本地 JSON**：最簡單，但少了能逐筆點開 trace 的比較介面。
