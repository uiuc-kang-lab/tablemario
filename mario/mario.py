"""Mario orchestrator: the three-stage table-specification pipeline.

Implements the system described in paper/tex/04method.tex:

1. Stage 1 — Primary-Key Identification (pk_identification.py): a
   web-search-augmented planner proposes the most likely primary-key column.

2. Stage 2 — Primary-Key Value Search (pk_value_search.py): an ATP-BFS over
   ``base_url`` confirms the column the portal actually organises data by,
   enumerates its complete value set, and records the filter/listing page on
   which the values were found.

3. Stage 3 — Attribute Generation (attribute.py): sample-page discovery
   (handled in this file via ranking + reasonability checks + a deeper drill)
   followed by attribute cataloguing across the chosen sample pages.

Returns
-------
{
  "primary_key": {"key_column": str|None, "values": list, "source_url": str|None},
  "attributes":  [snake_case field names],
  "sample_urls": [URLs used for attribute discovery],
}
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

from openai import OpenAI

from .pk_identification import identify_primary_key
from .pk_value_search import inspect_pk_page
from .attribute import inspect_attr_page
from .utils.prompt import PK_VAL_URL_FINDER_SORT, SAMPLE_URL_FINDER_SORT, SAMPLE_REASONABILITY_CHECK, SAMPLE_PAGE_LINK_SELECT
from .utils.lib import parse_result_from_content_list
from .utils.log import document_func_call
from .static_explorer import get_static_content
from .dynamic_explorer import extract_links_from_page
from .utils.dynamic_explorer_tools import load_page

MODEL       = "gpt-5.4-2026-03-05"
MAX_DEPTH   = 5
K           = 8
MIN_SAMPLES = 2

# ---------------------------------------------------------------------------
# URL ranking (with optional PK hints)
# ---------------------------------------------------------------------------

_HINT_SUFFIX = """
PK Hints (from web search — advisory only, verify from page content):
  Suggested key column : {key_column}
Prefer URLs that are likely to contain records for the suggested key column,
but do not discard other relevant URLs solely on this basis.
"""


_JUNK_EXTS  = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".pdf"}
_JUNK_HOSTS = {"youtube.com", "www.youtube.com", "linkedin.com", "www.linkedin.com",
               "twitter.com", "www.twitter.com", "facebook.com", "www.facebook.com",
               "instagram.com", "www.instagram.com", "bsky.app", "open.spotify.com",
               "zenodo.org", "spotify.com"}
_JUNK_PATH_FRAGMENTS = ("/app/uploads/", "/app/themes/", "/assets/", "cookie-policy",
                        "privacy-policy", "terms-and-conditions", "accessibility",
                        "myaccount/login", "localhost")
# Fragment-only accessibility/skip-nav anchors that appear on nearly every page
_JUNK_FRAGMENTS = {
    "main-content", "main", "content", "menu", "pagetop", "top", "header", "footer",
    "navigation", "nav", "subnav-list", "site-header-offcanvas", "site-search-modal",
    "main-region",
}


def _is_junk_url(url: str) -> bool:
    from urllib.parse import urlparse
    try:
        p = urlparse(url)
        if any(url.lower().endswith(ext) for ext in _JUNK_EXTS):
            return True
        host = p.netloc.lstrip("www.")
        if any(host == h.lstrip("www.") for h in _JUNK_HOSTS):
            return True
        if any(frag in p.path for frag in _JUNK_PATH_FRAGMENTS):
            return True
        if p.fragment and p.fragment.lower() in _JUNK_FRAGMENTS:
            return True
    except Exception:
        pass
    return False


def _rank_urls(
    candidate_links: list[dict],
    query: str,
    base_url: str,
    client: OpenAI,
    log_file: Path,
    k: int = K,
    pk_hints: dict | None = None,
) -> list[str]:
    def _fmt(u):
        level = f"[L{u.get('depth', 0)}] "
        raw_text = u.get("text", "").strip()
        text = f"**{raw_text}**" if u.get("is_bold") and raw_text else raw_text
        return f"- {level}{u['url']}" + (f" | {text}" if text else "")
    filtered = [u for u in candidate_links if not _is_junk_url(_url(u))]
    candidates_str = "\n".join(_fmt(u) for u in filtered)
    prompt = PK_VAL_URL_FINDER_SORT.format(
        candidate_urls=candidates_str, query=query, base_url=base_url, k=k,
    )
    if pk_hints and pk_hints.get("key_column"):
        prompt += _HINT_SUFFIX.format(key_column=pk_hints["key_column"])
    resp = client.chat.completions.create(
        model=MODEL, messages=[{"role": "user", "content": prompt}],
    )
    ranked = parse_result_from_content_list(resp.choices[0].message.content or "", "res") or []
    document_func_call(log_file, "rank_urls", resp, prompt, {"ranked": ranked})
    return ranked


def _url(entry) -> str:
    return entry["url"] if isinstance(entry, dict) else entry


# ---------------------------------------------------------------------------
# Stage 1: PK identification (advisory)
# ---------------------------------------------------------------------------

def _get_pk_hints(query: str, base_url: str, client: OpenAI, log_file: Path) -> dict:
    """
    Call pk_identification.identify_primary_key and return the top candidate
    as a hints dict {key_column, likely_values}, or {} on failure.
    """
    try:
        result = identify_primary_key(query, base_url, client, log_file=log_file)
        candidates = result.get("candidates", [])
        if candidates:
            top = candidates[0]
            print(f"  [hints] suggested key_column={top.get('key_column')!r}  ")
            return {
                "key_column":    top.get("key_column"),
                "likely_values": top.get("likely_values", []),
                "source_url":    top.get("source_url"),
            }
    except Exception as e:
        print(f"  [hints] failed: {e}")
    return {}


# ---------------------------------------------------------------------------
# Stage 2: PK value search
# ---------------------------------------------------------------------------

def _find_pk(
    query: str,
    base_url: str,
    client: OpenAI,
    log_file: Path,
    pk_hints: dict,
    max_depth: int = MAX_DEPTH,
    k: int = K,
) -> dict:
    """BFS to enumerate the primary key column and its values.
    Returns {key_column, values, source_url} where source_url is the filter page.
    """
    visited: set[str] = set()
    hints_src = pk_hints.get("source_url")
    current_level = [{"url": base_url, "text": ""}]
    accumulated_key_column: str | None = None
    accumulated_values: list = []
    best_source_url: str | None = None   # always updated to the deepest page that returned values
    captured_filter_links: list[str] = []

    for depth in range(max_depth + 1):
        if not current_level:
            break

        print(f"  [pk depth {depth}] exploring {len(current_level)} URL(s)")

        if depth > 0:
            ranked = _rank_urls(current_level, query, base_url, client,
                                log_file=log_file, k=k, pk_hints=pk_hints)
            current_level = [{"url": u, "text": ""} for u in ranked]

        next_level_links: list[dict] = []

        for entry in current_level:
            url = _url(entry)
            if url in visited:
                continue
            visited.add(url)

            result, links = inspect_pk_page(url, log_file, query, base_url, client, pk_hints=pk_hints)

            # --- filter_links branch ---
            if isinstance(result, dict) and "filter_links" in result:
                fl_urls = [_url(e) for e in result["filter_links"]]
                if not captured_filter_links:
                    captured_filter_links = fl_urls

                answered = False
                for furl in fl_urls:
                    if furl in visited:
                        continue
                    visited.add(furl)

                    fresult, flinks = inspect_pk_page(furl, log_file, query, base_url, client, pk_hints=pk_hints)

                    if isinstance(fresult, dict) and "key_column" in fresult:
                        if accumulated_key_column is None:
                            accumulated_key_column = fresult["key_column"]
                        best_source_url = fresult.get("source_url") or furl
                        new_fvalues = fresult.get("values", [])
                        if not fresult.get("has_more", False) and accumulated_values and new_fvalues:
                            acc_types = {type(v) for v in accumulated_values}
                            new_types = {type(v) for v in new_fvalues}
                            if acc_types != new_types:
                                accumulated_values = list(new_fvalues)
                            else:
                                accumulated_values.extend(new_fvalues)
                        else:
                            accumulated_values.extend(new_fvalues)
                        if not fresult.get("has_more", False):
                            return {
                                "key_column": accumulated_key_column,
                                "values": list(dict.fromkeys(accumulated_values)),
                                "source_url": best_source_url,
                                "filter_links": captured_filter_links,
                            }
                        next_level_links.extend(flinks)
                        answered = True
                    elif fresult != -1:
                        next_level_links.extend(flinks)

                if not answered:
                    next_level_links.extend(links)

            # --- direct key_column branch ---
            elif isinstance(result, dict) and "key_column" in result:
                if accumulated_key_column is None:
                    accumulated_key_column = result["key_column"]
                best_source_url = result.get("source_url") or url
                new_values = result.get("values", [])
                if not captured_filter_links and links:
                    captured_filter_links = [_url(l) for l in links]

                if result.get("has_more", False):
                    accumulated_values.extend(new_values)
                    next_level_links.extend(links)
                else:
                    # Complete answer: if formats clash with partial accumulated, prefer this result
                    if accumulated_values and new_values:
                        acc_types = {type(v) for v in accumulated_values}
                        new_types = {type(v) for v in new_values}
                        if acc_types != new_types:
                            accumulated_values = list(new_values)
                        else:
                            accumulated_values.extend(new_values)
                    else:
                        accumulated_values.extend(new_values)
                    return {
                        "key_column": accumulated_key_column,
                        "values": list(dict.fromkeys(accumulated_values)),
                        "source_url": best_source_url,
                        "filter_links": captured_filter_links,
                    }

            elif result == -1:
                continue
            else:
                next_level_links.extend(links)

        current_level = [l for l in next_level_links if _url(l) not in visited]

    if accumulated_key_column and accumulated_values:
        return {
            "key_column": accumulated_key_column,
            "values": list(dict.fromkeys(accumulated_values)),
            "source_url": best_source_url,
            "filter_links": captured_filter_links,
        }

    # BFS from base_url found nothing — try hints_src as a one-shot fallback
    if hints_src and hints_src not in visited:
        print(f"  [pk hints_src fallback] trying {hints_src}")
        result, links = inspect_pk_page(hints_src, log_file, query, base_url, client, pk_hints=pk_hints)
        if isinstance(result, dict) and "key_column" in result:
            return {
                "key_column": result["key_column"],
                "values": list(dict.fromkeys(result.get("values", []))),
                "source_url": result.get("source_url") or hints_src,
                "filter_links": [_url(l) for l in links],
            }

    # hints_src also found nothing — use the planner's likely_values as final fallback
    hint_col = pk_hints.get("key_column")
    hint_vals = pk_hints.get("likely_values", [])
    if hint_col and hint_vals:
        print(f"  [pk hints fallback] using likely_values from planner")
        return {
            "key_column": hint_col,
            "values": list(dict.fromkeys(hint_vals)),
            "source_url": hints_src,
            "filter_links": [],
        }

    return {"key_column": None, "values": [], "source_url": None, "filter_links": []}


# ---------------------------------------------------------------------------
# Stage 3a: Sample URL search (BFS from filter page)
# ---------------------------------------------------------------------------

def _rank_sample_urls(
    candidate_links: list[dict],
    query: str,
    base_url: str,
    pk_result: dict,
    client: OpenAI,
    log_file: Path,
    k: int = K,
) -> list[str]:
    def _fmt_candidate(u):
        text = u.get("text", "").strip()
        return f"- {u['url']}" + (f" | {text}" if text else "")
    candidates_str = "\n".join(_fmt_candidate(u) for u in candidate_links)
    prompt = SAMPLE_URL_FINDER_SORT.format(
        query=query,
        base_url=base_url,
        key_column=pk_result.get("key_column", ""),
        values=pk_result.get("values", []),
        candidate_urls=candidates_str,
        k=k,
    )
    resp = client.chat.completions.create(
        model=MODEL, messages=[{"role": "user", "content": prompt}],
    )
    ranked = parse_result_from_content_list(resp.choices[0].message.content or "", "res") or []
    document_func_call(log_file, "rank_sample_urls", resp, prompt, {"ranked": ranked})
    return ranked


def _check_sample_reasonable(url1: str, url2: str, query: str, base_url: str, client: OpenAI, log_file: Path) -> tuple[bool, bool]:
    """Fetch static content of two pages and ask the LLM if they are co-records
    of the same dataset schema and whether they contain the actual attribute data.
    Returns (reasonable, has_data).
    """
    try:
        c1 = get_static_content(url1) or ""
        c2 = get_static_content(url2) or ""
    except Exception:
        return False, False
    prompt = SAMPLE_REASONABILITY_CHECK.format(
        query=query, base_url=base_url,
        url1=url1, content1=c1,
        url2=url2, content2=c2,
    )
    try:
        resp = client.chat.completions.create(
            model=MODEL, messages=[{"role": "user", "content": prompt}]
        )
        document_func_call(log_file, "check_sample_reasonable", resp, prompt,
                           {"url1": url1, "url2": url2})
        text = (resp.choices[0].message.content or "").lower()
        reasonable = '"reasonable": true' in text or '"reasonable":true' in text
        has_data = '"has_data": true' in text or '"has_data":true' in text
        return reasonable, has_data
    except Exception:
        return False, False


def _inspect_sample_page(url: str, query: str, base_url: str, pk_result: dict, client: OpenAI, log_file: Path) -> list[str]:
    """Load a page dynamically, extract all links, and ask LLM to select the ones most
    likely to be individual record/detail pages for this PK column.
    Returns a ranked list of selected URLs.
    """
    try:
        sess = load_page(url)
        links = extract_links_from_page(sess.page)
        sess.close()
    except Exception:
        return []

    if not links:
        return []

    key_column = pk_result.get("key_column", "")
    filtered_links = [l for l in links if not _is_junk_url(l["url"])]
    candidates_str = "\n".join(
        "- " + l["url"] + (" | " + l["text"].strip() if l.get("text", "").strip() else "")
        for l in filtered_links
    )
    prompt = SAMPLE_PAGE_LINK_SELECT.format(
        query=query,
        base_url=base_url,
        key_column=key_column,
        candidate_links=candidates_str,
        k=K,
    )
    try:
        resp = client.chat.completions.create(
            model=MODEL, messages=[{"role": "user", "content": prompt}]
        )
        document_func_call(log_file, "inspect_sample_page", resp, prompt, {"url": url})
        import json as _json
        text = resp.choices[0].message.content or ""
        start = text.find("{")
        end = text.rfind("}") + 1
        data = _json.loads(text[start:end]) if start >= 0 else {}
        return data.get("selected", [])
    except Exception:
        return [l["url"] for l in links[:K]]


def _find_sample_urls(
    query: str,
    base_url: str,
    pk_result: dict,
    client: OpenAI,
    log_file: Path,
    min_samples: int = MIN_SAMPLES,
    k: int = K,
    max_depth: int = 3,
) -> list[str]:
    """Find sample record URLs for attribute discovery.

    Phase A: rank filter_links from PK BFS (entity overview pages).  Check
    reasonability but do NOT return yet — entity pages are often just index
    pages whose schema attributes live one or more levels deeper.

    Phase B: BFS from Phase A URLs, always running at least one iteration.
    Prefer the deepest reasonable pair found.  Fall back to Phase A only when
    the BFS turns up nothing reasonable.
    """
    sample_log = log_file.parent / "sample_search.jsonl"
    source_url = pk_result.get("source_url") or base_url

    # ---- Phase A: rank filter_links from PK BFS ----
    raw_links = pk_result.get("filter_links", [])
    if not raw_links:
        print(f"  [sample] no filter_links — inspecting source_url")
        raw_links = _inspect_sample_page(source_url, query, base_url, pk_result, client, sample_log)

    print(f"  [sample] ranking {len(raw_links)} candidate link(s)")
    top_links = (
        _rank_sample_urls(
            [{"url": u, "text": ""} for u in raw_links],
            query, base_url, pk_result, client, log_file=sample_log, k=k,
        )
        if raw_links else []
    )

    # Record whether Phase A links are themselves reasonable (used as fallback)
    phase_a_reasonable = False
    if len(top_links) >= 2:
        print(f"  [sample] checking Phase A reasonability: {top_links[0]} vs {top_links[1]}")
        phase_a_reasonable, phase_a_has_data = _check_sample_reasonable(
            top_links[0], top_links[1], query, base_url, client, sample_log
        )
        if phase_a_reasonable and phase_a_has_data:
            print("  [sample] Phase A reasonable with data — returning top links")
            return top_links[:min_samples]
        elif phase_a_reasonable:
            print("  [sample] Phase A reasonable but pages are overview/gateway — drilling deeper")

    # ---- Phase B: BFS always runs to find deeper data-level pages ----
    # Seed visited only with same-netloc raw_links (sibling entity pages on the same domain).
    # Cross-domain/cross-subdomain filter links (e.g. other-year LIHEAP subdomains) are left
    # out of visited so Phase B can explore them as entry points to deeper pages.
    from urllib.parse import urlparse as _urlparse
    _src_netloc = _urlparse(source_url).netloc
    same_netloc_raw = {u for u in raw_links if _urlparse(u).netloc == _src_netloc}
    visited: set[str] = {source_url} | same_netloc_raw
    current_level = top_links[:k]

    # Always also inspect the first non-junk filter link (the primary listing/source page)
    # as a Phase B seed — it's the page the PK BFS found the values on, and may contain
    # direct links to the correct entity detail pages (even if it's already in visited).
    # Strip fragments before junk-checking so URLs like page#main-content are not excluded.
    from urllib.parse import urldefrag as _urldefrag
    def _defrag(u):
        base, _ = _urldefrag(u)
        return base
    primary_filter = next(
        (_defrag(u) for u in raw_links if not _is_junk_url(_defrag(u)) and _defrag(u) not in current_level),
        None,
    )
    if primary_filter:
        print(f"  [sample] seeding Phase B from primary filter: {primary_filter}")
        listing_sub = _inspect_sample_page(primary_filter, query, base_url, pk_result, client, sample_log)
        extra = [u for u in listing_sub if u not in visited and u not in current_level]
        if extra:
            print(f"  [sample] seeding Phase B with {len(extra)} link(s) from primary filter page")
            current_level = list(dict.fromkeys(current_level + extra))

    for depth in range(max_depth + 1):
        if not current_level:
            break

        print(f"  [sample drill depth {depth}] exploring {len(current_level)} page(s)")

        all_sub_links: list[str] = []
        for url in current_level:
            sub = _inspect_sample_page(url, query, base_url, pk_result, client, sample_log)
            all_sub_links.extend(sub)

        unvisited_sub = list(dict.fromkeys(u for u in all_sub_links if u not in visited))
        if not unvisited_sub:
            break

        ranked = _rank_sample_urls(
            [{"url": u, "text": ""} for u in unvisited_sub],
            query, base_url, pk_result, client, log_file=sample_log, k=k,
        )
        # Deduplicate while preserving order
        unvisited = list(dict.fromkeys(u for u in ranked if u not in visited))

        if len(unvisited) >= 2:
            u1, u2 = unvisited[0], unvisited[1]
            print(f"  [sample drill] checking reasonability at depth {depth + 1}: {u1} vs {u2}")
            reasonable, _ = _check_sample_reasonable(u1, u2, query, base_url, client, sample_log)
            if reasonable:
                print(f"  [sample drill] found deeper data pages at depth {depth + 1}")
                return unvisited[:min_samples]

        visited.update(unvisited)
        current_level = unvisited

    # Phase B found nothing deeper — fall back to Phase A if it was reasonable
    if phase_a_reasonable:
        print("  [sample] no deeper data pages found — using Phase A entity pages")
        return top_links[:min_samples]

    # Final fallback
    sample_urls = top_links[:min_samples]
    for fallback in [source_url, base_url]:
        if len(sample_urls) >= min_samples:
            break
        if fallback and fallback not in sample_urls:
            sample_urls.append(fallback)
            print(f"  [sample fallback] added {fallback}")
    return sample_urls


# ---------------------------------------------------------------------------
# Stage 3b: Attribute search
# ---------------------------------------------------------------------------

def _discover_attributes(
    query: str,
    base_url: str,
    sample_urls: list[str],
    client: OpenAI,
    log_file: Path,
) -> list[str]:
    accumulated: list[str] = []
    for url in sample_urls:
        print(f"  [attr] inspecting: {url}")
        already = list(dict.fromkeys(accumulated)) if accumulated else None
        result, _ = inspect_attr_page(
            url, log_file, query, base_url, client, already_found=already
        )
        new_attrs = result.get("attributes", []) if isinstance(result, dict) else []
        accumulated = list(dict.fromkeys(accumulated + new_attrs))
        print(f"    → +{len(new_attrs)} attrs (total {len(accumulated)})")
    return accumulated


# ---------------------------------------------------------------------------
# Integrated entry point
# ---------------------------------------------------------------------------

def run(
    query: str,
    base_url: str,
    client: OpenAI,
    log_dir: str | Path | None = None,
    max_depth: int = MAX_DEPTH,
    k: int = K,
    min_samples: int = MIN_SAMPLES,
) -> dict:
    if not base_url.startswith(("http://", "https://")):
        base_url = "https://" + base_url

    if log_dir is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_dir = Path(__file__).parent.parent / "results" / "agent_logs" / ts
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    pk_log   = log_dir / "pk_search.jsonl"
    attr_log = log_dir / "attr_search.jsonl"

    # ---- Stage 1: PK identification (advisory) ----
    print(f"\n[Stage 1] PK identification for: {query[:70]}")
    pk_hints = _get_pk_hints(query, base_url, client, pk_log)

    # ---- Stage 2: PK value search ----
    print(f"\n[Stage 2] PK value search (max_depth={max_depth})")
    pk_result = _find_pk(
        query, base_url, client, pk_log,
        pk_hints=pk_hints, max_depth=max_depth, k=k,
    )

    # Fallback: if BFS found no values, or found very few compared to planner hints, use planner hints
    bfs_count  = len(pk_result["values"])
    hint_count = len(pk_hints.get("likely_values", []))
    _use_hints = (bfs_count == 0) or (bfs_count <= 1 and hint_count > bfs_count)
    if _use_hints and pk_hints.get("likely_values"):
        print(f"  [pk fallback] BFS found {bfs_count} value(s), planner has {hint_count} — using planner hints")
        pk_result = {
            "key_column":   pk_hints.get("key_column") or pk_result["key_column"],
            "values":       list(pk_hints["likely_values"]),
            "source_url":   pk_hints.get("source_url") or pk_result.get("source_url"),
            "filter_links": pk_result.get("filter_links", []),
        }

    print(f"  PK: key_column={pk_result['key_column']!r}  "
          f"values={pk_result['values'][:6]}{'…' if len(pk_result['values']) > 6 else ''}")
    print(f"  Filter page: {pk_result.get('source_url')}")

    # ---- Stage 3a: Sample URL search ----
    print(f"\n[Stage 3a] Sample URL search (from filter page)")
    sample_urls = _find_sample_urls(
        query, base_url, pk_result, client, pk_log,
        min_samples=min_samples, k=k,
    )
    print(f"  Found {len(sample_urls)} sample URL(s)")

    # ---- Stage 3b: Attribute search ----
    # Augment query with discovered PK so attribute LLM has context
    attr_query = query
    if pk_result["key_column"] and pk_result["values"]:
        attr_query = (
            f'{query}  '
            f'[Context: primary key is "{pk_result["key_column"]}", '
            f'sample values: {pk_result["values"]}]'
        )

    print(f"\n[Stage 3b] Attribute search on {len(sample_urls)} URL(s)")
    attributes = _discover_attributes(
        attr_query, base_url, sample_urls, client, attr_log
    )
    print(f"  → {len(attributes)} attributes total")

    out = {
        "query":       query,
        "base_url":    base_url,
        "pk_hints":    pk_hints,
        "primary_key": pk_result,
        "attributes":  attributes,
        "sample_urls": sample_urls,
    }
    result_path = log_dir / "result.json"
    result_path.write_text(json.dumps(out, indent=2))
    print(f"\n  Saved → {result_path}")
    return out


# ---------------------------------------------------------------------------
# Query loading
# ---------------------------------------------------------------------------

_AGENT_DIR   = Path(__file__).parent
_REPO_ROOT   = _AGENT_DIR.parent
_QUERIES     = _REPO_ROOT / "spectabench" / "queries.json"
_E2E_DIR     = _REPO_ROOT / "results" / "e2e"


def _load_case(qid: str) -> tuple[str, str]:
    """Return (query, base_url) for qid from the spectabench query set."""
    bench = json.loads(_QUERIES.read_text())
    if qid not in bench:
        raise ValueError(f"qid {qid!r} not found in {_QUERIES}")
    return bench[qid]["query"], bench[qid]["base_url"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(
        description="TableMario: Stage 1 PK identification → Stage 2 PK value search → Stage 3a sample URL search → Stage 3b attribute search"
    )
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--id",    metavar="QID",  help="query ID from spectabench/queries.json")
    group.add_argument("--query", metavar="TEXT",  help="raw query string (requires --base-url)")
    ap.add_argument("--base-url",    default=None)
    ap.add_argument("--log-dir",     default=None,
                    help="override log directory (default: results/e2e/{qid}_{timestamp})")
    ap.add_argument("--max-depth",   type=int, default=MAX_DEPTH)
    ap.add_argument("--min-samples", type=int, default=MIN_SAMPLES)
    ap.add_argument("--api-key",     default=None)
    args = ap.parse_args()

    if args.id:
        _qid = args.id
        _query, _base_url = _load_case(_qid)
    else:
        if not args.base_url:
            ap.error("--base-url is required when using --query")
        _qid = "custom"
        _query, _base_url = args.query, args.base_url

    if args.log_dir:
        _log_dir = Path(args.log_dir)
    else:
        _ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        _log_dir = _E2E_DIR / f"{_qid}_{_ts}"

    print(f"Query   : {_query}")
    print(f"Base URL: {_base_url}")
    print(f"Log dir : {_log_dir}")

    _client = OpenAI(api_key=args.api_key or os.environ.get("OPENAI_API_KEY"))
    result = run(
        _query, _base_url, _client,
        log_dir=_log_dir,
        max_depth=args.max_depth,
        min_samples=args.min_samples,
    )
    print(json.dumps(result, indent=2))
