"""Guida in app per il profilo Fornitore EHS (02/12/2026): sostituisce il pack in PDF, con i
testi già rivisti sul feedback dei fornitori. Poi l'Admin la modifica dall'app."""
from pathlib import Path

from django.db import migrations

CARTELLA = Path(__file__).resolve().parent.parent / 'contenuti_iniziali'

ARGOMENTI = [
    ('Il portale in un colpo d\'occhio', 'fornitore_portale.png', """Dopo l'accesso entri nel Calendario EHS: tutto quello che ti serve è qui.

- ① **EHS Calendar & Aule**: la tua pagina di lavoro.
- ② **Panel Formazione EHS**: i registri delle tue aule e i corsi richiesti per ruolo.
- ③ **Calendario / Aule**: le tue aule nel mese oppure in elenco, con lo stato.
- ④ **Cerca una formazione**: trova un'aula per corso o negozio.
- ⑤ **Precedente / Successivo**: cambia mese.
- ⑥ **Un'aula**: cliccala per aprire la sua scheda e lavorarci.
- ⑦ **+ Crea aula**: programma un'aula senza richiesta dello store.
- ⑧ **Legenda**: cosa significano i colori del calendario.
- ⑨ **Esci**. L'icona 🔑 accanto serve a cambiare la password.

**Kollegas non invia notifiche**: controlla la scheda **Aule** ogni giorno."""),
    ('Le scadenze', None, """- **4 giorni prima**: se gli iscritti sono sotto il minimo arriva un avviso; dopo 24 ore l'aula viene annullata (solo in presenza).
- **3 giorni prima**: ultimo giorno per annullare l'aula. Le iscrizioni le gestisce lo store.
- **Il giorno dell'aula o il giorno dopo**: segni presenti e assenti e chiudi l'aula. È il termine ultimo per le presenze.
- **Entro 45 giorni dalla chiusura**: carichi il registro presenze firmato e gli attestati. Questo termine vale solo per i documenti, non per le presenze."""),
    ('Rispondere a una richiesta', 'fornitore_risposta.png', """Apri la richiesta dalla scheda **Aule**.

- ① **Contatto negozio**: nome e telefono della persona dello store da chiamare per accordarvi.
- ② **Data**: se lasci quella chiesta dallo store, l'aula è confermata subito.
- ③ **Docente**: nome e telefono del docente oppure dell'ente di formazione.
- ④ **Partecipanti**: minimo e massimo li decidi tu per ogni aula, in base al corso. In presenza il minimo è almeno 3.
- ⑤ **Modalità**: in presenza oppure online (con il link alla call).
- ⑥ **✓ Conferma data**: l'aula è confermata e va in calendario."""),
    ('Proporre un\'altra data', 'fornitore_proposta.png', """1. ① Cambia data o ora.
2. ② Premi **Invia proposta**.

L'aula passa a **Data proposta**. Kollegas non invia notifiche: controlla lo stato in **Aule** o sul Calendario.

- **Confermata**: lo store ha accettato, l'aula è in calendario.
- **Contro-proposta**: lo store chiede un'altra data. Apri l'aula e accettala, oppure proponine un'altra."""),
    ('Non sei disponibile', 'fornitore_non_disponibile.png', """1. ① Premi **Non disponibile**.
2. ② Scrivi il motivo, se vuoi (è facoltativo).
3. ③ Premi **Conferma non disponibilità**.

La richiesta torna allo store, che sceglie un altro fornitore."""),
    ('Creare un\'aula', 'fornitore_crea_aula.png', """Dal Calendario premi **+ Crea aula** (oppure clicca un giorno futuro).

- ① **Corso** e ② **Negozio**.
- ③ **Data e ora** di inizio.
- ④ **Docente**: nome e telefono del docente oppure dell'ente di formazione.
- ⑤ **Partecipanti**: minimo e massimo li inserisci tu ogni volta, in base al corso.
- ⑥ **Modalità**: per l'online il link alla call va nel suo campo, che compare quando scegli Online.
- ⑦ **Note**: la sede dell'aula in presenza (in store o presso di voi) e ogni altra indicazione utile.

Confermi e l'aula è subito in calendario, senza passare da una richiesta dello store. Per questo **accordati prima con lo store**, al telefono o via email: Kollegas non ha una chat."""),
    ('Seguire gli iscritti', 'fornitore_iscritti.png', """Apri l'aula dal Calendario o da **Aule**.

- ① **Partecipanti iscritti**: quanti sono e l'elenco. Il numero in rosso indica che sono sotto il minimo (in presenza almeno 3; online nessun minimo).
- Le iscrizioni le gestisce lo store: per togliere una persona chiedilo allo store.
- ② **Annulla sessione**: puoi annullare l'aula solo fino a 3 giorni prima."""),
    ('Chiudere l\'aula', 'fornitore_chiusura.png', """Il giorno dell'aula o al massimo il giorno dopo:

1. ① Apri l'aula e premi **Aula Completata**.
2. ② Per ogni persona segna presente (✓) o assente (✕).
3. ③ Premi **Chiudi aula**.

Dopo, le presenze non si modificano più. Il motivo dell'assenza non ti è richiesto.

Il registro presenze firmato e gli attestati non si caricano qui: li carichi dopo, entro 45 giorni (vedi **Caricare i documenti**)."""),
    ('Caricare i documenti', 'fornitore_documenti.png', """Le presenze le hai già segnate chiudendo l'aula. Qui carichi i documenti, **entro 45 giorni dalla chiusura**:

- Sezione **Presenze**: il registro presenze firmato.
- Sezione **Attestati**: gli attestati dei presenti.

1. ① Apri la sezione dalla scheda dell'aula.
2. ② Scegli i file e premi **Carica**. Puoi caricarne più di uno insieme.
3. ③ Con ✕ togli un file caricato per errore.
4. ④ Premi **✓ Ho caricato tutto**.

Usa il PDF: per gli attestati va bene un PDF per persona oppure un unico PDF con tutti. Evita i file ZIP, che non si possono aprire in Kollegas.

**Attenzione: "Ho caricato tutto" è definitivo.** La sezione si chiude e la V diventa verde: dopo non puoi aggiungere né togliere file. Per una correzione scrivi all'Admin EHS, che può riaprire la sezione."""),
    ('Consultare i registri', 'fornitore_registri.png', """In **Panel Formazione EHS** premi ① **Registri**: trovi tutte le tue aule completate.

- ② Per ogni aula vedi corso, negozio, data, presenti e lo stato dei documenti (registro presenze e attestati).
- ③ Con 👁 apri i documenti caricati."""),
    ('Simboli e aiuto', None, """- **Pallino colorato** sull'aula nel Calendario: aula da chiudere.
- **Rettangolino nero** sull'aula nel Calendario: presenze già segnate.
- **V grigia / V verde** nella sezione documenti dell'aula: sezione aperta / completata.
- **⚠️** nei Registri: file da ricaricare.
- **ARK** (in grigio) nei Registri: documenti già scaricati e conservati nell'archivio aziendale.

**Serve aiuto?** Presenze da correggere, sezione da riaprire, termine scaduto: scrivi all'**Admin EHS**, Vittorio Spampinato (vspampinato@primark.it). Per domande sul portale puoi usare anche **Assistenza** nel menu."""),
]


def crea(apps, schema_editor):
    from django.core.files import File
    from django.core.files.storage import default_storage
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    if Argomento.objects.filter(profilo='fornitore').exists():
        return
    for ordine, (titolo, file, testo) in enumerate(ARGOMENTI, start=1):
        immagine = None
        if file and (CARTELLA / file).exists():
            with open(CARTELLA / file, 'rb') as f:
                immagine = default_storage.save(f'guida/{file}', File(f))
        Argomento.objects.create(profilo='fornitore', titolo=titolo, contenuto=testo, immagine=immagine, ordine=ordine)


class Migration(migrations.Migration):

    dependencies = [
        ('guida', '0007_screenshot_area_ho_aggiornati'),
    ]

    operations = [
        migrations.RunPython(crea, migrations.RunPython.noop),
    ]
