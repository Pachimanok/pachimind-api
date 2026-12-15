import logging
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path

from rapidfuzz import fuzz

from app.core.vault_parser import parse_note
from app.models.note import NoteModel
from app.models.filters import NoteFilters

logger = logging.getLogger(__name__)

# Carpetas excluidas del índice (relativas al vault root)
EXCLUDED_PREFIXES = (
    "10 Sensible",
    ".obsidian",
    ".claude",
    "99 Adjuntos",
    ".trash",
)


_WORD = re.compile(r"\w+")


def fold(text: str) -> str:
    """Minúsculas y sin tildes, conservando una letra por carácter (mismas posiciones)."""
    out = []
    for ch in text:
        base = unicodedata.normalize("NFKD", ch)
        base = "".join(c for c in base if not unicodedata.combining(c)).lower()
        out.append(base[:1] if base else ch)
    return "".join(out)


def tokenize(text: str) -> list[str]:
    return _WORD.findall(fold(text))


def query_terms(query: str) -> list[str]:
    seen = []
    for token in tokenize(query):
        if len(token) >= 2 and token not in seen:
            seen.append(token)
    return seen


def _expand_term(term: str, vocab: set[str]) -> list[tuple[str, float]]:
    """El término exacto pesa 1; palabras que empiezan con él, 0.6; con un error de tipeo, 0.4."""
    variants = [(term, 1.0)] if term in vocab else []
    if len(term) >= 3:
        variants += [(w, 0.6) for w in vocab if w != term and w.startswith(term)]
    if not variants and len(term) >= 5:
        variants += [(w, 0.4) for w in vocab
                     if abs(len(w) - len(term)) <= 2 and fuzz.ratio(term, w) >= 85]
    return variants


def make_excerpt(text: str, query: str, width: int = 300) -> str:
    """Fragmento de ~width caracteres alrededor de la primera coincidencia de la búsqueda."""
    if len(text) <= width:
        return text
    folded = fold(text)
    positions = []
    phrase = fold(query).strip()
    if phrase and phrase in folded:
        positions.append(folded.index(phrase))
    else:
        for term in query_terms(query):
            match = re.search(r"\b" + re.escape(term), folded)
            if match:
                positions.append(match.start())
    if not positions:
        return text[:width].rstrip() + "..."
    start = max(0, min(positions) - width // 3)
    if start:
        space = text.find(" ", start)
        if 0 <= space - start < 30:
            start = space + 1
    end = min(len(text), start + width)
    piece = text[start:end].strip()
    return ("..." if start else "") + piece + ("..." if end < len(text) else "")


def _in_date_range(fecha: str | None, desde: str | None, hasta: str | None) -> bool:
    """Compara metadata.fecha (YYYY, YYYY-MM o YYYY-MM-DD) con un rango de días. Sin fecha no entra."""
    if not fecha:
        return False
    value = str(fecha)[:10]
    if not re.match(r"^\d{4}(-\d{2}){0,2}$", value):
        return False
    start = (value + "-01-01")[:10] if len(value) == 4 else (value + "-01")[:10]
    end = (value + "-12-31")[:10] if len(value) == 4 else (value + "-31")[:10]
    if desde and end < desde:
        return False
    if hasta and start > hasta:
        return False
    return True


class VaultIndex:
    def __init__(self):
        self._notes: dict[str, NoteModel] = {}
        self._token_cache: dict[str, tuple] = {}
        self._vault_root: Path | None = None

    def build(self, vault_root: Path) -> None:
        vault_root = vault_root.resolve()
        self._vault_root = vault_root
        self._notes.clear()
        self._token_cache.clear()
        count = 0
        for md_file in vault_root.rglob("*.md"):
            if self._is_excluded(md_file, vault_root):
                continue
            note = parse_note(md_file, vault_root)
            if note:
                self._notes[note.id] = note
                count += 1
        logger.info(f"Índice construido: {count} notas")

    def rebuild_file(self, file_path: Path) -> None:
        file_path = file_path.resolve()
        if self._vault_root is None:
            return
        if self._is_excluded(file_path, self._vault_root):
            return
        note = parse_note(file_path, self._vault_root)
        if note:
            self._notes[note.id] = note
        else:
            self.remove_file(file_path)

    def remove_file(self, file_path: Path) -> None:
        file_path = file_path.resolve()
        if self._vault_root is None:
            return
        from app.core.id_utils import path_to_id
        relative = str(file_path.relative_to(self._vault_root))
        note_id = path_to_id(relative)
        self._notes.pop(note_id, None)
        self._token_cache.pop(note_id, None)

    def get(self, note_id: str) -> NoteModel | None:
        return self._notes.get(note_id)

    def all(self) -> list[NoteModel]:
        return list(self._notes.values())

    def filter(self, filters: NoteFilters) -> list[NoteModel]:
        results = list(self._notes.values())

        if filters.area:
            results = [n for n in results if n.metadata.area == filters.area]
        if filters.tipo:
            results = [n for n in results if n.metadata.tipo == filters.tipo]
        if filters.estado:
            results = [n for n in results if n.metadata.estado == filters.estado]
        if filters.sensibilidad:
            results = [n for n in results if n.metadata.sensibilidad == filters.sensibilidad]
        if filters.cliente:
            results = [n for n in results if n.metadata.cliente == filters.cliente]
        if filters.organizacion:
            results = [n for n in results if n.metadata.organizacion == filters.organizacion]
        if filters.persona:
            results = [n for n in results
                       if any(filters.persona.lower() in p.lower()
                              for p in n.metadata.personas)]
        if filters.proyecto:
            results = [n for n in results
                       if any(filters.proyecto.lower() in p.lower()
                              for p in n.metadata.proyectos)]
        if filters.marca:
            results = [n for n in results if n.metadata.marca == filters.marca]
        if filters.tag:
            results = [n for n in results if filters.tag in n.metadata.tags]
        if filters.revisado is not None:
            results = [n for n in results if n.metadata.revisado == filters.revisado]
        if filters.prioridad:
            results = [n for n in results if n.metadata.prioridad == filters.prioridad]
        if filters.desde or filters.hasta:
            results = [n for n in results if _in_date_range(n.metadata.fecha, filters.desde, filters.hasta)]

        return results

    def search(self, query: str, filters: NoteFilters, limit: int | None = 20) -> list[tuple[NoteModel, float]]:
        """Busca por términos sin distinguir tildes ni mayúsculas y ordena por relevancia.

        Puntaje tipo BM25 por término, con más peso en el título, coincidencias por prefijo
        o con errores de tipeo con menos peso, y un bonus si aparece la frase entera.
        Devuelve (nota, puntaje 0..1) relativo al mejor resultado.
        """
        terms = query_terms(query)
        if not terms:
            return []
        candidates = self.filter(filters)
        docs = [(note, self._tokens(note)) for note in candidates]
        if not docs:
            return []
        avg_len = sum(t[2] for _, t in docs) / len(docs) or 1.0
        vocab = set()
        for _, (title_c, body_c, _) in docs:
            vocab.update(title_c)
            vocab.update(body_c)
        expansions = {term: _expand_term(term, vocab) for term in terms}
        doc_freq = Counter()
        for _, (title_c, body_c, _) in docs:
            for term, variants in expansions.items():
                if any(v in title_c or v in body_c for v, _w in variants):
                    doc_freq[term] += 1
        phrase = fold(query).strip()
        n_docs = len(docs)
        scored = []
        for note, (title_c, body_c, length) in docs:
            total = 0.0
            matched = 0
            for term, variants in expansions.items():
                best = 0.0
                for variant, weight in variants:
                    tf = body_c.get(variant, 0) + 3 * title_c.get(variant, 0)
                    if not tf:
                        continue
                    idf = math.log(1 + (n_docs - doc_freq[term] + 0.5) / (doc_freq[term] + 0.5))
                    norm = tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * length / avg_len))
                    best = max(best, weight * idf * norm)
                if best:
                    matched += 1
                    total += best
            if not matched:
                continue
            total *= (matched / len(terms)) ** 2
            if len(terms) > 1 and phrase:
                if phrase in fold(note.title):
                    total *= 1.5
                elif phrase in fold(note.content_text):
                    total *= 1.2
            scored.append((note, total))
        scored.sort(key=lambda x: (-x[1], x[0].title))
        top = scored[0][1] if scored else 1.0
        ranked = [(note, value / top) for note, value in scored]
        return ranked if limit is None else ranked[:limit]

    def _tokens(self, note: NoteModel) -> tuple[Counter, Counter, int]:
        key = (note.id, note.last_modified, len(note.content_text))
        cached = self._token_cache.get(note.id)
        if cached and cached[0] == key:
            return cached[1]
        title_c = Counter(tokenize(note.title))
        body_c = Counter(tokenize(note.content_text))
        value = (title_c, body_c, sum(body_c.values()) + sum(title_c.values()))
        self._token_cache[note.id] = (key, value)
        return value

    def resolve_wikilinks(self, wikilinks: list[str], scope='personal') -> dict[str, str | None]:
        from collections import defaultdict
        from app.core.project_memory import reference, reference_labels
        from app.middleware.permissions import is_visible
        names = defaultdict(set)
        for n in self._notes.values():
            for label in reference_labels(n):
                names[reference(label)].add(n.id)
        result = {}
        for link in wikilinks:
            candidates = names.get(reference(link), set())
            target = self._notes[next(iter(candidates))] if len(candidates) == 1 else None
            result[link] = target.id if target and is_visible(target, scope) else None
        return result

    def stats(self, notes=None) -> dict:
        notes = list(self._notes.values()) if notes is None else notes
        by_type: dict[str, int] = {}
        by_area: dict[str, int] = {}
        sensitive = 0
        ai_indexable = 0
        to_review = 0

        for n in notes:
            if n.metadata.tipo:
                by_type[n.metadata.tipo] = by_type.get(n.metadata.tipo, 0) + 1
            if n.metadata.area:
                by_area[n.metadata.area] = by_area.get(n.metadata.area, 0) + 1
            if n.metadata.sensibilidad in ("sensible", "secreto", "privado"):
                sensitive += 1
            if n.metadata.ia_indexar and n.metadata.ia_permiso == "allow":
                ai_indexable += 1
            if not n.metadata.revisado:
                to_review += 1

        return {
            "total_notes": len(notes),
            "by_type": by_type,
            "by_area": by_area,
            "sensitive_notes": sensitive,
            "ai_indexable_notes": ai_indexable,
            "notes_to_review": to_review,
        }

    @property
    def connected(self) -> bool:
        return self._vault_root is not None and self._vault_root.exists()

    @staticmethod
    def _is_excluded(file_path: Path, vault_root: Path) -> bool:
        try:
            relative = str(file_path.resolve().relative_to(vault_root.resolve()))
        except ValueError:
            return True
        from app.middleware.permissions import is_reserved_path
        return is_reserved_path(relative) or any(relative.startswith(prefix) for prefix in EXCLUDED_PREFIXES)


vault_index = VaultIndex()
