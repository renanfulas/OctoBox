"""Diagnósticos de entrada que não podem ser resolvidos por inferência."""

from operations.services.wod_paste_markers import WEEKDAY_LABELS, match_day
from operations.services.wod_week_reader import read_source_lines


def _weekday_sections(source_text: str) -> list[dict]:
    """Trechos do texto original por dia, na ordem em que foram escritos."""
    source_text = source_text or ''
    # A saída do SmartPlan repete dias em resumos ("Segunda: força"); lá só vale o título.
    is_smartplan = '===' in source_text
    sections, open_sections = [], []
    for line in read_source_lines(source_text):
        day = match_day(line.text) if line.text else None
        if day is not None and not (is_smartplan and line.text != line.raw.strip('*#: ')):
            open_sections = [
                {'weekday': weekday, 'label': WEEKDAY_LABELS[weekday], 'line_number': line.number, 'lines': [line.raw]}
                for weekday in day.weekdays
            ]
            sections.extend(open_sections)
            last_number = line.number
            continue
        for section in open_sections:
            if line.number != last_number:
                section['lines'].append(line.raw)
        last_number = line.number
    return sections


def duplicate_weekday_errors(source_text: str) -> list[str]:
    """Não mesclar silenciosamente duas seções do mesmo dia."""
    first_lines: dict[int, int] = {}
    errors = []
    for section in _weekday_sections(source_text):
        weekday = section['weekday']
        if weekday in first_lines:
            errors.append(
                f"Linha {section['line_number']}: {section['label']} aparece novamente (primeira seção na linha "
                f'{first_lines[weekday]}). Una os treinos desse dia no texto antes de organizar.'
            )
        else:
            first_lines[weekday] = section['line_number']
    return errors


def duplicate_weekday_sections(source_text: str) -> list[dict]:
    """Mantém visíveis as seções originais em conflito, mesmo se o leitor as mesclar."""
    grouped = {}
    for section in _weekday_sections(source_text):
        grouped.setdefault(section['weekday'], []).append(section)
    return [
        {
            'label': group[0]['label'],
            'sections': [
                {'line_number': item['line_number'], 'source_text': '\n'.join(item['lines']).strip()}
                for item in group
            ],
        }
        for group in grouped.values() if len(group) > 1
    ]


def _keep_days(text: str, weekdays: set[int], sections: list[dict]) -> str:
    """Separa também os títulos compartilhados, como 'Segunda e quarta: 10 burpees'."""
    # No texto comum preservamos as linhas originais, inclusive a formatação do WhatsApp.
    starts = [section['line_number'] - 1 for section in sections]
    if len(starts) == len(set(starts)) and '\t' not in text and '|' not in text:
        lines = text.splitlines()
        kept = lines[:starts[0]]
        for section, start, stop in zip(sections, starts, starts[1:] + [len(lines)]):
            if section['weekday'] in weekdays:
                kept.extend(lines[start:stop])
        return '\n'.join(kept).strip()

    kept = []
    include = True
    for line in read_source_lines(text):
        day = match_day(line.text) if line.text else None
        if day:
            names = [WEEKDAY_LABELS[index] for index in day.weekdays if index in weekdays]
            include = bool(names)
            if include:
                kept.append(line.text if len(names) == len(day.weekdays) else ' e '.join(names))
        elif include:
            kept.append(line.text)
    return '\n'.join(kept).strip()


def join_new_days(current_text: str, new_text: str) -> tuple[str, list[int]] | None:
    """Uma nova colagem substitui só os dias que ela contém."""
    current, new = _weekday_sections(current_text), _weekday_sections(new_text)
    current_days = {section['weekday'] for section in current}
    kept_days = current_days - {section['weekday'] for section in new}
    if not kept_days or not new:
        return None
    if '===' in f'{current_text}{new_text}':
        return None
    # O que vem antes do primeiro dia continua antes: no meio, viraria linha do outro treino.
    lines = new_text.splitlines()
    first_day = new[0]['line_number'] - 1
    heading = '\n'.join(lines[:first_day]).strip()
    previous = current_text.strip() if kept_days == current_days else _keep_days(current_text, kept_days, current)
    parts = [previous, '\n'.join(lines[first_day:]).strip()]
    return '\n\n'.join(filter(None, [heading, *parts])), sorted(kept_days)


__all__ = ['duplicate_weekday_errors', 'duplicate_weekday_sections', 'join_new_days']
