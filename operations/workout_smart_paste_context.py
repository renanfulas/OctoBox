"""
ARQUIVO: contexto da superficie de Smart Paste semanal do corredor de WOD.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from django.utils import timezone

from access.roles import ROLE_MANAGER, ROLE_OWNER
from operations.forms import WeeklyWodProjectionForm, WeeklyWodSmartPasteForm, WorkoutCreateStoredTemplateForm
from operations.models import ClassType, ClassSession, SessionStatus
from operations.services.wod_input_contracts import duplicate_weekday_sections
from operations.services.wod_projection import build_projection_preview
from operations.services.wod_reading_problem import describe_reading_problem
from operations.services.wod_week_delivery import active_delivery_batch
from operations.services.wod_weekly_view_helpers import _blocking_parse_errors
from shared_support.page_payloads import attach_page_payload, build_page_assets, build_page_payload
from student_app.application.movement_references import lookup_movement_catalog_status
from student_app.models import WeeklyWodPlan, WeeklyWodPlanStatus

from .workout_corridor_navigation import build_workout_corridor_tabs
from .workout_week_workspace import (
    STEP_REVIEW,
    WEEKDAY_NAMES,
    build_week_workspace,
    movement_name,
    movement_options,
    resolve_step,
)


def _coming_monday(today):
    """Retorna a próxima segunda-feira. Se hoje for segunda, retorna hoje."""
    days_ahead = (7 - today.weekday()) % 7
    return today + timedelta(days=days_ahead)


def _default_week_start(today):
    return _coming_monday(today)


def _class_type_for_program(program):
    if not program:
        return ClassType.CROSS
    valid_types = {choice for choice, _label in ClassType.choices}
    return program.slug if program.slug in valid_types else ClassType.CROSS


def _max_week_start(today, fallback_weeks: int = 52):
    """Retorna a segunda-feira da semana que contém a última aula agendada.

    Se não houver aulas futuras cadastradas, usa today + fallback_weeks como teto.
    """
    last_session = (
        ClassSession.objects
        .exclude(status=SessionStatus.CANCELED)
        .order_by('-scheduled_at')
        .values_list('scheduled_at', flat=True)
        .first()
    )
    if last_session is not None:
        last_date = timezone.localtime(last_session).date() if hasattr(last_session, 'tzinfo') else last_session
        # Monday of that week
        return max(_default_week_start(today), last_date - timedelta(days=last_date.weekday()))
    return today + timedelta(weeks=fallback_weeks)


def count_unresolved_smart_paste_movements(parsed_payload):
    """Conta movimentos sem `movement_slug` resolvido, sem mutar o payload.

    Usada pelo view para recusar `confirm_plan` server-side quando ainda
    existem pendências — o botão "Confirmar rascunho semanal" no template
    fica `disabled` quando há pendências, mas isso é só client-side (HTML
    inspecionável); sem esta checagem, confirmar (e depois replicar) um
    plano com pendência grava o texto cru do coach ("agachamnto" etc.) como
    rótulo do exercício no WOD real do aluno, com slug genérico 'custom'.
    """
    count = 0
    for day in parsed_payload.get('days', []) or []:
        for block in day.get('blocks', []) or []:
            for movement in block.get('movements', []) or []:
                if not movement.get('movement_slug'):
                    count += 1
    return count


def list_unlinked_projection_movements(projection_preview):
    """List movements without a catalog match or a student-facing reference link."""
    items = []
    if not projection_preview:
        return items

    movements = []
    for entry in projection_preview.get('entries', []) or []:
        if entry.get('status') != 'ready':
            continue
        for block in entry.get('projection_blocks', []) or []:
            movements.extend(block.get('movements', []) or [])
    candidate_slugs = {
        slug
        for movement in movements
        if (slug := (movement.get('movement_slug') or '').strip()) and slug != 'custom'
    }
    catalog_status_by_slug = lookup_movement_catalog_status(candidate_slugs)

    for entry in projection_preview.get('entries', []) or []:
        if entry.get('status') != 'ready':
            continue
        day_label = entry.get('weekday_label') or 'Dia sem identificação'
        for block in entry.get('projection_blocks', []) or []:
            block_title = block.get('title') or block.get('kind') or 'Bloco sem título'
            for movement in block.get('movements', []) or []:
                slug = (movement.get('movement_slug') or '').strip()
                catalog_status = catalog_status_by_slug.get(slug, {}) if slug and slug != 'custom' else {}
                if slug == 'custom' and movement.get('notes') == 'descanso':
                    continue
                demo_video_url = catalog_status.get('demo_video_url', '')
                has_catalog_match = bool(catalog_status.get('is_registered'))
                if has_catalog_match and demo_video_url:
                    continue
                items.append({
                    'day_label': day_label,
                    'block_title': block_title,
                    'movement_label': movement.get('movement_label_raw') or 'Movimento sem nome',
                    'display_name': movement_name(slug) or movement.get('movement_label_raw') or 'Movimento sem nome',
                    'warning_label': (
                        'Sem cadastro no catálogo: texto personalizado sem compatibilidade validada nem vídeo'
                        if not has_catalog_match else
                        'Cadastrado, mas sem vídeo demonstrativo vinculado'
                    ),
                    'is_custom': not has_catalog_match,
                    'demo_video_url': demo_video_url,
                })
    return items


def load_surface_weekly_wod_plan_for_user(*, user, today):
    if not getattr(user, 'is_authenticated', False):
        return None
    current_week_plan = (
        WeeklyWodPlan.objects.filter(created_by=user, week_start=_default_week_start(today))
        .order_by('-updated_at', '-id')
        .first()
    )
    if current_week_plan:
        return current_week_plan
    # A coach may paste next week's WOD and reopen the page later. Recover the
    # latest unfinished draft so its automatic resolution can resume.
    return (
        WeeklyWodPlan.objects.filter(
            created_by=user,
            status=WeeklyWodPlanStatus.DRAFT,
            week_start__gte=today,
        )
        .order_by('-updated_at', '-id')
        .first()
    )


def _last_program_id(user):
    """Quem dá aula de uma modalidade repete a mesma toda semana; continua editável."""
    return (
        WeeklyWodPlan.objects.filter(created_by=user, workout_program__isnull=False)
        .order_by('-updated_at', '-id').values_list('workout_program_id', flat=True).first()
    )


def _build_page_payload(*, current_role_slug):
    return build_page_payload(
        context={
            'page_key': 'operations-workout-smart-paste',
            'title': 'WOD Semana',
            'subtitle': 'Cole a semana, confira e envie para as aulas.',
            'mode': 'workspace',
            'role_slug': current_role_slug,
        },
        behavior={
            'surface_key': 'operations-workout-smart-paste',
            'scope': 'operations-approval',
        },
        assets=build_page_assets(
            css=[
                'css/design-system/operations.css',
                'css/design-system/components/native-date.css',
                'css/design-system/operations/workspace/wod-smart-paste.css',
            ],
            js=['js/core/forms.js', 'js/operations/wod_smart_paste.js', 'js/operations/smart_paste_week_monday.js', 'js/operations/wod_input_draft.js'],
        ),
    )


def build_weekly_wod_smart_paste_context(
    *,
    request,
    today,
    current_role,
    plan=None,
    form=None,
    projection_form=None,
    projection_preview=None,
    alert='',
    requested_step='',
    fix_weekday=None,
    start_new=False,
):
    week_start = _default_week_start(today)
    max_week = _max_week_start(today)
    weekly_plan = plan
    if weekly_plan is None and not start_new:
        weekly_plan = load_surface_weekly_wod_plan_for_user(user=request.user, today=today)
    plan_week = getattr(weekly_plan, 'week_start', None) or week_start
    form = form or WeeklyWodSmartPasteForm(
        initial={
            'plan_id': getattr(weekly_plan, 'id', None),
            'workout_program': (
                weekly_plan.workout_program_id if weekly_plan else _last_program_id(request.user)
            ),
            'week_start': plan_week.strftime('%d/%m/%Y'),
            'label': getattr(weekly_plan, 'label', ''),
            'source_text': getattr(weekly_plan, 'source_text', ''),
        }
    )
    projection_form = projection_form or WeeklyWodProjectionForm(
        initial={
            'plan_id': getattr(weekly_plan, 'id', None),
            'idempotency_key': uuid4(),
            # A semana escolhida em Colar é a âncora de toda a jornada.
            'target_week_start': plan_week.strftime('%d/%m/%Y'),
            'class_types': [_class_type_for_program(getattr(weekly_plan, 'workout_program', None))],
        }
    )
    payload = getattr(weekly_plan, 'parsed_payload', None) or {}
    source_text = getattr(weekly_plan, 'source_text', '') or ''
    parse_errors = _blocking_parse_errors(payload, source_text)
    batch = active_delivery_batch(weekly_plan)
    if batch is None:
        fix_weekday = None
    step = resolve_step(
        plan=weekly_plan, batch=batch, has_errors=bool(parse_errors),
        requested_step=requested_step, fix_weekday=fix_weekday,
    )
    if projection_preview is None and step == STEP_REVIEW and batch is None:
        projection_preview = build_projection_preview(
            weekly_plan=weekly_plan, target_week_start=weekly_plan.week_start,
            class_types=projection_form.initial['class_types'], exclude_completed=True,
        )
    unlinked = list_unlinked_projection_movements(projection_preview)
    unresolved_count = count_unresolved_smart_paste_movements(payload)
    resolution_state = (payload.get('movement_resolution') or {}).get('state')
    normalization = payload.get('weekly_normalization') or {}
    duplicate_sections = duplicate_weekday_sections(source_text) if parse_errors else []
    context = {
        'workout_corridor_tabs': build_workout_corridor_tabs(
            current_key='smart_paste',
            current_role_slug=current_role.slug,
        ),
        'smart_paste_form': form,
        'weekly_plan': weekly_plan,
        'week': build_week_workspace(
            plan=weekly_plan, user=request.user, today=today,
            can_approve=current_role.slug in (ROLE_MANAGER, ROLE_OWNER),
            has_errors=bool(parse_errors), preview=projection_preview, unlinked=unlinked, batch=batch,
            requested_step=requested_step, fix_weekday=fix_weekday,
        ),
        'week_alert': alert,
        'smart_paste_parse_errors': parse_errors,
        'smart_paste_problem': describe_reading_problem(
            payload, parse_errors, source_text=source_text, has_duplicates=bool(duplicate_sections),
        ),
        'smart_paste_weekdays': list(enumerate(WEEKDAY_NAMES)),
        'smart_paste_duplicate_weekday_sections': duplicate_sections,
        'smart_paste_weekly_normalization': normalization,
        'smart_paste_needs_acknowledgement': normalization.get('status') == 'awaiting_coach_review',
        'smart_paste_unresolved_count': unresolved_count,
        'smart_paste_should_auto_retry': bool(
            step == STEP_REVIEW and unresolved_count and not resolution_state
        ),
        'smart_paste_unlinked_movements': unlinked,
        'movement_options': movement_options() if step == STEP_REVIEW else [],
        'projection_form': projection_form,
        'projection_preview': projection_preview,
        'create_stored_template_form': WorkoutCreateStoredTemplateForm(
            initial={
                'template_name': getattr(weekly_plan, 'label', '') or f"Semana de {plan_week.strftime('%d/%m')}",
            }
        ),
        'smart_paste_picker_min': min(week_start, plan_week).strftime('%Y-%m-%d'),
        'smart_paste_picker_max': max_week.strftime('%Y-%m-%d'),
        'smart_paste_picker_value': plan_week.strftime('%Y-%m-%d'),
    }
    attach_page_payload(
        context,
        payload_key='operation_page',
        payload=_build_page_payload(current_role_slug=current_role.slug),
    )
    return context


__all__ = ['build_weekly_wod_smart_paste_context', 'load_surface_weekly_wod_plan_for_user']
