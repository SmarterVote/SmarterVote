"""Roster-level and social-card image guards (#322).

Two checks a per-candidate resolver cannot make on its own: whether two
candidates in the same race ended up with the same photo, and whether an
official site's meta-tag image is branding rather than a portrait.
"""

import asyncio
import time

import pytest

from pipeline_client.agent import images
from pipeline_client.agent.images import _drop_shared_candidate_images, _looks_like_non_photo
from pipeline_client.agent.run_budget import RunBudget, RunBudgetExceeded


def _log(level, message):
    pass


def test_shared_photo_stays_with_the_candidate_the_filename_names():
    """mi-house-12-2026 gave the incumbent's portrait to her challenger at a smaller size."""
    tlaib = {"name": "Rashida Tlaib", "image_url": "https://cdn.ballotpedia.org/images/Rashida-Tlaib.PNG"}
    hooper = {"name": "James Hooper", "image_url": "https://cdn.ballotpedia.org/images/thumbs/100/100/Rashida-Tlaib.PNG"}

    assert _drop_shared_candidate_images([tlaib, hooper], _log) == 1
    assert tlaib["image_url"]
    assert hooper["image_url"] is None


def test_shared_photo_naming_nobody_is_cleared_from_everyone():
    a = {"name": "Angie Boone", "image_url": "https://cms.example.com/image.jpg"}
    b = {"name": "Keith Varian", "image_url": "https://cms.example.com/thumb/image.jpg"}

    assert _drop_shared_candidate_images([a, b], _log) == 2
    assert a["image_url"] is None
    assert b["image_url"] is None


def test_generic_filenames_on_different_sites_are_different_photos():
    a = {"name": "Angie Boone", "image_url": "https://a.com/images/headshot.jpg"}
    b = {"name": "Keith Varian", "image_url": "https://b.com/headshot.jpg"}

    assert _drop_shared_candidate_images([a, b], _log) == 0
    assert a["image_url"] and b["image_url"]


def test_image_identity_scopes_generic_filenames_to_their_site():
    from pipeline_client.agent.images import _image_identity

    assert _image_identity("https://a.com/headshot.jpg") != _image_identity("https://b.com/headshot.jpg")
    assert _image_identity("https://a.com/headshot.jpg") == _image_identity("https://a.com/headshot.jpg")
    # A CDN subdomain of the same site is still the same site.
    assert _image_identity("https://www.a.com/x/headshot.jpg") == _image_identity("https://cdn.a.com/y/headshot.png")


def test_image_identity_matches_a_bioguide_portrait_across_its_hosts():
    from pipeline_client.agent.images import _image_identity

    assert _image_identity("https://bioguide.congress.gov/bioguide/photo/M/M001137.jpg") == _image_identity(
        "https://unitedstates.github.io/images/congress/450x550/M001137.jpg"
    )


def test_image_identity_matches_a_person_named_file_across_hosts():
    from pipeline_client.agent.images import _image_identity

    # A filename naming a person is that person's photo wherever it is hosted.
    assert _image_identity("https://cdn.ballotpedia.org/images/Rashida-Tlaib.PNG") == _image_identity(
        "https://s3.amazonaws.com/ballotpedia-api4/files/thumbs/100/100/Rashida-Tlaib.PNG"
    )


def test_distinct_photos_are_left_alone():
    a = {"name": "Pete Ricketts", "image_url": "https://cdn.example.com/Pete-Ricketts.jpg"}
    b = {"name": "Dan Osborn", "image_url": "https://cdn.example.com/Dan-Osborn.jpg"}

    assert _drop_shared_candidate_images([a, b], _log) == 0
    assert a["image_url"] and b["image_url"]


def test_candidates_without_photos_are_not_treated_as_sharing_one():
    a = {"name": "Pete Ricketts", "image_url": None}
    b = {"name": "Dan Osborn"}

    assert _drop_shared_candidate_images([a, b], _log) == 0


def test_official_site_meta_image_is_not_a_headshot():
    """tx-house-13-2026 stored the House seal as Rep. Ronny Jackson's photo."""
    assert _looks_like_non_photo("https://jackson.house.gov/images/facebook-meta.jpg")
    assert _looks_like_non_photo("https://example.org/assets/og-image.png")
    assert _looks_like_non_photo("https://example.org/assets/twitter-image.jpg")
    assert _looks_like_non_photo("https://example.org/assets/social-web.jpg")
    assert not _looks_like_non_photo("https://example.org/assets/JaneDoe.jpg")


@pytest.mark.parametrize(
    "owner,filename",
    [
        ("John Smith III", "John_Smith_2026.jpg"),
        ("Lauren Peña", "Pena_headshot.jpg"),
        ("Lauren Peña", "Pe%C3%B1a_headshot.jpg"),
        ("Betty McCollum", "Betty_McCollum.jpg"),
    ],
)
def test_shared_photo_stays_with_an_owner_whose_surname_is_hard_to_split(owner, filename):
    rightful = {"name": owner, "image_url": f"https://cdn.example.com/{filename}"}
    other = {"name": "James Hooper", "image_url": f"https://cdn.example.com/thumb/{filename}"}

    assert _drop_shared_candidate_images([rightful, other], _log) == 1
    assert rightful["image_url"]
    assert other["image_url"] is None


STORED = "https://jane.example/photos/jane-doe.jpg"


def _race():
    return {"candidates": [{"name": "Jane Doe", "image_url": STORED}, {"name": "Sam Roe", "image_url": None}]}


def _budget(seconds=1000.0):
    return RunBudget(deadline_at=time.time() + seconds, checkpoint_buffer_seconds=0)


async def _hang(candidate):
    """Stand in for a search that discarded the stored photo and never came back."""
    candidate["image_url"] = None
    await asyncio.Event().wait()


@pytest.mark.parametrize("stored", [STORED, "https://images.ivoterguide.com/candidates/080219.jpg"])
@pytest.mark.asyncio
async def test_a_timed_out_search_keeps_the_stored_photo_and_the_other_candidates(monkeypatch, stored):
    found = "https://sam.example/photos/sam-roe.jpg"

    async def resolve(candidate, **_kwargs):
        if candidate["name"] == "Jane Doe":
            await _hang(candidate)
        candidate["image_url"] = found

    monkeypatch.setattr(images, "_resolve_single_image", resolve)
    monkeypatch.setattr(RunBudget, "bounded_timeout", lambda self, seconds, **_kwargs: 0.05)
    race = _race()
    race["candidates"][0]["image_url"] = stored

    await images.resolve_candidate_images(race, agent_loop_fn=None, model="test", run_budget=_budget())

    assert [c["image_url"] for c in race["candidates"]] == [stored, found]


@pytest.mark.asyncio
async def test_running_out_of_budget_restores_photos_and_stops_the_other_searches(monkeypatch):
    stopped = []

    async def resolve(candidate, **_kwargs):
        if candidate["name"] == "Sam Roe":
            await asyncio.sleep(0)
            raise RunBudgetExceeded("out of time")
        try:
            await _hang(candidate)
        finally:
            stopped.append(candidate["name"])

    monkeypatch.setattr(images, "_resolve_single_image", resolve)
    race = _race()

    with pytest.raises(RunBudgetExceeded):
        await images.resolve_candidate_images(race, agent_loop_fn=None, model="test", run_budget=_budget())

    assert stopped == ["Jane Doe"]
    assert race["candidates"][0]["image_url"] == STORED


@pytest.mark.asyncio
async def test_a_handoff_raised_by_the_progress_callback_is_not_swallowed(monkeypatch):
    from pipeline_client.backend.handlers.agent import HandoffTriggered

    async def resolve(candidate, **_kwargs):
        return None

    def handoff(pct, name):
        raise HandoffTriggered("item", ["images"], "run")

    monkeypatch.setattr(images, "_resolve_single_image", resolve)

    with pytest.raises(HandoffTriggered):
        await images.resolve_candidate_images(_race(), agent_loop_fn=None, model="test", on_progress=handoff)


@pytest.mark.asyncio
async def test_a_rejected_wikimedia_photo_does_not_return_as_its_full_size_original(monkeypatch):
    """Resolution stores the thumbnail of an unchanged original; inspecting one judges both."""
    original = "https://upload.wikimedia.org/wikipedia/commons/a/ab/Jane_Doe.jpg"

    async def resolve(candidate, **_kwargs):
        candidate["image_url"] = images.wikimedia_thumbnail_url(original)

    async def reject(candidate, **_kwargs):
        candidate["image_url"] = None

    monkeypatch.setattr(images, "_resolve_single_image", resolve)
    monkeypatch.setattr(images, "_discard_if_not_a_headshot", reject)
    race = {"candidates": [{"name": "Jane Doe", "image_url": original}]}

    await images.resolve_candidate_images(race, agent_loop_fn=None, model="test")

    assert race["candidates"][0]["image_url"] is None
