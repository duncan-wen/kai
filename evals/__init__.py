"""evals — Kai 的 eval harness：用固定 dataset 跑 experiment，結果寫本地 JSONL。

詞彙見 GLOSSARY.md 的「Eval」段；儲存決策見 docs/adr/0001。
不可 import Textual / widgets（evals/ruff.toml 擋）。
"""
