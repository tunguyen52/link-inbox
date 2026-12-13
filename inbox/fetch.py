"""Network helpers. Everything here is best-effort: social sites often block bots,
so a failure just means less context, never a crashed run."""
import os
import re

import requests
from bs4 import BeautifulSoup

from .extract import SOCIAL_HOSTS, _host, find_urls

UA = "Mozilla/5.0 (compatible; link-inbox/1.0; +https://github.com)"
SHORTENERS = {"t.co", "bit.ly", "buff.ly", "lnkd.in", "tinyurl.com", "ow.ly", "dlvr.it",
              "l.facebook.com", "lm.facebook.com", "goo.gl", "rebrand.ly", "shorturl.at"}


def _get(url, **kw):
    kw.setdefault("timeout", 15)
    kw.setdefault("headers", {"User-Agent": UA, "Accept-Language": "en"})
    return requests.get(url, **kw)


def resolve(url: str) -> str:
    """Follow short links (t.co etc.) and Facebook's l.facebook.com?u=... redirector."""
    host = _host(url.split("/")[2]) if "//" in url else ""
    if host in ("l.facebook.com", "lm.facebook.com"):
        m = re.search(r"[?&]u=([^&]+)", url)
        if m:
            return requests.utils.unquote(m.group(1))
    if host not in SHORTENERS:
        return url
    try:
        r = _get(url, allow_redirects=True, stream=True)
        r.close()
        return r.url
    except requests.RequestException:
        return url


LOGIN_PATHS = ("/login", "/checkpoint", "/accounts/login", "/i/flow/login", "/signup")
LOGIN_TEXT = re.compile(r"log ?in(to| to)? (facebook|instagram|threads)|to start sharing and connecting|"
                        r"^(log ?in|sign ?in|login)\b|see more on facebook|you must log in", re.I)
BARE_SITE_TITLES = {"facebook", "instagram", "threads", "x", "linkedin", "error", "page not found"}


def is_login_wall(final_url: str, title: str, desc: str) -> bool:
    """True when a site showed its login page instead of the post."""
    path = requests.utils.urlparse(final_url).path.lower()
    if path.startswith(LOGIN_PATHS):
        return True
    if LOGIN_TEXT.search(title) or LOGIN_TEXT.search(desc[:200]):
        return True
    return title.strip().lower() in BARE_SITE_TITLES and not desc.strip()


def clean_social_text(text: str) -> str:
    # Facebook prefixes post text with "74K views · 648 reactions | "
    return re.sub(r"^[\d.,]+[KM]?\s+\w+\s+·\s+[\d.,]+[KM]?\s+\w+\s+\|\s*", "", text).strip()


def fetch_post(url: str) -> dict:
    """Return {'title', 'text', 'author', 'links'} for a post or page."""
    host = _host(url.split("/")[2])
    try:
        if host == "x.com":
            r = _get("https://publish.x.com/oembed",
                     params={"url": url, "omit_script": "true", "dnt": "true"})
            if r.ok:
                data = r.json()
                soup = BeautifulSoup(data.get("html", ""), "html.parser")
                p = soup.find("p")
                links = [a["href"] for a in (p.find_all("a", href=True) if p else [])]
                return {"title": "", "text": p.get_text(" ", strip=True) if p else "",
                        "author": data.get("author_name", ""), "links": links, "social": True}
        r = _get(url)
        if not r.ok or "html" not in r.headers.get("content-type", ""):
            return {}
        soup = BeautifulSoup(r.text, "html.parser")

        def meta(*names):
            for n in names:
                tag = soup.find("meta", attrs={"property": n}) or soup.find("meta", attrs={"name": n})
                if tag and tag.get("content"):
                    return tag["content"].strip()
            return ""

        title = meta("og:title", "twitter:title") or (soup.title.get_text(strip=True) if soup.title else "")
        desc = meta("og:description", "twitter:description", "description")
        if is_login_wall(r.url, title, desc):
            return {"login_wall": True, "social": host in SOCIAL_HOSTS}
        if host in SOCIAL_HOSTS:  # Threads/Facebook: page links are site chrome; keep the text
            text = clean_social_text(title if len(title) > len(desc) else desc)
            return {"title": "", "text": text, "author": "", "links": [], "social": True}
        if host == "github.com":
            return {"title": title, "text": desc, "author": "", "links": []}
        # For articles, grab a slice of body text and its outbound links.
        body = ""
        main = soup.find("article") or soup.find("main")
        if main:
            body = main.get_text(" ", strip=True)[:3000]
        links = [a["href"] for a in (main or soup).find_all("a", href=True)
                 if a["href"].startswith("http")][:200]
        return {"title": title, "text": (desc + "\n" + body).strip(), "author": "", "links": links}
    except (requests.RequestException, ValueError):
        return {}


def github_repo_info(full_name: str) -> dict:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": UA}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    try:
        r = requests.get(f"https://api.github.com/repos/{full_name}", headers=headers, timeout=15)
        if not r.ok:
            return {}
        d = r.json()
        return {"name": d["full_name"], "description": d.get("description") or "",
                "stars": d.get("stargazers_count", 0), "language": d.get("language") or "",
                "pushed_at": d.get("pushed_at", "")[:10], "archived": d.get("archived", False)}
    except (requests.RequestException, ValueError, KeyError):
        return {}


def all_links(text: str) -> list[str]:
    return [resolve(u) for u in find_urls(text)]
