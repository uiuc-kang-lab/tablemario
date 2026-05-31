"""Stage 2: Primary-Key Value Search.

Confirms the primary-key column and enumerates the complete value set on a page.
Implements the per-page interface extensions over ATP-BFS described in the paper:
``apply_filter``, ``expand_answers``, and ``verify_values``.

Top-level entry point: :func:`inspect_pk_page`, which routes between the
static and dynamic page inspectors based on :func:`page_type.decide_sd`.
"""
from __future__ import annotations

import json
from pathlib import Path

from .utils.prompt import (
    PK_VAL_INSPECT_PAGE,
    PK_VAL_FILTER_LINK_SELECT,
    PK_VAL_VERIFY_RECORD,
    PK_VAL_DYNAMIC_SYSTEM_PROMPT,
)
from .utils.lib import (
    parse_result_from_content,
    parse_result_from_content_list,
    url_to_hash,
    image_to_data_url,
)
from .utils.log import document_func_call
from .utils import dynamic_explorer_tools as dx
from .static_explorer import (
    get_static_content,
    viewpage,
    extract_links_from_markdown,
)
from .dynamic_explorer import (
    _SCHEMA_MODEL,
    collect_page_observation,
    execute_accessibility_update_js,
    click,
    extract_links_from_page,
)
from .page_type import decide_sd, is_document_url

_K_FILTER = 8


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _verify_record_filter(url, query, key_column, value, client, log_file):
    """``verify_values`` interface helper: open a record detail page and check
    whether it satisfies the query's scope-restricting filter.

    Returns True (passes / unknown) or False (explicitly fails)."""
    content = get_static_content(url)
    if content == -1:
        return True
    prompt = PK_VAL_VERIFY_RECORD.format(
        query=query, key_column=key_column, value=value, webpage_content=content,
    )
    response = client.chat.completions.create(
        model=_SCHEMA_MODEL,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = (response.choices[0].message.content or "").strip()
    document_func_call(log_file, "verify_record_filter", response,
                       prompt, {"url": url, "value": value})
    try:
        if raw.startswith("```"):
            raw = raw.strip("`").replace("json\n", "", 1).strip()
        data, _ = json.JSONDecoder().raw_decode(raw)
        if data.get("passes") is False:
            return False
    except Exception:
        pass
    return True


def _pk_hints_section(pk_hints: dict | None) -> str:
    if not pk_hints or not pk_hints.get("key_column"):
        return ""
    return (
        f"Potential PK candidate (advisory — no guarantee; use only as a starting point):\n"
        f"  Suggested key column: {pk_hints['key_column']}\n"
    )


# ---------------------------------------------------------------------------
# Static-page inspector
# ---------------------------------------------------------------------------

def _inspect_pk_static_raw(url, log_file, query, base_url, client, already_found=None, pk_hints=None):
    """Single-page static PK inspection — no apply_filter recursion."""
    webpage_content = get_static_content(url)
    if webpage_content == -1:
        return 0, []

    log_dir = Path(log_file).parent
    screenshot_path = log_dir / url_to_hash(url)

    already_found_section = (
        f"Values already collected from previous pages: {already_found}\n"
        "Include ALL of these in your answer together with any new values visible on this page.\n"
        if already_found else ""
    )

    input_content = [{"type": "text", "text": _pk_hints_section(pk_hints) + PK_VAL_INSPECT_PAGE.format(
        webpage_content=webpage_content,
        query=query,
        base_url=base_url,
        already_found_section=already_found_section,
    )}]

    try:
        viewpage(url, screenshot_path)
        input_content.append({
            "type": "image_url",
            "image_url": {"url": image_to_data_url(screenshot_path), "detail": "high"},
        })
    except Exception as e:
        print(f"  [screenshot failed for {url}] {e}")

    links = extract_links_from_markdown(webpage_content, url)

    response = client.chat.completions.create(
        model=_SCHEMA_MODEL,
        messages=[{"role": "user", "content": input_content}],
    )
    raw = response.choices[0].message.content or ""
    result = parse_result_from_content(raw, "res")
    document_func_call(log_file, "inspect_pk_static", response,
                       input_content[0]["text"], {"result": result, "url": url})
    return result, links


def _follow_next_pages(first_result, log_file, query, base_url, client, visited=None, pk_hints=None):
    """``expand_answers`` interface: greedily follow has_more+next_pages chain."""
    if visited is None:
        visited = set()
    key_column = first_result["key_column"]
    values = list(first_result.get("values", []))
    extra_links = []
    last_links = []
    current = first_result
    pages = 1
    last_source_url = None

    while current.get("has_more") and current.get("next_pages") and pages < _K_FILTER:
        next_url = current["next_pages"][0]
        if next_url in visited:
            break
        visited.add(next_url)
        current, lnks = _inspect_pk_static_raw(
            next_url, log_file, query, base_url, client,
            already_found=list(values), pk_hints=pk_hints,
        )
        pages += 1
        if isinstance(current, dict) and "key_column" in current:
            values = current.get("values", [])
            last_links = lnks
            last_source_url = next_url
        elif current == 0:
            extra_links.extend(lnks)
            break
        else:
            break

    still_has_more = isinstance(current, dict) and current.get("has_more", False)
    remaining = [u for u in current.get("next_pages", []) if u not in visited] if still_has_more else []
    return key_column, values, extra_links + last_links, still_has_more, remaining, last_source_url


def inspect_pk_static(url, log_file, query, base_url, client, pk_hints=None):
    """Static PK-value enumeration; handles apply_filter, expand_answers, verify_values."""
    result, links = _inspect_pk_static_raw(url, log_file, query, base_url, client, pk_hints=pk_hints)

    if isinstance(result, dict) and "verify_each" in result and "key_column" in result:
        key_column = result["key_column"]
        items = [i for i in result["verify_each"] if isinstance(i, dict) and "value" in i and "url" in i]
        verified = []
        for item in items:
            if _verify_record_filter(item["url"], query, key_column, item["value"], client, log_file):
                verified.append(item["value"])
        if verified:
            return {"key_column": key_column, "values": list(dict.fromkeys(verified))}, links
        return 0, links

    if isinstance(result, dict) and "key_column" in result and result.get("has_more") and result.get("next_pages"):
        key_column, values, extra, still_has_more, remaining, last_src = _follow_next_pages(
            result, log_file, query, base_url, client, visited={url}, pk_hints=pk_hints,
        )
        ret = {"key_column": key_column, "values": list(dict.fromkeys(values))}
        if last_src:
            ret["source_url"] = last_src
        if still_has_more:
            ret["has_more"] = True
            return ret, [{"url": u, "text": ""} for u in remaining]
        return ret, extra

    if not (isinstance(result, dict) and "apply_filter" in result):
        return result, links

    filter_urls = result["apply_filter"][:_K_FILTER]
    accumulated_key_column = None
    accumulated_values = []
    accumulated_answer_links = []
    accumulated_source_url = None
    raw_filter_links = []

    for furl in filter_urls:
        fres, flinks = _inspect_pk_static_raw(furl, log_file, query, base_url, client, pk_hints=pk_hints)
        if isinstance(fres, dict) and "key_column" in fres:
            if accumulated_key_column is None:
                accumulated_key_column = fres["key_column"]
                accumulated_source_url = furl
            accumulated_values.extend(fres.get("values", []))
            accumulated_answer_links.extend(flinks)
            if fres.get("has_more") and fres.get("next_pages"):
                _, more_values, more_links, still_has_more, remaining, last_src = _follow_next_pages(
                    fres, log_file, query, base_url, client, visited={furl}, pk_hints=pk_hints,
                )
                accumulated_values.extend(more_values)
                accumulated_answer_links.extend(more_links)
                if last_src:
                    accumulated_source_url = last_src
                if still_has_more:
                    raw_filter_links.extend({"url": u, "text": ""} for u in remaining)
        elif fres == 0:
            raw_filter_links.extend(flinks)

    if accumulated_key_column and accumulated_values:
        ret = {"key_column": accumulated_key_column, "values": list(dict.fromkeys(accumulated_values))}
        if accumulated_source_url:
            ret["source_url"] = accumulated_source_url
        return ret, accumulated_answer_links

    if raw_filter_links:
        candidates_str = "\n".join(
            f"- {l['url']}: {l.get('text', '')}" for l in raw_filter_links
        )
        prompt = PK_VAL_FILTER_LINK_SELECT.format(
            query=query, base_url=base_url, candidate_urls=candidates_str, k=_K_FILTER,
        )
        resp = client.chat.completions.create(
            model=_SCHEMA_MODEL, messages=[{"role": "user", "content": prompt}],
        )
        ranked = parse_result_from_content_list(resp.choices[0].message.content or "", "res") or []
        document_func_call(log_file, "filter_link_select", resp, prompt, {"ranked": ranked})
        return {"filter_links": [{"url": u, "text": ""} for u in ranked]}, list(links)

    return 0, list(links)


# ---------------------------------------------------------------------------
# Dynamic-page inspector
# ---------------------------------------------------------------------------

def _determine_pk_step(client, task_desc, observation, virtual_accessibility, history, log_file):
    payload = {
        "observation": {
            "page_meta":            observation["page_meta"],
            "state_signature":      observation["state_signature"],
            "visible_text_excerpt": observation["page_text"]["visible_text"],
            "a11y_nodes":           observation["a11y"]["nodes"],
            "dom_interactives":     observation["dom_interactives"]["items"],
            "filter_forms":         observation.get("filter_forms", []),
        },
        "virtual_accessibility": virtual_accessibility,
        "history": history[-10:],
    }

    user_content = [{"type": "text", "text": task_desc + json.dumps(payload, ensure_ascii=False)}]
    if observation.get("screenshot_data_url"):
        user_content.append({
            "type": "image_url",
            "image_url": {"url": observation["screenshot_data_url"], "detail": "high"},
        })

    response = client.chat.completions.create(
        model=_SCHEMA_MODEL,
        messages=[
            {"role": "system", "content": PK_VAL_DYNAMIC_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
    )
    raw = (response.choices[0].message.content or "").strip()
    document_func_call(log_file, "determine_pk_step", response, task_desc)

    try:
        if raw.startswith("```"):
            raw = raw.strip("`").replace("json\n", "", 1).strip()
        data, _ = json.JSONDecoder().raw_decode(raw)
    except Exception:
        return {"step_type": -1, "error": "invalid JSON", "rationale": "parse error"}

    st = data.get("step_type")
    if st not in (1, 2, 3, 4, 5, 6, 7, 8):
        return {"step_type": -1, "error": "invalid step_type", "rationale": "invalid"}

    if st == 1:
        js_code = data.get("accessibility_update_js", "")
        if not isinstance(js_code, str) or "return" not in js_code:
            return {"step_type": -1, "error": "missing js", "rationale": "missing JS"}
        return data

    if st == 2:
        sels = data.get("selectors")
        if isinstance(sels, str):
            sels = [sels]
        if not isinstance(sels, list) or not sels:
            return {"step_type": -1, "error": "invalid selectors", "rationale": "invalid"}
        data["selectors"] = [s.strip() for s in sels if isinstance(s, str) and s.strip()][:8]
        return data

    if st == 3:
        ans = data.get("answer")
        if not isinstance(ans, dict) or "key_column" not in ans or "values" not in ans:
            return {"step_type": -1, "error": "invalid pk answer", "rationale": "missing fields"}
        return data

    if st == 6:
        nav_url = data.get("nav_url", "")
        if not isinstance(nav_url, str) or not nav_url.startswith("http"):
            return {"step_type": -1, "error": "invalid nav_url", "rationale": "invalid"}
        return data

    if st == 7:
        ans = data.get("answer")
        if not isinstance(ans, dict) or "key_column" not in ans or "values" not in ans:
            return {"step_type": -1, "error": "invalid partial answer", "rationale": "missing fields"}
        return data

    if st == 8:
        ans = data.get("answer")
        if not isinstance(ans, dict) or "key_column" not in ans or "verify_each" not in ans:
            return {"step_type": -1, "error": "invalid verify_each answer", "rationale": "missing fields"}
        items = ans.get("verify_each", [])
        if not isinstance(items, list) or not items:
            return {"step_type": -1, "error": "verify_each is empty", "rationale": "nothing to verify"}
        return data

    return data


def inspect_pk_dynamic(url, query, base_url, client, log_file,
                       max_webpage_retries=3, max_retries=10, headless=True,
                       pk_hints=None):
    """Dynamic PK-value enumeration."""
    history = []
    virtual_accessibility = None

    sess = dx.load_page(url, headless, max_webpage_retries)
    page = sess.page

    hints_text = ""
    if pk_hints and pk_hints.get("key_column"):
        hints_text = (
            f"Potential PK candidate (advisory — no guarantee; use only as a starting point):\n"
            f"  Suggested key column: {pk_hints['key_column']}\n\n"
        )

    task_desc = (
        f'You are searching for the primary key values to answer: "{query}"\n'
        f'The dataset is hosted at or linked from: "{base_url}"\n'
        f"Current page: {url}\n\n"
        + hints_text
    )

    for r in range(max_retries):
        observation = collect_page_observation(page)
        decision = _determine_pk_step(
            client=client,
            task_desc=task_desc,
            observation=observation,
            virtual_accessibility=virtual_accessibility,
            history=history,
            log_file=log_file,
        )

        st = decision["step_type"]

        if st == -1:
            history.append({"round": r, "error": decision.get("error"), "rationale": decision.get("rationale")})
            continue

        if st == 1:
            js_code = decision["accessibility_update_js"]
            exec_out = execute_accessibility_update_js(page, js_code)
            virtual_accessibility = exec_out.get("result") if exec_out.get("ok") else {"_error": exec_out.get("error")}
            history.append({"round": r, "step_type": 1, "rationale": decision.get("rationale")})
            continue

        if st == 3:
            links = extract_links_from_page(page)
            sess.close()
            return decision["answer"], links

        if st == 4:
            links = extract_links_from_page(page)
            sess.close()
            return 0, links

        if st == 5:
            sess.close()
            return -1, []

        if st == 7:
            result = decision["answer"]
            result["has_more"] = True
            links = extract_links_from_page(page)
            sess.close()
            return result, links

        if st == 8:
            ans = decision["answer"]
            key_column = ans["key_column"]
            items = [i for i in ans.get("verify_each", [])
                     if isinstance(i, dict) and "value" in i and "url" in i]
            links = extract_links_from_page(page)
            sess.close()
            verified = []
            for item in items:
                if _verify_record_filter(item["url"], query, key_column, item["value"],
                                         client, log_file):
                    verified.append(item["value"])
            if verified:
                return {"key_column": key_column, "values": list(dict.fromkeys(verified))}, links
            return 0, links

        if st == 6:
            nav_url = decision["nav_url"]
            nav_ok = False
            nav_error = None
            try:
                page.goto(nav_url, wait_until="networkidle")
                dx._wait_for_data_load(page)
                nav_ok = True
            except Exception as e:
                nav_error = repr(e)
            history.append({"round": r, "step_type": 6, "nav_url": nav_url,
                            "page_url_after": page.url, "ok": nav_ok,
                            "error": nav_error, "rationale": decision.get("rationale")})
            continue

        # st == 2
        selectors = [s for s in (decision.get("selectors") or []) if isinstance(s, str) and s.strip()][:8]
        select_values = decision.get("select_values") or {}
        click_results = []
        for sel in selectors:
            sv = select_values.get(sel) if isinstance(select_values, dict) else None
            res = click(page, sel, select_value=sv)
            click_results.append({"sel": sel, "ok": res.get("clicked"),
                                  "method": res.get("method"), "error": res.get("error")})
            page.wait_for_timeout(1200)
        page.wait_for_timeout(1000)
        history.append({"round": r, "step_type": 2, "selectors": selectors,
                        "select_values": select_values, "click_results": click_results,
                        "rationale": decision.get("rationale")})

    links = extract_links_from_page(page)
    sess.close()
    return 0, links


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

def inspect_pk_page(url, log_file, query, base_url, client, pk_hints=None):
    """Route to static or dynamic PK-value inspection via decide_sd.
    Falls back to the other inspector if the chosen one returns nothing useful.
    Returns (result, links) where result is dict with key_column/values, 0, or -1.
    """
    if is_document_url(url):
        return 0, []

    try:
        url_type, _ = decide_sd(url, query, client, log_file)
    except Exception:
        url_type = None

    if url_type is not False:
        result, links = inspect_pk_static(url, log_file, query, base_url, client, pk_hints=pk_hints)
        if isinstance(result, dict) or links:
            return result, links

    return inspect_pk_dynamic(url, query, base_url, client, log_file, pk_hints=pk_hints)
