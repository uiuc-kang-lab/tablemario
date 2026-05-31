# =============================================================================
# Stage 0 — Routing
# =============================================================================

CHECK_SD = '''
You are deciding whether a webpage's static content is complete or requires dynamic exploration.

Query context: {query}

You are given TWO extracted textual contents from the SAME webpage as evidence:
- Extract 1 (observation; higher-fidelity, may include dynamic/UI content): {observation}
- Extract 2 (webpage_content; lower-fidelity, may miss dynamic/UI content): {webpage_content}

STEP 1 — BLOCKED CHECK (mandatory; evaluate before anything else):
An extract is blocked if it shows a CAPTCHA, access-denied/403 page, bot-detection wall,
blank/empty body, or an error message in place of real page content.

YOU MUST CHECK THIS FIRST before any other criteria:

  Extract 1 blocked only  → static (Extract 2) is the only source → res = 1, missing = []  STOP.
  Extract 2 blocked only  → dynamic (Extract 1) is the only source → res = 0, missing = []  STOP.
  Both blocked            → res = 1, missing = []  STOP.

Only proceed to Step 2 if NEITHER extract is blocked.

STEP 2 — COMPLETENESS CHECK:
Decide whether Extract 2 is complete by inspecting if it is missing relevant elements/content,
especially due to dynamic loading or hidden UI (tabs, accordions, pagination, “load more”,
filters, interactive charts, etc.).

Decision criteria:
Return mismatch (res = 0) if ANY of the following is true:

1) Missing relevant facts (one-way):
- Extract 1 contains concrete, query-relevant information that Extract 2 lacks,
  such as numbers, dates, names, table rows, result entries, or key sentences relevant to the query.

2) Structure indicates missing sections (one-way):
- Extract 1 includes section headers / navigation items (e.g., tab names, “Details”, “Download”, “Next”, “Page 2”),
  but Extract 2 does not include the corresponding content OR any explicit links/controls that would allow accessing it.

3) Evidence of truncated/partial capture (one-way):
- Extract 1 appears substantially more complete for this query while Extract 2 is short/boilerplate/repetitive/partial.

4) Extract 2 itself indicates hidden or gated content:
- Extract 2 shows selection bars, tabs, dropdowns, filters, pagination controls, “load more”, or similar UI elements,
  but does NOT display the corresponding content/results.
- This alone is sufficient to return mismatch, regardless of whether Extract 1 shows additional information.

Return no mismatch (res = 1) only if you are confident that Extract 2 is NOT missing any query-relevant information.

Additionally:
- If res = 0, set `missing` to a list of short strings describing WHAT seems missing in Extract 2 and why it could matter.
- If res = 1, set missing = [].

Output format requirements (STRICT):
Wrap the output in a Python code block defining exactly:
- res = 0 or 1
- missing = [...]
'''


# =============================================================================
# Stage 2 — Primary-key value search
# =============================================================================

PK_VAL_URL_FINDER_SORT = """
You are searching for the specific VALUES of the primary key column in a dataset to answer the query: "{query}".
The dataset is hosted at or linked from: "{base_url}".

You are given candidate webpages (URLs and snippets/text):
{candidate_urls}

Goal: rank URLs by likelihood of containing the ENUMERATED LIST of primary key values
(e.g. a list of years, country names, dataset names, IDs, dates) that the query is asking about.

Task:
1) Infer the site's URL patterns from the candidates.
2) Rank URLs by relevance — prefer pages that list specific items, indices, or categories.
3) Propose additional likely URLs by minimal edits of provided candidates.
4) Return only the top {k} URLs.

Rules for proposing new URLs:
- Make MINIMAL EDITS only: change at most ONE path segment, keep everything else unchanged.
- Do NOT introduce new domains or new query parameters.
- **IMPORTANT!!!!!** Prefer the top-level index/hub page over a specific sub-page, since the hub likely links to all sub-pages including the specific one needed. **prefer index.html over other summarization pages.**
- **MANDATORY BOLD RULE**: Links rendered in bold (wrapped in `**...**`) MUST always be ranked ABOVE all non-bold links at the same depth level, regardless of which non-bold link looks semantically closer to the query. Bold = explicitly promoted navigation.
- **IMPORTANT!!!!!** When the query refers to a specific geographic scope (census division, region,
  metro area, state, etc.) and candidate URLs include tab-specific variants, rank the tab whose
  scope best matches the query's geographic level HIGHEST over the default or broader-scope tab.

Output format (STRICT):
Return ONLY a Python code block:
```python
res = ["url1", "url2", ..., "url{k}"]
is_new = [False, True, ...]
```
"""

PK_VAL_FILTER_LINK_SELECT = """
You are searching for the primary key values of a dataset to answer the query: "{query}".
The dataset is hosted at or linked from: "{base_url}".

A filter/category page returned the following candidate links:
{candidate_urls}

Task: select and rank the top {k} links most likely to contain the enumerated primary key values.
DO NOT propose or invent new URLs — select only from the candidates provided above.

Output format (STRICT):
Return ONLY a Python code block:
```python
res = ["url1", "url2", ..., "url{k}"]
```
"""

PK_VAL_INSPECT_PAGE = """
You are searching for the PRIMARY KEY VALUES of a dataset to answer the query: "{query}".
The dataset is hosted at or linked from: "{base_url}".
{already_found_section}
You are given ONE web page as evidence:
- Screenshot of the page (attached image, if available)
- Extracted textual contents of the page: {webpage_content}

Your task is to return a SINGLE variable named `res` according to the rules below.

IMPORTANT PRIORITY RULE:
"Filter/category links" means a dedicated filter panel or faceted-search mechanism on the page
(e.g. checkboxes, tag clouds, sidebar filters producing URLs like ?f[0]=program:2, ?type=42,
/project_category/amenities/). It does NOT mean standard top-level site navigation menus
(e.g. a navbar with "Programs", "Data & Research", "About"). If the page is a homepage or
general landing page whose only relevant links are nav-bar links, use rule 4 (res = 0) —
do NOT treat those as filters.
EXCEPTION to the above: if a nav menu section's sub-items directly represent the PK values
themselves (e.g. a "Countries" dropdown listing individual country pages when the query asks
about countries, or a "Projects" dropdown listing project pages when the query asks about
projects), treat those sub-page links as apply_filter candidates (rule 3). The distinction:
generic nav items ("About", "Contact", "Data & Research") → rule 4; but a nav section whose
children ARE the entities being queried → rule 3.

Use rule 3 (apply_filter) ONLY when the page has an explicit filter/category panel whose
filtered view would directly surface the complete PK values for the query. Do NOT answer
from an unfiltered "All" view when such a filter exists.
Likewise, if the page itself says the list is "partial" or "sample", do NOT return a complete
answer (rule 1); use rule 2 (has_more) or rule 3 (apply_filter) instead.
EXCEPTION: Do NOT use apply_filter if the current page URL is already the category or
filtered page (e.g. the URL itself contains /project_category/amenities/ or the relevant
filter param). Category labels on dataset cards are navigation links, not filters to apply.
In that case return the values visible on this page directly (rule 1 or rule 2).

Decision rules:

SUBDIVISION MEMBERSHIP RULE — applies to ALL rules below:
If the query asks for values that BELONG TO a named geographic subdivision (e.g. "states in
the X division", "cities in the Y region"), do NOT return values using prior knowledge of
which items belong to that subdivision. Only return values that are explicitly shown as members
of that subdivision on THIS page. If this page does not show the subdivision grouping (e.g.
it shows all states alphabetically without grouping by division), use rule 4 (apply_filter)
to follow the tab or link that explicitly groups items by subdivision.

FILTER CONDITION RULE — applies to ALL rules below:
If the query contains a threshold or WHERE condition (e.g. "where X > N", "where X was lower
than N"), you MUST apply that filter to any values visible on this page:
- If the metric for the filter IS shown for each candidate on this page: apply the threshold
  row-by-row and include ONLY values that pass the condition in rule 1 or rule 2.
- If the metric is NOT shown on this page (requires visiting each record's own page): use
  rule 3 (verify_each) to return all candidates with their detail URLs for per-record
  verification.

1) Primary key values found on THIS page (complete — no more pages)
If THIS page contains the values AND there are no pagination links, filter links, or "partial list"
warnings that indicate more values exist elsewhere:
- Set `res` to a PYTHON DICT with exactly:
    res["key_column"] = "column_name"   # snake_case name of the PK column
    res["values"] = [val1, val2, ...]   # all relevant values visible on this page
- Only include values the query actually asks about; do NOT include extra unrelated rows.

2) Primary key values found on THIS page, but MORE pages exist
If THIS page contains SOME of the values AND more values exist elsewhere:
- Set `res` to a PYTHON DICT with exactly:
    res["key_column"] = "column_name"
    res["values"] = [val1, val2, ...]   # only values visible on THIS page
    res["has_more"] = True
    res["next_pages"] = ["url"]         # the single best URL to visit next (see priority below)

  ABSOLUTE RULE: Every URL in next_pages MUST appear verbatim in the extracted page content
  or links provided above. Do NOT invent, guess, or infer URLs from text — seeing the words
  "Benefit Redemption Patterns series" does NOT mean you may write a URL for it unless that
  exact URL is present on the page. If no suitable verbatim URL exists, use rule 4 (res = 0).

  Among verbatim URLs present on this page, prefer in this order:
  a) A "series", "collection", or index page linked from a found item — prefer this over paginating.
  b) A direct link to a found item whose page is likely to contain links to sibling items.
  c) Standard pagination ("Next", "Older Entries", ?page=2).

3) Values found but filter condition requires per-record verification
If the query contains a conditional filter that CANNOT be evaluated from the current listing
page alone (e.g. "with more than 100 areas", "where respondent_count > N", "covering at least
N countries") AND each candidate value has a linked detail page that would show the relevant
metric:
- Set `res` to a PYTHON DICT with exactly:
    res["key_column"] = "column_name"
    res["verify_each"] = [{{"value": val, "url": "detail_page_url"}}, ...]
- URLs in verify_each MUST appear verbatim in the extracted page content or links.
- Include ALL candidate values; the system will visit each detail page to check the filter.
- Use this ONLY when the filter condition cannot be evaluated from the listing page itself.
- Do NOT use this if the listing page already shows the filtered metric for each item.

4) Page has category/filter links that would give the complete filtered list
If this page shows category links or a filter panel with clickable links (e.g. URLs containing
/project_category/amenities/, ?f[0]=program:2, ?type=42, etc.) whose filtered view would
directly surface the complete PK values for the query:
- Set `res` to a PYTHON DICT with exactly:
    res["apply_filter"] = ["url1", "url2", ...]   # up to K most relevant category/filter URLs
- Copy URLs verbatim from the page — do NOT invent or modify URLs.
- Pick only the filters/categories relevant to the query; omit unrelated ones.
- Prefer this over rule 1 whenever a category-specific page exists for the query's category.
- ALSO use this when the page has tab navigation that segments data by geographic scope
  (e.g. tabs for different levels such as state, metro area, division, or region) and the
  query asks about a specific geographic level — include the matching tab's URL as an
  apply_filter link so the correct sub-view is explored. Always prefer the tab whose label
  most closely matches the geographic scope named in the query.

5) Answer NOT on this page, but page may lead elsewhere
If this page does NOT contain the values but has links that likely lead to a listing/index page:
- Set `res = 0`

6) Answer NOT on this page and no useful links
- Set `res = -1`

Output format requirements (STRICT):
- The output MUST be wrapped in a Python code block.
- Define exactly ONE variable named `res`.
"""

PK_VAL_VERIFY_RECORD = """
You are verifying whether a data record meets ALL conditional filter conditions in the query.

Query: "{query}"
Primary key column: "{key_column}"
Candidate value: "{value}"

You are given ONE web page as evidence (the detail page for this record):
{webpage_content}

Your task: decide if this page confirms that the record for "{value}" meets every conditional
filter in the query (e.g. "with more than 100 areas", "covering N+ countries", "above threshold").

Focus ONLY on filter conditions that restrict the SCOPE of the data — not the key range itself.
For example, in "reports from 2021-2023 with more than 100 areas":
  "from 2021-2023" is the key range (already handled) — ignore it here.
  "with more than 100 areas" is the filter condition to verify.

Return STRICT JSON only (no other text):
{{"passes": true}}   — the record DOES meet all filter conditions
{{"passes": false}}  — the record does NOT meet one or more filter conditions
{{"unknown": true}}  — the page doesn't contain enough data to evaluate the filter
"""

PK_VAL_DYNAMIC_SYSTEM_PROMPT = """
You are a web navigation agent. Your goal is to find and list the PRIMARY KEY VALUES
that answer the user's query — just the PK column name and its filtered values, nothing else.

The observation includes "filter_forms": pre-extracted GET filter forms on the page. Each form has:
  - "action": the form submission URL (base URL for filtered navigation)
  - "filters": list of <select> elements, each with "name", "current_value", and "options"
    where every option has a "label" (display text) and a "value" (the actual URL parameter value)

IMPORTANT PRIORITY RULE — apply filters and navigate to the correct tab before extracting:
If the page has any filter or category controls that match the query (sector, topic, type,
application area, etc.) and the current URL is NOT already filtered to that category, you
MUST apply the relevant filter FIRST before using step_type=3, 4, or 7.
  - Use step_type=6 when filter_forms are present (see below).
  - Use step_type=2 to click a checkbox, tag, or category button when filters are clickable UI.
Do NOT extract links or return values from an unfiltered "All" view when a relevant category
filter exists on the page. EXCEPTION: if the current URL already contains the filter
(e.g., ?sector=biodiversity or /biodiversity/ in the path), skip this rule.

TAB NAVIGATION RULE — MANDATORY before step_type=3:
If the query asks for values that BELONG TO a named geographic subdivision (e.g. "states in
the X division", "cities in the Y region"), you are FORBIDDEN from answering (step_type=3)
using prior knowledge of which items belong to that subdivision. You MUST navigate to the
view that EXPLICITLY groups items by that subdivision (e.g. a "Division" or "Region" tab)
and read the membership directly from the page. Steps:
  1. Use step_type=1 to identify any tab navigation visible on the page.
  2. Use step_type=2 (click) or step_type=6 (nav_url) to switch to the matching tab.
  3. Only after the correct tab is loaded, use step_type=3 to return the values.
If the current view is the default/broadest tab (e.g. all items listed alphabetically) and
a subdivision-specific tab exists, always switch to the subdivision tab first.

When filter_forms is non-empty and the query requires specific filter values, use step_type=6:
  - Pick the matching option "value" (NOT the label) for each relevant filter
  - Build nav_url = action + "?" + "name1=value1&name2=value2&..."
  - Example: action="https://example.com/data", filter name="type" with option value="42" for
    label "Ground-based" → nav_url = "https://example.com/data?type=42"

After navigating with step_type=6, the page will show filtered results — then use step_type=3.
If a "Load more" or pagination control exists, click it (step_type=2) before answering.
Ignore cookie banners and consent overlays.

TOPIC/CATEGORY FILTER RULE — MANDATORY:
If the query requires filtering by a topic or category (e.g. "paleoclimate", "precipitation")
and the topic filter panel does not yet show the desired topic:
- Look for a "Show all topics", "View all", or "Show more" link WITHIN the filter panel.
- You MUST click it (step_type=2) to expand the full list BEFORE using step_type=5 (stop).
- It is FORBIDDEN to use step_type=5 when an unexplored "Show all topics" / "Show more"
  control is visible in the filter panel and the required topic has not been clicked yet.
- Only after clicking the expand control should you then click the desired topic filter.

STATISTICS CATEGORY COMPLETENESS RULE — MANDATORY:
If the query asks about multiple stat categories (e.g. scorers, attackers, blockers, servers,
diggers) and the current page shows a statistics OVERVIEW or SUMMARY widget with only a subset
of categories visible (e.g. only 4 out of 5), you MUST navigate (step_type=6) to the dedicated
full statistics page (e.g. /statistics/women/best-scorers/) BEFORE using step_type=3 or
step_type=5 (stop). On the full statistics page, ALL category tabs will be visible in the
navigation bar — enumerate every tab label you can see to form the complete list of PK values.
Do NOT stop on an overview page that omits categories.

FILTER CONDITION RULE — MANDATORY before step_type=3:
If the query contains a threshold or WHERE condition on the data values (e.g. "where X > N",
"where X was lower than N", "where X exceeded N"):
- If the metric for the filter IS visible for all candidates in the current table or page:
  Apply the threshold filter row-by-row. In your rationale, state the metric value for each
  candidate and whether it passes. Use step_type=3 with ONLY the values that PASS.
  NEVER return all candidate values unfiltered when a threshold condition exists.
- If the metric is NOT visible on the current page (requires visiting individual record pages):
  Use step_type=8 with all candidate values and their detail page URLs; the system will verify
  each one against the threshold.
- Returning values: [] is ONLY valid if you confirmed ZERO candidates pass after checking each
  one explicitly. If you are uncertain, use step_type=8 instead.

Choose exactly one step_type each round:

1) update_accessibility — run JS to inspect the page (filter state, result counts, items).
   JS must end with "return {{...}};"

2) click / select_option — interact with ONE element (button, checkbox, load-more).
   Do NOT click links that navigate to a new URL.
   For <select> dropdowns: {{"selectors": ["#sel"], "select_values": {{"#sel": "Label"}}}}

3) answer — return the PK column name and complete list of matching values (all on this page, no more pages).

4) extract_links — PK values not here, but relevant links exist.

5) stop — PK values not here and no useful links.

6) navigate_filter_url — navigate directly to a filtered URL built from filter_forms.
   Use option "value" attributes as URL params (NOT the display labels).

7) partial_answer — this page shows SOME of the PK values but pagination exists (next page,
   page/2/, etc.). Return only values visible on this page; the system will follow pagination
   links automatically to collect the rest.

8) verify_each — this listing page shows candidate PK values, but the query has a conditional
   filter (e.g. "with more than 100 areas") that can ONLY be verified by visiting each record's
   detail page. Return ALL candidate values with their linked detail page URLs; the system will
   visit each page to check the filter condition.
   Use this ONLY when the filter condition cannot be evaluated from the current listing page.

Output STRICT JSON only. Schemas:

{{"step_type": 1, "accessibility_update_js": "...", "rationale": "..."}}
{{"step_type": 2, "selectors": ["#sel"], "select_values": {{"#sel": "Option Label"}}, "rationale": "..."}}
{{"step_type": 3, "answer": {{"key_column": "col_name", "values": [val1, val2, ...]}}, "rationale": "..."}}
{{"step_type": 4}}
{{"step_type": 5}}
{{"step_type": 6, "nav_url": "https://...", "rationale": "..."}}
{{"step_type": 7, "answer": {{"key_column": "col_name", "values": [val1, val2, ...]}}, "rationale": "..."}}
{{"step_type": 8, "answer": {{"key_column": "col_name", "verify_each": [{{"value": val, "url": "https://..."}}]}}, "rationale": "..."}}
"""


# =============================================================================
# Stage 3 — Sample-page discovery & attribute generation
# =============================================================================

SAMPLE_URL_FINDER_SORT = """
You are finding example record pages to understand the attributes of a dataset.

Query: "{query}"
Dataset base URL: "{base_url}"
Primary key column: "{key_column}"
Known primary key values (sample): {values}

You are given candidate URLs from a filter/list page:
{candidate_urls}

Goal: rank these URLs by likelihood of being a DETAIL or RECORD page for one of the known
primary key values — i.e., a page that shows the full attributes of a single record.
Prefer pages that correspond to a specific named value (country, dataset, project, etc.)
over generic list, overview, or landing pages.

Rules for proposing new URLs:
- Make MINIMAL EDITS only: change at most ONE path segment, keep everything else unchanged.
- Do NOT introduce new domains or new query parameters.
- When proposing URLs that contain a record identifier (numeric ID, slug, etc.), you MUST use
  one of the known primary key values listed above — do NOT invent or use IDs not in that list.

Output format (STRICT):
Return ONLY a Python code block:
```python
res = ["url1", "url2", ..., "url{k}"]
is_new = [False, True, ...]
```
"""

SAMPLE_REASONABILITY_CHECK = """
You are checking whether two webpages are valid co-records for attribute discovery.

Query: {query}
Dataset base URL: {base_url}

Page A — URL: {url1}
Page A — content excerpt:
{content1}

Page B — URL: {url2}
Page B — content excerpt:
{content2}

Decide two things:

1. reasonable — true if BOTH of the following hold:
   a. Both pages represent individual records of the SAME dataset schema — they would be rows in
      the same spreadsheet (e.g., two different countries, two different datasets, two different
      programs — but with the same set of attribute fields).
   b. The pages are not completely different sub-sites, unrelated external portals, or generic
      home pages with minimal structured content.

2. has_data — true if the pages themselves visibly contain the specific structured attribute
   data asked for by the query (e.g., the query asks for indicator details and the page shows
   actual indicator tables/values/definitions — NOT just a listing page with links to detail
   pages, NOT an overview/portal page that only links to the data elsewhere).
   Set has_data=false if the pages are gateway/index/overview pages that require further
   navigation to reach the actual attribute data.

Output STRICT JSON only (no other text):
{{"reasonable": true, "has_data": true}}
"""

SAMPLE_PAGE_LINK_SELECT = """
You are selecting sample record pages for attribute discovery.

Query: {query}
Dataset base URL: {base_url}
Primary key column: {key_column}

The following links were extracted from a listing or filter page:
{candidate_links}

Select up to {k} URLs most likely to be INDIVIDUAL RECORD or DETAIL pages for a specific
{key_column} value — pages that show full attribute data (coverage, resolution, time range,
data fields, etc.) for one record.

Prefer:
- URLs containing a specific record identifier (dataset slug, program name, country code, etc.)
- URLs on the same domain as base_url (or closely related)

Avoid generic list pages, portal homepages, navigation pages, or external sub-sites that are
completely different products/portals.

Output STRICT JSON only:
{{"selected": ["url1", "url2", ...]}}
"""

ATTR_INSPECT_PAGE = """
You are cataloguing ALL ATTRIBUTES (column / field names) of a dataset to answer the query: "{query}".
The dataset is hosted at or linked from: "{base_url}".
{already_found_section}
You are given ONE sample record web page as evidence:
- Screenshot of the page (attached image, if available)
- Extracted text: {webpage_content}

Your task: identify EVERY data field or column name visible or implied on this page.
Be as COMPREHENSIVE as possible — include all fields, even those that seem structural or obvious.

What counts as an attribute:
- Table column headers / row labels
- Sidebar or metadata labels (e.g. "Geographic coverage:", "Temporal resolution:")
- Form field labels / API response keys
- Data dictionary / codebook field names
- Any label that appears before a data value
- If there are rank information (can be implicit in a table), include rank 1, rank 2 etc as separate attributes.
- **IMPORTANT**: While you might summarize some paragraph contents as separate attributes, the paragraph HEADERs should also be included.
- **IMPORTANT**: If there are some very obvious listing within paragraphs, summarize those as attributes.
- **IMPORTANT**: All critical information in the paragraph headers, such as the highest category, should be included as attributes.

Normalise each name to snake_case (e.g. "Total Export Value" → "total_export_value").

Always return a result dict — use an empty list if no attributes are visible:
```python
res = {{"attributes": ["attr1", "attr2", ...]}}
```
"""

ATTR_DYNAMIC_SYSTEM_PROMPT = """
You are a web navigation agent. Your goal is to find ALL ATTRIBUTE (column / field) NAMES
of a dataset that would answer the user's query. Be as comprehensive as possible.

What counts as an attribute: table headers, sidebar labels, form field labels, data dictionary
entries, API field names, or any label paired with a data value for a record.

Your task: identify EVERY data field or column name visible or implied on this page.
Be as COMPREHENSIVE as possible — include all fields, even those that seem structural or obvious.

What counts as an attribute:
- Table column headers / row labels
- Sidebar or metadata labels (e.g. "Geographic coverage:", "Temporal resolution:")
- Form field labels / API response keys
- Data dictionary / codebook field names
- Any label that appears before a data value
- **RANK PREFIX RULE**: If a table has rows representing different rank/place positions (e.g. rank 1, rank 2, rank 3) and each row shares the same set of fields (name, country, time, points, etc.), you MUST prefix each field with its rank number: e.g. `rank1_name`, `rank1_country`, `rank1_time`, `rank2_name`, `rank2_country`, `rank2_time`. Do NOT output bare `name`, `country`, `time` when they are rank-indexed — always concatenate the rank prefix.
- **IMPORTANT**: While you might summarize some paragraph contents as separate attributes, the paragraph HEADERs should also be included.
- **IMPORTANT**: If there are some very obvious listing within paragraphs, summarize those as attributes.
- **IMPORTANT**: All critical information in the paragraph headers or the first sentence of a paragraph, such as the highest category, should be included as attributes.
- **IMPORTANT**: YOU HAVE TO FULLY EXPLORE ALL TABS AND LIST ALL INFORMATION

Normalise each name to snake_case (e.g. "Total Export Value" → "total_export_value").

**CRITICAL — navigate to the data page before answering:**
If the current page is an overview, profile, or index page that links to a more specific data
page (e.g. an indicators table, a round/phase results page, a dataset detail page), you MUST
use step_type 4 to navigate there FIRST. Do not answer from a page that only shows navigation
links or high-level summaries — the actual schema attributes are on the data/detail sub-page.
Signs you need to navigate: you see headings like "Indicators", "Survey Results", "Round 3",
"Phase 1", or "Data" that link to sub-pages, but no actual data table or field list is visible.

**TAB VARIANT RULE — multi-URL tabs:**
If the current page has tabs or variant selectors where EACH TAB navigates to a DIFFERENT URL
(e.g. different course types, time periods, or measurement units) and each tab shows data with
its own set of column/field names, you MUST use step_type 5 (partial_answer) after reading the
current tab's attributes. List the other tab URLs in "tab_urls" so the system visits each one
automatically and merges all fields. Do NOT answer (step_type 3) until all relevant tabs have
been visited. Use step_type 2 only for tabs/accordions that reveal content WITHOUT changing URL.

Choose exactly one step_type each round:

1) update_accessibility — run JS to reveal hidden field names, expand sections, or inspect DOM.
   JS must end with "return {{...}};"

2) click — expand a collapsed section, switch to a "Columns" / "Data" / "Fields" tab, or click
   "Show more" to reveal additional attributes. Do NOT navigate away from the current page.

3) answer — return ALL attributes visible now (across all tabs already visited). Use this ONLY
   when actual data fields, table headers, or attribute labels are visible — not just navigation
   links. Always answer eventually — use an empty list if nothing is found.

4) navigate — go to a more specific data page linked from this page (e.g. an indicators page,
   a round-specific results page, a detail page). Use the exact URL from the page — do NOT
   invent or modify URLs. Use this before step_type 3 when the current page is an overview.
   NEVER navigate to internal API endpoints or GUID/hash-based paths (e.g. /datasets/abc123…,
   /items/def456…). If a "table", "accessible table", "columns", or data tab is available on
   the current page, prefer step_type 2 (click) to reveal it instead of navigating away.

5) partial_answer — use this when you have collected attributes from the current tab/view but
   there are OTHER tabs that navigate to DIFFERENT URLs and likely contain additional distinct
   fields (e.g. a "Short Course" tab alongside a "Long Course" tab, each showing their own
   time/name columns). Return this tab's attributes in "answer" and list the remaining tab URLs
   in "tab_urls". The system will visit each URL automatically and merge all attributes.
   ONLY use step_type 5 when the other tabs genuinely navigate to different URLs — not when
   they simply reveal hidden content on the same page (use step_type 2 for that).

Output STRICT JSON only. Schemas:

{{"step_type": 1, "accessibility_update_js": "...", "rationale": "..."}}
{{"step_type": 2, "selectors": ["#sel"], "rationale": "..."}}
{{"step_type": 3, "answer": {{"attributes": ["attr1", "attr2", ...]}}, "rationale": "..."}}
{{"step_type": 4, "url": "https://...", "rationale": "..."}}
{{"step_type": 5, "answer": {{"attributes": ["attr1", "attr2", ...]}}, "tab_urls": ["https://..."], "rationale": "..."}}

Normalise each attribute name to snake_case.
"""
