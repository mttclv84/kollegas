"""Guida store, argomento P&C BP (23/12/2026): le valutazioni sono nella Full list GWU (dal 13/12) e chi è
da valutare sale in alto nella cornice "DA VALUTARE ENTRO" (14 giorni dall'apertura, solo indicativo).
Sostituisce solo la frase esatta: un testo già cambiato dall'Admin resta com'è."""
from django.db import migrations

VECCHIO = "Se hai il profilo **P&C BP**, nell'Area Riservata trovi **Valutazioni GWU** e lo **Storico GWU** del negozio scelto in alto."
NUOVO = ("Se hai il profilo **P&C BP**, nell'Area Riservata trovi la **Full list GWU** e le **Analytics GWU** del negozio scelto "
         "in alto. Quando si apre la valutazione di un'edizione, le persone da valutare salgono in cima alla Full list, in una "
         "cornice **DA VALUTARE ENTRO** con la data indicativa (14 giorni dall'apertura): premi **valuta** accanto al nome. "
         "Anche dopo quella data puoi ancora valutare, finché gli Area Manager non bloccano l'edizione.")


def aggiorna(apps, schema_editor):
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    for a in Argomento.objects.filter(profilo='store', contenuto__contains=VECCHIO):
        a.contenuto = a.contenuto.replace(VECCHIO, NUOVO)
        a.save(update_fields=['contenuto'])


class Migration(migrations.Migration):
    dependencies = [('guida', '0021_ehs_elearning_dati_iscrizione')]
    operations = [migrations.RunPython(aggiorna, migrations.RunPython.noop)]
