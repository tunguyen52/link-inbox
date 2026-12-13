"""Turn GitHub issues into inbox items.

Each run sweeps *all* issues, so it doesn't matter which event triggered it or whether
runs were skipped:
  - any issue not yet processed gets processed,
  - items whose post was behind a login pick up your replies (comments) as extra context,
  - items that missed AI tagging (e.g. quota errors) are retried,
  - every item's open/done status is synced from its issue.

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
MAX_RETAGS_PER_RUN = 15  # keep retries within free-tier quotas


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

    def comments(self, n):
        return self._req("GET", f"/issues/{n}/comments", params={"per_page": 100})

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


def build_item(issue: dict, extra: str = "") -> tuple[dict, str]:
    """Gather everything we can about one saved link (no side effects on GitHub).

    `extra` is text from your replies on the issue (e.g. the post text, or the repo link
    a Facebook post pointed to). Links in it count like links in the issue body.
    """
    body = issue.get("body") or ""
    urls = [fetch.resolve(u) for u in find_urls(f"{issue['title']}\n{body}")]
    source = urls[0] if urls else None
    extra_urls = [fetch.resolve(u) for u in find_urls(extra)]
    urls += [u for u in extra_urls if u not in urls]
    note = body
    for u in find_urls(note):
        note = note.replace(u, "")
    note = note.strip()
    extra_text = extra
    for u in find_urls(extra_text):
        extra_text = extra_text.replace(u, "")
    extra_text = extra_text.strip()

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

    full_note = "\n\n".join(filter(None, [note, extra_text]))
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
        "note": full_note,
        "post_text": (post.get("text") or "")[:1500],
        "author": post.get("author", ""),
        # The site hid the post behind a login and you haven't told us what it says yet.
        # ...or it's a social post with almost no text (content is in an image/video).
        "needs_context": (bool(post.get("login_wall")) or _too_little_text(post, keys)) \
            and not (full_note or extra_urls),
        "context_reason": "login" if post.get("login_wall") else "",
    }

    context = "\n".join(filter(None, [
        f"Issue title (often the page title): {issue['title']}",
        f"Source URL: {source}" if source else "No URL - this is a free-form idea/note.",
        "The source page required a login, so its content could not be read." if post.get("login_wall") else "",
        f"Author: {item['author']}" if item["author"] else "",
        f"Post/page text: {item['post_text']}" if item["post_text"] else "",
        f"User's note: {full_note}" if full_note else "",
        *[f"Linked repo {r['name']}: {r['description']} ({r['stars']} stars, {r['language']})"
          for r in repos.values()],
        *[f"Linked resource: {r['url']}" for r in item["resources"] if "github" not in r],
    ]))
    return item, context


def _too_little_text(post: dict, keys: list) -> bool:
    if not post.get("social") or post.get("login_wall") or keys:
        return False
    text = post.get("text", "")
    for u in find_urls(text):
        text = text.replace(u, "")
    text = text.replace("pic.twitter.com/", "").strip()
    return len(text) < 40


def fallback_title(issue, item):
    t = issue["title"].strip()
    if not t or t.lower().startswith(("http://", "https://", "saved link")) or item.get("needs_context"):
        if item["resources"] and "github" in item["resources"][0]:
            return item["resources"][0]["github"]["name"]
        if item["note"]:
            return item["note"].splitlines()[0][:80]
        if item.get("needs_context"):
            return f"{item['platform']} post (needs your note)"
        return item["post_text"][:80] or item["source"] or "Untitled"
    return t[:120]


def find_duplicate(db, item, exclude=None):
    """Return (existing_item, reason) if `item` matches something already in the inbox."""
    keys = {r["key"] for r in item["resources"]}
    for existing in db["items"]:
        if existing is exclude:
            continue
        shared = keys & {r["key"] for r in existing["resources"]}
        if shared or (item["source"] and item["source"] in existing["sources"]):
            return existing, ", ".join(sorted(shared)) if shared else "this exact post"
    return None, None


def merge_duplicate(gh, existing, item, what):
    n = item["issue"]
    for s in item["sources"]:
        if s not in existing["sources"]:
            existing["sources"].append(s)
    existing["seen_count"] += 1
    existing.setdefault("duplicates", []).append(n)
    gh.comment(n, f"🔁 Already in your inbox as #{existing['issue']} ({what}). "
                  f"Seen **{existing['seen_count']}×** now. Closing this one.")
    gh.comment(existing["issue"], f"🔁 Saved again via #{n} "
                                  f"({item['source'] or 'note'}). Seen {existing['seen_count']}×.")
    gh.add_labels(n, ["duplicate"])
    gh.update(n, state="closed", state_reason="not_planned")
    print(f"#{n}: duplicate of #{existing['issue']}")


def apply_tags(db, item, context, issue):
    tags = sorted({t for i in db["items"] if i is not item for t in i.get("tags", [])})
    ai = llm.tag_item(context, tags)
    keys = [r["key"] for r in item["resources"]]
    if ai:
        item.update(title=ai["title"], summary=ai["summary"], category=ai["category"],
                    kind=ai["kind"], tags=ai["tags"], next_step=ai["next_step"], effort=ai["effort"],
                    ai_pending=False)
    else:
        item.update(title=fallback_title(issue, item), summary="", category=guess_category(context),
                    kind="repo" if any(k.startswith("github:") for k in keys) else "other",
                    tags=[], next_step="", effort="", ai_pending=llm.enabled())


def summary_comment(item, updated=False):
    lines = [("✏️ Updated: " if updated else "") + f"**{item['title']}**"]
    if item["summary"]:
        lines += ["", item["summary"]]
    for r in item["resources"]:
        g = r.get("github")
        lines.append(f"- {r['url']}" + (f" ⭐ {g['stars']:,} · {g['language']} · last push {g['pushed_at']}"
                                         if g else ""))
    if item["next_step"]:
        lines += ["", f"**Next step** ({item['effort']}): {item['next_step']}"]
    if item.get("needs_context"):
        why = ("only shows this post after logging in, so I couldn't read it"
               if "login" in item.get("context_reason", "") else
               "post has almost no text (the content is probably in an image or video)")
        lines += ["", f"🔒 This {item['platform']} {why}. **Reply to this issue** with what the post "
                      "says, or the link it points to (e.g. a GitHub repo), and I'll update this item "
                      "and check it for duplicates."]
    elif item.get("ai_pending"):
        lines += ["", "_AI tagging failed (probably a quota limit). I'll retry on a later run._"]
    if not updated:
        lines += ["", "_Close this issue when you're done with it._"]
    return "\n".join(lines)


def process_issue(gh: GitHub, db: dict, issue: dict):
    n = issue["number"]
    item, context = build_item(issue)
    existing, what = find_duplicate(db, item)
    if existing:
        merge_duplicate(gh, existing, item, what)
        db["processed_issues"].append(n)
        return
    apply_tags(db, item, context, issue)
    db["items"].append(item)
    gh.comment(n, summary_comment(item))
    gh.add_labels(n, [item["category"], *item["tags"]])
    if item["title"] != issue["title"]:
        gh.update(n, title=item["title"])
    db["processed_issues"].append(n)  # last, so a failure above means the next run retries
    print(f"#{n}: saved [{item['category']}] {item['title']}")


def refresh_item(gh: GitHub, db: dict, issue: dict, old: dict, announce: bool):
    """Rebuild an existing item, e.g. after you replied with context or tagging failed before."""
    n = issue["number"]
    new, context = build_item(issue, old.get("extra", ""))
    # Keep the history that belongs to the issue, not to the fetched content.
    for k in ("added", "status", "closed", "seen_count", "duplicates", "extra", "last_comment_id"):
        if k in old:
            new[k] = old[k]
    new["sources"] = old["sources"] or new["sources"]

    existing, what = find_duplicate(db, new, exclude=old)
    if existing:  # e.g. your reply revealed it's a repo that's already in the inbox
        db["items"].remove(old)
        merge_duplicate(gh, existing, new, what)
        return
    apply_tags(db, new, context, issue)
    newly_blocked = new["needs_context"] and not old.get("needs_context")
    old.clear()
    old.update(new)
    if announce or newly_blocked or not old["ai_pending"]:
        gh.comment(n, summary_comment(old, updated=True))
    gh.add_labels(n, [old["category"], *old["tags"]])
    if old["title"] != issue["title"]:
        gh.update(n, title=old["title"])
    print(f"#{n}: refreshed [{old['category']}] {old['title']}")


def new_owner_comments(gh, n, owner, after_id):
    return [c for c in gh.comments(n)
            if c["user"]["login"].lower() == owner and c["id"] > after_id and (c.get("body") or "").strip()]


def main():
    if "--render" in sys.argv:
        save_db(load_db())
        return
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    owner = os.environ["GITHUB_REPOSITORY_OWNER"].lower()
    db = load_db()
    processed = set(db["processed_issues"])
    by_issue = {i["issue"]: i for i in db["items"]}

    # The issue you just commented on (if this run was triggered by a comment).
    commented = None
    if os.environ.get("GITHUB_EVENT_NAME") == "issue_comment" and os.environ.get("GITHUB_EVENT_PATH"):
        commented = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["issue"]["number"]

    retags = 0
    for issue in gh.issues():
        n = issue["number"]
        if issue["user"]["login"].lower() != owner:
            continue  # only the repo owner can add items (stops strangers on a public repo)
        if any(l["name"] == "skip-inbox" for l in issue.get("labels", [])):
            continue
        try:
            if n not in processed:
                process_issue(gh, db, issue)
                save_db(db)  # save after each item so a later failure doesn't lose work
                continue
            item = by_issue.get(n)
            if not item:
                continue  # a merged duplicate
            if issue["state"] == "open":
                item["status"] = "open"
            else:
                item["status"] = "dropped" if issue.get("state_reason") == "not_planned" else "done"
            item["closed"] = (issue.get("closed_at") or "")[:10] or None

            if item.get("needs_context") or n == commented:
                replies = new_owner_comments(gh, n, owner, item.get("last_comment_id", 0))
                if replies:
                    item["extra"] = "\n\n".join(filter(None, [item.get("extra", "")] +
                                                       [c["body"].strip() for c in replies]))
                    item["last_comment_id"] = max(c["id"] for c in replies)
                    refresh_item(gh, db, issue, item, announce=True)
                    save_db(db)
                    continue
            # Retry AI tagging that failed before (also covers items saved before a key was added).
            if (item.get("ai_pending") or (not item.get("summary") and "ai_pending" not in item)) \
                    and llm.enabled() and not llm.quota_exhausted() and retags < MAX_RETAGS_PER_RUN \
                    and item["status"] == "open":
                retags += 1
                refresh_item(gh, db, issue, item, announce=False)
                save_db(db)
        except Exception as e:  # keep going; the next run will retry this issue
            print(f"::error::#{n} failed: {e!r}")

    save_db(db)


if __name__ == "__main__":
    main()
