"""
ARQUIVO: leitor único do treino da semana colado pelo coach.

POR QUE ELE EXISTE:
- organiza o texto em dias -> blocos -> exercícios na ordem em que foi escrito, com ou
  sem títulos de bloco, antes de qualquer ajuda de IA.

O QUE ESTE ARQUIVO FAZ:
1. recebe linhas já limpas (`wod_paste_lines`) e reconhece cada uma (`wod_paste_markers`).
2. abre um bloco novo quando muda o título, o nível (RX/Scaled) ou o formato
   ("5 rounds" depois de exercícios já é outra parte do treino).
3. guarda observação perto do exercício a que ela se refere.

PONTOS CRITICOS:
- nada some em silêncio: linha fora de dia vira aviso que bloqueia; título antes do
  primeiro dia vai para `left_out` e aparece na conferência.
- exercício não reconhecido fica sem slug e vira pergunta.
- função pura e idempotente.
"""

from __future__ import annotations

import re

from operations.services.wod_movement_matching import normalize_token
from operations.services.wod_paste_lines import looks_like_title, prepare_lines
from operations.services.wod_paste_markers import (
    WEEKDAY_LABELS,
    is_rest_day,
    match_block_header,
    match_connector,
    match_day,
    match_inline_level,
    match_level,
    match_numbered_day,
    parse_scheme,
)
from operations.services.wod_paste_parser import (
    _build_block,
    _build_day,
    _movement,
    _parse_movement_line,
    resolve_movement_slug,
)

# Bloco aberto sem título do coach: o tipo só é decidido no fim, pelo conteúdo.
_AUTO = 'auto'
_LABEL_LIMIT = 120
_NOTE_LIMIT = 255
_PRESCRIPTION_RE = re.compile(r'^\d+\s*[x×]\s*\d')
_SCHEME_FIELDS = ('timecap_min', 'rounds', 'interval_seconds', 'score_type', 'format_spec')


def _is_movement(text: str) -> bool:
    parsed = _parse_movement_line(text, _build_block('metcon', 0))
    return bool(parsed) and any(item['movement_slug'] not in (None, 'custom') for item in parsed)


def _add_note(block: dict, note: str) -> None:
    note = note.strip()
    if note:
        separator = ' ' if (block['notes'] or '').endswith(('.', '!', '?', ';', ':')) else '; '
        block['notes'] = f"{block['notes']}{separator}{note}" if block['notes'] else note


def _apply_scheme(block: dict, scheme: dict) -> None:
    for key, value in scheme.items():
        if key == 'inherited_load_percentage_rm':
            # A conferência precisa distinguir a carga do bloco da escrita na linha.
            block['inherited_load_percentage_rm'] = value
        elif key == 'format_spec':
            if value not in (block['format_spec'] or ''):
                block['format_spec'] = f"{block['format_spec']} {value}" if block['format_spec'] else value
        elif block[key] is None:
            block[key] = value


class _DayReader:
    """Monta os blocos de um dia, linha a linha."""

    def __init__(self, day: dict, warnings: list):
        self.day = day
        self.warnings = warnings
        self.block = None
        self.pending_text: list[str] = []
        self.connector = ''
        self.loose_notes: list[str] = []
        self.level_base = None
        self.rest_text = ''

    # --- blocos ---

    def open_block(self, kind, *, title=None, note=None):
        self.settle_text()
        note, self.connector = note or self.connector, ''
        self.block = _build_block(kind, sort_order=len(self.day['blocks']))
        self.block['title'] = title
        self.day['blocks'].append(self.block)
        for text in [*self.loose_notes, note or '']:
            _add_note(self.block, text)
        self.loose_notes = []
        return self.block

    def current(self):
        return self.block or self.open_block(_AUTO)

    def split_block(self, *, title=None, note=None, kind=None):
        """Outra parte do mesmo treino: mesmo tipo, formato próprio."""
        after_buy_in = bool(self.block) and self.block['title'] == 'Buy in'
        linked = bool(self.connector or title or after_buy_in)
        block = self.open_block(kind or (self.block['kind'] if self.block else _AUTO), title=title, note=note)
        block['_continues'] = linked
        return block

    def settle_text(self):
        """Texto que sobrou depois do último exercício vale para o bloco inteiro."""
        for text in self.pending_text:
            if self.block:
                _add_note(self.block, text)
            else:
                self.loose_notes.append(text)
        self.pending_text = []

    # --- linhas ---

    def add_header(self, header, line):
        self.level_base = None
        title, scheme = header.title, None
        remainder = header.remainder
        if remainder:
            scheme = parse_scheme(remainder)
            if scheme is None:
                title = remainder.strip('()"“”').strip()
                if re.match(r'\d+$|(?:de|do|da|e)\s', title, flags=re.IGNORECASE):
                    # "WOD 2" e "Técnica de snatch" só fazem sentido inteiros.
                    title = line
        previous = self.block
        is_practice = header.kind in ('skill', 'strength')
        if previous and is_practice and previous['kind'] in ('skill', 'strength') and not any(
            previous[key] for key in ('title', 'notes', 'movements', *_SCHEME_FIELDS)
        ) and not self.pending_text:
            # "Skill" seguido de "Força": o segundo título detalha o primeiro.
            self.day['blocks'].pop()
        self.open_block(header.kind, title=title)
        if scheme:
            _apply_scheme(self.block, scheme)

    def add_level(self, label):
        block = self.current()
        if self.level_base is None:
            self.level_base = {key: block[key] for key in _SCHEME_FIELDS} if not block['movements'] else {}
            self.level_base['inherited_load_percentage_rm'] = block.get('inherited_load_percentage_rm')
        if block['movements'] or block.get('_level'):
            block = self.split_block()
            for key, value in self.level_base.items():
                if value is not None:
                    block[key] = value
        block['_level'] = label
        block['title'] = f"{block['title']}, {label}" if block['title'] else label

    def add_connector(self, title, text):
        block = self.current()
        if not title:
            self.connector = text
        elif block['movements'] or block['title']:
            self.split_block(title=title)
        else:
            block['title'] = title

    def add_scheme(self, scheme, *, gap, more_movements):
        block = self.block
        if block is None:
            block = self.open_block(_AUTO)
        elif block['movements']:
            only_time = set(scheme) <= {'timecap_min', 'score_type'}
            if not more_movements or (only_time and block['timecap_min'] is None and not self._starts_new_part):
                _apply_scheme(block, scheme)
                return
            block = self.split_block(kind=self._kind_after(scheme, gap))
        elif block['kind'] == 'mobility' and (gap or block['title']) and more_movements:
            block = self.open_block(_AUTO)
        _apply_scheme(block, scheme)

    _starts_new_part = False

    def _kind_after(self, scheme, gap):
        kind = self.block['kind']
        if scheme.get('score_type') in ('amrap', 'for_time'):
            return 'metcon' if kind != _AUTO else _AUTO
        if gap and kind in ('warmup', 'mobility', 'cooldown', 'custom'):
            return _AUTO
        return kind

    def add_inline_level(self, label, body, line):
        """"Scaled: 3 rounds de 10 thrusters 35 kg"."""
        block = self.current()
        rounds_match = re.match(r'^(\d+)\s+rounds?(?:\s+de)?\s+(.+)$', body, flags=re.IGNORECASE)
        rounds = int(rounds_match.group(1)) if rounds_match else None
        if rounds and block['rounds'] not in (None, rounds):
            block = self.split_block(title=label)
            _apply_scheme(block, {'rounds': rounds, 'format_spec': f'{rounds} rounds'})
        elif rounds:
            block['rounds'] = rounds
            if f'{rounds} rounds' not in (block['format_spec'] or ''):
                block['format_spec'] = f"{block['format_spec'] or ''} {rounds} rounds".strip()
        movements = _parse_movement_line(rounds_match.group(2) if rounds_match else body, block)
        if movements is None:
            # "RX: 43/30 kg" sem exercício é a carga do bloco.
            self.pending_text.append(line)
            return
        for movement in movements:
            movement['movement_label_raw'] = line
            movement['is_scaled_alternative'] = label not in ('RX', 'RX+')
        self._append(movements)

    def add_ladder_movement(self, ladder, body):
        block = self.current()
        movements = _parse_movement_line(body, block)
        if movements is None:
            return False
        if block['movements'] and block['format_spec']:
            block = self.split_block(kind='metcon' if block['kind'] == 'metcon' else None)
        _apply_scheme(block, {'score_type': 'rounds_reps', 'format_spec': re.sub(r'\s*-\s*', '-', ladder)})
        self._append(movements)
        return True

    def add_movement(self, line):
        movements = _parse_movement_line(line, self.block or _build_block(_AUTO, 0))
        if movements is None:
            return self._complete_previous(line)
        if self.pending_text and _PRESCRIPTION_RE.match(self.pending_text[-1]) and not re.search(r'\d', line):
            # "5x5 75%" numa linha e "Back squat" na outra.
            joined = _parse_movement_line(f'{line} {self.pending_text[-1]}', self.current())
            if joined and len(joined) == 1:
                self.pending_text.pop()
                movements = joined
        self.current()
        self._append(movements)
        return True

    def _complete_previous(self, line):
        """"Back squat" numa linha e "5x5 a 80%" na outra são a mesma prescrição."""
        previous = self.block['movements'][-1] if self.block and self.block['movements'] else None
        if not previous or self.pending_text or not _PRESCRIPTION_RE.match(line):
            return False
        if previous['sets'] or previous['reps_spec'] or previous['movement_slug'] in (None, 'custom'):
            return False
        joined = _parse_movement_line(f"{previous['movement_label_raw']} {line}", self.block)
        if not joined or len(joined) != 1 or not joined[0]['movement_slug']:
            return False
        kept = {key: previous[key] for key in ('sort_order', 'emom_label', 'is_scaled_alternative')}
        previous.update({**joined[0], **kept})
        return True

    def _append(self, movements):
        block = self.block
        if self.connector and block['movements']:
            if block['rounds'] or block['format_spec']:
                # "3 rounds de ... / Then / 400m run": a corrida fica fora dos rounds.
                block = self.split_block()
            else:
                self.pending_text.append(self.connector)
        self.connector = ''
        station = block['movements'][-1]['emom_label'] if block['movements'] else None
        if station:
            # Linha sem letra depois de "A 7 clean" ainda é da estação A.
            for movement in movements:
                movement['emom_label'] = movement['emom_label'] or station
        if self.pending_text and block['movements']:
            # Texto entre dois exercícios fala do anterior ("Subindo a carga").
            previous = block['movements'][-1]
            note = '; '.join(filter(None, [previous['notes'], *self.pending_text]))
            if len(note) <= _NOTE_LIMIT:
                previous['notes'] = note
                self.pending_text = []
        self.settle_text()
        for movement in movements:
            movement['sort_order'] = len(block['movements'])
            block['movements'].append(movement)

    def add_text(self, line, *, in_parentheses):
        block = self.block
        if block and re.fullmatch(r'semana \d+', normalize_token(line)) and not block['title']:
            block['title'] = line
            return
        lists_names = block is not None and (
            block['score_type'] == 'tabata' or re.fullmatch(r'\d+(?:[-/]\d+)+', (block['format_spec'] or '').split(' ')[-1])
        )
        is_short_name = len(line.split()) <= 4 and not re.search(r'[:!?.,]', line)
        if lists_names and is_short_name and not in_parentheses and not _is_partner_note(line):
            # Num 21-15-9 cada linha é um exercício: nome desconhecido vira pergunta.
            self._append([_movement(line, sort_order=0, movement_slug=resolve_movement_slug(line))])
            return
        self.pending_text.append(line)


def _is_partner_note(line: str) -> bool:
    normalized = normalize_token(line)
    return normalized.startswith(('cada', 'dupla', 'trio', 'em dupla', 'obs')) or 'para cada' in normalized


def _strip_note_marks(line: str) -> tuple[str, bool]:
    if re.fullmatch(r'\*[^*]+\*', line):
        return line.strip('*').strip(), True
    return line, bool(re.fullmatch(r'\([^()]+\)', line))


def _section_has_more(lines, index, *, stop_at_level=True) -> tuple[bool, bool]:
    """Diz se ainda há exercício neste bloco e se logo a seguir começa outro formato."""
    next_is_scheme = None
    for line in lines[index + 1:]:
        if not line.text:
            continue
        if match_block_header(line.text) or match_day(line.text) or (stop_at_level and match_level(line.text)):
            break
        scheme = parse_scheme(line.text) is not None
        if next_is_scheme is None:
            next_is_scheme = scheme
        if not scheme and (line.text[0].isdigit() or _is_movement(line.text)):
            return True, bool(next_is_scheme)
    return False, bool(next_is_scheme)


def _read_day(reader: _DayReader, lines) -> None:
    gap = False
    for index, source in enumerate(lines):
        line = source.text
        if not line:
            gap = True
            continue
        after_gap, gap = gap, False
        text, is_note = _strip_note_marks(line)
        header = None if is_note else match_block_header(line)
        level = match_level(line)
        connector = match_connector(line)
        if is_rest_day(line) and reader.block is None:
            reader.rest_text = line
        elif header:
            reader.add_header(header, line)
        elif level:
            reader.settle_text()
            reader.add_level(level)
        elif is_note:
            reader.add_text(text if line.startswith('*') else line, in_parentheses=True)
        elif connector is not None:
            reader.add_connector(connector, line)
        elif (scheme := parse_scheme(line)) is not None:
            more, next_is_scheme = _section_has_more(lines, index)
            reader._starts_new_part = after_gap or next_is_scheme
            reader.add_scheme(scheme, gap=after_gap, more_movements=more)
        elif inline_level := match_inline_level(line):
            reader.add_inline_level(*inline_level, line)
        elif (ladder := re.match(r'^(\d+(?:\s*-\s*\d+)+)\s+(\D.*)$', line)) and reader.add_ladder_movement(*ladder.groups()):
            pass
        elif _is_partner_note(line) or not reader.add_movement(line):
            reader.add_text(line, in_parentheses=False)
    reader.settle_text()


def _infer_kind(block: dict, *, position: int, blocks: list) -> str:
    """Tipo do bloco sem título, pelo formato e pelo lugar no dia."""
    if block['score_type'] in ('amrap', 'for_time', 'emom', 'tabata') or block['timecap_min'] or block['interval_seconds']:
        return 'metcon'
    if not block['rounds'] and not block['format_spec']:
        return 'custom'
    opens_training = all(not previous['movements'] for previous in blocks[:position])
    if opens_training and position < len(blocks) - 1 and (block['rounds'] or 9) <= 4 and len(block['movements']) > 1:
        return 'warmup'
    return 'strength' if len(block['movements']) <= 1 else 'metcon'


def _finish_day(reader: _DayReader) -> None:
    blocks = reader.day['blocks']
    if reader.loose_notes or (reader.rest_text and blocks):
        # Só texto no dia ("Murph"): o aluno ainda precisa ler.
        block = blocks[0] if blocks else reader.open_block('custom')
        for text in [reader.rest_text, *reader.loose_notes]:
            _add_note(block, text)
    for index, block in enumerate(blocks):
        if block['kind'] == _AUTO:
            follows = index > 0 and block.get('_continues')
            block['kind'] = blocks[index - 1]['kind'] if follows else _infer_kind(block, position=index, blocks=blocks)
        if block['kind'] == 'metcon' and block['score_type'] is None and block['movements'] and not block.get('_continues'):
            block['score_type'] = 'for_time'
        if block['title'] and len(block['title']) > _LABEL_LIMIT:
            _add_note(block, block['title'])
            block['title'] = f"{block['title'][:_LABEL_LIMIT - 1]}…"
        for movement in block['movements']:
            label = movement['movement_label_raw']
            if len(label) > _LABEL_LIMIT:
                _add_note(block, label)
                movement['movement_label_raw'] = f'{label[:_LABEL_LIMIT - 1]}…'
            if movement['notes'] and len(movement['notes']) > _NOTE_LIMIT:
                _add_note(block, movement['notes'])
                movement['notes'] = None
        for key in [key for key in block if key.startswith('_')]:
            del block[key]
        block['sort_order'] = index


def _number_days(lines) -> dict[int, int]:
    """"Dia 1, Dia 2" vira Segunda, Terça quando o texto não diz nenhum dia da semana."""
    if any(match_day(line.text) for line in lines if line.text):
        return {}
    numbered = {index: match_numbered_day(line.text.rstrip(':')) for index, line in enumerate(lines) if line.text}
    numbered = {index: number for index, number in numbered.items() if number}
    return numbered if len(numbered) > 1 and len(set(numbered.values())) == len(numbered) else {}


def read_source_lines(text: str):
    """Linhas limpas do texto, cada uma com o número e o conteúdo originais."""
    return prepare_lines(text, is_movement=_is_movement)


def parse_weekly_wod_text(text: str) -> dict:
    """Organiza o texto da semana. Avisos em `parse_warnings` impedem o envio."""
    result = {'week_label': None, 'parse_warnings': [], 'days': []}
    lines = read_source_lines(text)
    numbered_days = _number_days(lines)
    sections, before_first_day = [], []
    for index, line in enumerate(lines):
        day = match_day(line.text) if line.text else None
        if index in numbered_days:
            weekdays = (numbered_days[index] - 1,)
        else:
            weekdays = day.weekdays if day else ()
        if weekdays:
            sections.append((weekdays, []))
        elif sections:
            sections[-1][1].append(line)
        elif line.text:
            before_first_day.append(line)

    readers: dict[int, _DayReader] = {}
    for weekdays, section_lines in sections:
        for weekday in weekdays:
            if weekday not in readers:
                readers[weekday] = _DayReader(_build_day(weekday, WEEKDAY_LABELS[weekday]), result['parse_warnings'])
            readers[weekday].block = None
            _read_day(readers[weekday], section_lines)

    for reader in readers.values():
        _finish_day(reader)
    # Dia só com "descanso" ou "feriado" não tem treino para enviar.
    result['days'] = [
        reader.day for _weekday, reader in sorted(readers.items()) if reader.day['blocks'] or not reader.rest_text
    ]
    titles = [
        line for line in before_first_day
        if sections and looks_like_title(line.text) and not (re.search(r'\d', line.text) and _is_movement(line.text))
    ]
    result['parse_warnings'].extend(
        {'line_number': line.number, 'line_text': line.raw, 'message': 'linha fora de um dia da semana'}
        for line in before_first_day if line not in titles
    )
    if titles:
        result['left_out'] = [line.text.strip('*_ ') for line in titles]
    if numbered_days:
        result['numbered_days'] = [
            {'written': lines[index].text.rstrip(':'), 'weekday': number - 1} for index, number in numbered_days.items()
        ]
    return result


__all__ = ['parse_weekly_wod_text', 'read_source_lines']
