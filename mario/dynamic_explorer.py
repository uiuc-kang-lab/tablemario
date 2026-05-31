"""Dynamic-page helpers: per-page observation, JS execution, clicks, and link extraction.

Used by both Stage 2 (:mod:`pk_value_search`) and Stage 3 (:mod:`attribute`).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from playwright.sync_api import Page
from urllib.parse import urljoin

from .utils import dynamic_explorer_tools as dx

_SCHEMA_MODEL = "gpt-5.4-2026-03-05"


def _collect_filter_forms(page: Page) -> List[Dict]:
    """Extract GET forms with <select> filters, including all option labels and values.

    Uses page.evaluate() (CDP) so it works under strict CSP (unlike new Function()).
    """
    try:
        result = page.evaluate("""() => {
            var out = [];
            Array.from(document.querySelectorAll('form')).forEach(function(form) {
                var method = (form.getAttribute('method') || 'get').toLowerCase();
                if (method !== 'get') return;
                var selects = Array.from(form.querySelectorAll('select')).filter(function(s) { return s.name; });
                if (!selects.length) return;
                var action = form.getAttribute('action') || window.location.pathname;
                if (!action.match(/^https?:/)) {
                    action = window.location.origin + (action.startsWith('/') ? action : '/' + action);
                }
                out.push({
                    action: action,
                    filters: selects.map(function(sel) {
                        return {
                            selector: sel.id ? ('#' + sel.id) : null,
                            name: sel.name,
                            current_value: sel.value,
                            options: Array.from(sel.options).map(function(o) {
                                return {label: o.text.trim(), value: o.value};
                            })
                        };
                    })
                });
            });
            return out;
        }""")
        return result if isinstance(result, list) else []
    except Exception:
        return []


def collect_page_observation(
    page,
    a11y_interesting_only: bool = False,
    max_a11y_nodes: int = 8000,
    max_dom_interactives: int = 160,
) -> Dict[str, Any]:
    """Build an observation payload for the page suitable to show an agent."""
    try:
        png_bytes = page.screenshot(full_page=True)
        screenshot_data_url = dx._data_url_from_png_bytes(png_bytes)
    except Exception:
        try:
            page.evaluate("""
                () => {
                    if (document.fonts && document.fonts.ready) {
                        document.fonts.ready.catch(() => null);
                    }
                }
            """)
            png_bytes = page.screenshot(full_page=True)
            screenshot_data_url = dx._data_url_from_png_bytes(png_bytes)
        except Exception:
            screenshot_data_url = None

    snap = page.accessibility.snapshot(interesting_only=a11y_interesting_only)
    a11y_flat: List[Dict[str, Any]] = []
    if snap:
        dx._walk_a11y(snap, a11y_flat, max_nodes=max_a11y_nodes)

    dom_interactives = dx._get_dom_interactives(page, max_elems=max_dom_interactives)
    filter_forms = _collect_filter_forms(page)

    return {
        "page_meta": dx._get_page_meta(page),
        "state_signature": dx._get_state_signature(page),
        "screenshot_data_url": screenshot_data_url,
        "page_text": {"visible_text": dx._get_visible_text(page)},
        "a11y": {
            "interesting_only": a11y_interesting_only,
            "node_count": len(a11y_flat),
            "nodes": a11y_flat,
        },
        "dom_interactives": {
            "count": len(dom_interactives),
            "items": dom_interactives,
        },
        "filter_forms": filter_forms,
    }


def execute_accessibility_update_js(
    page: Page,
    js_code: str,
    max_out_bytes: int = 300_000
) -> Dict[str, Any]:
    """Execute model-provided JS in the page context to discover structure.

    js_code should be either:
      - JS that RETURNS an object (e.g., ``return {...}``), or
      - JS that evaluates to an object (e.g., ``({foo: 1})``), or
      - JS that defines helpers and ends with returning an object.
    """
    if not isinstance(js_code, str):
        return {"ok": False, "error": "js_code not a string", "result": None}
    if len(js_code) > 8000:
        return {"ok": False, "error": "js_code too long (>8000 chars)", "result": None}

    wrapper = r"""
    ({ code, maxOutBytes }) => {
      const clamp = (obj) => {
        try {
          const s = JSON.stringify(obj);
          if (s.length > maxOutBytes) {
            return { _truncated: true, _bytes: s.length, preview: s.slice(0, maxOutBytes) };
          }
          return obj;
        } catch (e) {
          return { _error: "stringify_failed", message: String(e) };
        }
      };

      try {
        let fn;
        if (/\\breturn\\b/.test(code)) {
          fn = new Function(code);
        } else {
          fn = new Function("return (" + code + ");");
        }

        const res = fn();
        return { ok: true, result: clamp(res), error: null };
      } catch (e) {
        return { ok: false, result: null, error: String(e) };
      }
    }
    """

    return page.evaluate(
        wrapper,
        {
            "code": js_code,
            "maxOutBytes": int(max_out_bytes),
        },
    )


def click(page: Page, sel: str, select_value: Optional[str] = None, timeout_ms: int = 8000) -> Dict[str, Any]:
    """Robust interaction: select_option for <select>, otherwise click with fallbacks."""
    loc = page.locator(sel).first
    info: Dict[str, Any] = {"selector": sel, "clicked": False, "method": None, "error": None}

    is_select = False
    if select_value is not None:
        is_select = True
    else:
        try:
            tag = page.evaluate(
                "(sel) => { const el = document.querySelector(sel); return el ? el.tagName.toLowerCase() : null; }",
                sel if not any(sel.lstrip().startswith(p) for p in ("text=", "xpath=", "role=", "internal:")) else None,
            )
            is_select = tag == "select"
        except Exception:
            pass

    if is_select and select_value:
        try:
            loc.wait_for(state="attached", timeout=timeout_ms)
            loc.select_option(label=select_value, timeout=timeout_ms)
            dx._wait_for_data_load(page)
            info["clicked"] = True
            info["method"] = f"select_option(label={select_value!r})"
            return info
        except Exception as e:
            info["error"] = repr(e)
            return info

    try:
        loc.wait_for(state="visible", timeout=timeout_ms)
        loc.scroll_into_view_if_needed(timeout=timeout_ms)
        loc.click(timeout=timeout_ms)
        dx._wait_for_data_load(page)
        info["clicked"] = True
        info["method"] = "locator.click"
        return info
    except Exception as e1:
        try:
            loc.scroll_into_view_if_needed(timeout=timeout_ms)
            loc.click(timeout=timeout_ms, force=True)
            dx._wait_for_data_load(page)
            info["clicked"] = True
            info["method"] = "locator.click(force=True)"
            return info
        except Exception as e2:
            try:
                if any(sel.lstrip().startswith(prefix) for prefix in ("text=", "xpath=", "role=", "internal:", "data-test")):
                    raise ValueError("JS click fallback skipped: selector is not CSS.")
                page.evaluate(
                    """(cssSel) => {
                      const el = document.querySelector(cssSel);
                      if (el) el.click();
                      else throw new Error("querySelector found no element");
                    }""",
                    sel,
                )
                dx._wait_for_data_load(page)
                info["clicked"] = True
                info["method"] = "page.evaluate(querySelector.click)"
                return info
            except Exception as e3:
                info["error"] = f"{repr(e1)} | {repr(e2)} | {repr(e3)}"
                return info


def extract_links_from_page(page: Page) -> List[Dict[str, str]]:
    """Extract visible links from the current page as a list of {"text", "url"}."""
    base_url = page.url

    links = page.evaluate(
        """
        () => {
          const out = [];
          const seen = new Set();
          for (const a of document.querySelectorAll('a[href]')) {
            const href = a.getAttribute('href');
            if (!href || href.startsWith('javascript:')) continue;
            if (seen.has(href)) continue;
            seen.add(href);
            const text = (a.innerText || a.textContent || '').replace(/\\s+/g, ' ').trim();
            out.push({ text, href });
          }
          return out;
        }
        """
    )

    results = []
    for item in links:
        href = item["href"].strip()

        if href.lower().startswith("javascript:"):
            continue
        if href.lower().startswith("mailto:"):
            continue
        if href.lower().startswith("tel:"):
            continue
        if href == "#":
            continue

        full_url = urljoin(base_url, href)
        results.append({
            "text": item["text"],
            "url": full_url,
        })

    return results
