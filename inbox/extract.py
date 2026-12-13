"""Pure helpers: find URLs, normalize them, and pick out the 'resources' a post points to.

Two different posts about the same GitHub repo should end up with the same resource key,
which is what lets us detect duplicates.
"""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+", re.IGNORECASE)

# Query params that only track where a click came from.
TRACKING_PARAMS = {"fbclid", "gclid", "igshid", "mibextid", "si", "s", "t", "ref", "ref_src",
                   "ref_url", "rdid", "share_id", "xmt", "slof"}

# github.com/<this>/... are site pages, not repos.
GITHUB_NON_REPO = {"about", "features", "topics", "orgs", "sponsors", "settings", "marketplace",
                   "explore", "trending", "collections", "login", "signup", "notifications",
                   "search", "pricing", "enterprise", "apps", "site", "readme", "events"}

SOCIAL_HOSTS = {"x.com", "twitter.com", "facebook.com", "threads.net", "threads.com",
                "instagram.com", "linkedin.com", "reddit.com", "fb.com", "fb.watch"}


def find_urls(text: str) -> list[str]:
    seen, out = set(), []
    for u in URL_RE.findall(text or ""):
        u = u.rstrip(".,;:!?")
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _host(netloc: str) -> str:
    h = netloc.lower().split("@")[-1].split(":")[0]
    for prefix in ("www.", "m.", "mobile.", "web."):
        if h.startswith(prefix):
            h = h[len(prefix):]
    if h in ("twitter.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com"):
        h = "x.com"
    if h == "threads.com":
        h = "threads.net"
    return h


def canonical_url(url: str) -> str:
    """Normalize a URL so trivially different links compare equal."""
    parts = urlsplit(url.strip())
    host = _host(parts.netloc)
    path = re.sub(r"/+$", "", parts.path) or ""
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
             if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS]
    # Social post URLs: the path identifies the post, the query is noise.
    if host in SOCIAL_HOSTS and host != "facebook.com":
        query = []
    if host == "facebook.com":  # keep only params that identify a post
        query = [(k, v) for k, v in query if k in ("story_fbid", "id", "v", "fbid")]
    return urlunsplit(("https", host, path, urlencode(sorted(query)), ""))


def resource_key(url: str) -> str | None:
    """Return a stable key for 'the thing' a URL points to, or None if it isn't one we track.

    github.com/Owner/Repo/tree/main/x -> github:owner/repo
    arxiv.org/pdf/2401.12345v2        -> arxiv:2401.12345
    huggingface.co/org/model          -> hf:org/model
    """
    p = urlsplit(url)
    host = _host(p.netloc)
    segs = [s for s in p.path.split("/") if s]
    if host == "github.com" and len(segs) >= 2 and segs[0].lower() not in GITHUB_NON_REPO:
        repo = re.sub(r"\.git$", "", segs[1])
        return f"github:{segs[0].lower()}/{repo.lower()}"
    if host.endswith("github.io") and host != "github.io":
        owner = host.split(".")[0]
        return f"github:{owner}/{segs[0].lower()}" if segs else None
    if host in ("arxiv.org", "export.arxiv.org") and len(segs) >= 2 and segs[0] in ("abs", "pdf", "html"):
        aid = re.sub(r"(v\d+)?(\.pdf)?$", "", segs[1])
        return f"arxiv:{aid}"
    if host == "huggingface.co" and len(segs) >= 2:
        if segs[0] in ("datasets", "spaces") and len(segs) >= 3:
            return f"hf:{segs[0]}/{segs[1].lower()}/{segs[2].lower()}"
        if segs[0] not in ("docs", "blog", "papers", "learn", "posts", "collections", "settings"):
            return f"hf:{segs[0].lower()}/{segs[1].lower()}"
    return None


def resource_url(key: str) -> str:
    kind, ident = key.split(":", 1)
    return {"github": f"https://github.com/{ident}",
            "arxiv": f"https://arxiv.org/abs/{ident}",
            "hf": f"https://huggingface.co/{ident}"}[kind]


def platform_of(url: str) -> str:
    host = _host(urlsplit(url).netloc)
    names = {"x.com": "X", "facebook.com": "Facebook", "fb.com": "Facebook", "fb.watch": "Facebook",
             "threads.net": "Threads", "instagram.com": "Instagram", "linkedin.com": "LinkedIn",
             "reddit.com": "Reddit", "github.com": "GitHub", "youtube.com": "YouTube",
             "youtu.be": "YouTube", "arxiv.org": "arXiv", "huggingface.co": "Hugging Face"}
    return names.get(host, host)


AI_WORDS = re.compile(r"\b(ai|llm|gpt|claude|gemini|agent|agents|rag|model|models|transformer|"
                      r"diffusion|prompt|fine-?tun\w*|embedding|ml|neural|mcp|inference)\b", re.I)
FIN_WORDS = re.compile(r"\b(stock|stocks|etf|portfolio|invest\w*|trading|trade|options|dividend|"
                       r"crypto|bitcoin|finance|financial|backtest\w*|budget\w*|retire\w*|tax|fund)\b", re.I)


def guess_category(text: str) -> str:
    """Keyword fallback used only when no LLM key is configured."""
    ai, fin = len(AI_WORDS.findall(text)), len(FIN_WORDS.findall(text))
    if ai == fin == 0:
        return "other"
    return "ai" if ai >= fin else "finance"
