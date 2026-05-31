import os
import json
import re
import argparse
import subprocess
from datetime import datetime
from pathlib import Path

from autogen_core.models import ModelFamily
from autogen_agentchat.teams import MagenticOneGroupChat
from autogen_ext.models.openai import OpenAIChatCompletionClient
from autogen_ext.agents.web_surfer import MultimodalWebSurfer
import asyncio
# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
QUERIES_PATH = Path(__file__).parent.parent.parent / "spectabench" / "queries.json"
RESULTS_DIR = Path(__file__).parent / "results"
RESULTS_DIR.mkdir(exist_ok=True)
DEFAULT_MODEL = "gpt-5.4-2026-03-05"

TOKEN_PRICING_PER_1M = {
    "input": 2.50,
    "cached_input": 0.25,
    "output": 15.00,
}


def compute_cost_from_usage(cost_info: dict) -> dict:
    """Compute run cost from AutoGen usage dict using fixed token pricing."""
    usage_including = cost_info.get("usage_including_cached_inference") or {}
    usage_excluding = cost_info.get("usage_excluding_cached_inference") or {}
    if not isinstance(usage_including, dict):
        usage_including = {}
    if not isinstance(usage_excluding, dict):
        usage_excluding = {}

    def sum_tokens(usage: dict, key: str) -> int:
        total = 0
        for model_name, model_usage in usage.items():
            if model_name == "total_cost" or not isinstance(model_usage, dict):
                continue
            value = model_usage.get(key, 0)
            if isinstance(value, (int, float)):
                total += int(value)
        return total

    prompt_including = sum_tokens(usage_including, "prompt_tokens")
    prompt_excluding = sum_tokens(usage_excluding, "prompt_tokens")
    completion_including = sum_tokens(usage_including, "completion_tokens")

    input_tokens = prompt_excluding
    cached_input_tokens = max(prompt_including - prompt_excluding, 0)
    output_tokens = completion_including

    computed_cost = (
        (input_tokens * TOKEN_PRICING_PER_1M["input"])
        + (cached_input_tokens * TOKEN_PRICING_PER_1M["cached_input"])
        + (output_tokens * TOKEN_PRICING_PER_1M["output"])
    ) / 1_000_000

    return {
        "pricing_per_1m_tokens": TOKEN_PRICING_PER_1M,
        "token_usage": {
            "input_tokens": input_tokens,
            "cached_input_tokens": cached_input_tokens,
            "output_tokens": output_tokens,
        },
        "computed_cost": round(computed_cost, 10),
    }

AUTOGEN_PROMPT = (
    'You are discovering the schema of a dataset to answer the following query: "{query}", '
    'starting from this base domain: "{base_domain}". '
    "Search the website to find the relevant dataset and extract its schema. "
    "Return ONLY a valid JSON object with no additional text, in exactly this format: "
    '{{"attributes": ["col1", "col2", ...], "primary_key": {{"key_name": [val1, val2, ...]}}}} '
    "where attributes is the full list of column/field names and primary_key maps the key column "
    "name to the specific values relevant to the query. YOU HAVE TO PROVIDE AN OUTPUT - DO NOT ASK FOR ADDITIONAL INFO."
)


# ---------------------------------------------------------------------------
# AutoGen runner
# ---------------------------------------------------------------------------

async def run_autogen(query: str, base_domain: str) -> tuple[str, float, dict]:
    prompt = AUTOGEN_PROMPT.format(query=query, base_domain=base_domain)
    
    def make_openai_client(model: str) -> OpenAIChatCompletionClient:
        """
        autogen_ext resolves `model_info` from an internal registry of known model names.
        For newer model variants (e.g. `gpt-5.4-*`), that registry may not yet include the exact
        model string, causing an early ValueError. We provide explicit `model_info` for
        `gpt-5.4-*` so the client can be constructed.
        """
        if model.startswith("gpt-5.4"):
            model_info = {
                # Assuming GPT-5.4 shares capabilities with the registered GPT-5 model.
                "vision": True,
                "function_calling": True,
                "json_output": True,
                "family": ModelFamily.GPT_5,
                "structured_output": True,
                "multiple_system_messages": True,
            }
            return OpenAIChatCompletionClient(model=model, model_info=model_info)
        return OpenAIChatCompletionClient(model=model)

    model = os.environ.get("OPENAI_MODEL", DEFAULT_MODEL)
    model_client = make_openai_client(model)

    web_surfer_agent = MultimodalWebSurfer(
        name="MultimodalWebSurfer",
        model_client=model_client,
    )
    
    team = MagenticOneGroupChat([web_surfer_agent], model_client=model_client, max_turns=30)

    stream = team.run_stream(task=prompt)
    
    # Capture the output instead of just displaying it
    output_lines = []
    async for message in stream:
        if hasattr(message, 'content') and message.content:
            output_lines.append(str(message.content))
        print(message)
    
    await web_surfer_agent.close()

    total_usage = model_client.total_usage()
    actual_usage_fn = getattr(model_client, "actual_usage", None)
    actual_usage = actual_usage_fn() if callable(actual_usage_fn) else total_usage

    def to_usage_dict(usage_obj: object) -> dict:
        return {
            "prompt_tokens": int(getattr(usage_obj, "prompt_tokens", 0) or 0),
            "completion_tokens": int(getattr(usage_obj, "completion_tokens", 0) or 0),
            "total_tokens": int(getattr(usage_obj, "total_tokens", 0) or 0),
        }

    cost_info = {
        "usage_including_cached_inference": {
            "total_cost": 0.0,
            model: to_usage_dict(total_usage),
        },
        "usage_excluding_cached_inference": {
            "total_cost": 0.0,
            model: to_usage_dict(actual_usage),
        },
    }

    cost_breakdown = compute_cost_from_usage(cost_info)
    cost = float(cost_breakdown["computed_cost"])
    usage_tokens = cost_breakdown["token_usage"]
    print(
        f"  [usage] input={usage_tokens['input_tokens']}  cached_input={usage_tokens['cached_input_tokens']}  "
        f"output={usage_tokens['output_tokens']}  cost=${cost:.4f}"
    )

    full_output = '\n'.join(output_lines)
    return full_output, cost, cost_breakdown

def parse_prediction(text: str) -> dict | None:
    """Extract the schema JSON from AutoGen stdout."""
    # Strip ANSI escape codes
    ansi_escape = re.compile(r"\x1b\[[0-9;]*m")
    clean = ansi_escape.sub("", text)

    # 1. Try every {...} block that contains "attributes", outermost-first
    #    Walk the string manually to find balanced braces so nested JSON works.
    def extract_json_objects(s: str):
        """Yield all top-level {...} substrings in s."""
        depth = 0
        start = None
        for i, ch in enumerate(s):
            if ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0 and start is not None:
                    yield s[start : i + 1]
                    start = None

    for blob in extract_json_objects(clean):
        if '"attributes"' not in blob:
            continue
        try:
            obj = json.loads(blob)
            if "attributes" in obj:
                return obj
        except json.JSONDecodeError:
            pass

    return None


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def evaluate_attributes(pred_attrs: list[str], gt_attrs: list[str]) -> dict:
    pred_set = {a.strip().lower() for a in pred_attrs}
    gt_set = {a.strip().lower() for a in gt_attrs}

    if not gt_set:
        return {"recall": 1.0, "precision": 1.0, "f1": 1.0, "missing": [], "extra": []}

    tp = pred_set & gt_set
    recall = len(tp) / len(gt_set)
    precision = len(tp) / len(pred_set) if pred_set else 0.0
    f1 = (2 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0.0)

    return {
        "recall": round(recall, 4),
        "precision": round(precision, 4),
        "f1": round(f1, 4),
        "missing": sorted(gt_set - pred_set),
        "extra": sorted(pred_set - gt_set),
    }


def evaluate_primary_key(pred_pk: dict, gt_pk: dict) -> dict:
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
# Query loading / normalization
# ---------------------------------------------------------------------------

def normalize_queries(raw_queries: dict) -> dict:
    """
    Normalize query entries to:
      {
        "query": str,
        "base_url": str,
        "gt": {
          "attributes": list[str],
          "primary_key": dict
        }
      }

    Supports both legacy format (`gt.attributes`) and verified format
    (`columns` + `primary_key` at top level).
    """
    normalized = {}
    for qid, entry in raw_queries.items():
        if "gt" in entry:
            gt = entry["gt"]
            attrs = gt.get("attributes")
            pk = gt.get("primary_key")
        else:
            attrs = entry.get("columns")
            pk = entry.get("primary_key")

        if attrs is None or pk is None:
            raise ValueError(
                f"Query ID '{qid}' is missing required ground-truth fields "
                f"(expected either 'gt' or 'columns' + 'primary_key')."
            )

        normalized[str(qid)] = {
            "query": entry["query"],
            "base_url": entry["base_url"],
            "gt": {
                "attributes": attrs,
                "primary_key": pk,
            },
        }

    return normalized


# ---------------------------------------------------------------------------
# Experiment runner
# ---------------------------------------------------------------------------

def run_experiment(query_id: str, queries: dict) -> dict:
    if query_id not in queries:
        raise KeyError(f"Query ID '{query_id}' not found in queries.json")

    entry = queries[query_id]
    query = entry["query"]
    base_domain = entry["base_url"]
    gt_attrs = entry["gt"]["attributes"]
    gt_pk = entry["gt"]["primary_key"]

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = RESULTS_DIR / f"autogen_{query_id}_{timestamp}"
    log_dir.mkdir(parents=True, exist_ok=True)

    print(f"[{query_id}] {query[:80]}...")
    stdout, cost, cost_breakdown = asyncio.run(run_autogen(query, base_domain))

    # Save raw log
    with open(log_dir / "stdout.log", "w") as f:
        f.write(f"Cost: ${cost:.6f}\n\n{stdout}")

    prediction = parse_prediction(stdout)
    if prediction is None:
        print(f"  WARN: could not parse prediction")
        result = {
            "query_id": query_id,
            "query": query,
            "base_url": base_domain,
            "gt": {"attributes": gt_attrs, "primary_key": gt_pk},
            "prediction": None,
            "parse_error": True,
            "cost": cost,
            "cost_breakdown": cost_breakdown,
            "eval": None,
        }
    else:
        pred_attrs = prediction.get("attributes", [])
        pred_pk = prediction.get("primary_key", {})

        attr_eval = evaluate_attributes(pred_attrs, gt_attrs)
        pk_eval = evaluate_primary_key(pred_pk, gt_pk)

        print(f"  attr   recall={attr_eval['recall']}  precision={attr_eval['precision']}  f1={attr_eval['f1']}")
        print(f"  pk     key_match={pk_eval['key_match']}  values_exact={pk_eval['values_exact']}  value_recall={pk_eval['value_recall']}")

        result = {
            "query_id": query_id,
            "query": query,
            "base_url": base_domain,
            "gt": {"attributes": gt_attrs, "primary_key": gt_pk},
            "prediction": {"attributes": pred_attrs, "primary_key": pred_pk},
            "cost": cost,
            "cost_breakdown": cost_breakdown,
            "eval": {
                "attributes": attr_eval,
                "primary_key": pk_eval,
            },
        }

    with open(log_dir / "result.json", "w") as f:
        json.dump(result, f, indent=2)

    return result


def run_all(queries: dict) -> None:
    all_results = {}
    agg_attr = {"recall": [], "precision": [], "f1": []}
    agg_pk = {"key_match": [], "values_exact": [], "value_recall": []}

    for qid in queries:
        result = run_experiment(qid, queries)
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

    out_path = RESULTS_DIR / "autogen_all_results.json"
    with open(out_path, "w") as f:
        json.dump({"summary": summary, "results": all_results}, f, indent=2)

    print("\n=== Summary ===")
    print(json.dumps(summary, indent=2))
    print(f"\nFull results saved to {out_path}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AutoGen schema generation baseline")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--id", type=str, help="Single query ID to run (e.g., 1)")
    group.add_argument("--all", action="store_true", help="Run all queries")
    parser.add_argument(
        "--queries-path",
        type=Path,
        default=QUERIES_PATH,
        help=f"Path to query file (default: {QUERIES_PATH})",
    )
    args = parser.parse_args()

    with open(args.queries_path, "r") as f:
        queries = normalize_queries(json.load(f))

    if args.all:
        run_all(queries)
    else:
        result = run_experiment(args.id, queries)
        print(json.dumps(result, indent=2))