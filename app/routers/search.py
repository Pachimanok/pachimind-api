from fastapi import APIRouter, Depends, Query
from app.core.vault_index import make_excerpt, vault_index
from app.middleware.auth import get_scope
from app.middleware.permissions import is_visible
from app.models.filters import NoteFilters
from app.models.responses import SearchResponse, SearchResult

router = APIRouter(prefix="/search", tags=["búsqueda"])

DATE = r"^\d{4}-\d{2}-\d{2}$"


@router.get("", response_model=SearchResponse)
def search(
    q: str = Query(..., min_length=2),
    area: str | None = None,
    tipo: str | None = None,
    estado: str | None = None,
    sensibilidad: str | None = None,
    proyecto: str | None = None,
    persona: str | None = None,
    desde: str | None = Query(None, pattern=DATE, description="Fecha mínima (YYYY-MM-DD) según la propiedad fecha"),
    hasta: str | None = Query(None, pattern=DATE, description="Fecha máxima (YYYY-MM-DD) según la propiedad fecha"),
    include_content: bool = False,
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0),
    scope: str = Depends(get_scope),
):
    filters = NoteFilters(area=area, tipo=tipo, estado=estado, sensibilidad=sensibilidad,
                          proyecto=proyecto, persona=persona, desde=desde, hasta=hasta)
    visible = [(note, score) for note, score in vault_index.search(q, filters, limit=None)
               if is_visible(note, scope)]

    results = [
        SearchResult(
            id=note.id,
            title=note.title,
            type=note.metadata.tipo,
            area=note.metadata.area,
            excerpt=make_excerpt(note.content_text, q),
            path=note.path,
            score=round(score, 2),
            fecha=note.metadata.fecha,
            estado=note.metadata.estado,
        )
        for note, score in visible[offset:offset + limit]
    ]
    return SearchResponse(query=q, total=len(visible), offset=offset, results=results)
