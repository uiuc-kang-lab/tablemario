"""Stage 1: Primary-Key Identification.

A web-search-augmented planner that proposes the most likely primary-key column
candidates for a target table, along with the specific values the query is asking
for. The output is *advisory only* — Stage 2 verifies the column against the
actual portal contents.

Output schema:
  {
    "candidates": [
      {
        "key_column": "year",
        "reasoning": "The query asks 'before 2025', implying a time column.",
        "likely_values": [2022, 2017, 2009, 2003],
        "value_reasoning": "Reports published before 2025 found at the source.",
        "source_url": "https://..."
      },
      ...
    ]
  }
"""

import json
import os
import re
from pathlib import Path
from openai import OpenAI

try:
    from .utils.log import document_func_call
except ImportError:
    import sys
    sys.path.insert(0, str(Path(__file__).parent.parent))
    from mario.utils.log import document_func_call

MODEL = "gpt-5.4-2026-03-05"

SYSTEM_PROMPT = """\
You are a data schema expert. Given a natural-language query about a dataset, \
use the web search tool to browse the provided URL and identify the most likely \
primary key column candidates — the column whose values uniquely identify each row \
likely whose values the query is enumerating.

For each candidate output:
- key_column: the column name as it would appear in the dataset (snake_case preferred)
- reasoning: why this column is a good primary key for this query
- likely_values: the specific values the query refers to (list them explicitly when inferable)
- value_reasoning: how you determined those values
- source_url: the exact URL of the page on the website where the complete list of PK values \
can be found or filtered (e.g. an index page, category listing, or filtered results page). \
Must be a real URL you found while browsing — do NOT invent or guess. If you cannot find \
such a page, omit this field.

Return ONLY a valid JSON object with no additional text:
{
  "candidates": [
    {
      "key_column": "...",
      "reasoning": "...",
      "likely_values": [...],
      "value_reasoning": "...",
      "source_url": "https://..."
    }
  ]
}"""

USER_PROMPT = """\
Query: {query}
Base URL: {base_url}

Search the website to find the dataset and identify the most likely primary key \
column candidates and their values."""


def _parse_candidates(text: str) -> dict:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass
    return {"candidates": []}


def identify_primary_key(
    query: str,
    base_url: str,
    client: OpenAI | None = None,
    log_file: "Path | None" = None,
) -> dict:
    """Returns a dict with a 'candidates' list, each entry having:
      key_column, reasoning, likely_values, value_reasoning, source_url
    """
    if client is None:
        client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

    user_prompt = USER_PROMPT.format(query=query, base_url=base_url)
    resp = client.responses.create(
        model=MODEL,
        tools=[{"type": "web_search_preview"}],
        instructions=SYSTEM_PROMPT,
        input=user_prompt,
    )

    result = _parse_candidates(resp.output_text or "{}")
    if log_file is not None:
        document_func_call(log_file, "identify_primary_key", resp, user_prompt, result)
    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--query",    required=True)
    parser.add_argument("--base-url", default="")
    parser.add_argument("--api-key",  default=None)
    args = parser.parse_args()

    _client = OpenAI(api_key=args.api_key or os.environ.get("OPENAI_API_KEY"))
    out = identify_primary_key(args.query, args.base_url, client=_client)
    print(json.dumps(out, indent=2))
