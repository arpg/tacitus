- **A request to Microsoft or to a web page has a time limit for the whole
  answer.** A server that answers very slowly no longer keeps your
  assistant waiting: the request ends as a time-out. Large attachments
  keep their time. On an install with the Graph gate, run its update
  command once (`docs/security-owner-steps.md`, step 4).
- **A send with no clear answer from Outlook is no longer called "Not
  sent".** Your assistant says that the mail may have gone out and that you
  should look in Sent. A scheduled send looks for the draft before it tries
  again: when the draft is gone, it is not sent a second time.
- **Old answers no longer pile up in the mail queue.** An answer that
  nothing collected is removed after an hour.
