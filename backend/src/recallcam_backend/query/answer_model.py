"""The SDK model for the R08 answering agent, from the `LLM_*` settings.

Always an explicit OpenAI-compatible chat-completions model on the configured server: the
SDK never falls back to OpenAI's default endpoint or model, and needs no OpenAI cloud key
for a local server. Streaming and tool calls must be checked per server.
"""

from agents import ModelSettings, OpenAIChatCompletionsModel
from openai import AsyncOpenAI

from recallcam_shared.settings import Settings

LOCAL_PLACEHOLDER_KEY = "not-needed"  # local servers ignore it; the client requires a value


class AnswerModelUnavailable(ValueError):
    """The settings cannot run the agent."""


def answer_model(settings: Settings) -> tuple[OpenAIChatCompletionsModel, ModelSettings]:
    if settings.llm_api_style != "openai-compatible":
        raise AnswerModelUnavailable(
            "The answering agent needs LLM_API_STYLE=openai-compatible (LM Studio serves it "
            "under /v1)."
        )
    if not settings.llm_model_id:
        raise AnswerModelUnavailable("Set LLM_MODEL_ID to the served text model.")
    client = AsyncOpenAI(
        base_url=str(settings.llm_base_url).rstrip("/"),
        api_key=settings.llm_api_key.get_secret_value() or LOCAL_PLACEHOLDER_KEY,
        timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )
    model = OpenAIChatCompletionsModel(model=settings.llm_model_id, openai_client=client)
    model_settings = ModelSettings(
        temperature=0,
        max_tokens=settings.llm_max_output_tokens,
        parallel_tool_calls=False,
    )
    return model, model_settings
