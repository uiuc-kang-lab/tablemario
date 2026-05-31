# TableMario🍄

A multi-agent system that specifies a target table from the open web based on a user's analytical intent.
Given a natural-language query $q$ and a base URL $u_0$ of a candidate data portal, TableMario produces a table specification $\mathcal{S} = (k, A, R)$, where $k$ is the primary-key column, $A$ is the list of non-key attributes, and $R$ is the set of primary-key values that define the table rows.

![TableMario architecture](assets/architecture.png)

TableMario decomposes table specification into three sequential stages.

## Stages

### Stage 1 — Primary-Key Identification ([pk_identification.py](pk_identification.py))

A single LLM call augmented with a web-search tool browses the portal and proposes the most likely primary-key column $k$. The output is *advisory only*; Stage 2 verifies it against the actual portal content.

### Stage 2 — Primary-Key Value Search ([pk_value_search.py](pk_value_search.py))

The core stage. An ATP-BFS exploration confirms the column the portal actually organises data by, enumerates its complete value set $V$, and records the filter/listing page on which $V$ was found.

### Stage 3 — Attribute Generation ([attribute.py](attribute.py))

Discovers *co-record* sample pages where each page represents a single row of the target table, then catalogues attributes from those pages.

## Setup

```bash
pip install openai playwright requests
playwright install
export OPENAI_API_KEY=your_key_here
```

## Run

Single query from [spectabench/queries.json](../spectabench/queries.json):

```bash
python mario.py --id 1
```

Custom query:

```bash
python mario.py --query "..." --base-url "https://..."
```

## Output

```
results/e2e/
  {qid}_{timestamp}/
    result.json          # primary_key, attributes, sample_urls
    pk_search.jsonl      # per-call log for Stages 1+2
    sample_search.jsonl  # per-call log for Stage 3 sample-page discovery
    attr_search.jsonl    # per-call log for Stage 3 attribute search
```
