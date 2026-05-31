# 🤖 GPT-WebSearch

Single-shot baseline for SpecTaBench: one `gpt-5.4-2026-03-05` call with the OpenAI `web_search_preview` tool. No agent loop — the model is asked to browse the base URL and return the schema as JSON.

## 🛠️ Setup

```bash
pip install openai
export OPENAI_API_KEY=your_key_here
```

## 🚀 Run

```bash
python run_spectabench.py                       # all 100 queries
python run_spectabench.py --ids 76-100 63 64    # ranges + explicit IDs
```

## 📁 Output

```
results/
  gpt_websearch_all_results.json    # per-query prediction + eval + summary
```
