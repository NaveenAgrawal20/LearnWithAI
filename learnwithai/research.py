"""Scholarly discovery and selected public source passages, independent of AI providers."""

import gzip
import http.client
import io
import ipaddress
import re
import socket
from contextlib import closing
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

from . import library as lib
from .providers import Failure

MAX_BYTES = 2 * 1024 * 1024


def setup():
    with closing(lib.db()) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS web_sources(
            id INTEGER PRIMARY KEY,topic INTEGER,title TEXT,url TEXT,passage TEXT,
            retrieved TEXT DEFAULT CURRENT_TIMESTAMP,kind TEXT NOT NULL);
        """)


def search_papers(query):
    try:
        with httpx.Client(timeout=10, trust_env=False) as client:
            response = client.get(
                "https://api.crossref.org/works",
                params={
                    "query.bibliographic": query,
                    "rows": 8,
                    "select": "title,DOI,URL,abstract,publisher,type,link",
                },
                headers={"User-Agent": "LearnWithAI/1.0 (personal scholarly lookup)"},
            )
            response.raise_for_status()
            items = response.json()["message"]["items"]
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise Failure(
            "Crossref lookup failed. Retry, open an official URL, or paste a source excerpt."
        ) from exc
    return [
        {
            "title": plain_text(item["title"][0]),
            "url": "https://doi.org/" + item["DOI"],
            "passage": plain_text(item.get("abstract", ""))[:4000],
            "publisher": item.get("publisher", ""),
            "kind": item.get("type", ""),
        }
        for item in items
        if item.get("title") and item.get("DOI")
    ]


def plain_text(markup):
    return " ".join(
        BeautifulSoup(markup, "html.parser").get_text(" ", strip=True).split()
    )


def split_url(url):
    try:
        parsed = urlsplit(url.strip())
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.port not in (443, None)
            or any(ch.isspace() or ord(ch) < 32 for ch in url)
        ):
            raise ValueError
    except ValueError as exc:
        raise Failure(
            "Enter a public HTTPS URL without credentials or a custom port."
        ) from exc
    return parsed


def public_addresses(host):
    """Resolve once per hop and connect to those same checked IP addresses."""
    addresses = list(
        dict.fromkeys(
            item[4][0]
            for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        )
    )
    if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
        raise Failure("This URL resolves to a private or reserved address.")
    return addresses


class PublicHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, address):
        super().__init__(host, timeout=7)
        self.address = address

    def connect(self):
        # Preserve certificate validation and TLS SNI for the original host.
        raw = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def read_url(url):
    for _ in range(5):
        parsed = split_url(url)
        host = parsed.hostname.encode("idna").decode()
        route = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=")
        if parsed.query:
            route += "?" + quote(parsed.query, safe="/%:@!$&'()*+,;=?")
        response = None
        for address in public_addresses(host)[:3]:
            conn = PublicHTTPS(host, address)
            try:
                conn.request(
                    "GET",
                    route,
                    headers={
                        "User-Agent": "LearnWithAI/1.0",
                        "Accept": "text/html,text/plain",
                    },
                )
                response = conn.getresponse()
                break
            except OSError:
                conn.close()
        if response is None:
            raise Failure(
                "Source could not be reached. Try another URL or paste an excerpt."
            )
        with closing(conn):
            if response.status in (301, 302, 303, 307, 308) and response.getheader(
                "Location"
            ):
                url = urljoin(url, response.getheader("Location"))
                continue
            if response.status != 200:
                raise Failure(
                    f"Source returned HTTP {response.status}. Try the original page or paste an excerpt."
                )
            mime = response.getheader("Content-Type", "").lower()
            if not any(
                kind in mime
                for kind in ("text/html", "text/plain", "application/xhtml+xml")
            ):
                raise Failure(
                    "URL import reads HTML and plain text. Paste an excerpt for PDFs or other files."
                )
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise Failure(
                    "The web page exceeds the import limit. Paste a short excerpt."
                )
            if response.getheader("Content-Encoding", "").lower() == "gzip":
                with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
                    data = compressed.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise Failure(
                        "The expanded page exceeds the import limit. Paste a short excerpt."
                    )
            return urlunsplit((*parsed[:4], "")), data, mime
    raise Failure(
        "Too many redirects. Use the original publisher URL or paste an excerpt."
    )


def preview(url, query):
    try:
        final_url, raw, mime = read_url(url)
    except (OSError, http.client.HTTPException, UnicodeError) as exc:
        raise Failure(
            "URL lookup failed. Check the address or paste a source excerpt."
        ) from exc
    if "text/plain" in mime:
        title = urlsplit(final_url).hostname
        candidates = re.split(r"\n\s*\n", raw.decode("utf-8", errors="replace"))
    else:
        soup = BeautifulSoup(raw, "html.parser")
        title = (
            soup.title.get_text(" ", strip=True)
            if soup.title
            else urlsplit(final_url).hostname
        )
        for tag in soup.select("script,style,nav,header,footer,aside,noscript"):
            tag.decompose()
        main = soup.select_one("main,article,[role=main]") or soup
        candidates = [
            node.get_text(" ", strip=True)
            for node in main.find_all(["p", "dd", "pre", "blockquote"])
        ]
    terms = set(re.findall(r"\w+", query.lower())) - lib.STOP
    excerpts = [
        " ".join(text.split()) for text in candidates if len(text.strip()) >= 45
    ]
    excerpts = list(dict.fromkeys(excerpts))
    excerpts.sort(
        key=lambda text: len(terms.intersection(re.findall(r"\w+", text.lower()))),
        reverse=True,
    )
    if not excerpts:
        raise Failure(
            "No readable supporting passage found. Paste an excerpt from the original source."
        )
    return {
        "title": title[:300],
        "url": final_url,
        "candidates": [x[:3000] for x in excerpts[:8]],
    }


def sources(topic_id):
    with closing(lib.db()) as db:
        return [
            dict(row)
            for row in db.execute(
                "SELECT * FROM web_sources WHERE topic=? ORDER BY id", (topic_id,)
            )
        ]


def add(topic_id, title, url, passage, kind):
    split_url(url)
    if not title.strip() or not passage.strip():
        raise Failure("A title and supporting passage are required.")
    with closing(lib.db()) as db, db:
        return db.execute(
            "INSERT INTO web_sources(topic,title,url,passage,kind) VALUES(?,?,?,?,?)",
            (topic_id, title.strip(), url.strip(), passage.strip(), kind),
        ).lastrowid


def reference(row):
    return {
        "kind": "web",
        "web_id": row["id"],
        "title": row["title"],
        "url": row["url"],
        "text": row["passage"],
        "retrieved": row["retrieved"],
        "source_kind": row["kind"],
    }


def resolve(topic_id, ids, brief):
    refs = [reference(row) for row in sources(topic_id) if row["id"] in ids]
    if set(ids) != {r["web_id"] for r in refs}:
        raise Failure("A selected web source is unavailable.")
    for ref in refs:
        if f"[W{ref['web_id']}]" not in brief or ref["text"] not in brief:
            raise Failure("A selected web passage is missing from the reviewed brief.")
    return refs
