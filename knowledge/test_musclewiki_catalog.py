"""
ARQUIVO: testes de knowledge/musclewiki_catalog.py.

POR QUE ELE EXISTE:
- parse_listing_page depende de um formato de HTML bem especifico (payload
  de streaming do Next.js, com JSON escapado) — vale fixar esse contrato com
  um fixture minimo, pra uma mudanca futura no site quebrar o teste antes de
  quebrar a sugestao em produção silenciosamente.
"""

from django.test import TestCase
from django.utils import timezone

from knowledge.models import MuscleWikiExercise
from knowledge.musclewiki_catalog import (
    fuzzy_match_candidates,
    parse_listing_page,
    save_scraped_exercises,
)


def _fixture_html(*, slug, name, name_alternative=''):
    return (
        f'<a href="/exercise/{slug}">irrelevant markup</a>'
        f'\\"name\\":\\"{name}\\",\\"name_en_us\\":\\"{name}\\",'
        f'\\"name_alternative\\":\\"{name_alternative}\\",\\"alternative_names\\":[],'
        f'\\"slug\\":\\"{slug}\\"'
    )


class ParseListingPageTests(TestCase):
    def test_extracts_name_and_slug_anchored_on_exercise_href(self):
        html = _fixture_html(slug='barbell-bench-press', name='Barbell Bench Press', name_alternative='Chest Press, Bench')

        results = parse_listing_page(html)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].slug, 'barbell-bench-press')
        self.assertEqual(results[0].name, 'Barbell Bench Press')
        self.assertEqual(results[0].name_alternative, 'Chest Press, Bench')
        self.assertEqual(results[0].url, 'https://musclewiki.com/exercise/barbell-bench-press')

    def test_ignores_hrefs_without_a_matching_slug_marker(self):
        html = '<a href="/exercise/some-slug">no JSON payload for this one</a>'

        results = parse_listing_page(html)

        self.assertEqual(results, [])

    def test_combines_multiple_exercises_on_one_page(self):
        html = _fixture_html(slug='push-up', name='Push Up') + _fixture_html(slug='barbell-curl', name='Barbell Curl')

        results = parse_listing_page(html)

        self.assertEqual({r.slug for r in results}, {'push-up', 'barbell-curl'})


class SaveScrapedExercisesTests(TestCase):
    def test_creates_new_exercise_with_muscle_group(self):
        [scraped] = parse_listing_page(_fixture_html(slug='barbell-curl', name='Barbell Curl'))

        created, updated = save_scraped_exercises([scraped], muscle_group='biceps')

        self.assertEqual((created, updated), (1, 0))
        exercise = MuscleWikiExercise.objects.get(slug='barbell-curl')
        self.assertEqual(exercise.muscle_groups, ['biceps'])

    def test_second_muscle_group_is_added_not_overwritten(self):
        MuscleWikiExercise.objects.create(
            slug='barbell-curl', name='Barbell Curl', url='https://musclewiki.com/exercise/barbell-curl',
            muscle_groups=['biceps'], last_scraped_at=timezone.now(),
        )
        [scraped] = parse_listing_page(_fixture_html(slug='barbell-curl', name='Barbell Curl'))

        created, updated = save_scraped_exercises([scraped], muscle_group='forearms')

        self.assertEqual((created, updated), (0, 1))
        exercise = MuscleWikiExercise.objects.get(slug='barbell-curl')
        self.assertEqual(exercise.muscle_groups, ['biceps', 'forearms'])


class FuzzyMatchCandidatesTests(TestCase):
    def setUp(self):
        MuscleWikiExercise.objects.create(
            slug='barbell-bench-press', name='Barbell Bench Press',
            url='https://musclewiki.com/exercise/barbell-bench-press',
            muscle_groups=['chest'], last_scraped_at=timezone.now(),
        )
        MuscleWikiExercise.objects.create(
            slug='dumbbell-curl', name='Dumbbell Curl',
            url='https://musclewiki.com/exercise/dumbbell-curl',
            muscle_groups=['biceps'], last_scraped_at=timezone.now(),
        )

    def test_returns_best_match_first(self):
        candidates = fuzzy_match_candidates('Supino reto com barra (Bench Press)', limit=3)

        self.assertTrue(candidates)
        self.assertEqual(candidates[0]['name'], 'Barbell Bench Press')

    def test_respects_limit(self):
        candidates = fuzzy_match_candidates('Bench Press', limit=1)

        self.assertEqual(len(candidates), 1)

    def test_empty_query_returns_no_candidates(self):
        self.assertEqual(fuzzy_match_candidates(''), [])

    def test_empty_catalog_returns_no_candidates(self):
        MuscleWikiExercise.objects.all().delete()

        self.assertEqual(fuzzy_match_candidates('Bench Press'), [])
