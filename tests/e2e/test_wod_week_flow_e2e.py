"""
ARQUIVO: a semana de WOD de ponta a ponta, do texto colado até o app do aluno.

POR QUE EXISTE:
- cada etapa tem teste próprio, mas o que quebra o coach é a passagem entre
  elas: recarregar, clicar duas vezes, desfazer, corrigir um dia já enviado.

O QUE ESTE ARQUIVO FAZ:
1. percorre a semana real do box (docs/plans/wod-smart-paste-corda.md).
2. confere no banco o que a tela afirma, a cada passo.
3. guarda capturas em tmp/visual_contract/wod_week para inspeção humana.
"""

from datetime import datetime, timedelta
from pathlib import Path
import re
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from playwright.sync_api import Browser, Page, expect

from operations.models import ClassSession, ClassType, WorkoutProgram
from operations.workout_program_catalog import ensure_default_workout_programs
from shared_support.box_runtime import get_box_runtime_slug
from student_app.models import SessionWorkout, SessionWorkoutStatus, WeeklyWodPlan
from student_identity.infrastructure.session import build_student_session_value
from student_identity.models import (
    StudentBoxMembership,
    StudentBoxMembershipStatus,
    StudentIdentity,
    StudentIdentityProvider,
    StudentIdentityStatus,
)
from students.models import Student


ROOT = Path(__file__).resolve().parents[2]
REAL_WEEK = (ROOT / 'docs/plans/wod-smart-paste-corda.md').read_text(encoding='utf-8').split(
    '## Fixture de referência'
)[1].split('```')[1].strip()
SHOTS = ROOT / 'tmp' / 'visual_contract' / 'wod_week'
VIEWS = {
    'computador-claro': ({'width': 1366, 'height': 768}, 'light'),
    'celular-escuro': ({'width': 390, 'height': 844}, 'dark'),
}

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def _login(page, live_server, credentials, theme):
    page.add_init_script(f"window.localStorage.setItem('octobox-theme', '{theme}')")
    page.goto(f'{live_server.url}/login/funcionario/')
    page.locator('#id_username').fill(credentials['username'])
    page.locator('#id_password').fill(credentials['password'])
    page.locator('button[type="submit"]').click()
    page.wait_for_url('**/operacao/**', timeout=15_000)


def _week_of_classes(coach):
    ensure_default_workout_programs()
    program = WorkoutProgram.objects.get(slug='crossfit')
    today = timezone.localdate()
    # A primeira aula precisa estar no futuro mesmo quando o teste roda na segunda à noite.
    monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    for day in range(6):
        for hour in ((7, 12, 19) if day < 5 else (9,)):
            ClassSession.objects.create(
                title=f'CrossFit {hour}h', class_type=ClassType.CROSS, workout_program=program, coach=coach,
                scheduled_at=timezone.make_aware(
                    datetime.combine(monday + timedelta(days=day), datetime.min.time()).replace(hour=hour)
                ),
                duration_minutes=60, capacity=16,
            )
    return monday


def _select_week(page, monday):
    page.locator('input[name="week_start"]').fill(monday.strftime('%d/%m/%Y'))


def _submit_delivery(page, button):
    # O HTMX só substitui a semana depois que o servidor termina a operação em lote.
    with page.expect_response(
        lambda response: response.request.method == 'POST' and response.url.endswith('/operacao/wod/paste/')
    ) as result:
        button.click()
    assert result.value.ok, result.value.status


def _assert_page_is_sound(page, name):
    """Sem rolagem lateral e com alvos de toque confortáveis em toda etapa."""
    page.wait_for_timeout(250)
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=SHOTS / f'{name}.png', full_page=True)
    problems = page.evaluate(
        """() => {
          const out = [];
          if (document.documentElement.scrollWidth - document.documentElement.clientWidth > 1) out.push('rolagem lateral');
          document.querySelectorAll('#wod-week button, #wod-week a.button, #wod-week select, #wod-week input[type=text]').forEach(el => {
            const box = el.getBoundingClientRect();
            if (box.width && box.height < 43.5) out.push(`alvo pequeno: ${el.innerText || el.name} ${box.height}`);
          });
          return out;
        }"""
    )
    assert not problems, (name, problems)


def _open_student_wod(page, live_server, session):
    token = uuid4().hex[:10]
    student = Student.objects.create(
        full_name='Aluno Semana', phone=f'55119{int(token, 16) % 100000000:08d}', email=f'semana-{token}@example.test',
    )
    box_slug = get_box_runtime_slug()
    identity = StudentIdentity.objects.create(
        student_id=student.id, student_name=student.full_name, box_root_slug=box_slug, primary_box_root_slug=box_slug,
        provider=StudentIdentityProvider.GOOGLE, provider_subject=f'semana-{token}', email=student.email,
        status=StudentIdentityStatus.ACTIVE,
    )
    StudentBoxMembership.objects.create(
        identity=identity, student_id=student.id, box_root_slug=box_slug, status=StudentBoxMembershipStatus.ACTIVE,
    )
    page.context.add_cookies([{
        'name': 'octobox_student_session', 'url': live_server.url,
        'value': build_student_session_value(identity_id=identity.id, box_root_slug=box_slug),
    }])
    page.goto(f'{live_server.url}/aluno/wod/?session_id={session.id}')
    page.wait_for_load_state('networkidle')


def _edit_line(page, current, new):
    page.get_by_role('button', name=current, exact=False).first.click()
    editor = page.locator('.wod-line-editor')
    editor.get_by_label('O aluno vai ler').fill(new)
    editor.get_by_role('button', name='Salvar').click()
    expect(editor).to_have_count(0)


def _statuses():
    return sorted(SessionWorkout.objects.values_list('status', flat=True))


@pytest.mark.parametrize('view', VIEWS)
def test_week_from_paste_to_student(browser: Browser, live_server, e2e_owner_credentials, view):
    viewport, theme = VIEWS[view]
    context = browser.new_context(viewport=viewport, has_touch=viewport['width'] < 700)
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    coach = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    monday = _week_of_classes(coach)
    heading = page.locator('#wod-week-title')
    try:
        _login(page, live_server, e2e_owner_credentials, theme)

        # 1. Colar
        page.goto(f'{live_server.url}/operacao/wod/paste/')
        expect(heading).to_have_text('Cole o treino da semana')
        _select_week(page, monday)
        page.locator('[name=source_text]').fill(REAL_WEEK)
        _assert_page_is_sound(page, f'{view}-1-colar')
        page.locator('[name=workout_program]').select_option(label='CrossFit')
        page.get_by_role('button', name='Organizar a semana').click()

        # 2. Conferir: a semana real não gera nenhuma dúvida
        expect(heading).to_have_text('Confira a semana')
        expect(page.locator('.wod-day')).to_have_count(5)
        expect(page.locator('.wod-line--doubt')).to_have_count(0)
        expect(page.locator('.wod-week__bar .button')).to_have_text('Enviar para 15 aulas')
        expect(page.locator('.wod-day').nth(1)).to_contain_text('Aulas 7h, 12h, 19h')
        expect(page.locator('.wod-day').nth(1)).to_contain_text('E: rest')
        expect(page.locator('.wod-review__notes')).to_contain_text('Sábado, 9h')
        _assert_page_is_sound(page, f'{view}-2-conferir')
        page.reload()
        expect(heading).to_have_text('Confira a semana')
        assert WeeklyWodPlan.objects.count() == 1

        _edit_line(page, '7 back squat', '6 back squat')
        expect(page.get_by_role('button', name='6 back squat')).to_be_focused()
        page.get_by_role('button', name='60 bjo').click()
        page.wait_for_timeout(250)
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=SHOTS / f'{view}-3-corrigir-linha-tela.png')
        cancel = page.locator('.wod-line-editor').get_by_role('button', name='Cancelar').bounding_box()
        assert cancel['y'] + cancel['height'] <= page.locator('.wod-week__bar').bounding_box()['y']
        _assert_page_is_sound(page, f'{view}-3-corrigir-linha')
        page.keyboard.press('Escape')
        expect(page.locator('.wod-line-editor')).to_have_count(0)

        # Editar o texto não perde a correção
        page.get_by_role('link', name='Editar o texto').click()
        expect(page.get_by_text('Você corrigiu 1 linha')).to_be_visible()
        page.get_by_role('button', name='Organizar a semana').click()
        expect(page.get_by_role('button', name='6 back squat')).to_be_visible()

        # 3. Enviar, com a resposta caindo no meio: o segundo clique recupera o mesmo envio
        send = page.get_by_role('button', name='Enviar para 15 aulas')

        def commit_then_drop(route):
            route.fetch()
            route.abort(error_code='failed')

        page.once('dialog', lambda dialog: dialog.accept())
        page.route('**/operacao/wod/paste/', commit_then_drop)
        with page.expect_event('requestfailed'):
            send.click()
        page.unroute('**/operacao/wod/paste/', commit_then_drop)
        assert _statuses() == [SessionWorkoutStatus.PENDING_APPROVAL] * 15
        _submit_delivery(page, send)
        expect(heading).to_have_text('Treino enviado para 15 aulas')
        assert SessionWorkout.objects.count() == 15
        _assert_page_is_sound(page, f'{view}-4-pronto')
        page.reload()
        expect(heading).to_have_text('Treino enviado para 15 aulas')
        assert SessionWorkout.objects.count() == 15

        # 4. Desfazer devolve para a conferência com o ajuste
        _submit_delivery(page, page.get_by_role('button', name='Desfazer envio'))
        expect(heading).to_have_text('Confira a semana')
        expect(page.get_by_role('button', name='6 back squat')).to_be_visible()
        _assert_page_is_sound(page, f'{view}-5-desfeito')
        assert not SessionWorkout.objects.exists()
        _submit_delivery(page, send)
        expect(heading).to_have_text('Treino enviado para 15 aulas')

        # 5. Aprovar
        _submit_delivery(page, page.get_by_role('button', name='Aprovar 15 aulas'))
        expect(heading).to_have_text('Os alunos já veem os treinos')
        _assert_page_is_sound(page, f'{view}-6-publicado')
        assert _statuses() == [SessionWorkoutStatus.PUBLISHED] * 15

        # 6. Corrigir só a quarta, já publicada
        page.get_by_role('link', name='Corrigir quarta').click()
        expect(heading).to_have_text('Corrija o treino de quarta')
        expect(page.locator('.wod-day')).to_have_count(1)
        expect(page.locator('.wod-week__bar')).to_contain_text('Nada mudou')
        _edit_line(page, '60 bjo', '50 burpee')
        expect(page.locator('.wod-week__bar')).to_contain_text('3 aulas já publicadas saem do app dos alunos')
        _assert_page_is_sound(page, f'{view}-7-corrigir-dia')
        _submit_delivery(page, page.get_by_role('button', name='Reenviar para 3 aulas'))
        expect(heading).to_have_text('3 aulas esperam aprovação')
        _assert_page_is_sound(page, f'{view}-8-reenviado')
        assert _statuses().count(SessionWorkoutStatus.PENDING_APPROVAL) == 3
        # Trocar exercício já publicado é mudança sensível: nunca vai em lote
        expect(page.get_by_role('button', name='Aprovar 3 aulas')).to_have_count(0)
        for left in (3, 2, 1):
            page.goto(f'{live_server.url}/operacao/wod/paste/?plano={WeeklyWodPlan.objects.get().pk}')
            page.get_by_role('link', name=f'Revisar {left} aula').click()
            form = page.locator('form.coach-wod-approve-form').first
            form.locator('[name=confirm_sensitive_changes]').check()
            if left == 3:
                page.screenshot(path=SHOTS / f'{view}-8b-aprovacoes.png', full_page=True)
            with page.expect_navigation():
                form.get_by_role('button', name='Aprovar e publicar').click()
        page.goto(f'{live_server.url}/operacao/wod/paste/?plano={WeeklyWodPlan.objects.get().pk}')
        expect(heading).to_have_text('Os alunos já veem os treinos')

        # 7. O aluno lê o que o coach conferiu
        def session_at(day, hour):
            return ClassSession.objects.get(scheduled_at=timezone.make_aware(
                datetime.combine(monday + timedelta(days=day), datetime.min.time()).replace(hour=hour)
            ))

        _open_student_wod(page, live_server, session_at(2, 12))
        expect(page.locator('body')).to_contain_text('50 burpee')
        expect(page.locator('body')).not_to_contain_text('60 bjo')
        page.goto(f'{live_server.url}/aluno/wod/?session_id={session_at(1, 7).id}')
        expect(page.locator('body')).to_contain_text('A: 6 push jerk')
        expect(page.locator('body')).to_contain_text('400 run')
        expect(page.locator('body')).not_to_contain_text('400 reps')
        page.screenshot(path=SHOTS / f'{view}-9-aluno-terca.png', full_page=True)
        page.goto(f'{live_server.url}/aluno/wod/?session_id={session_at(0, 7).id}')
        expect(page.locator('body')).to_contain_text(re.compile('65% do RM|65%'))
        page.screenshot(path=SHOTS / f'{view}-9-aluno-segunda.png', full_page=True)
        assert not errors, errors
    finally:
        context.close()


def test_pending_line_blocks_delivery_and_saved_load_matches_student(page: Page, live_server, e2e_owner_credentials):
    coach = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    monday = _week_of_classes(coach)
    page.set_viewport_size({'width': 375, 'height': 812})
    _login(page, live_server, e2e_owner_credentials, 'dark')
    page.goto(f'{live_server.url}/operacao/wod/paste/?novo=1')
    _select_week(page, monday)
    page.locator('[name=workout_program]').select_option(label='CrossFit')
    page.locator('[name=source_text]').fill('Segunda\nForça\n5 back squat 75%\nWOD\n10 burpees')
    page.get_by_role('button', name='Organizar a semana').click()
    send = page.get_by_role('button', name='Enviar para 3 aulas')
    expect(send).to_be_enabled()
    page.get_by_role('button', name='10 burpees').click()
    editor = page.locator('.wod-line-editor')
    editor.get_by_label('O aluno vai ler').fill('20 burpees')
    expect(send).to_be_disabled()
    expect(page.locator('.wod-week__bar')).to_contain_text('Salve ou cancele')
    page.once('dialog', lambda dialog: dialog.dismiss())
    page.get_by_role('button', name='5 back squat').click()
    expect(editor.get_by_label('O aluno vai ler')).to_have_value('20 burpees')
    editor.get_by_role('button', name='Cancelar').click()
    expect(send).to_be_enabled()
    expect(page.locator('.wod-week__bar')).to_contain_text('depois da aprovação')
    _edit_line(page, '10 burpees', '20 burpees')
    _edit_line(page, '5 back squat', '5 back squat')
    _submit_delivery(page, send)
    _submit_delivery(page, page.get_by_role('button', name='Aprovar 3 aulas'))
    expect(page.locator('#wod-week-title')).to_have_text('Os alunos já veem os treinos')
    _open_student_wod(page, live_server, ClassSession.objects.order_by('scheduled_at').first())
    expect(page.locator('body')).to_contain_text('20 burpees')
    expect(page.locator('body')).to_contain_text('5 back squat')
    expect(page.locator('body')).not_to_contain_text('75%')


def test_doubts_are_resolved_in_place(page: Page, live_server, e2e_owner_credentials):
    coach = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    monday = _week_of_classes(coach)
    page.set_viewport_size({'width': 390, 'height': 844})
    _login(page, live_server, e2e_owner_credentials, 'light')
    page.goto(f'{live_server.url}/operacao/wod/paste/')
    _select_week(page, monday)
    page.locator('[name=source_text]').fill('Segunda\nWod\n10 zumbi walk\n12 flutter xpto\n400 run')
    page.locator('[name=workout_program]').select_option(label='CrossFit')
    page.get_by_role('button', name='Organizar a semana').click()

    primary = page.locator('.wod-week__bar .button')
    expect(primary).to_have_text('Resolver 2 dúvidas')
    primary.click()
    expect(page.locator('#duvida-1')).to_be_focused()
    _assert_page_is_sound(page, 'celular-claro-duvidas')
    page.locator('#duvida-1').get_by_role('button', name='Deixar como escrevi').click()
    expect(primary).to_have_text('Resolver 1 dúvida')
    page.locator('#duvida-1').get_by_role('button', name='Escolher exercício').click()
    page.locator('.wod-line-editor').get_by_label('Exercício').select_option(label='Lunge')
    page.locator('.wod-line-editor').get_by_role('button', name='Salvar').click()
    expect(primary).to_have_text('Enviar para 3 aulas')
    expect(page.get_by_role('button', name='12 flutter xpto')).to_contain_text('Lunge')


def test_composer_errors_keep_the_text(page: Page, live_server, e2e_owner_credentials):
    _login(page, live_server, e2e_owner_credentials, 'light')
    page.goto(f'{live_server.url}/operacao/wod/paste/?novo=1')
    text = 'Segunda\nWod\n400 run\n\nSegunda\nWod\n10 push up'
    page.locator('[name=source_text]').fill(text)
    page.locator('[name=workout_program]').select_option(label='CrossFit')
    page.get_by_role('button', name='Organizar a semana').click()
    expect(page.locator('.wod-week__alert')).to_contain_text('Segunda aparece 2 vezes')
    expect(page.locator('[name=source_text]')).to_have_value(text)
    _assert_page_is_sound(page, 'celular-claro-erro-no-texto')

    # Sem aula na grade: o treino fica salvo e a tela diz o próximo passo
    page.locator('[name=source_text]').fill('Segunda\nWod\n400 run')
    page.get_by_role('button', name='Organizar a semana').click()
    expect(page.locator('.wod-week__bar')).to_contain_text('Não há aula de CrossFit')
    expect(page.get_by_role('link', name='Abrir a Grade de aulas')).to_be_visible()


WHATSAPP_WEEK = """*SEG* 💪
Aquecimento
2 rounds
10 agachamentos
10 flexões

*Força*
Back squat 5x5 @75%
Subindo a carga

*WOD*
AMRAP 12'
10 burpees
15 KB swings (24/16)
200m corrida

*TER* 🔥
WOD
For time
RX
30 bar muscle up
Scaled
30 pull ups
"""


@pytest.mark.parametrize('view', VIEWS)
def test_text_copied_from_whatsapp_needs_no_fixing(browser: Browser, live_server, e2e_owner_credentials, view):
    viewport, theme = VIEWS[view]
    context = browser.new_context(viewport=viewport, has_touch=viewport['width'] < 700)
    page = context.new_page()
    monday_date = _week_of_classes(get_user_model().objects.get(username=e2e_owner_credentials['username']))
    heading = page.locator('#wod-week-title')
    try:
        _login(page, live_server, e2e_owner_credentials, theme)
        page.goto(f'{live_server.url}/operacao/wod/paste/?novo=1')
        _select_week(page, monday_date)
        page.locator('[name=source_text]').fill(WHATSAPP_WEEK)
        page.locator('[name=workout_program]').select_option(label='CrossFit')
        page.get_by_role('button', name='Organizar a semana').click()
        expect(heading).to_have_text('Confira a semana')
        expect(page.locator('.wod-line--doubt')).to_have_count(0)
        expect(page.locator('.wod-week__bar .button')).to_have_text('Enviar para 6 aulas')
        monday, tuesday = page.locator('.wod-day').nth(0), page.locator('.wod-day').nth(1)
        expect(monday.locator('.wod-line')).to_contain_text([
            '10 agachamentos', '10 flexões', 'Back squat 5x5', '10 burpees', '15 KB swings', '200m corrida',
        ])
        expect(monday.locator('.wod-line').nth(0)).to_contain_text('Air squat')
        expect(tuesday.locator('.wod-block__head')).to_contain_text(['RX', 'Scaled'])
        expect(page.locator('.wod-review__notes')).to_contain_text(
            'Quarta, Quinta, Sexta e Sábado: o texto não tem treino para estes dias. 10 aulas ficam sem WOD.'
        )
        _assert_page_is_sound(page, f'{view}-whatsapp-conferir')

        # Sem dia no texto: a tela pergunta e soma a resposta à semana já colada
        page.goto(f'{live_server.url}/operacao/wod/paste/?novo=1')
        _select_week(page, monday_date)
        page.locator('[name=source_text]').fill("AMRAP 12'\n10 burpees\n15 wall balls")
        page.locator('[name=workout_program]').select_option(label='CrossFit')
        page.get_by_role('button', name='Organizar a semana').click()
        question = page.get_by_role('group', name='De qual dia é este treino?')
        expect(question).to_be_visible()
        _assert_page_is_sound(page, f'{view}-sem-dia')
        # Enter no campo da semana não escolhe um dia pelo coach.
        with page.expect_navigation():
            page.locator('[name=week_start]').press('Enter')
        expect(question).to_be_visible()
        question.get_by_role('button', name='Quarta').click()
        expect(heading).to_have_text('Confira a semana')
        expect(page.locator('.wod-day h2')).to_have_text(['Segunda', 'Terça', 'Quarta'])
        expect(page.locator('.wod-review__notes')).to_contain_text('Segunda e Terça: já estavam nesta semana.')
        page.get_by_role('link', name='Editar o texto').click()
        expect(page.locator('[name=source_text]')).to_have_value(re.compile("Quarta\nAMRAP 12'"))

        # O aluno recebe a semana do WhatsApp com níveis separados e medidas sem "reps"
        page.get_by_role('button', name='Organizar a semana').click()
        _submit_delivery(page, page.get_by_role('button', name='Enviar para 9 aulas'))
        _submit_delivery(page, page.get_by_role('button', name='Aprovar 9 aulas'))
        expect(heading).to_have_text('Os alunos já veem os treinos')
        sessions = [ClassSession.objects.filter(scheduled_at__date=monday_date + timedelta(days=day)).first() for day in (0, 1)]
        _open_student_wod(page, live_server, sessions[0])
        body = page.locator('body')
        expect(body).to_contain_text('Back squat 5x5')
        expect(body).to_contain_text('Subindo a carga')
        expect(body).to_contain_text('200m corrida')
        expect(body).not_to_contain_text('200m reps')
        page.screenshot(path=SHOTS / f'{view}-whatsapp-aluno-segunda.png', full_page=True)
        page.goto(f'{live_server.url}/aluno/wod/?session_id={sessions[1].id}')
        expect(page.get_by_role('heading', name='RX')).to_be_visible()
        expect(page.get_by_role('heading', name='Scaled')).to_be_visible()
        page.screenshot(path=SHOTS / f'{view}-whatsapp-aluno-terca.png', full_page=True)
    finally:
        context.close()
