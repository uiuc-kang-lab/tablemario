# 🤖 AutoGen

[AutoGen](https://github.com/microsoft/autogen) baseline for SpecTaBench, using `MagenticOneGroupChat` with a `MultimodalWebSurfer` agent (`gpt-5.4-2026-03-05`). Predicts attributes and primary-key values in a single end-to-end run.

## 🛠️ Setup

```bash
pip install "autogen-agentchat" "autogen-ext[openai]" "autogen-ext[web-surfer]" openai
export OPENAI_API_KEY=your_key_here
```

## 🚀 Run

```bash
python run_spectabench.py --id 1           # single query
python run_spectabench.py --all            # all 100 queries
```

## 📁 Output

```
results/
  autogen_{id}_{timestamp}/
    result.json    # prediction, eval (attr / pk), cost breakdown
    stdout.log     # raw agent transcript
```
