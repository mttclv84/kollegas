"""Guida store (23/12/2026): il P&C BP gestisce il reset password dei profili Store e P&C dei suoi negozi.
Nuovo argomento per il BP e frase aggiornata in "Primo accesso e password". Un testo già cambiato dall'Admin resta com'è."""
from django.db import migrations

TITOLO = 'P&C BP: reset password dei negozi'
TESTO = """Se hai il profilo **P&C BP**, le richieste di nuova password dei profili **Store** e **People&Culture** dei tuoi negozi arrivano anche a te.

1. Quando un negozio chiede il reset dalla pagina di login, ti arriva un avviso nella **campanella** in alto: "Reset password richiesto", con il negozio e l'email del profilo.
2. Apri **🔑 Richieste reset password** nel menu (il pallino indica quante sono in attesa). Vedi solo le richieste dei negozi che segui.
3. Prima di procedere verifica che la richiesta arrivi davvero dal negozio (ad esempio con una telefonata).
4. Clicca **Genera password**: compare la password temporanea, **solo questa volta**. Copiala e comunicala direttamente al negozio. Vale 5 giorni e al primo accesso va cambiata.
5. Se la richiesta non è valida clicca **Rifiuta**.

Quando la richiesta è gestita (da te o dall'Admin) l'avviso nella campanella si spegne. Il negozio, dopo la richiesta, vede il messaggio che lo invita ad avvisarti di guardare le notifiche.

Le richieste dei negozi senza P&C BP e quelle degli altri profili le gestisce l'Admin."""

VECCHIO = ("**Password dimenticata?** Nella pagina di login clicca **Richiedi reset password**: l'Admin ti invia una "
           "password temporanea.")
NUOVO = ("**Password dimenticata?** Nella pagina di login clicca **Richiedi reset password**. Se il tuo negozio ha uno "
         "**Store P&C BP**, la richiesta arriva a lui: avvisalo di guardare le notifiche del suo account Kollegas. "
         "Altrimenti arriva all'Admin. In entrambi i casi ricevi una password temporanea.")


def aggiorna(apps, schema_editor):
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    if not Argomento.objects.filter(profilo='store', titolo=TITOLO).exists():
        ultimo = Argomento.objects.filter(profilo='store').order_by('-ordine').values_list('ordine', flat=True).first() or 0
        Argomento.objects.create(profilo='store', titolo=TITOLO, contenuto=TESTO, ordine=ultimo + 1)
    for a in Argomento.objects.filter(profilo='store', contenuto__contains=VECCHIO):
        a.contenuto = a.contenuto.replace(VECCHIO, NUOVO)
        a.save(update_fields=['contenuto'])


class Migration(migrations.Migration):
    dependencies = [('guida', '0022_bp_full_list_da_valutare')]
    operations = [migrations.RunPython(aggiorna, migrations.RunPython.noop)]
