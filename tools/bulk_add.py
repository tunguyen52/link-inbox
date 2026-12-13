"""Import your existing saves in one go.

Put one link per line in a text file. Anything after the URL on the same line becomes a note:

    https://x.com/someone/status/123   try this on my notes folder
    https://github.com/owner/repo
    # lines starting with # are ignored

Then run:
    export GITHUB_TOKEN=github_pat_...      # the same fine-grained token as the iOS Shortcut
    python tools/bulk_add.py OWNER/REPO saves.txt

It creates one issue per line. The workflow then processes them all in a single sweep.
"""
import sys
import time

import os
import requests


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    repo, path = sys.argv[1], sys.argv[2]
    token = os.environ.get("GITHUB_TOKEN") or sys.exit("Set GITHUB_TOKEN first (see docstring).")
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    lines = [l.strip() for l in open(path, encoding="utf-8") if l.strip() and not l.startswith("#")]
    for n, line in enumerate(lines, 1):
        url, _, note = line.partition(" ")
        body = f"{url}\n\n{note.strip()}" if note.strip() else url
        r = s.post(f"https://api.github.com/repos/{repo}/issues",
                   json={"title": "Saved link", "body": body}, timeout=30)
        if r.status_code == 403 and "rate limit" in r.text.lower():
            print("Rate limited; waiting 60s")
            time.sleep(60)
            r = s.post(f"https://api.github.com/repos/{repo}/issues",
                       json={"title": "Saved link", "body": body}, timeout=30)
        r.raise_for_status()
        print(f"[{n}/{len(lines)}] #{r.json()['number']} {url}")
        time.sleep(2)  # GitHub limits how fast content can be created


if __name__ == "__main__":
    main()
