"""Test helper: run scripted chat fakes through the OpenAI Agents SDK.

A fake with `chat(messages, *, tools=None, timeout=None) -> LLMReply` becomes an SDK
`Model`, so agent tests exercise the real `Runner.run_streamed` loop. Text replies are
streamed word by word. Synthetic only: no model server is contacted.
"""

import asyncio
import re
import threading

from agents.models.interface import Model
from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseCreatedEvent,
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseTextDeltaEvent,
)

from recallcam_shared.inference.llm import ChatMessage, ToolCall, ToolSpec


def _response(output: list) -> Response:
    return Response(
        id="resp",
        created_at=0,
        model="fake",
        object="response",
        output=output,
        parallel_tool_calls=False,
        tool_choice="auto",
        tools=[],
    )


def chat_messages(system: str | None, items) -> list[ChatMessage]:
    """SDK input items as the chat messages a fake expects."""
    messages = [ChatMessage("system", system)] if system else []
    for item in [{"role": "user", "content": items}] if isinstance(items, str) else items:
        kind = item.get("type")
        if kind == "function_call":
            call = ToolCall(item["call_id"], item["name"], item["arguments"])
            last = messages[-1] if messages else None
            if last and last.role == "assistant" and not last.tool_call_id:
                messages[-1] = ChatMessage("assistant", last.content, (*last.tool_calls, call))
            else:
                messages.append(ChatMessage("assistant", "", (call,)))
        elif kind == "function_call_output":
            messages.append(ChatMessage("tool", str(item["output"]), tool_call_id=item["call_id"]))
        elif item.get("role") == "assistant":
            content = item.get("content")
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content)
            messages.append(ChatMessage("assistant", content or ""))
        else:
            messages.append(ChatMessage(item["role"], item["content"]))
    return messages


class ChatModel(Model):
    """SDK model over a scripted chat fake. `gate`, if set, holds back the last words."""

    def __init__(self, chat, *, gate: threading.Event | None = None, hold_after: int = 0):
        self.chat = chat
        self.model = None  # the reply's model name, as a real server reports it
        self.gate = gate
        self.hold_after = hold_after
        self.calls = 0

    async def get_response(self, *args, **kwargs):  # the agent always streams
        raise NotImplementedError

    async def stream_response(
        self,
        system_instructions,
        input,
        model_settings,
        tools,
        output_schema,
        handoffs,
        tracing,
        **_,
    ):
        specs = [ToolSpec(t.name, t.description, t.params_json_schema) for t in tools] or None
        messages = chat_messages(system_instructions, input)
        reply = await asyncio.to_thread(self.chat.chat, messages, tools=specs, timeout=None)
        self.calls += 1
        self.model = reply.model
        yield ResponseCreatedEvent(
            type="response.created", response=_response([]), sequence_number=0
        )
        output = []
        if reply.text:
            for n, word in enumerate(re.findall(r"\S+\s*", reply.text) or [reply.text]):
                if self.gate is not None and n == self.hold_after:
                    await asyncio.to_thread(self.gate.wait, 5)
                yield ResponseTextDeltaEvent(
                    type="response.output_text.delta",
                    delta=word,
                    item_id="msg",
                    output_index=0,
                    content_index=0,
                    logprobs=[],
                    sequence_number=n + 1,
                )
                await asyncio.sleep(0)
            output.append(
                ResponseOutputMessage(
                    id="msg",
                    type="message",
                    role="assistant",
                    status="completed",
                    content=[
                        ResponseOutputText(type="output_text", text=reply.text, annotations=[])
                    ],
                )
            )
        for n, call in enumerate(reply.tool_calls):
            output.append(
                ResponseFunctionToolCall(
                    type="function_call",
                    id=f"fc{self.calls}-{n}",
                    call_id=f"{call.call_id or 'call'}-{self.calls}-{n}",  # unique per run
                    name=call.name,
                    arguments=call.arguments,
                )
            )
        yield ResponseCompletedEvent(
            type="response.completed", response=_response(output), sequence_number=10_000
        )


def chat_model(chat, **options) -> ChatModel:
    return ChatModel(chat, **options)
