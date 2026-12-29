"""
ARQUIVO: catalogo local de exercicios do MuscleWiki — scrape + busca fuzzy.

POR QUE ELE EXISTE:
- Toda vez que um exercicio novo entra num treino da Curva (public_workouts), o
  coach precisa achar a pagina certa no musclewiki.com e colar a URL a mao em
  PublicWorkoutMovement.reference_url — hoje isso e 100% busca manual no site.
- Este modulo mantem uma copia local (MuscleWikiExercise, knowledge/models.py) do
  catalogo publico do MuscleWiki e oferece busca fuzzy por nome, pra sugerir os
  candidatos mais provaveis em vez de abrir o site a cada vez.
- Fica em knowledge (nao em public_workouts) pela mesma razao do
  WodMovementLearnedAlias: e vocabulario universal de exercicio, nao dado de
  negocio de uma box nem do corredor Curva especificamente.

O QUE ESTE ARQUIVO FAZ:
1. MAIN_MUSCLE_GROUPS — lista fixa de categorias do MuscleWiki usadas no scrape
   (grupos musculares principais; evita as ~35 subdivisoes finas/redundantes do
   site, que custariam muito mais requests por poucos exercicios unicos a mais).
2. iter_catalog_pages() — gera (muscle_group, page_number, html) por pagina,
   com delay educado entre requests; para isoladamente numa pagina com erro
   de rede, sem abortar o scrape inteiro.
3. parse_listing_page(html) — extrai (slug, name, name_alternative, url) de
   uma pagina de listagem já carregada.
4. fuzzy_match_candidates(query, limit=3) — traduz termos PT->EN conhecidos
   (knowledge.pt_exercise_terms) e busca fuzzy (rapidfuzz) contra name +
   name_alternative de todo MuscleWikiExercise salvo.

PONTOS CRITICOS:
- So le paginas publicas de listagem (/exercises/<musculo>/<pagina>) e o href
  de detalhe (/exercise/<slug>) que elas contem — NUNCA /api/ ou /api-next/,
  que o robots.txt do musclewiki.com explicitamente proibe pra crawler.
- O HTML embute os dados do exercicio como JSON escapado dentro de um payload
  de streaming do Next.js (React Server Components) — não é JSON valido
  isolado, por isso o parsing aqui e por regex tolerante (ancorado no href
  confiavel `/exercise/<slug>`, nunca em heuristica sobre o texto renderizado).
- NUNCA preenche PublicWorkoutMovement.reference_url automaticamente — so
  devolve candidatos para revisao humana no admin (ver public_workouts/admin.py).
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

import requests
from django.utils import timezone

logger = logging.getLogger(__name__)

_BASE_URL = 'https://musclewiki.com'
_USER_AGENT = 'OctoboxMuscleWikiCatalogBot/1.0 (+https://musclewiki.com/robots.txt compliant; one-off catalog sync)'
_TIMEOUT_SECONDS = 20
_DEFAULT_DELAY_SECONDS = 1.0

# Grupos musculares principais do MuscleWiki — deliberadamente sem as ~35
# subdivisoes finas (ex.: upper-pectoralis, long-head-bicep, traps-middle):
# elas repetem majoritariamente os mesmos exercicios dos grupos principais,
# por um custo de requests muito maior. Ver docs da decisao de scrape.
MAIN_MUSCLE_GROUPS: tuple[str, ...] = (
    'chest',
    'lats',
    'shoulders',
    'biceps',
    'triceps',
    'forearms',
    'abdominals',
    'obliques',
    'lowerback',
    'quads',
    'hamstrings',
    'glutes',
    'calves',
    'traps',
)

_HREF_SLUG_RE = re.compile(r'href="/exercise/([a-z0-9-]+)(?:\?[^"]*)?"')
_NAME_RE = re.compile(r'\\"name\\":\\"([^\\]+)\\"')
_NAME_ALTERNATIVE_RE = re.compile(r'\\"name_alternative\\":\\"([^\\]*)\\"')
_MAX_PAGE_RE_TEMPLATE = r'href="/exercises/{muscle_group}/([0-9]+)"'
_LOOKBACK_WINDOW_CHARS = 800


@dataclass(slots=True)
class ScrapedExercise:
    slug: str
    name: str
    name_alternative: str
    url: str


def _fetch(path: str) -> str | None:
    try:
        response = requests.get(
            f'{_BASE_URL}{path}',
            headers={'User-Agent': _USER_AGENT},
            timeout=_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return response.text
    except requests.RequestException as exc:
        logger.warning('musclewiki_catalog_fetch_failed path=%s error_type=%s', path, type(exc).__name__)
        return None


def _max_page_number(html: str, muscle_group: str) -> int:
    pattern = re.compile(_MAX_PAGE_RE_TEMPLATE.format(muscle_group=re.escape(muscle_group)))
    pages = [int(n) for n in pattern.findall(html)]
    return max(pages, default=1)


def parse_listing_page(html: str) -> list[ScrapedExercise]:
    """Extrai exercicios de uma pagina de listagem ja carregada.

    Ancora em `href="/exercise/<slug>"` (confiavel, simples) e busca pra tras,
    numa janela curta, o campo "name"/"name_alternative" mais proximo no
    payload de streaming — ver docstring do modulo sobre o formato do HTML.
    """
    slugs = list(dict.fromkeys(_HREF_SLUG_RE.findall(html)))
    results = []
    for slug in slugs:
        marker = f'\\"slug\\":\\"{slug}\\"'
        pos = html.find(marker)
        if pos == -1:
            continue
        window = html[max(0, pos - _LOOKBACK_WINDOW_CHARS):pos]
        names = _NAME_RE.findall(window)
        if not names:
            continue
        alternatives = _NAME_ALTERNATIVE_RE.findall(window)
        results.append(ScrapedExercise(
            slug=slug,
            name=names[-1],
            name_alternative=alternatives[-1] if alternatives else '',
            url=f'{_BASE_URL}/exercise/{slug}',
        ))
    return results


def iter_catalog_pages(
    *,
    muscle_groups: tuple[str, ...] = MAIN_MUSCLE_GROUPS,
    delay_seconds: float = _DEFAULT_DELAY_SECONDS,
):
    """Gera (muscle_group, page_number, exercises) pagina por pagina.

    Uma pagina que falhar (rede, 4xx/5xx) e pulada e logada — nunca aborta o
    scrape inteiro por um request isolado.
    """
    for muscle_group in muscle_groups:
        first_html = _fetch(f'/exercises/{muscle_group}')
        if first_html is None:
            continue
        yield muscle_group, 1, parse_listing_page(first_html)

        total_pages = _max_page_number(first_html, muscle_group)
        for page_number in range(2, total_pages + 1):
            time.sleep(delay_seconds)
            html = _fetch(f'/exercises/{muscle_group}/{page_number}')
            if html is None:
                continue
            yield muscle_group, page_number, parse_listing_page(html)


def fuzzy_match_candidates(query: str, *, limit: int = 3) -> list[dict]:
    """Top `limit` candidatos do catalogo local mais parecidos com `query`.

    Busca por rapidfuzz contra name + name_alternative; nunca lanca excecao
    (cai pra lista vazia se o catalogo estiver vazio ou rapidfuzz indisponivel).
    Nunca decide nada por conta propria — so leitura, pra exibir sugestao.

    Usa `process.extract` (C++ vetorizado) em vez de chamar o scorer num loop
    Python — com ~1800 exercicios, um loop ingenuo leva segundos (inviavel
    numa listagem do admin); isso leva milissegundos.
    """
    from rapidfuzz import fuzz, process

    from knowledge.models import MuscleWikiExercise
    from knowledge.pt_exercise_terms import translate_pt_terms

    query = (query or '').strip()
    if not query:
        return []
    query = translate_pt_terms(query) or query

    exercises = list(MuscleWikiExercise.objects.all())
    if not exercises:
        return []

    choices: list[str] = []
    owners: list[MuscleWikiExercise] = []
    for exercise in exercises:
        choices.append(exercise.name)
        owners.append(exercise)
        for alternative in (exercise.name_alternative or '').split(','):
            alternative = alternative.strip()
            if alternative:
                choices.append(alternative)
                owners.append(exercise)

    best_score_by_pk: dict[int, float] = {}
    best_exercise_by_pk: dict[int, MuscleWikiExercise] = {}
    for _text, score, index in process.extract(query, choices, scorer=fuzz.WRatio, limit=len(choices)):
        if score <= 0:
            continue
        exercise = owners[index]
        if score > best_score_by_pk.get(exercise.pk, -1):
            best_score_by_pk[exercise.pk] = score
            best_exercise_by_pk[exercise.pk] = exercise

    ranked = sorted(best_score_by_pk.items(), key=lambda pair: pair[1], reverse=True)[:limit]
    return [
        {'name': best_exercise_by_pk[pk].name, 'url': best_exercise_by_pk[pk].url, 'score': round(score, 1)}
        for pk, score in ranked
    ]


def save_scraped_exercises(exercises: list[ScrapedExercise], *, muscle_group: str) -> tuple[int, int]:
    """Upsert por slug; acumula muscle_groups (uniao) em vez de sobrescrever."""
    from knowledge.models import MuscleWikiExercise

    created, updated = 0, 0
    now = timezone.now()
    for scraped in exercises:
        existing = MuscleWikiExercise.objects.filter(slug=scraped.slug).first()
        if existing is None:
            MuscleWikiExercise.objects.create(
                slug=scraped.slug,
                name=scraped.name,
                name_alternative=scraped.name_alternative,
                url=scraped.url,
                muscle_groups=[muscle_group],
                last_scraped_at=now,
            )
            created += 1
            continue

        muscle_groups = existing.muscle_groups or []
        if muscle_group not in muscle_groups:
            muscle_groups = [*muscle_groups, muscle_group]
        existing.name = scraped.name
        existing.name_alternative = scraped.name_alternative or existing.name_alternative
        existing.url = scraped.url
        existing.muscle_groups = muscle_groups
        existing.last_scraped_at = now
        existing.save(update_fields=[
            'name', 'name_alternative', 'url', 'muscle_groups', 'last_scraped_at', 'updated_at',
        ])
        updated += 1
    return created, updated


__all__ = [
    'MAIN_MUSCLE_GROUPS',
    'ScrapedExercise',
    'fuzzy_match_candidates',
    'iter_catalog_pages',
    'parse_listing_page',
    'save_scraped_exercises',
]
