// Refresh a list page by re-fetching the page and swapping its <tbody>. Re-fetching the
// HTML instead of a JSON feed keeps one formatter for both the first paint and every
// refresh (the Jinja template), and it carries the session cookie, so the key never has
// to be visible to page scripts.
(function () {
  "use strict";

  function localize(root) {
    root.querySelectorAll("time[data-epoch]").forEach(function (tag) {
      var when = new Date(Number(tag.dataset.epoch) * 1000);
      tag.title = when.toString();
      tag.textContent = when.toLocaleString();
    });
  }

  localize(document);

  var body = document.getElementById("rows");
  if (!body) return;

  var stamp = document.getElementById("stamp");
  var every = 5000;
  var failures = 0;

  async function refresh() {
    var response = await fetch(location.href, {
      headers: { Accept: "text/html" },
      cache: "no-store",
      credentials: "same-origin",
    });
    if (!response.ok) throw new Error("HTTP " + response.status);
    var doc = new DOMParser().parseFromString(await response.text(), "text/html");
    var fresh = doc.getElementById("rows");
    if (!fresh) {
      // No table in the reply: that was the sign-in page, so the session is gone.
      location.href = "/login";
      return;
    }
    localize(fresh);
    body.replaceChildren.apply(body, Array.from(fresh.childNodes));
    failures = 0;
    if (stamp) stamp.textContent = "updated " + new Date().toLocaleTimeString();
  }

  setInterval(function () {
    refresh().catch(function (err) {
      failures += 1;
      if (stamp) {
        stamp.textContent = "refresh failed (" + failures + "): " + err.message + ", keeping the last rows";
      }
    });
  }, every);
})();
