"""
ARQUIVO: regras da semana de WOD depois do envio.

POR QUE EXISTE:
- desfazer, corrigir um dia e reenviar mexem em treino que já está nas aulas;
  o que não pode mudar é tão importante quanto o que muda.
"""

from datetime import datetime, timedelta
from decimal import Decimal

from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from operations.models import ClassSession, ClassType, SessionStatus, WorkoutProgram
from operations.services.wod_week_reader import parse_weekly_wod_text
from operations.services.wod_week_edits import carry_coach_edits, count_coach_edits, edit_week_line
from operations.workout_program_catalog import ensure_default_workout_programs
from student_app.application.use_cases import build_student_prescription_label
from student_app.models import (
    ReplicationBatch,
    SessionWorkout,
    SessionWorkoutStatus,
    WeeklyWodPlan,
    WeeklyWodPlanStatus,
    WorkoutLoadType,
)
from tests.workout_test_support import WorkoutFlowBaseTestCase


SOURCE = """Segunda
Skill
7 rounds 65%
7 back squat

Wod 10m
400 run
20 push up

Terça
Wod 12m
60 bjo
rest
"""


class WeekEditTests(SimpleTestCase):
    def _line(self, payload, day, block, index):
        return payload['days'][day]['blocks'][block]['movements'][index]

    def test_rest_is_not_a_doubt(self):
        rest = self._line(parse_weekly_wod_text(SOURCE), 1, 0, 1)
        self.assertEqual((rest['movement_slug'], rest['notes']), ('custom', 'descanso'))

    def test_edit_rereads_reps_and_keeps_inherited_percentage(self):
        payload = parse_weekly_wod_text(SOURCE)
        self.assertEqual(Decimal(str(self._line(payload, 0, 0, 0)['load_percentage_rm'])), 65)
        line = edit_week_line(payload, day_index=0, block_index=0, movement_index=0, label='5 front squat')
        self.assertEqual((line['movement_slug'], line['reps_spec']), ('front_squat', '5'))
        self.assertEqual(Decimal(str(line['load_percentage_rm'])), 65)

    def test_corrections_survive_reorganizing_only_while_the_line_is_the_same(self):
        previous = parse_weekly_wod_text(SOURCE)
        edit_week_line(previous, day_index=0, block_index=1, movement_index=1, label='25 push up')
        edit_week_line(previous, day_index=1, block_index=0, movement_index=0, label='50 burpee')
        fresh = parse_weekly_wod_text(SOURCE.replace('60 bjo', '30 thruster'))

        self.assertEqual(carry_coach_edits(previous, fresh), 1)
        self.assertEqual(self._line(fresh, 0, 1, 1)['movement_label_raw'], '25 push up')
        self.assertEqual(self._line(fresh, 1, 0, 0)['movement_label_raw'], '30 thruster')
        self.assertEqual(count_coach_edits(fresh), 1)

    def test_removing_inline_percentage_uses_only_the_current_block_load(self):
        for header, expected in [('', None), ('7 rounds 65%\n', 65)]:
            with self.subTest(header=header):
                payload = parse_weekly_wod_text(f'Segunda\nForça\n{header}5 back squat 75%')
                line = edit_week_line(payload, day_index=0, block_index=0, movement_index=0, label='5 back squat')
                self.assertIsNone(line['load_spec'])
                self.assertEqual(line['load_percentage_rm'], expected)

    def test_reorganizing_refreshes_inherited_load_and_keeps_explicit_load(self):
        for label, expected in [('6 back squat', 80), ('6 back squat 70%', 70), ('6 back squat 40kg', None)]:
            with self.subTest(label=label):
                previous = parse_weekly_wod_text(SOURCE)
                edit_week_line(previous, day_index=0, block_index=0, movement_index=0, label=label)
                fresh = parse_weekly_wod_text(SOURCE.replace('65%', '80%'))
                self.assertEqual(carry_coach_edits(previous, fresh), 1)
                line = self._line(fresh, 0, 0, 0)
                self.assertEqual(line['movement_label_raw'], label)
                self.assertEqual(line['load_percentage_rm'], expected)

    def test_plural_sit_ups_with_spaces_or_hyphen(self):
        for label in ('10 sit ups', '10 sit-ups', '10 situps'):
            line = self._line(parse_weekly_wod_text(f'Segunda\nWOD\n{label}'), 0, 0, 0)
            self.assertEqual(line['movement_slug'], 'sit_up', label)

    def test_student_line_does_not_turn_distance_into_reps(self):
        def label(text, **fields):
            return build_student_prescription_label(
                movement={'movement_label': text, 'load_type': WorkoutLoadType.FREE, **fields}
            )

        self.assertEqual(label('400 run', reps=400), '')
        self.assertEqual(label('1.200 run', reps=1200), '')
        self.assertEqual(label('B: 10 a 12 t2b', reps_spec='10 a 12'), '')
        self.assertEqual(label('40 run', reps=400), '400 reps · carga livre')
        self.assertEqual(label('Push up', reps=20), '20 reps · carga livre')
        self.assertEqual(label('5 deadlift', reps=5, sets=3), '3 séries · 5 reps · carga livre')


class WeekDeliveryTests(WorkoutFlowBaseTestCase):
    MONDAY = datetime(2026, 10, 5)

    def setUp(self):
        super().setUp()
        ensure_default_workout_programs()
        self.program = WorkoutProgram.objects.get(slug='crossfit')
        self.sessions = {
            (day, hour): ClassSession.objects.create(
                title=f'CrossFit {hour}h', class_type=ClassType.CROSS, workout_program=self.program, coach=self.coach,
                scheduled_at=timezone.make_aware(self.MONDAY + timedelta(days=day, hours=hour)),
                duration_minutes=60, capacity=16,
            )
            for day in (0, 1) for hour in (7, 19)
        }
        self.url = reverse('workout-smart-paste')

    def _post(self, action, **data):
        return self.client.post(self.url, {'action': action, 'plan_id': WeeklyWodPlan.objects.get().pk, **data})

    def _organize(self, source=SOURCE, plan_id=''):
        response = self.client.post(self.url, {
            'action': 'parse_text', 'plan_id': plan_id, 'week_start': '05/10/2026',
            'workout_program': self.program.pk, 'source_text': source,
        })
        self.assertEqual(response.status_code, 200)
        return response

    def _send(self):
        response = self._organize()
        preview = response.context['projection_preview']
        return self._post(
            'create_projection', idempotency_key=preview['intent_id'], preview_token=preview['confirm_token'],
            target_week_start='05/10/2026', class_types=preview['class_types'], acknowledge_unlinked_movements='yes',
        )

    def _edit(self, day, block, movement, label, slug=''):
        return self._post(
            'update_review_item', plan_version=WeeklyWodPlan.objects.get().revision, day_index=day, block_index=block,
            movement_index=movement, movement_label_raw=label, movement_slug=slug,
        )

    def _resend(self, day='', version=None):
        return self._post(
            'resend_week', plan_version=WeeklyWodPlan.objects.get().revision if version is None else version,
            etapa='conferir', dia=day,
        )

    def _workout(self, day, hour):
        return SessionWorkout.objects.get(session=self.sessions[(day, hour)])

    def _labels(self, day, hour):
        return [
            movement.movement_label for block in self._workout(day, hour).blocks.order_by('sort_order')
            for movement in block.movements.order_by('sort_order')
        ]

    def test_send_from_draft_waits_for_approval_and_confirms_the_week(self):
        response = self._send()

        self.assertContains(response, 'Treino enviado para 4 aulas')
        self.assertEqual(WeeklyWodPlan.objects.get().status, WeeklyWodPlanStatus.CONFIRMED)
        self.assertEqual(
            set(SessionWorkout.objects.values_list('status', flat=True)), {SessionWorkoutStatus.PENDING_APPROVAL},
        )
        squat = self._workout(0, 7).blocks.get(kind='skill').movements.get()
        self.assertEqual((squat.load_type, squat.load_value), (WorkoutLoadType.PERCENTAGE_OF_RM, Decimal('65')))

    def test_pasting_a_replacement_day_preserves_other_days_and_edits(self):
        self._organize()
        self._edit(0, 0, 0, '6 back squat')
        response = self._organize('Terça\nWOD\n20 sit ups')
        plan = WeeklyWodPlan.objects.get()
        self.assertIn('Segunda', plan.source_text)
        self.assertNotIn('60 bjo', plan.source_text)
        self.assertEqual([day['weekday'] for day in plan.parsed_payload['days']], [0, 1])
        self.assertContains(response, '6 back squat')
        self.assertContains(response, '20 sit ups')
        self.assertContains(response, 'Enviar para 4 aulas')
        # Editar o texto inteiro permite remover um dia intencionalmente.
        self._organize('Terça\nWOD\n20 sit ups', plan_id=plan.pk)
        plan.refresh_from_db()
        self.assertEqual([day['weekday'] for day in plan.parsed_payload['days']], [1])

    def test_partial_paste_over_limit_preserves_previous_week(self):
        self._organize()
        self._organize('Terça\nWOD\n' + '10 burpees\n' * 496)
        self.assertEqual(WeeklyWodPlan.objects.get().source_text, SOURCE.strip())

    def test_partial_paste_cannot_silently_replace_numbered_days(self):
        source = 'Dia 1\nWOD\n10 burpees\nDia 2\nWOD\n15 sit ups'
        self._organize(source)
        response = self._organize('Terça\nWOD\n20 sit ups')
        self.assertContains(response, 'Mantive a semana anterior')
        self.assertEqual(WeeklyWodPlan.objects.get().source_text, source)

    def test_coach_neither_sees_nor_forces_approval(self):
        response = self._send()

        self.assertNotContains(response, 'value="approve_delivery"')
        self.assertContains(response, 'Falta um Manager ou Owner aprovar')
        self.assertEqual(self._post('approve_delivery').status_code, 403)
        self.assertFalse(SessionWorkout.objects.filter(status=SessionWorkoutStatus.PUBLISHED).exists())

    def test_undo_keeps_corrections_and_leaves_classes_empty(self):
        self._organize()
        self._edit(1, 0, 0, '50 burpee')
        preview = self.client.get(self.url).context['projection_preview']
        self._post(
            'create_projection', idempotency_key=preview['intent_id'], preview_token=preview['confirm_token'],
            target_week_start='05/10/2026', class_types=preview['class_types'], acknowledge_unlinked_movements='yes',
        )
        self.assertEqual(self._labels(1, 7), ['50 burpee', 'rest'])

        response = self._post('undo_projection', batch_id=ReplicationBatch.objects.get().pk)

        self.assertContains(response, 'Confira a semana')
        self.assertContains(response, '50 burpee')
        self.assertFalse(SessionWorkout.objects.exists())

    def test_undo_is_refused_after_approval_or_edit_in_class(self):
        self._send()
        batch = ReplicationBatch.objects.get()
        SessionWorkout.objects.filter(session=self.sessions[(0, 7)]).update(status=SessionWorkoutStatus.PUBLISHED)
        self.assertContains(self._post('undo_projection', batch_id=batch.pk), 'já tem treino aprovado')
        SessionWorkout.objects.filter(session=self.sessions[(0, 7)]).update(
            status=SessionWorkoutStatus.PENDING_APPROVAL, version=2,
        )
        self.assertContains(self._post('undo_projection', batch_id=batch.pk), 'editado direto na aula')
        self.assertEqual(SessionWorkout.objects.count(), 4)

    def test_fixing_one_day_only_changes_that_day(self):
        self._send()
        SessionWorkout.objects.update(status=SessionWorkoutStatus.PUBLISHED)
        self._edit(1, 0, 0, '50 burpee')
        self._edit(0, 1, 1, '30 push up')
        self.assertEqual(self._labels(1, 7)[0], '60 bjo')

        self._resend(day=1)

        self.assertEqual(self._labels(1, 7)[0], '50 burpee')
        self.assertEqual(self._workout(1, 19).status, SessionWorkoutStatus.PENDING_APPROVAL)
        self.assertEqual(self._labels(0, 7)[-1], '20 push up')
        self.assertEqual(self._workout(0, 7).status, SessionWorkoutStatus.PUBLISHED)
        # A segunda corrigida e não reenviada precisa aparecer, senão se perde.
        done = self.client.get(self.url, {'plano': WeeklyWodPlan.objects.get().pk}).context['week']['done']
        self.assertEqual([day['status'] for day in done['days']], ['Ajuste não reenviado', 'Falta aprovar'])
        self.assertFalse(done['can_approve'])

    def test_resend_preserves_edited_foreign_and_closed_classes(self):
        self._send()
        SessionWorkout.objects.filter(session=self.sessions[(1, 7)]).update(version=2)
        ClassSession.objects.filter(pk=self.sessions[(1, 19)].pk).update(status=SessionStatus.COMPLETED)
        foreign = self._workout(0, 19)
        foreign.replication_batch = None
        foreign.save(update_fields=['replication_batch'])
        self._edit(1, 0, 0, '50 burpee')
        self._edit(0, 1, 1, '30 push up')

        self._resend()

        self.assertEqual(self._labels(1, 7)[0], '60 bjo')
        self.assertEqual(self._labels(1, 19)[0], '60 bjo')
        self.assertEqual(self._labels(0, 19)[-1], '20 push up')
        self.assertEqual(self._labels(0, 7)[-1], '30 push up')

    def test_resend_refuses_stale_or_missing_version_and_open_doubts(self):
        self._send()
        version = WeeklyWodPlan.objects.get().revision
        self._edit(1, 0, 0, '50 burpee')
        for seen in (version, 'abc', ''):
            self.assertContains(self._resend(version=seen), 'mudou em outra aba')
        self._organize(SOURCE.replace('60 bjo', '60 zumbi walk'), plan_id=WeeklyWodPlan.objects.get().pk)
        self.assertContains(self._resend(), 'Resolva as dúvidas marcadas')
        self.assertEqual(self._labels(1, 7)[0], '60 bjo')

    def test_new_class_added_after_sending_receives_the_workout_on_resend(self):
        self._send()
        extra = ClassSession.objects.create(
            title='CrossFit 12h', class_type=ClassType.CROSS, workout_program=self.program, coach=self.coach,
            scheduled_at=timezone.make_aware(self.MONDAY + timedelta(hours=12)), duration_minutes=60, capacity=16,
        )
        self._resend(day=0)
        self.assertEqual(SessionWorkout.objects.get(session=extra).status, SessionWorkoutStatus.PENDING_APPROVAL)
        self.assertEqual(SessionWorkout.objects.count(), 5)

    def test_owner_batch_approval_skips_sensitive_changes_and_points_to_the_board(self):
        self.client.force_login(self.owner)
        self.assertContains(self._send(), 'Aprovar 4 aulas')
        self.assertContains(self._post('approve_delivery'), 'Os alunos já veem os treinos')
        self._edit(1, 0, 0, '50 burpee')

        response = self._resend(day=1)

        self.assertContains(response, 'Revisar 2 aulas em Aprovações')
        self.assertNotContains(response, 'value="approve_delivery"')
        self._post('approve_delivery')
        self.assertEqual(self._workout(1, 7).status, SessionWorkoutStatus.PENDING_APPROVAL)

    def test_another_coach_cannot_open_or_change_the_week(self):
        self._send()
        plan = WeeklyWodPlan.objects.get()
        self.client.force_login(self.manager)
        self.assertNotContains(self.client.get(self.url, {'plano': plan.pk}), '60 bjo', status_code=404)
        self.assertEqual(self._post('resend_week', plan_version=plan.revision).status_code, 404)
        self.assertEqual(SessionWorkout.objects.count(), 4)
