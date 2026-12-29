"""Leitura e cálculo de dobras cutâneas das avaliações físicas."""

from __future__ import annotations

import re

from .formulas import (
    Sex,
    estimate_body_fat_jackson_pollock_3site,
    estimate_body_fat_jackson_pollock_7site,
)

SKINFOLD_KEYS = ('peitoral', 'axilar', 'triceps', 'subescapular', 'abdomen', 'iliaca', 'coxa')

# "Dobras (mm): triceps=20.0, ..." (comando presencial e autoavaliacao) ou
# "Dobras cutâneas JP7 em mm: peitoral=10, ..." (avaliacoes inseridas direto
# no banco, como as de giulia/willy em 12/10/2026).
_SKINFOLD_NOTE_RE = re.compile(r'Dobras[^:\n]*:\s*([^\n]+)')
_SKINFOLD_VALUE_RE = re.compile(r'([a-z]+)=(\d+(?:\.\d+)?)')


def parse_skinfold_note(notes: str) -> dict:
    """Dobras gravadas no texto da avaliacao (as dobras nunca tiveram coluna
    propria) — aceita os dois formatos acima."""
    match = _SKINFOLD_NOTE_RE.search(notes or '')
    if not match:
        return {}
    return {key: float(value) for key, value in _SKINFOLD_VALUE_RE.findall(match.group(1))}


def skinfold_body_fat(*, sex: str, age: float, skinfolds: dict) -> tuple[float | None, str]:
    """%gordura por dobras cutaneas: 7 pontos de Jackson-Pollock quando as 7
    estao presentes (mais preciso), senao os 3 pontos do sexo (triceps/
    iliaca/coxa na mulher, peitoral/abdomen/coxa no homem). `(None, '')` sem
    dobras suficientes ou com resultado fora da faixa fisiologica."""
    septet = tuple(skinfolds.get(key) for key in SKINFOLD_KEYS)
    if all(value is not None for value in septet):
        body_fat = estimate_body_fat_jackson_pollock_7site(
            sex=sex,
            age=age,
            chest_mm=septet[0],
            midaxillary_mm=septet[1],
            triceps_mm=septet[2],
            subscapular_mm=septet[3],
            abdomen_mm=septet[4],
            suprailiac_mm=septet[5],
            thigh_mm=septet[6],
        )
        if body_fat is not None:
            return body_fat, 'skinfold_jp7'

    trio_keys = ('triceps', 'iliaca', 'coxa') if sex == Sex.FEMALE else ('peitoral', 'abdomen', 'coxa')
    trio = tuple(skinfolds.get(key) for key in trio_keys)
    if all(value is not None for value in trio):
        body_fat = estimate_body_fat_jackson_pollock_3site(
            sex=sex, age=age, fold_a_mm=trio[0], fold_b_mm=trio[1], fold_c_mm=trio[2]
        )
        if body_fat is not None:
            return body_fat, 'skinfold_jp3'
    return None, ''
