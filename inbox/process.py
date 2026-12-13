"""Turn GitHub issues into inbox items.

Each run sweeps *all* issues, so it doesn't matter which event triggered it or whether
runs were skipped: any issue not yet processed gets processed, and every item's
open/done status is synced from its issue.

  python -m inbox.process            # in GitHub Actions
  python -m inbox.process --render   # just rebuild INDEX.md from docs/items.json
"""
import json
import os
import sys
from pathlib import Path

import requests

from . import fetch, llm
from .extract import canonical_url, find_urls, guess_category, platform_of, resource_key, resource_url
from .render import render_index

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "docs" / "items.json"
API = "https://api.github.com"


class GitHub:
    def __init__(self, repo: str, token: str):
        self.repo = repo
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}",
                               "Accept": "application/vnd.github+json"})

    def _req(self, method, path, **kw):
        r = self.s.request(method, f"{API}/repos/{self.repo}{path}", timeout=30, **kw)
        r.raise_for_status()
        return r.json() if r.content else None

    def issues(self):
        page = 1
        while True:
            batch = self._req("GET", "/issues", params={"state": "all", "per_page": 100,
                                                        "page": page, "direction": "asc"})
            yield from (i for i in batch if "pull_request" not in i)
            if len(batch) < 100:
                return
            page += 1

    def comment(self, n, body):
        self._req("POST", f"/issues/{n}/comments", json={"body": body})

    def add_labels(self, n, labels):
        if labels:
            self._req("POST", f"/issues/{n}/labels", json={"labels": labels})

    def update(self, n, **fields):
        self._req("PATCH", f"/issues/{n}", json=fields)


def load_db():
    if DB.exists():
        return json.loads(DB.read_text())
    return {"items": [], "processed_issues": []}


def save_db(db):
    db["items"].sort(key=lambda i: i["issue"])
    DB.write_text(json.dumps(db, indent=2, ensure_ascii=False) + "\n")
    render_index(db, ROOT / "INDEX.md")


def build_item(issue: dict) -> tuple[dict, str]:
    """Gather everything we can about one saved link (no side effects on GitHub)."""
    raw = f"{issue['title']}\n{issue.get('body') or ''}"
    urls = [fetch.resolve(u) for u in find_urls(raw)]
    source = urls[0] if urls else None
    note = issue.get("body") or ""
    for u in find_urls(note):
        note = note.replace(u, "")
    note = note.strip()

    post = fetch.fetch_post(source) if source else {}
    from_post = [fetch.resolve(u) for u in post.get("links", []) + find_urls(post.get("text", ""))]

    def keys_of(us):
        out = []
        for u in us:
            k = resource_key(u)
            if k and k not in out:
                out.append(k)
        return out

    # "Primary" resources decide duplicates: the link itself, extra links you typed, and links in
    # a short social post. A long article linking 20 repos shouldn't swallow every later save
    # that mentions one of them, so its links only count when there are just one or two.
    primary = keys_of(([source] if source else []) + urls[1:])
    page_keys = [k for k in keys_of(from_post) if k not in primary]
    if post.get("social") or len(page_keys) <= 2:
        keys, mentions = primary + page_keys, []
    else:
        keys, mentions = primary, page_keys[:20]

    repos = {}
    for k in keys:
        if k.startswith("github:"):
            info = fetch.github_repo_info(k.split(":", 1)[1])
            if info:
                repos[k] = info

    item = {
        "issue": issue["number"],
        "added": issue["created_at"][:10],
        "status": "open",
        "source": canonical_url(source) if source else None,
        "platform": platform_of(source) if source else "note",
        "sources": [canonical_url(source)] if source else [],
        "resources": [{"key": k, "url": resource_url(k), **({"github": repos[k]} if k in repos else {})}
                      for k in keys],
        "mentions": mentions,
        "seen_count": 1,
        "note": note,
        "post_text": (post.get("text") or "")[:1500],
        "author": post.get("author", ""),
    }

    context = "\n".join(filter(None, [
        f"Issue title (often the page title): {issue['title']}",
        f"Source URL: {source}" if source else "No URL - this is a free-form idea/note.",
        f"Author: {item['author']}" if item["author"] else "",
        f"Post/page text: {item['post_text']}" if item["post_text"] else "",
        f"User's note: {note}" if note else "",
        *[f"Linked repo {r['name']}: {r['description']} ({r['stars']} stars, {r['language']})"
          for r in repos.values()],
        *[f"Linked resource: {r['url']}" for r in item["resources"] if "github" not in r],
    ]))
    return item, context


def first_line_title(issue, item):
    t = issue["title"].strip()
    if not t or t.lower().startswith(("http://", "https://", "saved link")):
        if item["resources"] and "github" in item["resources"][0]:
            return item["resources"][0]["github"]["name"]
        return item["post_text"][:80] or item["source"] or "Untitled"
    return t[:120]


def process_issue(gh: GitHub, db: dict, issue: dict):
    n = issue["number"]
    item, context = build_item(issue)

    # --- duplicate check: same source post, or any shared resource (repo/paper/model) ---
    keys = {r["key"] for r in item["resources"]}
    for existing in db["items"]:
        ex_keys = {r["key"] for r in existing["resources"]}
        same_source = item["source"] and item["source"] in existing["sources"]
        shared = keys & ex_keys
        if same_source or shared:
            if item["source"] and item["source"] not in existing["sources"]:
                existing["sources"].append(item["source"])
            existing["seen_count"] += 1
            existing.setdefault("duplicates", []).append(n)
            what = ", ".join(sorted(shared)) if shared else "this exact post"
            gh.comment(n, f"🔁 Already in your inbox as #{existing['issue']} ({what}). "
                          f"Seen **{existing['seen_count']}×** now. Closing this one.")
            gh.comment(existing["issue"], f"🔁 Saved again via #{n} "
                                          f"({item['source'] or 'note'}). Seen {existing['seen_count']}×.")
            gh.add_labels(n, ["duplicate"])
            gh.update(n, state="closed", state_reason="not_planned")
            db["processed_issues"].append(n)
            print(f"#{n}: duplicate of #{existing['issue']}")
            return

    tags = sorted({t for i in db["items"] for t in i.get("tags", [])})
    ai = llm.tag_item(context, tags)
    if ai:
        item.update(title=ai["title"], summary=ai["summary"], category=ai["category"],
                    kind=ai["kind"], tags=ai["tags"], next_step=ai["next_step"], effort=ai["effort"])
    else:
        item.update(title=first_line_title(issue, item), summary="", category=guess_category(context),
                    kind="repo" if any(k.startswith("github:") for k in keys) else "other",
                    tags=[], next_step="", effort="")

    db["items"].append(item)
    db["processed_issues"].append(n)

    lines = [f"**{item['title']}**", "", item["summary"]] if item["summary"] else [f"**{item['title']}**"]
    for r in item["resources"]:
        g = r.get("github")
        lines.append(f"- {r['url']}" + (f" ⭐ {g['stars']:,} · {g['language']} · last push {g['pushed_at']}"
                                         if g else ""))
    if item["next_step"]:
        lines += ["", f"**Next step** ({item['effort']}): {item['next_step']}"]
    lines += ["", "_Close this issue when you're done with it._"]
    gh.comment(n, "\n".join(lines))
    gh.add_labels(n, [item["category"], *item["tags"]])
    if item["title"] != issue["title"]:
        gh.update(n, title=item["title"])
    print(f"#{n}: saved [{item['category']}] {item['title']}")


def main():
    if "--render" in sys.argv:
        save_db(load_db())
        return
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    owner = os.environ["GITHUB_REPOSITORY_OWNER"].lower()
    db = load_db()
    processed = set(db["processed_issues"])
    by_issue = {i["issue"]: i for i in db["items"]}

    for issue in gh.issues():
        n = issue["number"]
        if issue["user"]["login"].lower() != owner:
            continue  # only the repo owner can add items (stops strangers on a public repo)
        if any(l["name"] == "skip-inbox" for l in issue.get("labels", [])):
            continue
        if n not in processed:
            try:
                process_issue(gh, db, issue)
            except Exception as e:  # keep going; the next run will retry this issue
                print(f"::error::#{n} failed: {e!r}")
            save_db(db)  # save after each item so a later failure doesn't lose work
            continue
        if n in by_issue:
            if issue["state"] == "open":
                status = "open"
            else:
                status = "dropped" if issue.get("state_reason") == "not_planned" else "done"
            by_issue[n]["status"] = status
            by_issue[n]["closed"] = (issue.get("closed_at") or "")[:10] or None

    save_db(db)


if __name__ == "__main__":
    main()
