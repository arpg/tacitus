- **The page reader opens a link only when the link names one plain web
  address, and the browser reader checks each redirect the same way.** The
  address that is checked is the address that is opened, for every link and
  every redirect, with or without the browser. A link with a user name in
  front of its host, or with a host part that is not a plain name, is
  refused with a reason. In the browser reader a redirect works as in any
  browser: the part of the link after `#` stays, and cookies and the rules
  between two sites are the browser's own. The time to read a page has a
  limit, also for a page with a live connection. The daily review of web
  requests also looks at the names in a query and at the host part of
  every address.
