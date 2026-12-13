# 📥 Link inbox

One place for interesting posts from X, Facebook, Threads, GitHub, or anywhere else.

Every saved link becomes a **GitHub issue**. A GitHub Action then:

1. Fetches the post (X post text, page title and description, linked repos and papers).
2. **Merges duplicates.** Two different posts about the same GitHub repo (or arXiv paper or
   Hugging Face model) become one item, counted as "seen 2×".
3. Tags it with Gemini or Claude, if you add an API key: AI / finance / other, a short summary, tags,
   a suggested next step, and an effort estimate.
4. Updates [`INDEX.md`](INDEX.md) and a searchable web page (`docs/`).

**Close an issue when you're done with it.** Close it as "not planned" to drop it.
A text-only issue with no link is fine too: it becomes an idea in the inbox.

```
iPhone share sheet ─┐
Desktop bookmarklet ─┼─► GitHub issue ─► Action: fetch · dedupe · tag ─► INDEX.md + web page
Bulk import script ──┘
```

---

## Setup (about 15 minutes)

### 1. Create the repo and push this code

Create an empty repo on GitHub, e.g. `link-inbox`, with no README. Then run:

```bash
cd ~/link-inbox
git remote add origin https://github.com/<you>/link-inbox.git
git push -u origin main
```

**Public or private?** A private repo keeps your saves private, and `INDEX.md` plus the
GitHub iOS app work fine with it. The web page (GitHub Pages) needs a **public** repo on a
free GitHub plan. If you make the repo public, only *you* can add items: the workflow
ignores issues opened by anyone else.

### 2. (Optional) Turn on AI tagging: Gemini or Claude

Repo → **Settings → Secrets and variables → Actions → Secrets tab → New repository secret**.
Add **one** of these:

| Name | Value | Default model |
|---|---|---|
| `GEMINI_API_KEY` | key from https://aistudio.google.com/apikey | `gemini-flash-latest` |
| `ANTHROPIC_API_KEY` | key from https://console.anthropic.com | `claude-opus-5-5` |

Without a key, everything still works, but titles come from the page and the category
comes from a keyword guess.

Optional **variables** (same page, **Variables** tab, not Secrets):
- `INBOX_MODEL`: pick a specific model, e.g. `gemini-pro-latest` or `claude-haiku-5-5`.
- `INBOX_PROVIDER`: `gemini` or `claude`, only needed if you add both keys. Gemini wins otherwise.

### 3. (Optional) Turn on the web page

Repo → **Settings → Pages → Deploy from a branch → `main` / `/docs`**.
It will be at `https://<you>.github.io/link-inbox/`.

### 4. Create a token for the iPhone Shortcut and the bulk import

GitHub → **Settings → Developer settings → Fine-grained tokens → Generate new token**:
- Repository access: **Only select repositories → link-inbox**
- Permissions: **Issues → Read and write** (nothing else)

This token can only create issues in this one repo. Keep it out of the code.

### 5. iPhone: "Save to Inbox" in the share sheet

Shortcuts app → **+** → name it **Save to Inbox**, then add these actions in order:

1. **Receive** *URLs, Text, Safari web pages* **from Share Sheet**.
   If there's no input: **Get Clipboard**.
2. **Ask for Input**: Text, prompt `Note (optional)`.
3. **Text**: `Shortcut Input` *(newline, newline)* `Provided Input`.
4. **Get Contents of URL**:
   - URL: `https://api.github.com/repos/<you>/link-inbox/issues`
   - Method: **POST**
   - Headers: `Authorization` = `Bearer <your token>`, `Accept` = `application/vnd.github+json`
   - Request Body: **JSON**, `title` (Text) = `Saved link`, `body` (Text) = the **Text** from step 3
5. **Show Notification**: `Saved to inbox ✅`

In the shortcut's settings (ⓘ), turn on **Show in Share Sheet**. Now in X, Threads,
Facebook, or Safari: **Share → Save to Inbox**.

### 6. Desktop: bookmarklet

```bash
python3 tools/make_bookmarklet.py <you>/link-inbox
```

Create a bookmark and paste the printed line as its URL. On any page, click it. It opens a
pre-filled GitHub "New issue" page, so no token is needed. Then click **Create**.
Tip: select the post text first and it's included as the note. This helps with Facebook
posts, which GitHub can't read without a login.

### 7. Import your existing saves

Copy your saved links into `saves.txt`, one per line. Anything after the URL becomes a note.
Then run:

```bash
export GITHUB_TOKEN=github_pat_...   # token from step 4
python3 tools/bulk_add.py <you>/link-inbox saves.txt
```

Duplicates among them are merged automatically.

---

## How duplicates are detected

Links are normalized: `twitter.com` → `x.com`, `www.` / `m.` removed, tracking parameters such
as `utm_*`, `fbclid`, `?s=20` removed. Each item is also reduced to the **resources** it points to:

| Link | Resource key |
|---|---|
| `github.com/Owner/Repo/tree/main/...`, `owner.github.io/repo` | `github:owner/repo` |
| `arxiv.org/pdf/2401.12345v2` | `arxiv:2401.12345` |
| `huggingface.co/org/model` | `hf:org/model` |

A new save is a duplicate if it's the same post, or shares a resource with an existing item.
Resources come from the link itself, extra links you typed, or links inside a social post.
Long articles that link many repos count only as *mentions*, so they don't swallow later saves.

## Limitations

- **Some posts can't be read automatically.** Facebook often shows a login page instead of the
  post, and some posts are just an image or video. The bot then comments asking you to
  **reply on the issue** with what the post says, or the link it points to. Your reply updates
  the item, re-tags it, and checks it for duplicates again. X posts usually work through X's
  public embed endpoint.
- **Free AI quotas are small.** Calls are spaced about 7 seconds apart (`INBOX_MIN_INTERVAL`
  variable). On a quota error (429), the bot waits a minute, retries once, then skips AI for the
  rest of the run. Untagged items are retried on later runs, up to 15 per run, including the
  daily run.
- Links inside images or videos can't be seen. If a post only *names* a repo, paste the repo link
  as the note.
- The action runs on each new or closed issue and once a day. If a run fails, the next run retries.
  You can also start one manually: **Actions → inbox → Run workflow**.

## Development

```bash
pip install -r requirements.txt pytest
python -m pytest -q tests
python -m inbox.process --render   # rebuild INDEX.md from docs/items.json
```
