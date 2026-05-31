# 🤖 CrewAI

[CrewAI](https://github.com/crewAIInc/crewAI) baseline for SpecTaBench, using a two-agent crew (Web Navigator + Schema Analyst) with `ScrapeWebsiteTool` and `SeleniumScrapingTool` (`gpt-5.4-2026-03-05`). Predicts attributes and primary-key values in a single end-to-end run.

## 🛠️ Setup

```bash
uv venv
uv pip install -r requirements.txt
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
  crewai_{id}_{timestamp}/
    result.json    # prediction, eval (attr / pk), cost breakdown
    stdout.log     # raw agent transcript
  crewai_all_results.json    # aggregate across queries (only with --all)
```
