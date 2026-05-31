"""Static-page helpers: HTML/markdown fetch, link extraction, and screenshotting.

Used by both Stage 2 (:mod:`pk_value_search`) and Stage 3 (:mod:`attribute`).
"""
import re
import time

import requests
from urllib.parse import urljoin
from playwright.sync_api import (
    sync_playwright,
    TimeoutError as PwTimeoutError,
    Error as PwError,
)

from .utils.dynamic_explorer_tools import _dismiss_cookie_banner
from .utils.lib import _normalize_url_variants


def get_static_content(
    url: str,
    max_rate_limit_retries: int = 10,
    max_other_retries: int = 3,
    backoff_factor: int = 5,
):
    jina_link = f"https://r.jina.ai/{url}"
    rate_limit_attempts = 0
    other_attempts = 0

    while rate_limit_attempts < max_rate_limit_retries and other_attempts < max_other_retries:
        try:
            response = requests.get(jina_link, timeout=120)

            if response.status_code == 200:
                text = response.text
                text = re.sub(r'[^\x00-\x7F]+', ' ', text)
                return text

            if response.status_code == 429:
                rate_limit_attempts += 1
                wait_time = backoff_factor * (2 ** rate_limit_attempts)
                time.sleep(wait_time)
                continue

            other_attempts += 1
            wait_time = backoff_factor * (2 ** other_attempts)
            time.sleep(wait_time)

        except requests.exceptions.RequestException:
            other_attempts += 1
            wait_time = backoff_factor * (2 ** other_attempts)
            time.sleep(wait_time)

    return -1


def extract_links_from_markdown(markdown_text: str, base_url: str = ""):
    """Extract Markdown-style links of the form [text](url) from markdown_text.

    Returns a list of {"text": ..., "url": ..., "depth": int, "is_bold": bool}.
    depth is inferred from leading spaces (4 spaces = 1 level); is_bold is True
    when the link text is wrapped in ``**``.
    """
    results = []
    seen_urls = set()
    for line in markdown_text.splitlines():
        for match in re.finditer(r'\[(\*{0,2})([^\]]+?)(\*{0,2})\]\(([^)]+)\)', line):
            open_stars, text, close_stars, link = match.groups()
            is_bold = open_stars == "**" and close_stars == "**"
            leading = len(line) - len(line.lstrip(" "))
            depth = leading // 4
            full_link = urljoin(base_url, link.strip())
            if full_link in seen_urls:
                continue
            seen_urls.add(full_link)
            results.append({"text": text.strip(), "url": full_link,
                            "depth": depth, "is_bold": is_bold})
    return results


def viewpage(url, save_path, timeout_ms=120_000):
    url_variants = _normalize_url_variants(url)

    with sync_playwright() as p:

        def attempt(browser_type: str, u: str, use_realistic_ctx: bool):
            browser = getattr(p, browser_type).launch(headless=True)

            kwargs = dict(
                viewport={"width": 1920, "height": 1080},
                device_scale_factor=2,
            )
            if use_realistic_ctx:
                kwargs.update(
                    user_agent=(
                        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/120.0.0.0 Safari/537.36"
                    ),
                    locale="en-US",
                    timezone_id="America/Chicago",
                )

            context = browser.new_context(**kwargs)
            page = context.new_page()

            page.goto(u, wait_until="load", timeout=timeout_ms)
            page.wait_for_timeout(1500)
            _dismiss_cookie_banner(page)
            page.screenshot(path=save_path, full_page=True)

            context.close()
            browser.close()

        errors = []

        strategies = [
            ("chromium", False, 1),
            ("chromium", True,  2),
            ("firefox",  True,  2),
            ("webkit",   True,  1),
        ]

        for u in url_variants:
            for browser_type, realistic, retries in strategies:
                for r in range(retries):
                    try:
                        attempt(browser_type, u, realistic)
                        return
                    except (PwTimeoutError, PwError) as e:
                        errors.append(f"{browser_type} realistic={realistic} url={u} try={r+1}: {e}")
                        time.sleep(0.8 * (r + 1))

        raise RuntimeError("viewpage failed after fallbacks:\n" + "\n".join(errors[-8:]))
