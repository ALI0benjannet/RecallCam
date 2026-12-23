"""R03: the chat's event store cites the chunk that holds each event (P13 chunk points)."""

from types import SimpleNamespace
from uuid import uuid4

from recallcam_backend.query.runtime import chunk_lookup

VIDEO, REVISION = uuid4(), uuid4()


class FakeIndex:
    def __init__(self, stored):
        self.stored, self.calls = stored, []

    def chunk_payload(self, collection, video_id, revision_id, chunk_id):
        self.calls.append(collection)
        return self.stored.get((collection, chunk_id))


def settings(visual="visual_space", caption="caption_space"):
    return SimpleNamespace(query_visual_collection=visual, query_caption_collection=caption)


def test_no_chunk_collection_keeps_the_event_span():
    assert chunk_lookup(FakeIndex({}), settings(None, None)) is None


def test_visual_first_then_captions_and_cached():
    index = FakeIndex({("caption_space", "c-1"): "caption payload"})
    lookup = chunk_lookup(index, settings())
    assert lookup(VIDEO, REVISION, "c-1") == "caption payload"
    assert index.calls == ["visual_space", "caption_space"]
    assert lookup(VIDEO, REVISION, "c-1") == "caption payload"
    assert len(index.calls) == 2  # a published revision's chunk is read once


def test_only_the_configured_collection_is_used():
    index = FakeIndex({("visual_space", "c-2"): "visual payload"})
    assert chunk_lookup(index, settings(caption=None))(VIDEO, REVISION, "c-2") == "visual payload"
    assert index.calls == ["visual_space"]
