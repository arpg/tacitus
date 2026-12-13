- **Every part of the assistant knows all of your own addresses.** The
  addresses your profile lists (your main address, a second or personal
  one, your Gmail accounts, aliases) count as yours in mail sorting, the
  privacy rules, the applicant filter, your calendar and the check for
  whether you already answered a thread. Before, each part read its own
  few of them, so mail from your Gmail could count as a stranger's in one
  place and as yours in another.
- **The models that sort your mail read your institution's name, not its
  settings.** The line that tells them who you are named your institution
  by its whole settings block (domains, video link, letterhead); it now
  names the institution only. When that line cannot be built, the
  training set's copy says what the rest of the assistant says, which is
  no longer "a university professor" on an install that is not academic.
- **The scheduled checks share one reading of your sent mail.** The mail
  sorter and the three checks each asked Microsoft for your Sent Items on
  their own; now the first of a minute lists it and the others take that
  listing, as they already did for the inbox, so busy minutes ask
  Microsoft less often. A reply you send through the assistant makes the
  next check read it again. `mail_snapshot.py status` counts the sent
  listings too.
