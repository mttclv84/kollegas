"""Primo contenuto della guida per il profilo Store (poi l'Admin la modifica dall'app)."""
from pathlib import Path

from django.db import migrations

CARTELLA = Path(__file__).resolve().parent.parent / 'contenuti_iniziali'

ARGOMENTI = [
    ('Primo accesso e password', 'primo_accesso.png', """1. Entra con l'email del negozio e la password temporanea ricevuta.
2. Scegli una password personale (almeno 8 caratteri) e clicca **Salva password**.

La password temporanea vale fino al 24 dicembre 2026. L'occhio accanto al campo mostra per 1 secondo cosa hai scritto.

**Password dimenticata?** Nella pagina di login clicca **Richiedi reset password**: l'Admin ti invia una password temporanea. Per cambiarla in seguito usa l'icona 🔑 in basso nel menu."""),
    ('Il menu', 'store_menu.png', """Con il profilo Store gestisci la formazione delle persone del tuo negozio. I gruppi **EHS**, **Report** e **Gestione** si aprono cliccando sul titolo.

- **EHS**: le aule di sicurezza (EHS Calendar & Aule) e il Panel Formazione EHS.
- **Calendario** ed **Elenco Attività**: le formazioni a cui iscrivere le persone.
- **Report**: % Completamento, Iscrizioni, Dettaglio e Mapping.
- **Gestione Account**: le persone del negozio.
- **Guida**: queste istruzioni.
- **Assistenza**: per domande, problemi e suggerimenti.

Il pallino rosso accanto a una voce indica qualcosa da vedere."""),
    ('Iscrivere le persone a una formazione', 'store_partecipanti.png', """1. In **Calendario** (o in **Elenco Attività**) clicca la formazione e poi **Gestione Partecipanti**.
2. A destra, in **Da assegnare**, trovi le persone del tuo negozio: cerca il nome e clicca **+ Assegna**.
3. A sinistra, in **Iscritti**, vedi chi è già iscritto, anche dagli altri negozi.

I posti sono aperti a tutti i negozi fino a esaurimento. Le formazioni su più giornate sono un'unica iscrizione: la persona deve essere presente a tutte le giornate.

Le presenze le segnano Admin e HO dopo la formazione: non serve che tu faccia nulla."""),
    ('Togliere una persona da una formazione', 'store_iscrizioni.png', """- **Fino a 12 giorni prima** della formazione (3 giorni per le aule EHS) togli la persona da solo: 🗑️ in Gestione Partecipanti oppure **Disiscrivi** in **Report > Iscrizioni**.
- **Dopo**, clicca **⚠ Richiedi cancellazione** e scrivi la motivazione: la richiesta va a chi gestisce la formazione, che la approva o la rifiuta. Finché non risponde vedi **⏳ In attesa di cancellazione**.
- A formazione conclusa non si può più togliere nessuno.

In **Report > Iscrizioni** trovi tutte le iscrizioni del negozio, filtrabili per anno, mese e nome."""),
    ('Gestione Account', 'store_account.png', """L'elenco delle persone del tuo negozio. Filtra per ruolo, oppure spunta **Solo Long Absence**.

- ✏️ **Modifica**: puoi cambiare negozio, ruolo, commento del Mapping e Long Absence.
- 📁 **Docs**: carica e consulta i documenti della persona.
- **+ Richiedi Nuovo Profilo**: per una persona nuova compila i dati e clicca **Invia Richiesta**; il profilo è attivo quando l'Admin o l'HO lo approva.
- 🗑️ **Richiedi eliminazione**: per chi lascia il negozio; anche questa la approva l'Admin o l'HO.

Le richieste in attesa le vedi in cima alla pagina."""),
    ('Report: Completamento, Dettaglio e Mapping', 'store_completamento.png', """- **% Completamento**: quanto il negozio ha completato i percorsi obbligatori (GWU RA-TM e GWU TM-DM), con l'elenco delle persone e di cosa manca.
- **Dettaglio**: tutte le partecipazioni delle persone del negozio, con filtri ed **⬇ Export Excel**.
- **Mapping**: le persone del negozio per ruolo; il commento 💬 lo puoi modificare tu.

Le persone con **⚠ LA** sono in Long Absence e non contano nelle percentuali. Una formazione su più giornate conta solo se fatta per intero."""),
    ('EHS: richiedere un\'aula', 'store_richiesta_ehs.png', """Le aule di sicurezza (antincendio, primo soccorso, ecc.) le organizzi con il fornitore.

1. In **EHS > EHS Calendar & Aule** clicca **+ Nuova richiesta**.
2. Scegli il **Corso** e il **Fornitore**; se vuoi indica partecipanti previsti e una data da proporre.
3. Scrivi il **Contatto negozio** e clicca **Invia richiesta**.

Il fornitore propone una data: tu clicchi **✓ Accetta** oppure **Contro-proponi** un'altra data. Quando la data è confermata l'aula compare nel calendario e puoi iscrivere le persone. Nella scheda **Aule** segui lo stato di tutte le richieste del negozio."""),
    ('EHS: iscrivere le persone a un\'aula', 'store_ehs.png', """Nel calendario EHS le aule in verde sono aperte alle iscrizioni.

- Clicca l'aula e poi **Iscrivi persone**; oppure usa **🔎 Cerca una formazione** in alto per trovare le aule di un corso.
- Ogni aula ha un numero minimo e massimo di partecipanti: **sotto il minimo l'aula viene annullata in automatico**.
- Puoi togliere una persona da solo fino a 3 giorni prima; dopo serve la richiesta di cancellazione."""),
    ('Panel Formazione EHS', 'store_panel_ehs.png', """Qui vedi chi del negozio è in regola con la formazione obbligatoria di sicurezza.

- **Completamento**: una riga per persona e una colonna per corso. 🟢 valida, 🟡 in scadenza (45 giorni), 🔴 da fare o scaduta, 🔵 iscritta a un'aula.
- **Cosa deve fare chi**: i corsi richiesti per ogni ruolo.
- **Persone e registro**: lo storico di ogni persona; qui attivi le **mansioni** (es. EHS OPS) cliccandole.
- **Scadenze**: i corsi in scadenza da rinnovare.
- **Registri**: i documenti delle aule (presenze e attestati) caricati dal fornitore."""),
    ('Domande frequenti', None, """- **Una persona non compare tra i Da assegnare**: controlla in Gestione Account che sia nel tuo negozio e abbia un ruolo; se manca del tutto, richiedi il nuovo profilo.
- **Non riesco a togliere una persona**: mancano meno di 12 giorni (3 per l'EHS), usa **Richiedi cancellazione**.
- **La percentuale non torna**: le persone ⚠ LA sono escluse e un corso su più giornate conta solo se fatto per intero.
- **Serve altro?** Scrivi da **Assistenza**: scegli Aiuto e la sezione interessata, la richiesta arriva all'Admin."""),
]


def crea(apps, schema_editor):
    from django.core.files import File
    from django.core.files.storage import default_storage
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    if Argomento.objects.filter(profilo='store').exists():
        return
    for ordine, (titolo, file, testo) in enumerate(ARGOMENTI, start=1):
        immagine = None
        if file and (CARTELLA / file).exists():
            with open(CARTELLA / file, 'rb') as f:
                immagine = default_storage.save(f'guida/{file}', File(f))
        Argomento.objects.create(profilo='store', titolo=titolo, contenuto=testo, immagine=immagine, ordine=ordine)


class Migration(migrations.Migration):

    dependencies = [
        ('guida', '0005_guida_ho_permessi'),
    ]

    operations = [
        migrations.RunPython(crea, migrations.RunPython.noop),
    ]
