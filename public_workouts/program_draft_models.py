"""Rascunho de programa e os pedidos de mudança feitos sobre ele.

Fica fora de `public_workouts/models.py` pela trava de tamanho
(tests/test_file_size_ratchet.py), no formato de `program_open_models.py`: FK
por string, mesmo app e mesma tabela, então mover não gera migração.
`models.py` reexporta as classes — quem importa de `public_workouts.models`
não muda.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from model_support.base import TimeStampedModel


class PublicWorkoutProgramDraftSource(models.TextChoices):
    AI_GENERATED = 'ai_generated', 'Gerado por IA'
    MANUAL = 'manual', 'Manual'


class PublicWorkoutProgramDraftStatus(models.TextChoices):
    PENDING_REVIEW = 'pending_review', 'Aguardando revisão'
    APPROVED = 'approved', 'Aprovado'
    REJECTED = 'rejected', 'Rejeitado'


class PublicWorkoutProgramDraft(models.Model):
    """Rascunho de programa pendente de revisão humana — NUNCA visível ao
    aluno (isso é PublicWorkoutProgram, tabela irmã, imutável).

    Existe porque `publish_program()`/PublicWorkoutProgram nao tem — e nunca
    tiveram — um estado "ainda nao publicado": toda linha nasce com
    `is_active=True` no mesmo transaction.atomic() que a cria (ver
    services.py). Em vez de adicionar um status "pendente" na tabela imutavel
    (arriscando algum leitor esquecer de filtrar por is_active/exp0r conteudo
    nao revisado), este e' o padrao ja usado no app pra "conteudo aceito
    passar por revisao antes de virar snapshot real": staging table +
    aprovacao chama a funcao de publicacao existente sem modifica-la — mesmo
    espirito de PublicWorkoutMealPlanAdmin (admin.py), so que aqui o rascunho
    E' mutavel ate ser aprovado (nao ha versao publicada ainda pra proteger).

    `training_profile_snapshot` e' copia congelada (nao FK) do que a IA viu
    no momento da geracao — PublicWorkoutTrainingProfile e' mutavel (E12,
    revalidacao), entao so' um snapshot responde "o que a IA realmente leu"
    de forma estavel depois que o aluno editar a propria anamnese.
    """

    # String reference (nao a classe direto): PublicWorkoutAccount so' e'
    # definida mais abaixo neste mesmo arquivo (secao "Corredor de treinos —
    # conta, login e backup") — PublicWorkoutProgramDraft fica perto de
    # PublicWorkoutProgram de proposito (tabelas irmas), nao perto de Account.
    account = models.ForeignKey('PublicWorkoutAccount', on_delete=models.CASCADE, related_name='program_drafts')
    slug = models.CharField(max_length=50, db_index=True)
    payload = models.JSONField()
    base_program = models.ForeignKey(
        'PublicWorkoutProgram', null=True, blank=True, on_delete=models.PROTECT,
        related_name='revision_drafts',
    )
    source = models.CharField(max_length=20, choices=PublicWorkoutProgramDraftSource.choices)
    status = models.CharField(
        max_length=16,
        choices=PublicWorkoutProgramDraftStatus.choices,
        default=PublicWorkoutProgramDraftStatus.PENDING_REVIEW,
        db_index=True,
    )
    training_profile_snapshot = models.JSONField(default=dict, blank=True)
    ai_model = models.CharField(max_length=64, blank=True)
    generation_error = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+'
    )
    # O treinador revisa pelo app da Curva, onde não é um usuário Django.
    reviewed_by_staff = models.CharField(max_length=80, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            # So' um rascunho PENDENTE por vez por (aluno, slug) — clique
            # duplo em "Gerar rascunho com IA" nao cria dois; revisar/rejeitar
            # o existente libera gerar outro (a constraint e' parcial, so'
            # trava enquanto status='pending_review').
            models.UniqueConstraint(
                fields=['account', 'slug'],
                condition=models.Q(status=PublicWorkoutProgramDraftStatus.PENDING_REVIEW),
                name='unique_pending_review_draft_per_account_slug',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.slug} draft [{self.status}] ({self.source})'


class PublicWorkoutProgramEditStatus(models.TextChoices):
    RUNNING = 'running', 'Preparando'
    DONE = 'done', 'Pronto'
    FAILED = 'failed', 'Falhou'


class PublicWorkoutProgramEditRequest(TimeStampedModel):
    """Um pedido do treinador sobre um rascunho ("tira o agachamento").

    Guarda as operações que voltaram, não um treino reescrito: o rascunho é
    o payload de partida com as operações não desfeitas reaplicadas em ordem
    (`program_edit.apply_changes`), por isso cada uma pode ser desfeita.
    Uso interno do treinador; o aluno nunca vê nada deste modelo.
    """

    draft = models.ForeignKey(PublicWorkoutProgramDraft, on_delete=models.CASCADE, related_name='edit_requests')
    instruction = models.TextField(max_length=1000)
    status = models.CharField(
        max_length=8, choices=PublicWorkoutProgramEditStatus.choices,
        default=PublicWorkoutProgramEditStatus.RUNNING,
    )
    # Rascunho no momento do pedido; se ele mudar antes da resposta, ela é
    # descartada.
    payload_before = models.JSONField()
    changes = models.JSONField(default=list, blank=True)
    reply = models.TextField(blank=True)
    error = models.CharField(max_length=255, blank=True)
    # False quando o rascunho foi editado por fora (admin) depois deste
    # pedido: reaplicar apagaria a edição, então ele não pode mais ser desfeito.
    undoable = models.BooleanField(default=True)
    ai_model = models.CharField(max_length=64, blank=True)
    requested_by = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ['created_at', 'pk']
        constraints = [
            models.UniqueConstraint(
                fields=['draft'], condition=models.Q(status=PublicWorkoutProgramEditStatus.RUNNING),
                name='unique_running_edit_request_per_draft',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.draft.slug} pedido {self.pk} [{self.status}]'
