- **The daily web check gives one line to the redirects of one document
  link.** On a document site you list under `id_query_hosts`, the flagged
  redirects of one link share one CHECK line: how many different URLs, the
  first one, and where each whole URL is
  (`~/.ea-private/logs/outbound-review.log`). No check changes. A request to
  another site, an email address, another reason, a redirect that adds more
  than a few short values or a request more than a minute after the first
  keeps its own line (docs/security-model.md).
