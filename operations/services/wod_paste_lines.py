"""
ARQUIVO: preparo das linhas coladas antes da leitura do treino.

POR QUE ELE EXISTE:
- o mesmo treino chega do WhatsApp (*negrito*, emoji), do ChatGPT (##, **, 1.), de
  planilha (colunas por dia) ou numa linha só ("Segunda: AMRAP 12 - 10 burpees, ...").
  Aqui tudo vira uma linha por ideia, e o leitor não precisa conhecer a origem.

PONTOS CRITICOS:
- cada linha guarda o número e o texto originais: é por eles que o coach acha o trecho.
- só tira enfeite. Número, carga e nome do exercício saem como entraram.
- `*texto*` que não é título, formato nem exercício continua com os asteriscos: é
  observação do coach.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import re

from operations.services.wod_movement_matching import normalize_token
from operations.services.wod_paste_markers import (
    BLOCK_SCHEME_PREFIX_RE,
    match_block_header,
    match_connector,
    match_day,
    match_level,
    parse_scheme,
)


@dataclass(frozen=True)
class SourceLine:
    number: int
    text: str
    raw: str


_INVISIBLE_RE = re.compile('[\u200b-\u200f\u2060\ufeff\ufe0e\ufe0f\u00ad]')
_KEYCAP_RE = re.compile('[0-9#*]\ufe0f?\u20e3|\U0001f51f')
_EMOJI_RE = re.compile(
    '[\U0001f000-\U0001faff\u2190-\u21ff\u2300-\u23ff\u2460-\u24ff\u25a0-\u27bf\u2900-\u297f\u2b00-\u2bff\u3030]+'
)
_RULE_RE = re.compile(r'[\s\-_=*~—–.]{3,}')
_BULLET_RE = re.compile(r'^(?:[-–—•∙·»>]+\s*|[*+]\s+)(?=\S)')
_NUMBERING_RE = re.compile(r'^\d{1,2}[.)]\s+(?=\S)')
_HEADING_RE = re.compile(r'^#{1,6}\s+')
_WHOLE_EMPHASIS_RE = re.compile(r'^([*_])([^*_]+)\1\s*([:.]?)$')
_LEADING_EMPHASIS_RE = re.compile(r'^\*([^*]+)\*\s*(?=\S)')
_INNER_EMPHASIS_RE = re.compile(r'\*([^*]+)\*')
_HEAD_SPLIT_RE = re.compile(r'\s*:\s+|\s+[-–—|]\s+|\s*:(?=[^\d\s])')
_LIST_SPLIT_RE = re.compile(r'\s*[,;]\s+(?=\d)|\s+e\s+(?=\d)', re.IGNORECASE)


def _strip_decoration(raw: str, *, is_movement) -> str:
    text = _KEYCAP_RE.sub(' ', raw.replace('\xa0', ' ').replace('\t', ' '))
    text = _EMOJI_RE.sub(' ', _INVISIBLE_RE.sub('', text)).strip()
    if not text or _RULE_RE.fullmatch(text):
        return ''
    text = _HEADING_RE.sub('', text).replace('**', '').replace('__', '').replace('`', '').strip()
    text = _NUMBERING_RE.sub('', _BULLET_RE.sub('', text)).strip()

    def is_structure(value):
        return bool(
            value[:1].isdigit() or match_day(value) or match_block_header(value) or match_level(value)
            or parse_scheme(value) or is_movement(value)
        )

    whole = _WHOLE_EMPHASIS_RE.match(text)
    if whole:
        if not is_structure(whole.group(2).strip()):
            return text
        text = f'{whole.group(2).strip()}{whole.group(3)}'
    else:
        text = _LEADING_EMPHASIS_RE.sub(lambda match: f'{match.group(1).strip()} ', text)
        text = re.sub(r'\s+:', ':', text)
        # "10 *burpees*": sem o trecho em negrito sobra só número, então ele é o exercício.
        if '*' in text and not re.search(r'[a-zA-ZÀ-ÿ]{2}', _INNER_EMPHASIS_RE.sub('', text)):
            text = _INNER_EMPHASIS_RE.sub(r'\1', text)
    in_parentheses = re.fullmatch(r'\(([^()]+)\)', text)
    if in_parentheses and match_block_header(in_parentheses.group(1)):
        text = in_parentheses.group(1).strip()
    return re.sub(r'\s+', ' ', re.sub(r'[;,]+$', '', text)).strip()


def split_line(text: str, *, is_movement) -> list[str]:
    """Separa título, formato e exercícios escritos na mesma linha."""
    parts = _HEAD_SPLIT_RE.split(text, maxsplit=1)
    if len(parts) == 2 and all(part.strip() for part in parts):
        head, tail = parts[0].strip(), parts[1].strip()
        header = match_block_header(head)
        if header or ((parse_scheme(head) or match_connector(head)) and is_movement(tail)):
            tail_lines = split_line(tail, is_movement=is_movement)
            # "Skill - técnica do dia" continua sendo título; só separa o que é treino.
            if len(tail_lines) > 1 or parse_scheme(tail) or is_movement(tail):
                return [head, *tail_lines]
    header = match_block_header(text)
    if header and header.remainder and header.remainder[:1].isdigit() and is_movement(header.remainder):
        if not parse_scheme(header.remainder):
            return [text[:len(text) - len(header.remainder)].strip(), header.remainder]
    prefix = BLOCK_SCHEME_PREFIX_RE.match(text)
    if prefix and parse_scheme(prefix.group('scheme')) and not parse_scheme(text):
        rest = prefix.group('rest').strip()
        # "15x sit up" e "4x 8 supino" são de um exercício só; "3x 10 lunges, 10 squats" são 3 rounds.
        items = _LIST_SPLIT_RE.split(rest)
        is_repetition = prefix.group('scheme').lower().endswith('x') and len(items) == 1
        if not is_repetition and is_movement(items[0]):
            return [prefix.group('scheme').strip(), *split_line(rest, is_movement=is_movement)]
    items = [item.strip() for item in _LIST_SPLIT_RE.split(text)]
    if len(items) > 1 and all(is_movement(item) for item in items):
        return items
    return [text]


def _table_rows(text: str):
    """Linhas de planilha ou de tabela do ChatGPT, com o número da linha de origem."""
    if '\t' in text:
        reader = csv.reader(io.StringIO(text), delimiter='\t')
        rows, start = [], 1
        for cells in reader:
            rows.append((start, [cell.strip() for cell in cells]))
            start = reader.line_num + 1
        return rows
    rows = []
    for number, line in enumerate(text.split('\n'), start=1):
        stripped = line.strip()
        if stripped.startswith('|') and stripped.endswith('|') and stripped.count('|') >= 3:
            cells = [cell.strip() for cell in stripped.strip('|').split('|')]
            if not all(re.fullmatch(r':?-{2,}:?', cell) for cell in cells):
                rows.append((number, [re.sub(r'<br\s*/?>', '\n', cell, flags=re.IGNORECASE) for cell in cells]))
        elif stripped:
            rows.append((number, [stripped]))
    return rows if any(len(cells) > 1 for _number, cells in rows) else []


def _is_day_cell(cell: str) -> bool:
    match = match_day(cell)
    return match is not None and not match.rest


def _unfold_table(text: str) -> list[tuple[int, str]] | None:
    """Transforma a planilha em texto corrido, um dia depois do outro."""
    if '\t' not in text and '|' not in text:
        return None
    rows = _table_rows(text)
    lines: list[tuple[int, str]] = []

    def add_cell(number, cell):
        lines.extend((number, part) for part in cell.split('\n'))

    for index, (number, cells) in enumerate(rows):
        day_columns = [column for column, cell in enumerate(cells) if _is_day_cell(cell)]
        if len(day_columns) < 2:
            continue
        lines.extend((row_number, ' '.join(filter(None, row))) for row_number, row in rows[:index])
        for column in day_columns:
            add_cell(number, cells[column])
            for row_number, row in rows[index + 1:]:
                # A primeira coluna pode trazer o nome do bloco ("Aquecimento").
                if day_columns[0] > 0 and match_block_header(row[0]):
                    lines.append((row_number, row[0]))
                add_cell(row_number, row[column] if column < len(row) else '')
            lines.append((number, ''))
        return lines

    day_rows = [index for index, (_number, cells) in enumerate(rows) if len(cells) > 1 and _is_day_cell(cells[0])]
    if len(day_rows) < 2:
        return None
    titles = rows[day_rows[0] - 1][1] if day_rows[0] > 0 else []
    for index, (number, cells) in enumerate(rows):
        if index not in day_rows:
            if index >= day_rows[0]:
                lines.append((number, ' '.join(filter(None, cells))))
            continue
        lines.append((number, cells[0]))
        for column, cell in enumerate(cells[1:], start=1):
            if cell and column < len(titles) and match_block_header(titles[column]):
                lines.append((number, titles[column]))
            add_cell(number, cell)
    return lines


def prepare_lines(source_text: str, *, is_movement) -> list[SourceLine]:
    """Linhas prontas para leitura. Linha vazia é mantida: separa blocos."""
    text = (source_text or '').replace('\r\n', '\n').replace('\r', '\n')
    source_lines = text.split('\n')
    numbered = _unfold_table(text) or list(enumerate(source_lines, start=1))
    prepared = []
    for number, content in numbered:
        raw = content.strip()
        cleaned = _strip_decoration(content, is_movement=is_movement)
        day = match_day(cleaned) if cleaned else None
        if day and day.rest:
            head = cleaned[:len(cleaned) - len(day.rest)].rstrip(' :-–—|(')
            pieces = [head, *split_line(day.rest, is_movement=is_movement)]
        else:
            pieces = split_line(cleaned, is_movement=is_movement) if cleaned else ['']
        prepared.extend(SourceLine(number=number, text=piece, raw=raw) for piece in pieces)
    return prepared


def looks_like_title(text: str) -> bool:
    """Frase antes do primeiro dia ("Treino da semana"): não é treino de nenhum dia."""
    return not re.match(r'\d', normalize_token(text)) and parse_scheme(text) is None


__all__ = ['SourceLine', 'looks_like_title', 'prepare_lines', 'split_line']
