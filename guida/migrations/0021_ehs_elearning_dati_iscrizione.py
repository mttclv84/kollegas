"""Guide fornitore e store (22/12/2026): modalità E-learning (chiusura entro 60 giorni) e dati per
l'iscrizione diversi per modalità, scaricabili in CSV o Excel. Sostituisce solo le frasi esatte: un
testo già cambiato dall'Admin dalla pagina Guida resta com'è."""
from django.db import migrations

SOSTITUZIONI = {
    'fornitore': [
        ("- **Il giorno dell'aula o il giorno dopo**: segni presenti e assenti e chiudi l'aula. È il termine ultimo per le presenze.",
         "- **Il giorno dell'aula o il giorno dopo**: segni presenti e assenti e chiudi l'aula. È il termine ultimo per le presenze.\n"
         "- **E-learning: entro 60 giorni dalla data dell'aula** segni presenti e assenti e chiudi l'aula."),
        ("- ⑤ **Modalità**: in presenza oppure online (con il link alla call).",
         "- ⑤ **Modalità**: in presenza, online (con il link alla call) oppure e-learning (nessun minimo di partecipanti, "
         "chiusura entro 60 giorni)."),
        ("- ⑥ **Modalità**: per l'online il link alla call va nel suo campo, che compare quando scegli Online.",
         "- ⑥ **Modalità**: in presenza, online o e-learning. Per l'online il link alla call va nel suo campo, che compare "
         "quando scegli Online."),
        ("(in presenza almeno 3; online nessun minimo).", "(in presenza almeno 3; online ed e-learning nessun minimo)."),
        ("- **🪪 Dati per gli attestati** (nella scheda dell'aula): codice fiscale, data e luogo di nascita degli iscritti, "
         "inseriti dal negozio. Oltre a te li vedono solo l'Admin e l'Admin EHS; con **Copia per Excel** li porti nel tuo file.",
         "- **🪪 Dati degli iscritti** (nella scheda dell'aula), inseriti dal negozio all'iscrizione. In presenza e online: "
         "Società, Nome, Cognome, Sesso, Data di nascita, Comune di nascita, Sigla provincia di nascita, Codice fiscale, Ruolo. "
         "E-learning: Nome, Cognome, Email, Mansione, Codice ATECO, Società. Oltre a te li vedono solo l'Admin e l'Admin EHS; "
         "li scarichi con **⬇ Excel** o **⬇ CSV** (o **📋 Copia**)."),
        ("Il giorno dell'aula o al massimo il giorno dopo:\n",
         "Il giorno dell'aula o al massimo il giorno dopo (e-learning: entro 60 giorni dalla data dell'aula):\n"),
    ],
    'store': [
        ("- Iscrivendo una persona si apre una finestra: inserisci **codice fiscale, data e luogo di nascita**, che servono "
         "per l'attestato. Li vedono solo il fornitore dell'aula, l'Admin e l'Admin EHS, e vengono cancellati quando gli "
         "attestati sono caricati. Per chi era già iscritto compare **Dati attestato mancanti**: premi **Completa**.",
         "- Iscrivendo una persona si apre una finestra per completare l'iscrizione. **In presenza e online** scrivi il "
         "**codice fiscale**: sesso, data, comune e provincia di nascita compaiono da soli (comune e provincia si possono "
         "correggere; per chi è nato all'estero scrivi lo Stato). **E-learning**: scrivi l'**email** della persona. Nome, "
         "cognome, ruolo e mansione li prende Kollegas dal profilo. I dati li vedono solo il fornitore dell'aula, l'Admin e "
         "l'Admin EHS, e vengono cancellati quando gli attestati sono caricati. Se mancano compare **Dati iscrizione "
         "mancanti**: premi **Completa**."),
    ],
}


def aggiorna(apps, schema_editor):
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    for profilo, sostituzioni in SOSTITUZIONI.items():
        for a in Argomento.objects.filter(profilo=profilo):
            testo = a.contenuto
            for vecchio, nuovo in sostituzioni:
                if nuovo not in testo:
                    testo = testo.replace(vecchio, nuovo)
            if testo != a.contenuto:
                a.contenuto = testo
                a.save(update_fields=['contenuto'])


class Migration(migrations.Migration):
    dependencies = [('guida', '0020_dati_attestato_admin')]
    operations = [migrations.RunPython(aggiorna, migrations.RunPython.noop)]
