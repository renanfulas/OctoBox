from datetime import date
from decimal import Decimal

from django import forms
from django.utils.formats import number_format
from django.utils import timezone

from finance.models import MembershipPlan
from shared_support.crypto_fields import generate_blind_index
from shared_support.form_inputs import (
    LenientDateField,
    apply_date_input_attrs,
    apply_phone_input_attrs,
    apply_text_input_attrs,
)
from shared_support.phone_numbers import normalize_phone_number
from student_identity.models import StudentIdentity, StudentIdentityStatus, StudentParqOutcome
from student_app.models import StudentExerciseMax
from students.models import Student


MIN_STUDENT_BIRTH_DATE = date(1900, 1, 1)
MIN_STUDENT_NAME_LENGTH = 5
MIN_STUDENT_PHONE_DIGITS = 10
MAX_STUDENT_PHONE_DIGITS = 11


def _student_phone_exists(*, normalized_phone: str, exclude_student_id: int | None = None) -> bool:
    phone_lookup_index = generate_blind_index(normalized_phone)
    queryset = Student.objects.all()
    if exclude_student_id is not None:
        queryset = queryset.exclude(pk=exclude_student_id)
    if phone_lookup_index:
        return queryset.filter(phone_lookup_index=phone_lookup_index).exists()
    return queryset.filter(phone=normalized_phone).exists()


def find_claimable_lead_by_phone(*, normalized_phone: str, box_root_slug: str):
    """Acha um Student existente com esse telefone que AINDA NAO tem identidade de
    app (StudentIdentity) neste box — candidato seguro pra reaproveitar em vez de
    bloquear como duplicata.

    Caso real: a recepcao ja cadastrou a pessoa como lead/aluno (nome + telefone),
    mas ela nunca completou o login do app. Quando ela usa o link em massa depois,
    o telefone "ja existe" — mas e ela mesma, so que sem login ainda.

    Devolve None se nao achar nenhum Student com esse telefone, OU se o Student
    encontrado ja tem uma StudentIdentity viva neste box (duplicata real, nao
    reaproveitavel).
    """
    phone_lookup_index = generate_blind_index(normalized_phone)
    queryset = Student.objects.all()
    student = (
        queryset.filter(phone_lookup_index=phone_lookup_index).first()
        if phone_lookup_index
        else queryset.filter(phone=normalized_phone).first()
    )
    if student is None:
        return None
    has_identity = StudentIdentity.objects.filter(
        student_id=student.id,
        box_root_slug=box_root_slug,
        status__in=[StudentIdentityStatus.PENDING, StudentIdentityStatus.ACTIVE],
    ).exists()
    return None if has_identity else student


def _student_identity_email_exists(*, email: str, box_root_slug: str, exclude_identity_id: int | None = None) -> bool:
    normalized_email = (email or '').strip().lower()
    if not normalized_email or not box_root_slug:
        return False
    queryset = StudentIdentity.objects.filter(
        email__iexact=normalized_email,
        box_root_slug=box_root_slug,
        status__in=[StudentIdentityStatus.PENDING, StudentIdentityStatus.ACTIVE],
    )
    if exclude_identity_id is not None:
        queryset = queryset.exclude(pk=exclude_identity_id)
    return queryset.exists()


class WorkoutPrescriptionForm(forms.Form):
    exercise_slug = forms.ChoiceField(choices=())
    percentage = forms.DecimalField(
        min_value=Decimal('40'),
        max_value=Decimal('100'),
        decimal_places=0,
        widget=forms.NumberInput(
            attrs={
                'min': '40',
                'max': '100',
                'step': '5',
                'inputmode': 'numeric',
                'data-ui': 'student-wod-percent',
            }
        ),
    )

    def __init__(self, *args, student=None, **kwargs):
        super().__init__(*args, **kwargs)
        choices = [
            (record.exercise_slug, record.exercise_label)
            for record in StudentExerciseMax.objects.filter(student=student).order_by('exercise_label')
        ] if student is not None else []
        self.fields['exercise_slug'].choices = choices
        self.fields['percentage'].initial = Decimal('70')

    def clean_percentage(self):
        percentage = Decimal(str(self.cleaned_data['percentage']))
        if percentage % 5 != 0:
            raise forms.ValidationError('Use um percentual de 5 em 5.')
        if percentage < 40 or percentage > 100:
            raise forms.ValidationError('Use um percentual entre 40% e 100%.')
        return percentage


class StudentExerciseMaxForm(forms.Form):
    exercise_label = forms.CharField(label='Movimento', max_length=120)
    one_rep_max_kg = forms.DecimalField(
        label='RM (kg)',
        min_value=Decimal('0.5'),
        max_value=Decimal('999'),
        decimal_places=1,
        widget=forms.NumberInput(
            attrs={
                'step': '0.5',
                'min': '0.5',
                'max': '999',
                'inputmode': 'decimal',
                'data-max-integer-digits': '3',
            }
        ),
    )

    def clean_exercise_label(self):
        return (self.cleaned_data.get('exercise_label') or '').strip()


class StudentExerciseMaxUpdateForm(forms.Form):
    one_rep_max_kg = forms.DecimalField(
        label='Novo RM (kg)',
        min_value=Decimal('0.5'),
        max_value=Decimal('999'),
        decimal_places=1,
        widget=forms.NumberInput(
            attrs={
                'step': '0.5',
                'min': '0.5',
                'max': '999',
                'inputmode': 'decimal',
                'data-max-integer-digits': '3',
            }
        ),
    )


class StudentOnboardingPlanField(forms.ModelChoiceField):
    """Mostra os detalhes que a pessoa precisa para comparar planos."""

    def label_from_instance(self, plan):
        price = number_format(plan.price, decimal_pos=2, use_l10n=True)
        billing_cycle = plan.get_billing_cycle_display().lower()
        return f'{plan.name} — R$ {price} · {billing_cycle} · {plan.sessions_per_week}x por semana'


class BaseStudentOnboardingForm(forms.Form):
    full_name = forms.CharField(label='Nome completo', max_length=150)
    phone = forms.CharField(label='WhatsApp', max_length=20)
    birth_date = LenientDateField(
        label='Data de nascimento',
        required=False,
        min_year=MIN_STUDENT_BIRTH_DATE.year,
        widget=forms.DateInput(format='%d/%m/%Y', attrs={'type': 'text'}),
    )
    selected_plan = StudentOnboardingPlanField(
        label='Plano',
        required=False,
        queryset=MembershipPlan.objects.none(),
        empty_label='Escolho depois',
    )

    def __init__(self, *args, student=None, identity=None, box_root_slug='', **kwargs):
        super().__init__(*args, **kwargs)
        self.student = student
        self.identity = identity
        self.box_root_slug = box_root_slug
        self.fields['selected_plan'].queryset = MembershipPlan.objects.filter(active=True).order_by('price', 'name')
        today = timezone.localdate()
        # +1: so' sanity-check de ano implausivel (ex.: digitar 9999), nao
        # "nao pode ser futura" -- essa checagem precisa e' clean_birth_date
        # (compara a data inteira, nao so' o ano). Com max_year=today.year,
        # qualquer data futura que cai no ano seguinte (comum nos ~2 meses
        # finais do ano) era rejeitada aqui, mascarando a mensagem correta.
        max_birth_year = today.year + 1
        birth_date_field = self.fields['birth_date']
        birth_date_field.max_year = max_birth_year
        birth_date_field.error_messages['max_year'] = (
            f'O ano da data de nascimento precisa ser no máximo {max_birth_year}.'
        )
        apply_text_input_attrs(
            self.fields['full_name'],
            placeholder='Ex.: Maria Souza',
            maxlength=150,
            autocomplete='name',
        )
        self.fields['full_name'].widget.attrs.update({
            'minlength': str(MIN_STUDENT_NAME_LENGTH),
            'autocapitalize': 'words',
        })
        self.fields['full_name'].help_text = 'Use o nome real que identifica você no box.'
        apply_phone_input_attrs(self.fields['phone'], placeholder='Ex.: 5511999999999')
        self.fields['phone'].help_text = 'Use seu número principal com DDD. Pode colar com espaços ou símbolos.'
        apply_date_input_attrs(
            self.fields['birth_date'],
            placeholder='dd/mm/aaaa',
            maxlength=10,
            pattern=r'\d{2}/\d{2}/\d{4}',
            min_year=MIN_STUDENT_BIRTH_DATE.year,
            max_year=max_birth_year,
        )
        self.fields['birth_date'].help_text = 'Opcional. Use dd/mm/aaaa; a data não pode ser futura.'
        self.fields['selected_plan'].widget.attrs.update({'autocomplete': 'off'})

    def clean_phone(self):
        raw_phone = (self.cleaned_data.get('phone') or '').strip()
        phone = normalize_phone_number(raw_phone)
        if not phone:
            raise forms.ValidationError('Informe um WhatsApp válido com DDD.')
        if len(phone) < MIN_STUDENT_PHONE_DIGITS or len(phone) > MAX_STUDENT_PHONE_DIGITS:
            raise forms.ValidationError('Informe um WhatsApp válido com DDD. Ex.: 5511999999999.')

        exclude_id = getattr(self.student, 'id', None)
        if exclude_id is None:
            # Link em massa (self.student ainda nao e conhecido nesta jornada): um
            # telefone que ja existe pode ser dela mesma — um lead que a recepcao
            # ja cadastrou, mas que nunca completou o login do app. Reaproveita
            # esse Student (ver find_claimable_lead_by_phone) em vez de bloquear;
            # so bloqueia se o Student encontrado ja tiver identidade de app.
            claimable = find_claimable_lead_by_phone(normalized_phone=phone, box_root_slug=self.box_root_slug)
            if claimable is not None:
                exclude_id = claimable.id

        if _student_phone_exists(normalized_phone=phone, exclude_student_id=exclude_id):
            raise forms.ValidationError(
                'Já existe um aluno cadastrado com este WhatsApp. '
                'Já é aluno? Peça o link de acesso na recepção do seu box.'
            )
        return phone

    def clean_full_name(self):
        full_name = ' '.join((self.cleaned_data.get('full_name') or '').split())
        if len(full_name) < MIN_STUDENT_NAME_LENGTH:
            raise forms.ValidationError('Informe um nome com pelo menos 5 caracteres.')
        if sum(character.isalpha() for character in full_name) < 2:
            raise forms.ValidationError('Informe um nome valido para continuar.')
        return full_name

    def clean_birth_date(self):
        birth_date = self.cleaned_data.get('birth_date')
        if birth_date is None:
            return birth_date
        if birth_date < MIN_STUDENT_BIRTH_DATE:
            raise forms.ValidationError('A data de nascimento precisa ser igual ou posterior a 01/01/1900.')
        if birth_date > timezone.localdate():
            raise forms.ValidationError('A data de nascimento não pode ser futura.')
        return birth_date


class MassInviteOnboardingForm(BaseStudentOnboardingForm):
    pass


class ImportedLeadOnboardingForm(BaseStudentOnboardingForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['full_name'].help_text = 'Já puxamos o nome do lead. Ajuste só se precisar.'
        self.fields['phone'].help_text = 'Já puxamos seu WhatsApp do box. Ajuste se estiver diferente.'
        if self.student is not None and self.student.birth_date:
            self.fields['birth_date'].help_text = (
                'Já puxamos essa data do cadastro do box. Se deixar em branco, ela será mantida; '
                'informe outra data para corrigir.'
            )


class StudentProfileEditForm(forms.ModelForm):
    email = forms.EmailField(label='E-mail', required=True)

    class Meta:
        model = Student
        fields = ['full_name', 'phone', 'email', 'birth_date']
        widgets = {
            'birth_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['birth_date'].input_formats = ['%Y-%m-%d']
        self.fields['full_name'].label = 'Nome completo'
        self.fields['phone'].label = 'WhatsApp'
        self.fields['full_name'].widget.attrs.update({'placeholder': 'Ex.: Maria Souza'})
        self.fields['phone'].widget.attrs.update({'placeholder': 'Ex.: 5511999999999'})
        self.fields['email'].widget.attrs.update({'placeholder': 'voce@exemplo.com'})

    def clean_email(self):
        return (self.cleaned_data.get('email') or '').strip().lower()


PARQ_ANSWER_CHOICES = (
    ('no', 'Nao'),
    ('yes', 'Sim'),
)


class StudentConsentForm(forms.Form):
    """PAR-Q em toggles Sim/Nao curtos (gate de entrada, Onda B).

    As perguntas nao sao fixas no form: vem de `questions` (lista imutavel de
    textos, resolvida pela view a partir da versao ATIVA do documento PAR-Q em
    student_identity.parq_questions). Isso evita que form e documento divirjam.
    `parq_version`/`waiver_version` carregam a versao LIDA na tela — a
    submissao grava essa versao, nunca a que estiver vigente no momento do
    submit (ver edge case de troca de versao no meio do preenchimento).
    """

    parq_version = forms.CharField(widget=forms.HiddenInput)
    waiver_version = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, questions=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.question_field_names = []
        for index, question_text in enumerate(questions, start=1):
            field_name = f'parq_{index}'
            self.fields[field_name] = forms.ChoiceField(
                label=question_text,
                choices=PARQ_ANSWER_CHOICES,
                widget=forms.RadioSelect,
                required=True,
                error_messages={'required': 'Responda esta pergunta para continuar.'},
            )
            self.question_field_names.append(field_name)

    def compute_parq_outcome(self):
        any_yes = any(
            self.cleaned_data.get(field_name) == 'yes' for field_name in self.question_field_names
        )
        return StudentParqOutcome.FLAGGED if any_yes else StudentParqOutcome.CLEAR
