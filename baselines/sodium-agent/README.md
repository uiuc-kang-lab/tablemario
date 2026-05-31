# 🤖 Sodium-Agent

[SodiumBench](https://github.com/uiuc-kang-lab/sodium-open-web-data) ATP-BFS agent adapted for SpecTaBench, using `gpt-5.4-2026-03-05`. Performs a BFS over the portal to discover both attributes and primary-key values in a single end-to-end run.

## 🛠️ Setup

```bash
pip install openai playwright requests
playwright install
export OPENAI_API_KEY=your_key_here
```

## 🚀 Run

```bash
python run_spectabench.py --id 1                # single query
python run_spectabench.py --ids 76-100 63 64    # ranges + explicit IDs
python run_spectabench.py --all                 # all 100 queries
```

## 📁 Output

```
results/
  sodium-agent_{id}_{timestamp}/
    result.json    # prediction, eval (attr / pk), cost breakdown
    trace.jsonl    # per-call agent trace (URL ranking + page inspection)
  sodium-agent_all_results.json    # aggregate across queries (only with --all / --ids)
```
