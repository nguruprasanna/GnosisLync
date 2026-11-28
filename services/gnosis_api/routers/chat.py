"""Capture chat (see gnosis.capture.chat)."""

from typing import Any

from fastapi import APIRouter

from gnosis.capture.chat import ChatRequest, handle_chat
from gnosis.context.db import tenant_transaction
from gnosis_api.deps import AdminCtx, AssistantDep, EngineDep

router = APIRouter(prefix="/v1/chat", tags=["capture"])


@router.post("")
def chat(body: ChatRequest, ctx: AdminCtx, eng: EngineDep, assistant: AssistantDep) -> dict[str, Any]:
    """Send the conversation so far; returns the reply and any drafts captured from the last message."""
    with tenant_transaction(eng, ctx) as conn:
        return handle_chat(conn, ctx, body, assistant)
