import argparse
import json
import os
from datetime import datetime
from pathlib import Path

from openai import OpenAI

from agent import schema_agent

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
QUERIES_PATH = Path(__file__).parent.parent.parent / "spectabench" / "queries.json"
RESULTS_DIR  = Path(__file__).parent / "results"
RESULTS_DIR.mkdir(exist_ok=True)

COST_PER_1M_IN  = 2.50   # gpt-5.4
COST_PER_1M_OUT = 15.0


# ---------------------------------------------------------------------------
# Token-tracking wrapper
# ---------------------------------------------------------------------------

class _TrackingCompletions:
    def __init__(self, create_fn):
        self._create = create_fn
        self.input_tokens = 0
        self.output_tokens = 0

    def create(self, *args, **kwargs):
        resp = self._create(*args, **kwargs)
        if resp.usage:
            self.input_tokens  += getattr(resp.usage, "prompt_tokens",     0) or 0
            self.output_tokens += getattr(resp.usage, "completion_tokens", 0) or 0
        return resp


class TrackingClient:
    """Wraps OpenAI client to accumulate token usage across all chat calls."""
    def __init__(self, base_client: OpenAI):
        self._base        = base_client
        self._completions = _TrackingCompletions(base_client.chat.completions.create)
        self.chat         = type("_Chat", (), {"completions": self._completions})()

    def reset(self):
        self._completions.input_tokens  = 0
        self._completions.output_tokens = 0

    @property
    def input_tokens(self) -> int:
        return self._completions.input_tokens

    @property
    def output_tokens(self) -> int:
        return self._completions.output_tokens

    def total_cost(self) -> float:
        return (self.input_tokens * COST_PER_1M_IN + self.output_tokens * COST_PER_1M_OUT) / 1_000_000


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def evaluate_attributes(pred_attrs: list, gt_attrs: list) -> dict:
    pred_set = {a.strip().lower() for a in pred_attrs}
    gt_set   = {a.strip().lower() for a in gt_attrs}
    if not gt_set:
        return {"recall": 1.0, "precision": 1.0, "f1": 1.0, "missing": [], "extra": []}
    tp        = pred_set & gt_set
    recall    = len(tp) / len(gt_set)
    precision = len(tp) / len(pred_set) if pred_set else 0.0
    f1        = 2 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0.0
    return {
        "recall": round(recall, 4), "precision": round(precision, 4), "f1": round(f1, 4),
        "missing": sorted(gt_set - pred_set), "extra": sorted(pred_set - gt_set),
    }


def evaluate_primary_key(pred_pk: dict, gt_pk: dict) -> dict:
    if not pred_pk or not gt_pk:
        return {"key_match": False, "values_exact": False, "value_recall": 0.0}
    gt_key    = next(iter(gt_pk))
    pred_key  = next(iter(pred_pk))
    key_match = gt_key.strip().lower() == pred_key.strip().lower()
    gt_vals   = [str(v).strip().lower() for v in gt_pk[gt_key]]
    pred_vals = [str(v).strip().lower() for v in pred_pk.get(pred_key, [])]
    values_exact = sorted(gt_vals) == sorted(pred_vals)
    matched   = set(gt_vals) & set(pred_vals)
    value_recall = round(len(matched) / len(gt_vals), 4) if gt_vals else 1.0
    return {
        "key_match": key_match, "values_exact": values_exact, "value_recall": value_recall,
        "gt_key": gt_key, "pred_key": pred_key,
        "missing_vals": sorted(set(gt_vals) - set(pred_vals)),
        "extra_vals":   sorted(set(pred_vals) - set(gt_vals)),
    }


# ---------------------------------------------------------------------------
# Experiment runner
# ---------------------------------------------------------------------------

def run_experiment(client: TrackingClient, query_id: str, queries: dict) -> dict:
    if query_id not in queries:
        raise KeyError(f"Query ID '{query_id}' not found in queries.json")

    entry = queries[query_id]
    query = entry["query"]
    base_domain = entry["base_url"]
    gt_attrs = entry["columns"]
    gt_pk    = entry["primary_key"]

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = RESULTS_DIR / f"sodium-agent_{query_id}_{timestamp}"
    log_dir.mkdir(parents=True, exist_ok=True)
    client.reset()

    print(f"[{query_id}] {query[:80]}...")

    try:
        prediction = schema_agent(query, base_domain, str(log_dir), client)
    except Exception as e:
        cost = client.total_cost()
        print(f"  ERROR: {e}  cost=${cost:.6f}")
        result = {
            "query_id":      query_id,
            "query":         query,
            "base_url":      base_domain,
            "gt":            {"columns": gt_attrs, "primary_key": gt_pk},
            "prediction":    None,
            "error":         str(e),
            "cost":          cost,
            "input_tokens":  client.input_tokens,
            "output_tokens": client.output_tokens,
            "eval":          None,
        }
        with open(log_dir / "result.json", "w") as f:
            json.dump(result, f, indent=2)
        return result

    cost          = client.total_cost()
    input_tokens  = client.input_tokens
    output_tokens = client.output_tokens
    print(f"  cost=${cost:.6f}  (input={input_tokens}  output={output_tokens})")

    if prediction is None:
        print("  WARN: could not parse prediction")
        result = {
            "query_id":      query_id,
            "query":         query,
            "base_url":      base_domain,
            "gt":            {"columns": gt_attrs, "primary_key": gt_pk},
            "prediction":    None,
            "parse_error":   True,
            "cost":          cost,
            "input_tokens":  input_tokens,
            "output_tokens": output_tokens,
            "eval":          None,
        }
    else:
        pred_attrs = prediction.get("attributes", [])
        pred_pk    = prediction.get("primary_key", {})

        attr_eval = evaluate_attributes(pred_attrs, gt_attrs)
        pk_eval   = evaluate_primary_key(pred_pk, gt_pk)

        print(f"  attr   recall={attr_eval['recall']}  precision={attr_eval['precision']}  f1={attr_eval['f1']}")
        print(f"  pk     key_match={pk_eval['key_match']}  values_exact={pk_eval['values_exact']}  value_recall={pk_eval['value_recall']}")

        result = {
            "query_id":      query_id,
            "query":         query,
            "base_url":      base_domain,
            "gt":            {"columns": gt_attrs, "primary_key": gt_pk},
            "prediction":    {"attributes": pred_attrs, "primary_key": pred_pk},
            "cost":          cost,
            "input_tokens":  input_tokens,
            "output_tokens": output_tokens,
            "eval":          {"attributes": attr_eval, "primary_key": pk_eval},
        }

    with open(log_dir / "result.json", "w") as f:
        json.dump(result, f, indent=2)

    return result


def parse_ids(ids_arg: list[str]) -> set[str] | None:
    if not ids_arg:
        return None
    result = set()
    for token in ids_arg:
        if "-" in token:
            lo, hi = token.split("-", 1)
            result.update(str(i) for i in range(int(lo), int(hi) + 1))
        else:
            result.add(token)
    return result


def run_all(client: TrackingClient, queries: dict, target_ids: set[str] | None = None) -> None:
    all_results = {}
    agg_attr = {"recall": [], "precision": [], "f1": []}
    agg_pk   = {"key_match": [], "values_exact": [], "value_recall": []}

    for qid in queries:
        if target_ids is not None and qid not in target_ids:
            continue
        result = run_experiment(client, qid, queries)
        all_results[qid] = result

        if result.get("eval"):
            ev = result["eval"]
            agg_attr["recall"].append(ev["attributes"]["recall"])
            agg_attr["precision"].append(ev["attributes"]["precision"])
            agg_attr["f1"].append(ev["attributes"]["f1"])
            agg_pk["key_match"].append(int(ev["primary_key"]["key_match"]))
            agg_pk["values_exact"].append(int(ev["primary_key"]["values_exact"]))
            agg_pk["value_recall"].append(ev["primary_key"]["value_recall"])

    n = len(agg_attr["recall"])
    summary = {
        "n_evaluated": n,
        "attributes": {
            "avg_recall":    round(sum(agg_attr["recall"]) / n, 4) if n else 0,
            "avg_precision": round(sum(agg_attr["precision"]) / n, 4) if n else 0,
            "avg_f1":        round(sum(agg_attr["f1"]) / n, 4) if n else 0,
        },
        "primary_key": {
            "key_match_rate":   round(sum(agg_pk["key_match"]) / n, 4) if n else 0,
            "exact_match_rate": round(sum(agg_pk["values_exact"]) / n, 4) if n else 0,
            "avg_value_recall": round(sum(agg_pk["value_recall"]) / n, 4) if n else 0,
        },
    }

    out_path = RESULTS_DIR / "sodium-agent_all_results.json"
    with open(out_path, "w") as f:
        json.dump({"summary": summary, "results": all_results}, f, indent=2)

    print("\n=== Summary ===")
    print(json.dumps(summary, indent=2))
    print(f"\nFull results saved to {out_path}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sodium-agent schema generation baseline")
    group  = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--id",  type=str, help="Single query ID to run (e.g., 1)")
    group.add_argument("--ids", nargs="+", metavar="ID_OR_RANGE",
                       help="IDs or ranges to run, e.g. --ids 76-100 63 64 65")
    group.add_argument("--all", action="store_true", help="Run all queries")
    args = parser.parse_args()

    base_client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    client      = TrackingClient(base_client)

    with open(QUERIES_PATH, "r") as f:
        queries = json.load(f)

    if args.all:
        run_all(client, queries)
    elif args.ids:
        run_all(client, queries, target_ids=parse_ids(args.ids))
    else:
        result = run_experiment(client, args.id, queries)
        print(json.dumps(result, indent=2))
