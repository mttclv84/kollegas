"""Guida fornitore, feedback dei fornitori del 17/12/2026: dove diventa verde la V e simboli
descritti come appaiono nell'applicazione. Sostituisce solo le frasi esatte: se l'Admin le ha
già cambiate dalla pagina Guida, il suo testo resta."""
from pathlib import Path

from django.db import migrations

CARTELLA = Path(__file__).resolve().parent.parent / 'contenuti_iniziali'

SOSTITUZIONI = [
    ('La sezione si chiude e la V diventa verde:',
     'La sezione si chiude e la V accanto al tasto Presenze o Attestati diventa verde (nel riquadro '
     'Documenti della scheda dell\'aula e nella scheda Aule, sotto lo stato Completata):'),
    ("- **Pallino colorato** sull'aula nel Calendario: aula da chiudere.",
     "- **Pallino colorato** (un puntino tondo del colore dell'aula, a sinistra del nome) sull'aula nel Calendario: aula da chiudere."),
    ("- **Rettangolino nero** sull'aula nel Calendario: presenze già segnate.",
     "- **Rettangolino nero** (al posto del pallino) sull'aula nel Calendario: presenze già segnate."),
    ("- **V grigia / V verde** nella sezione documenti dell'aula: sezione aperta / completata.",
     "- **V grigia** (cerchio grigio chiaro) accanto a Presenze o Attestati: sezione aperta, caricamento in corso.\n"
     "- **V verde** (cerchio verde con la V bianca) accanto a Presenze o Attestati: sezione completata."),
]


def aggiorna(apps, schema_editor):
    from django.core.files import File
    from django.core.files.storage import default_storage
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    for a in Argomento.objects.filter(profilo='fornitore'):
        testo = a.contenuto
        for vecchio, nuovo in SOSTITUZIONI:
            testo = testo.replace(vecchio, nuovo)
        if testo != a.contenuto:
            a.contenuto = testo
            a.save(update_fields=['contenuto'])
        # Simboli: le icone come appaiono nell'applicazione (solo se l'argomento non ha già un'immagine).
        if a.titolo == 'Simboli e aiuto' and not a.immagine and (CARTELLA / 'fornitore_simboli.png').exists():
            with open(CARTELLA / 'fornitore_simboli.png', 'rb') as f:
                a.immagine = default_storage.save('guida/fornitore_simboli.png', File(f))
            a.save(update_fields=['immagine'])


class Migration(migrations.Migration):
    dependencies = [('guida', '0015_livello_sm')]
    operations = [migrations.RunPython(aggiorna, migrations.RunPython.noop)]
