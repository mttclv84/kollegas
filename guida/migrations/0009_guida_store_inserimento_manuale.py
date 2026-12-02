"""Guida Store: nuovo argomento sull'inserimento manuale di una formazione EHS (02/12/2026),
subito dopo "Panel Formazione EHS". Se l'Admin ha già un argomento con lo stesso titolo
non fa nulla; se il Panel non c'è più, lo aggiunge in coda."""
from django.db import migrations

TITOLO = 'EHS: registrare una formazione già svolta'
TESTO = """Se una persona del negozio ha fatto una formazione EHS che in Kollegas non risulta (per esempio un'aula con un fornitore esterno), puoi chiedere di registrarla.

1. Apri **Panel Formazione EHS** e la scheda **Persone e registro**.
2. Sotto il nome della persona clicca **+ registra formazione**.
3. Scegli la **formazione** e la **data** in cui è stata svolta (non può essere futura).
4. Scrivi la **motivazione**, obbligatoria: per esempio dove è stata fatta e dove si trova l'attestato.
5. Premi **Invia richiesta**.

La richiesta va all'EHS Admin. Finché non la approva, sotto la persona vedi ⏳ **in attesa di approvazione**. Quando è approvata, la formazione entra nel registro e conta nel Panel e nelle percentuali. Se viene rifiutata, la vedi segnata in rosso: per chiarimenti scrivi da **Assistenza**."""


def aggiungi(apps, schema_editor):
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    store = Argomento.objects.filter(profilo='store')
    if not store.exists() or store.filter(titolo=TITOLO).exists():
        return
    panel = store.filter(titolo='Panel Formazione EHS').first()
    if panel:
        ordine = panel.ordine + 1
        for a in store.filter(ordine__gte=ordine):
            a.ordine += 1
            a.save(update_fields=['ordine'])
    else:
        ordine = max(store.values_list('ordine', flat=True)) + 1
    Argomento.objects.create(profilo='store', titolo=TITOLO, contenuto=TESTO, ordine=ordine)


def togli(apps, schema_editor):
    apps.get_model('guida', 'ArgomentoGuida').objects.filter(profilo='store', titolo=TITOLO).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('guida', '0008_guida_fornitore_iniziale'),
    ]

    operations = [
        migrations.RunPython(aggiungi, togli),
    ]
