"""
ARQUIVO: contrato visual + fluxo E2E do Smart Paste semanal (operations).

POR QUE EXISTE:
- Sessão de QA manual em viewport mobile (390x844) achou um bug que nenhum
  teste unitário pegava: o campo "Início da semana" grava/exibe sempre
  dd/mm/aaaa desde o fix do calendário (PR #172/#246), mas o CSS que
  dimensiona esse input ficou parado no formato antigo "dd/mm" (width: 9ch)
  e cortava visualmente o último dígito do ano — "14/09/202" em vez de
  "14/09/2026", sem nenhum indício visual (text-overflow: clip). O valor
  gravado no backend sempre esteve correto, então nenhum teste de
  tests/test_workout_smart_paste.py (que só olha response.context / HTML
  bruto) conseguiria pegar isso — é 100% um bug de layout renderizado.
- Complementa esse teste dedicado com um contrato visual mais amplo
  (overflow horizontal, dúvida corrigida na própria linha, contraste) e um
  golden path E2E do fluxo principal (colar -> organizar -> confirmar ->
  replicar), no mesmo padrão de tests/e2e/test_students_visual_contract.py.

O QUE ESTE ARQUIVO FAZ:
1. test_week_start_field_never_clips_the_year: regressão dedicada do bug
   acima. Mede scrollWidth vs clientWidth do input real (não confia no
   `value` do campo), parametrizado por viewport (mobile/desktop) e tema.
2. test_smart_paste_visual_baseline_contract: sem overflow horizontal em
   nenhum estado da tela, editor de linha dentro da tela, contraste 4,5:1.
3. test_smart_paste_golden_path_end_to_end: fluxo completo sem pendências
   (texto resolvido só pelo dicionário estático, sem chave de API em CI):
   colar -> conferir -> enviar -> repetir em outra semana sem tocar na enviada.
4. test_smart_paste_rejects_source_text_over_line_limit: hardening
   anti-spam (SMART_PASTE_MAX_LINES) tem que bloquear ANTES de qualquer
   chamada ao Haiku — cobre o guard mais barato de errar silenciosamente.

Ver docs/testing/e2e-guide.md para convenções gerais de teste E2E.
"""

from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from playwright.sync_api import Browser, Page, expect

from operations.models import ClassSession, ClassType, SessionStatus, WorkoutTemplate
from operations.workout_program_catalog import ensure_default_workout_programs
from student_app.models import ReplicationBatch, SessionWorkout, SessionWorkoutStatus, WeeklyWodPlan, WeeklyWodPlanStatus, WodInputDraft
from student_identity.infrastructure.session import build_student_session_value
from student_identity.models import StudentBoxMembership, StudentBoxMembershipStatus, StudentIdentity, StudentIdentityProvider, StudentIdentityStatus
from students.models import Student
from shared_support.box_runtime import get_box_runtime_slug


VIEWPORTS = {
    "mobile": {"width": 390, "height": 844},
    "iphone15": {"width": 393, "height": 852},
    "desktop": {"width": 1440, "height": 1100},
}

THEMES = ("light", "dark")

# Mesmo texto de tests/test_workout_smart_paste.py (SMART_PASTE_SAMPLE):
# todos os movimentos resolvem pelo dicionário estático, sem pendência de
# revisão e sem precisar de chave de API do Anthropic em CI.
CLEAN_SAMPLE_WOD = """Segunda
Mobilidade

Aquecimento
3x
10 lunges
8 front squat
20 sit up"""


def _login(page: Page, base_url: str, credentials: dict) -> None:
    page.goto(f"{base_url}/login/funcionario/")
    page.locator("#id_username").fill(credentials["username"])
    page.locator("#id_password").fill(credentials["password"])
    page.locator('button[type="submit"]').click()
    page.wait_for_url("**/operacao/**", timeout=15_000)


def _set_theme(page: Page, theme: str) -> None:
    page.evaluate(
        """theme => {
            window.localStorage.setItem("octobox-theme", theme);
            document.body.dataset.theme = theme;
        }""",
        theme,
    )


def _horizontal_overflow(page: Page) -> int:
    return page.evaluate(
        "() => Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth)"
    )


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("viewport_name,viewport", VIEWPORTS.items())
@pytest.mark.parametrize("theme", THEMES)
def test_week_start_field_never_clips_the_year(
    browser: Browser,
    live_server,
    e2e_owner_credentials,
    viewport_name: str,
    viewport: dict[str, int],
    theme: str,
):
    """
    Regressão: o input "Início da semana" precisa caber dd/mm/aaaa inteiro.

    O form já chega da view com o valor inicial formatado (próxima segunda,
    10 caracteres) — não precisa colar nada para reproduzir o bug original.
    """
    context = browser.new_context(viewport=viewport)
    page = context.new_page()
    try:
        _login(page, live_server.url, e2e_owner_credentials)
        _set_theme(page, theme)

        page.goto(f"{live_server.url}/operacao/wod/paste/")
        page.wait_for_load_state("networkidle")

        field = page.locator("input[data-smart-date-input]").first
        expect(field).to_be_visible()

        value = field.input_value()
        assert len(value) == 10, f"esperava dd/mm/aaaa (10 chars), recebeu {value!r}"

        overflow = page.evaluate(
            "(el) => Math.max(0, el.scrollWidth - el.clientWidth)",
            field.element_handle(),
        )
        assert overflow <= 1, (
            f"campo 'Início da semana' corta o valor {value!r} visualmente "
            f"({overflow}px de overflow) em viewport={viewport_name} tema={theme} — "
            "o CSS de .smart-paste-date-input-wrap input[data-smart-date-input] "
            "ficou pequeno demais para dd/mm/aaaa"
        )
    finally:
        context.close()


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_calendar_selection_keeps_year_and_snaps_to_monday(page: Page, live_server, e2e_owner_credentials):
    """QA do calendário: a seleção nativa preserva o ano e sempre grava a segunda da semana."""
    _login(page, live_server.url, e2e_owner_credentials)
    page.set_viewport_size(VIEWPORTS["mobile"])
    page.goto(f"{live_server.url}/operacao/wod/paste/")
    page.wait_for_load_state("networkidle")

    # 30/09/2026 é quarta-feira. O evento é o mesmo emitido pelo picker
    # nativo após o coach escolher o dia; não dependemos da UI do SO.
    page.locator("#smart-paste-week-start-picker").evaluate(
        """picker => {
            picker.value = '2026-09-30';
            picker.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )

    field = page.locator("input[data-smart-date-input]").first
    expect(field).to_have_value("28/09/2026")
    expect(page.locator("#smart-paste-week-start-picker")).to_have_value("2026-09-28")


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
@pytest.mark.browser_context_args(has_touch=True)
@pytest.mark.parametrize('viewport', (VIEWPORTS['mobile'], VIEWPORTS['desktop']))
@pytest.mark.parametrize(('interaction', 'supports_show_picker'), (
    ('mouse', True), ('mouse', False), ('touch', True), ('touch', False), ('keyboard', True),
))
def test_filled_calendar_reopens_after_cancel_and_same_date(
    page: Page, browser_name: str, live_server, e2e_owner_credentials, viewport, supports_show_picker, interaction,
):
    """Abrir/fechar com data preenchida não pode perder o próximo clique real."""
    actor = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    _login(page, live_server.url, e2e_owner_credentials)
    today = timezone.localdate()
    monday = today + timedelta(days=(7 - today.weekday()) % 7)
    ClassSession.objects.create(
        title='Limite para testar abertura do calendário', coach=actor,
        scheduled_at=timezone.make_aware(datetime.combine(monday + timedelta(weeks=8), datetime.min.time()).replace(hour=12)),
        duration_minutes=60, capacity=16, class_type=ClassType.CROSS,
    )
    page.set_viewport_size(viewport)
    page.goto(f'{live_server.url}/operacao/wod/paste/')
    if not supports_show_picker:
        page.evaluate("HTMLInputElement.prototype.showPicker = undefined")
    field = page.locator('input[name="week_start"]')
    original = field.input_value()
    original_date = datetime.strptime(original, '%d/%m/%Y').date()
    trigger = page.locator('.smart-paste-date-trigger').first

    def open_calendar():
        if interaction == 'keyboard':
            field.focus()
            field.press('Tab')
            expect(page.locator('#smart-paste-week-start-picker')).to_be_focused()
            page.keyboard.press('Space')
            return
        trigger.scroll_into_view_if_needed()
        bounds = trigger.bounding_box()
        assert bounds
        x, y = bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2
        if interaction == 'touch':
            page.touchscreen.tap(x, y)
        else:
            page.mouse.click(x, y)

    for _ in range(3):
        open_calendar()
        page.keyboard.press('Escape')
        expect(field).to_have_value(original)
    open_calendar()
    page.keyboard.press('Enter')  # confirmar a data existente também precisa permitir reabrir
    expect(field).to_have_value(original)
    open_calendar()
    if browser_name == 'webkit':
        # Playwright WebKit não expõe a superfície nativa do input[type=date].
        # Dispare o mesmo change que o picker do SO emite; a abertura/cancelamento
        # continua sendo exercitada, e o picker real fica no roteiro de iPhone.
        picker = page.locator('#smart-paste-week-start-picker')
        picker.evaluate(
            "(el, value) => { el.value = value; el.dispatchEvent(new Event('change', { bubbles: true })); }",
            (original_date + timedelta(days=7)).isoformat(),
        )
    else:
        page.keyboard.press('ArrowDown')
        page.keyboard.press('Enter')
    expect(field).to_have_value((original_date + timedelta(days=7)).strftime('%d/%m/%Y'))
    if interaction == 'touch' and supports_show_picker and viewport == VIEWPORTS['mobile']:
        screenshot_dir = Path('tmp') / 'visual_contract' / 'smart_paste'
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        page.locator('.smart-paste-date-field').screenshot(path=screenshot_dir / 'calendar-filled-mobile.png')


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_planner_day_apply_modes_can_be_selected_with_keyboard(page: Page, live_server, e2e_owner_credentials):
    """Os modos de aplicação são rádios nativos acessíveis por Tab e setas."""
    actor = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    ensure_default_workout_programs()
    WorkoutTemplate.objects.create(name='Template de teclado E2E', created_by=actor, is_active=True)

    _login(page, live_server.url, e2e_owner_credentials)
    page.goto(f'{live_server.url}/operacao/wod/planner/')
    page.locator('[data-wod-day-apply-trigger]').first.click()
    dialog = page.locator('[data-wod-day-apply-dialog]')
    expect(dialog).to_be_visible()
    assert dialog.get_attribute('data-apply-url') == '/operacao/wod/planner/dia/programa/confirmar/'

    program = dialog.locator('[data-wod-day-apply-program]')
    replace_empty = dialog.locator('input[name="wod_day_apply_mode"][value="replace_empty"]')
    overwrite = dialog.locator('input[name="wod_day_apply_mode"][value="overwrite"]')
    program.select_option(label='CrossFit')
    program.focus()
    page.keyboard.press('Tab')
    expect(replace_empty).to_be_focused()
    page.keyboard.press('ArrowDown')
    expect(overwrite).to_be_checked()
    expect(overwrite).to_be_focused()
    assert overwrite.locator('xpath=..').evaluate('el => getComputedStyle(el).outlineStyle') != 'none'
    assert dialog.locator('.wod-day-apply__search').evaluate(
        'el => getComputedStyle(el).backgroundColor'
    ) != 'rgba(0, 0, 0, 0)'


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('theme', THEMES)
def test_wod_template_archive_dialog_has_readable_colors(page: Page, live_server, e2e_owner_credentials, theme):
    actor = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    WorkoutTemplate.objects.create(name='Template para arquivo E2E', created_by=actor, is_active=True)

    _login(page, live_server.url, e2e_owner_credentials)
    page.set_viewport_size(VIEWPORTS['mobile'])
    _set_theme(page, theme)
    page.goto(f'{live_server.url}/operacao/wod/templates/')
    page.locator('[data-wod-archive-all-open]').click()
    dialog = page.locator('[data-wod-archive-all-dialog]')
    expect(dialog).to_be_visible()
    bounds = dialog.bounding_box()
    assert bounds and 0 <= bounds['y'] < VIEWPORTS['mobile']['height']
    assert bounds['y'] + bounds['height'] <= VIEWPORTS['mobile']['height'] + 1
    dialog.locator('[data-wod-archive-confirm-input]').fill('ARQUIVAR')
    button = dialog.locator('[data-wod-archive-submit]')
    expect(button).to_be_enabled()
    assert button.evaluate('el => getComputedStyle(el).backgroundImage') == 'none'
    color = button.evaluate('''el => {
        const canvas = document.createElement('canvas');
        canvas.width = canvas.height = 1;
        const context = canvas.getContext('2d');
        context.fillStyle = getComputedStyle(el).color;
        context.fillRect(0, 0, 1, 1);
        return Array.from(context.getImageData(0, 0, 1, 1).data).slice(0, 3);
    }''')
    assert max(color) < 100, color
    assert _horizontal_overflow(page) <= 1
    screenshot_dir = Path('tmp') / 'visual_contract' / 'smart_paste'
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=screenshot_dir / f'wod-template-archive-mobile-{theme}.png')


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('theme', THEMES)
def test_wod_planner_bulk_delete_action_requires_confirmation(page: Page, live_server, e2e_owner_credentials, theme):
    _login(page, live_server.url, e2e_owner_credentials)
    page.set_viewport_size(VIEWPORTS['mobile'])
    _set_theme(page, theme)
    page.goto(f'{live_server.url}/operacao/wod/planner/')
    button = page.get_by_role('button', name='Remover todos os WODs')
    expect(button).to_be_visible()
    expect(page.locator('#planner-clear-week-dialog')).to_have_count(1)

    page.keyboard.press('d')
    dialog = page.locator('#planner-clear-week-dialog[open]')
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text('todas as aulas')
    expect(dialog).to_contain_text('Não é possível desfazer')

    page.get_by_role('button', name='Cancelar').click()
    expect(page.locator('#planner-clear-week-dialog[open]')).to_have_count(0)
    button.click()
    expect(page.locator('#planner-clear-week-dialog[open]')).to_be_visible()
    assert _horizontal_overflow(page) <= 1


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('width', (320, 375, 430))
@pytest.mark.parametrize('theme', THEMES)
def test_wod_mobile_width_contract(browser: Browser, live_server, e2e_owner_credentials, width, theme):
    """Use a touch viewport to catch controls clipped on compact phones."""
    actor = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    WorkoutTemplate.objects.create(name=f'Template mobile {width} {theme}', created_by=actor, is_active=True)
    context = browser.new_context(
        viewport={'width': width, 'height': 740},
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
    )
    page = context.new_page()
    try:
        _login(page, live_server.url, e2e_owner_credentials)
        _set_theme(page, theme)
        for path, selector in (
            ('paste/', '.smart-paste-form'),
            ('planner/', '.wod-planner-shell'),
            ('aprovacoes/', '.coach-wod-editor-shell'),
            ('templates/', '.coach-wod-editor-shell'),
        ):
            page.goto(f'{live_server.url}/operacao/wod/{path}')
            expect(page.locator(selector).first).to_be_visible()
            assert _horizontal_overflow(page) <= 1, f'{path}: overflow em {width}px no tema {theme}'

        page.locator('[data-wod-archive-all-open]').click()
        dialog = page.locator('[data-wod-archive-all-dialog]')
        expect(dialog).to_be_visible()
        bounds = dialog.bounding_box()
        assert bounds['x'] >= -1 and bounds['x'] + bounds['width'] <= width + 1, bounds
        assert _horizontal_overflow(page) <= 1
        confirm_input = dialog.locator('[data-wod-archive-confirm-input]')
        if theme == 'dark':
            placeholder_color = confirm_input.evaluate('''el => {
                const canvas = document.createElement('canvas');
                canvas.width = canvas.height = 1;
                const context = canvas.getContext('2d');
                context.fillStyle = getComputedStyle(el, '::placeholder').color;
                context.fillRect(0, 0, 1, 1);
                return Array.from(context.getImageData(0, 0, 1, 1).data).slice(0, 3);
            }''')
            assert min(placeholder_color) >= 140, placeholder_color
        confirm_input.fill('ARQUIVAR')
        expect(dialog.locator('[data-wod-archive-submit]')).to_be_enabled()
        if (width, theme) in ((320, 'dark'), (430, 'light')):
            screenshot_dir = Path('tmp') / 'visual_contract' / 'smart_paste'
            screenshot_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=screenshot_dir / f'wod-template-archive-touch-{width}-{theme}.png')
    finally:
        context.close()


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("viewport_name,viewport", VIEWPORTS.items())
@pytest.mark.parametrize("theme", THEMES)
def test_smart_paste_visual_baseline_contract(
    browser: Browser,
    live_server,
    e2e_owner_credentials,
    viewport_name: str,
    viewport: dict[str, int],
    theme: str,
):
    """
    Contrato visual amplo: sem overflow horizontal em Colar e em Conferir com
    uma dúvida aberta, editor dentro da tela e contraste legível nos dois temas.
    """
    context = browser.new_context(viewport=viewport)
    page = context.new_page()
    try:
        _login(page, live_server.url, e2e_owner_credentials)
        _set_theme(page, theme)
        page.goto(f"{live_server.url}/operacao/wod/paste/")
        page.wait_for_load_state("networkidle")
        assert _horizontal_overflow(page) <= 1, "overflow horizontal na tela vazia do Smart Paste"

        source_text = "Segunda:\nAquecimento\n3 rounds\n10 agachamento zottman\n8 push up\n5 pull up\n"
        page.locator("textarea[name=source_text]").fill(source_text)
        page.locator('select[name="workout_program"]').select_option(label='CrossFit')
        # Alterar o escopo do rascunho não pode descartar texto ainda local.
        assert page.locator("textarea[name=source_text]").input_value() == source_text
        page.locator("form.smart-paste-form button[type=submit]").click()

        doubt = page.locator('#duvida-1')
        expect(doubt).to_contain_text('10 agachamento zottman')
        assert _horizontal_overflow(page) <= 1, "overflow horizontal apos organizar o texto"
        doubt.get_by_role('button', name='Escolher exercício').click()
        editor = page.locator('.wod-line-editor')
        expect(editor.get_by_label('Exercício')).to_be_focused()
        bounds = editor.bounding_box()
        assert bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= viewport['width'] + 1, bounds
        assert _horizontal_overflow(page) <= 1, "overflow horizontal com o editor aberto"

        # Texto pequeno da tela: 4,5:1 contra o fundo sólido do próprio cartão.
        ratios = page.evaluate("""() => {
            const paint = value => {
                const canvas = document.createElement('canvas'); canvas.width = canvas.height = 1;
                const ctx = canvas.getContext('2d'); ctx.fillStyle = value; ctx.fillRect(0, 0, 1, 1);
                return Array.from(ctx.getImageData(0, 0, 1, 1).data).slice(0, 3);
            };
            const light = rgb => rgb.map(v => v / 255).map(v => v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4)
                .reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
            const ratio = (el, box) => {
                const a = light(paint(getComputedStyle(el).color)), b = light(paint(getComputedStyle(box).backgroundColor));
                return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
            };
            const day = document.querySelector('.wod-day'), doubt = document.querySelector('.wod-line--doubt');
            const bar = document.querySelector('.wod-week__bar'), primary = bar.querySelector('.button');
            return {
                doubt: ratio(doubt.querySelector('strong'), doubt), line: ratio(day.querySelector('.wod-line__open'), day),
                classes: ratio(day.querySelector('.wod-day__classes'), day), foot: ratio(bar.querySelector('p'), bar),
                note: ratio(day.querySelector('.wod-day__note'), day), primary: ratio(primary, primary),
            };
        }""")
        assert all(value >= 4.5 for value in ratios.values()), (theme, ratios)

        screenshot_dir = Path("tmp") / "visual_contract" / "smart_paste"
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=screenshot_dir / f"smart-paste-{viewport_name}-{theme}.png")
    finally:
        context.close()


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_weekly_draft_survives_initial_program_selection_and_reload(page: Page, live_server, e2e_owner_credentials):
    """Texto digitado antes da modalidade é salvo no escopo escolhido e volta após reload."""
    _login(page, live_server.url, e2e_owner_credentials)
    page.goto(f'{live_server.url}/operacao/wod/paste/')

    source = 'Segunda\nForça\n5x5 front squat 75%'
    page.locator('textarea[name="source_text"]').fill(source)
    page.locator('select[name="workout_program"]').select_option(label='CrossFit')
    expect(page.locator('[data-wod-draft-status]')).to_contain_text('Rascunho salvo no servidor', timeout=10_000)

    page.reload()
    page.locator('select[name="workout_program"]').select_option(label='CrossFit')
    expect(page.locator('textarea[name="source_text"]')).to_have_value(source)
    expect(page.locator('[data-wod-draft-status]')).to_contain_text('Rascunho recuperado do servidor', timeout=10_000)


def _hold_weekly_draft(page, live_server, e2e_owner_credentials):
    """Segura a resposta inicial de um rascunho real até o ponto de interação do teste."""
    _login(page, live_server.url, e2e_owner_credentials)
    page.goto(f'{live_server.url}/operacao/wod/paste/?novo=1')
    field = page.locator('[name=source_text]')
    program = page.locator('[name=workout_program]')
    saved = 'Terça\nWOD\n10 burpees'
    program.select_option(label='CrossFit')
    field.fill(saved)
    expect(page.locator('[data-wod-draft-status]')).to_contain_text('Rascunho salvo no servidor')

    page.reload()
    pending = []

    def hold_draft(route):
        if route.request.method == 'GET':
            pending.append(route)
        else:
            route.continue_()

    page.route('**/operacao/wod/rascunho/**', hold_draft)
    with page.expect_request(lambda req: '/operacao/wod/rascunho/' in req.url and req.method == 'GET'):
        program.select_option(label='CrossFit')

    def release_draft():
        # O evento de request pode ser observado antes do callback de rota.
        assert len(pending) == 1
        pending[0].continue_()

    return field, saved, release_draft


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('target', ['field', 'clipboard'])
def test_late_weekly_draft_waits_for_explicit_recovery(page: Page, live_server, e2e_owner_credentials, target):
    page.set_viewport_size({'width': 390, 'height': 844})
    field, saved, release_draft = _hold_weekly_draft(page, live_server, e2e_owner_credentials)
    control = field if target == 'field' else page.locator('[data-smart-paste-clipboard]')
    control.focus()
    release_draft()
    recover = page.locator('[data-wod-draft-recover]')
    expect(recover).to_be_visible()
    expect(field).to_have_value('')
    expect(control).to_be_focused()

    if target == 'clipboard':
        recover.click()
        expect(field).to_have_value(saved)
        return

    new_text = "AMRAP 12'\n10 burpees\n15 wall balls"
    page.keyboard.insert_text(new_text)
    expect(field).to_have_value(new_text)
    page.get_by_role('button', name='Organizar a semana').click()
    expect(page.get_by_role('group', name='De qual dia é este treino?')).to_be_visible()


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_late_weekly_save_does_not_move_organize_button_during_click(page: Page, live_server, e2e_owner_credentials):
    page.set_viewport_size({'width': 1366, 'height': 768})
    field, _, release_draft = _hold_weekly_draft(page, live_server, e2e_owner_credentials)
    field.fill("AMRAP 12'\n10 burpees\n15 wall balls")
    organize = page.get_by_role('button', name='Organizar a semana')
    organize.scroll_into_view_if_needed()
    box = organize.bounding_box()
    # O salvamento termina entre pressionar e soltar na parte superior do botão.
    page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 4)
    page.mouse.down()
    try:
        release_draft()
        expect(page.locator('[data-wod-draft-status]')).to_contain_text('Rascunho salvo no servidor')
    finally:
        page.mouse.up()
    expect(page.get_by_role('group', name='De qual dia é este treino?')).to_be_visible()


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_calendar_change_keeps_separate_weekly_drafts(page: Page, live_server, e2e_owner_credentials):
    _login(page, live_server.url, e2e_owner_credentials)
    page.goto(f'{live_server.url}/operacao/wod/paste/?novo=1')
    page.locator('[name=workout_program]').select_option(label='CrossFit')
    source = page.locator('[name=source_text]')
    status = page.locator('[data-wod-draft-status]')
    source.fill('Segunda\n10 burpees')
    expect(status).to_contain_text('Rascunho salvo no servidor', timeout=10_000)
    first_monday = WodInputDraft.objects.get().week_start
    next_monday = first_monday + timedelta(days=7)
    page.locator('#smart-paste-week-start-picker').fill((next_monday + timedelta(days=2)).isoformat())
    expect(page.locator('[name=week_start]')).to_have_value(next_monday.strftime('%d/%m/%Y'))
    source.fill('Segunda\n20 burpees')
    expect(status).to_contain_text('Rascunho salvo no servidor', timeout=10_000)
    assert dict(WodInputDraft.objects.values_list('week_start', 'source_text')) == {
        first_monday: 'Segunda\n10 burpees', next_monday: 'Segunda\n20 burpees',
    }
    page.reload()
    page.locator('[name=workout_program]').select_option(label='CrossFit')
    expect(source).to_have_value('Segunda\n10 burpees')


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_weekly_draft_retries_after_committed_save_response_is_lost(page: Page, live_server, e2e_owner_credentials):
    """Retry reutiliza request_id depois de commit com resposta perdida e sobrevive ao reload."""
    _login(page, live_server.url, e2e_owner_credentials)
    page.goto(f'{live_server.url}/operacao/wod/paste/')

    source = 'Segunda\nForça\n5x5 front squat 75% — retry de rede'
    field = page.locator('textarea[name="source_text"]')
    field.fill(source)
    response = {}

    def commit_then_drop_save(route):
        if route.request.method != 'POST' or route.request.post_data_json.get('action') != 'save':
            route.continue_()
            return
        upstream = route.fetch()
        response['status'] = upstream.status
        response['request_id'] = route.request.post_data_json['request_id']
        route.abort(error_code='failed')

    page.route('**/operacao/wod/rascunho/', commit_then_drop_save)
    page.locator('select[name="workout_program"]').select_option(label='CrossFit')
    expect(page.locator('[data-wod-draft-status]')).to_contain_text('O texto permanece neste campo', timeout=10_000)
    assert response.get('status') == 200, 'o servidor deve ter commitado o rascunho antes da resposta ser descartada'
    assert WodInputDraft.objects.filter(create_request_id=response['request_id']).count() == 1

    page.unroute('**/operacao/wod/rascunho/', commit_then_drop_save)
    field.blur()  # dispara retry com o mesmo request_id após a incerteza de rede
    expect(page.locator('[data-wod-draft-status]')).to_contain_text('Rascunho salvo no servidor', timeout=10_000)
    assert WodInputDraft.objects.filter(create_request_id=response['request_id']).count() == 1
    assert WodInputDraft.objects.filter(source_text=source).count() == 1

    page.reload()
    page.locator('select[name="workout_program"]').select_option(label='CrossFit')
    expect(field).to_have_value(source, timeout=10_000)
    expect(page.locator('[data-wod-draft-status]')).to_contain_text('Rascunho recuperado do servidor', timeout=10_000)


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_iphone_doubt_is_resolved_by_touch(browser: Browser, live_server, e2e_owner_credentials):
    """No iPhone a dúvida se resolve na própria linha e a tela trocada continua utilizável."""
    context = browser.new_context(
        viewport=VIEWPORTS['iphone15'],
        device_scale_factor=3,
        is_mobile=True,
        has_touch=True,
    )
    page = context.new_page()
    try:
        _login(page, live_server.url, e2e_owner_credentials)
        page.goto(f'{live_server.url}/operacao/wod/paste/')
        page.locator('textarea[name="source_text"]').fill(
            'Segunda:\nAquecimento\n3 rounds\n10 movimento inventado xyz\n8 push up\n'
        )
        page.locator('select[name="workout_program"]').select_option(label='CrossFit')
        page.locator('form.smart-paste-form button[type="submit"]').tap()
        page.get_by_role('button', name='Deixar como escrevi').tap()
        expect(page.locator('.wod-line--doubt')).to_have_count(0)
        line = page.get_by_role('button', name='10 movimento inventado xyz')
        expect(line).to_be_focused()
        line.tap()
        expect(page.locator('.wod-line-editor').get_by_label('O aluno vai ler')).to_have_value('10 movimento inventado xyz')
    finally:
        context.close()


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ('program_slug', 'program_label', 'class_type'),
    (('crossfit', 'CrossFit', ClassType.CROSS), ('hyrox', 'HYROX', ClassType.HYROX)),
)
def test_smart_paste_golden_path_end_to_end(
    page: Page, browser_name: str, live_server, e2e_owner_credentials, program_slug, program_label, class_type,
):
    """
    Fluxo principal ponta a ponta: colar um treino limpo (sem pendência de
    revisão) -> organizar -> conferir cobertura real sem gravar WODs. Usa CLEAN_SAMPLE_WOD (mesmo texto de
    tests/test_workout_smart_paste.py) para não depender de chave de API
    real em CI — todo movimento resolve pelo dicionário estático.
    """
    _login(page, live_server.url, e2e_owner_credentials)

    page.goto(f"{live_server.url}/operacao/wod/paste/")
    page.wait_for_load_state("networkidle")

    # Uma aula duas semanas à frente libera a semana seguinte no calendário.
    selected_week_start = datetime.strptime(
        page.locator('input[name="week_start"]').input_value(),
        '%d/%m/%Y',
    ).date()
    actor = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    ClassSession.objects.create(
        title=f'Smart Paste Golden Path {program_label}',
        class_type=class_type,
        coach=actor,
        scheduled_at=timezone.make_aware(
            datetime.combine(selected_week_start, datetime.min.time()).replace(hour=12)
        ),
        duration_minutes=60,
        capacity=16,
    )
    ClassSession.objects.create(
        title='Limite futuro do calendário', class_type=ClassType.OPEN_GYM, coach=actor,
        scheduled_at=timezone.make_aware(
            datetime.combine(selected_week_start + timedelta(days=14), datetime.min.time()).replace(hour=12)
        ),
        duration_minutes=60, capacity=16,
    )
    page.reload()

    page.locator("textarea[name=source_text]").fill(CLEAN_SAMPLE_WOD)
    page.locator('select[name="workout_program"]').select_option(label=program_label)
    page.locator("form.smart-paste-form button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    expect(page.locator('#wod-week-title')).to_have_text('Confira a semana')
    plan = WeeklyWodPlan.objects.get(created_by=actor)
    assert plan.workout_program.is_active
    assert plan.workout_program.slug == program_slug
    send = page.get_by_role('button', name='Enviar para 1 aula')
    expect(send).to_be_enabled()
    assert not SessionWorkout.objects.exists(), 'conferir a semana nao deve gravar WODs'
    assert _horizontal_overflow(page) <= 1, "overflow horizontal na conferência"
    send.click()
    expect(page.locator('#wod-week-title')).to_have_text('Treino enviado para 1 aula')

    # Repetir o mesmo texto em outra semana cria outro plano: o que já está
    # nas aulas não muda. O calendário nativo precisa funcionar sem showPicker().
    page.evaluate('HTMLInputElement.prototype.showPicker = undefined')
    page.get_by_role('link', name='Editar o texto').click()
    expected_date = selected_week_start + timedelta(days=7)
    if browser_name == 'webkit':
        page.locator('#smart-paste-week-start-picker').evaluate(
            "(el, value) => { el.value = value; el.dispatchEvent(new Event('change', { bubbles: true })); }",
            expected_date.isoformat(),
        )
    else:
        bounds = page.locator('.smart-paste-date-trigger').bounding_box()
        page.mouse.click(bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2)
        page.keyboard.press('ArrowDown')
        page.keyboard.press('Enter')
    expect(page.locator('input[name="week_start"]')).to_have_value(f'{expected_date:%d/%m/%Y}')
    if not page.locator('textarea[name=source_text]').input_value():
        page.locator('textarea[name=source_text]').fill(CLEAN_SAMPLE_WOD)
    page.locator("form.smart-paste-form button[type=submit]").click()
    expect(page.locator('.wod-review__head')).to_contain_text(f'{expected_date:%d/%m} a ')
    assert WeeklyWodPlan.objects.filter(created_by=actor).count() == 2
    plan.refresh_from_db()
    assert plan.week_start == selected_week_start
    assert SessionWorkout.objects.count() == 1


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_smart_paste_requires_explicit_modality_in_browser(page: Page, live_server, e2e_owner_credentials):
    """A tela nova não pode manter um CrossFit oculto como destino padrão."""
    _login(page, live_server.url, e2e_owner_credentials)
    page.goto(f'{live_server.url}/operacao/wod/paste/')
    selector = page.locator('select[name="workout_program"]')
    expect(selector).to_be_visible()
    expect(selector).to_have_value('')
    expect(selector).to_have_attribute('required', 'required')

    page.locator('textarea[name="source_text"]').fill(CLEAN_SAMPLE_WOD)
    page.locator('form.smart-paste-form button[type="submit"]').click()

    actor = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    assert not WeeklyWodPlan.objects.filter(created_by=actor).exists()
    expect(selector).to_be_focused()


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ('program_label', 'class_type', 'peer_type'),
    (('CrossFit', ClassType.CROSS, ClassType.HYROX), ('HYROX', ClassType.HYROX, ClassType.CROSS)),
)
def test_smart_paste_previews_distribution_before_planner_and_keeps_approval_gate(
    page: Page,
    live_server,
    e2e_owner_credentials,
    program_label,
    class_type,
    peer_type,
):
    """A semana mostra os destinos antes de escrever os WODs e conserva a aprovação."""
    actor = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    today = timezone.localdate()
    # Diferencia a semana escolhida da sugestão padrão para detectar fallback silencioso.
    target_monday = today + timedelta(days=(7 - today.weekday()) % 7) + timedelta(days=7)
    session = ClassSession.objects.create(
        title=f'Smart Paste E2E {program_label}',
        class_type=class_type,
        coach=actor,
        scheduled_at=timezone.make_aware(datetime.combine(target_monday, datetime.min.time()).replace(hour=12)),
        duration_minutes=60,
        capacity=16,
    )
    peer_session = ClassSession.objects.create(
        title='Trilha vizinha preservada', class_type=peer_type, coach=actor,
        scheduled_at=session.scheduled_at, duration_minutes=60, capacity=16,
    )
    # Estende o limite do picker até a semana seguinte, permitindo escolher
    # uma quarta-feira na semana-alvo e verificar o snap no fluxo completo.
    ClassSession.objects.create(
        title='Limite futuro do calendário WOD',
        class_type=ClassType.CROSS,
        coach=actor,
        scheduled_at=timezone.make_aware(
            datetime.combine(target_monday + timedelta(days=7), datetime.min.time()).replace(hour=12)
        ),
        duration_minutes=60,
        capacity=16,
    )

    _login(page, live_server.url, e2e_owner_credentials)
    page.goto(f"{live_server.url}/operacao/wod/paste/")
    page.wait_for_load_state("networkidle")
    target_wednesday = target_monday + timedelta(days=2)
    page.locator('#smart-paste-week-start-picker').evaluate(
        """(picker, value) => {
            picker.value = value;
            picker.dispatchEvent(new Event('change', { bubbles: true }));
        }""",
        target_wednesday.isoformat(),
    )
    expect(page.locator('input[name="week_start"]')).to_have_value(target_monday.strftime('%d/%m/%Y'))
    expect(page.locator('#smart-paste-week-start-picker')).to_have_value(target_monday.isoformat())
    expect(page.locator('[data-smart-date-monday-hint]')).to_contain_text('Ajustado para segunda')
    page.locator('textarea[name="source_text"]').fill(CLEAN_SAMPLE_WOD)
    page.locator('select[name="workout_program"]').select_option(label=program_label)
    page.locator('form.smart-paste-form button[type="submit"]').click()
    page.wait_for_load_state("networkidle")

    monday_column = page.locator('.wod-day').first
    expect(monday_column).to_contain_text('Aula 12h')
    for prescription in ('10 lunges', '8 front squat', '20 sit up'):
        expect(monday_column).to_contain_text(prescription)
    assert not SessionWorkout.objects.filter(session=session).exists(), 'conferir nao deve gravar o WOD'
    page.get_by_role('button', name='Enviar para 1 aula').click()
    expect(page.locator('#wod-week-title')).to_have_text('Treino enviado para 1 aula')

    workout = SessionWorkout.objects.get(session=session)
    assert workout.status == SessionWorkoutStatus.PENDING_APPROVAL
    plan = WeeklyWodPlan.objects.get(created_by=actor)
    assert plan.week_start == target_monday
    batch = ReplicationBatch.objects.get(weekly_plan=plan)
    assert batch.target_week_start == target_monday
    assert SessionWorkout.objects.filter(session=session).count() == 1
    assert not SessionWorkout.objects.filter(session=peer_session).exists(), 'a modalidade vizinha deve permanecer intacta'
    page.goto(f'{live_server.url}/operacao/wod/planner/?week={target_monday.isoformat()}')
    page.wait_for_load_state('networkidle')

    projected_cell = page.locator(
        '[data-wod-planner-cell][data-wod-state="pending"]'
    ).filter(has_text=workout.title)
    expect(projected_cell).to_be_visible()
    expect(projected_cell).to_have_attribute('data-planner-status-label', 'Aguardando aprovação')
    week_heading = page.locator('.wod-planner__toolbar h2')
    target_week_label = f'{target_monday:%d/%m} - {target_monday + timedelta(days=6):%d/%m}'
    previous_week = target_monday - timedelta(days=7)
    previous_week_label = f'{previous_week:%d/%m} - {previous_week + timedelta(days=6):%d/%m}'
    next_link = page.get_by_role('link', name='Próxima →')
    assert next_link.get_attribute('href').endswith(
        f'?week={(target_monday + timedelta(days=7)).isoformat()}'
    )
    next_link.click()
    expect(week_heading).to_have_text(
        f'{target_monday + timedelta(days=7):%d/%m} - {target_monday + timedelta(days=13):%d/%m}'
    )
    page.get_by_role('link', name='← Anterior').click()
    expect(week_heading).to_have_text(target_week_label)
    page.get_by_role('link', name='← Anterior').click()
    expect(week_heading).to_have_text(previous_week_label)
    page.get_by_role('link', name='Próxima →').click()
    expect(week_heading).to_have_text(target_week_label)
    expect(projected_cell).to_be_visible()
    screenshot_dir = Path('tmp') / 'visual_contract' / 'smart_paste'
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=screenshot_dir / 'planner-pending-desktop.png', full_page=True)
    page.set_viewport_size(VIEWPORTS['mobile'])
    _set_theme(page, 'dark')
    assert _horizontal_overflow(page) <= 1
    assert page.locator('.wod-planner__grid').evaluate(
        'el => getComputedStyle(el).gridTemplateColumns.split(" ").length'
    ) == 1
    expect(projected_cell.locator('.wod-planner__cell-state')).to_be_visible()
    page.screenshot(path=screenshot_dir / 'planner-pending-mobile-dark.png', full_page=True)

    page.set_viewport_size(VIEWPORTS['desktop'])
    _set_theme(page, 'light')
    page.goto(f'{live_server.url}/operacao/wod/aprovacoes/')
    page.wait_for_load_state('networkidle')
    approve_form = page.locator(f'form.coach-wod-approve-form[action*="/{workout.id}/approve/"]')
    expect(approve_form).to_be_visible()
    body_font = page.locator('body').evaluate('el => getComputedStyle(el).fontFamily')
    assert page.locator('.wod-inbox__item').first.evaluate('el => getComputedStyle(el).fontFamily') == body_font
    assert approve_form.get_by_role('button', name='Aprovar e publicar').evaluate(
        'el => getComputedStyle(el).fontFamily'
    ) == body_font
    page.screenshot(path=screenshot_dir / 'approval-desktop.png', full_page=True)
    page.set_viewport_size(VIEWPORTS['mobile'])
    _set_theme(page, 'dark')
    assert _horizontal_overflow(page) <= 1
    for selector in (
        '.wod-inbox__preview-card .coach-wod-editor-head h2',
        '.wod-inbox__preview-card .coach-wod-review-digest > p:not(.eyebrow)',
        '.wod-inbox__preview-card .coach-wod-timeline-body p',
    ):
        minimum_channel = page.locator(selector).first.evaluate(
            r'el => Math.min(...getComputedStyle(el).color.match(/\d+/g).slice(0, 3).map(Number))'
        )
        assert minimum_channel >= 140, f'texto ilegível no preview escuro: {selector}'
    form_field_background = approve_form.locator('input[name="approval_reason_note"]').evaluate(
        'el => getComputedStyle(el).backgroundColor'
    )
    assert page.locator('.wod-inbox__preview-card select[name="rejection_category"]').bounding_box()['height'] <= 64
    assert page.locator('.wod-inbox__preview-card input[name="rejection_reason"]').bounding_box()['height'] <= 64
    page.screenshot(path=screenshot_dir / 'approval-mobile-dark.png', full_page=True)


    assert not form_field_background.startswith('rgb(255'), (
        f'campo de aprovação branco no tema escuro: {form_field_background}'
    )
    confirmation = approve_form.locator('input[name="confirm_sensitive_changes"]')
    if confirmation.count():
        confirmation.check()
    with page.expect_navigation(wait_until='networkidle', timeout=15_000):
        with page.expect_response(
            lambda response: '/approve/' in response.url and response.request.method == 'POST',
            timeout=15_000,
        ) as approval_response:
            approve_form.get_by_role('button', name='Aprovar e publicar').click()
    assert approval_response.value.status in (200, 302), (
        f'aprovação retornou HTTP {approval_response.value.status}'
    )
    workout.refresh_from_db()
    assert workout.status == SessionWorkoutStatus.PUBLISHED

    student_token = uuid4().hex[:10]
    student = Student.objects.create(full_name='Aluno E2E WOD', phone=f'55119{int(student_token, 16) % 100000000:08d}', email=f'aluno-e2e-{student_token}@example.test')
    box_slug = get_box_runtime_slug()
    identity = StudentIdentity.objects.create(
        student_id=student.id,
        student_name=student.full_name,
        box_root_slug=box_slug,
        primary_box_root_slug=box_slug,
        provider=StudentIdentityProvider.GOOGLE,
        provider_subject=f'e2e-wod-published-{student_token}',
        email=student.email,
        status=StudentIdentityStatus.ACTIVE,
    )
    StudentBoxMembership.objects.create(
        identity=identity,
        student_id=student.id,
        box_root_slug=box_slug,
        status=StudentBoxMembershipStatus.ACTIVE,
    )
    page.context.add_cookies([{
        'name': 'octobox_student_session',
        'value': build_student_session_value(identity_id=identity.id, box_root_slug=box_slug),
        'url': live_server.url,
    }])
    page.goto(f'{live_server.url}/aluno/wod/?session_id={session.id}')
    for original_movement in ('10 lunges', '8 front squat', '20 sit up'):
        expect(page.locator('#student-wod-day')).to_contain_text(original_movement)
    assert _horizontal_overflow(page) <= 1
    page.screenshot(path=screenshot_dir / f'student-wod-{class_type}-mobile-dark.png', full_page=True)

    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    next_month_session = ClassSession.objects.create(
        title='Cross próximo mês E2E',
        class_type=ClassType.CROSS,
        scheduled_at=timezone.make_aware(datetime.combine(next_month + timedelta(days=7), datetime.min.time()).replace(hour=10)),
        duration_minutes=60,
        capacity=16,
    )
    SessionWorkout.objects.create(
        session=next_month_session,
        title='WOD próximo mês E2E',
        status=SessionWorkoutStatus.PUBLISHED,
    )
    page.goto(f'{live_server.url}/aluno/grade/')
    page.set_viewport_size(VIEWPORTS['mobile'])
    page.locator('[data-month-toggle]').click()
    expect(page.locator('[data-month-toggle]')).to_have_attribute('aria-expanded', 'true')
    page.get_by_role('link', name='Próximo mês').click()
    page.wait_for_url(f'**/aluno/grade/?month={next_month:%Y-%m}', timeout=15_000)
    assert _horizontal_overflow(page) <= 1
    future_wod_day = page.locator('.student-month-day.has-wod[data-wod-href*="session_id=%s"]' % next_month_session.id)
    expect(future_wod_day).to_be_visible()
    page.screenshot(path=screenshot_dir / 'student-next-month-mobile.png')
    future_wod_day.click()
    expect(page.get_by_text('WOD próximo mês E2E', exact=False).first).to_be_visible()

    second_session = ClassSession.objects.create(
        title='Cross extra próximo mês E2E',
        class_type=ClassType.CROSS,
        scheduled_at=timezone.make_aware(datetime.combine(next_month + timedelta(days=7), datetime.min.time()).replace(hour=18)),
        duration_minutes=60,
        capacity=16,
    )
    SessionWorkout.objects.create(
        session=second_session,
        title='WOD extra próximo mês E2E',
        status=SessionWorkoutStatus.PUBLISHED,
    )
    page.goto(f'{live_server.url}/aluno/grade/?month={next_month:%Y-%m}')
    multi_day = page.locator(f'.student-month-day[data-day-picker="{next_month + timedelta(days=7):%Y-%m-%d}"]')
    expect(multi_day).to_be_visible()
    multi_day.click()
    picker = page.locator('#studentMonthPicker')
    expect(picker).to_be_visible()
    expect(picker.locator('a.student-month-picker__item')).to_have_count(2)
    assert picker.locator('a.student-month-picker__item').first.get_attribute('href').startswith('/aluno/wod/?session_id=')
    assert _horizontal_overflow(page) <= 1
    page.keyboard.press('Escape')
    expect(picker).to_be_hidden()
    expect(multi_day).to_be_focused()


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_custom_movement_without_video_is_announced_before_sending(
    page: Page,
    live_server,
    e2e_owner_credentials,
):
    actor = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    _login(page, live_server.url, e2e_owner_credentials)
    today = timezone.localdate()
    target_monday = today + timedelta(days=(7 - today.weekday()) % 7)
    session = ClassSession.objects.create(
        title='Smart Paste Custom E2E',
        class_type=ClassType.CROSS,
        coach=actor,
        status=SessionStatus.SCHEDULED,
        scheduled_at=timezone.make_aware(datetime.combine(target_monday, datetime.min.time()).replace(hour=11)),
        duration_minutes=60,
        capacity=16,
    )
    assert session.status == SessionStatus.SCHEDULED
    session.refresh_from_db()
    assert session.status == SessionStatus.SCHEDULED
    plan = WeeklyWodPlan.objects.create(
        week_start=target_monday,
        label='Semana com movimento personalizado',
        source_text='Segunda\nWOD\n10 ski erg lateral',
        parsed_payload={
            'days': [{
                'weekday': 0,
                'weekday_label': 'Segunda',
                'blocks': [{
                    'kind': 'metcon',
                    'title': 'WOD',
                    'movements': [{
                        'movement_slug': 'custom',
                        'movement_label_raw': '10 ski erg lateral',
                        'reps_spec': '10',
                        'load_spec': '',
                        'notes': '',
                    }],
                }],
            }],
        },
        created_by=actor,
        status=WeeklyWodPlanStatus.CONFIRMED,
    )

    page.set_viewport_size({'width': 375, 'height': 667})
    page.goto(f'{live_server.url}/operacao/wod/paste/')
    page.wait_for_load_state('networkidle')
    session.refresh_from_db()
    assert session.status == SessionStatus.SCHEDULED
    notes = page.locator('.wod-review__notes')
    expect(notes).to_contain_text('Sem vídeo de demonstração:')
    expect(notes).to_contain_text('10 ski erg lateral')
    expect(notes).to_contain_text('O aluno vê só o nome.')
    assert not SessionWorkout.objects.filter(session=session).exists()
    page.get_by_role('button', name='Enviar para 1 aula').click()
    expect(page.locator('#wod-week-title')).to_have_text('Treino enviado para 1 aula')
    projected = SessionWorkout.objects.get(session=session)
    assert projected.blocks.first().movements.first().movement_slug == 'custom'
    assert plan.replication_batches.filter(sessions_created=1).exists()


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_unresolved_movement_has_visible_mobile_review_form(page: Page, live_server, e2e_owner_credentials, monkeypatch):
    """A pendencia permanece corrigivel no mobile sem depender do dialog oculto."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    _login(page, live_server.url, e2e_owner_credentials)
    page.set_viewport_size(VIEWPORTS["mobile"])
    page.goto(f"{live_server.url}/operacao/wod/paste/")
    page.wait_for_load_state("networkidle")

    page.locator("textarea[name=source_text]").fill("Segunda\nWOD\n10 movimento inventado xyz")
    page.locator('select[name="workout_program"]').select_option(label='CrossFit')
    page.locator("form.smart-paste-form button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    expect(page.locator('#duvida-1')).to_contain_text('10 movimento inventado xyz')
    # A busca automática sem resposta não pode parecer um botão quebrado.
    page.get_by_role('button', name='Procurar de novo sozinho').click()
    expect(page.locator('.wod-week__alert')).to_contain_text('Procurei de novo e não encontrei')
    assert page.locator(".topbar").evaluate("el => getComputedStyle(el).position") == "static"

    page.get_by_role('button', name='Deixar como escrevi').click()
    expect(page.locator('.wod-line--doubt')).to_have_count(0)
    expect(page.get_by_role('button', name='Procurar de novo sozinho')).to_have_count(0)
    plan = WeeklyWodPlan.objects.get()
    assert plan.parsed_payload['days'][0]['blocks'][0]['movements'][0]['movement_slug'] == 'custom'


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('theme', THEMES)
def test_weekly_normalization_review_is_explicit_and_mobile_safe(
    page: Page, live_server, e2e_owner_credentials, monkeypatch, theme: str,
):
    """Haiku's structural proposal is inspectable and coach-accepted before confirmation."""
    actor = get_user_model().objects.get(username=e2e_owner_credentials['username'])
    candidate = {
        'week_label': None,
        'parse_warnings': [],
        'days': [{
            'weekday': 0,
            'weekday_label': 'Segunda',
            'blocks': [{
                'kind': 'custom', 'title': 'Treino', 'notes': 'Movimento perdido',
                'timecap_min': None, 'rounds': None, 'interval_seconds': None,
                'score_type': None, 'format_spec': None, 'movements': [], 'sort_order': 0,
            }],
        }],
    }
    monkeypatch.setattr('operations.workout_board_views.detect_and_convert_smartplan_weekly', lambda _text: None)
    monkeypatch.setattr('operations.workout_board_views.parse_weekly_wod_text', lambda _text: {
        'week_label': None,
        'parse_warnings': [{'line_number': 2, 'line_text': 'Movimento perdido', 'message': 'linha solta'}],
        'days': [],
    })
    monkeypatch.setattr('operations.workout_board_views.normalize_weekly_wod', lambda **_kwargs: {
        'status': 'normalized',
        'candidate': candidate,
        'changes': [{
            'line_number': 2,
            'source_text': 'Movimento perdido',
            'normalized_text': 'Anotação preservada no bloco de segunda-feira',
            'reason': 'O trecho não identificava um movimento estruturado.',
        }],
    })

    today = timezone.localdate()
    # Sempre a próxima segunda: numa segunda-feira a tela sugere o próprio dia,
    # e a aula de hoje já pode ter passado quando o teste roda.
    next_monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    ClassSession.objects.create(
        title='Aula da semana normalizada', class_type=ClassType.CROSS, coach=actor,
        scheduled_at=timezone.make_aware(datetime.combine(next_monday, datetime.min.time()).replace(hour=12)),
        duration_minutes=60, capacity=16,
    )
    _login(page, live_server.url, e2e_owner_credentials)
    page.set_viewport_size(VIEWPORTS['mobile'])
    _set_theme(page, theme)
    page.goto(f'{live_server.url}/operacao/wod/paste/')
    page.locator('input[name="week_start"]').fill(next_monday.strftime('%d/%m/%Y'))
    page.locator('textarea[name="source_text"]').fill('Segunda\nMovimento perdido')
    page.locator('select[name="workout_program"]').select_option(label='CrossFit')
    page.locator('form.smart-paste-form button[type="submit"]').click()

    changes = page.locator('.wod-review__changes')
    expect(changes).to_contain_text('O texto foi reorganizado. Confira o que mudou:')
    expect(changes).to_contain_text('Você escreveu: Movimento perdido')
    expect(changes).to_contain_text('Anotação preservada no bloco de segunda-feira')
    assert _horizontal_overflow(page) <= 1

    # Sem marcar a conferência, o envio não sai do navegador.
    send = page.get_by_role('button', name='Enviar para 1 aula')
    send.click()
    expect(changes.locator('input[type="checkbox"]')).to_be_focused()
    assert not SessionWorkout.objects.exists()
    changes.locator('input[type="checkbox"]').check()
    send.click()
    expect(page.locator('#wod-week-title')).to_have_text('Treino enviado para 1 aula')
    plan = WeeklyWodPlan.objects.get(created_by=actor)
    assert plan.status == WeeklyWodPlanStatus.CONFIRMED
    assert plan.parsed_payload['weekly_normalization']['status'] == 'coach_accepted'


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_clipboard_paste_preserves_text_and_handles_denied_access(page: Page, live_server, e2e_owner_credentials):
    """Colar pelo botão preserva linhas e seleção; permissão negada mantém o treino."""
    _login(page, live_server.url, e2e_owner_credentials)
    page.set_viewport_size(VIEWPORTS['mobile'])
    page.goto(f'{live_server.url}/operacao/wod/paste/')
    # Simulate only the OS clipboard boundary; the button and textarea stay real.
    page.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {
        configurable: true, value: {readText: async () => 'Segunda\\nForça\\n5x5 front squat 75%'}
    })""")
    button = page.get_by_role('button', name='Colar texto copiado', exact=True)
    field = page.locator('textarea[name="source_text"]')
    button.click()
    expect(field).to_have_value('Segunda\nForça\n5x5 front squat 75%')
    expect(page.locator('[data-smart-paste-clipboard-status]')).to_be_hidden()
    field.evaluate('(el) => el.setSelectionRange(0, 7)')
    page.evaluate("() => { navigator.clipboard.readText = async () => 'Terça'; }")
    button.click()
    expect(field).to_have_value('Terça\nForça\n5x5 front squat 75%')
    page.evaluate("() => { navigator.clipboard.readText = async () => {throw new Error('denied')}; }")
    button.click()
    expect(field).to_have_value('Terça\nForça\n5x5 front squat 75%')
    expect(field).to_be_focused()
    expect(page.locator('[data-smart-paste-clipboard-status]')).to_contain_text('Cole direto no campo')
    page.evaluate("() => { navigator.clipboard.readText = async () => ''; }")
    button.click()
    expect(page.locator('[data-smart-paste-clipboard-status]')).to_contain_text('Não há texto copiado')
    assert _horizontal_overflow(page) <= 1
    screenshot_dir = Path('tmp') / 'visual_contract' / 'smart_paste'
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=screenshot_dir / 'clipboard-mobile.png', full_page=True)
    field_box = field.bounding_box()
    assert field_box['x'] >= 12 and field_box['x'] + field_box['width'] <= VIEWPORTS['mobile']['width'] - 12, field_box


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_smart_paste_without_classes_stays_on_actionable_screen(page: Page, live_server, e2e_owner_credentials):
    """A semana pronta sem grade deve explicar o bloqueio sem jogar o usuário em um planner vazio."""
    _login(page, live_server.url, e2e_owner_credentials)
    page.set_viewport_size(VIEWPORTS['mobile'])
    page.goto(f'{live_server.url}/operacao/wod/paste/')
    page.locator('textarea[name="source_text"]').fill(CLEAN_SAMPLE_WOD)
    page.locator('select[name="workout_program"]').select_option(label='CrossFit')
    page.locator('form.smart-paste-form button[type="submit"]').click()

    expect(page.locator('.wod-week__bar')).to_contain_text('Não há aula de CrossFit')
    expect(page.get_by_role('link', name='Abrir a Grade de aulas')).to_be_visible()
    assert '/operacao/wod/paste/' in page.url


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_smart_paste_rejects_source_text_over_line_limit(page: Page, live_server, e2e_owner_credentials):
    """
    Hardening anti-spam: texto colado acima de SMART_PASTE_MAX_LINES (500)
    é rejeitado pela validação de form, ANTES de qualquer chamada ao Haiku.
    Cola texto obviamente fora do escopo de treino para simular o caso real
    (usuário colando o board inteiro, um PDF, spam) que o guard existe para
    barrar sem gastar chamada de API.
    """
    _login(page, live_server.url, e2e_owner_credentials)

    page.goto(f"{live_server.url}/operacao/wod/paste/")
    page.wait_for_load_state("networkidle")

    oversized_text = "\n".join(f"linha de lixo aleatorio numero {i}" for i in range(501))
    page.locator("textarea[name=source_text]").fill(oversized_text)
    page.locator('select[name="workout_program"]').select_option(label='CrossFit')
    page.locator("form.smart-paste-form button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    expect(page.locator('#wod-composer-alert')).to_contain_text('o limite e 500')
    expect(page.locator('textarea[name="source_text"]')).to_have_value(oversized_text)
