from pathlib import Path

from utils.log import document_func_call
from web_explorer.page_explorer import inspect_schema_page

MODEL = "gpt-5.4-2026-03-05"

# ---------------------------------------------------------------------------
# Schema discovery agent
# ---------------------------------------------------------------------------

def schema_agent(query, base_url, output_folder, client, k=10, max_depth=5):
    """BFS-based agent that discovers dataset schema (attributes + primary key).
    Writes its trace to ``<output_folder>/trace.jsonl``."""
    from utils.prompt import SCHEMA_URL_FINDER_SORT
    from utils.lib import parse_result_from_content_list

    log_dir = Path(output_folder)
    log_dir.mkdir(parents=True, exist_ok=True)

    if not base_url.startswith(("http://", "https://")):
        base_url = "https://" + base_url

    visited = set()
    current_level = [{"url": base_url, "text": ""}]
    log_file = log_dir / "trace.jsonl"

    for depth in range(max_depth + 1):
        if not current_level:
            break

        print(f"  [depth {depth}] exploring {len(current_level)} URL(s)")

        if depth > 0:
            candidates_str = "\n".join(
                f"- {u['url']}: {u.get('text', '')}" if isinstance(u, dict) else f"- {u}"
                for u in current_level[:60]
            )
            prompt = SCHEMA_URL_FINDER_SORT.format(
                candidate_urls=candidates_str, query=query, base_url=base_url, k=k,
            )
            resp = client.chat.completions.create(
                model=MODEL, messages=[{"role": "user", "content": prompt}],
            )
            ranked = parse_result_from_content_list(resp.choices[0].message.content or "", "res") or []
            document_func_call(log_file, "schema_rank_urls", resp, prompt)
            current_level = [{"url": u, "text": ""} for u in ranked]

        next_level_links = []

        for entry in current_level:
            url = entry["url"] if isinstance(entry, dict) else entry
            if url in visited:
                continue
            visited.add(url)

            result, links = inspect_schema_page(url, log_file, query, base_url, client)

            if isinstance(result, dict) and "attributes" in result:
                return result
            elif result == -1:
                continue
            else:
                next_level_links.extend(links)

        current_level = [l for l in next_level_links if l["url"] not in visited]

    return {"attributes": [], "primary_key": {}}