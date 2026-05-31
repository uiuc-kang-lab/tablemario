from .dynamic_explorer import inspect_dynamic, inspect_schema_dynamic
from .static_explorer import inspect_static, inspect_schema_static
from .online_file_explorer import inspect_file
from .page_type import decide_sd, is_document_url


def inspect_page(url, log_file, query, primary_key, primary_key_val, col, given_info, client):
    if is_document_url(url):
        return inspect_file(url, query, primary_key, primary_key_val, col, client, given_info, log_file), [], True, None, {}, True
    url_type = decide_sd(url, query, primary_key, primary_key_val, col, given_info, client, log_file)
    if url_type:
        given_info, next_level_links, proceed, source_url, path_record_level = inspect_static(url, query, primary_key, primary_key_val, col, client, given_info, log_file)
    else:
        given_info, next_level_links, proceed, source_url, path_record_level = inspect_dynamic(url, query, primary_key, primary_key_val, col, given_info, client, log_file)
    
    return given_info, next_level_links, proceed, source_url, path_record_level, url_type


def inspect_schema_page(url, log_file, query, base_url, client):
    """Route a URL to static or dynamic schema inspection.
    Returns (result, links) where result is dict with attributes/primary_key, 0, or -1.
    """
    if is_document_url(url):
        return 0, []

    # Try static (fast, cheap) first
    result, links = inspect_schema_static(url, log_file, query, base_url, client)

    if isinstance(result, dict) and "attributes" in result:
        return result, links
    if result == -1:
        return -1, []

    # Static returned 0 (continue) — escalate to dynamic for interactive pages
    dyn_result, dyn_links = inspect_schema_dynamic(url, query, base_url, client, log_file)

    if isinstance(dyn_result, dict) and "attributes" in dyn_result:
        return dyn_result, []

    # Merge link lists, deduplicate by URL
    seen = {l["url"] for l in links}
    merged = links + [l for l in dyn_links if l["url"] not in seen]
    return 0 if dyn_result != -1 else -1, merged