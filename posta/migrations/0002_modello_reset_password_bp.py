"""Modello email per i P&C BP (23/12/2026, chiesto dall'utente): la nuova regola del reset password dei
negozi. Si crea solo se non c'è già un modello con lo stesso nome (se l'Admin lo modifica o lo cancella, resta così)."""
from django.db import migrations

NOME = 'P&C BP – Reset password dei negozi'
OGGETTO = 'Kollegas – le richieste di nuova password dei tuoi negozi ora arrivano anche a te'
CORPO = """Ciao {nome},

da oggi, quando un profilo **Store** o **People&Culture** di uno dei negozi che segui chiede una nuova password dalla pagina di login di Kollegas, la richiesta arriva **anche a te**: puoi gestirla direttamente, senza aspettare l'Admin.

**Come funziona**
- Ti arriva un avviso nella **campanella** in alto in Kollegas: "Reset password richiesto", con il negozio e l'email del profilo.
- Apri **🔑 Richieste reset password** nel menu: vedi solo le richieste dei tuoi negozi.
- **Prima di procedere verifica con il negozio indicato**, ad esempio con una telefonata, che la richiesta sia partita davvero da loro.
- Clicca **Genera password**: la password temporanea compare **una sola volta**. Comunicala direttamente al negozio. Vale 5 giorni e al primo accesso va cambiata.
- Se la richiesta non è valida, clicca **Rifiuta**.

Quando il negozio invia la richiesta, Kollegas gli mostra un messaggio che lo invita ad avvisarti di controllare le notifiche. Per questo ti chiediamo di guardare la campanella con regolarità.

Trovi tutti i passaggi anche nella **Guida** di Kollegas, alla voce "P&C BP: reset password dei negozi".

Per qualsiasi dubbio scrivi a mcalvi@primark.it.

Grazie!"""


def crea(apps, schema_editor):
    Modello = apps.get_model('posta', 'ModelloEmail')
    if not Modello.objects.filter(nome=NOME).exists():
        Modello.objects.create(nome=NOME, oggetto=OGGETTO, corpo=CORPO)


class Migration(migrations.Migration):
    dependencies = [('posta', '0001_initial')]
    operations = [migrations.RunPython(crea, migrations.RunPython.noop)]
