"""The chat bot's parts: code moved out of ea-chat-bot.py, one area to a
module (docs/dev/bot-split.md).

Each function moved with its body unchanged, so it reads the names it
always read. Most come from imports the module makes itself. A part that
reads one of the bot's own runtime objects (the chat front end, the card
registry, a path the bot settles at its start) lists it in `BOUND`, holds
None there until the bot binds it, and gets it from `bind` when
ea-chat-bot.py imports the part, before any of its code runs. The bot
makes each such object once and never replaces it, so the part and the bot
hold the same object for the whole run.

ea-chat-bot.py imports every name a part defines back into its own
namespace, so `bot.<name>` and the source a test reads stay where they
were. A part never imports ea-chat-bot.py.
"""


def bind(part, **names) -> None:
    """Give `part` the bot's objects it lists in BOUND, all of them and
    nothing else; a name missing or extra stops the bot at its start."""
    wanted = set(getattr(part, "BOUND", ()))
    if set(names) != wanted:
        raise TypeError(f"{part.__name__}: bind takes {sorted(wanted)}, got {sorted(names)}")
    for name, value in names.items():
        setattr(part, name, value)
