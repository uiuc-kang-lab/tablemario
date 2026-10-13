# <img src="assets/spectabular.png" alt="" height="37"> SPECTABULAR: Specifying Target Tables for Open-Web Data Analysis

![SpecTabular task (top) and the TableMario architecture (bottom)](assets/mario.png)

Researchers often begin open-web data analysis with a vague analytical question, but the web rarely provides the exact table needed to answer it. **SPECTABULAR** studies this first step: specifying the target table from a public data portal before any cell values are extracted.

Given a natural-language query and the base URL of an open-web data portal, the task is to infer:

- the primary-key column,
- the primary-key values that define the table rows,
- and the attribute list that defines the non-key columns.

This repo contains:

| Folder | Description |
|---|---|
| [mario/](mario) | **TableMario** — the three-stage AI agent (PK identification → PK value search → attribute generation). Setup and usage below. |
| [spectabench/](spectabench) | **SpecTaBench** — 100-query benchmark, curation pipeline, and end-to-end evaluation. |
| [baselines/](baselines) | End-to-end baselines (AutoGen, AG2, AutoGPT, CrewAI, Sodium-Agent, GPT-WebSearch). All share `run_spectabench.py` as their entry point. |

See [spectabench/](spectabench) and [baselines/](baselines) for their own setup and usage.

## <img src="assets/mushroom.png" alt="" height="24" align="top"> TableMario

TableMario is a multi-agent system that specifies a target table from the open web based on a user's analytical intent.
Given a natural-language query $q$ and the base URL $u_0$ of a data portal, it produces a table specification $\mathcal{S} = (k, R, A)$, where $k$ is the primary-key column, $R$ is the set of primary-key values that define the table rows, and $A$ is the list of non-key attributes.
It works in three sequential stages (bottom half of the figure above):

1. **Primary-key identification** ([mario/pk_identification.py](mario/pk_identification.py)) — a single LLM call augmented with a web-search tool browses the portal and proposes the most likely primary-key column $k$. The output is *advisory only*; Stage 2 verifies it against the actual portal content.
2. **Primary-key value search** ([mario/pk_value_search.py](mario/pk_value_search.py)) — an ATP-BFS exploration confirms the column the portal actually organizes data by, enumerates its complete value set $R$, and records the filter/listing page on which $R$ was found.
3. **Attribute generation** ([mario/attribute.py](mario/attribute.py)) — discovers *co-record* sample pages, each representing a single row of the target table, then catalogues the attributes $A$ from those pages.

On SpecTaBench, TableMario outperforms every baseline on both row-identifier accuracy and attribute recall:

<p align="center"><img src="assets/results.png" alt="Row identifier accuracy and attribute recall of TableMario and baselines on SpecTaBench" width="420"></p>

### Setup

```bash
pip install openai playwright requests
playwright install
export OPENAI_API_KEY=your_key_here
```

### Run

From the repo root, run a query from [spectabench/queries.json](spectabench/queries.json):

```bash
python -m mario.mario --id 1
```

or a custom query:

```bash
python -m mario.mario --query "..." --base-url "https://..."
```

### Output

```
results/e2e/
  {qid}_{timestamp}/
    result.json          # primary_key, attributes, sample_urls
    pk_search.jsonl      # per-call log for Stages 1+2
    sample_search.jsonl  # per-call log for Stage 3 sample-page discovery
    attr_search.jsonl    # per-call log for Stage 3 attribute search
```
