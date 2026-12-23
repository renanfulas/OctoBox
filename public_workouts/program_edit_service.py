"""Pedidos do treinador sobre o treino: criar, aplicar, desfazer, publicar.

Junta o motor puro (`program_edit`), a chamada do modelo (`program_edit_ai`)
e o rascunho já existente (`PublicWorkoutProgramDraft`). Publicar continua
sendo `services.approve_and_publish_draft`, sem caminho paralelo.

A resposta do modelo leva mais que o limite de 60 s do servidor web, então o
pedido é gravado como `running` e processado numa thread; a tela consulta até
terminar. Se o processo morrer no meio (deploy), o pedido vence e o treinador
pede de novo.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from shared_support.background_jobs import run_in_background

from .models import (
    PublicWorkoutMovement,
    PublicWorkoutMovementStatus,
    PublicWorkoutProgram,
    PublicWorkoutProgramDraft,
    PublicWorkoutProgramDraftSource,
    PublicWorkoutProgramDraftStatus,
    PublicWorkoutProgramEditRequest,
    PublicWorkoutProgramEditStatus,
    PublicWorkoutTrainingSession,
)
from .program_edit import (
    annotate,
    apply_changes,
    exercise_name,
    forbidden_student_text,
    strip_tree,
    validate_result,
)
from .program_edit_ai import ProgramEditAIError, propose_changes
from .progress_snapshot import build_progress_snapshots
from .services import (
    ProgramDraftReviewError,
    approve_and_publish_draft,
    build_movement_label_lookup,
    create_program_draft,
    get_training_profile,
    list_load_history,
    reject_program_draft,
    serialize_training_profile,
)

logger = logging.getLogger('octobox.public_workouts.program_edit')

MAX_INSTRUCTION_LENGTH = 1000
FROM_ZERO_INSTRUCTION = 'Monte o treino do zero a partir da anamnese.'
_STALE_AFTER = timedelta(minutes=6)
_FAILED_GENERIC = 'Não consegui preparar as mudanças. Tente de novo.'
_DRAFT_CHANGED = 'O rascunho mudou enquanto eu preparava. Peça de novo.'


class ProgramEditError(ValueError):
    """Mensagem segura para mostrar ao treinador."""


def pending_draft(account, slug: str) -> PublicWorkoutProgramDraft | None:
    return PublicWorkoutProgramDraft.objects.filter(
        account=account, slug=slug, status=PublicWorkoutProgramDraftStatus.PENDING_REVIEW,
    ).first()


def _active_program(slug: str) -> PublicWorkoutProgram | None:
    return PublicWorkoutProgram.objects.filter(slug=slug, is_active=True).first()


def _empty_program(slug: str) -> dict:
    return {
        'schema_version': 1, 'program_id': f'{slug}-novo', 'program_label': 'Bloco 1',
        'started_on': timezone.localdate().isoformat(), 'weeks': 4, 'accent_variant': None, 'days': [],
    }


def expire_stale_requests(draft) -> None:
    if draft is None:
        return
    draft.edit_requests.filter(
        status=PublicWorkoutProgramEditStatus.RUNNING, created_at__lt=timezone.now() - _STALE_AFTER,
    ).update(
        status=PublicWorkoutProgramEditStatus.FAILED,
        error='O pedido foi interrompido antes de terminar. Peça de novo.',
        updated_at=timezone.now(),
    )


def is_running(draft) -> bool:
    return draft is not None and draft.edit_requests.filter(status=PublicWorkoutProgramEditStatus.RUNNING).exists()


# --- cadeia de mudanças ----------------------------------------------------

def _chain(draft) -> list[PublicWorkoutProgramEditRequest]:
    return list(draft.edit_requests.filter(status=PublicWorkoutProgramEditStatus.DONE, undoable=True))


def _chain_changes(chain) -> list[dict]:
    return [change for request in chain for change in request.changes]


def _replay(draft):
    """(cadeia, árvore, registros). Cadeia vazia quando não há o que desfazer
    ou quando o rascunho foi editado por fora depois do último pedido."""
    chain = _chain(draft)
    if chain:
        tree, records = apply_changes(chain[0].payload_before, _chain_changes(chain))
        if strip_tree(tree) == draft.payload:
            return chain, tree, records
    return [], annotate(draft.payload), []


def _remember_titles(changes, records) -> None:
    """Guarda o texto da mudança para ainda mostrá-la depois de desfeita."""
    for change, record in zip(changes, records):
        if record['state'] == 'active':
            change['title'], change['details'] = record['title'], record['details']


# --- pedir -----------------------------------------------------------------

def start_edit(*, account, slug: str, instruction: str, from_zero: bool = False,
               staff_username: str = '') -> PublicWorkoutProgramEditRequest:
    instruction = (instruction or '').strip()
    if from_zero and not instruction:
        instruction = FROM_ZERO_INSTRUCTION
    if not instruction:
        raise ProgramEditError('Escreva o que muda no treino.')
    if len(instruction) > MAX_INSTRUCTION_LENGTH:
        raise ProgramEditError(f'O pedido passou de {MAX_INSTRUCTION_LENGTH} caracteres.')

    expire_stale_requests(pending_draft(account, slug))
    try:
        with transaction.atomic():
            draft = pending_draft(account, slug)
            if draft is None:
                draft = _new_draft(account, slug, from_zero)
            elif from_zero:
                raise ProgramEditError('Já existe um rascunho. Descarte antes de começar do zero.')
            draft = PublicWorkoutProgramDraft.objects.select_for_update().get(pk=draft.pk)
            if draft.status != PublicWorkoutProgramDraftStatus.PENDING_REVIEW:
                raise ProgramEditError('Esse rascunho já foi fechado. Recarregue a tela.')
            request = PublicWorkoutProgramEditRequest.objects.create(
                draft=draft, instruction=instruction, payload_before=draft.payload,
                requested_by=staff_username[:80],
            )
            transaction.on_commit(lambda: _dispatch(request.pk))
    except IntegrityError as exc:
        raise ProgramEditError('Já há um pedido em andamento para este aluno.') from exc
    return request


def _new_draft(account, slug, from_zero) -> PublicWorkoutProgramDraft:
    active = _active_program(slug)
    profile = get_training_profile(account_id=account.pk)
    if (from_zero or active is None) and profile is None:
        raise ProgramEditError('Este aluno ainda não preencheu a anamnese.')
    return create_program_draft(
        account_id=account.pk, slug=slug,
        payload=_empty_program(slug) if from_zero or active is None else active.payload,
        source=PublicWorkoutProgramDraftSource.AI_GENERATED,
        training_profile_snapshot=serialize_training_profile(profile) if profile else {},
        base_program_id=active.pk if active else None,
    )


def _dispatch(request_id: int) -> None:
    run_in_background(process_edit_request, request_id)


# --- processar -------------------------------------------------------------

def process_edit_request(request_id: int) -> None:
    request = PublicWorkoutProgramEditRequest.objects.select_related('draft__account').filter(
        pk=request_id, status=PublicWorkoutProgramEditStatus.RUNNING,
    ).first()
    if request is None:
        return
    try:
        draft = request.draft
        _, tree, _ = _replay(draft)
        context = build_context(account=draft.account, tree=tree)
        result, model = propose_changes(instruction=request.instruction, context=context)
        _apply_result(request_id, result, model)
    except ProgramEditAIError as exc:
        _fail(request_id, str(exc))
    except Exception:
        logger.exception('program_edit.failed request=%s', request_id)
        _fail(request_id, _FAILED_GENERIC)


def _fail(request_id: int, message: str) -> None:
    PublicWorkoutProgramEditRequest.objects.filter(
        pk=request_id, status=PublicWorkoutProgramEditStatus.RUNNING,
    ).update(status=PublicWorkoutProgramEditStatus.FAILED, error=message[:255], updated_at=timezone.now())


def _apply_result(request_id: int, result: dict, model: str) -> None:
    with transaction.atomic():
        draft_id = PublicWorkoutProgramEditRequest.objects.values_list('draft_id', flat=True).get(pk=request_id)
        draft = PublicWorkoutProgramDraft.objects.select_for_update().get(pk=draft_id)
        request = PublicWorkoutProgramEditRequest.objects.select_for_update().get(pk=request_id)
        if request.status != PublicWorkoutProgramEditStatus.RUNNING:
            return
        if draft.status != PublicWorkoutProgramDraftStatus.PENDING_REVIEW or draft.payload != request.payload_before:
            _fail(request_id, _DRAFT_CHANGED)
            return

        ops = [dict(op) for op in result['changes'] if isinstance(op, dict)]
        if forbidden_student_text(ops):
            _fail(request_id, 'O texto para o aluno citava o assistente. Peça de novo.')
            return
        today = timezone.localdate().isoformat()
        for op in ops:
            if op.get('op') == 'update_program':
                op['started_on'] = today
        new_changes = [{'id': f'{request.pk}-{index}', 'op': op, 'undone': False} for index, op in enumerate(ops)]

        chain, _, _ = _replay(draft)
        if not chain:
            draft.edit_requests.filter(undoable=True).exclude(pk=request.pk).update(undoable=False)
        base = chain[0].payload_before if chain else draft.payload
        tree, records = apply_changes(base, _chain_changes(chain) + new_changes)
        _remember_titles(new_changes, records[len(records) - len(new_changes):])

        if new_changes:
            payload = strip_tree(tree)
            errors = validate_result(payload)
            if errors:
                logger.warning('program_edit.invalid request=%s errors=%s', request.pk, errors[:5])
                _fail(request_id, f'As mudanças deixariam o treino inválido ({errors[0]}). Peça de outro jeito.')
                return
            draft.payload = payload
            draft.ai_model = model
            draft.save(update_fields=['payload', 'ai_model', 'updated_at'])

        request.changes = new_changes
        request.reply = str(result.get('reply') or '')[:2000]
        request.ai_model = model
        request.status = PublicWorkoutProgramEditStatus.DONE
        request.save(update_fields=['changes', 'reply', 'ai_model', 'status', 'updated_at'])


def build_context(*, account, tree: dict) -> dict:
    """O que o modelo lê. Sem nome nem e-mail do aluno."""
    profile = get_training_profile(account_id=account.pk)
    labels = build_movement_label_lookup(strip_tree(tree))
    days, slugs = [], set()
    for day in tree.get('days') or []:
        movements = []
        for block in day.get('blocks') or []:
            for movement in block.get('movements') or []:
                slugs.add(movement.get('movement_slug'))
                movements.append({
                    'ref': movement['_ref'],
                    'movement_slug': movement.get('movement_slug'),
                    'name': exercise_name(movement, labels),
                    **{key: movement.get(key) for key in (
                        'reps_spec', 'rir_spec', 'load_type', 'load_value', 'rest_seconds', 'rest_spec')
                       if movement.get(key) not in (None, '')},
                    **({'biset': True} if block.get('group_type') == 'biset' else {}),
                })
        days.append({
            'ref': day['_ref'], 'weekday': day.get('day_id'), 'label': day.get('label'),
            'focus': day.get('focus_description') or '', 'movements': movements,
        })

    snapshots = build_progress_snapshots(account_id=account.pk)
    loads: dict[str, dict] = {}
    for row in list_load_history(account_id=account.pk, only_active=True):
        if row['movement_slug'] in slugs:
            loads.setdefault(row['movement_slug'], {'registros': []})['registros'].append(
                ' '.join(str(part) for part in (
                    row['performed_on'],
                    f'{row["weight_kg"]:g}kg' if row['weight_kg'] is not None else '',
                    f'x{row["reps"]}' if row['reps'] else '',
                    f'RIR{row["rir"]:g}' if row['rir'] is not None else '',
                ) if part)
            )
    for slug, entry in loads.items():
        entry['registros'] = entry['registros'][-6:]
        snapshot = snapshots.get(slug)
        if snapshot:
            entry['tendencia'] = snapshot.trend_signal

    sessions = PublicWorkoutTrainingSession.objects.filter(
        account=account, completed_at__gte=timezone.now() - timedelta(days=28),
    ).order_by('completed_at')
    frequency = [f'{timezone.localtime(s.completed_at).date().isoformat()} ({s.day_id})' for s in sessions]

    return {
        'today': timezone.localdate().isoformat(),
        'profile': serialize_training_profile(profile) if profile else None,
        'program': {
            key: tree.get(key)
            for key in ('program_label', 'started_on', 'weeks', 'periodization', 'cardio') if tree.get(key)
        },
        'days': days,
        'loads': loads,
        'frequency': frequency,
        'catalog': '\n'.join(
            f'{slug}: {label}' for slug, label in PublicWorkoutMovement.objects.filter(
                status=PublicWorkoutMovementStatus.ACTIVE,
            ).order_by('slug').values_list('slug', 'label_pt')[:600]
        ),
    }


# --- desfazer, publicar, descartar ----------------------------------------

def _locked_draft(account, slug) -> PublicWorkoutProgramDraft:
    draft = PublicWorkoutProgramDraft.objects.select_for_update().filter(
        account=account, slug=slug, status=PublicWorkoutProgramDraftStatus.PENDING_REVIEW,
    ).first()
    if draft is None:
        raise ProgramEditError('Não há rascunho aberto. Recarregue a tela.')
    if is_running(draft):
        raise ProgramEditError('Espere o pedido atual terminar.')
    return draft


def set_change_undone(*, account, slug: str, change_id: str, undone: bool) -> None:
    with transaction.atomic():
        draft = _locked_draft(account, slug)
        chain, _, _ = _replay(draft)
        owner = next((r for r in chain if any(c['id'] == change_id for c in r.changes)), None)
        if owner is None:
            raise ProgramEditError('Essa mudança não pode mais ser desfeita.')
        for request in chain:
            for change in request.changes:
                if change['id'] == change_id:
                    change['undone'] = undone
        tree, records = apply_changes(chain[0].payload_before, _chain_changes(chain))
        _remember_titles(_chain_changes(chain), records)
        draft.payload = strip_tree(tree)
        draft.save(update_fields=['payload', 'updated_at'])
        for request in chain:
            request.save(update_fields=['changes', 'updated_at'])


def publish(*, account, slug: str, staff_username: str) -> PublicWorkoutProgram:
    with transaction.atomic():
        draft = _locked_draft(account, slug)
        blocker = publish_blocker(draft, _active_program(slug))
        if blocker:
            raise ProgramEditError(blocker)
        try:
            program = approve_and_publish_draft(draft_id=draft.pk, reviewed_by=None)
        except ProgramDraftReviewError as exc:
            raise ProgramEditError(str(exc)) from exc
        _record_coach(draft.pk, staff_username)
    return program


def _record_coach(draft_id: int, staff_username: str) -> None:
    PublicWorkoutProgramDraft.objects.filter(pk=draft_id).update(reviewed_by_staff=staff_username[:80])


def publish_blocker(draft, active) -> str:
    """Por que este rascunho não pode ser publicado, ou vazio."""
    if draft.base_program_id and (active is None or active.pk != draft.base_program_id):
        return 'Outra versão foi publicada depois deste rascunho. Descarte e comece de novo.'
    if not draft.payload.get('days'):
        return 'O treino ainda não tem nenhum dia.'
    errors = validate_result(draft.payload)
    if errors:
        return f'O treino está incompleto: {errors[0]}.'
    if active is not None and draft.payload == active.payload:
        return 'Nada mudou em relação ao treino publicado.'
    return ''


def discard(*, account, slug: str, staff_username: str) -> None:
    with transaction.atomic():
        draft = PublicWorkoutProgramDraft.objects.select_for_update().filter(
            account=account, slug=slug, status=PublicWorkoutProgramDraftStatus.PENDING_REVIEW,
        ).first()
        if draft is None:
            return
        draft.edit_requests.filter(status=PublicWorkoutProgramEditStatus.RUNNING).update(
            status=PublicWorkoutProgramEditStatus.FAILED, error='Rascunho descartado.', updated_at=timezone.now(),
        )
        reject_program_draft(draft_id=draft.pk, reviewed_by=None, reason='Descartado no app.')
        _record_coach(draft.pk, staff_username)


# --- tela ------------------------------------------------------------------

def builder_state(*, account, slug: str) -> dict:
    """Tudo que a tela de montagem mostra, num lugar só."""
    active = _active_program(slug)
    draft = pending_draft(account, slug)
    expire_stale_requests(draft)
    records, tree, locked_history = [], None, False
    last = running = None
    if draft is not None:
        chain, tree, records = _replay(draft)
        last = draft.edit_requests.order_by('-created_at', '-pk').first()
        running = last if last and last.status == PublicWorkoutProgramEditStatus.RUNNING else None
        locked_history = not chain and draft.edit_requests.filter(
            status=PublicWorkoutProgramEditStatus.DONE,
        ).exclude(changes=[]).exists()
    elif active is not None:
        tree = annotate(active.payload)
    return {
        'active': active,
        'draft': draft,
        'tree': tree,
        'records': records,
        'last_request': last,
        'running': running,
        'locked_history': locked_history,
        'publish_blocker': publish_blocker(draft, active) if draft is not None else '',
        'has_profile': get_training_profile(account_id=account.pk) is not None,
    }
