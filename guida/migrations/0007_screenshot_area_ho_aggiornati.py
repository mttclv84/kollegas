"""Nuovi screenshot per le guide Area e HO (30/11/2026): impaginazione senza il doppio margine
del menu e voci aggiornate (EHS Calendar & Aule, Guida).

Sostituisce l'immagine solo se l'argomento ha ancora quella iniziale (stesso nome di file,
eventualmente con il suffisso aggiunto dallo storage): un'immagine caricata dall'Admin resta."""
import re
from pathlib import Path

from django.db import migrations

CARTELLA = Path(__file__).resolve().parent.parent / 'contenuti_iniziali'

AGGIORNATI = [
    'menu', 'calendario', 'completamento', 'area_persone', 'dettaglio', 'ehs',
    'ho_menu', 'ho_nuova_formazione', 'ho_partecipanti', 'ho_catalogo', 'ho_dettaglio',
    'ho_account', 'ho_richieste', 'ho_ehs',
]


def file_iniziale(nome):
    """Il nome base dello screenshot iniziale da cui viene il file salvato, oppure None."""
    for base in AGGIORNATI:
        if re.fullmatch(rf'guida/{base}(_[A-Za-z0-9]{{7}})?\.png', nome or ''):
            return base
    return None


def aggiorna(apps, schema_editor):
    from django.core.files import File
    from django.core.files.storage import default_storage
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    for arg in Argomento.objects.filter(profilo__in=('area', 'ho')).exclude(immagine=''):
        base = file_iniziale(arg.immagine.name)
        if not base or not (CARTELLA / f'{base}.png').exists():
            continue
        vecchio = arg.immagine.name
        with open(CARTELLA / f'{base}.png', 'rb') as f:
            arg.immagine = default_storage.save(f'guida/{base}.png', File(f))
        arg.save(update_fields=['immagine'])
        if default_storage.exists(vecchio):
            default_storage.delete(vecchio)


class Migration(migrations.Migration):

    dependencies = [
        ('guida', '0006_guida_store_iniziale'),
    ]

    operations = [
        migrations.RunPython(aggiorna, migrations.RunPython.noop),
    ]
