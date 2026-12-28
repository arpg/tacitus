"""One answer to owner_trust.is_owner_process() for each tree, for a test
that ticks a job thousands of times. The real check reads every folder on the
way to the tree, several times a tick, and within such a test nothing it
reads changes. What the check answers is tests/test_owner_trust*.py's."""
import os


def ask_once(monkeypatch, trust) -> None:
    """`trust` is the owner_trust module that the code under test holds."""
    real, answers = trust.is_owner_process, {}

    def answer() -> bool:
        trees = os.environ.get("EA_DIR"), os.environ.get("EA_PRIVATE_DIR")
        if trees not in answers:
            answers[trees] = real()
        return answers[trees]
    monkeypatch.setattr(trust, "is_owner_process", answer)
