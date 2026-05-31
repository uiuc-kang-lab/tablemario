# SpecTaBench

A benchmark of 100 real research queries paired with ground-truth table specifications, used to evaluate the SpecTabular task: specifying the schema and row identifiers of a target table from an open-web data portal in response to a user query.

## Curation pipeline

![SpecTaBench curation pipeline](assets/curation_pipeline.png)

The six-step pipeline turns each [SodiumBench](https://github.com/uiuc-kang-lab/sodium-open-web-data) query into a SpecTaBench query.

| Step | Module | Purpose |
|---|---|---|
| ① Umbrella term extraction | [pipeline_umbrella.py](pipeline_umbrella.py) | Replace each attribute list with a short noun phrase that generically names what the columns collectively represent. |
| ② Query rewriting | manual | Substitute the umbrella term for the explicit attribute list, and generalise row-identifier filters using the source site's natural categories. |
| ③ Naturalization | [pipeline_natural.py](pipeline_natural.py) | LLM pass to smooth phrasing while preserving umbrella terms and filter entities. |
| ④ Stability check | [pipeline_stable.py](pipeline_stable.py) | Classify each query as *stable* (fixed temporal scope) or *unstable* (relative references like "latest"); identify the unstable phrase. |
| ⑤ Temporal anchoring | manual | Rewrite the unstable phrase to anchor the query to a fixed snapshot (e.g. "the latest reports" → "all reports before 2025"). |
| ⑥ Expert verification | 2 annotators | Confirm each rewritten query reflects a realistic research need and admits a concrete target schema. |

## Query format

[queries.json](queries.json) maps query ID → entry:

```json
{
  "1": {
    "query": "What are the SNAP redemption patterns for SNAP users in all reports before 2025?",
    "columns": ["year", "average_number_of_purchase_transactions_per_month_made_with_benefits", ...],
    "primary_key": {"year": [2022, 2017, 2009, 2003]},
    "base_url": "https://www.fns.usda.gov/"
  },
  ...
}
```

* `query` — the SpecTaBench natural-language query.
* `columns` — ground-truth attribute list (includes the primary-key column).
* `primary_key` — `{key_column: [row_identifier, ...]}`.
* `base_url` — the data portal entry point.

All TableMario runs and baselines in [../mario](../mario) and [../baselines](../baselines) consume this file.

## Evaluation

[eval.py](eval.py) scores end-to-end predictions against the ground truth in [queries.json](queries.json) — the prediction file itself does NOT need to carry the ground truth.

**Step 1 — place your aggregated predictions** at `spectabench/results/<model_name>_results.json`. Required shape:

```json
{
  "results": {
    "1": {
      "prediction": {
        "attributes": ["...", "..."],
        "primary_key": {"key_column": ["val1", "val2"]}
      }
    },
    ...
  }
}
```

(A bare `{qid: {"prediction": ...}}` mapping without the outer `"results"` wrapper also works. Any other fields in the entry are ignored.)

**Step 2 — run the eval**:

```bash
export OPENAI_API_KEY=your_key_here
python eval.py --model <model_name>                            # all queries (fresh run)
python eval.py --model <model_name> --ids 5 13 16-20           # patches subset into existing eval file
python eval.py --model <model_name> --ids 5 13 16-20 --replace # overwrites the eval file with just these qids
```

`<model_name>` can be anything — `tablemario`, `sodium-agent`, `autogpt`, `crewai`, `ag2`, `autogen`, `gpt_websearch`, etc. — it only needs to match the filename you used in Step 1. Ground truth (`columns`, `primary_key`) is read from [queries.json](queries.json) by `qid`. By default, `--ids` merges new per-query records into the existing `eval_<model_name>_results.json` so prior scores are never lost; pass `--replace` if you want to overwrite instead.

**Output**: `spectabench/eval_<model_name>_results.json` with summary metrics and per-query records.

**Metrics**:

| Metric | Definition |
|---|---|
| `pk_exact_accuracy` | 1 if the predicted PK list exactly matches the GT PK list (set equality), else 0. Macro-averaged across queries. |
| `pk_llm_accuracy`   | 1 if an LLM judge confirms every GT value is matched (any reasonable format), else 0. Macro-averaged. |
| `attr_exact_recall` | Fraction of GT columns appears in the predicted attributes. Macro-averaged. |
| `attr_llm_recall`   | Fraction of GT columns covered by an LLM judge (synonyms, abbreviations, umbrella attributes). Macro-averaged. |
