"""
Generate only queries_umbrella_term.json.

For each query ID:
  - reads the original query + metadata from queries_original.json
  - reads the GT schema columns from sodium/sodium-bench/schema/{id}.csv
  - calls GPT-5.4 to produce ONE umbrella term that generically describes
    the non-key columns
  - writes the result to queries_umbrella_term.json
"""

import json
import os
import csv
from pathlib import Path
from openai import OpenAI

MODEL = "gpt-5.4-2026-03-05"

QUERIES_PATH = Path(__file__).parent.parent / "sodium" / "sodium-bench" / "queries.json"
SCHEMA_DIR = Path(__file__).parent.parent / "sodium" / "sodium-bench" / "schema"
OUTPUT_PATH = Path(__file__).parent / "queries_umbrella_term.json"

SYSTEM_PROMPT = """\
You are a data schema analyst. Given a list of dataset column names, return ONE single umbrella term
that naturally and generically describes what all those columns collectively represent.

Rules:
- Return ONLY the umbrella term — a short noun phrase, no punctuation, no explanation.
- Do NOT list or reference individual column names.
- The term should be something a non-technical analyst would naturally use.
"""


def get_columns(qid: str) -> list:
    schema_file = SCHEMA_DIR / f"{qid}.csv"
    if not schema_file.exists():
        return []
    with open(schema_file, newline="", encoding="utf-8") as f:
        header = next(csv.reader(f), [])
    return header


def build_prompt(original_query: str, columns: list, primary_key: str) -> str:
    non_pk_cols = [c for c in columns if c.lower() != primary_key.lower()]
    cols_str = ", ".join(f'"{c}"' for c in non_pk_cols) if non_pk_cols else "(none found)"
    return (
        f"Dataset context: {original_query}\n\n"
        f"Non-key columns: {cols_str}\n\n"
        "Return ONE umbrella term that describes all these columns collectively."
    )


def get_umbrella_term(client: OpenAI, original_query: str, columns: list, primary_key: str) -> str:
    prompt = build_prompt(original_query, columns, primary_key)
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
                {"role": "user", "content": prompt},
            ],
        )
        return (response.choices[0].message.content or "").strip()


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", type=str, default=None, help="Single query ID to process")
    args = parser.parse_args()

    api_key = os.environ.get("OPENAI_API_KEY")
    client = OpenAI(api_key=api_key)

    with open(QUERIES_PATH, encoding="utf-8") as f:
        queries = json.load(f)

    if OUTPUT_PATH.exists():
        with open(OUTPUT_PATH, encoding="utf-8") as f:
            umbrella = json.load(f)
    else:
        umbrella = {}

    target_ids = [args.id] if args.id else list(queries.keys())
    failed = []

    for qid, entry in queries.items():
        if qid not in target_ids:
            continue

        original_query = entry.get("query", "")
        primary_key = entry.get("primary_key", "")
        columns = get_columns(qid)

        if not columns:
            print(f"[{qid}] WARN: no schema file — skipping")
            continue

        print(f"[{qid}] {original_query[:70]}...")
        print(f"      columns: {columns}")

        try:
            umbrella_term = get_umbrella_term(client, original_query, columns, primary_key)
            print(f"      → {umbrella_term}")
        except Exception as e:
            print(f"      ERROR: {e}")
            failed.append(qid)
            continue

        umbrella[qid] = {
            "original_query": original_query,
            "umbrella_term": umbrella_term,
            "columns": columns,
        }

        with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
            json.dump(umbrella, f, indent=2, ensure_ascii=False)

    print(f"\nDone. {len(umbrella)} queries written to {OUTPUT_PATH}")
    if failed:
        print(f"Failed IDs: {failed}")


if __name__ == "__main__":
    main()