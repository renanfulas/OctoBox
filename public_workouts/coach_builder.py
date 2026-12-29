"""Tela do app do treinador para montar o treino de um aluno.

O treinador vê o treino, escreve o que muda, confere cada mudança, desfaz o
que não quiser e publica. Só para staff da Curva; nada daqui chega ao aluno
antes de "Publicar".
"""

from __future__ import annotations

from django.contrib import messages
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View

from . import program_edit_service as service
from .models import PublicWorkoutAccount
from .program_edit import day_heading, exercise_name, has_guided_series, strip_tree
from .services import (
    build_movement_label_lookup,
    flag_movements_against_restrictions,
    get_training_profile,
    list_load_history,
)
from .staff_auth import SESSION_KEY, CurvaStaffLoginRequiredMixin

# Atalhos do campo de pedido: preenchem o texto, o treinador ajusta e envia.
SHORTCUTS = (
    ('Próximo bloco', 'Monte o próximo bloco a partir deste, usando as cargas e a frequência. '
                      'Recomece a contagem de semanas.'),
    ('Deload', 'Transforme em uma semana de deload: menos séries e mais folga no RIR, mesmos exercícios.'),
    ('Destravar platô', 'Ajuste os exercícios que estão em platô ou caindo.'),
    ('Menos dias', 'Reduza para 2 dias na semana, mantendo o que mais importa.'),
)


def _student(account_id: int):
    from student_app.views.public_workout_views import PUBLIC_WORKOUT_LIBRARY

    account = get_object_or_404(PublicWorkoutAccount, pk=account_id)
    subscription = getattr(account, 'subscription', None)
    slug = subscription.plan_slug if subscription else ''
    if not slug:
        raise Http404('Aluno sem assinatura: não há treino para montar.')
    plan = PUBLIC_WORKOUT_LIBRARY.get(slug)
    return account, slug, plan.short_name if plan else account.email


def _last_loads(account_id: int) -> dict[str, str]:
    latest = {}
    for row in list_load_history(account_id=account_id, only_active=True):
        if row['weight_kg'] is not None:
            reps = f' × {row["reps"]}' if row['reps'] else ''
            latest[row['movement_slug']] = f'{row["weight_kg"]:g} kg{reps}'
    return latest


def _day_views(account, tree) -> list[dict]:
    if not tree:
        return []
    payload = strip_tree(tree)
    labels = build_movement_label_lookup(payload)
    loads = _last_loads(account.pk)
    profile = get_training_profile(account_id=account.pk)
    flags = {
        flag['movement_slug']: flag['restriction_tag']
        for flag in flag_movements_against_restrictions(
            payload=payload, physical_restrictions=list(profile.physical_restrictions) if profile else [],
        )
    }
    days = []
    for day in tree.get('days') or []:
        rows = []
        for block in day.get('blocks') or []:
            for movement in block.get('movements') or []:
                slug = movement.get('movement_slug', '')
                changes = movement.get('_changes') or []
                tags = {change['tag'] for change in changes}
                rest = movement.get('rest_seconds')
                rows.append({
                    'name': exercise_name(movement, labels),
                    'reps': movement.get('reps_spec') or 'registro livre',
                    'rir': movement.get('rir_spec') or '',
                    'rest': f'descanso {rest} s' if rest is not None else movement.get('rest_spec') or '',
                    'load': _load_text(movement),
                    'last_load': loads.get(slug, ''),
                    'biset': block.get('group_type') == 'biset',
                    'tag': 'Novo' if 'Novo' in tags else 'Mudou' if tags else '',
                    'changes': changes,
                    'restriction': flags.get(slug, ''),
                    'unguided': bool(changes) and not has_guided_series(movement),
                })
        short, title = day_heading(day)
        days.append({
            'ref': day['_ref'], 'short': short, 'title': title,
            'focus': day.get('focus_description', ''), 'rows': rows,
            'removed': day.get('_removed') or [], 'changes': day.get('_changes') or [],
            'changed': any(row['changes'] for row in rows) or bool(day.get('_removed') or day.get('_changes')),
        })
    return days


def _load_text(movement: dict) -> str:
    value = movement.get('load_value')
    if value is None:
        return ''
    if movement.get('load_type') == 'fixed_kg':
        return f'{value:g} kg'
    if movement.get('load_type') == 'percentage_of_rm':
        return f'{value:g}% de 1RM'
    return ''


def _other_records(records: list[dict], days: list[dict]) -> list[dict]:
    """Mudanças que não aparecem em nenhuma linha: programa, dia removido,
    desfeitas e sem efeito."""
    shown = {
        change['id']
        for day in days
        for change in [*day['removed'], *day['changes'], *(c for row in day['rows'] for c in row['changes'])]
    }
    return [record for record in records if record['id'] not in shown]


class CoachProgramBuilderView(CurvaStaffLoginRequiredMixin, View):
    template_name = 'public_workouts/coach/program_builder.html'

    def get(self, request, account_id, *args, **kwargs):
        account, slug, label = _student(account_id)
        state = service.builder_state(account=account, slug=slug)
        days = _day_views(account, state['tree'])
        selected = request.GET.get('dia', '')
        if selected not in {day['ref'] for day in days}:
            selected = next((day['ref'] for day in days if day['changed']), days[0]['ref'] if days else '')
        tree = state['tree'] or {}
        response = render(request, self.template_name, {
            **state,
            'account': account,
            'student_label': label,
            'days': days,
            'selected_day': selected,
            'other_records': _other_records(state['records'], days),
            'program_label': tree.get('program_label', ''),
            'weeks': tree.get('weeks'),
            'change_count': sum(1 for record in state['records'] if record['state'] == 'active'),
            'shortcuts': SHORTCUTS,
            'max_length': service.MAX_INSTRUCTION_LENGTH,
            'staff_username': request.session.get(SESSION_KEY, ''),
        })
        response['Cache-Control'] = 'private, no-store'
        return response

    def post(self, request, account_id, *args, **kwargs):
        account, slug, label = _student(account_id)
        action = request.POST.get('action', '')
        staff = request.session.get(SESSION_KEY, '')
        url = reverse('public-workout-coach-program', kwargs={'account_id': account.pk})
        try:
            if action == 'pedir':
                service.start_edit(
                    account=account, slug=slug, instruction=request.POST.get('instruction', ''),
                    from_zero=request.POST.get('from_zero') == '1', staff_username=staff,
                )
            elif action in ('desfazer', 'refazer'):
                service.set_change_undone(
                    account=account, slug=slug, change_id=request.POST.get('change_id', ''),
                    undone=action == 'desfazer',
                )
                day = request.POST.get('dia', '')
                if day.replace('-', '').replace('.', '').isalnum():
                    url = f'{url}?dia={day}'
            elif action == 'publicar':
                program = service.publish(account=account, slug=slug, staff_username=staff)
                messages.success(request, f'Publicado como versão {program.version}. {label} vai receber o aviso.')
            elif action == 'descartar':
                service.discard(account=account, slug=slug, staff_username=staff)
                messages.success(request, 'Rascunho descartado. O treino publicado continua o mesmo.')
        except service.ProgramEditError as exc:
            messages.error(request, str(exc))
        return redirect(url)


class CoachProgramStatusView(CurvaStaffLoginRequiredMixin, View):
    def get(self, request, account_id, *args, **kwargs):
        account, slug, _ = _student(account_id)
        draft = service.pending_draft(account, slug)
        service.expire_stale_requests(draft)
        response = JsonResponse({'running': service.is_running(draft)})
        response['Cache-Control'] = 'no-store'
        return response


class CoachProgramPreviewView(CurvaStaffLoginRequiredMixin, View):
    """"Ver como aluno": a própria página do aluno, com o rascunho no lugar do
    programa publicado e sem os scripts que gravam qualquer coisa."""

    def get(self, request, account_id, *args, **kwargs):
        from student_app.views.public_workout_views import _render_public_workout_html

        account, slug, _ = _student(account_id)
        state = service.builder_state(account=account, slug=slug)
        payload = state['draft'].payload if state['draft'] else (state['active'].payload if state['active'] else None)
        if not payload or not payload.get('days'):
            messages.error(request, 'Ainda não há treino para mostrar.')
            return redirect('public-workout-coach-program', account_id=account.pk)
        response = HttpResponse(_render_public_workout_html(
            slug, account_id=account.pk, preview_program=payload,
            preview_back_url=reverse('public-workout-coach-program', kwargs={'account_id': account.pk}),
        ))
        response['Cache-Control'] = 'private, no-store'
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response
