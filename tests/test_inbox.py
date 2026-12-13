from inbox import process
from inbox.extract import canonical_url, find_urls, guess_category, resource_key


def test_resource_keys_match_across_link_variants():
    same = ["https://github.com/Karakeep-App/karakeep",
            "https://www.github.com/karakeep-app/karakeep/",
            "https://github.com/karakeep-app/karakeep/tree/main/docs?utm_source=x",
            "https://github.com/karakeep-app/karakeep.git",
            "https://github.com/karakeep-app/karakeep#readme"]
    assert {resource_key(u) for u in same} == {"github:karakeep-app/karakeep"}
    assert resource_key("https://github.com/topics/llm") is None
    assert resource_key("https://github.com/karpathy") is None
    assert resource_key("https://arxiv.org/pdf/2401.12345v3") == resource_key("https://arxiv.org/abs/2401.12345")
    assert resource_key("https://huggingface.co/Qwen/Qwen3-8B") == "hf:qwen/qwen3-8b"
    assert resource_key("https://huggingface.co/datasets/org/ds") == "hf:datasets/org/ds"
    assert resource_key("https://huggingface.co/docs/transformers") is None
    assert resource_key("https://simonw.github.io/llm/") == "github:simonw/llm"


def test_canonical_url_strips_tracking():
    assert canonical_url("https://twitter.com/a/status/1?s=20&t=abc") == "https://x.com/a/status/1"
    assert canonical_url("https://mobile.x.com/a/status/1/") == "https://x.com/a/status/1"
    assert canonical_url("https://www.threads.com/@a/post/XYZ?xmt=1") == "https://threads.net/@a/post/XYZ"
    assert canonical_url("https://example.com/p?id=3&utm_medium=social&fbclid=zz") == "https://example.com/p?id=3"
    assert (canonical_url("https://www.facebook.com/permalink.php?story_fbid=9&id=2&mibextid=q")
            == "https://facebook.com/permalink.php?id=2&story_fbid=9")


def test_find_urls_and_category():
    assert find_urls("see (https://a.com/x). and https://b.com/y, ok") == ["https://a.com/x", "https://b.com/y"]
    assert guess_category("new open-source LLM agent framework") == "ai"
    assert guess_category("my dividend ETF portfolio") == "finance"


class FakeGitHub:
    def __init__(self):
        self.calls = []

    def comment(self, n, body): self.calls.append(("comment", n, body))
    def add_labels(self, n, labels): self.calls.append(("labels", n, labels))
    def update(self, n, **f): self.calls.append(("update", n, f))


def _issue(n, title, body):
    return {"number": n, "title": title, "body": body, "created_at": "2026-12-13T00:00:00Z",
            "user": {"login": "me"}, "labels": [], "state": "open"}


def test_two_posts_about_same_repo_are_merged(monkeypatch):
    # No network: pretend both posts are pages whose only interesting link is the same repo.
    monkeypatch.setattr(process.fetch, "resolve", lambda u: u)
    monkeypatch.setattr(process.fetch, "github_repo_info",
                        lambda name: {"name": "Owner/Cool", "description": "d", "stars": 1200,
                                      "language": "Python", "pushed_at": "2026-12-01", "archived": False})
    monkeypatch.setattr(process.fetch, "fetch_post", lambda url: {
        "title": "", "text": "wow check this LLM repo", "author": "",
        "links": ["https://github.com/owner/cool?utm_source=x"]})
    monkeypatch.setattr(process.llm, "tag_item", lambda ctx, tags: None)
    monkeypatch.setattr(process.llm, "enabled", lambda: False)

    gh, db = FakeGitHub(), {"items": [], "processed_issues": []}
    process.process_issue(gh, db, _issue(1, "Saved link", "https://x.com/a/status/1"))
    process.process_issue(gh, db, _issue(2, "Saved link", "https://facebook.com/somepost/2\n\nfrom a repost"))
    process.process_issue(gh, db, _issue(3, "Saved link", "https://twitter.com/a/status/1?s=20"))

    assert len(db["items"]) == 1
    item = db["items"][0]
    assert item["seen_count"] == 3 and item["duplicates"] == [2, 3]
    assert item["title"] == "Owner/Cool" and item["category"] == "ai"
    assert ("update", 2, {"state": "closed", "state_reason": "not_planned"}) in gh.calls
    assert db["processed_issues"] == [1, 2, 3]


def test_note_without_url_is_an_idea(monkeypatch):
    monkeypatch.setattr(process.llm, "tag_item", lambda ctx, tags: None)
    gh, db = FakeGitHub(), {"items": [], "processed_issues": []}
    process.process_issue(gh, db, _issue(5, "Build a budget tracker from my bank CSVs", ""))
    assert db["items"][0]["platform"] == "note" and db["items"][0]["category"] == "finance"


def test_llm_tagging_parses_structured_output(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("INBOX_PROVIDER", raising=False)
    monkeypatch.delenv("INBOX_MODEL", raising=False)
    import json
    import types

    import anthropic
    from inbox import llm

    sent = {}
    payload = {"title": "Cool repo", "summary": "s", "category": "ai", "kind": "repo",
               "tags": ["Local LLM", "rag"], "next_step": "run it", "effort": "hours"}

    class FakeMessages:
        def create(self, **kw):
            sent.update(kw)
            return types.SimpleNamespace(stop_reason="end_turn", content=[
                types.SimpleNamespace(type="thinking", thinking=""),
                types.SimpleNamespace(type="text", text=json.dumps(payload))])

    class FakeClient:
        beta = types.SimpleNamespace(messages=FakeMessages())

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(anthropic, "Anthropic", lambda: FakeClient())
    out = llm.tag_item("some post", ["rag"])
    assert out["tags"] == ["local-llm", "rag"] and out["category"] == "ai"
    assert sent["model"] == "claude-opus-5-5" and sent["output_config"]["format"]["type"] == "json_schema"


def test_gemini_tagging_parses_json(monkeypatch):
    from inbox import llm as _llm
    monkeypatch.setitem(_llm._state, "quota_exhausted", False)
    monkeypatch.setattr(_llm, "MIN_SECONDS_BETWEEN_CALLS", 0)
    import json
    import types as pytypes

    from google import genai
    from inbox import llm

    sent = {}
    payload = {"title": "ETF setup", "summary": "s", "category": "finance", "kind": "setup",
               "tags": ["ETF", "Portfolio"], "next_step": "paper trade it", "effort": "days"}

    class FakeModels:
        def generate_content(self, **kw):
            sent.update(kw)
            return pytypes.SimpleNamespace(text=json.dumps(payload))

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("INBOX_PROVIDER", raising=False)
    monkeypatch.delenv("INBOX_MODEL", raising=False)
    monkeypatch.setattr(genai, "Client", lambda **kw: pytypes.SimpleNamespace(models=FakeModels()))
    out = llm.tag_item("some post", [])
    assert out["category"] == "finance" and out["tags"] == ["etf", "portfolio"]
    assert sent["model"] == "gemini-flash-latest"
    assert sent["config"].response_json_schema["required"][0] == "title"


def test_gemini_bad_model_falls_back_and_lists_models(monkeypatch, capsys):
    from inbox import llm as _llm
    monkeypatch.setitem(_llm._state, "quota_exhausted", False)
    monkeypatch.setattr(_llm, "MIN_SECONDS_BETWEEN_CALLS", 0)
    import json
    import types as pytypes

    from google import genai
    from google.genai import errors
    from inbox import llm

    tried = []
    payload = {"title": "t", "summary": "s", "category": "ai", "kind": "repo",
               "tags": [], "next_step": "n", "effort": "hours"}

    class FakeModels:
        def generate_content(self, model, **kw):
            tried.append(model)
            if model != "gemini-flash-latest":
                raise errors.ClientError(404, {"error": {"code": 404, "message": "not found"}})
            return pytypes.SimpleNamespace(text=json.dumps(payload))

        def list(self):
            return [pytypes.SimpleNamespace(name="models/gemini-2.5-pro", supported_actions=["generateContent"]),
                    pytypes.SimpleNamespace(name="models/embedding-001", supported_actions=["embedContent"])]

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("INBOX_MODEL", "gemini-pro-latest")
    monkeypatch.delenv("INBOX_PROVIDER", raising=False)
    monkeypatch.setattr(genai, "Client", lambda **kw: pytypes.SimpleNamespace(models=FakeModels()))
    out = llm.tag_item("some post", [])
    assert tried == ["gemini-pro-latest", "gemini-flash-latest"] and out["title"] == "t"
    warning = capsys.readouterr().out
    assert "gemini-2.5-pro" in warning and "embedding-001" not in warning


# ---------- end-to-end: login walls, replies, quota errors ----------

class FakeRepo:
    """In-memory GitHub: issues, comments, labels."""
    def __init__(self):
        self.issues_, self.comments_, self.cid = {}, {}, 100

    def open(self, n, body, title="Saved link", user="me"):
        self.issues_[n] = {"number": n, "title": title, "body": body, "state": "open",
                           "created_at": "2026-12-13T00:00:00Z", "user": {"login": user}, "labels": []}
        self.comments_[n] = []

    def reply(self, n, body, user="me"):
        self.cid += 1
        self.comments_[n].append({"id": self.cid, "body": body, "user": {"login": user}})

    # GitHub API surface used by process.py
    def issues(self): return [dict(i) for i in self.issues_.values()]
    def comments(self, n): return list(self.comments_[n])
    def comment(self, n, body): self.reply(n, body, user="github-actions[bot]")
    def add_labels(self, n, labels): self.issues_[n]["labels"] += [{"name": l} for l in labels]
    def update(self, n, **f): self.issues_[n].update(f)


def _setup(monkeypatch, tmp_path, pages, ai):
    """pages: url -> fetch_post result. ai: callable(context) -> dict|None."""
    repo = FakeRepo()
    monkeypatch.setattr(process, "DB", tmp_path / "items.json")
    monkeypatch.setattr(process, "ROOT", tmp_path)
    monkeypatch.setattr(process, "GitHub", lambda *a: repo)
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/inbox")
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "me")
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    monkeypatch.setattr(process.fetch, "resolve", lambda u: u)
    monkeypatch.setattr(process.fetch, "fetch_post", lambda u: pages.get(canonical_url(u), {}))
    monkeypatch.setattr(process.fetch, "github_repo_info",
                        lambda name: {"name": name, "description": "d", "stars": 5, "language": "Py",
                                      "pushed_at": "2026-12-01", "archived": False})
    monkeypatch.setattr(process.llm, "enabled", lambda: True)
    monkeypatch.setattr(process.llm, "quota_exhausted", lambda: False)
    monkeypatch.setattr(process.llm, "tag_item", lambda ctx, tags: ai(ctx))
    return repo


def _tags(title):
    return {"title": title, "summary": "s", "category": "ai", "kind": "repo", "tags": ["x"],
            "next_step": "n", "effort": "hours"}


def test_login_wall_asks_for_reply_then_merges_into_existing_repo(monkeypatch, tmp_path):
    fb = "https://facebook.com/photo?fbid=9"
    pages = {fb: {"login_wall": True, "social": True}}
    repo = _setup(monkeypatch, tmp_path, pages, lambda ctx: _tags("T"))
    repo.open(1, "https://github.com/owner/cool")
    repo.open(2, fb)
    process.main()

    db = process.load_db()
    fb_item = next(i for i in db["items"] if i["issue"] == 2)
    assert fb_item["needs_context"] is True
    assert "Reply to this issue" in repo.comments_[2][-1]["body"]
    assert "Log into Facebook" not in fb_item["post_text"]

    # You reply with the repo the post was about -> it's a duplicate of #1.
    repo.reply(2, "It's this repo: https://github.com/Owner/Cool")
    process.main()
    db = process.load_db()
    assert [i["issue"] for i in db["items"]] == [1]
    assert db["items"][0]["seen_count"] == 2
    assert repo.issues_[2]["state"] == "closed"


def test_reply_with_text_updates_item(monkeypatch, tmp_path):
    fb = "https://facebook.com/photo?fbid=9"
    seen = []
    repo = _setup(monkeypatch, tmp_path, {fb: {"login_wall": True, "social": True}},
                  lambda ctx: seen.append(ctx) or _tags("Swing trading setup"))
    repo.open(2, fb)
    process.main()
    repo.reply(2, "A swing trading setup using 20/50 EMA crossovers")
    process.main()
    item = process.load_db()["items"][0]
    assert item["needs_context"] is False and "EMA" in item["note"]
    assert "EMA" in seen[-1]
    assert repo.comments_[2][-1]["body"].startswith("✏️ Updated")
    process.main()  # no new replies -> nothing more happens
    assert len(seen) == 2


def test_failed_tagging_is_retried_on_next_run(monkeypatch, tmp_path):
    answers = [None, _tags("Tagged later")]
    repo = _setup(monkeypatch, tmp_path, {}, lambda ctx: answers.pop(0))
    repo.open(4, "https://github.com/microsoft/freehand")
    process.main()
    item = process.load_db()["items"][0]
    assert item["ai_pending"] is True and "retry" in repo.comments_[4][-1]["body"]
    process.main()
    item = process.load_db()["items"][0]
    assert item["ai_pending"] is False and item["title"] == "Tagged later"
    assert repo.issues_[4]["title"] == "Tagged later"


def test_image_only_x_post_asks_for_context(monkeypatch, tmp_path):
    x = "https://x.com/someone/status/1"
    repo = _setup(monkeypatch, tmp_path,
                  {x: {"text": "Swing traders on 𝕏 pic.twitter.com/abc", "social": True, "links": []}},
                  lambda ctx: _tags("T"))
    repo.open(1, x)
    process.main()
    assert process.load_db()["items"][0]["needs_context"] is True
    assert "image or video" in repo.comments_[1][-1]["body"]


def test_gemini_quota_stops_calls_for_rest_of_run(monkeypatch, capsys):
    from inbox import llm as _llm
    monkeypatch.setattr(_llm, "MIN_SECONDS_BETWEEN_CALLS", 0)
    import types as pytypes

    from google import genai
    from google.genai import errors
    from inbox import llm

    calls = []

    class FakeModels:
        def generate_content(self, model, **kw):
            calls.append(model)
            raise errors.ClientError(429, {"error": {"code": 429, "message": "quota"}})

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("INBOX_MODEL", raising=False)
    monkeypatch.delenv("INBOX_PROVIDER", raising=False)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setitem(llm._state, "quota_exhausted", False)
    monkeypatch.setattr(genai, "Client", lambda **kw: pytypes.SimpleNamespace(models=FakeModels()))
    assert llm.tag_item("a", []) is None
    assert calls == ["gemini-flash-latest", "gemini-flash-latest"]  # one retry after waiting
    assert llm.quota_exhausted()
    assert llm.tag_item("b", []) is None and len(calls) == 2  # no more calls this run
    assert "quota used up" in capsys.readouterr().out
