from sqladmin import Admin
from dictapp.db import engine
from dictapp.admin import EntryAdmin
from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from dictapp.db import get_session
from dictapp.repo import get_entry_by_id, search_entries
from dictapp.repo import find_dictionary_hits_for_text
from dictapp.schemas import EntryOut, SearchResponse
from dictapp.schemas import AIAnalyzeRequest, AIAnalyzeResponse, AIDictionaryHit
from dictapp.ai_limits import limit_ai_request
from dictapp.ai_service import analyze_with_ai
from dictapp.ai_service import translate_ru_to_cn_with_ai
from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from dictapp.schemas import AITranslateRuToCnRequest, AITranslateRuToCnResponse
from dictapp.repo import get_effective_pinyin
from dictapp.presentation import present_entry
from dictapp.diagnostics import RequestDiagnosticsMiddleware
from dictapp.segment_api import router as segment_router

app = FastAPI(
    title="Chinese-Russian Dictionary MVP",
)
app.add_middleware(RequestDiagnosticsMiddleware)
app.include_router(segment_router)


app.mount("/static", StaticFiles(directory="src/dictapp/static"), name="static")

templates = Jinja2Templates(directory="src/dictapp/templates")
admin = Admin(app, engine)
admin.add_view(EntryAdmin)


@app.get("/api/health")
async def api_health():
    # Liveness only: this does not test PostgreSQL, dictionary queries or AI.
    return {"status": "ok"}

@app.get("/api/search", response_model=SearchResponse)
async def api_search(
    q: str = Query(..., min_length=1, description="Search query"),
    limit: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
):
    q_clean = " ".join((q or "").strip().split())

    if not q_clean:
        results = []
    else:
        results = await search_entries(session, q=q_clean, limit=limit)

        results = [present_entry(entry) for entry in results]

    return SearchResponse(q=q_clean, count=len(results), results=results)


@app.get("/api/entry/{entry_id}", response_model=EntryOut)
async def api_entry(
    entry_id: int,
    session: AsyncSession = Depends(get_session),
):
    entry = await get_entry_by_id(session, entry_id=entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    return present_entry(entry)


@app.post("/api/ai/analyze", response_model=AIAnalyzeResponse, dependencies=[Depends(limit_ai_request)])
async def api_ai_analyze(
    payload: AIAnalyzeRequest,
    session: AsyncSession = Depends(get_session),
):
    text = (payload.text or "").strip()

    if not text:
        raise HTTPException(status_code=400, detail="Text is required")

    hits = await find_dictionary_hits_for_text(
        session,
        text=text,
        limit=12,
    )

    analysis_data = await analyze_with_ai(
        text=text,
        dictionary_entries=hits,
    )

    return AIAnalyzeResponse(
        text=text,
        literal=analysis_data["literal"],
        natural=analysis_data["natural"],
        pinyin=analysis_data["pinyin"],
        keywords=analysis_data["keywords"],
        dictionary_hits=[
            AIDictionaryHit(
                hanzi=entry.hanzi,
                pinyin=get_effective_pinyin(entry),
                ru=present_entry(entry).ru,
                pos=entry.pos,
            )
            for entry in hits
        ],
    )


@app.post("/api/ai/translate-ru-to-cn", response_model=AITranslateRuToCnResponse, dependencies=[Depends(limit_ai_request)])
async def api_ai_translate_ru_to_cn(
    payload: AITranslateRuToCnRequest,
):
    text = (payload.text or "").strip()

    if not text:
        raise HTTPException(status_code=400, detail="Text is required")

    result = await translate_ru_to_cn_with_ai(text=text)

    return AITranslateRuToCnResponse(
        text=text,
        translation=result["translation"],
        pinyin=result["pinyin"],
    )

@app.get("/", response_class=HTMLResponse)
async def page_index(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {"request": request},
    )

@app.get("/search", response_class=HTMLResponse)
async def page_search(
    request: Request,
    q: str = Query("", description="Search query"),
    limit: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
):
    q_clean = " ".join((q or "").strip().split())

    if not q_clean:
        results = []
    else:
        results = await search_entries(session, q=q_clean, limit=limit)
        results = [present_entry(entry) for entry in results]

    return templates.TemplateResponse(
        "results.html",
        {
            "request": request,
            "q": q_clean,
            "results": results,
            "count": len(results),
        },
    )

@app.get("/entry/{entry_id}", response_class=HTMLResponse)
async def page_entry(
        request: Request,
        entry_id: int,
        session: AsyncSession = Depends(get_session),
):
    entry = await get_entry_by_id(session, entry_id=entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")

    return templates.TemplateResponse(
        "entry.html",
        {"request": request, "entry": present_entry(entry)},
    )






