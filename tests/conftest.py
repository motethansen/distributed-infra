import pytest


@pytest.fixture(autouse=True)
def _fresh_suggestion_memory():
    """The last-known-good suggestion cache is process-wide; no test may inherit another's rows."""
    from shared import scrum_suggest
    scrum_suggest._KNOWN.clear()
    yield
    scrum_suggest._KNOWN.clear()


@pytest.fixture(autouse=True)
def _no_real_notes_repo(tmp_path_factory, monkeypatch):
    """dis-agent syncs its plans to the vizneoprojects clone named by VIZNEO_REPO (default: the owner's real clone). A test must never
    read, pull, commit to or push that clone, whatever branch it is on: point it at an empty folder unless the test sets its own."""
    monkeypatch.setenv("VIZNEO_REPO", str(tmp_path_factory.mktemp("no-notes-repo")))


# Experiment fixtures hold acceptance tests written for an OLD pinned commit; they only make sense inside the
# harness's worktree, never against the current checkout.
collect_ignore_glob = ["fixtures/experiments/*"]
