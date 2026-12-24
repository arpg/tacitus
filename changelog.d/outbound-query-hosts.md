- **The daily web check can pass plain document links on a site you name.**
  When you list your institution's document site under `id_query_hosts` in
  the owner-private `outbound-hosts.json`, a plain file path or a document's
  sharing token in a link to that exact site is no longer a CHECK line. An
  email address, an encoded or longer value, a sign-in redirect that wraps
  another link, and every other site are flagged as before
  (docs/security-model.md).
