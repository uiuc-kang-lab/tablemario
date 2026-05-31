"""
Naturalize queries from queries_manual.json (entries with "manual_query").
Applies only the naturalisation step — no temporal stabilisation.

Input:  queries_manual.json  (fields: manual_query, umbrella_term, columns, primary_key, ...)
Output: queries_natural.json (fields: original_query, manual_query, umbrella_term,
                                      natural_query, columns, primary_key, base_url)
"""

import json
import os
import argparse
from pathlib import Path
from openai import OpenAI

MODEL = "gpt-5.4-2026-03-05"

INPUT_PATH  = Path(__file__).parent / "queries_manual.json"
OUTPUT_PATH = Path(__file__).parent / "queries_natural.json"

SYSTEM_PROMPT = """\
You are a query naturalisation assistant. You will be given a query that was constructed
by mechanically substituting an umbrella term for a set of dataset columns. Your job is
to rewrite it so it reads as a fluent, natural question that an analyst would actually ask.

Rules:
- Keep the umbrella term. Do NOT replace it with column names.
- Keep all specific entities, years, countries, seasons, rounds, and temporal qualifiers exactly as-is.
- Fix any awkward phrasing so the sentence flows naturally.
- Return ONLY the rewritten query as a plain string. No JSON, no explanation, no quotes."""


def build_prompt(manual_query: str, umbrella_term: str, columns: list) -> str:
    non_key_cols = columns[1:] if columns else []
    cols_str = ", ".join(f'"{c}"' for c in non_key_cols) if non_key_cols else "(none)"
    return (
        f"Umbrella term used: \"{umbrella_term}\"\n"
        f"Columns it replaces (do NOT reveal these): {cols_str}\n\n"
        f"Query to naturalise:\n{manual_query}\n\n"
        "Rewrite it as a fluent, natural question keeping the umbrella term intact."
    )


def call_gpt(client: OpenAI, prompt: str) -> str:
    if hasattr(client, "responses"):
        response = client.responses.create(
            model=MODEL,
            instructions=SYSTEM_PROMPT,
            input=prompt,
        )
        return response.output_text.strip()
    else:
        response = client.chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user",   "content": prompt},
            ],
        )
        return (response.choices[0].message.content or "").strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", type=str, default=None, help="Single query ID to process, e.g. 1")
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

        manual_query = entry.get("manual_query", "")
        if not manual_query:
            print(f"[{qid}] SKIP: no manual_query")
            continue

        umbrella    = entry.get("umbrella_term", "")
        columns     = entry.get("columns", [])
        primary_key = entry.get("primary_key", {})
        base_url    = entry.get("base_url", "")
        original    = entry.get("original_query", "")

        print(f"[{qid}] {manual_query[:100]}")

        try:
            prompt = build_prompt(manual_query, umbrella, columns)
            natural = call_gpt(client, prompt)
            print(f"      → {natural[:100]}")
        except Exception as e:
            print(f"      ERROR: {e}")
            failed.append(qid)
            natural = manual_query

        output[qid] = {
            "original_query": original,
            "manual_query":   manual_query,
            "umbrella_term":  umbrella,
            "natural_query":  natural,
            "columns":        columns,
            "primary_key":    primary_key,
            "base_url":       base_url,
        }

        with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
            json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"\nDone. {len(output)} entries written to {OUTPUT_PATH}")
    if failed:
        print(f"Failed IDs (kept manual_query): {failed}")


if __name__ == "__main__":
    main()
