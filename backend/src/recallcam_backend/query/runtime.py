"""Normal application composition for R02/R03/R05/R08–R13.

There is no sample catalogue, fake index or development mode. Clients live for one
question; the real catalogue is reread on every tool call. No weights load here.
"""

from contextlib import ExitStack
from dataclasses import dataclass
from functools import lru_cache
from threading import Lock
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from recallcam_backend.query.agent import AgentLimits, AnswerAgent
from recallcam_backend.query.answer_model import answer_model
from recallcam_backend.query.authorization import Caller
from recallcam_backend.query.catalogue import PostgresCatalogue
from recallcam_backend.query.frame_loading import (
    PostgresInspectionOriginals,
    PrivateClipFrameSource,
)
from recallcam_backend.query.grounding.client import PrivateHttpGrounder
from recallcam_backend.query.http_adapters import HttpGrounder, HttpQueryEncoder
from recallcam_backend.query.inspection import VLMClipInspector
from recallcam_backend.query.investigation import Investigator
from recallcam_backend.query.planner import CameraInfo, QueryPlanner
from recallcam_backend.query.ranking import Ranker
from recallcam_backend.query.retrieval import (
    DenseRetriever,
    EventRetriever,
    HybridSearch,
    LexicalRetriever,
)
from recallcam_backend.query.retrieval.postgres import PostgresEventStore, PostgresTrackStore
from recallcam_backend.query.tools.stores import PostgresCaptions, PostgresSummaries
from recallcam_shared.contracts.query import QueryPlan, Retriever
from recallcam_shared.database.models import Camera
from recallcam_shared.indexes.qdrant import QdrantIndex, QdrantLexicalIndex, qdrant_chunk_lookup
from recallcam_shared.inference.llm import HttpLLMClient, LLMError
from recallcam_shared.inference.llm_router import RoutePolicy, policy_for, routes_from
from recallcam_shared.inference.vlm import HttpVLMClient
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import S3Storage


class _ClosingAnswerAgent(AnswerAgent):
    async def _answer(self, *args, **kwargs):
        try:
            return await super()._answer(*args, **kwargs)
        finally:
            # Close on the event loop which performed the SDK requests.
            await self.model.close()


@dataclass
class _ConfiguredAnswerAgent:
    settings: Settings
    policy: RoutePolicy

    def answer(self, *args, **kwargs):
        model, model_settings = answer_model(self.settings, self.policy)
        return _ClosingAnswerAgent(
            model, model_settings=model_settings, limits=AgentLimits.from_settings(self.settings)
        ).answer(*args, **kwargs)


@dataclass
class _StoredInspector:
    factory: sessionmaker
    settings: Settings
    caller: Caller
    plan: QueryPlan

    def inspect(self, clip, *, user_question, focus, timeout):
        with ExitStack() as resources:
            storage = S3Storage(self.settings)
            resources.callback(storage.client.close)
            resources.callback(storage.signer.close)
            client = HttpVLMClient(self.settings)
            resources.callback(client.close)
            frames = PrivateClipFrameSource(
                PostgresInspectionOriginals(self.factory, self.caller, self.plan),
                storage,
                self.settings,
            )
            return VLMClipInspector(
                client, frames, max_frames=self.settings.vlm_max_frames
            ).inspect(clip, user_question=user_question, focus=focus, timeout=timeout)


@dataclass
class _StoredGrounder:
    factory: sessionmaker
    settings: Settings
    caller: Caller
    plan: QueryPlan

    def ground(self, query, candidate, window):
        return self.ground_with_timeout(
            query, candidate, window, timeout=self.settings.query_grounding_timeout_seconds
        )

    def ground_with_timeout(self, query, candidate, window, *, timeout):
        with ExitStack() as resources:
            storage = S3Storage(self.settings)
            resources.callback(storage.client.close)
            resources.callback(storage.signer.close)
            effective = self.settings.model_copy(
                update={
                    "inspection_max_edge": self.settings.query_grounding_max_edge,
                    "vlm_max_image_bytes": 262144,
                }
            )
            frames = PrivateClipFrameSource(
                PostgresInspectionOriginals(self.factory, self.caller, self.plan),
                storage,
                effective,
                frame_limit=self.settings.query_grounding_max_frames,
            )
            adapter = HttpGrounder(
                _http_client(resources, self.settings, self.settings.query_grounding_api_key),
                str(self.settings.query_grounding_base_url),
            )
            return PrivateHttpGrounder(adapter, frames, self.settings).ground_with_timeout(
                query, candidate, window, timeout=timeout
            )


class InvestigationRuntime:
    def __init__(self, factory: sessionmaker, settings: Settings):
        self.factory, self.settings = factory, settings
        self._policy = None
        self._policy_lock = Lock()

    def _routing(self):
        with self._policy_lock:
            if self._policy is None:
                self._policy = policy_for(self.settings)
            return self._policy

    def close(self):
        if self._policy is not None:
            close = getattr(self._policy.cooldowns, "close", None)
            if close:
                close()

    def configuration_error(self) -> str | None:
        try:
            if self.settings.llm_api_style != "openai-compatible":
                return "Investigate needs an OpenAI-compatible text-model endpoint."
            routes_from(self.settings)
            ZoneInfo(self.settings.query_timezone)
        except LLMError as error:
            return str(error)
        except (KeyError, ValueError):
            return "Configure a valid QUERY_TIMEZONE."
        return None

    def _cameras(self):
        with self.factory() as session:
            return {
                camera.camera_id: CameraInfo(camera.name, camera.timezone)
                for camera in session.scalars(select(Camera))
            }

    def run(self, *args, **kwargs):
        settings = self.settings
        with ExitStack() as resources:
            # Share cooldowns (including Redis-outage fallback) across this API process.
            policy = self._routing()
            llm = resources.enter_context(HttpLLMClient(settings, policy=policy))
            search = configured_search(resources, self.factory, settings)
            investigator = Investigator(
                planner=QueryPlanner(llm),
                agent=_ConfiguredAnswerAgent(settings, policy),
                ranker=Ranker(search),
                catalogue=PostgresCatalogue(self.factory),
                cameras=self._cameras,
                default_timezone=settings.query_timezone,
                captions=PostgresCaptions(self.factory),
                tracks=PostgresTrackStore(self.factory),
                summaries=PostgresSummaries(self.factory),
                grounder_factory=(
                    (lambda caller, plan: _StoredGrounder(self.factory, settings, caller, plan))
                    if settings.query_grounding_base_url
                    else None
                ),
                inspector_factory=lambda caller, plan: _StoredInspector(
                    self.factory, settings, caller, plan
                ),
            )
            return investigator.run(*args, **kwargs)


def _http_client(resources, settings, key):
    headers = (
        {"Authorization": f"Bearer {key.get_secret_value()}"} if key.get_secret_value() else {}
    )
    return resources.enter_context(
        httpx.Client(
            timeout=settings.query_service_timeout_seconds,
            headers=headers,
        )
    )


def chunk_lookup(index, settings):
    """R03 chunk lookup over the P13 chunk points, or None without a chunk collection.

    The visual collection holds every final chunk and captions only captioned ones, so
    visual is tried first. Payloads of a published revision never change, so they are
    cached for the life of the process.
    """
    collections = [
        name
        for name in (settings.query_visual_collection, settings.query_caption_collection)
        if name
    ]
    if not collections:
        return None
    return lru_cache(maxsize=4096)(qdrant_chunk_lookup(index, collections))


def configured_search(resources, factory, settings):
    """Shared HTTP/index assembly for online questions and worker-owned standing queries."""
    index = QdrantIndex.from_settings(settings, timeout=settings.query_service_timeout_seconds)
    resources.callback(index.close)
    search = HybridSearch(
        events=EventRetriever(
            PostgresEventStore(factory, chunk_lookup=chunk_lookup(index, settings))
        ),
        lexical=LexicalRetriever(QdrantLexicalIndex(index)),
    )
    encoders: dict[str, HttpQueryEncoder | None] = {}
    for name, retriever, kind in (
        ("caption", Retriever.DENSE_CAPTION, "chunk"),
        ("summary", Retriever.DENSE_SUMMARY, "summary"),
        ("visual", Retriever.DENSE_VISUAL, "chunk"),
    ):
        family = "visual" if name == "visual" else "text"
        collection = getattr(settings, f"query_{name}_collection")
        if not collection:
            continue
        if family not in encoders:
            prefix = f"query_{family}_embedding_"
            base = getattr(settings, prefix + "base_url")
            model = getattr(settings, prefix + "model_id")
            space = getattr(settings, prefix + "space")
            if not all((base, model, space)):
                encoders[family] = None
            else:
                client = _http_client(resources, settings, getattr(settings, prefix + "api_key"))
                encoders[family] = HttpQueryEncoder(
                    client,
                    str(base),
                    model,
                    space,
                    getattr(settings, prefix + "dimensions"),
                    settings.query_text_embedding_prefix if family == "text" else "",
                    model_version=getattr(settings, prefix + "model_version"),
                    warmup_timeout=settings.query_encoder_warmup_timeout_seconds,
                )
        encoder = encoders[family]
        if encoder is None:
            continue
        setattr(search, name, DenseRetriever(retriever, encoder, index, collection, kind))
    return search
