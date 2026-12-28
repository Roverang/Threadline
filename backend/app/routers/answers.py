import logging
from collections.abc import Callable
from uuid import UUID

import redis
from fastapi import APIRouter, HTTPException, status

from app import answers, limits
from app.db import Db
from app.deps import CurrentMembership
from app.gemini import ProviderRejected, ProviderUnavailable
from app.generation import AnswerBlocked, Turn
from app.schemas import AnswerOut, QuestionIn

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/workspaces/{workspace_id}/answers", tags=["answers"])


def enforce(limit: Callable[[UUID], int], user_id: UUID) -> None:
    try:
        wait = limit(user_id)
    except redis.RedisError:
        # Refuse rather than let requests to a metered service go uncounted.
        logger.exception("Could not check a rate limit")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The service is unavailable. Try again soon."
        ) from None
    if wait:
        when = f"{wait} seconds" if wait <= 90 else f"about {round(wait / 3600) or 1} hours"
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"You have reached your limit. Try again in {when}.",
            headers={"Retry-After": str(wait)},
        )


@router.post("")
def answer_question(body: QuestionIn, membership: CurrentMembership, db: Db) -> AnswerOut:
    enforce(limits.for_answers, membership.user_id)
    history = [Turn(turn.question, turn.answer) for turn in body.history]
    try:
        answer = answers.answer(db, membership.workspace_id, body.question, history)
    except AnswerBlocked:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "The AI service declined to answer this. Try asking differently.",
        ) from None
    except (ProviderUnavailable, ProviderRejected):
        logger.exception("Could not answer a question")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The answer service is busy or unavailable. Try again in a minute.",
        ) from None
    return AnswerOut.model_validate(answer)
