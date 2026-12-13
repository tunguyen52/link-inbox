// Desktop "Save to inbox" bookmarklet. No token needed: it opens a pre-filled
// "New issue" page on GitHub (you must be logged in), you add an optional note, press Create.
//
// Setup: replace OWNER/REPO below, then create a browser bookmark whose URL is the
// one-line version printed by:  python3 tools/make_bookmarklet.py OWNER/REPO
//
// Tip: select text on the page first (e.g. the post text) and it's included as the note.
javascript:(() => {
  const repo = "OWNER/REPO";
  const sel = String(window.getSelection() || "").trim();
  const body = location.href + "\n\n" + (sel ? "> " + sel.slice(0, 1500).replace(/\n/g, "\n> ") : "");
  const u = "https://github.com/" + repo + "/issues/new?title=" +
    encodeURIComponent(document.title.slice(0, 200) || "Saved link") + "&body=" + encodeURIComponent(body);
  window.open(u, "_blank");
})();
