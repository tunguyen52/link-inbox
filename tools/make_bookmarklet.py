"""Print the bookmarklet as a single line, ready to paste into a bookmark's URL field.

    python3 tools/make_bookmarklet.py OWNER/REPO
"""
import re
import sys
from pathlib import Path

if len(sys.argv) != 2 or "/" not in sys.argv[1]:
    sys.exit(__doc__)
src = (Path(__file__).parent / "bookmarklet.js").read_text()
code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("//"))
code = re.sub(r"\s*\n\s*", " ", code).strip().replace("OWNER/REPO", sys.argv[1])
print(code)
