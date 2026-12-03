import pytest

import select_run


@pytest.fixture
def run():
    return {
        "path": select_run.WORKFLOW, "head_repository": {"full_name": select_run.REPO},
        "status": "completed", "conclusion": "success", "event": "schedule",
        "head_branch": "devel", "head_sha": "test-sha",
    }


def test_live_nightly_accepts_devel_builds_only(run):
    select_run.check_run(run, "nightly", live=True)
    run.update(event="push")
    select_run.check_run(run, "nightly", live=True)
    run.update(head_branch="feature/example")
    select_run.check_run(run, "nightly", live=False)
    with pytest.raises(ValueError, match="successful OctoPi devel build"):
        select_run.check_run(run, "nightly", live=True)
    run.update(head_branch="devel", event="pull_request")
    with pytest.raises(ValueError, match="successful OctoPi devel build"):
        select_run.check_run(run, "nightly", live=True)


@pytest.mark.parametrize("change", [
    {"path": ".github/workflows/other.yml"}, {"head_repository": {"full_name": "fork/OctoPi"}},
    {"status": "in_progress"}, {"conclusion": "failure"},
])
def test_preview_rejects_untrusted_or_failed_builds(run, change):
    run.update(change)
    with pytest.raises(ValueError, match="successful OctoPi Build Image"):
        select_run.check_run(run, "nightly", live=False)


def test_live_release_requires_matching_tag(run, monkeypatch):
    run.update(event="push", head_branch="1.2.0")
    monkeypatch.setattr(select_run, "api", lambda path: {"sha": "test-sha"} if path == "commits/tags/1.2.0" else {})
    select_run.check_run(run, "stable", live=True)
    run["head_sha"] = "other"
    with pytest.raises(ValueError, match="Release tag"):
        select_run.check_run(run, "stable", live=True)


def test_no_duplicate_or_older_nightly_upload():
    feed = {"os_list": [{"url": "https://unofficialpi.org/Distros/OctoPi/nightly/image-gha-42-1-armhf.zip"}]}
    assert select_run.is_published(feed, 42, "nightly")
    assert select_run.is_published(feed, 41, "nightly")
    assert not select_run.is_published(feed, 43, "nightly")
    assert not select_run.is_published(feed, 42, "stable")
