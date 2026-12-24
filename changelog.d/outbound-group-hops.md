- **The daily web check gives one line to the redirects of one document
  link.** On a document site you list under `id_query_hosts`, the flagged
  redirects of one link share one CHECK line: how many requests, the first
  URL, and where each whole URL is (`~/.ea-private/logs/outbound-review.log`).
  No check changes. A request to another site, an email address, another
  reason or a request more than a minute after the first keeps its own line
  (docs/security-model.md).
