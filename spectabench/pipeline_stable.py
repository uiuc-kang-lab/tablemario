"""
Stability classifier for naturalized queries.

Reads queries_natural.json and classifies each natural_query:
  - stable:   the time scope is fixed and will return the same answer at any future date
  - unstable: contains temporal references that drift over time (e.g. "latest", "recent N years")

Output: queries_stability.json
  Per entry: natural_query, stable (bool), reason (str)
"""

import json
import os
import argparse
from pathlib import Path
from openai import OpenAI

MODEL = "gpt-5.4-2026-03-05"

INPUT_PATH  = Path(__file__).parent / "queries_natural.json"
OUTPUT_PATH = Path(__file__).parent / "queries_stability.json"

SYSTEM_PROMPT = """\
You are a query stability classifier. Given a data query, decide whether its temporal
scope is STABLE or UNSTABLE.

STABLE means: the query refers to a fixed, closed time range or snapshot that will
return the same answer regardless of when it is evaluated in the future.
Examples of stable references:
  - exact years: "in 2003, 2009, 2017, and 2022"
  - closed ranges: "from 2010 to 2023"
  - named fixed rounds: "round 3 of the PMA survey"
  - "before 2025" combined with fixed criteria that do not shift

UNSTABLE means: the query contains temporal language that drifts as time passes,
so the answer today may differ from the answer next year.
Examples of unstable references:
  - "latest", "most recent", "current", "now", "today"
  - "recent N years" without a fixed anchor year
  - "most complete available", "up to date"
  - "as of [relative date]" without a fixed calendar date
  - filter conditions that depend on a live metric (e.g. "latest fertility rate")

Return a JSON object with exactly three fields:
  "stable": true or false
  "reason": one or two sentences explaining the decision, quoting the specific phrase(s) that make it stable or unstable.
  "suggestion": if stable is true, set this to null. If stable is false, provide a concise rewrite of ONLY the unstable phrase(s) that would make the query stable, without changing anything else. Do not rewrite the full query — just show what the problematic part should become."""


def build_prompt(natural_query: str) -> str:
    return f'Query: "{natural_query}"\n\nClassify the temporal stability of this query.'


def call_gpt(client: OpenAI, prompt: str) -> dict:
    if hasattr(client, "responses"):
        response = client.responses.create(
            model=MODEL,
            instructions=SYSTEM_PROMPT,
            input=prompt,
        )
        raw = response.output_text.strip()
    else:
        response = client.chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user",   "content": prompt},
            ],
        )
        raw = (response.choices[0].message.content or "").strip()

    # Parse JSON from response
    import re
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass
    return {"stable": None, "reason": f"parse error — raw: {raw[:200]}"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", type=str, default=None, help="Single query ID to classify, e.g. 1")
    args = parser.parse_args()

    api_key=os.environ.get("OPENAI_API_KEY")
    client = OpenAI(api_key=api_key)

    with open(INPUT_PATH, encoding="utf-8") as f:
        queries = json.load(f)

    if OUTPUT_PATH.exists():
        with open(OUTPUT_PATH, encoding="utf-8") as f:
            output = json.load(f)
    else:
        output = {}

    target_ids = [args.id] if args.id else list(queries.keys())
    failed = []

    for qid, entry in queries.items():
        if qid not in target_ids:
            continue

        natural_query = entry.get("natural_query", "")
        if not natural_query:
            print(f"[{qid}] SKIP: no natural_query")
            continue

        print(f"[{qid}] {natural_query[:100]}")

        try:
            result = call_gpt(client, build_prompt(natural_query))
            stable = result.get("stable")
            reason = result.get("reason", "")
            label = "STABLE" if stable else "UNSTABLE"
            print(f"      {label}: {reason[:120]}")
        except Exception as e:
            print(f"      ERROR: {e}")
            failed.append(qid)
            result = {"stable": None, "reason": str(e)}

        output[qid] = {
            "natural_query": natural_query,
            "stable":        result.get("stable"),
            "reason":        result.get("reason", ""),
            "suggestion":    result.get("suggestion"),
        }

        with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
            json.dump(output, f, indent=2, ensure_ascii=False)

    # Print summary
    evaluated = [v for v in output.values() if v["stable"] is not None]
    n_stable   = sum(1 for v in evaluated if v["stable"])
    n_unstable = sum(1 for v in evaluated if not v["stable"])
    print(f"\n=== Summary: {n_stable} stable, {n_unstable} unstable, {len(failed)} errors ===")
    print(f"Results saved to {OUTPUT_PATH}")

    if failed:
        print(f"Failed IDs: {failed}")


if __name__ == "__main__":
    main()
