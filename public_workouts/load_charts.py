"""Preparação dos pontos e rótulos dos gráficos de evolução de carga."""

from __future__ import annotations

from datetime import date as _date
from datetime import timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from django.utils import timezone
from django.utils.formats import number_format

from .progress_eligibility import eligible_for_progress_curve

_CHART_WIDTH = 600
_CHART_HEIGHT = 100
_CHART_PAD = 10


def _format_short_date(iso_date: str | _date) -> str:
    """'2026-01-05' -> '05/01'. Rotulo compacto de eixo do mini-grafico —
    nao e' formatacao de data generica do app (list_program_versions, por
    exemplo, deixa a data ISO crua de proposito, pra outro uso)."""
    iso_date = iso_date.isoformat() if isinstance(iso_date, _date) else iso_date
    parts = iso_date.split('-')
    if len(parts) != 3:
        return iso_date
    _year, month, day = parts
    return f'{day}/{month}'


def _format_long_date(value) -> str:
    """Format an ISO/date value for a visible record label."""
    if isinstance(value, _date):
        return value.strftime('%d/%m/%Y')
    try:
        return _date.fromisoformat(str(value)).strftime('%d/%m/%Y')
    except (TypeError, ValueError):
        return str(value or '')


def _trend(delta: float) -> str:
    if delta > 0:
        return 'up'
    if delta < 0:
        return 'down'
    return 'flat'


def load_chart_points(entries: list[dict]) -> dict:
    """Converte uma serie de registros de carga (mesmo shape de
    services.list_load_history, ja em ordem cronologica) nos pontos
    normalizados de um mini-grafico SVG.

    `has_data=False` (com listas vazias) quando ha menos de 2 pontos com
    `weight_kg` preenchido — mesma supressao de buildWeightChart (um unico
    ponto nao mostra tendencia nenhuma; movimentos so de peso corporal, sem
    weight_kg, tambem caem aqui).

    Alem dos pontos da linha, devolve `area_points_attr` (a mesma linha
    fechada na base do grafico — `baseline_y` — pra preencher um degrade
    embaixo da curva) e `latest_weight_kg`/`delta_weight_kg`/`trend`
    (primeiro vs. ultimo ponto), pra exibir o valor atual e a tendencia sem
    o template precisar indexar a lista (Django template nao tem `[-1]`)."""
    baseline_y = _CHART_HEIGHT - _CHART_PAD
    # Plano curva-grafico-hierarquia-e-set-role.md, §2.1/§2.2: a linha so'
    # pode conectar series COMPARAVEIS -- so' top_set (eligible_for_
    # progress_curve) entra na curva principal. O template de produção usa
    # o snapshot (progress_chart_for_movement) para mostrar legado como
    # pontos neutros e sem conexão -- este filtro/função permanece so'
    # pro caminho de teste direto (test_workout_template.py), nao esta'
    # mais no caminho real de renderização.
    weighted = [
        entry for entry in entries
        if entry.get('weight_kg') is not None and eligible_for_progress_curve(entry)
    ]
    if len(weighted) < 2:
        return {
            'has_data': False,
            'viewbox': f'0 0 {_CHART_WIDTH} {_CHART_HEIGHT + 20}',
            'label_y': _CHART_HEIGHT + 15,
            'baseline_y': baseline_y,
            'points_attr': '',
            'area_points_attr': '',
            'points': [],
            'latest_weight_kg': None,
            'delta_weight_kg': None,
            'trend': 'flat',
        }

    weights = [entry['weight_kg'] for entry in weighted]
    min_weight, max_weight = min(weights), max(weights)
    span = (max_weight - min_weight) or 1
    step_x = (_CHART_WIDTH - _CHART_PAD * 2) / (len(weighted) - 1)

    points = []
    previous_program_id = None
    for index, entry in enumerate(weighted):
        x = round(_CHART_PAD + index * step_x, 2)
        y = round(
            _CHART_HEIGHT - _CHART_PAD - ((entry['weight_kg'] - min_weight) / span) * (_CHART_HEIGHT - _CHART_PAD * 2),
            2,
        )
        program_id = entry.get('program_id') or ''
        # So marca troca quando os DOIS lados sao um programa de verdade —
        # o primeiro ponto da serie nunca marca (nao ha "antes" pra
        # contrastar) e `program_id=''` (carga sem programa associado)
        # nunca conta como troca, so ruido.
        is_program_change = bool(
            index > 0 and program_id and previous_program_id and program_id != previous_program_id
        )
        points.append({
            'x': x,
            'y': y,
            'weight_kg': entry['weight_kg'],
            'performed_on': entry['performed_on'],
            'label': _format_short_date(entry['performed_on']),
            'program_id': program_id,
            'week_in_program': entry.get('week_in_program'),
            'is_program_change': is_program_change,
        })
        previous_program_id = program_id or previous_program_id

    points_attr = ' '.join(f"{point['x']},{point['y']}" for point in points)
    area_points_attr = f"{points_attr} {points[-1]['x']},{baseline_y} {points[0]['x']},{baseline_y}"
    delta = round(points[-1]['weight_kg'] - points[0]['weight_kg'], 2)

    return {
        'has_data': True,
        'viewbox': f'0 0 {_CHART_WIDTH} {_CHART_HEIGHT + 20}',
        'label_y': _CHART_HEIGHT + 15,
        'baseline_y': baseline_y,
        'points_attr': points_attr,
        'area_points_attr': area_points_attr,
        'points': points,
        'latest_weight_kg': points[-1]['weight_kg'],
        'delta_weight_kg': delta,
        'trend': _trend(delta),
    }


def progress_chart_for_movement(movement_slug: str, progress_snapshots: dict) -> dict:
    """Render data prepared by progress_snapshot, never rescan raw history.

    The horizontal axis uses the fixed 90-day window and the vertical scale
    uses the snapshot's rounded plate increments. Legacy records stay as
    isolated neutral points and never join the top-set polyline.
    """
    snapshot = (progress_snapshots or {}).get(movement_slug)
    baseline_y = _CHART_HEIGHT - _CHART_PAD
    plot_height = _CHART_HEIGHT - _CHART_PAD * 2
    # Reserve a quiet rail for absolute-scale labels so they never sit on
    # top of the first data point.
    x_left, x_right = 46, _CHART_WIDTH - _CHART_PAD
    as_of = snapshot.as_of if snapshot and getattr(snapshot, 'as_of', None) else timezone.localdate()
    window_start = as_of - timedelta(days=90)

    def point_date(point):
        value = point.performed_on
        return value if isinstance(value, _date) else _date.fromisoformat(str(value))

    curve_points = list(snapshot.curve_points) if snapshot else []
    legacy_points = list(snapshot.legacy_points) if snapshot else []
    weighted = [point for point in curve_points if point.weight_kg is not None]
    scale = snapshot.y_scale if snapshot else None
    if scale is None:
        legacy_weights = [point.weight_kg for point in legacy_points if point.weight_kg is not None]
        if legacy_weights:
            low, high = min(legacy_weights), max(legacy_weights)
            if low == high:
                low, high = max(Decimal('0'), low - Decimal('2.5')), high + Decimal('2.5')
            scale = {
                'min_kg': (low / Decimal('2.5')).to_integral_value(rounding=ROUND_FLOOR) * Decimal('2.5'),
                'max_kg': (high / Decimal('2.5')).to_integral_value(rounding=ROUND_CEILING) * Decimal('2.5'),
            }

    def xy(point):
        day = point_date(point)
        x = x_left + (x_right - x_left) * max(0, min(90, (day - window_start).days)) / 90
        low = scale['min_kg'] if scale else Decimal('0')
        high = scale['max_kg'] if scale else Decimal('1')
        span = high - low or Decimal('1')
        weight = point.weight_kg or Decimal('0')
        y = baseline_y - float((weight - low) / span) * plot_height
        return round(x, 2), round(y, 2)
    timeline_ticks = []
    for elapsed_days in (0, 30, 60, 90):
        tick_date = window_start + timedelta(days=elapsed_days)
        timeline_ticks.append({
            'x': round(x_left + (x_right - x_left) * elapsed_days / 90, 2),
            'label': tick_date.strftime('%d/%m'),
            'anchor': 'start' if elapsed_days == 0 else ('end' if elapsed_days == 90 else 'middle'),
        })
    points = []
    previous_program_id = None
    for point in weighted:
        x, y = xy(point)
        program_id = getattr(point, 'program_id', '') or ''
        changed = bool(points and program_id and previous_program_id and program_id != previous_program_id)
        points.append({
            'x': x, 'y': y, 'weight_kg': point.weight_kg,
            'performed_on': point.performed_on, 'reps': point.reps, 'rir': point.rir,
            'label': _format_short_date(point.performed_on),
            'is_program_change': changed, 'program_id': program_id,
            'week_in_program': getattr(point, 'week_in_program', None),
        })
        previous_program_id = program_id or previous_program_id

    legacy = []
    for point in legacy_points:
        if point.weight_kg is None:
            continue
        x, y = xy(point)
        legacy.append({
            'x': x, 'y': y, 'label': _format_short_date(point.performed_on),
            'performed_on_iso': point_date(point).isoformat(),
            'performed_on_label': _format_long_date(point.performed_on), 'weight_kg': point.weight_kg,
        })

    points_attr = ' '.join(f"{point['x']},{point['y']}" for point in points)
    area_points_attr = (
        f"{points_attr} {points[-1]['x']},{baseline_y} {points[0]['x']},{baseline_y}" if points else ''
    )
    delta = round(float(points[-1]['weight_kg'] - points[0]['weight_kg']), 2) if len(points) > 1 else None
    has_data = len(points) > 1
    has_legacy_points = bool(legacy)
    latest = snapshot.latest_top_set if snapshot else None
    latest_weight = latest.weight_kg if latest else (points[-1]['weight_kg'] if points else None)
    latest_on = latest.performed_on if latest else (points[-1]['performed_on'] if points else None)
    latest_reps = latest.reps if latest else (points[-1]['reps'] if points else None)
    latest_rir = latest.rir if latest else (points[-1]['rir'] if points else None)
    latest_legacy = legacy[-1] if legacy else None
    if has_data and latest_weight is not None and latest_on is not None:
        accessible_description = (
            f'{len(points)} registros de série principal nos últimos 90 dias. '
            f'Último registro: {number_format(float(latest_weight), decimal_pos=1, use_l10n=True)} kg '
            f'em {_format_short_date(latest_on)}.'
        )
    elif points:
        accessible_description = (
            f'Uma série principal nos últimos 90 dias, em {_format_short_date(points[-1]["performed_on"])}. '
            'Ainda não há pontos suficientes para comparar.'
        )
    elif latest_weight is not None and latest_on is not None:
        accessible_description = (
            'Sem séries principais na janela dos últimos 90 dias. '
            f'Último registro: {number_format(float(latest_weight), decimal_pos=1, use_l10n=True)} kg '
            f'em {_format_short_date(latest_on)}.'
        )
    elif latest_legacy:
        accessible_description = (
            'Histórico anterior salvo, sem classificação. '
            f'Último registro: {number_format(float(latest_legacy["weight_kg"]), decimal_pos=1, use_l10n=True)} kg '
            f'em {latest_legacy["label"]}.'
        )
    elif has_legacy_points or (snapshot and snapshot.has_legacy_history):
        accessible_description = 'Histórico anterior salvo, sem curva comparável de séries principais.'
    else:
        accessible_description = 'Ainda não há série principal para desenhar a curva.'
    return {
        'has_data': has_data,
        'has_chart': has_data,
        'has_latest_top_set': latest is not None,
        'has_recent_points': bool(points),
        'session_points': points,
        'has_session_points': bool(points),
        'has_legacy_history': bool(snapshot and snapshot.has_legacy_history),
        'has_legacy_points': has_legacy_points,
        'viewbox': f'0 0 {_CHART_WIDTH} {_CHART_HEIGHT + 20}',
        'label_y': _CHART_HEIGHT + 15,
        'baseline_y': baseline_y,
        'points_attr': points_attr if has_data else '',
        'area_points_attr': area_points_attr if has_data else '',
        'points': points if has_data else [],
        'legacy_points': legacy,
        'timeline_ticks': timeline_ticks,
        'latest_weight_kg': latest_weight,
        'latest_performed_on': latest_on,
        'latest_reps': latest_reps,
        'latest_rir': latest_rir,
        'latest_legacy_weight_kg': latest_legacy['weight_kg'] if latest_legacy else None,
        'latest_legacy_performed_on_iso': latest_legacy['performed_on_iso'] if latest_legacy else None,
        'latest_legacy_date_label': latest_legacy['performed_on_label'] if latest_legacy else None,
        'accessible_description': accessible_description,
        'delta_weight_kg': delta,
        'trend': _trend(delta or 0),
        'trend_signal': snapshot.trend_signal if snapshot else 'insufficient_data',
        'one_rep_max': snapshot.one_rep_max if snapshot else None,
        'scale_min': scale['min_kg'] if scale else None,
        'scale_max': scale['max_kg'] if scale else None,
    }
