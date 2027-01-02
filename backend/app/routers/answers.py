import logging

from fastapi import APIRouter, HTTPException, status

from app import answers, limits
from app.db import Db
from app.deps import CurrentMembership, LimitSubject, enforce
from app.gemini import ProviderRejected, ProviderUnavailable
from app.generation import AnswerBlocked, Turn
from app.schemas import AnswerOut, QuestionIn

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/workspaces/{workspace_id}/answers", tags=["answers"])


@router.post("")
def answer_question(
    body: QuestionIn, membership: CurrentMembership, subject: LimitSubject, db: Db
) -> AnswerOut:
    enforce(limits.for_answers, subject)
    history = [Turn(turn.question, turn.answer) for turn in body.history]
    try:
        answer = answers.answer(
            db, membership.workspace_id, membership.user_id, body.question, history
        )
    except answers.AccessChanged:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "The documents you can see changed while the answer was written. Ask again.",
        ) from None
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
