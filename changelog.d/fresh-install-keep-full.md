- **On a new install, a chat message you type can read any of your mail.**
  Setting up your own model (`remote_llm.py init`) now lets a chat turn
  you start read your mail in full, mail you keep on your machine too, and
  says so. To hold back the mail on your keep list, turn on the mail gate
  and turn this off: `python3 preprocessor/remote_llm.py set mail enforce`
  and `python3 preprocessor/remote_llm.py set chat_reads off`. The second
  command alone holds nothing back, and it now says so when the gate is
  off. docs/remote-llm.md lists what to do before you connect a mailbox
  with regulated data. An install that is already set up keeps the setting
  it has, and scheduled runs read as before.
- **The privacy rules say when a chat message can still read kept mail.**
  The built-in rules in your list now name the two settings that decide
  it: the mail gate and full chat reads. An install that is already set up
  shows the new words too. What the rules do is the same.
