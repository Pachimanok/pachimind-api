import os
os.environ.setdefault('VAULT_PATH', '/tmp/pachimind-search-test-unused')
import unittest
from datetime import datetime
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.core.vault_index import VaultIndex, make_excerpt, vault_index, _in_date_range
from app.middleware.auth import get_scope
from app.models.filters import NoteFilters
from app.models.note import NoteModel, NoteMetadata
from app.routers.search import router


def note(id, title, content=None, **meta):
    content = title if content is None else content
    return NoteModel(id=id, title=title, path=f'06 Reuniones/{id}.md', metadata=NoteMetadata(**meta),
                     content=content, content_text=content, wikilinks=[], last_modified=datetime.now())


def index(*notes):
    idx = VaultIndex()
    idx._notes = {n.id: n for n in notes}
    return idx


class RankingTests(unittest.TestCase):
    def setUp(self):
        filler = 'texto de relleno sin relacion. ' * 30
        self.idx = index(
            note('a', 'Reunión con Andrés', 'Andrés habló del presupuesto de TotalView.', fecha='2026-11-10', estado='activo'),
            note('b', 'Notas sueltas', filler + 'al final se nombra a andres una vez.', fecha='2026-01-05'),
            note('c', 'Presupuesto 2027', 'Cifras del presupuesto anual.', fecha='2026-12-01'),
            note('d', 'Otra cosa', 'Nada que ver con la búsqueda.'),
        )

    def test_accents_and_case_are_ignored(self):
        ids = [n.id for n, _ in self.idx.search('ANDRES', NoteFilters())]
        self.assertEqual(ids, ['a', 'b'])
        ids = [n.id for n, _ in self.idx.search('andrés', NoteFilters())]
        self.assertEqual(ids, ['a', 'b'])

    def test_scores_rank_instead_of_all_being_one(self):
        ranked = self.idx.search('andres presupuesto', NoteFilters())
        self.assertEqual(ranked[0][0].id, 'a')
        self.assertEqual(ranked[0][1], 1.0)
        self.assertTrue(all(score < 1.0 for _, score in ranked[1:]))
        self.assertNotIn('d', [n.id for n, _ in ranked])

    def test_prefix_and_typo_matches(self):
        self.assertIn('c', [n.id for n, _ in self.idx.search('presupu', NoteFilters())])
        self.assertIn('c', [n.id for n, _ in self.idx.search('presupuseto', NoteFilters())])

    def test_no_terms_returns_nothing(self):
        self.assertEqual(self.idx.search('?', NoteFilters()), [])

    def test_date_filters(self):
        ids = [n.id for n, _ in self.idx.search('presupuesto', NoteFilters(desde='2026-11-15'))]
        self.assertEqual(ids, ['c'])
        ids = [n.id for n, _ in self.idx.search('andres', NoteFilters(hasta='2026-06-30'))]
        self.assertEqual(ids, ['b'])

    def test_partial_dates(self):
        self.assertTrue(_in_date_range('2026-03', '2026-03-15', None))
        self.assertTrue(_in_date_range('2026', None, '2026-01-01'))
        self.assertFalse(_in_date_range('2025-12', '2026-01-01', None))
        self.assertFalse(_in_date_range(None, '2026-01-01', None))
        self.assertFalse(_in_date_range('pronto', '2026-01-01', None))

    def test_cache_follows_note_changes(self):
        self.assertEqual(self.idx.search('zanahoria', NoteFilters()), [])
        self.idx._notes['d'] = note('d', 'Otra cosa', 'Ahora habla de zanahoria.')
        self.assertEqual([n.id for n, _ in self.idx.search('zanahoria', NoteFilters())], ['d'])


class ExcerptTests(unittest.TestCase):
    def test_excerpt_is_around_the_match(self):
        text = 'inicio ' * 100 + 'Se decidió el presupuesto de Andrés. ' + 'final ' * 100
        excerpt = make_excerpt(text, 'andres')
        self.assertIn('Andrés', excerpt)
        self.assertTrue(excerpt.startswith('...'))
        self.assertTrue(excerpt.endswith('...'))
        self.assertLessEqual(len(excerpt), 310)

    def test_short_text_is_kept_whole(self):
        self.assertEqual(make_excerpt('Texto corto', 'nada'), 'Texto corto')

    def test_no_match_falls_back_to_start(self):
        self.assertTrue(make_excerpt('abc ' * 200, 'zzz').startswith('abc abc'))


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.saved = vault_index._notes
        vault_index._notes = {n.id: n for n in [
            note('m1', 'Sprint TotalView', 'Revisión del sprint de TotalView.', tipo='reunion', fecha='2026-12-11',
                 estado='activo', proyectos=['[[TotalView]]'], personas=['[[Andrés Pérez]]']),
            note('m2', 'Sprint interno', 'Sprint de otra cosa.', tipo='reunion', fecha='2026-10-01'),
            note('m3', 'Sprint privado', 'Sprint secreto.', tipo='reunion', sensibilidad='privado'),
        ] + [note(f'x{i}', f'Sprint extra {i}', 'Sprint.', tipo='nota') for i in range(5)]}
        app = FastAPI(); app.include_router(router)
        app.dependency_overrides[get_scope] = lambda: 'ai_context'
        self.c = TestClient(app)

    def tearDown(self):
        vault_index._notes = self.saved

    def test_total_is_real_and_pages(self):
        body = self.c.get('/search', params={'q': 'sprint', 'limit': 2}).json()
        self.assertEqual(body['total'], 7)
        self.assertEqual(len(body['results']), 2)
        page2 = self.c.get('/search', params={'q': 'sprint', 'limit': 2, 'offset': 2}).json()
        self.assertEqual(page2['offset'], 2)
        self.assertFalse({r['id'] for r in body['results']} & {r['id'] for r in page2['results']})

    def test_hidden_notes_do_not_count(self):
        ids = [r['id'] for r in self.c.get('/search', params={'q': 'sprint', 'limit': 50}).json()['results']]
        self.assertNotIn('m3', ids)

    def test_filters_and_new_fields(self):
        body = self.c.get('/search', params={'q': 'sprint', 'proyecto': 'totalview', 'persona': 'andrés',
                                             'desde': '2026-12-01', 'tipo': 'reunion'}).json()
        self.assertEqual([r['id'] for r in body['results']], ['m1'])
        self.assertEqual(body['results'][0]['fecha'], '2026-12-11')
        self.assertEqual(body['results'][0]['estado'], 'activo')

    def test_bad_date_is_rejected(self):
        self.assertEqual(self.c.get('/search', params={'q': 'sprint', 'desde': '11/12/2026'}).status_code, 422)


if __name__ == '__main__':
    unittest.main()
