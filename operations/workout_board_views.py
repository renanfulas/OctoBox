"""
ARQUIVO: corredor HTTP de leitura e apoio operacional do WOD.

POR QUE ELE EXISTE:
- separa board, historico, resumo, smart paste e quick edit de RM do arquivo geral de workspace.
"""

from copy import deepcopy
import re
from urllib.parse import urlencode
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import FormView

from access.roles import ROLE_COACH, ROLE_MANAGER, ROLE_OWNER
from shared_support.page_payloads import attach_page_payload

from operations.operations_executive_summary_context import build_operations_executive_summary_context
from operations.workout_approval_board_context import build_workout_approval_board_context
from operations.workout_smart_paste_context import (
    build_weekly_wod_smart_paste_context,
    count_unresolved_smart_paste_movements,
    list_unlinked_projection_movements,
    _max_week_start,
)
from operations.workout_batch_approval import approve_non_sensitive_workouts_in_batch
from operations.workout_week_workspace import STEP_PASTE, STEP_REVIEW, WEEKDAY_NAMES
from operations.workout_publication_history_context import build_workout_publication_history_context
from operations.workout_rm_quick_edit_actions import save_workout_student_rm_quick_edit
from operations.workout_rm_quick_edit_context import (
    build_workout_student_rm_quick_edit_context,
    build_workout_student_rm_quick_edit_form_kwargs,
)
from operations.workout_rm_quick_edit_loader import load_workout_student_rm_quick_edit_context
from operations.forms import (
    WeeklyWodProjectionForm,
    WeeklyWodReviewMovementForm,
    WeeklyWodSmartPasteForm,
    SMART_PASTE_MAX_LINES,
    WeeklyWodUndoReplicationForm,
    WorkoutCreateStoredTemplateForm,
    WorkoutStudentRmQuickForm,
)
from operations.services.wod_paste_parser import load_wod_movement_dictionary
from operations.services.wod_week_reader import parse_weekly_wod_text
from operations.services.wod_slug_resolver import apply_llm_slug_resolution
from operations.services.wod_weekly_normalizer import normalize_weekly_wod
from operations.services.smart_paste_rate_limit import smart_paste_rate_limit_exceeded
from operations.services.wod_smartplan_weekly_parser import detect_and_convert_smartplan_weekly
from operations.services.wod_projection import build_projection_preview, project_plan_to_sessions
from operations.services.wod_reading_problem import describe_reading_problem
from operations.services.wod_preview_contracts import issue_projection_token, read_projection_token
from operations.services.wod_drafts import link_weekly_draft
from operations.services.wod_paste_target import choose_paste_target
from operations.services.wod_weekly_revision import save_weekly_plan_revision
from operations.services.wod_weekly_view_helpers import (
    _blocking_parse_errors, _clear_unknown_review_slugs, duplicate_weekday_errors,
    _first_form_error, _projection_guard_error, resolve_movement_slug,
    _resolve_known_weekly_movement_slugs,
    _smartplan_v2_uncertainty_errors,
)
from operations.services.wod_replication_batches import undo_replication_batch
from operations.services.wod_week_delivery import active_delivery_batch, resend_week
from operations.services.wod_week_edits import carry_coach_edits, edit_week_line
from operations.workout_templates import create_persisted_template_from_weekly_plan
from student_app.models import (
    ReplicationBatch,
    SessionWorkout,
    SessionWorkoutStatus,
    WeeklyWodPlan,
    WeeklyWodPlanStatus,
)

from .base_views import OperationBaseView


SMARTPLAN_CHATGPT_FALLBACK_URL = 'https://chatgpt.com/g/g-69f3b858af6c819197c4c1be8010bad6-octobox-smartplan'


_EMPTY_APPROVAL_REASON = {'category': '', 'label': '', 'note': '', 'summary': ''}


def _normalization_blocker(plan, posted):
    """A IA reorganizou o texto: só segue depois que o coach marca que conferiu."""
    status = ((plan.parsed_payload or {}).get('weekly_normalization') or {}).get('status')
    if status == 'awaiting_coach_review' and posted.get('normalization_reviewed') != 'yes':
        return 'Confira a organização sugerida e marque a confirmação antes de enviar.'
    return ''


class WorkoutApprovalBoardView(OperationBaseView):
    allowed_roles = (ROLE_OWNER, ROLE_MANAGER)
    template_name = 'operations/workout_approval_board.html'
    page_title = 'Aprovacao de WOD'
    page_subtitle = 'Revise os treinos pendentes antes de liberar para os alunos.'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.get_base_context())
        board_context = build_workout_approval_board_context(
            request=self.request,
            today=context['today'],
            current_role=context['current_role'],
            page_title=self.page_title,
            page_subtitle=self.page_subtitle,
        )
        attach_page_payload(
            context,
            payload_key='operation_page',
            payload=board_context.pop('operation_page_payload'),
        )
        context.update(board_context)
        return context


class WorkoutPublicationHistoryView(OperationBaseView):
    allowed_roles = (ROLE_OWNER, ROLE_MANAGER, ROLE_COACH)
    template_name = 'operations/workout_publication_history.html'
    page_title = 'Historico do WOD'
    page_subtitle = 'Acompanhe o que foi ao ar e as pendencias reais do corredor.'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.get_base_context())
        history_context = build_workout_publication_history_context(
            request=self.request,
            today=context['today'],
            current_role=context['current_role'],
            page_title=self.page_title,
            page_subtitle=self.page_subtitle,
        )
        attach_page_payload(
            context,
            payload_key='operation_page',
            payload=history_context.pop('operation_page_payload'),
        )
        context.update(history_context)
        return context


class WorkoutSmartPasteView(OperationBaseView):
    allowed_roles = (ROLE_COACH, ROLE_MANAGER, ROLE_OWNER)
    template_name = 'operations/workout_smart_paste.html'
    workspace_template_name = 'operations/includes/wod_week_workspace.html'
    page_title = 'WOD Semana'
    page_subtitle = 'Cole a semana, confira e envie para as aulas.'

    def _load_plan(self, plan_id):
        if not str(plan_id or '').isdigit():
            return None
        return get_object_or_404(WeeklyWodPlan, pk=plan_id, created_by=self.request.user)

    def _is_hx_request(self):
        return self.request.headers.get('HX-Request') == 'true'

    def _navigation(self):
        """Etapa pedida na URL (GET) ou carregada no formulário (POST)."""
        params = self.request.POST if self.request.method == 'POST' else self.request.GET
        weekday = params.get('dia') or ''
        return {
            'requested_step': params.get('etapa') or '',
            'fix_weekday': int(weekday) if re.fullmatch(r'[0-6]', weekday) else None,
        }

    def _build_context(self, *, plan=None, projection_preview=None, **overrides):
        base_context = self.get_base_context()
        context = build_weekly_wod_smart_paste_context(
            request=self.request,
            today=base_context['today'],
            current_role=base_context['current_role'],
            plan=plan,
            projection_preview=projection_preview,
            **{**self._navigation(), **overrides},
        )
        base_context.update(context)
        plan = context['weekly_plan']
        projection_preview = context['projection_preview']
        if projection_preview is not None and plan is not None:
            active_form = context['projection_form']
            intent_id = active_form['idempotency_key'].value() or uuid4()
            projection_preview['intent_id'] = str(intent_id)
            projection_preview['confirm_token'] = issue_projection_token(
                weekly_plan=WeeklyWodPlan.objects.select_related('workout_program').get(pk=plan.pk),
                target_week_start=projection_preview['target_week_start'],
                class_types=projection_preview['class_types'], actor=self.request.user,
                preview=projection_preview, intent_id=intent_id,
            )
        # O GPT especifico do SmartPlan e o destino padrao; o link nao deve
        # desaparecer so porque o ambiente nao redefiniu SMARTPLAN_GPT_URL.
        base_context['smartplan_gpt_url'] = (
            getattr(settings, 'SMARTPLAN_GPT_URL', '') or SMARTPLAN_CHATGPT_FALLBACK_URL
        )
        return base_context

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self._build_context(
            plan=self._load_plan(self.request.GET.get('plano')),
            start_new=self.request.GET.get('novo') == '1',
        ))
        return context

    def _show(self, *, plan=None, alert='', **overrides):
        """Mesma etapa, com o aviso ao lado do trabalho do coach."""
        if alert and not self._is_hx_request():
            messages.error(self.request, alert)
        context = self._build_context(plan=plan, alert=alert, **overrides)
        if self._is_hx_request():
            return render(self.request, self.workspace_template_name, context)
        return self.render_to_response(context)

    def _go(self, *, plan, notice='', step='', **overrides):
        """Etapa concluída: com HTMX a página navega, então recarregar não reenvia nada."""
        if notice:
            messages.success(self.request, notice)
        if self._is_hx_request():
            query = {'plano': plan.pk, **({'etapa': step} if step else {})}
            response = HttpResponse(status=204)
            response['HX-Redirect'] = f"{reverse('workout-smart-paste')}?{urlencode(query)}"
            return response
        return self.render_to_response(
            self._build_context(plan=plan, requested_step=step, fix_weekday=None, **overrides)
        )

    def _composer_error(self, *, plan, form=None, message):
        """Erro antes de salvar: o texto digitado continua no campo, sem trocar a tela."""
        if self._is_hx_request():
            return render(self.request, 'operations/includes/wod_week_alert.html', {'message': message})
        messages.error(self.request, message)
        return self.render_to_response(self._build_context(plan=plan, form=form, requested_step=STEP_PASTE))

    def post(self, request, *args, **kwargs):
        action = request.POST.get('action')
        plan = self._load_plan(request.POST.get('plan_id'))
        posted_version = request.POST.get('plan_version')
        if plan is not None and posted_version and posted_version != str(plan.revision):
            conflict = 'O rascunho mudou em outra aba. Confira a versão atual antes de continuar.'
            if action in {None, '', 'parse_text'}:
                return self._composer_error(plan=plan, message=f'{conflict} Copie seu texto e recarregue a página.')
            return self._show(plan=plan, alert=conflict)

        handler = {
            'retry_auto_resolution': self._retry_resolution,
            'retry_resolution': self._retry_resolution,
            'update_review_item': self._update_line,
            'undo_projection': self._undo_delivery,
            'resend_week': self._resend_week,
            'approve_delivery': self._approve_delivery,
            'preview_projection': self._deliver_week,
            'create_projection': self._deliver_week,
            'create_stored_template': self._save_template,
        }.get(action)
        if handler is not None:
            return handler(plan)
        return self._organize_text(plan, action)

    def _retry_resolution(self, plan):
        request = self.request
        payload = getattr(plan, 'parsed_payload', None) or {}
        if not payload.get('days'):
            messages.error(request, 'Cole e organize a semana antes de tentar outra correção.')
            return redirect('workout-smart-paste')
        alert = ''
        if smart_paste_rate_limit_exceeded(request):
            payload['movement_resolution'] = {'provider': 'haiku', 'state': 'rate_limited'}
            alert = 'Aguarde alguns minutos antes de tentar de novo.'
        else:
            slug_dictionary = load_wod_movement_dictionary()
            _clear_unknown_review_slugs(payload, slug_dictionary)
            asked_by_coach = bool((payload.get('movement_resolution') or {}).get('state'))
            doubts_before = count_unresolved_smart_paste_movements(payload)
            apply_llm_slug_resolution(payload, slug_dictionary, retry=True)
            if asked_by_coach and count_unresolved_smart_paste_movements(payload) >= doubts_before:
                alert = 'Procurei de novo e não encontrei. Escolha o exercício ou deixe como você escreveu.'
            # Sem um estado gravado, a tela tentaria sozinha a cada abertura.
            payload.setdefault('movement_resolution', {}).setdefault('state', 'retry_attempted')
        plan.parsed_payload = payload
        try:
            save_weekly_plan_revision(plan, fields=('parsed_payload',))
        except ValidationError as exc:
            plan.refresh_from_db()
            alert = exc.message
        return self._show(plan=plan, alert=alert)

    @transaction.atomic
    def _save_line(self, *, plan, cleaned_data, posted):
        plan = WeeklyWodPlan.objects.select_for_update().get(pk=plan.pk)
        revision = cleaned_data.get('plan_revision')
        if (
            (revision and revision != plan.updated_at)
            or (cleaned_data.get('plan_version') and cleaned_data['plan_version'] != plan.revision)
        ):
            raise ValidationError('O rascunho mudou em outra aba. Confira a versão atual e corrija de novo.')
        payload = plan.parsed_payload or {}
        try:
            edit_week_line(
                payload,
                day_index=cleaned_data['day_index'],
                block_index=cleaned_data['block_index'],
                movement_index=cleaned_data['movement_index'],
                label=cleaned_data['movement_label_raw'],
                slug=(cleaned_data.get('movement_slug') or '').strip(),
                overrides={
                    field: (cleaned_data.get(field) or '').strip()
                    for field in ('reps_spec', 'load_spec', 'notes') if field in posted
                },
            )
        except (LookupError, TypeError) as exc:
            raise ValidationError('Esta linha não está mais no treino. Confira a versão atual e tente de novo.') from exc
        resolution_status = payload.get('movement_resolution')
        if resolution_status and not count_unresolved_smart_paste_movements(payload):
            resolution_status['state'] = 'manual_resolved'
        plan.parsed_payload = payload
        save_weekly_plan_revision(plan, fields=('parsed_payload',))
        return plan

    def _update_line(self, plan):
        form = WeeklyWodReviewMovementForm(self.request.POST, slug_choices=load_wod_movement_dictionary())
        if not form.is_valid():
            return self._show(plan=plan, alert=_first_form_error(form, 'Revise a linha antes de salvar.'))
        plan = self._load_plan(form.cleaned_data['plan_id'])
        try:
            plan = self._save_line(plan=plan, cleaned_data=form.cleaned_data, posted=self.request.POST)
        except ValidationError as exc:
            plan.refresh_from_db()
            return self._show(plan=plan, alert=exc.message)
        return self._show(plan=plan)

    def _undo_delivery(self, plan):
        form = WeeklyWodUndoReplicationForm(self.request.POST)
        if plan is None or not form.is_valid():
            return self._show(plan=plan, alert='Não encontrei esse envio para desfazer.')
        batch = get_object_or_404(plan.replication_batches, pk=form.cleaned_data['batch_id'])
        try:
            undo_replication_batch(batch=batch, actor=self.request.user)
        except ValidationError as exc:
            return self._show(plan=plan, alert=exc.message)
        plan.refresh_from_db()
        return self._go(plan=plan, notice='Envio desfeito. As aulas ficaram sem este treino e seus ajustes continuam salvos.')

    def _resend_week(self, plan):
        if plan is None:
            return self._show(alert='Não encontrei essa semana para reenviar.')
        weekday = self._navigation()['fix_weekday']
        blocker = _normalization_blocker(plan, self.request.POST)
        if blocker:
            return self._show(plan=plan, alert=blocker)
        seen_version = self.request.POST.get('plan_version', '')
        try:
            changed = resend_week(
                weekly_plan=plan, actor=self.request.user, weekday=weekday,
                # Sem a versão que o coach viu, o serviço recusa como troca em outra aba.
                expected_revision=int(seen_version) if seen_version.isdecimal() else None,
            )
        except ValidationError as exc:
            plan.refresh_from_db()
            return self._show(plan=plan, alert=exc.message)
        plan.refresh_from_db()
        # O título da etapa Pronto já diz o resultado; aqui só o caso sem efeito.
        return self._go(plan=plan, notice='' if changed else 'Nada mudou nas aulas.')

    def _approve_delivery(self, plan):
        role = self.get_base_context()['current_role']
        if role.slug not in (ROLE_MANAGER, ROLE_OWNER):
            raise PermissionDenied('Somente Manager ou Owner aprova WOD.')
        batch = active_delivery_batch(plan)
        if batch is None:
            return self._show(plan=plan, alert='Não há treino enviado para aprovar nesta semana.')
        result = approve_non_sensitive_workouts_in_batch(
            actor=self.request.user,
            workout_ids=list(SessionWorkout.objects.filter(
                replication_batch__weekly_plan=plan, status=SessionWorkoutStatus.PENDING_APPROVAL,
            ).values_list('pk', flat=True)),
            approval_reason=_EMPTY_APPROVAL_REASON,
        )
        if result['skipped_sensitive_count']:
            messages.warning(
                self.request,
                'Parte das aulas mudou depois de publicada e precisa ser aprovada uma a uma em Aprovações.',
            )
        return self._go(plan=plan)

    def _save_template(self, plan):
        form = WorkoutCreateStoredTemplateForm(self.request.POST)
        if not form.is_valid():
            return self._show(plan=plan, alert=_first_form_error(form, 'Escolha um nome para o modelo.'))
        if plan is None or not (plan.parsed_payload or {}).get('days'):
            messages.error(self.request, 'Organize a semana antes de salvar como modelo.')
            return redirect('workout-smart-paste')
        template = create_persisted_template_from_weekly_plan(
            actor=self.request.user,
            weekly_plan=plan,
            name=form.cleaned_data['template_name'],
            description=f'Base criada a partir do Smart Paste semanal de {plan.week_start:%d/%m/%Y}.',
        )
        messages.success(self.request, f'Template salvo "{template.name}" criado a partir do Smart Paste.')
        return redirect('workout-template-management')

    def _delivery_blocker(self, plan):
        """O que impede o envio. Vale no servidor mesmo que a tela já desabilite o botão."""
        payload = deepcopy(getattr(plan, 'parsed_payload', None) or {})
        if not payload.get('days'):
            return 'Cole e organize a semana antes de enviar.'
        if _blocking_parse_errors(payload, plan.source_text):
            return 'A semana ainda tem erro de dia ou formato. Corrija o texto antes de enviar.'
        _clear_unknown_review_slugs(payload, load_wod_movement_dictionary())
        if count_unresolved_smart_paste_movements(payload):
            return 'Resolva as dúvidas marcadas antes de enviar.'
        return _normalization_blocker(plan, self.request.POST)

    def _read_delivery_claim(self, *, plan, cleaned, intent_id, replaying):
        """Token assinado da prévia que o coach viu; None se não corresponde a este envio."""
        try:
            claim = read_projection_token(self.request.POST.get('preview_token') or '', allow_expired=replaying)
        except (signing.BadSignature, signing.SignatureExpired):
            return None
        if not intent_id or not isinstance(claim, dict) or not re.fullmatch(r'[0-9a-f]{64}', claim.get('fingerprint') or ''):
            return None
        expected = {
            'schema_name': connection.schema_name,
            'actor_id': self.request.user.pk,
            'plan_id': plan.pk,
            'target_week_start': cleaned['target_week_start'].isoformat(),
            'class_types': sorted(set(cleaned['class_types'])),
            'intent_id': str(intent_id),
            'fingerprint': claim['fingerprint'],
        }
        return claim if claim == expected else None

    def _deliver_week(self, plan):
        request = self.request
        creating = request.POST.get('action') == 'create_projection'
        form = WeeklyWodProjectionForm(request.POST)
        if plan is None or not form.is_valid():
            return self._show(plan=plan, alert=_first_form_error(form, 'Escolha a semana antes de enviar.'))
        cleaned = form.cleaned_data
        intent_id = cleaned.get('idempotency_key')
        existing_batch = ReplicationBatch.objects.filter(idempotency_key=intent_id).first() if creating and intent_id else None
        claim = None
        if creating:
            claim = self._read_delivery_claim(
                plan=plan, cleaned=cleaned, intent_id=intent_id, replaying=existing_batch is not None,
            )
            if claim is None:
                return self._show(plan=plan, alert='A conferência expirou ou a semana mudou. Confira de novo e envie.')
        if existing_batch is None:
            blocker = self._delivery_blocker(plan)
            if blocker:
                return self._show(plan=plan, alert=blocker)

        def build_preview():
            return build_projection_preview(
                weekly_plan=plan,
                target_week_start=cleaned['target_week_start'],
                class_types=cleaned['class_types'],
                exclude_completed=True,
            )

        preview = build_preview()
        guard_error = _projection_guard_error(preview, cleaned)
        if guard_error and existing_batch is None:
            return self._show(plan=plan, alert=guard_error, projection_preview=preview)
        if not creating:
            return self._show(plan=plan, projection_form=form, projection_preview=preview, requested_step=STEP_REVIEW)
        if (
            existing_batch is None
            and preview['totals']['sessions_creatable']
            and request.POST.get('acknowledge_unlinked_movements') != 'yes'
            and list_unlinked_projection_movements(preview)
        ):
            return self._show(
                plan=plan, projection_preview=preview,
                alert='Confira a lista de exercícios sem vídeo de demonstração antes de enviar.',
            )
        try:
            project_plan_to_sessions(
                weekly_plan=plan,
                target_week_start=cleaned['target_week_start'],
                class_types=cleaned['class_types'],
                actor=request.user,
                idempotency_key=intent_id,
                expected_preview_fingerprint=claim['fingerprint'],
                exclude_completed=True,
                confirm_draft=True,
            )
        except (ValidationError, IntegrityError) as exc:
            # Aula ou plano mudou entre a conferência e o envio: nada foi gravado,
            # e a tela volta com os destinos atualizados para um novo envio.
            plan.refresh_from_db()
            return self._show(
                plan=plan, projection_preview=build_preview(),
                alert=(
                    exc.message if isinstance(exc, ValidationError)
                    else 'Uma aula mudou enquanto o envio era salvo. Confira as aulas atualizadas e envie de novo.'
                ),
            )
        plan.refresh_from_db()
        return self._go(plan=plan)

    def _organize_text(self, plan, action):
        request = self.request
        if action not in {'confirm_plan', 'confirm_and_project'} and smart_paste_rate_limit_exceeded(request):
            return self._composer_error(
                plan=plan, message='Muitos envios em pouco tempo. Espere alguns minutos antes de organizar outro texto.',
            )

        today_date = self.get_base_context().get('today') or timezone.localdate()
        form = WeeklyWodSmartPasteForm(request.POST, max_week_start=_max_week_start(today_date))
        if not form.is_valid():
            return self._composer_error(
                plan=plan, form=form,
                message=_first_form_error(form, 'Revise a semana e o texto antes de continuar.'),
            )

        cleaned = form.cleaned_data
        confirming = action in {'confirm_plan', 'confirm_and_project'}
        kept_days = []
        protected_days = set()
        assumed_weekday = request.POST.get('assumed_weekday', '')
        if not confirming and assumed_weekday in set('0123456'):
            # Resposta a "De qual dia é este treino?": o dia passa a fazer parte do texto.
            cleaned['source_text'] = f"{WEEKDAY_NAMES[int(assumed_weekday)]}\n{cleaned['source_text']}"
        absorbed = None
        if not confirming:
            try:
                target = choose_paste_target(
                    user=request.user, plan=plan, week_start=cleaned['week_start'],
                    workout_program=cleaned['workout_program'], source_text=cleaned['source_text'],
                )
            except ValidationError as exc:
                return self._composer_error(plan=plan, form=form, message=exc.message)
            if target.plan is not None and target.plan != plan:
                # Uma nova colagem encontrou a semana pelo calendário. Só quem abriu
                # "Editar o texto" está substituindo deliberadamente o plano inteiro.
                protected_days = {day['weekday'] for day in (target.plan.parsed_payload or {}).get('days', [])}
            if len(target.source_text.splitlines()) > SMART_PASTE_MAX_LINES:
                return self._composer_error(
                    plan=plan, form=form,
                    message=f'Juntar os dias ultrapassaria {SMART_PASTE_MAX_LINES} linhas. A semana anterior foi mantida.',
                )
            plan, cleaned['source_text'], kept_days, absorbed = target
        previous_payload = deepcopy(plan.parsed_payload) if plan is not None else None
        if action in {'confirm_plan', 'confirm_and_project'} and plan is not None:
            # The confirmation form carries the persisted source as a hidden
            # value, separate from the editable composer form. Reject a stale
            # or tampered source rather than confirm a preview that no longer
            # matches the text sent with this request.
            if (
                cleaned['source_text'] != plan.source_text
                or cleaned['week_start'] != plan.week_start
                or (cleaned.get('plan_revision') and cleaned['plan_revision'] != plan.updated_at)
                or (
                    plan.workout_program_id is not None
                    and cleaned['workout_program'].pk != plan.workout_program_id
                )
            ):
                return self._show(
                    plan=plan, form=form,
                    alert='O rascunho, a semana ou a modalidade mudou depois desta prévia. Confira a versão atual antes de confirmar.',
                )
        plan = plan or WeeklyWodPlan(created_by=request.user)
        plan.week_start = cleaned['week_start']
        plan.workout_program = cleaned['workout_program']
        plan.label = cleaned['label']
        plan.source_text = cleaned['source_text']
        if action in {'confirm_plan', 'confirm_and_project'}:
            # Guarda server-side: o botao "Confirmar rascunho semanal" fica
            # disabled no template quando ha pendencia, mas isso e so client-side
            # (atributo HTML inspecionavel/removivel). Sem esta checagem, um
            # plano com movimento nao resolvido confirmado e depois replicado
            # grava o texto cru digitado pelo coach como rotulo do exercicio no
            # WOD real do aluno (slug generico 'custom' em wod_projection.py).
            retry_payload = plan.parsed_payload or {}
            weekly_normalization = retry_payload.get('weekly_normalization') or {}
            if (
                weekly_normalization.get('status') == 'awaiting_coach_review'
                and request.POST.get('normalization_reviewed') != 'yes'
            ):
                return self._show(
                    plan=plan, alert='Confira a organização sugerida e marque a confirmação antes de continuar.',
                )
            parse_errors = _blocking_parse_errors(retry_payload, plan.source_text)
            if parse_errors:
                retry_payload['parse_errors'] = parse_errors
            if parse_errors or not retry_payload.get('days'):
                plan.created_by = plan.created_by or request.user
                try:
                    save_weekly_plan_revision(plan)
                except ValidationError as exc:
                    plan.refresh_from_db()
                    return self._show(plan=plan, alert=exc.message)
                message = (
                    'A semana ainda tem erro de dia ou formato. Corrija o texto antes de distribuir.'
                    if parse_errors else
                    'Nenhum dia válido foi organizado. Cole e organize uma semana antes de confirmar.'
                )
                return self._show(plan=plan, alert=message)
            slug_dictionary = load_wod_movement_dictionary()
            _clear_unknown_review_slugs(retry_payload, slug_dictionary)
            if action == 'confirm_and_project':
                if count_unresolved_smart_paste_movements(retry_payload) and smart_paste_rate_limit_exceeded(request):
                    retry_payload['movement_resolution'] = {
                        'provider': 'haiku',
                        'state': 'rate_limited',
                        'retry_attempted': True,
                    }
                else:
                    apply_llm_slug_resolution(
                        retry_payload,
                        slug_dictionary,
                        retry=True,
                    )
            plan.parsed_payload = retry_payload
            unresolved_count = count_unresolved_smart_paste_movements(plan.parsed_payload or {})
            if unresolved_count:
                resolution_state = (plan.parsed_payload or {}).get('movement_resolution', {}).get('state')
                haiku_unavailable = resolution_state in {
                    'provider_unavailable', 'provider_error', 'empty_response', 'dictionary_unavailable',
                }
                if action == 'confirm_and_project':
                    if resolution_state == 'rate_limited':
                        retry_summary = 'O limite de tentativas foi atingido; aguarde alguns minutos.'
                    elif haiku_unavailable:
                        retry_summary = 'Nao foi possivel concluir a nova tentativa automatica.'
                    else:
                        retry_summary = 'O Haiku revisou novamente.'
                    error_message = (
                        f'{retry_summary} Ainda ha {unresolved_count} pendencia(s); '
                        'escolha um movimento do catalogo ou mantenha o nome original como personalizado.'
                    )
                else:
                    error_message = f'Feche as {unresolved_count} pendencia(s) de revisao antes de confirmar a semana.'
                try:
                    save_weekly_plan_revision(plan, fields=('parsed_payload',))
                except ValidationError as exc:
                    plan.refresh_from_db()
                    return self._show(plan=plan, alert=exc.message)
                return self._show(plan=plan, alert=error_message)
            if weekly_normalization.get('status') == 'awaiting_coach_review':
                weekly_normalization['status'] = 'coach_accepted'
                retry_payload['weekly_normalization'] = weekly_normalization
            plan.status = WeeklyWodPlanStatus.CONFIRMED
        else:
            plan.status = WeeklyWodPlanStatus.DRAFT
            source_text = cleaned['source_text']
            duplicate_errors = duplicate_weekday_errors(source_text)
            parsed = detect_and_convert_smartplan_weekly(source_text)
            is_smartplan_v2 = bool(
                parsed and parsed.get('source_format') == 'smartplan_text_v2'
            )
            if parsed is None:
                parsed = parse_weekly_wod_text(source_text)
            elif is_smartplan_v2:
                normalized_text = parsed.pop('normalized_text', '')
                uncertainty_errors = _smartplan_v2_uncertainty_errors(normalized_text)
                if duplicate_errors:
                    parsed['parse_errors'] = list(dict.fromkeys([*(parsed.get('parse_errors') or []), *duplicate_errors]))
                elif uncertainty_errors:
                    parsed['parse_errors'] = uncertainty_errors
                    parsed['weekly_normalization'] = {
                        'status': 'needs_review',
                        'error': 'O coach precisa especificar os trechos marcados como dúvida antes de continuar.',
                    }
                elif not parsed.get('parse_errors'):
                    normalization = normalize_weekly_wod(
                        source_text=normalized_text,
                        parse_diagnostics=[
                            'Saída normalizada do SmartPlan v2 precisa ser convertida para a semana estruturada.'
                        ],
                    )
                    if normalization.get('status') == 'normalized' and normalization.get('candidate'):
                        parsed = normalization['candidate']
                        parsed['parse_errors'] = []
                        parsed['source_format'] = 'haiku_weekly_normalizer'
                        parsed['weekly_normalization'] = {
                            'status': 'awaiting_coach_review',
                            'changes': normalization['changes'],
                            'prompt_version': normalization.get('prompt_version'),
                            'schema_version': normalization.get('schema_version'),
                        }
                    else:
                        error = normalization.get('error') or (
                            'Não foi possível transformar a resposta normalizada em uma semana segura.'
                        )
                        parsed['parse_errors'] = [error]
                        parsed['weekly_normalization'] = {
                            'status': 'needs_review',
                            'error': error,
                            'prompt_version': normalization.get('prompt_version'),
                            'schema_version': normalization.get('schema_version'),
                        }
            # Linhas ignoradas pelos parsers legados podem apagar parte do WOD;
            # no fluxo semanal isso bloqueia a confirmação até revisão.
            parsed_errors = _blocking_parse_errors(parsed, source_text)
            problem = describe_reading_problem(parsed, parsed_errors, source_text=source_text) or {}
            # Sem dia escrito a resposta é do coach: a IA só poderia adivinhar.
            asks_coach = problem.get('kind') in ('no_day', 'no_workout')
            if parsed_errors and not is_smartplan_v2 and not duplicate_errors and not asks_coach:
                normalization = normalize_weekly_wod(
                    source_text=source_text,
                    parse_diagnostics=parsed_errors,
                )
                if normalization.get('status') == 'normalized' and normalization.get('candidate'):
                    parsed = normalization['candidate']
                    parsed['parse_errors'] = []
                    parsed['source_format'] = 'haiku_weekly_normalizer'
                    parsed['weekly_normalization'] = {
                        'status': 'awaiting_coach_review',
                        'changes': normalization['changes'],
                        'prompt_version': normalization.get('prompt_version'),
                        'schema_version': normalization.get('schema_version'),
                    }
                else:
                    parsed['parse_errors'] = parsed_errors
                    parsed['weekly_normalization'] = {
                        'status': 'needs_review',
                        'error': normalization.get('error') or 'Nao foi possivel organizar a estrutura com seguranca.',
                        'prompt_version': normalization.get('prompt_version'),
                        'schema_version': normalization.get('schema_version'),
                    }
            if protected_days - {day['weekday'] for day in parsed.get('days', [])}:
                return self._composer_error(
                    plan=None, form=form,
                    message=(
                        'Não consegui juntar os textos sem perder dias. Mantive a semana anterior. '
                        'Abra “Editar o texto” nessa semana para fazer a alteração.'
                    ),
                )
            # Resolver movimento só depois de fechar a estrutura da semana.
            # Não gastar uma chamada separada nem atuar sobre payload parcial
            # quando o Haiku normalizador falhou ou pediu revisão manual.
            if duplicate_errors:
                parsed['parse_errors'] = list(dict.fromkeys([*(parsed.get('parse_errors') or []), *duplicate_errors]))
            if not _blocking_parse_errors(parsed, source_text):
                slug_dictionary = load_wod_movement_dictionary()
                _resolve_known_weekly_movement_slugs(parsed, resolver=resolve_movement_slug)
                apply_llm_slug_resolution(parsed, slug_dictionary)
            carry_coach_edits(previous_payload, parsed)
            if kept_days:
                parsed['kept_days'] = kept_days
            plan.parsed_payload = parsed
        plan.created_by = plan.created_by or request.user
        try:
            save_weekly_plan_revision(plan)
        except ValidationError as exc:
            plan.refresh_from_db()
            return self._show(plan=plan, alert=exc.message)
        link_weekly_draft(actor=request.user, plan=plan)
        if absorbed is not None and not absorbed.replication_batches.exists():
            absorbed.delete()

        # Etapa pedida explicitamente: reorganizar uma semana já enviada volta para
        # a conferência, não para o resumo do envio antigo.
        return self._go(plan=plan, step=STEP_REVIEW)


class OperationsExecutiveSummaryView(OperationBaseView):
    allowed_roles = (ROLE_OWNER, ROLE_MANAGER, ROLE_COACH)
    template_name = 'operations/operations_executive_summary.html'
    page_title = 'Resumo executivo'
    page_subtitle = 'Leia o corredor de WOD sem misturar decisao, historico e acompanhamento.'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.get_base_context())
        summary_context = build_operations_executive_summary_context(
            current_role=context['current_role'],
            page_title=self.page_title,
            page_subtitle=self.page_subtitle,
        )
        attach_page_payload(
            context,
            payload_key='operation_page',
            payload=summary_context.pop('operation_page_payload'),
        )
        context.update(summary_context)
        return context


class WorkoutStudentRmQuickEditView(OperationBaseView, FormView):
    allowed_roles = (ROLE_OWNER, ROLE_MANAGER)
    template_name = 'operations/workout_student_rm_quick_edit.html'
    form_class = WorkoutStudentRmQuickForm
    page_title = 'Cadastro rapido de RM'
    page_subtitle = 'Registre o RM do aluno sem sair do corredor operacional do WOD.'

    def dispatch(self, request, *args, **kwargs):
        payload = load_workout_student_rm_quick_edit_context(
            workout_id=kwargs['workout_id'],
            student_id=kwargs['student_id'],
            exercise_slug=kwargs['exercise_slug'],
            label=request.GET.get('label', ''),
        )
        self.workout = payload['workout']
        self.student = payload['student']
        self.exercise_slug = payload['exercise_slug']
        self.exercise_label = payload['exercise_label']
        self.rm_record = payload['rm_record']
        if not payload['attendance_exists']:
            messages.error(request, 'Esse aluno nao esta mais na turma reservada deste WOD.')
            return redirect('workout-approval-board')
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        return build_workout_student_rm_quick_edit_form_kwargs(self)

    def get_context_data(self, **kwargs):
        return build_workout_student_rm_quick_edit_context(self, **kwargs)

    def form_valid(self, form):
        return save_workout_student_rm_quick_edit(self, form)


__all__ = [
    'OperationsExecutiveSummaryView',
    'WorkoutApprovalBoardView',
    'WorkoutPublicationHistoryView',
    'WorkoutSmartPasteView',
    'WorkoutStudentRmQuickEditView',
]
