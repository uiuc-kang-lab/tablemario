# 🤖 AutoGPT

[AutoGPT](https://github.com/Significant-Gravitas/AutoGPT) baseline for SpecTaBench, invoked as a subprocess (`gpt-5.4-2026-03-05`). Predicts attributes and primary-key values in a single end-to-end run.

## 🛠️ Setup

Install AutoGPT with Poetry (requires Python ≤ 3.12):

```bash
cd AutoGPT/original_autogpt
poetry install
cd ../..
pip install openai pandas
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
  autogpt_{id}_{timestamp}/
    result.json    # prediction, eval (attr / pk), cost breakdown
    stdout.log     # raw agent transcript
  autogpt_all_results.json    # aggregate across queries (only with --all)
```
