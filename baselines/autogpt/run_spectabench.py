import os
import signal
import json
import re
import argparse
import subprocess
import threading
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
QUERIES_PATH = Path(__file__).parent.parent.parent / "spectabench" / "queries.json"
RESULTS_DIR = Path(__file__).parent / "results"
RESULTS_DIR.mkdir(exist_ok=True)

AUTOGPT_PROMPT = (
    'You are discovering the schema of a dataset to answer the following query: "{query}", '
    'starting from this base domain: "{base_domain}". '
    "Search the website to find the relevant dataset and extract its schema. "
    "When you are done, call the finish command and put ONLY this JSON object as the reason, with no other text: "
    '{{"attributes": ["col1", "col2", ...], "primary_key": {{"key_name": [val1, val2, ...]}}}} '
    "where attributes is the full list of column/field names and primary_key maps the key column "
    "name to the specific values relevant to the query. "
    "The finish reason must be the raw JSON object and nothing else. YOU HAVE TO PROVIDE AN OUTPUT - DO NOT ASK FOR ADDITIONAL INFO."
)


# ---------------------------------------------------------------------------
# AutoGPT runner
# ---------------------------------------------------------------------------

def run_autogpt(query: str, base_domain: str, query_id, timestamp: str) -> tuple[str, float]:
    prompt = AUTOGPT_PROMPT.format(query=query, base_domain=base_domain)

    workspace_id = f"schema_gen_{query_id}_{timestamp}"
    autogpt_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "AutoGPT", "original_autogpt"))
    autogpt_script = os.path.join(autogpt_dir, "autogpt.sh")

    cmd = [
        "bash",
        autogpt_script,
        "run",
        "--ai-task",
        prompt,
        "--skip-reprompt",
        "--workspace-id",
        workspace_id,
        "--skip-news",
        "--ai-role",
        "You are a seasoned digital assistant that is an expert in searching the web for data schemas.",
        "--continuous",
        "--log-level",
        "INFO",
        "--fast_llm",
        "gpt-5.4-2026-03-05",
        "--smart_llm",
        "gpt-5.4-2026-03-05",
        "--openai_cost_budget",
        "100",
    ]

    # Prepend local forge to PYTHONPATH so it takes precedence over any
    # editable install of forge from another location (e.g. reproducibility/code).
    local_forge = os.path.abspath(os.path.join(os.path.dirname(__file__), "AutoGPT", "forge"))
    env = os.environ.copy()
    env["PYTHONPATH"] = local_forge + os.pathsep + env.get("PYTHONPATH", "")
    env["LLAMAFILE_API_BASE"] = "http://localhost:1"  # refuse immediately, skip llamafile
    # Tells forge's _openai_base to flush live_metadata.json after every API call
    workspace_dir = os.path.join(
        autogpt_dir, "data", "agents", workspace_id, "workspace"
    )
    env["AUTOGPT_WORKSPACE_PATH"] = workspace_dir

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=autogpt_dir,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            start_new_session=True,
        )
        lines = []

        def _feed_stdin():
            try:
                while proc.poll() is None:
                    proc.stdin.write("\n")
                    proc.stdin.flush()
            except (BrokenPipeError, OSError):
                pass

        def _read():
            for line in proc.stdout:
                print(line, end="", flush=True)
                lines.append(line)

        threading.Thread(target=_feed_stdin, daemon=True).start()
        reader = threading.Thread(target=_read, daemon=True)
        reader.start()

        try:
            proc.wait(timeout=600)
        except subprocess.TimeoutExpired:
            # SIGTERM gives AutoGPT a chance to flush metadata.json before dying
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            lines.append("\n[TIMEOUT]\n")

        reader.join(timeout=10)
        stdout = "".join(lines)
    except Exception as e:
        stdout = f"Failed to run AutoGPT: {e}"

    # AutoGPT ≥0.5 nests workspaces under data/agents/<id>/workspace/environment/<id>/
    metadata_path = os.path.join(
        autogpt_dir, "data", "agents", workspace_id,
        "workspace", "environment", workspace_id, "metadata.json"
    )
    # Fallback 1: older layout
    if not os.path.exists(metadata_path):
        metadata_path = os.path.join(autogpt_dir, "environment", workspace_id, "metadata.json")
    # Fallback 2: live_metadata.json flushed after every API call (catches timeout/crash)
    live_metadata_path = os.path.join(
        autogpt_dir, "data", "agents", workspace_id, "workspace", "live_metadata.json"
    )
    cost = 0.0
    input_tokens = 0
    output_tokens = 0
    for path in [metadata_path, live_metadata_path]:
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    metadata = json.load(f)
                    cost = float(metadata.get("cost", 0.0))
                    input_tokens = int(metadata.get("input_tokens_used", 0))
                    output_tokens = int(metadata.get("output_tokens_used", 0))
                break  # prefer metadata.json; only use live if it's missing
            except Exception:
                pass
    return stdout, cost, input_tokens, output_tokens


def parse_prediction(text: str) -> dict | None:
    """Extract the schema JSON from AutoGPT stdout."""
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

    # 2. AutoGPT reason field (single-quoted dict)
    for m in re.finditer(r"\{'reason':\s*'(.*?)'\}", clean, re.DOTALL):
        try:
            obj = json.loads(m.group(1))
            if "attributes" in obj:
                return obj
        except json.JSONDecodeError:
            pass

    # 3. Last-resort: find anything that looks like our target between ```json ... ```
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
# Experiment runner
# ---------------------------------------------------------------------------

def run_experiment(query_id: str, queries: dict) -> dict:
    if query_id not in queries:
        raise KeyError(f"Query ID '{query_id}' not found in queries.json")

    entry = queries[query_id]
    query = entry["query"]
    base_domain = entry["base_url"]
    gt_attrs = entry["columns"]
    gt_pk = entry["primary_key"]

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = RESULTS_DIR / f"autogpt_{query_id}_{timestamp}"
    log_dir.mkdir(parents=True, exist_ok=True)

    print(f"[{query_id}] {query[:80]}...")
    stdout, cost, input_tokens, output_tokens = run_autogpt(query, base_domain, query_id, timestamp)
    print(f"  cost  ${cost:.6f}  (input={input_tokens}  output={output_tokens})")

    # Save raw log
    with open(log_dir / "stdout.log", "w") as f:
        f.write(f"Cost: ${cost:.6f}  input_tokens={input_tokens}  output_tokens={output_tokens}\n\n{stdout}")

    prediction = parse_prediction(stdout)
    if prediction is None:
        print(f"  WARN: could not parse prediction")
        result = {
            "query_id": query_id,
            "query": query,
            "base_url": base_domain,
            "gt": {"columns": gt_attrs, "primary_key": gt_pk},
            "prediction": None,
            "parse_error": True,
            "cost": cost,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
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
            "gt": {"columns": gt_attrs, "primary_key": gt_pk},
            "prediction": {"attributes": pred_attrs, "primary_key": pred_pk},
            "cost": cost,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "eval": {
                "attributes": attr_eval,
                "primary_key": pk_eval,
            },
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


def run_all(queries: dict, target_ids: set[str] | None = None) -> None:
    all_results = {}
    agg_attr = {"recall": [], "precision": [], "f1": []}
    agg_pk = {"key_match": [], "values_exact": [], "value_recall": []}

    for qid in queries:
        if target_ids is not None and qid not in target_ids:
            continue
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

    out_path = RESULTS_DIR / "autogpt_all_results.json"
    with open(out_path, "w") as f:
        json.dump({"summary": summary, "results": all_results}, f, indent=2)

    print("\n=== Summary ===")
    print(json.dumps(summary, indent=2))
    print(f"\nFull results saved to {out_path}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AutoGPT schema generation baseline")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--id", type=str, help="Single query ID to run (e.g., 1)")
    group.add_argument("--ids", nargs="+", metavar="ID_OR_RANGE",
                       help="IDs or ranges to run, e.g. --ids 76-100 63 64 65")
    group.add_argument("--all", action="store_true", help="Run all queries")
    args = parser.parse_args()

    with open(QUERIES_PATH, "r") as f:
        queries = json.load(f)

    if args.all:
        run_all(queries)
    elif args.ids:
        run_all(queries, target_ids=parse_ids(args.ids))
    else:
        result = run_experiment(args.id, queries)
        print(json.dumps(result, indent=2))
