"""
Eval script for end-to-end SpecTabular runs.

Ground truth comes from spectabench/queries.json. Predictions come from
spectabench/results/<model_name>_results.json with shape:

    {"results": {qid: {"prediction": {"attributes": [...],
                                       "primary_key": {key: [vals]}}}, ...}}
(A bare {qid: {"prediction": ...}} mapping at the top level also works.)

Output is written to:
    spectabench/eval_<model_name>_results.json

Metrics per query:
  - pk_exact_accuracy   (1 if the predicted PK list matches the GT PK list exactly
                         after string normalisation, else 0)
  - pk_llm_accuracy     (1 if an LLM judge confirms every GT value is matched, else 0)
  - attr_exact_recall   (fraction of GT columns whose normalised form appears in
                         the predicted attributes)
  - attr_llm_recall     (fraction of GT columns covered by an LLM judge)

Summary aggregates each per-query metric by macro-mean.

Usage:
  python eval.py --model sodium-agent                          # all queries (fresh run)
  python eval.py --model autogpt --ids 5 13 16-20              # patches subset into existing file
  python eval.py --model autogpt --ids 5 13 16-20 --replace    # overwrites existing file with subset
"""

import argparse, json, os, re
from pathlib import Path
from openai import OpenAI

API_KEY = os.environ.get("OPENAI_API_KEY")

ROOT         = Path(__file__).parent
RESULTS_DIR  = ROOT / "results"
QUERIES_FILE = ROOT / "queries.json"
JUDGE_MODEL  = "gpt-4o"

client = OpenAI(api_key=API_KEY)


# ── helpers ────────────────────────────────────────────────────────────────

def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def exact_pk_accuracy(gt_vals: list, pred_vals: list) -> int:
    """1 if the entire PK list matches after normalisation, else 0."""
    return int({norm(v) for v in gt_vals} == {norm(v) for v in pred_vals})


def exact_attr_recall(gt_cols: list, pred_attrs: list) -> float:
    pn = {norm(a) for a in pred_attrs}
    matched = sum(1 for c in gt_cols if norm(c) in pn)
    return round(matched / len(gt_cols), 4) if gt_cols else 0.0


def llm_pk_eval(gt_vals: list, pred_vals: list) -> dict:
    """
    Loose: values match if they refer to the same entity in any reasonable format.
    snake_case, natural language, abbreviations, prefixes all treated as equivalent.
    Returns {"accuracy": 0 or 1, "matched": [...], "not_matched": [...]} —
    accuracy is 1 iff every ground-truth value is matched.
    """
    prompt = f"""\
You are comparing two lists of primary-key values for a dataset.
Ground-truth values: {json.dumps(gt_vals)}
Predicted values:    {json.dumps(pred_vals)}

For each ground-truth value decide whether ANY predicted value refers to the
SAME entity. Be VERY generous with format differences:
- snake_case matches natural language: "1m_springboard" = "Women's 1m Springboard"
- singular/plural: "scorer" = "Scorers", "digger" = "Diggers"
- numeric IDs match equivalent names: 100377 matches "Beef, short loin (NY strip steak), raw"
  if there is contextual evidence they refer to the same item
- case, punctuation, accents, underscores, spaces are all ignored
- abbreviated forms match full forms: "porterhouse" matches the full product name
- a predicted value that is a substring or superstring of the GT value counts as a match
- gender/category prefixes are irrelevant: "Women's 1m Springboard" = "1m_springboard"
- date format differences are always equivalent: "February" = "2025-02" = "02" = "Feb",
  "March" = "2025-03", etc. Month name ↔ YYYY-MM ↔ month number always match.
- year formats match: "2023" = "FY2023" = "FY 2023" = "fiscal_year_2023"
- ordinal/label prefixes are irrelevant: "Stage 1" = 1, "Stage 2" = 2, "Round 3" = 3,
  "Phase 1" = 1 — a label containing a number matches the bare number
- punctuation variants are equivalent: "ICESat-GLAS" = "ICESat/GLAS" = "ICESat GLAS"

Only mark as NOT matched if the predicted values clearly refer to a completely
different entity or concept with no reasonable overlap.

Return ONLY valid JSON:
{{"matched": ["gt_val1", ...], "not_matched": ["gt_val2", ...]}}"""

    resp = client.chat.completions.create(
        model=JUDGE_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0,
        response_format={"type": "json_object"},
    )
    try:
        d = json.loads(resp.choices[0].message.content)
        matched     = d.get("matched", [])
        not_matched = d.get("not_matched", [])
        accuracy    = int(bool(gt_vals) and not not_matched and len(matched) >= len(gt_vals))
        return {"accuracy": accuracy, "matched": matched, "not_matched": not_matched}
    except Exception as e:
        return {"accuracy": 0, "error": str(e)}


def llm_attr_eval(gt_cols: list, pred_attrs: list) -> dict:
    """
    Very loose: a GT column is covered if ANY predicted attribute could
    plausibly represent it (synonyms, abbreviations, prefixed versions, etc.).
    """
    prompt = f"""\
You are checking whether predicted dataset attributes cover ground-truth column names.
Ground-truth columns: {json.dumps(gt_cols)}
Predicted attributes: {json.dumps(pred_attrs)}

For EACH ground-truth column decide whether ANY predicted attribute could
plausibly represent it. Be VERY generous:

General rules:
- "year" is covered by "publication_year", "calendar_year", "fiscal_year", "date_published", "year_of_survey"
- "name" is covered by "dataset_name", "title", "label", "site_name"
- "citation" is covered by "reference", "cite", "bib", "source_citation"
- Partial overlaps count (e.g. "spatial_coverage" covers "coverage")
- Singular/plural, snake_case vs natural language, abbreviated vs full — all count

Aggregate/umbrella attributes:
- A broad attribute like "coverage_and_methodology" or "methodology" covers ALL of:
  "spatial_units", "observation_units", "observation_unit_location", "time_dimensions",
  "sampling_procedures", "data_format", "kind_of_data", "method_of_data_collection",
  "population", "geographic_coverage", "coverage"
- A "summary" or "abstract" attribute covers "kind_of_data", "population", "description"
- "sponsors_and_contributors" or "data_creator_s" covers "depositor", "contributor", "creator"

Unit columns:
- Any GT column ending in "_unit" or "_units" is COVERED if the predicted attrs include
  the corresponding measurement/value column. Examples:
  "temperature_unit" → covered by "average_temperature", "temperature", "temp_celsius"
  "precipitation_unit" → covered by "total_precipitation", "rainfall", "precipitation"
  "carbohydrates_unit" → covered by "carbohydrates_average_amount", "carbohydrates"
  Units are considered implicit in the measurement column.

Source/data link columns:
- Columns like "fns_data_sets", "source_data", "dataset_link", "data_files" are covered by
  ANY predicted attribute that refers to data, resources, files, analysis, or source materials:
  "resource_and_data", "data_and_research", "analysis_files", "related_content", "resources",
  "ebt_transaction_records", "data_downloads", "datasets", "appendices", "final_report"

Mark as covered if there is any reasonable semantic overlap.

Return ONLY valid JSON:
{{"match_log": [{{"gt": "col", "matched_pred": "attr_or_null"}}]}}"""

    resp = client.chat.completions.create(
        model=JUDGE_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0,
        response_format={"type": "json_object"},
    )
    try:
        d      = json.loads(resp.choices[0].message.content)
        log    = d.get("match_log", [])
        n_hit  = sum(1 for e in log if e.get("matched_pred") not in (None, "null", ""))
        recall = n_hit / len(gt_cols) if gt_cols else 0.0
        return {"recall": round(recall, 4), "match_log": log}
    except Exception as e:
        return {"recall": 0.0, "error": str(e)}


# ── args ───────────────────────────────────────────────────────────────────

parser = argparse.ArgumentParser(
    formatter_class=argparse.RawDescriptionHelpFormatter,
    description=(
        "Score end-to-end SpecTabular predictions.\n"
        "Reads:  spectabench/results/<model>_results.json\n"
        "Writes: spectabench/eval_<model>_results.json"
    ),
)
parser.add_argument("--model", required=True,
                    help="Model / agent name. The script reads "
                         "spectabench/results/<model>_results.json and writes "
                         "spectabench/eval_<model>_results.json. "
                         "Examples: tablemario, sodium-agent, autogpt, crewai, "
                         "ag2, autogen, gpt_websearch.")
parser.add_argument("--ids", nargs="+", metavar="ID_OR_RANGE",
                    help="IDs or ranges to (re-)evaluate, e.g. --ids 5 13 16-20. "
                         "By default the run patches the existing eval output file "
                         "in place. Omit to evaluate every qid in the predictions file.")
parser.add_argument("--replace", action="store_true",
                    help="Overwrite the existing eval output file instead of patching "
                         "new scores into it. Has no effect when no prior file exists.")
args = parser.parse_args()


def parse_ids(tokens):
    if not tokens:
        return None
    out = set()
    for t in tokens:
        if "-" in t:
            lo, hi = t.split("-", 1)
            out.update(str(i) for i in range(int(lo), int(hi) + 1))
        else:
            out.add(t)
    return out


ID_SUBSET = parse_ids(args.ids)

IN_FILE  = RESULTS_DIR / f"{args.model}_results.json"
OUT_FILE = ROOT / f"eval_{args.model}_results.json"

if not IN_FILE.exists():
    raise FileNotFoundError(
        f"Predictions not found: {IN_FILE}\n"
        f"Place the aggregated predictions for model {args.model!r} at this path "
        f"(shape: {{'results': {{qid: {{'prediction': ...}}}}}}) and re-run."
    )
if not QUERIES_FILE.exists():
    raise FileNotFoundError(f"Ground-truth queries file not found: {QUERIES_FILE}")

raw      = json.loads(IN_FILE.read_text())
results  = raw["results"] if isinstance(raw, dict) and "results" in raw else raw
queries  = json.loads(QUERIES_FILE.read_text())


# ── main eval loop ──────────────────────────────────────────────────────────

# When --ids is given, patch into existing eval output so we don't drop
# previously-evaluated queries. A full run (no --ids) starts fresh, as does
# any run with --replace.
if ID_SUBSET is not None and OUT_FILE.exists() and not args.replace:
    _existing = json.loads(OUT_FILE.read_text())
    per_query = _existing.get("per_query", {})
    print(f"Loaded {len(per_query)} existing query evals; will rerun {sorted(ID_SUBSET, key=int)}")
else:
    per_query = {}

qids_to_eval = sorted(results.keys(), key=lambda x: int(x))
if ID_SUBSET is not None:
    qids_to_eval = [q for q in qids_to_eval if q in ID_SUBSET]

n_total = len(qids_to_eval)
done = 0

for qid in qids_to_eval:
    entry = results[qid]
    done += 1
    print(f"[{done}/{n_total}] Q{qid}", flush=True)

    if qid not in queries:
        print(f"  WARN: qid {qid!r} not found in {QUERIES_FILE.name}; skipping")
        continue

    gt           = queries[qid]
    gt_pk        = gt.get("primary_key") or {}
    gt_pk_col    = next(iter(gt_pk), None)
    gt_pk_vals   = gt_pk.get(gt_pk_col, []) if gt_pk_col else []
    gt_cols      = gt.get("columns") or gt.get("attributes") or []

    pred         = entry.get("prediction") or {}
    pred_attrs   = pred.get("attributes") or []
    pred_pk      = pred.get("primary_key") or {}
    pred_pk_col  = next(iter(pred_pk), None)
    pred_pk_vals = pred_pk.get(pred_pk_col, []) if pred_pk_col else []

    pk_exact  = exact_pk_accuracy(gt_pk_vals, pred_pk_vals)
    ae_recall = exact_attr_recall(gt_cols, pred_attrs)

    print(f"  → LLM PK eval …", flush=True)
    pk_llm  = llm_pk_eval(gt_pk_vals, pred_pk_vals)
    print(f"  → LLM attr eval …", flush=True)
    attr_llm = llm_attr_eval(gt_cols, pred_attrs)

    record = {
        "qid":                 qid,
        "pred_pk_col":         pred_pk_col,
        "pred_pk_vals":        pred_pk_vals,
        "gt_pk_col":           gt_pk_col,
        "gt_pk_vals":          gt_pk_vals,
        "pred_attrs":          pred_attrs,
        "gt_cols":             gt_cols,
        "pk_exact_accuracy":   pk_exact,
        "pk_llm_accuracy":     pk_llm["accuracy"],
        "pk_llm_matched":      pk_llm.get("matched", []),
        "pk_llm_not_matched":  pk_llm.get("not_matched", []),
        "attr_exact_recall":   ae_recall,
        "attr_llm_recall":     attr_llm["recall"],
        "attr_llm_match_log":  attr_llm.get("match_log", []),
    }

    per_query[qid] = record

    print(f"  pk_exact_acc={record['pk_exact_accuracy']}  "
          f"pk_llm_acc={record['pk_llm_accuracy']}  "
          f"attr_exact={record['attr_exact_recall']:.3f}  "
          f"attr_llm={record['attr_llm_recall']:.3f}")


def mean(lst): return round(sum(lst) / len(lst), 4) if lst else 0.0


def compute_summary(pq: dict) -> dict:
    pk_exact = [q["pk_exact_accuracy"] for q in pq.values()]
    pk_llm   = [q["pk_llm_accuracy"]   for q in pq.values()]
    ae       = [q["attr_exact_recall"] for q in pq.values()]
    al       = [q["attr_llm_recall"]   for q in pq.values()]

    return {
        "model":              args.model,
        "n_queries":          len(pq),
        "pk_exact_accuracy":  mean(pk_exact),
        "pk_llm_accuracy":    mean(pk_llm),
        "attr_exact_recall":  mean(ae),
        "attr_llm_recall":    mean(al),
    }


summary = compute_summary(per_query)

output = {"summary": summary, "per_query": per_query}
OUT_FILE.write_text(json.dumps(output, indent=2, ensure_ascii=False))

print("\n── SUMMARY ──────────────────────────────────────────")
print(f"  Model: {args.model}")
print(f"  Queries evaluated: {summary['n_queries']}")
print()
print(f"  PK   exact_accuracy={summary['pk_exact_accuracy']:.4f}  "
      f"llm_accuracy={summary['pk_llm_accuracy']:.4f}")
print(f"  Attr exact_recall={summary['attr_exact_recall']:.4f}  "
      f"llm_recall={summary['attr_llm_recall']:.4f}")
print(f"\nSaved → {OUT_FILE}")
