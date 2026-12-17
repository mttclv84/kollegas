"""Guida store (17/12/2026): sulle aule EHS una persona si toglie fino a 5 giorni lavorativi prima."""
from django.db import migrations

SOSTITUZIONI = [
    ('(3 giorni per le aule EHS)', '(5 giorni lavorativi per le aule EHS)'),
    ('- Puoi togliere una persona da solo fino a 3 giorni prima; dopo serve la richiesta di cancellazione.',
     '- Puoi togliere una persona da solo fino a 5 giorni lavorativi prima (lunedì-venerdì); dopo serve la richiesta di cancellazione.'),
]


def aggiorna(apps, schema_editor):
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    for a in Argomento.objects.filter(profilo__in=['store', 'pc', 'pcbp', 'storemgr']):
        testo = a.contenuto
        for vecchio, nuovo in SOSTITUZIONI:
            testo = testo.replace(vecchio, nuovo)
        if testo != a.contenuto:
            a.contenuto = testo
            a.save(update_fields=['contenuto'])


class Migration(migrations.Migration):
    dependencies = [('guida', '0017_fornitore_preavviso_5_giorni')]
    operations = [migrations.RunPython(aggiorna, migrations.RunPython.noop)]
