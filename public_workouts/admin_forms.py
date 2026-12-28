"""Edição e validação dos planos alimentares e rascunhos de treino no admin."""

from __future__ import annotations

import json

from django import forms

from . import nutrition_schema, schema
from .models import (
    PublicWorkoutMealPlan,
    PublicWorkoutProfessional,
    PublicWorkoutProfessionalRole,
    PublicWorkoutProgramDraft,
)
from .widgets import NutritionPlanEditorWidget


class PublicWorkoutMealPlanForm(forms.ModelForm):
    """Entrega 6, Fase 4 (D.6): payload continua sendo JSON estruturado —
    o formulario aceita a forma final como texto JSON (nao um campo por
    refeicao/item, que exigiria um formset aninhado sem lib nova — ver
    plano) e valida a mao contra nutrition_schema antes de aceitar salvar.
    Nunca aceita payload malformado, mesmo digitado direto no admin.
    """

    payload = forms.CharField(
        widget=NutritionPlanEditorWidget,
        help_text=(
            'Preencha metas, refeições, alimentos e substituições. O payload validado é gerado automaticamente.'
        ),
    )

    class Meta:
        model = PublicWorkoutMealPlan
        fields = ['account', 'authored_by', 'payload']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Django reconstroi este form so' com `payload` quando renderiza a
        # tela de leitura de uma versao ja publicada (has_change_permission
        # devolve False, ver PublicWorkoutMealPlanAdmin) — 'authored_by'
        # simplesmente nao existe em self.fields nesse caso.
        if 'authored_by' in self.fields:
            self.fields['authored_by'].queryset = PublicWorkoutProfessional.objects.filter(
                role=PublicWorkoutProfessionalRole.NUTRICAO,
            )
        if self.instance.pk and isinstance(self.instance.payload, dict):
            self.initial['payload'] = json.dumps(self.instance.payload, indent=2, ensure_ascii=False)

    def clean_payload(self):
        raw = self.cleaned_data['payload']
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f'JSON invalido: {exc}') from exc

        errors = nutrition_schema.validate_payload(payload)
        if errors:
            raise forms.ValidationError(errors)
        return payload


class PublicWorkoutProgramDraftForm(forms.ModelForm):
    """Mesmo padrao de PublicWorkoutMealPlanForm (payload como texto JSON,
    validado a mao contra schema.validate_payload antes de aceitar salvar)
    — mas AQUI o payload continua EDITAVEL enquanto pending_review: um
    rascunho ainda nao e' o snapshot publicado (isso continua sendo
    PublicWorkoutProgram/publish_program, imutavel, nunca tocado por esta
    tela), entao corrigir o JSON antes de aprovar e' o proprio ponto da
    revisao humana — nao uma excecao a regra de imutabilidade."""

    payload = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 30, 'cols': 100}),
        help_text=(
            'JSON estruturado do programa — schema_version, program_id/program_label/started_on/weeks, '
            'days[].blocks[].movements[], periodization opcional. Ver public_workouts/schema.py.'
        ),
    )

    class Meta:
        model = PublicWorkoutProgramDraft
        fields = ['account', 'slug', 'payload', 'source']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and isinstance(self.instance.payload, dict):
            self.initial['payload'] = json.dumps(self.instance.payload, indent=2, ensure_ascii=False)

    def clean_payload(self):
        raw = self.cleaned_data['payload']
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f'JSON invalido: {exc}') from exc

        errors = schema.validate_payload(payload)
        if errors:
            raise forms.ValidationError(errors)
        return payload
