- **On a new install, a chat message you type can read any of your mail.**
  Setting up your own model (`remote_llm.py init`) now lets a chat turn
  you start read your mail in full, mail you keep on your machine too. It
  says so and names the command that turns it off, which you want when a
  mailbox holds regulated data: `python3 preprocessor/remote_llm.py set
  chat_reads off`. An install that is already set up keeps the setting it
  has, and scheduled runs read as before.
