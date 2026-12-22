# botcore

This module provides shared plumbing for Claude-driven chat bots. It has
no knowledge of email or any user's data. A bot built on this module
brings its own skills, commands, and storage. The EA's chat layer
(`preprocessor/chat`) runs on this module.

## What is in it

`botcore.chat` provides a single interface for working with Slack, the
Tacitus web chat, or an in-memory fake.

- `ChatFrontend` (`base.py`): defines every call a bot makes to a chat
  platform. It also provides a registry for message, button, and event
  handlers.
- `SlackFrontend`, `WebFrontend`, `MemoryFrontend`: the implementations.
  Import the one you use from its module. A bot on the web chat never
  imports the Slack client.
- `ConfirmationCard` (`cards.py`): provides approval buttons that render
  natively on each platform, such as Slack buttons or the web chat's own
  buttons.
- `files.use(make_dir, replace_bytes)`: lets you install your own writers
  for files the bot downloads. The default writes atomically to plain
  paths.

## Install

From a checkout:

    pip install ./botcore            # core
    pip install "./botcore[slack]"   # plus the Slack client

From GitHub:

    pip install "botcore[slack] @ git+https://github.com/arpg/tacitus#subdirectory=botcore"

## Use

```python
from botcore import chat
from botcore.chat.memory_frontend import MemoryFrontend

fe = MemoryFrontend.from_config({})
card = chat.ConfirmationCard(
    kind="send", title="Send the draft?",
    actions=[chat.CardAction("approve_send", "Send", "v1", "primary", "send"),
             chat.CardAction("cancel_send", "Cancel", "v1", "danger", "cancel")],
    block_id="b1", fallback_text="Send the draft?")
fe.post_card(fe.main_channel, card)
```

Run the tests with `python -m pytest botcore/tests`. The main test
suite (`tests/`) covers the frontends in depth through
`preprocessor/chat`.

`preprocessor/chat/<module>.py` and `preprocessor/card_text.py` are aliases.
Each alias replaces itself in `sys.modules` with the corresponding botcore
module. Because of this, `chat.slack_frontend` and
`botcore.chat.slack_frontend` refer to the same object. A test that patches
either path patches both.
