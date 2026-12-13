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
