"""Montagem do treino pelo app do treinador: motor, pedido, desfazer e publicar."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from unittest import mock

from django.contrib.auth.hashers import make_password
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from public_workouts import program_edit_ai, program_edit_service as service
from public_workouts.billing import get_or_create_subscription
from public_workouts.guided_workout import build_guided_series
from public_workouts.models import (
    PublicWorkoutAccount,
    PublicWorkoutProgram,
    PublicWorkoutProgramDraft,
    PublicWorkoutProgramDraftStatus,
    PublicWorkoutProgramEditRequest,
    PublicWorkoutStaffCredential,
    PublicWorkoutSubscriptionStatus,
    PublicWorkoutTier,
)
from public_workouts.program_edit import (
    annotate,
    apply_changes,
    forbidden_student_text,
    strip_tree,
    validate_result,
)
from public_workouts.schema import build_example_payload
from public_workouts.services import publish_program

SLUG = 'bruno'


def _movement(slug, name, reps='3x8-10', **extra):
    return {
        'movement_slug': slug, 'name': name, 'reps_spec': reps, 'rir_spec': 'RIR 2',
        'rest_seconds': -1, 'load_type': 'free', 'load_value': -1, 'is_tracked': True, **extra,
    }


def _replace(ref='d1.m1', **movement):
    return {'op': 'replace_movement', 'ref': ref, 'reason': 'joelho',
            'movement': {**_movement('leg-press', 'Leg press'), **movement}}


def _update(ref='d1.m1', **fields):
    return {'op': 'update_movement', 'ref': ref, 'reps_spec': '', 'rir_spec': '', 'rest_seconds': -1,
            'load_type': '', 'load_value': -1, 'reason': '', **fields}


def _add_day(weekday, title, *movements):
    return {'op': 'add_day', 'weekday': weekday, 'title': title, 'focus_description': '',
            'movements': list(movements), 'reason': ''}


def _changes(*ops, undone=()):
    return [{'id': f'1-{i}', 'op': op, 'undone': i in undone} for i, op in enumerate(ops)]


class ProgramEditEngineTests(SimpleTestCase):
    def test_new_rep_scheme_rebuilds_what_the_student_executes(self):
        base = build_example_payload()
        first, _ = apply_changes(base, _changes(_update(reps_spec='3x10')))
        with_guided = strip_tree(first)

        tree, records = apply_changes(with_guided, _changes(_update(reps_spec='5x5', rest_seconds=180)))
        movement = strip_tree(tree)['days'][0]['blocks'][0]['movements'][0]
        series = build_guided_series(movement)

        self.assertEqual(records[0]['state'], 'active')
        self.assertEqual(len(series), 5)
        self.assertEqual({row['reps'] for row in series}, {5})
        self.assertEqual({row['rest_seconds'] for row in series}, {180})

    def test_undoing_every_change_restores_the_original_program(self):
        base = build_example_payload()
        ops = (
            _replace(),
            {'op': 'add_movement', 'day_ref': 'd1', 'after_ref': '', 'reason': '',
             'movement': _movement('cadeira-extensora', 'Cadeira extensora')},
            {'op': 'update_day', 'day_ref': 'd1', 'weekday': 'qua', 'title': 'Pernas',
             'focus_description': '', 'reason': ''},
        )

        changed, _ = apply_changes(base, _changes(*ops))
        restored, records = apply_changes(base, _changes(*ops, undone={0, 1, 2}))

        self.assertNotEqual(strip_tree(changed), base)
        self.assertEqual(strip_tree(restored), base)
        self.assertEqual({record['state'] for record in records}, {'undone'})
        self.assertEqual(validate_result(strip_tree(changed)), [])

    def test_change_on_something_that_no_longer_exists_is_skipped(self):
        base = build_example_payload()
        ops = (
            _add_day('sex', 'Extra', _movement('remada', 'Remada')),
            _update(ref='n1-0.1', reps_spec='4x8'),
        )

        _, records = apply_changes(base, _changes(*ops, undone={0}))

        self.assertEqual([record['state'] for record in records], ['undone', 'skipped'])

    def test_program_from_zero_is_valid_and_ordered_by_weekday(self):
        empty = service._empty_program(SLUG)

        tree, _ = apply_changes(empty, _changes(
            _add_day('qui', 'Costas', _movement('remada', 'Remada')),
            _add_day('seg', 'Pernas', _movement('agachamento-livre', 'Agachamento')),
        ))
        payload = strip_tree(tree)

        self.assertEqual(validate_result(payload), [])
        self.assertEqual([day['day_id'] for day in payload['days']], ['seg', 'qui'])
        self.assertEqual(payload['days'][0]['label'], 'Segunda — Pernas')

    def test_biset_is_dropped_when_one_exercise_leaves(self):
        base = build_example_payload()
        ops = (
            {'op': 'add_movement', 'day_ref': 'd1', 'after_ref': '', 'reason': '',
             'movement': _movement('rosca', 'Rosca')},
            {'op': 'make_biset', 'refs': ['d1.m1', 'n1-0'], 'rest_seconds': 30, 'reason': ''},
        )

        paired, _ = apply_changes(base, _changes(*ops))
        block = strip_tree(paired)['days'][0]['blocks'][0]
        self.assertEqual((block['group_type'], block['rest_seconds'], len(block['movements'])), ('biset', 90, 2))
        self.assertEqual(validate_result(strip_tree(paired)), [])

        alone, _ = apply_changes(base, _changes(
            *ops, {'op': 'remove_movement', 'ref': 'n1-0', 'reason': ''},
        ))
        self.assertNotIn('group_type', strip_tree(alone)['days'][0]['blocks'][0])

    def test_annotations_never_reach_the_payload(self):
        base = build_example_payload()

        self.assertEqual(strip_tree(annotate(base)), base)

    def test_student_text_cannot_reveal_the_assistant(self):
        leaked = _replace(name='Leg press (gerado por IA)')
        clean = _replace(name='Leg press', rir_spec='RIR 2')
        clean['reason'] = 'a IA sugeriu pelo prompt'

        self.assertTrue(forbidden_student_text([leaked]))
        self.assertEqual(forbidden_student_text([clean]), '')


class _Scenario(TestCase):
    def setUp(self):
        self.account = PublicWorkoutAccount.objects.create(email='aluno-privado@example.com')
        subscription = get_or_create_subscription(
            account=self.account, tier=PublicWorkoutTier.ESSENCIAL, plan_slug=SLUG,
        )
        subscription.status = PublicWorkoutSubscriptionStatus.ACTIVE
        subscription.save(update_fields=['status'])
        publish_program(slug=SLUG, payload=build_example_payload())
        dispatch = mock.patch.object(service, '_dispatch')
        dispatch.start()
        self.addCleanup(dispatch.stop)

    def ask(self, *ops, reply='Feito.'):
        request = service.start_edit(account=self.account, slug=SLUG, instruction='troca o agachamento')
        self.answer(request, *ops, reply=reply)
        return request

    def answer(self, request, *ops, reply='Feito.'):
        result = {'reply': reply, 'changes': list(ops)}
        with mock.patch.object(service, 'propose_changes', return_value=(result, 'claude-opus-5-6')):
            service.process_edit_request(request.pk)
        request.refresh_from_db()

    def draft(self):
        return PublicWorkoutProgramDraft.objects.get(account=self.account)

    def active(self):
        return PublicWorkoutProgram.objects.get(slug=SLUG, is_active=True)

    def first_name(self, payload):
        return payload['days'][0]['blocks'][0]['movements'][0].get('name')


class ProgramEditServiceTests(_Scenario):
    def test_change_stays_in_the_draft_and_can_be_undone_and_redone(self):
        request = self.ask(_replace())

        self.assertEqual(request.status, 'done')
        self.assertEqual(self.first_name(self.draft().payload), 'Leg press')
        self.assertEqual(self.active().version, 1)

        change_id = request.changes[0]['id']
        service.set_change_undone(account=self.account, slug=SLUG, change_id=change_id, undone=True)
        self.assertEqual(self.draft().payload, self.active().payload)
        self.assertEqual(
            service.publish_blocker(self.draft(), self.active()),
            'Nada mudou em relação ao treino publicado.',
        )

        service.set_change_undone(account=self.account, slug=SLUG, change_id=change_id, undone=False)
        self.assertEqual(self.first_name(self.draft().payload), 'Leg press')

    def test_second_request_builds_on_the_first(self):
        first = self.ask(_replace())
        self.ask(_update(reps_spec='4x12'))

        movement = self.draft().payload['days'][0]['blocks'][0]['movements'][0]
        self.assertEqual((movement['name'], movement['reps_spec']), ('Leg press', '4x12'))

        service.set_change_undone(account=self.account, slug=SLUG, change_id=first.changes[0]['id'], undone=True)
        movement = self.draft().payload['days'][0]['blocks'][0]['movements'][0]
        self.assertEqual((movement['movement_slug'], movement['reps_spec']), ('agachamento-livre', '4x12'))

    def test_publish_creates_new_version_and_records_the_coach(self):
        self.ask(_replace())

        program = service.publish(account=self.account, slug=SLUG, staff_username='renan')

        self.assertEqual(program.version, 2)
        self.assertEqual(self.first_name(program.payload), 'Leg press')
        draft = self.draft()
        self.assertEqual(draft.status, PublicWorkoutProgramDraftStatus.APPROVED)
        self.assertEqual(draft.reviewed_by_staff, 'renan')

    def test_invalid_result_leaves_the_draft_untouched(self):
        request = self.ask({'op': 'remove_movement', 'ref': 'd1.m1', 'reason': ''})

        self.assertEqual(request.status, 'failed')
        self.assertIn('inválido', request.error)
        self.assertEqual(self.draft().payload, self.active().payload)

    def test_draft_edited_elsewhere_cannot_be_replayed_over(self):
        first = self.ask(_replace())
        draft = self.draft()
        payload = deepcopy(draft.payload)
        payload['program_label'] = 'Editado no admin'
        PublicWorkoutProgramDraft.objects.filter(pk=draft.pk).update(payload=payload)

        with self.assertRaisesMessage(service.ProgramEditError, 'não pode mais ser desfeita'):
            service.set_change_undone(
                account=self.account, slug=SLUG, change_id=first.changes[0]['id'], undone=True,
            )
        self.ask(_update(reps_spec='4x12'))

        first.refresh_from_db()
        self.assertFalse(first.undoable)
        self.assertEqual(self.draft().payload['program_label'], 'Editado no admin')

    def test_one_request_at_a_time_and_a_dead_one_expires(self):
        request = service.start_edit(account=self.account, slug=SLUG, instruction='um')

        with self.assertRaisesMessage(service.ProgramEditError, 'em andamento'):
            service.start_edit(account=self.account, slug=SLUG, instruction='dois')
        with self.assertRaisesMessage(service.ProgramEditError, 'Espere'):
            service.publish(account=self.account, slug=SLUG, staff_username='renan')

        PublicWorkoutProgramEditRequest.objects.filter(pk=request.pk).update(
            created_at=timezone.now() - timedelta(minutes=10),
        )
        service.start_edit(account=self.account, slug=SLUG, instruction='dois')
        request.refresh_from_db()
        self.assertEqual(request.status, 'failed')

    def test_answer_after_discard_is_ignored(self):
        request = service.start_edit(account=self.account, slug=SLUG, instruction='um')
        service.discard(account=self.account, slug=SLUG, staff_username='renan')

        self.answer(request, _replace())

        self.assertEqual(request.status, 'failed')
        self.assertEqual(self.draft().status, PublicWorkoutProgramDraftStatus.REJECTED)
        self.assertEqual(self.active().version, 1)

    def test_from_zero_needs_the_anamnese(self):
        with self.assertRaisesMessage(service.ProgramEditError, 'anamnese'):
            service.start_edit(account=self.account, slug=SLUG, instruction='', from_zero=True)
        self.assertFalse(PublicWorkoutProgramDraft.objects.exists())

    def test_model_never_receives_name_or_email(self):
        context = service.build_context(account=self.account, tree=annotate(self.active().payload))
        message = program_edit_ai._build_user_message(instruction='x', context=context)

        self.assertNotIn('aluno-privado', message)
        self.assertNotIn('@', message)
        self.assertIn('d1.m1', message)


class CoachBuilderViewTests(_Scenario):
    def setUp(self):
        super().setUp()
        from shared_support.platform_cache import platform_cache

        platform_cache.clear()
        PublicWorkoutStaffCredential.objects.update_or_create(
            username='renan', defaults={'password_hash': make_password('senha-de-teste'), 'is_active': True},
        )
        self.url = reverse('public-workout-coach-program', kwargs={'account_id': self.account.pk})
        self.preview_url = reverse('public-workout-coach-program-preview', kwargs={'account_id': self.account.pk})

    def login(self):
        self.client.post(reverse('public-workout-staff-login'), {'username': 'renan', 'password': 'senha-de-teste'})

    def test_anonymous_visitor_reaches_nothing(self):
        for response in (
            self.client.get(self.url),
            self.client.post(self.url, {'action': 'pedir', 'instruction': 'x'}),
            self.client.get(self.preview_url),
        ):
            self.assertEqual(response.status_code, 302)
            self.assertIn('/login/curva/', response['Location'])
        self.assertFalse(PublicWorkoutProgramDraft.objects.exists())

    def test_ask_review_undo_and_publish_on_one_screen(self):
        self.login()
        self.assertContains(self.client.get(self.url), 'O que muda neste treino?')

        response = self.client.post(self.url, {'action': 'pedir', 'instruction': 'troca'}, follow=True)
        self.assertContains(response, 'Preparando as mudanças')
        request = PublicWorkoutProgramEditRequest.objects.get()
        self.assertEqual(request.requested_by, 'renan')

        self.answer(request, _replace())
        response = self.client.get(self.url)
        self.assertContains(response, 'No lugar de Agachamento livre')
        self.assertContains(response, 'Desfazer')

        response = self.client.post(self.url, {'action': 'publicar'}, follow=True)
        self.assertContains(response, 'Publicado como versão 2')

    def test_preview_shows_the_draft_without_anything_that_writes(self):
        self.login()
        self.ask(_replace())

        response = self.client.get(self.preview_url)

        self.assertContains(response, 'Leg press')
        self.assertContains(response, 'Prévia do treinador')
        for forbidden in ('load-sync.js', 'workout-pwa.js', 'guided-sync.js', 'rel="manifest"',
                          'data-signout-url', 'Desfazer', 'joelho'):
            self.assertNotContains(response, forbidden)

    def test_status_reports_when_the_request_finishes(self):
        self.login()
        status = reverse('public-workout-coach-program-status', kwargs={'account_id': self.account.pk})
        request = service.start_edit(account=self.account, slug=SLUG, instruction='um')

        self.assertEqual(self.client.get(status).json(), {'running': True})
        self.answer(request, _replace())
        self.assertEqual(self.client.get(status).json(), {'running': False})


class ProgramEditAiTests(SimpleTestCase):
    def call(self, payload, status=200):
        response = mock.Mock(status_code=status, text='')
        response.json.return_value = payload
        with mock.patch.dict('os.environ', {'ANTHROPIC_API_KEY': 'chave-de-teste'}), \
                mock.patch.object(program_edit_ai.requests, 'post', return_value=response) as post:
            result = program_edit_ai.propose_changes(instruction='x', context={})
        return result, post

    def test_sends_a_closed_schema_with_refusal_fallback(self):
        (result, model), post = self.call({
            'stop_reason': 'end_turn', 'model': 'claude-opus-5-6',
            'content': [{'type': 'thinking', 'thinking': ''},
                        {'type': 'text', 'text': '{"reply": "ok", "changes": []}'}],
        })

        self.assertEqual((result['reply'], model), ('ok', 'claude-opus-5-6'))
        sent = post.call_args.kwargs
        self.assertEqual(sent['json']['model'], 'claude-opus-5-6')
        self.assertEqual(sent['json']['fallbacks'], 'default')
        self.assertEqual(sent['headers']['anthropic-beta'], 'server-side-fallback-2026-07-01')
        self.assertFalse(sent['json']['output_config']['format']['schema']['additionalProperties'])

    def test_unusable_answers_become_messages_for_the_coach(self):
        for payload, status in (
            ({'stop_reason': 'refusal', 'content': []}, 200),
            ({'stop_reason': 'max_tokens', 'content': []}, 200),
            ({'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': 'não é json'}]}, 200),
            ({}, 529),
        ):
            with self.subTest(payload=payload), self.assertRaises(program_edit_ai.ProgramEditAIError):
                self.call(payload, status=status)
