"""
ARQUIVO: modelos persistentes do indice de conhecimento interno.

POR QUE ELE EXISTE:
- guarda uma representacao serializavel e auditavel dos documentos e chunks usados pelo RAG interno.
- mantem a indexacao como camada de leitura acima do core, em linha com a arquitetura do projeto.

O QUE ESTE ARQUIVO FAZ:
1. registra documentos indexados do repositorio.
2. registra chunks recuperaveis com metadados de contexto.
3. preserva checksums e pesos de autoridade para reindexacao segura.

PONTOS CRITICOS:
- este indice nao deve armazenar `.env`, banco, logs ou blobs binarios.
- a recuperacao precisa continuar explainable; por isso guardamos caminho, heading e linhas.
"""

from django.db import models

from model_support.base import TimeStampedModel


class KnowledgeSourceKind(models.TextChoices):
    README = 'readme', 'README'
    DOC = 'doc', 'Documento'
    CODE = 'code', 'Codigo'
    TEST = 'test', 'Teste'
    TEMPLATE = 'template', 'Template'
    FRONTEND = 'frontend', 'Front-end'
    SPEC = 'spec', 'Spec'
    OTHER = 'other', 'Outro'


class KnowledgeDocument(TimeStampedModel):
    path = models.CharField(max_length=512, unique=True)
    title = models.CharField(max_length=255, blank=True)
    source_kind = models.CharField(max_length=24, choices=KnowledgeSourceKind.choices, db_index=True)
    authority_score = models.PositiveIntegerField(default=50, db_index=True)
    checksum = models.CharField(max_length=40, db_index=True)
    line_count = models.PositiveIntegerField(default=0)
    metadata = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    last_indexed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['path']

    def __str__(self):
        return self.path


class KnowledgeChunk(TimeStampedModel):
    document = models.ForeignKey(KnowledgeDocument, on_delete=models.CASCADE, related_name='chunks')
    ordinal = models.PositiveIntegerField()
    heading = models.CharField(max_length=255, blank=True)
    content = models.TextField()
    content_preview = models.CharField(max_length=280, blank=True)
    token_count = models.PositiveIntegerField(default=0)
    start_line = models.PositiveIntegerField(default=1)
    end_line = models.PositiveIntegerField(default=1)
    checksum = models.CharField(max_length=40, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['document__path', 'ordinal']
        constraints = [
            models.UniqueConstraint(fields=['document', 'ordinal'], name='unique_knowledge_chunk_document_ordinal'),
        ]

    def __str__(self):
        heading = f' :: {self.heading}' if self.heading else ''
        return f'{self.document.path}#{self.ordinal}{heading}'


class KnowledgeChunkEmbedding(TimeStampedModel):
    chunk = models.OneToOneField(KnowledgeChunk, on_delete=models.CASCADE, related_name='embedding')
    model = models.CharField(max_length=64, db_index=True)
    dimensions = models.PositiveIntegerField(default=0, db_index=True)
    checksum = models.CharField(max_length=40, db_index=True)
    vector = models.BinaryField()
    norm = models.FloatField(default=0.0)
    generated_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ['chunk__document__path', 'chunk__ordinal']
        indexes = [
            # name= explícito preservado para alinhar com a migration 0002 e o
            # índice já existente em produção (dívida do #55 — ver integrations).
            models.Index(fields=['model', 'dimensions'], name='knowledge_kn_model_0c7ca8_idx'),
        ]

    def __str__(self):
        return f'{self.chunk} [{self.model}:{self.dimensions}]'


class WodMovementLearnedAlias(TimeStampedModel):
    """Correcao de nome de movimento de treino aprendida a partir do Haiku.

    Funciona como uma memoria que cresce: quando o resolvedor de slugs
    (operations/services/wod_slug_resolver.py) chama o Haiku pra identificar
    um nome de movimento que o dicionario deterministico nao reconheceu, o
    resultado fica salvo aqui. Da proxima vez que o mesmo texto aparecer —
    em qualquer box, indice compartilhado no schema public, igual o RAG —
    o resolver usa a memoria direto, sem gastar outra chamada de API.

    Erro de digitacao/sinonimo de exercicio e vocabulario universal de
    CrossFit, nao dado de negocio de uma box especifica.
    """
    raw_text_normalized = models.CharField(max_length=160, unique=True, db_index=True)
    raw_text_sample = models.CharField(max_length=160)
    movement_slug = models.SlugField(max_length=64)
    note = models.CharField(max_length=200, blank=True)
    hit_count = models.PositiveIntegerField(default=1)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-hit_count', 'raw_text_normalized']

    def __str__(self):
        return f'{self.raw_text_sample} → {self.movement_slug}'


class MuscleWikiExercise(TimeStampedModel):
    """Catalogo local de exercicios do musclewiki.com (semeado por scrape_musclewiki_catalog).

    Existe pra resolver o mesmo gargalo que WodMovementLearnedAlias resolve do outro
    lado (CrossFit/boxes): procurar manualmente no site a cada exercicio novo do
    corredor Curva. Vive aqui, nao em public_workouts, pela mesma razao do alias —
    e vocabulario universal de exercicio (nome, slug, URL, musculos), nao dado de
    negocio de uma box nem do corredor especificamente. Outro consumidor (ex.:
    student_app.MovementLibrary) pode usar a mesma base depois sem duplicar scrape.

    NUNCA escrito por fluxo de IA/usuario final — so pelo management command de
    scrape. `fuzzy_match_candidates` (musclewiki_catalog.py) le daqui pra sugerir
    candidatos no admin; a decisao de qual link usar continua sempre humana.
    """
    slug = models.SlugField(max_length=120, unique=True, db_index=True)
    name = models.CharField(max_length=160)
    name_alternative = models.CharField(max_length=200, blank=True)
    url = models.URLField(max_length=300)
    muscle_groups = models.JSONField(default=list, blank=True)
    last_scraped_at = models.DateTimeField()

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


__all__ = [
    'KnowledgeChunk',
    'KnowledgeChunkEmbedding',
    'KnowledgeDocument',
    'KnowledgeSourceKind',
    'MuscleWikiExercise',
    'WodMovementLearnedAlias',
]
