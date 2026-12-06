"""The old name of session_registry, kept so that a script, plugin or cron line
outside the repository that imports or runs it keeps working. New code
uses session_registry."""
import os
import sys

if __name__ == "__main__":
    import runpy
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, _here)
    runpy.run_path(os.path.join(_here, "session_registry.py"), run_name="__main__")
else:
    import importlib
    _package = __name__.rpartition(".")[0]
    sys.modules[__name__] = importlib.import_module(
        f"{_package}.session_registry" if _package else "session_registry")
