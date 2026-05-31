import argparse
import json
import os
import re
import time
from pathlib import Path

from openai import OpenAI

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
MODEL = "gpt-5.4-2026-03-05"

# Cost per 1M tokens (input / output)
COST_PER_1M = (2.50, 15.0)
QUERIES_PATH = Path(__file__).parent.parent.parent / "spectabench" / "queries.json"
RESULTS_DIR = Path(__file__).parent / "results"
RESULTS_DIR.mkdir(exist_ok=True)

SYSTEM_PROMPT = (
    "You are a data schema extractor. "
    "Use the web search tool to navigate to the provided URL and find the dataset schema. "
    "Return ONLY a valid JSON object with no additional text, in exactly this format:\n"
    '{"attributes": ["col1", "col2", ...], "primary_key": {"key_name": [val1, val2, ...]}}\n'
    "The attributes list should contain all column/field names in the dataset. "
    "The primary_key object should map the key column name to its relevant values from the query."
)


def build_prompt(query: str, base_url: str) -> str:
    return (
        f"Query: {query}\n"
        f"Base URL: {base_url}\n\n"
        "Search the website to find the dataset and extract its schema. "
        "Return only the JSON object as described."
    )


def parse_prediction(text: str) -> dict | None:
    """Extract JSON from model output."""
    # Try direct parse first
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Find first {...} block
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass
    return None


def compute_cost(usage) -> float:
    if usage is None:
        return 0.0
    in_tokens  = getattr(usage, "input_tokens",  0) or 0
    out_tokens = getattr(usage, "output_tokens", 0) or 0
    in_rate, out_rate = COST_PER_1M
    return (in_tokens * in_rate + out_tokens * out_rate) / 1_000_000


def run_query(client: OpenAI, query: str, base_url: str) -> tuple[dict | None, str, float]:
    """Call GPT with web search and return (parsed_prediction, raw_text, cost)."""
    response = client.responses.create(
        model=MODEL,
        tools=[{"type": "web_search_preview"}],
        instructions=SYSTEM_PROMPT,
        input=build_prompt(query, base_url),
    )
    raw = response.output_text
    cost = compute_cost(getattr(response, "usage", None))
    return parse_prediction(raw), raw, cost


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def evaluate_attributes(pred_attrs: list[str], gt_attrs: list[str]) -> dict:
    """
    Attribute inclusion:
      - recall:    fraction of GT attributes present in prediction
      - precision: fraction of predicted attributes that are in GT
      - f1
    Comparison is case-insensitive and strips whitespace.
    """
    pred_set = {a.strip().lower() for a in pred_attrs}
    gt_set = {a.strip().lower() for a in gt_attrs}

    if not gt_set:
        return {"recall": 1.0, "precision": 1.0, "f1": 1.0,
                "missing": [], "extra": []}

    tp = pred_set & gt_set
    recall = len(tp) / len(gt_set)
    precision = len(tp) / len(pred_set) if pred_set else 0.0
    f1 = (2 * precision * recall / (precision + recall)
          if (precision + recall) > 0 else 0.0)

    return {
        "recall": round(recall, 4),
        "precision": round(precision, 4),
        "f1": round(f1, 4),
        "missing": sorted(gt_set - pred_set),
        "extra": sorted(pred_set - gt_set),
    }


def evaluate_primary_key(pred_pk: dict, gt_pk: dict) -> dict:
    """
    Primary key exact match:
      - key_match:    the key name matches (case-insensitive)
      - values_exact: sorted predicted values == sorted GT values
      - value_recall: fraction of GT values present in prediction
    """
    if not pred_pk or not gt_pk:
        return {"key_match": False, "values_exact": False, "value_recall": 0.0}

    gt_key = next(iter(gt_pk))
    pred_key = next(iter(pred_pk))
    key_match = gt_key.strip().lower() == pred_key.strip().lower()

    gt_vals = [str(v).strip().lower() for v in gt_pk[gt_key]]
    pred_vals = [str(v).strip().lower() for v in pred_pk.get(pred_key, [])]

    values_exact = sorted(gt_vals) == sorted(pred_vals)
    matched = set(gt_vals) & set(pred_vals)
    value_recall = round(len(matched) / len(gt_vals), 4) if gt_vals else 1.0

    return {
        "key_match": key_match,
        "values_exact": values_exact,
        "value_recall": value_recall,
        "gt_key": gt_key,
        "pred_key": pred_key,
        "missing_vals": sorted(set(gt_vals) - set(pred_vals)),
        "extra_vals": sorted(set(pred_vals) - set(gt_vals)),
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_ids(ids_arg: list[str]) -> set[str] | None:
    """Parse a list of id tokens like ['76-100', '63', '64', '65'] into a set of string IDs."""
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--ids", nargs="+", metavar="ID_OR_RANGE",
        help="IDs or ranges to run, e.g. --ids 76-100 63 64 65. Omit to run all."
    )
    args = parser.parse_args()
    target_ids = parse_ids(args.ids)

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise EnvironmentError("OPENAI_API_KEY environment variable not set.")

    client = OpenAI(api_key=api_key)

    with open(QUERIES_PATH) as f:
        queries = json.load(f)

    all_results = {}
    agg_attr = {"recall": [], "precision": [], "f1": []}
    agg_pk = {"key_match": [], "values_exact": [], "value_recall": []}

    for qid, entry in queries.items():
        if target_ids is not None and qid not in target_ids:
            continue
        query = entry["query"]
        base_url = entry["base_url"]
        gt_attrs = entry["columns"]
        gt_pk = entry["primary_key"]

        print(f"[{qid}] {query[:70]}...")

        try:
            prediction, raw_text, cost = run_query(client, query, base_url)
            print(f"  cost  ${cost:.4f}")
            time.sleep(1)  # light rate-limit buffer
        except Exception as e:
            print(f"  ERROR: {e}")
            all_results[qid] = {"error": str(e)}
            continue

        if prediction is None:
            print("  WARN: could not parse prediction")
            all_results[qid] = {"raw": raw_text, "parse_error": True, "cost": cost}
            continue

        pred_attrs = prediction.get("attributes", [])
        pred_pk = prediction.get("primary_key", {})

        attr_eval = evaluate_attributes(pred_attrs, gt_attrs)
        pk_eval = evaluate_primary_key(pred_pk, gt_pk)

        print(
            f"  attr  recall={attr_eval['recall']}  precision={attr_eval['precision']}  f1={attr_eval['f1']}"
        )
        print(
            f"  pk    key_match={pk_eval['key_match']}  values_exact={pk_eval['values_exact']}  value_recall={pk_eval['value_recall']}"
        )

        all_results[qid] = {
            "query": query,
            "base_url": base_url,
            "gt": {"columns": gt_attrs, "primary_key": gt_pk},
            "prediction": {"attributes": pred_attrs, "primary_key": pred_pk},
            "raw_text": raw_text,
            "cost": cost,
            "eval": {
                "attributes": attr_eval,
                "primary_key": pk_eval,
            },
        }

        agg_attr["recall"].append(attr_eval["recall"])
        agg_attr["precision"].append(attr_eval["precision"])
        agg_attr["f1"].append(attr_eval["f1"])
        agg_pk["key_match"].append(int(pk_eval["key_match"]))
        agg_pk["values_exact"].append(int(pk_eval["values_exact"]))
        agg_pk["value_recall"].append(pk_eval["value_recall"])

    # Aggregate summary
    n = len(agg_attr["recall"])
    total_cost = sum(r.get("cost", 0.0) for r in all_results.values() if isinstance(r, dict))
    summary = {
        "n_evaluated": n,
        "total_cost": round(total_cost, 4),
        "attributes": {
            "avg_recall": round(sum(agg_attr["recall"]) / n, 4) if n else 0,
            "avg_precision": round(sum(agg_attr["precision"]) / n, 4) if n else 0,
            "avg_f1": round(sum(agg_attr["f1"]) / n, 4) if n else 0,
        },
        "primary_key": {
            "key_match_rate": round(sum(agg_pk["key_match"]) / n, 4) if n else 0,
            "exact_match_rate": round(sum(agg_pk["values_exact"]) / n, 4) if n else 0,
            "avg_value_recall": round(sum(agg_pk["value_recall"]) / n, 4) if n else 0,
        },
    }

    output = {"summary": summary, "results": all_results}

    out_path = RESULTS_DIR / "gpt_websearch_all_results.json"
    with open(out_path, "w") as f:
        json.dump(output, f, indent=2)

    print("\n=== Summary ===")
    print(json.dumps(summary, indent=2))
    print(f"\nFull results saved to {out_path}")


if __name__ == "__main__":
    main()
