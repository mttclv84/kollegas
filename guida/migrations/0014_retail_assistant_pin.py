"""Guida: Retail Assistant, Disattivati per i negozi e PIN dell'Area Riservata (11/12/2026).
Aggiunge i capitoli solo se non ci sono già (l'Admin poi li modifica dall'app)."""
from django.db import migrations

PIN = """L'**Area Riservata** (Percorsi GWU, Destinazioni, Valutazioni, Analytics) è protetta da un **PIN personale di 6 cifre**.

1. La prima volta che entri ti viene chiesto di **creare il PIN**: scrivilo due volte. Evita cifre tutte uguali o in sequenza (111111, 123456).
2. Le volte successive scrivi il PIN e clicca **Entra**.

- La verifica vale **8 ore** su quel browser; dopo **30 minuti** senza usare l'Area Riservata il PIN viene richiesto di nuovo. Il resto del portale resta aperto.
- Dopo **5 PIN sbagliati** l'Area Riservata si blocca per **15 minuti**.
- **PIN dimenticato?** Clicca **Ho dimenticato il PIN**: la richiesta arriva all'Admin, che lo azzera. Al prossimo ingresso ne crei uno nuovo."""

ARGOMENTI = {
    'store': [
        ('Retail Assistant', """In **Gestione > Retail Assistant** trovi i Retail Assistant del negozio. Servono alla formazione EHS e alle iscrizioni (per esempio gli assessment): non entrano nel portale.

**La creazione e la disattivazione non richiedono l'approvazione dell'Admin: hanno effetto subito.**

- **➕ Aggiungi in batteria**: copia da Excel le colonne **Cognome** e **Nome** (e, se vuoi, una terza colonna **Mansione**, per esempio Stockroom o RA_STOCK) e incollale. Controlla l'anteprima (✅ da creare, ⚠️ già presenti, ❌ righe non valide) e clicca **Crea**.
- **Mansioni**: dal menu a tendina della riga scegli le mansioni e clicca **💾 Salva**. Puoi filtrare l'elenco per mansione.
- ✏️ corregge cognome e nome; **⇄ Trasferisci** sposta la persona in un altro negozio con tutta la sua formazione.
- **🗑️ Disattiva** per chi lascia il negozio: lo ritrovi in **Disattivati > RA disattivati**, dove puoi riattivarlo.

La formazione dei Retail Assistant si segue nel **Panel Formazione EHS**, scheda **% Completamento RA**; in **Persone e registro** e **Scadenze** scegli **Retail Assistant** in alto."""),
        ('Disattivati: account e Retail Assistant', """Nel menu **Disattivati** trovi:

- **Account disattivati**: i profili del negozio disattivati (sola consultazione);
- **RA disattivati**: i Retail Assistant disattivati del negozio, con **↩ Riattiva**.

Restano nello storico: formazione e iscrizioni non si perdono."""),
        ('P&C BP: Area Riservata e PIN', "Se hai il profilo **P&C BP**, nell'Area Riservata trovi **Valutazioni GWU** e lo **Storico GWU** del negozio scelto in alto.\n\n" + PIN),
    ],
    'area': [
        ('Area Riservata: Destinazioni GWU e PIN', "Nell'**Area Riservata** trovi **Destinazioni GWU**: per ogni edizione scegli il negozio di destinazione e poi clicca **🔒 Salva e blocca**.\n\n" + PIN),
    ],
    'ho': [
        ('Retail Assistant e Area Riservata', """**Retail Assistant**: nel **Panel Formazione EHS** la scheda **% Completamento RA** mostra la formazione dei Retail Assistant, separata da quella dei manager. In **Persone e registro** e **Scadenze** scegli **Retail Assistant** in alto.

Se l'Admin ti ha abilitato all'**Area Riservata**:

""" + PIN),
    ],
}


def crea(apps, schema_editor):
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    for profilo, voci in ARGOMENTI.items():
        ultimo = Argomento.objects.filter(profilo=profilo).order_by('-ordine').values_list('ordine', flat=True).first() or 0
        for titolo, testo in voci:
            if Argomento.objects.filter(profilo=profilo, titolo=titolo).exists():
                continue
            ultimo += 1
            Argomento.objects.create(profilo=profilo, titolo=titolo, contenuto=testo, ordine=ultimo)


def togli(apps, schema_editor):
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    for profilo, voci in ARGOMENTI.items():
        Argomento.objects.filter(profilo=profilo, titolo__in=[t for t, _ in voci]).delete()


class Migration(migrations.Migration):
    dependencies = [('guida', '0013_pc_un_solo_negozio')]
    operations = [migrations.RunPython(crea, togli)]
