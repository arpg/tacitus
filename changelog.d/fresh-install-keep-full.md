- **On a new install, a chat message you type can read any of your mail.**
  Setting up your own model (`remote_llm.py init`) now lets a chat turn
  you start read your mail in full, mail you keep on your machine too, and
  says so. To hold back the mail your keep list and privacy rules keep,
  turn on the mail gate and turn this off: `python3 preprocessor/remote_llm.py set mail enforce`
  and `python3 preprocessor/remote_llm.py set chat_reads off`. The second
  command alone holds nothing back, and it now says so when the gate is
  off. docs/remote-llm.md lists what to do before you connect a mailbox
  with regulated data. The `/setup` skill asks about such a mailbox before
  it connects one, leaves it out until your account is separate from the
  assistant's, and connects it after those steps. It also asks when a
  mailbox is already connected, and then takes its sign-in away until those
  steps are done. The two commands say what to do first when
  setup is not that far. An install that is already set up keeps the setting
  it has, and scheduled runs read as before.
- **The privacy rules say when a chat message can still read kept mail.**
  The built-in rules in your list, and the rule your answer about mail
  from prospective students made, now name the two settings that decide
  it: the mail gate and full chat reads. An install that is already set up
  shows the new words too. What the rules do is the same. The doctor's line on chat reads
  now says how an item you name goes into a file for the Claude app.
- **Setup says when to log out and in again, and keeps your settings.**
  After the one step that needs your computer's password, your settings
  open only to a login made after it. The `/setup` skill now checks this
  before it goes on, and the steps list says it. When setup cannot read
  your settings, it stops, says what to do and changes nothing.
