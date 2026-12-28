"""Consulta do aluno no schema do box vinculado à identidade."""

from __future__ import annotations


def _fetch_student_in_box_schema(*, student_id, box_id=None, box_root_slug: str = ''):
    """Sprint 2/4 compatibility shim — busca Student per-tenant a partir do
    schema correto.

    Models de identity (StudentIdentity, StudentAppInvitation,
    StudentBoxMembership, StudentTransfer) vivem em SHARED_APPS (public).
    Student vive em TENANT_APPS (box_xxx). A FK direta foi removida (era
    cross-schema fragil), entao acessar `obj.student` antes era um JOIN
    SQL ilegal. Esta funcao ativa o schema do box ANTES do lookup, evitando
    'relation boxcore_student does not exist' quando o caller esta em
    public (ex.: OAuth callback pre-auth).
    """
    if not student_id:
        return None
    from students.models import Student
    schema_name = ''
    if box_id:
        try:
            from control.models import Box
            schema_name = Box.objects.values_list('schema_name', flat=True).get(pk=box_id)
        except Exception:
            schema_name = ''
    if not schema_name and box_root_slug:
        # box_root_slug historicamente armazena o schema_name (ex.: 'box_test')
        schema_name = box_root_slug
    if not schema_name:
        # Sem info de box — tenta no schema corrente (degradacao aceitavel)
        try:
            return Student.objects.get(pk=student_id)
        except Student.DoesNotExist:
            return None
    try:
        from django_tenants.utils import schema_context
        with schema_context(schema_name):
            try:
                return Student.objects.get(pk=student_id)
            except Student.DoesNotExist:
                return None
    except Exception:
        return None
