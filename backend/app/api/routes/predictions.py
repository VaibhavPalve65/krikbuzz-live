from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_db, require_fan
from app.db.models import Prediction, User
from app.services.prediction_service import (
    DuplicatePredictionError,
    PredictionInningsInactiveError,
    PredictionInningsNotFoundError,
    PredictionMatchNotFoundError,
    PredictionOverStartedError,
    PredictionServiceError,
    create_prediction,
)


router = APIRouter(prefix="/matches")


class PredictionRequest(BaseModel):
    innings: int = Field(ge=1)
    over: int = Field(ge=0)
    bucket: Literal["0-5", "6-10", "11+"]


class PredictionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    match_id: str
    innings_number: int
    over_number: int
    bucket: str
    points: int
    created_at: datetime
    scored_at: datetime | None


@router.post(
    "/{match_id}/predictions",
    response_model=PredictionResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_prediction(
    match_id: str,
    payload: PredictionRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(require_fan),
) -> Prediction:
    try:
        prediction = create_prediction(
            session,
            user=current_user,
            match_id=match_id,
            innings_number=payload.innings,
            over_number=payload.over,
            bucket=payload.bucket,
        )
        session.commit()
        session.refresh(prediction)
        return prediction
    except DuplicatePredictionError as error:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from error
    except PredictionOverStartedError as error:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from error
    except PredictionMatchNotFoundError as error:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(error)) from error
    except PredictionInningsNotFoundError as error:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(error)) from error
    except PredictionInningsInactiveError as error:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from error
    except PredictionServiceError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(status_code=409, detail="prediction already exists") from error
