"""Guide (17/12/2026): dati per gli attestati EHS chiesti all'iscrizione, visibili solo al fornitore."""
from django.db import migrations

AGGIUNTE = {
    ('store', "EHS: iscrivere le persone a un'aula"):
        "\n- Iscrivendo una persona si apre una finestra: inserisci **codice fiscale, data e luogo di nascita**, "
        "che servono per l'attestato. Li vede solo il fornitore dell'aula e vengono cancellati quando gli attestati "
        "sono caricati. Per chi era già iscritto compare **Dati attestato mancanti**: premi **Completa**.",
    ('fornitore', 'Seguire gli iscritti'):
        "\n- **🪪 Dati per gli attestati** (nella scheda dell'aula): codice fiscale, data e luogo di nascita degli iscritti, "
        "inseriti dal negozio. Li vedi solo tu; con **Copia per Excel** li porti nel tuo file. Si cancellano quando "
        "segni gli Attestati come caricati (o 45 giorni dopo la chiusura); quelli degli assenti alla chiusura.",
}
SEGNO = 'codice fiscale'


def aggiorna(apps, schema_editor):
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    for (profilo, titolo), testo in AGGIUNTE.items():
        for a in Argomento.objects.filter(profilo=profilo, titolo=titolo):
            if SEGNO not in a.contenuto:
                a.contenuto = a.contenuto.rstrip() + testo
                a.save(update_fields=['contenuto'])


class Migration(migrations.Migration):
    dependencies = [('guida', '0018_store_preavviso_ehs_5_giorni')]
    operations = [migrations.RunPython(aggiorna, migrations.RunPython.noop)]
