import os
import json
import re
import argparse
from datetime import datetime
from pathlib import Path

from autogen import LLMConfig
from autogen.agents.experimental import WebSurferAgent

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
QUERIES_PATH = Path(__file__).parent.parent.parent / "spectabench" / "queries.json"
RESULTS_DIR = Path(__file__).parent / "results/8/"
RESULTS_DIR.mkdir(exist_ok=True)
DEFAULT_MODEL = "gpt-5.4-2026-03-05"

AG2_PROMPT = (
    'You are discovering the schema of a dataset to answer the following query: "{query}", '
    'starting from this base domain: "{base_domain}". '
    "Search the website to find the relevant dataset and extract its schema. "
    "Return ONLY a valid JSON object with no additional text, in exactly this format: "
    '{{"attributes": ["col1", "col2", ...], "primary_key": {{"key_name": [val1, val2, ...]}}}} '
    "where attributes is the full list of column/field names and primary_key maps the key column "
    "name to the specific values relevant to the query. YOU HAVE TO PROVIDE AN OUTPUT - DO NOT ASK FOR ADDITIONAL INFO."
)

SCHEMA_SYSTEM_MESSAGE = (
    "You are a seasoned digital assistant that is an expert in searching the web for data schemas. "
    "Follow the user's instructions exactly; your final message must contain the JSON object they requested."
)

TOKEN_PRICING_PER_1M = {
    "input": 2.50,
    "cached_input": 0.25,
    "output": 15.00,
}


def compute_cost_from_usage(cost_info: dict) -> dict:
    """Compute run cost from AG2 usage dict using fixed token pricing."""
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


# ---------------------------------------------------------------------------
# AG2 runner
# ---------------------------------------------------------------------------

def build_llm_config() -> LLMConfig:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set")
    model = os.environ.get("OPENAI_MODEL", DEFAULT_MODEL)
    # "price" tells AG2's OpenAIWrapper about this model so it tracks tokens
    # correctly. Format: [input_per_1k, output_per_1k]. We compute the actual
    # cost ourselves (including cached-input pricing), but the price field
    # must be present for AG2 to populate usage summaries on unknown models.
    return LLMConfig(
        config_list=[
            {
                "api_type": "openai",
                "model": model,
                "api_key": api_key,
                "base_url": "https://api.openai.com/v1",
                "price": [
                    TOKEN_PRICING_PER_1M["input"] / 1000,
                    TOKEN_PRICING_PER_1M["output"] / 1000,
                ],
            }
        ]
    )


def run_ag2(query: str, base_domain: str) -> tuple[str, float, dict]:
    prompt = AG2_PROMPT.format(query=query, base_domain=base_domain)
    llm_config = build_llm_config()

    agent = WebSurferAgent(
        name="schema_web_surfer",
        web_tool="browser_use",
        system_message=SCHEMA_SYSTEM_MESSAGE,
        llm_config=llm_config,
    )

    output_lines: list[str] = []
    cost = -1.0
    cost_breakdown = {
        "pricing_per_1m_tokens": TOKEN_PRICING_PER_1M,
        "token_usage": {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0},
        "computed_cost": -1.0,
    }
    try:
        chat_result = agent.run(
            message=prompt,
            tools=agent.tools,
            max_turns=30,
            user_input=False,
        )
        chat_result.process()
        # Use the documented per-agent usage methods (agent.get_actual_usage /
        # agent.get_total_usage) rather than chat_result.cost. These read
        # directly from agent.client.actual_usage_summary /
        # agent.client.total_usage_summary and always contain real token counts
        # regardless of whether the model is in AG2's internal price registry.
        cost_info = {
            "usage_including_cached_inference": agent.get_total_usage() or {},
            "usage_excluding_cached_inference": agent.get_actual_usage() or {},
        }
        cost_breakdown = compute_cost_from_usage(cost_info)
        cost = float(cost_breakdown["computed_cost"])
        for msg in chat_result.messages:
            print(msg)
            content = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", None)
            if content:
                output_lines.append(str(content))
        full_output = "\n".join(output_lines)
    except Exception as e:
        full_output = f"Failed to run AG2 WebSurferAgent: {e}"

    return full_output, cost, cost_breakdown


def parse_prediction(text: str) -> dict | None:
    """Extract the schema JSON from AG2 agent transcript."""
    ansi_escape = re.compile(r"\x1b\[[0-9;]*m")
    clean = ansi_escape.sub("", text)

    def extract_json_objects(s: str):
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

    for m in re.finditer(r"\{'reason':\s*'(.*?)'\}", clean, re.DOTALL):
        try:
            obj = json.loads(m.group(1))
            if "attributes" in obj:
                return obj
        except json.JSONDecodeError:
            pass

    for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", clean, re.DOTALL):
        try:
            obj = json.loads(m.group(1))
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
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0.0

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
    log_dir = RESULTS_DIR / f"ag2_{query_id}_{timestamp}"
    log_dir.mkdir(parents=True, exist_ok=True)

    print(f"[{query_id}] {query[:80]}...")
    stdout, cost, cost_breakdown = run_ag2(query, base_domain)

    with open(log_dir / "stdout.log", "w") as f:
        f.write(f"Cost: ${cost:.6f}\n\n{stdout}")

    prediction = parse_prediction(stdout)
    if prediction is None:
        print("  WARN: could not parse prediction")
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
        print(
            f"  pk     key_match={pk_eval['key_match']}  values_exact={pk_eval['values_exact']}  "
            f"value_recall={pk_eval['value_recall']}"
        )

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

    out_path = RESULTS_DIR / "ag2_all_results.json"
    with open(out_path, "w") as f:
        json.dump({"summary": summary, "results": all_results}, f, indent=2)

    print("\n=== Summary ===")
    print(json.dumps(summary, indent=2))
    print(f"\nFull results saved to {out_path}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AG2 schema generation baseline")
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
