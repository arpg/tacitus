"""The old name of chat_outbox, kept so that a script, plugin or cron line
outside the repository that imports or runs it keeps working. New code
uses chat_outbox."""
import os
import sys

if __name__ == "__main__":
    import runpy
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, _here)
    runpy.run_path(os.path.join(_here, "chat_outbox.py"), run_name="__main__")
else:
    import importlib
    _package = __name__.rpartition(".")[0]
    sys.modules[__name__] = importlib.import_module(
        f"{_package}.chat_outbox" if _package else "chat_outbox")
