"""POST /api/segment: cut Chinese text into words for the tappable cards.

Pure computation: no database, no AI, no per-request network.  The word list is
loaded from a static file on the first call.  The response tokens always add up
to exactly the request text, so the app can rebuild the string and map a tap to
a token without caring about UTF-16 versus code-point offsets.
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from dictapp.segmenter import MAX_TEXT_LENGTH, get_segmenter

router = APIRouter()


class SegmentRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)


class SegmentToken(BaseModel):
    text: str
    is_word: bool
    pinyin: list[str] = Field(default_factory=list)


class SegmentResponse(BaseModel):
    tokens: list[SegmentToken]


@router.post("/api/segment", response_model=SegmentResponse)
def api_segment(payload: SegmentRequest) -> SegmentResponse:
    # A plain ``def``: FastAPI runs it in a worker thread, so loading the word
    # list on the very first call does not block the event loop.
    tokens = get_segmenter().segment(payload.text)
    return SegmentResponse(tokens=[
        SegmentToken(text=t.text, is_word=t.is_word, pinyin=list(t.pinyin))
        for t in tokens
    ])
