"""The chat bot's parts: code moved out of ea-chat-bot.py, one area to a
module (docs/dev/bot-split.md).

Each function moved with its body unchanged, so it reads the names it
always read. Most come from imports the module makes itself. A part that
reads one of the bot's own runtime objects (the chat front end, the card
registry, a path the bot settles at its start) lists it in `BOUND`, holds
None there until the bot binds it, and gets it from `bind` before any of
its code runs: where ea-chat-bot.py imports the part, or, when the bot
makes one of those objects further down, right after the last of them.
The bot makes each such object once and never replaces it, so the part
and the bot hold the same object for the whole run.

A part's handlers (`@app.action`, `@app.view`, `@app.event`) moved with
their decorators, which run as the part is imported. The part imports
`app` from here: ea-chat-bot.py sets it to its front end's registry the
moment it makes it, before it imports any part with handlers, so each
handler is registered where it stood in the bot, in the same order.

ea-chat-bot.py imports every name a part defines back into its own
namespace, so `bot.<name>` and the source a test reads stay where they
were. A part never imports ea-chat-bot.py.
"""
from preprocessor import chat as _chat

# The bot's handler registry, set by ea-chat-bot.py when it makes it. Until
# then a registry of no bot's: a part imported alone (a test) registers its
# handlers here, and nothing dispatches them.
app = _chat.HandlerRegistry()


def bind(part, **names) -> None:
    """Give `part` the bot's objects it lists in BOUND, all of them and
    nothing else; a name missing or extra stops the bot at its start, and
    so does a part whose handlers went on a registry that is not the
    bot's (a part imported before the bot set `app`)."""
    wanted = set(getattr(part, "BOUND", ()))
    if set(names) != wanted:
        raise TypeError(f"{part.__name__}: bind takes {sorted(wanted)}, got {sorted(names)}")
    if vars(part).get("app", app) is not app:
        raise RuntimeError(f"{part.__name__}: its handlers are on a registry that is not the bot's")
    for name, value in names.items():
        setattr(part, name, value)
