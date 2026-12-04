"""
COMANDO: scrape_musclewiki_catalog

POR QUE EXISTE:
- Semeia/atualiza MuscleWikiExercise a partir do catalogo publico do
  musclewiki.com, pra knowledge.musclewiki_catalog.fuzzy_match_candidates ter
  o que buscar — sem isso, a sugestao de link no admin de PublicWorkoutMovement
  nao tem candidato nenhum.

USO:
    python manage.py scrape_musclewiki_catalog
    python manage.py scrape_musclewiki_catalog --dry-run
    python manage.py scrape_musclewiki_catalog --muscle-groups chest,biceps
    python manage.py scrape_musclewiki_catalog --delay 1.5

PONTOS CRITICOS:
- So acessa paginas publicas de listagem do musclewiki.com, respeitando o
  robots.txt do site (Disallow so cobre /api/, /auth/, etc. — nunca as
  paginas de /exercises e /exercise lidas aqui). Delay padrao de 1s entre
  requests de paginacao.
- Idempotente via update_or_create por slug (knowledge.musclewiki_catalog.
  save_scraped_exercises) — rodar de novo so atualiza nome/URL/muscle_groups,
  nunca duplica.
- Uma pagina que falhar (rede, 4xx/5xx) e pulada e logada; o comando segue
  pro resto do catalogo em vez de abortar tudo.
- Varre so MAIN_MUSCLE_GROUPS (grupos principais) por padrao — as ~35
  subdivisoes finas do site (ex.: upper-pectoralis) ficam de fora de
  proposito, ver docstring de knowledge/musclewiki_catalog.py.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from knowledge.musclewiki_catalog import MAIN_MUSCLE_GROUPS, iter_catalog_pages, save_scraped_exercises


class Command(BaseCommand):
    help = 'Sincroniza o catalogo local de exercicios a partir do musclewiki.com (vocabulario universal, schema public).'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Varre e imprime sem salvar no banco.')
        parser.add_argument(
            '--muscle-groups', default='',
            help='Lista separada por virgula de grupos musculares (default: os principais, ver MAIN_MUSCLE_GROUPS).',
        )
        parser.add_argument('--delay', type=float, default=1.0, help='Segundos de espera entre requests de paginacao.')

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        delay = options['delay']
        muscle_groups = (
            tuple(g.strip() for g in options['muscle_groups'].split(',') if g.strip())
            or MAIN_MUSCLE_GROUPS
        )

        self.stdout.write(f'Varrendo {len(muscle_groups)} grupo(s) muscular(es): {", ".join(muscle_groups)}')

        total_created, total_updated, total_pages, seen_slugs = 0, 0, 0, set()
        for muscle_group, page_number, exercises in iter_catalog_pages(
            muscle_groups=muscle_groups, delay_seconds=delay,
        ):
            total_pages += 1
            seen_slugs.update(exercise.slug for exercise in exercises)
            if dry_run:
                for exercise in exercises:
                    self.stdout.write(f'  [{muscle_group} p{page_number}] {exercise.slug} — {exercise.name}')
                continue
            created, updated = save_scraped_exercises(exercises, muscle_group=muscle_group)
            total_created += created
            total_updated += updated

        if dry_run:
            self.stdout.write(self.style.WARNING(
                f'\nDRY RUN — {total_pages} pagina(s) lida(s), {len(seen_slugs)} exercicio(s) unico(s) encontrados, nada salvo.'
            ))
            return

        self.stdout.write(self.style.SUCCESS(
            f'MuscleWikiExercise: {total_created} criados, {total_updated} atualizados '
            f'({total_pages} pagina(s) lida(s)).'
        ))
