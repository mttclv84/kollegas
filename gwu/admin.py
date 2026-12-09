from django.contrib import admin

from .models import PercorsoGWU


@admin.register(PercorsoGWU)
class PercorsoGWUAdmin(admin.ModelAdmin):
    list_display = ('cognome', 'nome', 'edizione', 'provenienza', 'data_start', 'data_nomina', 'esito_tm_training')
    search_fields = ('cognome', 'nome')
