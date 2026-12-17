"""Guida fornitore (17/12/2026): l'aula si annulla fino a 5 giorni lavorativi prima (prima 3 giorni).
Sostituisce solo le frasi esatte: un testo già cambiato dall'Admin resta com'è."""
from django.db import migrations

SOSTITUZIONI = [
    ("- **4 giorni prima**: se gli iscritti sono sotto il minimo arriva un avviso; dopo 24 ore l'aula viene annullata (solo in presenza).\n"
     "- **3 giorni prima**: ultimo giorno per annullare l'aula. Le iscrizioni le gestisce lo store.",
     "- **5 giorni lavorativi prima** (lunedì-venerdì): ultimo giorno per annullare l'aula. Le iscrizioni le gestisce lo store.\n"
     "- **4 giorni prima**: se gli iscritti sono sotto il minimo arriva un avviso; dopo 24 ore l'aula viene annullata (solo in presenza)."),
    ("- ② **Annulla sessione**: puoi annullare l'aula solo fino a 3 giorni prima.",
     "- ② **Annulla sessione**: puoi annullare l'aula solo fino a 5 giorni lavorativi prima (lunedì-venerdì). "
     "Passando sul tasto vedi l'ultimo giorno utile."),
]


def aggiorna(apps, schema_editor):
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    for a in Argomento.objects.filter(profilo='fornitore'):
        testo = a.contenuto
        for vecchio, nuovo in SOSTITUZIONI:
            testo = testo.replace(vecchio, nuovo)
        if testo != a.contenuto:
            a.contenuto = testo
            a.save(update_fields=['contenuto'])


class Migration(migrations.Migration):
    dependencies = [('guida', '0016_fornitore_feedback_dicembre')]
    operations = [migrations.RunPython(aggiorna, migrations.RunPython.noop)]
