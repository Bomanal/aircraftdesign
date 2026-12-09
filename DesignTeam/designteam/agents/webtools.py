"""Client-side web search (Tavily) and page fetch for the researcher when the provider has no hosted web tools.

``tavily_search`` queries the Tavily Search API (requires ``TAVILY_API_KEY`` in the environment or ``.env``)
to discover authoritative public URLs. ``fetch`` opens one public http(s) page, returns its text in windows,
and stores the full text so a dossier's verbatim quotes are verified against it.
"""
from __future__ import annotations
import html, ipaddress, json, os, re, socket, urllib.error, urllib.parse, urllib.request

WINDOW = 6000
MAX_PAGES = 8
MAX_SEARCHES = 8
MAX_BYTES = 3_000_000
TAVILY_URL = "https://api.tavily.com/search"


def tavily_search(query, max_results=5, search_depth="basic", _run=None):
    """Search the public web via the Tavily API. Returns concise results (title, url, snippet, score).
    URLs returned here must still be opened with ``web_fetch`` before quoting them verbatim in a dossier."""
    api_key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not api_key:
        raise ValueError("TAVILY_API_KEY is not set in the environment or DesignTeam/.env; use read_repo_file or web_fetch on known URLs instead")
    if not query or not str(query).strip():
        raise ValueError("give a non-empty search query")
    if _run is not None:
        _run["searches"] = _run.get("searches", 0) + 1
        if _run["searches"] > MAX_SEARCHES:
            raise ValueError(f"search budget used up ({MAX_SEARCHES} searches). Open your best URLs with web_fetch or submit the dossier.")
    max_results = max(1, min(int(max_results), 10))
    depth = search_depth if search_depth in ("basic", "advanced") else "basic"
    payload = json.dumps(dict(
        api_key=api_key,
        query=str(query).strip(),
        max_results=max_results,
        search_depth=depth,
        include_answer=False,
        include_raw_content=False,
    )).encode("utf-8")
    req = urllib.request.Request(
        TAVILY_URL,
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "designteam-research/0.2"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            body = json.loads(r.read(MAX_BYTES).decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise ValueError(f"Tavily search answered HTTP {exc.code}; check TAVILY_API_KEY or retry") from None
    except (urllib.error.URLError, TimeoutError, socket.timeout, json.JSONDecodeError) as exc:
        raise ValueError(f"Tavily search failed ({type(exc).__name__}); try read_repo_file or another query") from None
    rows = []
    for item in body.get("results", [])[:max_results]:
        rows.append(dict(
            title=item.get("title", ""),
            url=item.get("url", ""),
            snippet=(item.get("content") or "")[:500],
            score=item.get("score"),
        ))
    return dict(query=query, provider="tavily", results=rows,
                note="Call web_fetch on any URL you want to quote verbatim in submit_dossier.")


def _public(host):
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    return all(ipaddress.ip_address(i[4][0]).is_global for i in infos)


def page_text(raw, content_type):
    text = raw.decode("utf-8", "replace")
    if "html" in content_type or "<html" in text[:2000].lower():
        text = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", text)
        text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", text))
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()


def fetch(url, offset=0, _run=None):
    """Tool function. Returns a window of the page text; ``offset`` continues a long page."""
    u = urllib.parse.urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("only http and https URLs can be fetched")
    if not _public(u.hostname):
        raise ValueError("that host is not a public internet address")
    pages = _run.setdefault("pages", {}) if _run is not None else {}
    if url not in pages:
        if _run is not None:
            _run["fetches"] = _run.get("fetches", 0) + 1
            if _run["fetches"] > MAX_PAGES * 2 or len(pages) >= MAX_PAGES:
                raise ValueError(f"page budget used up ({MAX_PAGES} pages). Write the dossier from what you have read; "
                                 f"'insufficient_evidence' is a valid result.")
        req = urllib.request.Request(url, headers={"User-Agent": "designteam-research/0.1", "Accept": "text/html,text/plain,application/json"})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                ctype = r.headers.get("Content-Type", "")
                if "pdf" in ctype or url.lower().endswith(".pdf"):
                    raise ValueError("this is a PDF, which this tool cannot read; look for an HTML page with the figure")
                raw = r.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise ValueError(f"the site answered HTTP {exc.code}; try another source") from None
        except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
            raise ValueError(f"could not reach the site ({type(exc).__name__}); try another source") from None
        if len(raw) > MAX_BYTES:
            raise ValueError("the page is larger than 3 MB; try a more specific page")
        pages[url] = page_text(raw, ctype)
        if _run is not None:
            _run["seen_urls"].append(url)
    text = pages[url]
    window = text[offset:offset + WINDOW]
    more = offset + WINDOW < len(text)
    return dict(url=url, total_characters=len(text), offset=offset, text=window,
                next_offset=offset + WINDOW if more else None,
                note="More text follows; call again with next_offset." if more else "End of page.")


def normalise(s):
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def quote_in(quote, text):
    return normalise(quote) in normalise(text)
