"""
ARQUIVO: dicionario PT->EN de vocabulario de exercicio, pra busca no MuscleWiki.

POR QUE ELE EXISTE:
- O catalogo do MuscleWiki (knowledge.musclewiki_catalog) e todo em ingles, mas
  a maioria dos PublicWorkoutMovement pendentes so tem `label_pt` preenchido
  (nome em portugues) — fuzzy match lexico puro nao atravessa idioma: "Supino
  reto com barra" nao fica proximo de "Barbell Bench Press" por nenhuma
  metrica de edicao de string, mesmo sendo o mesmo exercicio.
- Em vez de uma chamada de LLM por busca (custo/API, fora do escopo "fuzzy
  barato" combinado), traduz os termos mais comuns por um dicionario curado —
  mesmo estilo de MOVEMENT_PATTERNS/CROSSFIT_ESSENTIALS em
  public_workouts/management/commands/extract_movements_from_html.py.

O QUE ESTE ARQUIVO FAZ:
1. PT_TO_EN_TERMS — pares (termo PT sem acento/minusculo, termo EN), frases
   compostas ANTES de suas palavras soltas (a ordem decide qual casa primeiro).
2. translate_pt_terms(text) — substitui os termos conhecidos; o que nao
   reconhece permanece como esta (nunca lanca excecao, nunca piora uma query
   que ja esta em ingles — so acrescenta).

PONTOS CRITICOS:
- Vocabulario extraido dos nomes reais usados nos 10 treinos legados do
  corredor Curva (templates/public_workouts/*.html) — cobre o caso comum,
  nao e exaustivo. Nome criativo/raro do coach pode continuar sem match bom;
  isso e esperado, nao um bug (ver docstring de fuzzy_match_candidates).
- So traduz a QUERY (o nome do PublicWorkoutMovement) — o catalogo do
  MuscleWiki em si nunca e traduzido, fica fiel ao site de origem.
"""

from __future__ import annotations

import re
import unicodedata


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize('NFKD', text)
    return ''.join(ch for ch in decomposed if not unicodedata.combining(ch))


# Frases compostas primeiro (equipamento+movimento ou modificador+movimento),
# palavras soltas depois — a alternancia do regex usa a primeira que casar
# na posicao corrente, entao a ordem aqui decide a prioridade.
PT_TO_EN_TERMS: tuple[tuple[str, str], ...] = (
    # Pernas — compostos
    ('agachamento bulgaro', 'bulgarian split squat'),
    ('agachamento goblet', 'goblet squat'),
    ('agachamento hack', 'hack squat'),
    ('agachamento sumo', 'sumo squat'),
    ('agachamento livre', 'squat'),
    ('agachamento', 'squat'),
    ('levantamento terra sumo', 'sumo deadlift'),
    ('levantamento terra', 'deadlift'),
    ('elevacao pelvica', 'hip thrust'),
    ('avanco caminhando', 'walking lunge'),
    ('passada caranguejo', 'lateral band walk'),
    ('afundo', 'lunge'),
    ('step up', 'step up'),
    ('cadeira extensora', 'leg extension'),
    ('cadeira flexora', 'leg curl'),
    ('mesa flexora', 'lying leg curl'),
    ('abducao de quadril', 'hip abduction'),
    ('aducao de quadril', 'hip adduction'),
    ('coice de gluteo', 'glute kickback'),
    ('panturrilha', 'calf raise'),
    # Tronco superior — compostos
    ('supino inclinado', 'incline bench press'),
    ('supino declinado', 'decline bench press'),
    ('supino reto', 'bench press'),
    ('supino', 'bench press'),
    ('desenvolvimento militar', 'overhead press'),
    ('desenvolvimento', 'shoulder press'),
    ('rosca direta', 'bicep curl'),
    ('rosca martelo', 'hammer curl'),
    ('rosca scott', 'preacher curl'),
    ('rosca', 'curl'),
    ('remada curvada', 'bent over row'),
    ('remada cavalinho', 't-bar row'),
    ('remada unilateral', 'single arm row'),
    ('remada serrote', 'single arm row'),
    ('remada', 'row'),
    ('puxada frontal', 'lat pulldown'),
    ('puxada alta', 'lat pulldown'),
    ('puxador alto', 'lat pulldown'),
    ('puxada na barra fixa', 'pull up'),
    ('puxada', 'pulldown'),
    ('puxador', 'pulldown'),
    ('barra fixa', 'pull up'),
    ('elevacao lateral', 'lateral raise'),
    ('elevacao de pernas', 'leg raise'),
    ('elevacao de joelhos', 'knee raise'),
    ('crucifixo invertido', 'reverse fly'),
    ('crucifixo', 'pec fly'),
    ('triceps testa', 'skull crusher'),
    ('triceps frances', 'overhead tricep extension'),
    ('triceps corda', 'tricep rope pushdown'),
    ('triceps coice', 'tricep kickback'),
    ('triceps', 'tricep'),
    ('biceps', 'bicep'),
    ('encolhimento', 'shrug'),
    ('rotacao de tronco', 'trunk rotation'),
    ('hiperextensao', 'back extension'),
    ('abdominal', 'crunch'),
    ('prancha', 'plank'),
    # Corpo/articulacoes (usado como contexto, nao so o movimento em si)
    ('gluteo', 'glute'),
    ('quadril', 'hip'),
    ('joelho', 'knee'),
    ('pernas', 'legs'),
    ('perna', 'leg'),
    ('ombro', 'shoulder'),
    ('peito', 'chest'),
    ('costas', 'back'),
    # Equipamento
    ('halteres', 'dumbbell'),
    ('halter', 'dumbbell'),
    ('barra', 'barbell'),
    ('maquina', 'machine'),
    ('cabo', 'cable'),
    ('polia', 'pulley'),
    ('caneleira', 'ankle weight'),
    ('minibanda', 'band'),
    ('banda', 'band'),
    ('corda', 'rope'),
    # Modificadores de posicao/pegada
    ('inclinado', 'incline'),
    ('inclinada', 'incline'),
    ('declinado', 'decline'),
    ('declinada', 'decline'),
    ('reto', 'flat'),
    ('unilateral', 'single arm'),
    ('sentado', 'seated'),
    ('sentada', 'seated'),
    ('deitado', 'lying'),
    ('deitada', 'lying'),
    ('em pe', 'standing'),
    ('bulgaro', 'bulgarian'),
    ('sumo', 'sumo'),
    ('assistida', 'assisted'),
    ('assistido', 'assisted'),
    ('invertido', 'reverse'),
    ('invertida', 'reverse'),
    # Preposicoes/artigos sem valor semantico pro match — so diluem a busca
    # fuzzy (ex.: "remada sentada NO cabo" vs "Machine Seated Cable Row").
    ('no', ''),
    ('na', ''),
    ('do', ''),
    ('da', ''),
    ('de', ''),
    ('em', ''),
    ('com', ''),
)

_PT_TO_EN_LOOKUP: dict[str, str] = dict(PT_TO_EN_TERMS)
_PT_TERM_PATTERN = re.compile(
    '|'.join(rf'\b{re.escape(term)}\b' for term, _en in PT_TO_EN_TERMS)
)


def translate_pt_terms(text: str) -> str:
    """Troca os termos PT conhecidos por seus equivalentes em ingles.

    Palavras/numeros nao reconhecidos continuam como estao — nunca lanca
    excecao, nunca piora uma query que ja esteja em ingles (so troca o que
    reconhece no dicionario).
    """
    normalized = _strip_accents(text or '').lower()
    translated = _PT_TERM_PATTERN.sub(lambda match: _PT_TO_EN_LOOKUP[match.group(0)], normalized)
    return re.sub(r'\s+', ' ', translated).strip()


__all__ = ['PT_TO_EN_TERMS', 'translate_pt_terms']
