"""Guide (17/12/2026): i dati per gli attestati li vedono anche Admin e Admin EHS, fino alla cancellazione."""
from django.db import migrations

SOSTITUZIONI = [
    ("Li vede solo il fornitore dell'aula e vengono cancellati",
     "Li vedono solo il fornitore dell'aula, l'Admin e l'Admin EHS, e vengono cancellati"),
    ('Li vedi solo tu; con **Copia per Excel**',
     "Oltre a te li vedono solo l'Admin e l'Admin EHS; con **Copia per Excel**"),
]


def aggiorna(apps, schema_editor):
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    for a in Argomento.objects.filter(contenuto__icontains='codice fiscale'):
        testo = a.contenuto
        for vecchio, nuovo in SOSTITUZIONI:
            testo = testo.replace(vecchio, nuovo)
        if testo != a.contenuto:
            a.contenuto = testo
            a.save(update_fields=['contenuto'])


class Migration(migrations.Migration):
    dependencies = [('guida', '0019_dati_attestato')]
    operations = [migrations.RunPython(aggiorna, migrations.RunPython.noop)]
