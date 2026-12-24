- **The daily web check can pass document links on a site you name.**
  When you list your institution's document site under `id_query_hosts` in
  the owner-private `outbound-hosts.json`, a file path of up to 400
  characters or a document's sharing token in a link to that exact site is
  no longer a CHECK line. The check cannot see data that is cut into short
  names in such a path, so list only a site you trust with it. An email
  address, plain base64, a longer value, a sign-in redirect that wraps
  another link, a `WebFetch` link and every other site are flagged as before
  (docs/security-model.md).
