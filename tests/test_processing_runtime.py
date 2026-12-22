"""Production assembly and P12 handoff regressions; never contact model services."""

from unittest.mock import Mock

import pytest
from test_caption_stage import model, setup
from test_caption_stage import stage as caption_stage

from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.database.models import CaptionOutputRecord, Video
from recallcam_shared.processing_profiles import selected_llm_model
from recallcam_shared.settings import Settings
from recallcam_worker.index_sources import StoredSummarySource
from recallcam_worker.processing_runtime import configured_stages
from recallcam_worker.summarization import SummaryInputError, plan_windows
from recallcam_worker.text_indexing import IndexInputError


def test_production_registry_has_all_stages_without_constructing_models():
    # Even absent database/storage clients can assemble the registry: construction
    # must not query sources, load Torch models or send warm-up requests.
    stages = configured_stages(None, None, Settings(_env_file=None))
    assert tuple(s.name for s in stages) == tuple(StageName)
    assert all(callable(s.run) for s in stages)


def test_summary_source_requires_committed_captions_and_preserves_recording_clock(database):
    claim, store, objects, _ = setup(database)
    context = claim.context
    source = StoredSummarySource(database, objects)
    with pytest.raises(IndexInputError, match="committed captions"):
        source(context)
    with database.begin() as session:
        session.get(Video, context.video_id).recording_timezone = "Africa/Tunis"
    client, settings, _ = model()
    with client:
        caption_stage(database, objects, client, settings)(
            context, store.started(context, StageName.CAPTIONS)
        )
    store.completed(context, StageName.CAPTIONS, None)
    inputs = source(context)
    assert inputs.timezone == "Africa/Tunis"
    assert len(inputs.chunks) == len(inputs.selections) == 2
    assert len(inputs.captions) == 1  # the other chunk has explicit static coverage
    assert inputs.events and inputs.tracks
    assert all(
        window.span.t_start_abs.utcoffset().total_seconds() == 3600
        for window in plan_windows(inputs)
    )

    # Changed configuration provenance cannot be consumed even for this revision.
    with database.begin() as session:
        row = session.query(CaptionOutputRecord).first()
        row.record = dict(row.record, config_revision="changed")
    with pytest.raises(SummaryInputError, match="committed handoff"):
        source(context)


def test_snapshot_can_select_one_router_model_without_http(monkeypatch):
    monkeypatch.setattr(
        "recallcam_shared.processing_profiles.routes_from",
        Mock(return_value=[Mock(model_id="same-model"), Mock(model_id="same-model")]),
    )
    settings = Settings(_env_file=None, llm_router_enabled=True)
    assert selected_llm_model(settings) == "same-model"
    monkeypatch.setattr(
        "recallcam_shared.processing_profiles.routes_from",
        Mock(return_value=[Mock(model_id="one"), Mock(model_id="two")]),
    )
    assert selected_llm_model(settings) == ""
