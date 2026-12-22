- **The security design page says, for each protection, what it guards,
  against whom, where it stops and how to check it.** A table at the top
  of `docs/security-model.md` gives each protection in one row, with the
  doctor row, audit line or command that shows it in effect and the
  owner step it needs; a list of terms defines the resident, the
  mediator and the other words the page uses; and five figures show the
  trust boundaries, the path of a mail, the Send button, the web chat's
  sign-in and the reading of a sender's PDF. Statements the code no
  longer matched are corrected: an Outlook event with no attendees is
  created without a card, the one-time tokens live in the owner-private
  directory, and two items listed as open are closed in the code.
