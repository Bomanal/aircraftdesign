"""Client-side page fetch for the researcher when the model provider has no hosted web tools.

Fetches one public http(s) page, returns its text in windows, and keeps the full text so a dossier's quotes can
be checked against it. There is no search here: the researcher follows URLs it already has (for example the
source lists in the repository's data files).
"""
from __future__ import annotations
import html, ipaddress, re, socket, urllib.error, urllib.parse, urllib.request

WINDOW = 6000
MAX_PAGES = 8
MAX_BYTES = 3_000_000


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
