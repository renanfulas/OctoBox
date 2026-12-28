"""Interações do planejador recorrente com os formulários e calendários reais."""

from datetime import date, timedelta
from pathlib import Path

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from operations.models import ClassSession, WorkoutProgram
from operations.workout_program_catalog import ensure_default_workout_programs


pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def planner(page, live_server, e2e_owner_credentials):
    ensure_default_workout_programs()
    page.goto(f'{live_server.url}/login/funcionario/')
    page.locator('#id_username').fill(e2e_owner_credentials['username'])
    page.locator('#id_password').fill(e2e_owner_credentials['password'])
    page.locator('button[type="submit"]').click()
    page.wait_for_url('**/operacao/**', timeout=15_000)
    page.goto(f'{live_server.url}/grade-aulas/')
    panel = page.locator('#planner-board')
    expect(panel.locator('[data-planner-total]')).to_be_visible()
    return panel


def _pick_date(planner, name, day):
    picker = planner.locator(f'#id_{name}_picker')
    if picker.is_visible():
        picker.fill(day.isoformat())
        picker.blur()
    else:
        # O WebKit do Windows só implementa type=text. Abra o mês desejado
        # e escolha o dia na alternativa acessível do planejador.
        planner.locator(f'#id_{name}').fill(day.replace(day=1).strftime('%d%m%Y'))
        planner.locator(f'.planner-picker:has(#id_{name}_picker) button').click(timeout=3000)
        planner.get_by_role('button', name=day.strftime('%d/%m/%Y')).click(timeout=3000)


def test_planner_period_sequence_and_submission(page, planner):
    planner.locator('#id_title').fill('Recorrência E2E')
    planner.locator('#id_workout_program').select_option(str(WorkoutProgram.objects.get(slug='crossfit').pk))
    planner.locator('#id_start_time').fill('0700')
    planner.locator('#id_start_date').fill('27122026')
    _pick_date(planner, 'end_date', date(2027, 1, 23))
    expect(planner.locator('#id_end_date')).to_have_value('23/01/2027')
    expect(planner.locator('#id_start_date_picker')).to_have_value('2026-12-27')
    for i in range(7):
        planner.locator(f'#id_weekdays_{i}').set_checked(i in (0, 2, 4))
    expect(planner.locator('[data-planner-total]')).to_have_text('12 aulas previstas')
    expect(planner.locator('[data-planner-first] strong')).to_have_text('Seg, 28/12')
    expect(planner.locator('[data-planner-last] strong')).to_have_text('Sex, 22/01')
    planner.locator('#id_sequence_count').select_option('3')
    expect(planner.locator('[data-planner-total]')).to_have_text('48 aulas previstas')
    expect(planner.locator('[data-planner-times]')).to_contain_text('07:00 · 08:00 · 09:00 · 10:00')
    planner.locator('#id_start_time').fill('2300')
    expect(planner.locator('[data-planner-last] strong')).to_have_text('Sáb, 23/01')
    planner.locator('#id_start_time').fill('0700')
    planner.locator('#id_duration_minutes').fill('45')
    expect(planner.locator('[data-planner-times]')).to_contain_text('07:00 · 07:45 · 08:30 · 09:15')

    # Limites inclusivos, inclusive uma única data. A seleção do calendário
    # da grade deve preservar o dia exato, sem ajustar para segunda.
    _pick_date(planner, 'start_date', date(2027, 1, 22))
    expect(planner.locator('#id_start_date')).to_have_value('22/01/2027')
    planner.locator('#id_end_date').fill('220127')
    planner.locator('#id_end_date').blur()
    expect(planner.locator('#id_end_date')).to_have_value('22/01/2027')
    expect(planner.locator('[data-planner-total]')).to_have_text('4 aulas previstas')
    planner.get_by_role('button', name='Gerar aulas recorrentes').click()
    expect(page.get_by_text('4 aula(s) criada(s) com sucesso.', exact=False).first).to_be_visible()
    dates = ClassSession.objects.filter(title='Recorrência E2E').order_by('scheduled_at')
    assert [timezone.localtime(item.scheduled_at).strftime('%d/%m %H:%M') for item in dates] == [
        '22/01 07:00', '22/01 07:45', '22/01 08:30', '22/01 09:15',
    ]


def test_planner_validation_and_independent_delete(page, planner):
    start = planner.locator('#id_start_date')
    end = planner.locator('#id_end_date')
    start.fill('01062027')
    end.fill('31052027')
    expect(planner.locator('#id_end_date_error')).to_contain_text('igual ou posterior')
    expect(planner.locator('.planner-summary')).to_be_hidden()
    expect(planner.locator('#id_end_date_picker')).to_have_attribute('min', '2027-06-01')
    limit = date(2027, 6, 1) + timedelta(days=120)
    expect(planner.locator('#id_end_date_picker')).to_have_attribute('max', limit.isoformat())
    end.fill((limit + timedelta(days=1)).strftime('%d%m%Y'))
    expect(planner.locator('#id_end_date_error')).to_contain_text('120 dias')
    end.fill(limit.strftime('%d%m%Y'))
    expect(planner.locator('.planner-summary')).to_be_visible()
    end.fill('31022027')
    expect(planner.locator('#id_end_date_error')).to_contain_text('data válida')
    end.fill('01062027')
    for i in range(7):
        planner.locator(f'#id_weekdays_{i}').set_checked(i == 0)
    expect(planner.locator('#planner-weekdays-error')).to_contain_text('Nenhum dos dias')
    planner.locator('#id_weekdays_0').uncheck()
    expect(planner.locator('#planner-weekdays-error')).to_contain_text('pelo menos um dia')
    planner.locator('#id_weekdays_1').check()
    expect(planner.locator('[data-planner-total]')).to_have_text('1 aula prevista')
    expect(planner.locator('[data-planner-last]')).to_be_hidden()
    expect(planner.locator('[value="planner-reset"]')).to_have_count(0)
    page.locator('.planner-delete').click()
    dialog = page.locator('#planner-reset-dialog')
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role('button', name='Cancelar')).to_be_focused()
    dialog.get_by_role('button', name='Cancelar').click()
    expect(dialog).to_be_hidden()
    expect(end).to_have_value('01/06/2027')


@pytest.mark.browser_context_args(has_touch=True)
def test_planner_layout_and_calendar(page, planner, browser_name):
    folder = Path('tmp/visual_contract/class_grid_planner')
    folder.mkdir(parents=True, exist_ok=True)
    planner.locator('#id_title').fill('CrossFit 07h')
    planner.locator('#id_workout_program').select_option(str(WorkoutProgram.objects.get(slug='crossfit').pk))
    planner.locator('#id_start_time').fill('0700')
    planner.locator('#id_start_date').fill('27122026')
    planner.locator('#id_end_date').fill('23012027')
    planner.locator('#id_end_date').blur()
    for i in range(7):
        planner.locator(f'#id_weekdays_{i}').set_checked(i in (0, 2, 4))
    planner.locator('#id_weekdays_6').blur()
    for width in (1920, 1440, 1280, 1024, 768, 430, 390, 360, 320):
        page.set_viewport_size({'width': width, 'height': 900})
        assert planner.evaluate("""panel => [panel, ...panel.querySelectorAll('.planner-layout, .planner-field, .planner-day, .planner-summary')]
            .every(el => el.scrollWidth <= el.clientWidth + 1)"""), width
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'), width
        if width in (1920, 1440, 1280, 390, 320):
            for theme in ('light', 'dark'):
                page.evaluate('theme => document.body.dataset.theme = theme', theme)
                planner.screenshot(path=folder / f'{browser_name}-{width}-{theme}.png', animations='disabled')
                # As cores legadas da raiz podem continuar claras quando o tema muda no body.
                assert planner.evaluate("""panel => {
                    const sample = document.createElement('span');
                    sample.style.color = 'var(--theme-text-primary)';
                    panel.append(sample);
                    const expected = getComputedStyle(sample).color;
                    sample.remove();
                    return [...panel.querySelectorAll('h2, .planner-field label')]
                        .every(el => getComputedStyle(el).color === expected);
                }"""), (width, theme)
    page.set_viewport_size({'width': 390, 'height': 844})
    field = planner.locator('#id_start_date')
    field.fill('14102027')
    field.blur()
    trigger = planner.locator('.planner-picker:has(#id_start_date_picker) :is(input, button):visible')
    for _ in range(2):
        trigger.tap(timeout=5000)
        page.keyboard.press('Escape')
        expect(field).to_have_value('14/10/2027')
    trigger.click(timeout=5000)
    if planner.locator('#planner-calendar').is_visible():
        dialog = planner.locator('#planner-calendar')
        dialog.screenshot(path=folder / f'{browser_name}-calendar.png', animations='disabled')
        dialog.get_by_role('button', name='Próximo mês').click()
        expect(dialog.get_by_role('button', name='21/11/2027')).to_be_visible()
        dialog.get_by_role('button', name='Mês anterior').click()
        dialog.get_by_role('button', name='21/10/2027').click()
        expect(dialog).to_be_hidden()
    elif browser_name == 'chromium':
        page.keyboard.press('ArrowDown')
        page.keyboard.press('Enter')
    else:
        page.keyboard.press('Escape')
        _pick_date(planner, 'start_date', date(2027, 10, 21))
    expect(field).to_have_value('21/10/2027')
