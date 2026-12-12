"""Grounded chat over indexed repositories (read-only; no GitHub writes)."""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import OrgContext, org_context
from app.db import get_db
from app.models import Conversation, Message
from app.schemas import ChatRequest, ConversationDetailOut, ConversationOut, MessageOut
from app.services import chat as svc
from app.services.search import SearchError

router = APIRouter(tags=["chat"])

SSE_DOC = """Streams `text/event-stream` frames (`event:` + JSON `data:`) in this order:
`meta {conversation_id, trace_id}`, zero or more `delta {text}`, `citations {citations: [...]}`,
`done {message_id}`. On an LLM failure after streaming started, an `error {message}` frame is
sent instead of `citations`/`done` and no assistant message is stored."""


@router.post(
    "/orgs/{org_id}/chat",
    summary="Ask a question about the indexed code (SSE stream)",
    description=SSE_DOC,
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {}}, "description": "Server-sent events"},
        404: {"description": "Conversation or repository not found in this org/user scope"},
        409: {"description": "Stored embeddings were made with a different model; re-index"},
    },
)
def chat(
    body: ChatRequest,
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Owner or member. Answers only from retrieved sources and cites them as
    `[path@sha7:start-end]`; citations not matching a retrieved chunk are dropped. If retrieval
    is weak the model is not called and a fixed "couldn't find" answer is returned."""
    try:
        prep = svc.prepare(
            db,
            ctx.org_id,
            ctx.user.id,
            body.message,
            conversation_id=body.conversation_id,
            repo_id=body.repo_id,
        )
    except svc.ChatError as e:
        raise HTTPException(e.status_code, e.detail) from None
    except SearchError as e:
        raise HTTPException(e.status_code, e.detail) from None
    return StreamingResponse(
        svc.stream_answer(prep),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get(
    "/orgs/{org_id}/conversations",
    response_model=list[ConversationOut],
    summary="List the current user's conversations in this org",
)
def list_conversations(
    ctx: OrgContext = Depends(org_context), db: Session = Depends(get_db)
) -> list[Conversation]:
    """Most recently updated first (max 100). Only the caller's own conversations."""
    return list(
        db.scalars(
            select(Conversation)
            .where(Conversation.org_id == ctx.org_id, Conversation.user_id == ctx.user.id)
            .order_by(Conversation.updated_at.desc(), Conversation.id)
            .limit(100)
        )
    )


@router.get(
    "/orgs/{org_id}/conversations/{conversation_id}",
    response_model=ConversationDetailOut,
    summary="A conversation with its messages",
)
def get_conversation(
    conversation_id: uuid.UUID,
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
) -> ConversationDetailOut:
    """404 if the conversation does not exist in this org or belongs to another user."""
    try:
        conv = svc.get_conversation(db, ctx.org_id, ctx.user.id, conversation_id)
    except svc.ChatError as e:
        raise HTTPException(e.status_code, e.detail) from None
    msgs = db.scalars(
        select(Message)
        .where(Message.org_id == ctx.org_id, Message.conversation_id == conv.id)
        .order_by(Message.created_at, Message.id)
    ).all()
    return ConversationDetailOut(
        **ConversationOut.model_validate(conv, from_attributes=True).model_dump(),
        messages=[MessageOut.model_validate(m, from_attributes=True) for m in msgs],
    )
