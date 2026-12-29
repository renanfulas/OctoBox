from django.contrib import admin
from django.utils.html import format_html

from knowledge.models import MuscleWikiExercise, WodMovementLearnedAlias


@admin.register(WodMovementLearnedAlias)
class WodMovementLearnedAliasAdmin(admin.ModelAdmin):
    list_display = ('raw_text_sample', 'movement_slug', 'hit_count', 'last_seen_at')
    search_fields = ('raw_text_sample', 'raw_text_normalized', 'movement_slug')
    ordering = ('-hit_count',)


@admin.register(MuscleWikiExercise)
class MuscleWikiExerciseAdmin(admin.ModelAdmin):
    """Leitura do catalogo semeado por `scrape_musclewiki_catalog` — nunca editado
    a mao aqui (rodar o comando de novo e o jeito de atualizar/corrigir)."""

    list_display = ('name', 'slug', 'muscle_groups_display', 'reference_link', 'last_scraped_at')
    search_fields = ('name', 'name_alternative', 'slug')
    ordering = ('name',)
    readonly_fields = [field.name for field in MuscleWikiExercise._meta.fields]

    @admin.display(description='Grupos musculares')
    def muscle_groups_display(self, obj):
        return ', '.join(obj.muscle_groups or [])

    @admin.display(description='MuscleWiki')
    def reference_link(self, obj):
        return format_html('<a href="{}" target="_blank" rel="noopener">abrir</a>', obj.url)

    def has_add_permission(self, request):
        return False
