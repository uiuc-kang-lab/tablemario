"""Stage 3: Attribute Generation (attribute cataloguing).

Given a sample page that represents a single row of the target table, enumerate
every data field or column visible or implied on the page. Sample-page
*discovery* lives in :mod:`mario` (it is part of the orchestrator's flow);
this module only catalogues attributes from a sample page once one is given.

Top-level entry point: :func:`inspect_attr_page`, which routes between the
static and dynamic page inspectors via :func:`page_type.decide_sd`.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# ArcGIS Hub / ESRI GUID-based internal endpoints always 404; block them.
_GUID_URL_RE = re.compile(
    r"/(datasets|items|layers|services)/[0-9a-f]{16,}",
    re.IGNORECASE,
)

from .utils.prompt import ATTR_INSPECT_PAGE, ATTR_DYNAMIC_SYSTEM_PROMPT
from .utils.lib import parse_result_from_content, url_to_hash, image_to_data_url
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
)
from .page_type import decide_sd, is_document_url


# ---------------------------------------------------------------------------
# Static-page inspector
# ---------------------------------------------------------------------------

def inspect_attr_static(url, log_file, query, base_url, client, already_found=None):
    """Catalogue attributes from a static sample page."""
    webpage_content = get_static_content(url)
    if webpage_content == -1:
        return 0, []

    log_dir = Path(log_file).parent
    screenshot_path = log_dir / url_to_hash(url)

    already_found_section = (
        f"Attributes already collected from previous pages: {already_found}\n"
        "Include ALL of these in your answer together with any new attributes visible on this page.\n"
        if already_found else ""
    )

    input_content = [{"type": "text", "text": ATTR_INSPECT_PAGE.format(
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
    if not isinstance(result, dict) or "attributes" not in result:
        result = {"attributes": []}
    document_func_call(log_file, "inspect_attr_static", response,
                       input_content[0]["text"], {"result": result, "url": url})
    return result, links


# ---------------------------------------------------------------------------
# Dynamic-page inspector
# ---------------------------------------------------------------------------

def inspect_attr_dynamic(url, query, base_url, client, log_file,
                         max_webpage_retries=3, max_retries=10, headless=True):
    """Catalogue attributes from a dynamic sample page."""
    history: list = []
    virtual_accessibility = None
    accumulated_attrs: list = []
    pending_tabs: list = []

    sess = dx.load_page(url, headless, max_webpage_retries)
    page = sess.page

    task_desc = (
        f'You are discovering ALL ATTRIBUTES of a dataset to answer: "{query}"\n'
        f'The dataset is hosted at or linked from: "{base_url}"\n'
        f"Current page: {url}\n\n"
    )

    for r in range(max_retries):
        observation = collect_page_observation(page)
        payload = {
            "observation": {
                "page_meta":            observation["page_meta"],
                "state_signature":      observation["state_signature"],
                "visible_text_excerpt": observation["page_text"]["visible_text"],
                "a11y_nodes":           observation["a11y"]["nodes"],
                "dom_interactives":     observation["dom_interactives"]["items"],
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
                {"role": "system", "content": ATTR_DYNAMIC_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
        )
        raw = (response.choices[0].message.content or "").strip()
        document_func_call(log_file, "inspect_attr_dynamic", response, task_desc)

        try:
            if raw.startswith("```"):
                raw = raw.strip("`").replace("json\n", "", 1).strip()
            data, _ = json.JSONDecoder().raw_decode(raw)
        except Exception:
            history.append({"round": r, "error": "parse error"})
            continue

        st = data.get("step_type")

        if st == 1:
            js_code = data.get("accessibility_update_js", "")
            exec_out = execute_accessibility_update_js(page, js_code)
            virtual_accessibility = (
                exec_out.get("result") if exec_out.get("ok") else {"_error": exec_out.get("error")}
            )
            history.append({"round": r, "step_type": 1, "rationale": data.get("rationale")})
            continue

        if st == 2:
            selectors = [s for s in (data.get("selectors") or []) if isinstance(s, str) and s.strip()][:4]
            for sel in selectors:
                click(page, sel)
                page.wait_for_timeout(1200)
            history.append({"round": r, "step_type": 2, "selectors": selectors,
                            "rationale": data.get("rationale")})
            continue

        if st == 3:
            ans = data.get("answer", {})
            attrs = ans.get("attributes", []) if isinstance(ans, dict) else []
            accumulated_attrs = list(dict.fromkeys(accumulated_attrs + attrs))
            if pending_tabs:
                next_tab = pending_tabs.pop(0)
                try:
                    page.goto(next_tab, wait_until="load", timeout=60_000)
                    page.wait_for_timeout(2000)
                    task_desc = (
                        f'You are discovering ALL ATTRIBUTES of a dataset to answer: "{query}"\n'
                        f'The dataset is hosted at or linked from: "{base_url}"\n'
                        f"Current page: {next_tab}\n"
                        f"Attributes already collected: {accumulated_attrs}\n\n"
                    )
                    history.append({"round": r, "step_type": 3, "attrs_so_far": len(accumulated_attrs),
                                    "navigated_to_tab": next_tab})
                    continue
                except Exception as e:
                    history.append({"round": r, "step_type": 3, "tab_nav_error": str(e)})
            sess.close()
            return {"attributes": accumulated_attrs}, []

        if st == 5:
            ans = data.get("answer", {})
            partial_attrs = ans.get("attributes", []) if isinstance(ans, dict) else []
            accumulated_attrs = list(dict.fromkeys(accumulated_attrs + partial_attrs))
            tab_urls = [u for u in (data.get("tab_urls") or [])
                        if isinstance(u, str) and u.startswith("http")]
            if tab_urls:
                next_tab = tab_urls[0]
                pending_tabs.extend(tab_urls[1:])
                try:
                    page.goto(next_tab, wait_until="load", timeout=60_000)
                    page.wait_for_timeout(2000)
                    task_desc = (
                        f'You are discovering ALL ATTRIBUTES of a dataset to answer: "{query}"\n'
                        f'The dataset is hosted at or linked from: "{base_url}"\n'
                        f"Current page: {next_tab}\n"
                        f"Attributes already collected: {accumulated_attrs}\n\n"
                    )
                    history.append({"round": r, "step_type": 5, "partial_attrs": len(partial_attrs),
                                    "navigated_to": next_tab, "pending_tabs": list(pending_tabs)})
                    continue
                except Exception as e:
                    history.append({"round": r, "step_type": 5, "tab_nav_error": str(e)})
            sess.close()
            return {"attributes": accumulated_attrs}, []

        if st == 4:
            nav_url = (data.get("url") or "").strip()
            if nav_url:
                if _GUID_URL_RE.search(nav_url):
                    history.append({"round": r, "step_type": 4, "blocked": True,
                                    "reason": "GUID/internal API URL blocked",
                                    "url": nav_url})
                    continue
                try:
                    page.goto(nav_url, wait_until="load", timeout=60_000)
                    page.wait_for_timeout(2000)
                    task_desc = (
                        f'You are discovering ALL ATTRIBUTES of a dataset to answer: "{query}"\n'
                        f'The dataset is hosted at or linked from: "{base_url}"\n'
                        f"Current page: {nav_url}\n\n"
                    )
                except Exception as e:
                    history.append({"round": r, "step_type": 4, "error": str(e)})
                    continue
            history.append({"round": r, "step_type": 4, "url": nav_url,
                            "rationale": data.get("rationale")})
            continue

        history.append({"round": r, "error": f"unknown step_type={st}"})

    sess.close()
    return {"attributes": accumulated_attrs}, []


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

def inspect_attr_page(url, log_file, query, base_url, client, already_found=None):
    """Route to static or dynamic attribute discovery via decide_sd.
    Returns (result, links) where result is dict with 'attributes', 0, or -1.
    """
    if is_document_url(url):
        return 0, []

    try:
        url_type, _ = decide_sd(url, query, client, log_file)
    except Exception:
        url_type = None

    if url_type is not False:
        result, links = inspect_attr_static(url, log_file, query, base_url, client, already_found=already_found)
        if isinstance(result, dict) and result.get("attributes"):
            return result, links

    return inspect_attr_dynamic(url, query, base_url, client, log_file)
