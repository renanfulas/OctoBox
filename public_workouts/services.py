"""
ARQUIVO: regra de negocio do corredor sem HTTP/CLI — avaliacao fisica,
leitura/publicacao de programa (S1, Onda A1 Fatia A) e, a partir da Onda A1
Fatia B, pacote do aluno (S2) e registro de carga (S3).

POR QUE ELE EXISTE:
- tanto a view JSON (student_app/views) quanto o management command
  precisam do mesmo calculo de relatorio — fica num so lugar, testavel
  sem subir servidor nem Django admin.
- S1/S2/S3 sao as assinaturas CONGELADAS na Onda S0 (D.5) — Frente B ja
  programava contra elas desde o dia 1, primeiro via o stub em
  services_stub.py (removido nesta onda: as tres ja sao reais), agora
  contra esta implementacao de verdade.

PONTOS CRITICOS:
- `_validate_plan_slug` consulta o catalogo estatico e, fora dele, o
  programa ativo no banco — independente da view; nao deve importar
  `student_app.views` nem modelos de TENANT_APPS.
- get_active_program/publish_program/build_student_package/record_load
  rodam no schema `public`, SEM tenant (mesmo motivo do resto do app — ver
  models.py). Nunca importam nada de TENANT_APPS: quem monta o payload a
  partir de dado de tenant (a Onda A2, via parser de IA) resolve isso ANTES
  de chamar publish_program.
- S2/S3 identificam a pessoa por `account_id` (PublicWorkoutAccount.pk),
  NUNCA `student_identity_id` — decisao escrita entre as duas frentes na
  Onda A1 Fatia B (D.5): a maioria dos clientes do corredor nao e aluna de
  box. Quem tambem for aluno de box ja carrega essa referencia fraca em
  `account.student_identity_id` (Onda B1) — nao duplicada aqui.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, connection
from django.db import models as django_models
from django.db import transaction
from django.utils import timezone

from .catalog import PUBLIC_WORKOUT_LIBRARY
from .formulas import (
    Sex,
    classify_bmi,
    classify_body_fat,
    classify_whr,
    compute_bmi,
    compute_whr,
    estimate_body_fat_jackson_pollock_3site,
    estimate_body_fat_jackson_pollock_7site,
    estimate_body_fat_navy,
)

logger = logging.getLogger(__name__)

from .models import (
    PublicWorkoutAccount,
    PublicWorkoutAssessment,
    PublicWorkoutLoadLog,
    PublicWorkoutLoadLogAchievementKind,
    PublicWorkoutLoadLogSetRole,
    PublicWorkoutMealPlan,
    PublicWorkoutMovement,
    PublicWorkoutMovementModality,
    PublicWorkoutMovementStatus,
    PublicWorkoutNutritionProfile,
    PublicWorkoutPayment,
    PublicWorkoutPhysicalRestrictionTag,
    PublicWorkoutProgram,
    PublicWorkoutProgramDraft,
    PublicWorkoutProgramDraftSource,
    PublicWorkoutProgramDraftStatus,
    PublicWorkoutTier,
    PublicWorkoutTrainingExperience,
    PublicWorkoutTrainingGoal,
    PublicWorkoutTrainingLocation,
    PublicWorkoutTrainingProfile,
)
from .nutrition_schema import assert_valid_payload as assert_valid_nutrition_payload
from .one_rep_max import estimate_one_rep_max
from .progress_eligibility import _PERSONAL_RECORD_ROLES
from .progress_snapshot import build_progress_snapshots
from .schema import assert_valid_payload


class UnknownPlanSlugError(ValueError):
    pass


def is_known_plan_slug(plan_slug: str) -> bool:
    """Catalogo fixo OU aluno com programa ativo publicado — o mesmo criterio
    de `_synthesize_public_workout_plan` na view: aluno novo, aprovado pelo
    fluxo de anamnese (ex.: giulia, willy), existe so no banco. Sem isto a
    pagina dele abria, mas nenhuma avaliacao podia ser lancada."""
    if plan_slug in PUBLIC_WORKOUT_LIBRARY:
        return True
    return get_active_program(slug=plan_slug) is not None


def _validate_plan_slug(plan_slug: str) -> None:
    if not is_known_plan_slug(plan_slug):
        raise UnknownPlanSlugError(f'Plano publico desconhecido: {plan_slug!r}')


class AssessmentValueError(ValueError):
    """Levantada quando weight_kg da avaliacao esta fora da faixa aceita —
    mesmo espirito de LoadValueError (erro de digitacao, nao julgamento de
    treino). Vale pros dois caminhos que chamam record_assessment (management
    command do treinador e o endpoint de autoavaliacao online, Onda A3/B4) —
    peso corporal <= 0 nao e um numero valido em nenhum dos dois."""


def record_assessment(
    *,
    plan_slug: str,
    measured_at,
    weight_kg=None,
    body_fat_percent=None,
    body_fat_source: str = '',
    measurements: dict | None = None,
    notes: str = '',
    sex: str = '',
    height_cm=None,
    idempotency_key: str | None = None,
) -> dict:
    """Grava uma avaliação. Com `idempotency_key` (fila offline, F2), o
    reenvio devolve a linha já gravada em vez de duplicar. A recuperação
    filtra também pelo `plan_slug`: uma chave de outro aluno nunca devolve a
    avaliação dele — cai no IntegrityError original."""
    _validate_plan_slug(plan_slug)
    if idempotency_key:
        existing = PublicWorkoutAssessment.objects.filter(
            idempotency_key=idempotency_key, plan_slug=plan_slug,
        ).first()
        if existing is not None:
            return _serialize(existing)
    if weight_kg is not None and weight_kg <= 0:
        raise AssessmentValueError(f'weight_kg deve ser positivo: {weight_kg!r}')
    if sex and sex not in _VALID_SEXES:
        raise AssessmentValueError(f"sex deve ser 'F' ou 'M': {sex!r}")
    if height_cm is not None and not 0 < height_cm < 300:
        raise AssessmentValueError(f'height_cm fora da faixa: {height_cm!r}')
    # Mesma normalizacao de record_load (performed_on) — .objects.create()
    # NAO converte string pra date no atributo em memoria (so' na escrita
    # SQL); sem isso, _serialize() abaixo quebra em .isoformat() quando o
    # chamador manda measured_at como string (o caso comum vindo de JSON).
    if isinstance(measured_at, str):
        measured_at = date.fromisoformat(measured_at)
    try:
        # Savepoint: o IntegrityError não envenena a transação de quem chama
        # antes da consulta de recuperação (mesmo motivo de record_load).
        with transaction.atomic():
            assessment = PublicWorkoutAssessment.objects.create(
                plan_slug=plan_slug,
                measured_at=measured_at,
                weight_kg=weight_kg,
                body_fat_percent=body_fat_percent,
                body_fat_source=body_fat_source,
                measurements=measurements or {},
                notes=notes,
                sex=sex or '',
                height_cm=height_cm,
                idempotency_key=idempotency_key or None,
            )
    except IntegrityError:
        if not idempotency_key:
            raise
        assessment = PublicWorkoutAssessment.objects.filter(
            idempotency_key=idempotency_key, plan_slug=plan_slug,
        ).first()
        if assessment is None:
            raise
    return _serialize(assessment)


def list_assessments(*, plan_slug: str):
    return list(PublicWorkoutAssessment.objects.filter(plan_slug=plan_slug).order_by('measured_at'))


_PRESENCIAL_SKINFOLD_SOURCES = ('skinfold_jp7', 'skinfold_jp3')
_VALID_SEXES = (Sex.FEMALE, Sex.MALE)
SKINFOLD_KEYS = ('peitoral', 'axilar', 'triceps', 'subescapular', 'abdomen', 'iliaca', 'coxa')


def assessment_profile(assessments) -> dict:
    """Sexo e altura mais recentes gravados nas avaliacoes (lista em ordem de
    `measured_at`). Cada campo e resolvido sozinho: a ultima avaliacao pode
    ter so o sexo e uma anterior, a altura."""
    sex, height_cm = '', None
    for assessment in reversed(assessments):
        if not sex and assessment.sex:
            sex = assessment.sex
        if height_cm is None and assessment.height_cm is not None:
            height_cm = _num(assessment.height_cm)
        if sex and height_cm is not None:
            break
    return {'sex': sex or None, 'height_cm': height_cm}


def resolve_assessment_profile(*, plan_slug: str, plan_sex: str | None, plan_height_cm) -> dict:
    """Sexo/altura que valem pra este aluno: o catalogo fixo vence (hoje so
    Franciele e Rafael), senao o que ficou gravado na avaliacao mais recente."""
    stored = assessment_profile(list_assessments(plan_slug=plan_slug))
    return {
        'sex': plan_sex or stored['sex'],
        'height_cm': _num(plan_height_cm) if plan_height_cm else stored['height_cm'],
    }


# "Dobras (mm): triceps=20.0, ..." (comando presencial e autoavaliacao) ou
# "Dobras cutâneas JP7 em mm: peitoral=10, ..." (avaliacoes inseridas direto
# no banco, como as de giulia/willy em 12/10/2026).
_SKINFOLD_NOTE_RE = re.compile(r'Dobras[^:\n]*:\s*([^\n]+)')
_SKINFOLD_VALUE_RE = re.compile(r'([a-z]+)=(\d+(?:\.\d+)?)')


def parse_skinfold_note(notes: str) -> dict:
    """Dobras gravadas no texto da avaliacao (as dobras nunca tiveram coluna
    propria) — aceita os dois formatos acima."""
    match = _SKINFOLD_NOTE_RE.search(notes or '')
    if not match:
        return {}
    return {key: float(value) for key, value in _SKINFOLD_VALUE_RE.findall(match.group(1))}


def skinfold_body_fat(*, sex: str, age: float, skinfolds: dict) -> tuple[float | None, str]:
    """%gordura por dobras cutaneas: 7 pontos de Jackson-Pollock quando as 7
    estao presentes (mais preciso), senao os 3 pontos do sexo (triceps/
    iliaca/coxa na mulher, peitoral/abdomen/coxa no homem). `(None, '')` sem
    dobras suficientes ou com resultado fora da faixa fisiologica."""
    septet = tuple(skinfolds.get(key) for key in SKINFOLD_KEYS)
    if all(value is not None for value in septet):
        body_fat = estimate_body_fat_jackson_pollock_7site(
            sex=sex,
            age=age,
            chest_mm=septet[0],
            midaxillary_mm=septet[1],
            triceps_mm=septet[2],
            subscapular_mm=septet[3],
            abdomen_mm=septet[4],
            suprailiac_mm=septet[5],
            thigh_mm=septet[6],
        )
        if body_fat is not None:
            return body_fat, 'skinfold_jp7'

    trio_keys = ('triceps', 'iliaca', 'coxa') if sex == Sex.FEMALE else ('peitoral', 'abdomen', 'coxa')
    trio = tuple(skinfolds.get(key) for key in trio_keys)
    if all(value is not None for value in trio):
        body_fat = estimate_body_fat_jackson_pollock_3site(
            sex=sex, age=age, fold_a_mm=trio[0], fold_b_mm=trio[1], fold_c_mm=trio[2]
        )
        if body_fat is not None:
            return body_fat, 'skinfold_jp3'
    return None, ''


def has_presencial_skinfold_assessment(*, plan_slug: str) -> bool:
    """True quando o plano tem pelo menos 1 avaliacao com dobra cutanea
    lancada pelo treinador (via add_public_workout_assessment) — o sinal
    que libera o proprio aluno a lancar dobras sozinho pela pagina daqui
    pra frente (decisao do Renan: so confia na tecnica de pinca do aluno
    depois de ele ja ter sido calibrado presencialmente pelo menos uma
    vez). Usado tanto por build_report (pro front saber se mostra a
    secao) quanto por PublicWorkoutRecordAssessmentView (pra revalidar no
    servidor — nunca confia num flag que o cliente mandou)."""
    return PublicWorkoutAssessment.objects.filter(
        plan_slug=plan_slug, body_fat_source__in=_PRESENCIAL_SKINFOLD_SOURCES
    ).exists()


def _num(value) -> float | None:
    if value is None:
        return None
    return float(value)


def _serialize(assessment: PublicWorkoutAssessment) -> dict:
    return {
        'id': assessment.id,
        'measured_at': assessment.measured_at.isoformat(),
        'weight_kg': _num(assessment.weight_kg),
        'body_fat_percent': _num(assessment.body_fat_percent),
        'measurements': assessment.measurements,
        'notes': assessment.notes,
    }


def _delta(first: float | None, last: float | None) -> float | None:
    if first is None or last is None:
        return None
    return round(last - first, 2)


def build_report(*, plan_slug: str, sex: str | None, height_cm: float | None) -> dict:
    """Monta o payload completo consumido pela aba Avaliacoes e pelo relatorio.

    `sex`/`height_cm` vem da config do plano (PublicWorkoutPlan) quando ela
    declara; senao, do que ficou gravado na avaliacao mais recente
    (`assessment_profile`) — e o que da o relatorio completo (IMC, RCQ,
    %gordura) a todo aluno avaliado por dobras, nao so aos do catalogo.
    """
    assessments = list_assessments(plan_slug=plan_slug)
    serialized = [_serialize(a) for a in assessments]
    skinfold_self_report_unlocked = any(a.body_fat_source in _PRESENCIAL_SKINFOLD_SOURCES for a in assessments)

    if not assessments:
        return {
            'assessments': [],
            'summary': None,
            'indicators': None,
            'skinfold_self_report_unlocked': False,
            'hero_text': None,
        }

    first, last = assessments[0], assessments[-1]
    profile = assessment_profile(assessments)
    sex = sex or profile['sex']
    height_cm = height_cm or profile['height_cm']

    measurement_keys = sorted({key for a in assessments for key in a.measurements})
    measurement_deltas = {}
    for key in measurement_keys:
        first_val = _num(first.measurements.get(key))
        last_val = _num(last.measurements.get(key))
        if last_val is None:
            continue
        measurement_deltas[key] = {
            'current': last_val,
            'first': first_val,
            'delta': _delta(first_val, last_val),
        }

    summary = {
        'weight_kg': {
            'current': _num(last.weight_kg),
            'first': _num(first.weight_kg),
            'delta': _delta(_num(first.weight_kg), _num(last.weight_kg)),
        },
        'measurements': measurement_deltas,
        'first_date': first.measured_at.isoformat(),
        'last_date': last.measured_at.isoformat(),
        'count': len(assessments),
    }

    indicators = _build_indicators(first=first, last=last, sex=sex, height_cm=height_cm)

    return {
        'assessments': serialized,
        'summary': summary,
        'indicators': indicators,
        'skinfold_self_report_unlocked': skinfold_self_report_unlocked,
        # Gerado uma vez por assessment_hero_ai.py no momento em que a
        # avaliacao mais recente foi registrada (nunca aqui, em tempo de
        # leitura) — so' leitura de campo, nao chama IA. None quando nunca
        # foi gerado (avaliacao antiga, anterior a este campo) ou quando a
        # IA nao respondeu.
        'hero_text': last.hero_commentary or None,
    }


def _classification_dict(classification) -> dict:
    return {'label': classification.label, 'level': classification.level}


def _compute_indicator_values(*, assessment: PublicWorkoutAssessment, sex: str | None, height_cm: float | None) -> dict:
    """So os valores numericos (bmi/whr/body_fat_percent), sem classificacao
    nem `source` -- usado tanto pro indicador atual (_build_indicators)
    quanto pro calculo de delta desde a 1a avaliacao (Renan pediu
    "comparacao desde a 1a avaliacao em tudo", nao so no peso)."""
    measurements = assessment.measurements or {}
    waist = _num(measurements.get('cintura'))
    hip = _num(measurements.get('quadril'))
    neck = _num(measurements.get('pescoco'))
    weight = _num(assessment.weight_kg)

    bmi = compute_bmi(weight_kg=weight, height_cm=height_cm)
    whr = compute_whr(waist_cm=waist, hip_cm=hip) if sex else None

    bf_percent = _num(assessment.body_fat_percent)
    if bf_percent is None and sex and height_cm:
        bf_percent = estimate_body_fat_navy(sex=sex, height_cm=height_cm, waist_cm=waist, neck_cm=neck, hip_cm=hip)

    return {'bmi': bmi, 'whr': whr, 'body_fat_percent': bf_percent if sex else None}


def _build_indicators(
    *, first: PublicWorkoutAssessment, last: PublicWorkoutAssessment, sex: str | None, height_cm: float | None
) -> dict:
    last_values = _compute_indicator_values(assessment=last, sex=sex, height_cm=height_cm)
    first_values = (
        _compute_indicator_values(assessment=first, sex=sex, height_cm=height_cm)
        if first is not last
        else last_values
    )

    indicators: dict = {'bmi': None, 'whr': None, 'body_fat_percent': None}

    if last_values['bmi'] is not None:
        indicators['bmi'] = {
            'value': last_values['bmi'],
            'classification': _classification_dict(classify_bmi(last_values['bmi'])),
            'delta': _delta(first_values['bmi'], last_values['bmi']),
        }

    if last_values['whr'] is not None and sex:
        indicators['whr'] = {
            'value': last_values['whr'],
            'classification': _classification_dict(classify_whr(sex=sex, whr=last_values['whr'])),
            'delta': _delta(first_values['whr'], last_values['whr']),
        }

    if last_values['body_fat_percent'] is not None and sex:
        bf_source = last.body_fat_source or 'manual'
        if _num(last.body_fat_percent) is None:
            bf_source = 'navy_estimate'
        indicators['body_fat_percent'] = {
            'value': last_values['body_fat_percent'],
            'source': bf_source,
            'classification': _classification_dict(classify_body_fat(sex=sex, bf_percent=last_values['body_fat_percent'])),
            'delta': _delta(first_values['body_fat_percent'], last_values['body_fat_percent']),
        }

    return indicators


# ---------------------------------------------------------------------------
# S1 — Leitura do programa ativo (Onda A1 do CORDA). Assinatura congelada em
# D.5 desde a Onda S0 — Frente B ja consome isso contra services_stub.py.
# ---------------------------------------------------------------------------


def get_active_program(*, slug: str) -> dict | None:
    """Payload do programa ativo, ja resolvido. None se nao existe.
    Roda no schema public. Nunca toca TENANT_APPS."""
    program = PublicWorkoutProgram.objects.filter(slug=slug, is_active=True).first()
    if program is None:
        return None
    return program.payload


def _iter_movement_slugs(payload: dict):
    for day in payload.get('days', ()):
        for block in day.get('blocks', ()):
            for movement in block.get('movements', ()):
                slug = movement.get('movement_slug')
                if slug:
                    yield slug, movement.get('reference_url')


def build_movement_label_lookup(payload: dict) -> dict[str, str]:
    """Onda B3, item 1/2 — nome de exercicio em PT-BR pro template unico.

    `humanize_movement_slug` (templatetags) e' so um PALPITE mecanico
    ("barbell-bench-press" -> "Barbell bench press", em ingles, sem
    tradução real) — sempre foi documentado como fallback, de proposito,
    porque o template nao consultava PublicWorkoutMovement. Essa consulta
    e essa. `_ensure_movements_exist` (chamada por publish_program) ja
    garante que todo movement_slug de um programa publicado tem UMA linha
    aqui — na pior hipotese so o mesmo palpite mecanico (`status=pending`,
    label_pt=slug humanizado), na melhor um nome de verdade (extraido dos
    10 HTMLs legados pela Onda A0, `extract_movements_from_html`) — nunca
    uma consulta que "nao acha nada" pra um programa publicado de verdade.

    Uma query so (`filter(slug__in=...)`), nao uma por movimento: o
    payload pode repetir o mesmo movement_slug em blocos/dias diferentes.
    """
    slugs = {slug for slug, _ in _iter_movement_slugs(payload)}
    if not slugs:
        return {}
    return dict(PublicWorkoutMovement.objects.filter(slug__in=slugs).values_list('slug', 'label_pt'))


def _ensure_movements_exist(payload: dict) -> None:
    """Movimento desconhecido entra `pending` e nao bloqueia a publicacao
    (Onda A1, item 6). `modality` fica como 'strength' — melhor palpite
    disponivel aqui dentro (a maioria dos programas publicados por este
    corredor e musculacao, nao CrossFit — ver Onda A0), nao uma
    classificacao definitiva; `status=pending` sinaliza que precisa de
    revisao, igual ao extrator da Onda A0."""
    seen: dict[str, str | None] = {}
    for slug, reference_url in _iter_movement_slugs(payload):
        # payload pode repetir o mesmo movimento em blocos diferentes — fica
        # so com a primeira reference_url no-vazia encontrada.
        if slug not in seen or (not seen[slug] and reference_url):
            seen[slug] = reference_url

    existing_slugs = set(
        PublicWorkoutMovement.objects.filter(slug__in=seen.keys()).values_list('slug', flat=True)
    )
    to_create = [
        PublicWorkoutMovement(
            slug=slug,
            label_pt=slug.replace('-', ' ').capitalize(),
            reference_url=reference_url or '',
            modality=PublicWorkoutMovementModality.STRENGTH,
        )
        for slug, reference_url in seen.items()
        if slug not in existing_slugs
    ]
    if to_create:
        PublicWorkoutMovement.objects.bulk_create(to_create, ignore_conflicts=True)


def publish_program(*, slug: str, payload: dict) -> PublicWorkoutProgram:
    """Publica um novo snapshot de `slug` e ativa (D.2: o payload publicado
    e imutavel — nunca reescreve uma versao ja existente).

    Quem monta `payload` a partir de dado de TENANT_APPS (WeeklyWodPlan/
    WorkoutTemplate do box, ou o parser de IA da Onda A2) resolve isso
    ANTES de chamar esta funcao — publish_program em si roda so no schema
    public (mesma regra de get_active_program).
    """
    assert_valid_payload(payload)
    program_id = payload['program_id']

    _ensure_movements_exist(payload)

    with transaction.atomic():
        last_version = PublicWorkoutProgram.objects.filter(program_id=program_id).aggregate(
            django_models.Max('version')
        )['version__max']
        next_version = (last_version or 0) + 1

        PublicWorkoutProgram.objects.filter(slug=slug, is_active=True).update(is_active=False)

        program = PublicWorkoutProgram.objects.create(
            slug=slug,
            program_id=program_id,
            program_label=payload['program_label'],
            started_on=date.fromisoformat(payload['started_on']),
            weeks=payload['weeks'],
            version=next_version,
            is_active=True,
            payload=payload,
        )
        from public_workouts.models import PublicWorkoutSubscription, PublicWorkoutWorkItemType
        from public_workouts.operations import complete_onboarding_work_item

        subscription = PublicWorkoutSubscription.objects.filter(plan_slug=slug).first()
        if subscription is not None:
            completed_item = complete_onboarding_work_item(
                subscription=subscription,
                item_type=PublicWorkoutWorkItemType.TRAINING_PROGRAM,
            )
            if completed_item is None:
                logger.warning(
                    'curva_publication_without_work_item content_type=program content_id=%s subscription_id=%s',
                    program.pk, subscription.pk,
                )
            from public_workouts.operations import complete_block_renewal_work_items

            complete_block_renewal_work_items(subscription=subscription, published_program=program)
            from public_workouts.acquisition import record_funnel_event
            from public_workouts.models import PublicWorkoutAcquisitionSession
            from public_workouts.outbox import TOPIC_PROGRAM_READY, enqueue_outbox

            enqueue_outbox(
                topic=TOPIC_PROGRAM_READY, aggregate_type='program',
                aggregate_id=program.pk, version=program.version,
            )
            from public_workouts.models import PublicWorkoutPushSubscription
            from public_workouts.outbox import TOPIC_PROGRAM_PUSH_READY
            from public_workouts.push import configured as curva_push_configured

            if curva_push_configured() and PublicWorkoutPushSubscription.objects.filter(
                account_id=subscription.account_id, revoked_at__isnull=True,
            ).exists():
                enqueue_outbox(
                    topic=TOPIC_PROGRAM_PUSH_READY, aggregate_type='program',
                    aggregate_id=program.pk, version=program.version,
                )
            record_funnel_event(
                'program_published',
                acquisition_session=PublicWorkoutAcquisitionSession.objects.filter(
                    subscription=subscription,
                ).first(),
                account=subscription.account, subscription=subscription, tier=subscription.tier,
            )
        return program


# ---------------------------------------------------------------------------
# Anamnese de treino + rascunhos de programa (D4 do plano de produto: coleta
# antes da IA existir; review-gate: NADA gerado por IA vira PublicWorkoutProgram
# sem aprovacao humana explicita — decisao confirmada do Renan, nao opcional).
# ---------------------------------------------------------------------------


class TrainingIntakeValidationError(ValueError):
    """Levantada quando a anamnese chega sem consentimento explicito ou com
    valor de escolha invalido — mesmo espirito de AssessmentValueError/
    LoadValueError (erro de entrada, nao julgamento de treino).

    NENHUMA linha de PublicWorkoutTrainingProfile existe sem passar por
    save_training_profile: e' a unica garantia de que
    consent_ai_processing_at nunca fica None numa anamnese que ja foi lida
    por program_generation_ai.py (N4/D2 do plano de produto — campos 6/7
    podem conter dado de saude sensivel indo pra API da Anthropic, exige
    consentimento separado do consentimento generico de cadastro)."""


def save_training_profile(
    *,
    account_id: int,
    goal: str,
    physical_restrictions: list[str],
    physical_restrictions_detail: str,
    training_experience: str,
    days_per_week: int,
    training_location: str,
    motivation: str,
    biggest_difficulty: str,
    consent_given: bool,
) -> PublicWorkoutTrainingProfile:
    """Cria ou atualiza (E12 — revalidacao futura reusa a mesma linha, nunca
    duplica) a anamnese de treino da conta. `update_or_create` de proposito:
    o OneToOneField ja' impede duplicata no banco, mas um segundo POST do
    mesmo aluno (revisao de resposta, ou o re-ask futuro de E12) deve
    atualizar a mesma linha, nunca levantar IntegrityError."""
    if not consent_given:
        raise TrainingIntakeValidationError('consentimento obrigatorio para usar a anamnese em geracao por IA')
    if goal not in PublicWorkoutTrainingGoal.values:
        raise TrainingIntakeValidationError(f'goal invalido: {goal!r}')
    if training_experience not in PublicWorkoutTrainingExperience.values:
        raise TrainingIntakeValidationError(f'training_experience invalido: {training_experience!r}')
    if training_location not in PublicWorkoutTrainingLocation.values:
        raise TrainingIntakeValidationError(f'training_location invalido: {training_location!r}')
    if not (1 <= days_per_week <= 7):
        raise TrainingIntakeValidationError(f'days_per_week fora da faixa 1-7: {days_per_week!r}')
    invalid_tags = set(physical_restrictions) - set(PublicWorkoutPhysicalRestrictionTag.values)
    if invalid_tags:
        raise TrainingIntakeValidationError(f'physical_restrictions com tag(s) invalida(s): {sorted(invalid_tags)!r}')

    profile, _created = PublicWorkoutTrainingProfile.objects.update_or_create(
        account_id=account_id,
        defaults={
            'goal': goal,
            'physical_restrictions': list(physical_restrictions),
            'physical_restrictions_detail': physical_restrictions_detail,
            'training_experience': training_experience,
            'days_per_week': days_per_week,
            'training_location': training_location,
            'motivation': motivation,
            'biggest_difficulty': biggest_difficulty,
            'consent_ai_processing_at': timezone.now(),
        },
    )
    return profile


class NutritionIntakeValidationError(ValueError):
    """Entrada nutricional sem consentimento ou sem informacao util."""


def save_nutrition_profile(
    *, account_id: int, comorbidades: str, alergias_restricoes: str,
    rotina_alimentar: str, preferencias: str, objetivo: str,
    medicamentos: str, historico: str, consent_given: bool,
) -> PublicWorkoutNutritionProfile:
    if not consent_given:
        raise NutritionIntakeValidationError('consentimento obrigatorio para tratar dados de saude')
    if not rotina_alimentar.strip() or not objetivo.strip():
        raise NutritionIntakeValidationError('rotina alimentar e objetivo sao obrigatorios')

    profile, _created = PublicWorkoutNutritionProfile.objects.update_or_create(
        account_id=account_id,
        defaults={
            'comorbidades': comorbidades.strip(),
            'alergias_restricoes': alergias_restricoes.strip(),
            'rotina_alimentar': rotina_alimentar.strip(),
            'preferencias': preferencias.strip(),
            'objetivo': objetivo.strip(),
            'medicamentos': medicamentos.strip(),
            'historico': historico.strip(),
            'consent_health_processing_at': timezone.now(),
            'consent_version': 'nutrition-v1',
        },
    )
    return profile


def get_training_profile(*, account_id: int) -> PublicWorkoutTrainingProfile | None:
    return PublicWorkoutTrainingProfile.objects.filter(account_id=account_id).first()


def serialize_training_profile(profile: PublicWorkoutTrainingProfile) -> dict:
    """Serializacao CRUA (chaves de enum — 'joelho', 'hypertrophy' — nunca o
    rotulo em PT-BR). Usada tanto pro snapshot congelado em
    PublicWorkoutProgramDraft.training_profile_snapshot (auditoria: "o que a
    IA viu" sobrevive mesmo se a anamnese for revalidada depois) quanto por
    flag_movements_against_restrictions (que casa contra as CHAVES das tags,
    nao contra rotulo). A conversao pra texto legivel em PT-BR pro prompt da
    IA fica em program_generation_ai.py, no ponto de uso — este modulo nunca
    importa nada de IA (ver test_never_calls_an_ai_provider)."""
    return {
        'goal': profile.goal,
        'physical_restrictions': list(profile.physical_restrictions),
        'physical_restrictions_detail': profile.physical_restrictions_detail,
        'training_experience': profile.training_experience,
        'days_per_week': profile.days_per_week,
        'training_location': profile.training_location,
        'motivation': profile.motivation,
        'biggest_difficulty': profile.biggest_difficulty,
    }


# Palavras-chave (em `movement_slug`, nao em `name` — slug e' sempre ASCII/
# kebab-case, forma mais estavel pra casar substring) associadas a cada tag
# de restricao — heuristica DETERMINISTICA e deliberadamente ampla (falso
# positivo custa 1 segundo de leitura extra na revisao; falso negativo nao
# piora nada que a revisao humana ja nao cobrisse sozinha).
_RESTRICTION_MOVEMENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    'joelho': ('agachamento', 'leg-press', 'afundo', 'avanco', 'extensora', 'stiff', 'passada', 'bulgaro'),
    'ombro': ('desenvolvimento', 'elevacao-lateral', 'supino', 'remada-alta', 'press', 'crucifixo'),
    'lombar': ('stiff', 'levantamento-terra', 'terra', 'remada-curvada', 'bom-dia', 'hiperextensao'),
    'quadril': ('agachamento', 'stiff', 'levantamento-terra', 'afundo', 'passada'),
    'punho_cotovelo': ('rosca', 'triceps', 'supino', 'desenvolvimento', 'francesa'),
    'tornozelo': ('agachamento', 'panturrilha', 'avanco', 'passada'),
}


def flag_movements_against_restrictions(*, payload: dict, physical_restrictions: list[str]) -> list[dict]:
    """Cruza as tags de restricao da anamnese com slug dos movimentos de um
    payload — reforco barato pro gate de revisao humana (a IA e' instruida a
    respeitar restricoes, mas instrucao seguida por LLM nao e' garantia; a
    revisao do Renan e' a garantia de verdade). So' aponta candidatos a olhar
    com mais atencao — nunca bloqueia nem remove nada do payload sozinho.
    Lista vazia (nunca None) quando nao ha restricao com heuristica conhecida
    ou nenhum movimento bate."""
    relevant = {
        tag: _RESTRICTION_MOVEMENT_KEYWORDS[tag] for tag in physical_restrictions if tag in _RESTRICTION_MOVEMENT_KEYWORDS
    }
    if not relevant:
        return []

    flags = []
    for slug, _reference_url in _iter_movement_slugs(payload):
        haystack = slug.lower()
        for tag, keywords in relevant.items():
            if any(keyword in haystack for keyword in keywords):
                flags.append({'movement_slug': slug, 'restriction_tag': tag})
    return flags


class ProgramDraftReviewError(ValueError):
    """Levantada quando approve_and_publish_draft/reject_program_draft e'
    chamado sobre um rascunho que ja' saiu de PENDING_REVIEW — dois cliques
    na mesma acao (ou dois revisores) nunca publica duas vezes nem sobrescreve
    uma rejeicao ja registrada."""


def create_program_draft(
    *,
    account_id: int,
    slug: str,
    payload: dict,
    source: str,
    ai_model: str = '',
    training_profile_snapshot: dict | None = None,
    base_program_id: int | None = None,
) -> PublicWorkoutProgramDraft:
    """Cria um rascunho PENDING_REVIEW — NUNCA chama publish_program daqui
    (D.2, frase 2 continua valendo: nada vira PublicWorkoutProgram sem
    aprovacao humana explicita, ver approve_and_publish_draft). Nao valida
    schema aqui de proposito: quem chama (admin form ou o modulo de IA) ja'
    validou antes de chegar nesta funcao, e approve_and_publish_draft valida
    de novo (assert_valid_payload, dentro do publish_program existente) como
    ultima trava antes de publicar de verdade — validar 3x seria ruido, 2x e'
    o padrao que PublicWorkoutMealPlanAdmin ja' usa (form + service).

    `.create()` isolado no proprio `transaction.atomic()` (savepoint) —
    mesma pegadinha que `record_load` ja documenta: a constraint parcial
    (`unique_pending_review_draft_per_account_slug`) pode levantar
    IntegrityError esperado (clique duplo em "Gerar rascunho com IA"), e
    sem o savepoint isso "envenena" a transacao inteira do request/teste
    ate o rollback — qualquer query depois do except (inclusive so'
    renderizar a changelist do admin de volta) levantaria
    TransactionManagementError em vez do fluxo normal de erro."""
    with transaction.atomic():
        return PublicWorkoutProgramDraft.objects.create(
            account_id=account_id,
            slug=slug,
            payload=payload,
            source=source,
            ai_model=ai_model,
            training_profile_snapshot=training_profile_snapshot or {},
            base_program_id=base_program_id,
        )


def generate_ai_draft_for_subscription(subscription) -> tuple[str, str]:
    """Mesma logica de PublicWorkoutSubscriptionAdmin.generate_ai_draft,
    fatorada pra ser chamada tambem do cockpit do treinador (ficha do
    aluno) sem duplicar o fluxo em dois lugares -- resultado
    ('error'|'success', mensagem) pra quem chama decidir como exibir.
    """
    from .program_generation_ai import generate_program_draft_payload

    if not subscription.plan_slug:
        return 'error', 'defina plan_slug antes de gerar.'

    profile = get_training_profile(account_id=subscription.account_id)
    if profile is None:
        return 'error', 'aluno ainda não respondeu à anamnese.'

    training_profile_dict = serialize_training_profile(profile)
    known_slugs = list(
        PublicWorkoutMovement.objects.filter(status=PublicWorkoutMovementStatus.ACTIVE).values_list(
            'slug', flat=True,
        )
    )
    payload, model = generate_program_draft_payload(
        training_profile=training_profile_dict,
        tier=subscription.tier,
        plan_slug=subscription.plan_slug,
        known_movement_slugs=known_slugs,
    )
    if payload is None:
        return (
            'error',
            'geração falhou (sem chave configurada, timeout, ou saída inválida — '
            'ver logs). Monte manualmente como antes.',
        )

    try:
        create_program_draft(
            account_id=subscription.account_id,
            slug=subscription.plan_slug,
            payload=payload,
            source=PublicWorkoutProgramDraftSource.AI_GENERATED,
            ai_model=model,
            training_profile_snapshot=training_profile_dict,
        )
    except IntegrityError:
        return 'error', 'já existe rascunho pendente para este slug — revise-o antes de gerar outro.'

    return 'success', 'rascunho gerado — revise em "Rascunhos de programa" antes de publicar.'


def _resolve_stable_program_id(*, slug: str) -> str:
    """program_id precisa ser ESTAVEL por slug pra `version` continuar
    contando certo entre programas sucessivos do mesmo aluno: publish_program
    calcula `next_version` via Max(version) WHERE program_id=X (ver acima) —
    um program_id novo a cada aprovacao reseta a contagem pra 1, mesmo sendo
    o 2o/3o programa real da pessoa (ex.: um program_id carimbado com a data
    da geracao criaria um program_id diferente a cada rascunho). Reusa o
    program_id do ultimo PublicWorkoutProgram ja publicado pra este slug
    (qualquer versao, ativa ou nao); sem nenhum ainda publicado, cai num
    default estavel que toda aprovacao futura pra este slug vai encontrar e
    reusar. Chamado de approve_and_publish_draft — nunca confia no
    program_id que veio dentro do payload do rascunho (IA ou digitado a
    mao), o mesmo espirito de determinismo ja aplicado a `started_on`/
    `schema_version` em program_generation_ai.py."""
    latest = PublicWorkoutProgram.objects.filter(slug=slug).order_by('-version').first()
    if latest is not None:
        return latest.program_id
    return f'{slug}-program'


def approve_and_publish_draft(*, draft_id: int, reviewed_by) -> PublicWorkoutProgram:
    """Aprova um rascunho PENDING_REVIEW e publica de verdade — chama o
    publish_program JA EXISTENTE e NAO MODIFICADO (zero risco de regressao
    pro caminho de publicacao manual que management commands/testes ja'
    usam). `select_for_update` (mesmo padrao de activate_program_version)
    fecha a janela entre dois cliques simultaneos em "Aprovar e publicar" no
    mesmo rascunho."""
    with transaction.atomic():
        draft = PublicWorkoutProgramDraft.objects.select_for_update().get(pk=draft_id)
        if draft.status != PublicWorkoutProgramDraftStatus.PENDING_REVIEW:
            raise ProgramDraftReviewError(
                f'rascunho {draft_id} nao esta pendente de revisao (status={draft.status!r})'
            )
        if draft.base_program_id is not None:
            base_program = PublicWorkoutProgram.objects.select_for_update().filter(
                pk=draft.base_program_id, slug=draft.slug,
            ).first()
            if base_program is None or not base_program.is_active:
                raise ProgramDraftReviewError(
                    'A versão de origem deixou de ser ativa. Refaça a revisão a partir do programa atual.'
                )

        payload = dict(draft.payload)
        payload['program_id'] = _resolve_stable_program_id(slug=draft.slug)

        program = publish_program(slug=draft.slug, payload=payload)

        draft.status = PublicWorkoutProgramDraftStatus.APPROVED
        draft.reviewed_by = reviewed_by
        draft.reviewed_at = timezone.now()
        draft.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'updated_at'])

    return program


def reject_program_draft(*, draft_id: int, reviewed_by, reason: str = '') -> PublicWorkoutProgramDraft:
    """Rejeita um rascunho PENDING_REVIEW sem tocar em PublicWorkoutProgram —
    fallback e' literalmente o status quo (Renan monta/corrige por fora)."""
    with transaction.atomic():
        draft = PublicWorkoutProgramDraft.objects.select_for_update().get(pk=draft_id)
        if draft.status != PublicWorkoutProgramDraftStatus.PENDING_REVIEW:
            raise ProgramDraftReviewError(
                f'rascunho {draft_id} nao esta pendente de revisao (status={draft.status!r})'
            )
        draft.status = PublicWorkoutProgramDraftStatus.REJECTED
        draft.reviewed_by = reviewed_by
        draft.reviewed_at = timezone.now()
        draft.rejection_reason = reason
        draft.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'rejection_reason', 'updated_at'])
    return draft


def require_nutrition_tier(subscription) -> bool:
    """D.4 (Entrega 6, Fase 4): gate de acesso a nutricao — a regra vive
    num unico lugar, chamada por toda view de nutricao ANTES de qualquer
    query de conteudo. Quem chama devolve 404 (nunca 403 — 403 confirmaria
    que existe conteudo de nutricao pra aquela conta, mesma regra de A1)."""
    return subscription.tier in (PublicWorkoutTier.COMPLETO, PublicWorkoutTier.PREMIUM)


def get_active_meal_plan(*, account_id: int) -> dict | None:
    """Payload do plano alimentar ativo da conta, ja resolvido. None se a
    conta nunca teve um plano publicado. Mesmo contrato de get_active_program."""
    meal_plan = PublicWorkoutMealPlan.objects.filter(account_id=account_id, is_active=True).first()
    if meal_plan is None:
        return None
    return meal_plan.payload


def publish_meal_plan(*, account_id: int, payload: dict, authored_by) -> PublicWorkoutMealPlan:
    """Publica um novo snapshot de plano alimentar pra `account_id` e ativa
    (D.6: o payload publicado e imutavel — nunca reescreve uma versao ja
    existente). Mesmo padrao de publish_program, por account em vez de slug
    (o plano alimentar nunca tem link publico compartilhavel)."""
    assert_valid_nutrition_payload(payload)

    with transaction.atomic():
        last_version = PublicWorkoutMealPlan.objects.filter(account_id=account_id).aggregate(
            django_models.Max('version')
        )['version__max']
        next_version = (last_version or 0) + 1

        PublicWorkoutMealPlan.objects.filter(account_id=account_id, is_active=True).update(is_active=False)

        meal_plan = PublicWorkoutMealPlan.objects.create(
            account_id=account_id,
            version=next_version,
            is_active=True,
            authored_by=authored_by,
            payload=payload,
        )
        from public_workouts.models import PublicWorkoutSubscription, PublicWorkoutWorkItemType
        from public_workouts.operations import complete_onboarding_work_item

        subscription = PublicWorkoutSubscription.objects.filter(account_id=account_id).first()
        if subscription is not None:
            completed_item = complete_onboarding_work_item(
                subscription=subscription,
                item_type=PublicWorkoutWorkItemType.NUTRITION_PLAN,
            )
            if completed_item is None:
                logger.warning(
                    'curva_publication_without_work_item content_type=meal_plan content_id=%s subscription_id=%s',
                    meal_plan.pk, subscription.pk,
                )
            from public_workouts.acquisition import record_funnel_event
            from public_workouts.models import PublicWorkoutAcquisitionSession
            from public_workouts.outbox import TOPIC_MEAL_PLAN_READY, enqueue_outbox

            enqueue_outbox(
                topic=TOPIC_MEAL_PLAN_READY, aggregate_type='meal_plan',
                aggregate_id=meal_plan.pk, version=meal_plan.version,
            )
            record_funnel_event(
                'meal_plan_published',
                acquisition_session=PublicWorkoutAcquisitionSession.objects.filter(
                    subscription=subscription,
                ).first(),
                account=subscription.account, subscription=subscription, tier=subscription.tier,
            )
        return meal_plan


def activate_program_version(*, slug: str, program_id: str, version: int) -> PublicWorkoutProgram:
    """Ativa uma versao ja publicada (ex.: reverter v2 -> v1). Nunca cria
    linha nova — so troca qual `is_active=True` (Pronto quando #1 da A1:
    'publicar v2 e voltar pra v1 e UPDATE de uma coluna')."""
    with transaction.atomic():
        target = PublicWorkoutProgram.objects.select_for_update().get(
            slug=slug, program_id=program_id, version=version
        )
        PublicWorkoutProgram.objects.filter(slug=slug, is_active=True).exclude(pk=target.pk).update(is_active=False)
        target.is_active = True
        target.save(update_fields=['is_active'])
    return target


def _serialize_program_version(program: PublicWorkoutProgram) -> dict:
    return {
        'version': program.version,
        'program_id': program.program_id,
        'program_label': program.program_label,
        'started_on': program.started_on.isoformat(),
        'weeks': program.weeks,
        'is_active': program.is_active,
        'created_at': program.created_at.isoformat(),
    }


def list_program_versions(*, slug: str) -> list[dict]:
    """Todas as versoes publicadas de `slug`, mais recente primeiro (Onda
    B4, fatia adiantada — as linhas ja existem no banco desde a Onda A1,
    isto e' so a leitura que faltava).

    So os campos denormalizados de PublicWorkoutProgram, nunca `payload`:
    isto e' pra LISTAR versoes, nao pra renderizar o programa inteiro (quem
    quer o programa de verdade usa get_active_program). Lista vazia (nunca
    None) quando `slug` nunca foi publicado. Roda no schema public, mesma
    regra do resto do modulo."""
    programs = PublicWorkoutProgram.objects.filter(slug=slug).order_by('-version')
    return [_serialize_program_version(program) for program in programs]


# ---------------------------------------------------------------------------
# S2/S3 — Pacote do aluno e escrita de carga (Onda A1, Fatia B). Assinaturas
# re-congeladas em D.5 nesta mesma onda: `account_id` no lugar de
# `student_identity_id` (ver docstring do modulo e nota de decisao na
# secao A1 do CORDA).
# ---------------------------------------------------------------------------


_DEFAULT_MAX_WEIGHT_KG = Decimal('1000')  # decisao do Renan — teto de 1 tonelada.
_MAX_REPS = 999
_MAX_RIR = Decimal('99.9')


class LoadValueError(ValueError):
    """Levantada quando weight_kg/reps/rir esta fora da faixa aceita — erro
    de digitacao ou dado absurdo, nao julgamento de treino. Deteccao
    estatistica de outlier de verdade (comparar com o historico do proprio
    atleta) e trabalho da Onda A3 (mesmo escopo de
    estimate_one_rep_max/deteccao de plato), nao esta faixa ampla aqui."""


class LoadCorrectionNotFoundError(ValueError):
    """Levantada quando `supersedes_idempotency_key` nao aponta pra um
    registro existente NESTA conta — nunca revela se o registro existe em
    OUTRA conta (mesma postura de 404 do resto do S3: nao ha slug pra
    esconder aqui, mas tambem nao ha por que confirmar existencia cruzada
    de conta)."""


class LoadCorrectionConflictError(Exception):
    """Levantada quando o alvo da correcao ja foi corrigido por outra
    operacao (is_active=False) — retentativa dupla, duas abas, ou duas
    correcoes concorrentes. HTTP 409, nunca 400: o payload em si e'
    valido, o que mudou foi o ESTADO do alvo entre o aluno abrir o
    registro pra corrigir e confirmar."""


def _validate_load_values(*, weight_kg, reps, rir) -> None:
    # NAO exige weight_kg ou reps preenchido: o plano
    # curva-carga-completa-reps-rir-recorde propos essa exigencia (§1.3),
    # mas test_load_log.py::test_movement_without_reps_gets_no_one_rep_max_entry
    # ja cobre um caso real de weight_kg=None + reps=None (movimento
    # isometrico tipo prancha, sem peso nem repeticao quantificavel — so a
    # existencia do registro na data importa). Implementar a exigencia
    # quebraria esse caso já em produção; ver nota na PR/plano.
    if weight_kg is not None:
        # .is_finite() fecha um gap real: json.loads aceita o literal
        # `NaN` (extensao nao-padrao), e Decimal('NaN') comparado com < 0
        # levanta InvalidOperation em vez de retornar False — sem este
        # check, um payload com weight_kg=NaN vira 500, nao 400.
        if not weight_kg.is_finite():
            raise LoadValueError(f'weight_kg precisa ser um numero finito: {weight_kg!r}')
        if weight_kg < 0:
            raise LoadValueError(f'weight_kg nao pode ser negativo: {weight_kg!r}')
        max_weight_kg = Decimal(str(getattr(settings, 'PUBLIC_WORKOUT_MAX_WEIGHT_KG', _DEFAULT_MAX_WEIGHT_KG)))
        if weight_kg > max_weight_kg:
            raise LoadValueError(f'weight_kg {weight_kg!r} acima do teto aceito ({max_weight_kg} kg)')
    if reps is not None:
        # bool e subclasse de int em Python — isinstance(True, int) e True,
        # entao o cheque de bool precisa vir ANTES do cheque de int, senao
        # reps=true passaria como reps=1 silenciosamente.
        if isinstance(reps, bool) or not isinstance(reps, int):
            raise LoadValueError(f'reps precisa ser um numero inteiro: {reps!r}')
        if reps < 1 or reps > _MAX_REPS:
            raise LoadValueError(f'reps precisa estar entre 1 e {_MAX_REPS}: {reps!r}')
    if rir is not None:
        if not rir.is_finite():
            raise LoadValueError(f'rir precisa ser um numero finito: {rir!r}')
        if rir < 0 or rir > _MAX_RIR:
            raise LoadValueError(f'rir precisa estar entre 0 e {_MAX_RIR}: {rir!r}')


def _serialize_load_log(log: PublicWorkoutLoadLog) -> dict:
    return {
        'movement_slug': log.movement_slug,
        'weight_kg': float(log.weight_kg) if log.weight_kg is not None else None,
        'reps': log.reps,
        'rir': float(log.rir) if log.rir is not None else None,
        'performed_on': log.performed_on.isoformat(),
        'program_id': log.program_id or None,
        'week_in_program': log.week_in_program,
        'idempotency_key': log.idempotency_key,
        # Nao expoe supersedes/supersedes_id de proposito (evita N+1 --
        # ver docstring de correct_load): quem precisa saber "isto foi
        # corrigido" usa is_active, nunca precisa seguir o vinculo.
        'is_active': log.is_active,
        # set_role exposto so' pra tabela/historico completo mostrar
        # contexto (plano curva-grafico-hierarquia-e-set-role.md §2.2,
        # item 3 do mapa) -- nenhum consumidor de dict serializado toma
        # decisao de elegibilidade sozinho a partir disso; quem decide
        # "isso conta pra curva/tendencia/recorde" chama
        # progress_eligibility.py, nunca compara essa string direto.
        'set_role': log.set_role,
        # Fase 4 (§6.2): None ("sem evento") na maioria das linhas. Nunca
        # recalculado aqui -- so' devolve o que _lock_and_resolve_achievement
        # gravou na transacao de escrita (replay estavel num reenvio com a
        # mesma idempotency_key). delta_kg deriva na hora, nunca persistido
        # (evitaria os dois campos divergirem se algum dia um for editado).
        'achievement': (
            {
                'kind': log.achievement_kind,
                'previous_weight_kg': float(log.achievement_previous_weight_kg),
                'delta_kg': float(log.weight_kg - log.achievement_previous_weight_kg),
            }
            if log.achievement_kind else None
        ),
    }


def _serialize_one_rep_max_estimate(estimate) -> dict:
    return {
        'value_kg': estimate.value_kg,
        'formula': estimate.formula,
        'confidence': estimate.confidence,
        'effective_reps': estimate.effective_reps,
    }


def build_student_package(*, account_id: int, slug: str, progress_snapshots: dict | None = None) -> dict:
    """S2 — ultima carga por movimento + 1RM + substituicoes + access_until.
    Sem HTTP, sem request.

    `one_rep_max_by_movement`: estimativa (Onda A3, `one_rep_max.py`) a
    partir do ULTIMO set valido de cada movimento — mesmo recorte de
    "mais recente" que `last_load_by_movement` ja usa. Movimento cujo
    ultimo set passou de 15 reps efetivas fica sem entrada (a formula
    recusa estimar, nao inventa numero — ver one_rep_max.py).

    `substitutions` continua vazio de proposito: e trabalho de
    `movement_pattern` (Onda A0) revisado por quem treina, nao uma
    versao "provisoria" que arriscaria sugerir troca de exercicio errada.
    `access_until` fica `None` ate a Onda B3 (fase B) ligar a trava de
    acesso de verdade.
    """
    # is_active=True: registro corrigido (Fase 3, §4.1) nunca alimenta
    # "ultima carga"/1RM -- o valor errado deixou de existir pra qualquer
    # leitura de estado atual assim que a correcao commitou.
    log_query = PublicWorkoutLoadLog.objects.filter(account_id=account_id, is_active=True).order_by(
        'movement_slug', '-performed_on', '-created_at', '-pk',
    )
    if connection.features.can_distinct_on_fields:
        logs = list(log_query.distinct('movement_slug'))
        last_load_by_movement = {log.movement_slug: _serialize_load_log(log) for log in logs}
    else:
        # Portable fallback for SQLite diagnostics and backends without DISTINCT ON.
        last_load_by_movement = {}
        for log in log_query.iterator(chunk_size=500):
            last_load_by_movement.setdefault(log.movement_slug, _serialize_load_log(log))

    # Plano curva-grafico-hierarquia-e-set-role.md (§7.5/§8.1 item 3): 1RM
    # vem do snapshot de progresso (so' top_set elegivel), nao do ULTIMO
    # log bruto de cada movimento -- o ultimo log podia ser aquecimento,
    # contaminando a estimativa que alimenta o badge "1RM est." de
    # workout.html. build_progress_snapshots ja roda EM LOTE (uma
    # chamada, nao uma por movimento).
    snapshots = progress_snapshots if progress_snapshots is not None else build_progress_snapshots(account_id=account_id)
    one_rep_max_by_movement = {
        movement_slug: _serialize_one_rep_max_estimate(snapshot.one_rep_max)
        for movement_slug, snapshot in snapshots.items()
        if snapshot.one_rep_max is not None
    }
    last_top_set_by_movement = {
        movement_slug: {'weight_kg': float(snapshot.latest_top_set.weight_kg)}
        for movement_slug, snapshot in snapshots.items()
        if snapshot.latest_top_set is not None and snapshot.latest_top_set.weight_kg is not None
    }

    return {
        'last_load_by_movement': last_load_by_movement,
        'last_top_set_by_movement': last_top_set_by_movement,
        'one_rep_max_by_movement': one_rep_max_by_movement,
        'substitutions': {},
        'access_until': None,
    }


def build_weekly_review(*, account_id: int, progress_snapshots: dict | None = None, as_of: date | None = None) -> dict:
    """Onda A3 — agrega os SINAIS calculados (tendencia de 1RM por
    movimento) pra alimentar o review semanal (Onda 4.5 do plano de
    produto). So a parte deterministica: NAO chama IA, NAO gera texto,
    NAO le check-in/anamnese (nenhum dos dois tem coleta ainda — D4 do
    plano: "tudo que alimenta a IA comeca a coletar antes da IA existir").
    O job assincrono que junta isso com Haiku pra virar frase e prescricao
    sugerida fica pra quando esses dados existirem — aqui so preparamos o
    sinal, no formato "platô de 3 semanas", nao a tabela crua de sets.
    """
    snapshots = progress_snapshots if progress_snapshots is not None else build_progress_snapshots(account_id=account_id, as_of=as_of)
    trends = {}
    for movement_slug, snapshot in snapshots.items():
        if snapshot.trend_signal == 'insufficient_data':
            continue
        trends[movement_slug] = {
            'label': snapshot.trend_signal,
            'weekly_estimates_kg': list(snapshot.weekly_estimates_kg),
        }

    declining = sorted(slug for slug, t in trends.items() if t['label'] == 'declining')
    plateaued = sorted(slug for slug, t in trends.items() if t['label'] == 'plateau')

    return {
        'trends_by_movement': trends,
        'declining_movements': declining,
        'plateaued_movements': plateaued,
    }


def _lock_and_resolve_achievement(
    *, account_id: int, movement_slug: str, set_role: str, weight_kg, exclude_pk=None,
):
    """Fase 4 do plano curva-carga-completa-reps-rir-recorde (§6.1/§6.2):
    `weight_kg` vira recorde quando fica ESTRITAMENTE acima da maior
    carga ja ATIVA e elegivel (top_set/max_set, mesmo corte de
    progress_eligibility.py::eligible_for_personal_record) deste
    movimento -- empate, aquecimento, legado e ausencia de peso nunca
    disparam (retornam None, None sem consultar nada).

    `select_for_update()` serializa contra outro dispositivo escrevendo
    pro MESMO movimento ao mesmo tempo: sem o lock, duas gravacoes
    concorrentes poderiam ler o mesmo "melhor anterior" e as duas se
    declararem recorde uma da outra. So' funciona quando ja existe ao
    menos uma linha elegivel pra travar -- a PRIMEIRA gravacao de um
    movimento nunca tem concorrente possivel (nada a comparar), entao a
    ausencia de lock nesse caso nao abre brecha nenhuma.

    `exclude_pk` (usado por correct_load): o ALVO sendo substituido nao
    compete contra o proprio valor corrigido -- corrigir o UNICO registro
    que existia (900 -> 90, um typo) nunca e' "recorde" so' porque o
    numero mudou; so' o SEGUNDO valor legitimo mais alto conta."""
    if weight_kg is None or set_role not in _PERSONAL_RECORD_ROLES:
        return None, None

    locked = PublicWorkoutLoadLog.objects.select_for_update().filter(
        account_id=account_id, movement_slug=movement_slug,
        set_role__in=_PERSONAL_RECORD_ROLES, is_active=True, weight_kg__isnull=False,
    )
    if exclude_pk is not None:
        locked = locked.exclude(pk=exclude_pk)

    previous_best = None
    for row in locked:
        if previous_best is None or row.weight_kg > previous_best:
            previous_best = row.weight_kg

    if previous_best is not None and weight_kg > previous_best:
        return PublicWorkoutLoadLogAchievementKind.LOAD_RECORD, previous_best
    return None, None


def record_load(
    *,
    account_id: int,
    movement_slug: str,
    weight_kg,
    reps=None,
    rir=None,
    performed_on,
    program_id=None,
    week_in_program=None,
    # Default SO' aqui, nunca no model nem na view (plano
    # curva-grafico-hierarquia-e-set-role.md, §7.6): ~30 chamadas diretas
    # de teste existentes (test_load_log.py e outros) nao tem nada a ver
    # com set_role -- exigir o parametro sem default quebraria todas por
    # um motivo alheio ao que estao testando. A view SEMPRE passa um
    # valor explicito de qualquer forma (protocolo de payload, ver
    # PublicWorkoutRecordLoadView), entao este default nunca e' exercido
    # em produção.
    set_role: str = PublicWorkoutLoadLogSetRole.TOP_SET,
    idempotency_key: str,
) -> dict:
    """S3 — registra uma carga. Idempotente por `idempotency_key`: reenvio
    (outbox offline da Onda B3) resolve pro registro ja existente, nunca
    duplica linha — o banco (`unique=True`) e a trava, mesmo padrao do
    dedup de `PaymentWebhookEvent` na Onda B2, nao um SELECT antes do
    INSERT (janela de corrida entre checar e criar).

    O `create()` roda dentro do proprio `transaction.atomic()` (savepoint):
    um IntegrityError "envenena" a transacao corrente ate o rollback —
    sem o savepoint, o SELECT de recuperacao logo abaixo levantaria
    TransactionManagementError em vez de achar a linha (mesma pegadinha
    que o dedup do webhook em stripe_handlers.py evita nunca re-consultando
    na mesma transacao; aqui precisamos do valor de volta, entao isolamos
    o INSERT em vez disso).

    `.filter().first()` na recuperação, NUNCA `.get()` direto: depois da
    Migration B (CheckConstraint em set_role), um `set_role` inválido
    também levanta `IntegrityError` — se a recuperação fosse `.get()`, ela
    levantaria `DoesNotExist` (mascarando o erro real de validação atrás
    de uma mensagem sobre idempotência). Com `.filter().first()`, se a
    linha realmente não existe (porque o INSERT foi rejeitado pela
    constraint, não por colisão de chave), `log` vem `None` e o `raise`
    relança o `IntegrityError` ORIGINAL intacto."""
    _validate_load_values(weight_kg=weight_kg, reps=reps, rir=rir)
    if set_role not in PublicWorkoutLoadLogSetRole.values:
        raise LoadValueError(f'set_role invalido: {set_role!r}')

    if isinstance(performed_on, str):
        performed_on = date.fromisoformat(performed_on)

    try:
        with transaction.atomic():
            achievement_kind, achievement_previous_weight_kg = _lock_and_resolve_achievement(
                account_id=account_id, movement_slug=movement_slug, set_role=set_role, weight_kg=weight_kg,
            )
            log = PublicWorkoutLoadLog.objects.create(
                account_id=account_id,
                movement_slug=movement_slug,
                weight_kg=weight_kg,
                reps=reps,
                rir=rir,
                performed_on=performed_on,
                program_id=program_id or '',
                week_in_program=week_in_program,
                set_role=set_role,
                idempotency_key=idempotency_key,
                achievement_kind=achievement_kind,
                achievement_previous_weight_kg=achievement_previous_weight_kg,
            )
    except IntegrityError:
        log = PublicWorkoutLoadLog.objects.filter(idempotency_key=idempotency_key).first()
        if log is None:
            raise

    return _serialize_load_log(log)


def correct_load(
    *,
    account_id: int,
    supersedes_idempotency_key: str,
    idempotency_key: str,
    weight_kg,
    reps=None,
    rir=None,
) -> dict:
    """Fase 3 do plano curva-carga-completa-reps-rir-recorde (§4.1) —
    corrige um registro existente (900 digitado por engano de 90) sem
    fingir que e' um evento novo. `movement_slug`/`performed_on` NUNCA
    vem do payload da correcao: sao herdados do ALVO, de proposito —
    "mesma data e movimento nesta primeira fatia" (nao existe ainda rota
    pra corrigir E mudar movimento/data ao mesmo tempo).

    Idempotencia: se `idempotency_key` (da OPERACAO de correcao, nao do
    alvo) ja existe, devolve o resultado existente sem tocar em nada —
    uma retentativa de rede nunca reavalia `is_active` do alvo de novo
    (ele so' pode ter sido marcado inativo pela primeira tentativa que
    teve sucesso).

    `select_for_update()` no alvo, dentro do MESMO `transaction.atomic()`
    que cria o novo log e desativa o alvo: duas correcoes concorrentes pro
    MESMO alvo serializam aqui — a segunda so' ve `is_active=False` depois
    que a primeira commitar, e levanta `LoadCorrectionConflictError` (409)
    em vez de criar uma segunda correcao pro mesmo registro."""
    existing = PublicWorkoutLoadLog.objects.filter(idempotency_key=idempotency_key).first()
    if existing is not None:
        return _serialize_load_log(existing)

    _validate_load_values(weight_kg=weight_kg, reps=reps, rir=rir)

    with transaction.atomic():
        try:
            target = PublicWorkoutLoadLog.objects.select_for_update().get(
                account_id=account_id, idempotency_key=supersedes_idempotency_key,
            )
        except PublicWorkoutLoadLog.DoesNotExist:
            raise LoadCorrectionNotFoundError('registro original nao encontrado nesta conta') from None

        if not target.is_active:
            raise LoadCorrectionConflictError('este registro ja foi corrigido por outra operacao')

        # Fase 4 (§6.2): "correcao compara estado ativo anterior e
        # recalcula apos substituicao" -- exclude_pk=target.pk pra que o
        # ALVO (ainda ativo aqui, so' vira is_active=False alguns passos
        # abaixo) nao compita contra o proprio valor corrigido. Isso
        # tambem e' o que faz "correcao para baixo nao criar celebracao
        # compensatoria" sair de graca: sem o alvo na comparacao, corrigir
        # o UNICO registro que existia pra baixo nunca acha um "anterior"
        # pra superar.
        achievement_kind, achievement_previous_weight_kg = _lock_and_resolve_achievement(
            account_id=account_id, movement_slug=target.movement_slug, set_role=target.set_role,
            weight_kg=weight_kg, exclude_pk=target.pk,
        )

        try:
            new_log = PublicWorkoutLoadLog.objects.create(
                account_id=account_id,
                movement_slug=target.movement_slug,
                weight_kg=weight_kg,
                reps=reps,
                rir=rir,
                performed_on=target.performed_on,
                program_id=target.program_id,
                week_in_program=target.week_in_program,
                # set_role tambem herdado do ALVO (mesmo espirito de
                # movement_slug/performed_on, ver docstring): corrigir
                # 900->90 nao reclassifica SE era aquecimento ou serie
                # principal, so' corrige o VALOR digitado errado.
                set_role=target.set_role,
                idempotency_key=idempotency_key,
                supersedes=target,
                achievement_kind=achievement_kind,
                achievement_previous_weight_kg=achievement_previous_weight_kg,
            )
        except IntegrityError:
            # Corrida rara: outra request criou a MESMA idempotency_key
            # entre o filter() do topo desta funcao e aqui -- devolve o
            # que existe, nunca duplica (mesmo padrao de record_load).
            # .filter().first(), nunca .get(): mesmo motivo de record_load
            # -- se a linha nao existe de verdade (IntegrityError por outro
            # motivo, nao colisao de chave), relanca o erro ORIGINAL em vez
            # de mascara-lo com DoesNotExist.
            new_log = PublicWorkoutLoadLog.objects.filter(idempotency_key=idempotency_key).first()
            if new_log is None:
                raise
        else:
            target.is_active = False
            target.save(update_fields=['is_active'])

    return _serialize_load_log(new_log)


def active_correction_successor(*, account_id: int, supersedes_idempotency_key: str) -> dict | None:
    """Encontra o registro ativo na cadeia de correções da própria conta.

    Usado somente para oferecer revisão explícita após um 409. Nunca muda
    automaticamente o alvo de uma operação idempotente já enfileirada.
    """
    current = PublicWorkoutLoadLog.objects.filter(
        account_id=account_id, idempotency_key=supersedes_idempotency_key,
    ).first()
    seen = set()
    while current is not None and not current.is_active:
        if current.pk in seen:
            return None
        seen.add(current.pk)
        current = PublicWorkoutLoadLog.objects.filter(
            account_id=account_id, supersedes_id=current.pk,
        ).order_by('-created_at', '-pk').first()
    return _serialize_load_log(current) if current is not None else None


def list_load_history(
    *, account_id: int, movement_slug: str | None = None, only_active: bool = False
) -> list[dict]:
    """Historico completo de carga da conta (Onda B4, fatia adiantada) —
    build_student_package (S2) so devolve a ULTIMA carga por movimento;
    isto e' a serie inteira, pra grafico de evolucao.

    Ordena por (movement_slug, performed_on, created_at) ASCENDENTE —
    INVERSO do Meta.ordering do model (pensado pro caso de uso 'ultimo
    valor'). Cronologico ascendente e' o que um grafico de evolucao
    precisa, e agrupar por movement_slug primeiro deixa a lista pronta pro
    `{% regroup %}` do Django sem passo de agrupamento em Python.

    Deliberadamente NAO filtra por `slug`/`program_id`: progressao de carga
    e' continuidade do ATLETA, nao do programa ativo — republicar uma nova
    versao nao deveria "zerar" o historico de agachamento do aluno. Lista
    vazia (nunca None) quando a conta nao tem nenhum registro. Roda no
    schema public, mesma regra do resto do modulo.

    `only_active` default False DE PROPOSITO: `export_account_data`
    (Fase B4) chama esta funcao esperando o historico CRU, com registros
    corrigidos inclusos (LGPD/auditoria — plano §4.1: "Auditoria pode
    mostrar ambos com indicação Corrigido"). Os dois chamadores que
    alimentam o TEMPLATE (curva, recorde, eco de hoje) passam
    `only_active=True` explicitamente — nunca o inverso, senao a
    exportacao perderia o registro original de toda correcao."""
    queryset = PublicWorkoutLoadLog.objects.filter(account_id=account_id)
    if only_active:
        queryset = queryset.filter(is_active=True)
    if movement_slug is not None:
        queryset = queryset.filter(movement_slug=movement_slug)
    return [_serialize_load_log(log) for log in queryset.order_by('movement_slug', 'performed_on', 'created_at')]


def _serialize_subscription_for_export(subscription) -> dict:
    return {
        'plan_slug': subscription.plan_slug,
        'status': subscription.status,
        'current_period_end': subscription.current_period_end.isoformat() if subscription.current_period_end else None,
        'created_at': subscription.created_at.isoformat(),
        'suspended_at': subscription.suspended_at.isoformat() if subscription.suspended_at else None,
        'canceled_at': subscription.canceled_at.isoformat() if subscription.canceled_at else None,
    }


def _serialize_payment_for_export(payment: PublicWorkoutPayment) -> dict:
    return {
        'due_date': payment.due_date.isoformat(),
        'paid_at': payment.paid_at.isoformat() if payment.paid_at else None,
        'amount': float(payment.gross_amount),
        'currency': payment.currency,
        'status': payment.status,
    }


def export_account_data(*, account_id: int) -> dict:
    """Export de dados do titular (Onda A3, LGPD/GDPR) — tudo que o
    corredor guarda SOBRE esta pessoa, num payload so.

    Escopo deliberado: inclui conta, assinatura, cobrancas (so' o que o
    titular pagou/deve — sem `stripe_invoice_id`/`payment_intent`/`charge`
    nem `application_fee_amount`/`net_amount`, que sao operacionais do
    servico e do split de receita plataforma<->personal, nao dado do
    titular), avaliacoes fisicas e historico de carga. NAO inclui
    `program_versions`/payload do programa: e' conteudo autoral do
    personal (o QUE foi prescrito), nao dado pessoal do titular (o QUE
    ele fez ou e').

    Roda no schema public, mesma regra do resto do modulo. Levanta
    PublicWorkoutAccount.DoesNotExist se `account_id` nao existir (erro de
    programacao do chamador — view resolve isso antes, mesmo padrao de
    `activate_program_version`)."""
    account = PublicWorkoutAccount.objects.get(pk=account_id)
    subscription = getattr(account, 'subscription', None)

    payments: list[dict] = []
    assessments: list[dict] = []
    if subscription is not None:
        payments = [
            _serialize_payment_for_export(payment)
            for payment in subscription.payments.order_by('due_date')
        ]
        assessments = [_serialize(a) for a in list_assessments(plan_slug=subscription.plan_slug)]

    return {
        'account': {
            'email': account.email,
            'created_at': account.created_at.isoformat(),
            'last_login_at': account.last_login_at.isoformat() if account.last_login_at else None,
        },
        'subscription': _serialize_subscription_for_export(subscription) if subscription else None,
        'payments': payments,
        'assessments': assessments,
        'load_history': list_load_history(account_id=account_id),
    }
