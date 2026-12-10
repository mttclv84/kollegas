"""Calendario del percorso GWU RA-TM (regole decise da People&Culture).

Si ragiona a mesi interi: il mese di inizio conta per intero, qualunque sia il giorno
(chi parte il 7 o il 16 gennaio ha gennaio come 1° mese).
- INT: 3 mesi, tutti di TM in training.
- EST: 6 mesi: 1°-3° fase RA, 4°-6° TM in training.
La nomina a TM di ruolo cade il 1° giorno del mese dopo l'ultimo; 40 giorni prima si chiede
l'esito ai negozi; il trasferimento nel negozio di destinazione va fatto entro
il 1° del mese dopo la nomina."""
import calendar
import datetime

MESI_PERCORSO = {'INT': 3, 'EST': 6}
MESI_FASE_RA = 3  # solo EST
GIORNI_PREAVVISO_FEEDBACK = 40
# Destinazioni degli Area Manager: il blocco (edizione + INT/EST) compare 60 giorni prima della
# nomina in sola lettura, si compila da 40 giorni prima, sparisce alla scadenza del trasferimento.
GIORNI_VISIBILITA_DESTINAZIONI = 60
GIORNI_APERTURA_DESTINAZIONI = 40


def primo_del_mese(data):
    return data.replace(day=1)


def ultimo_del_mese(anno, mese):
    return datetime.date(anno, mese, calendar.monthrange(anno, mese)[1])


def aggiungi_mesi(data, mesi):
    """Stesso giorno N mesi dopo; se quel mese è più corto vale il suo ultimo giorno."""
    totale = data.year * 12 + (data.month - 1) + mesi
    anno, mese = divmod(totale, 12)
    mese += 1
    return datetime.date(anno, mese, min(data.day, calendar.monthrange(anno, mese)[1]))


def fine_percorso(data_start, provenienza):
    """Data di nomina a TM di ruolo: il 1° giorno del mese dopo la fine del percorso
    (dopo il 3° mese per gli INT, dopo il 6° per gli EST). Regola dell'utente del 10/12/2026."""
    return aggiungi_mesi(primo_del_mese(data_start), MESI_PERCORSO.get(provenienza, 6))


def inizio_tm_training(data_start, provenienza):
    """Primo giorno da TM in training: subito per gli INT, dal 4° mese per gli EST."""
    if provenienza == 'INT':
        return data_start
    return aggiungi_mesi(primo_del_mese(data_start), MESI_FASE_RA)


def data_richiesta_feedback(data_nomina):
    return data_nomina - datetime.timedelta(days=GIORNI_PREAVVISO_FEEDBACK)


def scadenza_trasferimento(data_nomina):
    """Entro quando la persona deve essere nel negozio di destinazione: il 1° del mese dopo la nomina."""
    return aggiungi_mesi(primo_del_mese(data_nomina), 1)


def mese_del_percorso(data_start, oggi):
    """1 per il mese di inizio, 2 per il successivo… (0 prima dell'inizio)."""
    if oggi < data_start:
        return 0
    return (oggi.year - data_start.year) * 12 + oggi.month - data_start.month + 1


def mesi_tra(da, a):
    """Mesi interi compiuti tra due date (per la seniority)."""
    if not da or not a or a < da:
        return 0
    mesi = (a.year - da.year) * 12 + a.month - da.month
    return mesi - 1 if a.day < da.day else mesi


MESI_IN_ELENCO = 12


def data_ingresso_storico(data_start):
    """Dal 13° mese dall'inizio (mesi interi, come per il percorso) il nome passa nello Storico GWU.
    Es. start 7/01/2027 -> Storico dal 1/01/2028."""
    return aggiungi_mesi(primo_del_mese(data_start), MESI_IN_ELENCO)


def data_visibilita_destinazioni(data_nomina):
    return data_nomina - datetime.timedelta(days=GIORNI_VISIBILITA_DESTINAZIONI)


def data_apertura_destinazioni(data_nomina):
    return data_nomina - datetime.timedelta(days=GIORNI_APERTURA_DESTINAZIONI)


def mese_della_fase(provenienza, data_start, oggi):
    """Mese dentro la fase in corso, da 1 a 3: RA 1-3 (EST mesi 1-3), TMT 1-3 (EST mesi 4-6, INT mesi 1-3)."""
    mese = mese_del_percorso(data_start, oggi)
    if provenienza == 'EST' and mese > 3:
        mese -= 3
    return mese
