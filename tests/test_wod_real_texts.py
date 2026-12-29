"""Textos do jeito que o coach cola: WhatsApp, ChatGPT, planilha, abreviado, com erro.

Cada caso guarda a leitura esperada em linhas curtas:
    0 metcon | AMRAP 12 | 12 min | burpee, run
dia, tipo do bloco, título entre aspas, formato, tempo, rounds e exercícios NA ORDEM do texto
("?" é pergunta ao coach). Exercício trocado, fora de ordem ou perdido quebra o teste.
"""

import pytest

from operations.services.wod_input_contracts import duplicate_weekday_errors, duplicate_weekday_sections, join_new_days
from operations.services.wod_paste_parser import resolve_movement_slug
from operations.services.wod_reading_problem import describe_reading_problem
from operations.services.wod_week_edits import edit_week_line
from operations.services.wod_week_reader import parse_weekly_wod_text
from operations.services.wod_weekly_view_helpers import _blocking_parse_errors
from student_app.application.prescription_labels import build_student_prescription_label


def _read(source_text):
    lines = []
    for day in parse_weekly_wod_text(source_text)['days']:
        for block in day['blocks']:
            details = [
                block['title'] and f'"{block["title"]}"', block['format_spec'],
                block['timecap_min'] and f"{block['timecap_min']} min", block['rounds'] and f"{block['rounds']}x",
            ]
            names = ', '.join(
                (f"{item['emom_label']}:" if item['emom_label'] else '') + (item['movement_slug'] or '?')
                for item in block['movements']
            )
            lines.append(' | '.join(filter(None, [f"{day['weekday']} {block['kind']}", *details, names])))
    return lines


def _movements(source_text):
    return {
        movement['movement_label_raw']: movement
        for day in parse_weekly_wod_text(source_text)['days']
        for block in day['blocks'] for movement in block['movements']
    }


TEXTS = {
    'whatsapp': (
        '🔥 *TREINO DA SEMANA* 🔥\n'
        '\n'
        '*SEGUNDA-FEIRA (28/12)*\n'
        '\n'
        '*Aquecimento*\n'
        '• 400m corrida\n'
        '• 2 rounds:\n'
        '- 10 agachamentos\n'
        '- 10 flexões\n'
        '- 15 abdominais\n'
        '\n'
        '*Força*\n'
        'Back squat 5x5 @75%\n'
        '\n'
        '*WOD*\n'
        "AMRAP 12'\n"
        '10 burpees\n'
        '15 kettlebell swing 24/16kg\n'
        '200m run\n'
        '\n'
        '*TERÇA-FEIRA (29/12)*\n'
        '\n'
        "*WOD - For time (cap 15')*\n"
        '21-15-9\n'
        'Thruster 43/30kg\n'
        'Pull-up\n'
    ),
    'zap2': (
        '_Bom dia, galera!_ 💪\n'
        'Segue a programação da semana 👇\n'
        '\n'
        '*Segunda 28/12*\n'
        'Aquecimento 🔥\n'
        '3 rounds\n'
        '10 air squats\n'
        '10 push ups\n'
        '\n'
        'Força\n'
        'Back squat\n'
        '5x5 a 80%\n'
        'Descanso 2 min entre séries\n'
        '\n'
        'WOD "Cindy"\n'
        "AMRAP 20'\n"
        '5 pull ups\n'
        '10 push ups\n'
        '15 squats\n'
        '\n'
        '*Terça 29/12*\n'
        "Mobilidade 10'\n"
        'LPO\n'
        'Snatch 5x2 @70-80%\n'
        'Subindo a carga\n'
        'WOD\n'
        '3 RFT\n'
        '400m run\n'
        '21 KB swings (24/16)\n'
        '12 pull-ups\n'
        'Cap: 14 min\n'
        '\n'
        'Bom treino a todos! 🚀\n'
    ),
    'abreviado': (
        'SEG\n'
        'Warm up\n'
        '3 rds\n'
        '10 air squat\n'
        '10 push-ups\n'
        'Wod\n'
        'AMRAP 20 min\n'
        '5 pull ups\n'
        '10 push ups\n'
        '15 air squats\n'
        '\n'
        'QUA\n'
        'Força\n'
        'Deadlift 5-5-5-5-5\n'
        'Wod\n'
        'For time\n'
        '50 cal row\n'
        '40 box jumps\n'
        '30 KB swings\n'
        '\n'
        'SEX\n'
        'Wod\n'
        'Fran\n'
        '21-15-9\n'
        'thruster\n'
        'pull up\n'
    ),
    'portugues': (
        'Segunda\n'
        'Aquecimento\n'
        '500m remo\n'
        '20 polichinelos\n'
        'Força\n'
        'Levantamento terra 4x6 80kg\n'
        'Supino 4x8\n'
        'Wod\n'
        '5 rounds\n'
        '10 barra fixa\n'
        '15 agachamento frontal\n'
        '20 abdominal remador\n'
        '50 pulos de corda simples\n'
        'Corrida 400m\n'
    ),
    'chatgpt': (
        '## Segunda-feira\n'
        '\n'
        '**Aquecimento (10 min)**\n'
        '1. Row 500 m\n'
        '2. 3x10 Air Squat\n'
        '\n'
        '**Força**\n'
        '- Back Squat: 5x5 a 75% do 1RM (descanso 2 min)\n'
        '\n'
        '**WOD – AMRAP 15 min**\n'
        '- 10 Wall Balls (9/6 kg)\n'
        '- 10 Toes-to-Bar\n'
        '- 200 m Run\n'
        '\n'
        '---\n'
        '\n'
        '## Terça-feira\n'
        '\n'
        '**Skill**\n'
        '- Handstand Walk – 10 min de prática\n'
        '\n'
        '**WOD – For Time**\n'
        '- 1000 m Row\n'
        '- 50 Thrusters (20/15 kg)\n'
        '- 30 Pull-Ups\n'
    ),
    'gpt_tabela': (
        '| Segunda | Terça | Quarta |\n'
        '|---|---|---|\n'
        '| Aquecimento<br>2 rounds<br>10 air squat | Força<br>Deadlift 5x3 80% | Descanso |\n'
        '| WOD<br>AMRAP 10 min<br>10 burpees | WOD<br>For time<br>30 snatch 43/30 kg | |\n'
    ),
    'planilha': (
        'Segunda\tTerça\tQuarta\n'
        'Aquecimento\tAquecimento\tAquecimento\n'
        '10 lunges\t10 push up\t5 power snatch\n'
        'Wod\tWod\tWod\n'
        '21-15-9\tAmrap 12\t5 rounds\n'
        'Thruster\t10 burpee\t10 pull up\n'
        'Pull up\t10 box jump\t400 run\n'
    ),
    'linhas_dia': (
        'Dia\tAquecimento\tForça\tWOD\n'
        'Segunda\t3x 10 lunges\tBack squat 5x5\tAMRAP 12: 10 burpees, 10 pull ups\n'
        'Quarta\t2 rounds 10 push ups\tDeadlift 5x3\t21-15-9 thruster\n'
    ),
    'emom_variacoes': (
        'Terça\n'
        'Skill\n'
        "EMOM 12'\n"
        'min 1: 10 t2b\n'
        'min 2: 12 wall ball\n'
        'min 3: rest\n'
        'Força\n'
        'E2MOM x 5\n'
        '3 clean and jerk @80%\n'
        'Wod\n'
        'Tabata\n'
        'air squat\n'
        'push up\n'
        'Every 3 min for 5 rounds\n'
        '400m run\n'
    ),
    'emom2': (
        'Quarta\n'
        'WOD\n'
        'EMOM 16 min:\n'
        'Min 1 - 12/10 cal bike\n'
        'Min 2 - 10 devil press (2x22,5/15kg)\n'
        'Min 3 - 40s hollow hold\n'
        'Min 4 - Descanso\n'
        'Finisher\n'
        '100 abdominais\n'
    ),
    'dois_pontos': (
        'Segunda: AMRAP 12 - 10 burpees, 10 box jump, 10 pull up\n'
        'Terça: For time 1000m row, 50 wall ball\n'
        'Quarta: descanso\n'
        'Quinta: feriado, box fechado\n'
    ),
    'dia_numero': (
        'Dia 1\n'
        'Wod\n'
        '10 burpee\n'
        'Dia 2\n'
        'Wod\n'
        '400 run\n'
    ),
    'dois_dias': (
        'Segunda e quarta\n'
        'WOD\n'
        'AMRAP 10\n'
        '10 burpees\n'
        'Terça/Quinta\n'
        'WOD\n'
        'For time\n'
        '100 du\n'
    ),
    'niveis': (
        'Quinta\n'
        'Wod\n'
        'For time\n'
        'RX\n'
        '30 muscle up\n'
        '50 hspu\n'
        'Scaled\n'
        '30 pull up\n'
        '50 push up\n'
        'Intermediário\n'
        '15 bar muscle up\n'
    ),
    'dupla': (
        'Sábado\n'
        'Wod em dupla\n'
        '100 wall ball sync\n'
        '80 kbs\n'
        '60 burpee over bar\n'
        '400m run juntos\n'
        'Obs: um trabalha, um descansa\n'
        'Time cap 35min\n'
    ),
    'digitacao': (
        'segunda feira\n'
        'aquecimeto\n'
        '10 lunge\n'
        'skil\n'
        '5 squat snach\n'
        'wod amrap 10\n'
        '10 burpe\n'
        '12 dedlift\n'
        '15 toes to bars\n'
    ),
    'ingles': (
        'Monday\n'
        'Warm-up\n'
        '2 rounds\n'
        '10 lunges\n'
    ),
    'blocos_gap': (
        'TERÇA-FEIRA\n'
        '\n'
        'AQUECIMENTO\n'
        '\n'
        '3 ROUNDS\n'
        '\n'
        '200M RUN\n'
        '\n'
        '10 PUSH UPS\n'
        '\n'
        'WOD\n'
        '\n'
        'FOR TIME\n'
        '\n'
        '50 WALL BALLS\n'
        '\n'
        '40 PULL UPS\n'
    ),
    'buyin': (
        'Sexta\n'
        'WOD\n'
        'For time cap 25\n'
        'Buy in: 1000m run\n'
        '5 rounds\n'
        '10 thrusters 43/30\n'
        '10 burpees over the bar\n'
        'Cash out: 1000m row\n'
    ),
    'cargas': (
        'Segunda\n'
        'Força\n'
        'Agachamento 4x6 52,5 kg\n'
        'Desenvolvimento 3 x 8-10 40kg\n'
        '3 séries de 12 remada curvada\n'
        '4x 8 supino 60 kg\n'
        'Prancha 3x30s\n'
        'WOD\n'
        'RX: 43/30 kg\n'
        'Scaled: 30/20 kg\n'
        '12-9-6\n'
        'Thruster\n'
        'Burpee over bar\n'
        'Atlas carry\n'
        '1 min descanso\n'
    ),
    'texto_livre': (
        'Segunda\n'
        'Hoje é dia de Murph!\n'
        'WOD\n'
        '1 mile run\n'
        '100 pull ups\n'
        '200 push ups\n'
        '300 air squats\n'
        '1 mile run\n'
        'Obs: pode dividir as repetições como quiser, usar colete quem conseguir\n'
    ),
}

EXPECTED = {
    'whatsapp': [
        '0 warmup | run',
        '0 warmup | 2 rounds | 2x | air_squat, push_up, sit_up',
        '0 strength | back_squat',
        "0 metcon | AMRAP 12' | 12 min | burpee, kettlebell_swing, run",
        "1 metcon | For time (cap 15') 21-15-9 | 15 min | thruster, pull_up",
    ],
    'zap2': [
        '0 warmup | 3 rounds | 3x | air_squat, push_up',
        '0 strength | back_squat, custom',
        '0 metcon | "Cindy" | AMRAP 20\' | 20 min | pull_up, push_up, air_squat',
        '1 mobility | 10 min',
        '1 skill | "LPO" | squat_snatch',
        '1 metcon | 3 RFT | 14 min | 3x | run, kettlebell_swing, pull_up',
    ],
    'abreviado': [
        '0 warmup | 3 rds | 3x | air_squat, push_up',
        '0 metcon | AMRAP 20 min | 20 min | pull_up, push_up, air_squat',
        '2 strength | deadlift',
        '2 metcon | For time | row, box_jump, kettlebell_swing',
        '4 metcon | 21-15-9 | thruster, pull_up',
    ],
    'portugues': [
        '0 warmup | row, jumping_jack',
        '0 strength | deadlift, bench_press',
        '0 metcon | 5 rounds | 5x | pull_up, front_squat, rowing_sit_up, single_under, run',
    ],
    'chatgpt': [
        '0 warmup | 10 min | row, air_squat',
        '0 strength | back_squat',
        '0 metcon | AMRAP 15 min | 15 min | wall_ball, toes_to_bar, run',
        '1 skill | handstand_walk',
        '1 metcon | For Time | row, thruster, pull_up',
    ],
    'gpt_tabela': [
        '0 warmup | 2 rounds | 2x | air_squat',
        '0 metcon | AMRAP 10 min | 10 min | burpee',
        '1 strength | deadlift',
        '1 metcon | For time | squat_snatch',
    ],
    'planilha': [
        '0 warmup | lunge',
        '0 metcon | 21-15-9 | thruster, pull_up',
        '1 warmup | push_up',
        '1 metcon | Amrap 12 | 12 min | burpee, box_jump',
        '2 warmup | power_snatch',
        '2 metcon | 5 rounds | 5x | pull_up, run',
    ],
    'linhas_dia': [
        '0 warmup | lunge',
        '0 strength | back_squat',
        '0 metcon | AMRAP 12 | 12 min | burpee, pull_up',
        '2 warmup | 2 rounds | 2x | push_up',
        '2 strength | deadlift',
        '2 metcon | 21-15-9 | thruster',
    ],
    'emom_variacoes': [
        "1 skill | EMOM 12' | 12 min | Min 1:toes_to_bar, Min 2:wall_ball, Min 3:custom",
        '1 strength | E2MOM x 5 | 5x | clean_and_jerk',
        '1 metcon | Tabata | air_squat, push_up',
        '1 metcon | Every 3 min for 5 rounds | 5x | run',
    ],
    'emom2': [
        '2 metcon | EMOM 16 min | 16 min | Min 1:bike, Min 2:devil_press, Min 3:hollow_hold, Min 4:custom',
        '2 custom | "Finisher" | sit_up',
    ],
    'dois_pontos': [
        '0 metcon | AMRAP 12 | 12 min | burpee, box_jump, pull_up',
        '1 metcon | For time | row, wall_ball',
    ],
    'dia_numero': [
        '0 metcon | burpee',
        '1 metcon | run',
    ],
    'dois_dias': [
        '0 metcon | AMRAP 10 | 10 min | burpee',
        '1 metcon | For time | double_under',
        '2 metcon | AMRAP 10 | 10 min | burpee',
        '3 metcon | For time | double_under',
    ],
    'niveis': [
        '3 metcon | "RX" | For time | ?, handstand_push_up',
        '3 metcon | "Scaled" | For time | pull_up, push_up',
        '3 metcon | "Intermediário" | For time | bar_muscle_up',
    ],
    'dupla': [
        '5 metcon | "em dupla" | 35 min | wall_ball, kettlebell_swing, burpee_over_bar, run',
    ],
    'digitacao': [
        '0 warmup | lunge',
        '0 skill | squat_snatch',
        '0 metcon | amrap 10 | 10 min | burpee, deadlift, toes_to_bar',
    ],
    'ingles': [
        '0 warmup | 2 rounds | 2x | lunge',
    ],
    'blocos_gap': [
        '1 warmup | 3 ROUNDS | 3x | run, push_up',
        '1 metcon | FOR TIME | wall_ball, pull_up',
    ],
    'buyin': [
        '4 metcon | "Buy in" | For time cap 25 | 25 min | run',
        '4 metcon | 5 rounds | 5x | thruster, burpee_over_bar',
        '4 metcon | "Cash out" | row',
    ],
    'cargas': [
        '0 strength | back_squat, shoulder_press, bent_over_row, bench_press, plank',
        '0 metcon | 12-9-6 | thruster, burpee_over_bar, ?, custom',
    ],
    'texto_livre': [
        '0 metcon | run, pull_up, push_up, air_squat, run',
    ],
}


@pytest.mark.parametrize('name', TEXTS)
def test_real_text_is_read_in_order_with_the_right_exercises(name):
    parsed = parse_weekly_wod_text(TEXTS[name])
    assert parsed['parse_warnings'] == []
    assert _read(TEXTS[name]) == EXPECTED[name]
    assert parse_weekly_wod_text(TEXTS[name].replace('\n', '\r\n')) == parsed


@pytest.mark.parametrize('written, slug', [
    ('air squat', 'air_squat'), ('goblet squat', 'goblet_squat'), ('jump squat', 'jump_squat'),
    ('box squat', 'box_squat'), ('agachamento frontal', 'front_squat'), ('overhead lunge', 'overhead_lunge'),
    ('burpee box jump over', 'burpee_box_jump_over'), ('clean and jerk', 'clean_and_jerk'), ('ring row', 'ring_row'),
    ('sumo deadlift high pull', 'sumo_deadlift_high_pull'), ('devil press', 'devil_press'), ('wall sit', 'wall_sit'),
    ('farmers walk', 'farmer_carry'), ('hang squat snatch', 'hang_squat_snatch'), ('remada curvada', 'bent_over_row'),
    ('levantamento terra', 'deadlift'), ('flexões', 'push_up'), ('polichinelo', 'jumping_jack'),
    ('barra fixa', 'pull_up'), ('subida na corda', 'rope_climb'), ('pular corda', 'single_under'),
    # Erro de digitação de uma letra continua sendo o mesmo exercício.
    ('burpess', 'burpee'), ('squat snach', 'squat_snatch'), ('agachamnto', 'back_squat'),
])
def test_exercise_name_is_never_swapped_for_a_similar_one(written, slug):
    assert resolve_movement_slug(written) == slug


@pytest.mark.parametrize('written', [
    # "muscle up" pode ser na barra ou na argola: quem decide é o coach.
    'muscle up', 'press landmine', 'snatch grip deadlift', 'supino inclinado', 'agachamento zottman', 'ski erg lateral',
    'atlas carry',
])
def test_exercise_with_an_unknown_word_becomes_a_question(written):
    assert resolve_movement_slug(written) is None


def test_line_keeps_sets_reps_load_and_note_the_coach_wrote():
    lines = _movements(TEXTS['chatgpt'] + TEXTS['cargas'].replace('Segunda', 'Sexta'))
    back_squat = lines['Back Squat: 5x5 a 75% do 1RM']
    assert (back_squat['sets'], back_squat['reps_spec'], back_squat['load_percentage_rm']) == (5, '5', 75.0)
    wall_ball = lines['10 Wall Balls (9/6 kg)']
    assert (wall_ball['load_rx_male_kg'], wall_ball['load_rx_female_kg']) == (9.0, 6.0)
    bench_press = lines['4x 8 supino 60 kg']
    assert (bench_press['sets'], bench_press['reps_spec'], bench_press['load_spec']) == (4, '8', '60 kg')
    assert lines['Prancha 3x30s']['reps_spec'] == '30s'


def test_rx_and_scaled_become_separate_blocks_with_the_same_format():
    blocks = parse_weekly_wod_text(TEXTS['niveis'])['days'][0]['blocks']
    assert [(block['title'], len(block['movements'])) for block in blocks] == [('RX', 2), ('Scaled', 2), ('Intermediário', 1)]
    assert {block['format_spec'] for block in blocks} == {'For time'}


def test_what_the_reader_assumed_or_left_out_is_reported():
    assert parse_weekly_wod_text(TEXTS['zap2'])['left_out'] == ['Bom dia, galera!', 'Segue a programação da semana']
    assert parse_weekly_wod_text(TEXTS['dia_numero'])['numbered_days'] == [
        {'written': 'Dia 1', 'weekday': 0}, {'written': 'Dia 2', 'weekday': 1},
    ]


def test_same_day_written_in_two_styles_is_still_a_duplicate():
    source_text = '*SEG 12/01*\nWod\n10 burpees\nTerça\nWod\n10 run\nSegunda-feira: AMRAP 10\n5 pull ups'
    assert duplicate_weekday_errors(source_text) == [
        'Linha 7: Segunda aparece novamente (primeira seção na linha 1). '
        'Una os treinos desse dia no texto antes de organizar.',
    ]
    [conflict] = duplicate_weekday_sections(source_text)
    assert [section['source_text'] for section in conflict['sections']] == [
        '*SEG 12/01*\nWod\n10 burpees', 'Segunda-feira: AMRAP 10\n5 pull ups',
    ]


def test_pasting_one_day_at_a_time_keeps_the_previous_days():
    monday, tuesday = 'Segunda\nWod\n10 burpees', 'Bom dia, galera!\nTerça\nWod\n400 run'
    joined, kept = join_new_days(monday, tuesday)
    assert kept == [0]
    assert _read(joined) == [*_read(monday), *_read(tuesday)]
    assert parse_weekly_wod_text(joined)['left_out'] == ['Bom dia, galera!']
    # Corrigir segunda substitui só a segunda. A terça continua no plano.
    replacement = 'Segunda\nWod\n20 burpees'
    corrected, kept = join_new_days(joined, replacement)
    assert kept == [1]
    assert _read(corrected) == [*_read(replacement), *_read(tuesday)]
    assert '10 burpees' not in corrected and '20 burpees' in corrected
    assert duplicate_weekday_errors(corrected) == []
    assert join_new_days(monday, replacement) is None
    assert join_new_days('', tuesday) is None


def _problem(source_text):
    parsed = parse_weekly_wod_text(source_text)
    return describe_reading_problem(parsed, _blocking_parse_errors(parsed, source_text), source_text=source_text)


def test_alert_tells_one_cause_and_what_to_do():
    assert _problem(TEXTS['whatsapp']) is None
    assert _problem('AMRAP 12\n10 burpees\n15 wall balls')['kind'] == 'no_day'
    assert _problem('oi tudo bem')['kind'] == 'no_workout'
    missing = _problem('10 burpees\n12 lunges\n20 sit ups\n30 squats\n400m run\nSegunda\nWod\n10 burpees')
    assert missing['kind'] == 'missing_day'
    assert missing['examples'] == ['10 burpees', '12 lunges', '20 sit ups']
    assert missing['more'] == 2


@pytest.mark.parametrize('line, expected', [
    ('Corrida 400m', ''), ('400m run', ''), ('1 mile run', ''), ('Prancha 3x30s', '3 séries · 30s · carga livre'),
    ('Back squat 5x5', '5 séries · 5 reps · carga livre'),
])
def test_student_does_not_read_metres_or_seconds_as_repetitions(line, expected):
    [movement] = _movements(f'Segunda\nWod\n{line}').values()
    label = build_student_prescription_label(movement={
        **movement, 'movement_label': movement['movement_label_raw'], 'load_type': 'free',
    })
    assert label == expected


def test_editing_a_line_keeps_the_note_written_below_it():
    parsed = parse_weekly_wod_text('Segunda\nForça\n5 back squat\nSubindo a carga\n5 deadlift')
    line = edit_week_line(parsed, day_index=0, block_index=0, movement_index=0, label='3 back squat')
    assert (line['reps_spec'], line['notes']) == ('3', 'Subindo a carga')
