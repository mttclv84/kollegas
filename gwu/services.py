"""Automatismi del percorso GWU RA-TM. Ognuno vale una volta sola per percorso (flag sul
modello) e lascia una traccia nel Percorso di crescita della persona (Development).

- Inizio percorso: ruolo "GWU RA-TM".
- Esito negativo (negativo, dimesso, interruzione, pdp): torna "Retail Assistant" dal 1° del mese
  successivo all'esito (downgrade_dal). Il profilo NON si disattiva.
- Nomina (1° giorno dopo il 3°/6° mese) con esito positivo: "Team Manager"
  ("Team Visual Manager" per i VM).
- Scadenza del trasferimento (1° del mese dopo la nomina): passa al negozio di destinazione.

Non c'è uno schedulatore: girano alla prima richiesta API del giorno (vedi ehs.middleware)
e subito dopo ogni modifica di un percorso."""
import logging

from django.db import transaction
from django.utils import timezone

from users.models import PercorsoCrescita, Role

from .models import ConfigurazioneGWU, PercorsoGWU

logger = logging.getLogger(__name__)

RUOLO_PERCORSO = 'GWU RA-TM'
RUOLO_USCITA = 'Retail Assistant'
RUOLO_NOMINA = {'TM': 'Team Manager', 'VM': 'Team Visual Manager'}


def _ruolo(nome):
    return Role.objects.get_or_create(nome=nome)[0]


def _traccia(utente, data, tipo, descrizione, autore=None):
    PercorsoCrescita.objects.create(
        user=utente, data=data, tipo_evento=tipo, descrizione=descrizione,
        ruolo_nome=utente.ruolo.nome if utente.ruolo_id else '',
        store_nome=utente.store.nome if utente.store_id else '', created_by=autore)


def _cambia_ruolo(utente, nome_ruolo, data, tipo, descrizione, autore):
    """True se il ruolo è cambiato (solo allora resta la traccia nel Percorso di crescita)."""
    ruolo = _ruolo(nome_ruolo)
    if utente.ruolo_id == ruolo.id:
        return False
    utente.ruolo = ruolo
    campi = ['ruolo', 'updated_at']
    # Chi torna Retail Assistant (profilo Base) torna tra gli RA "leggeri": pagina Retail Assistant,
    # non più Gestione Account (decisione 11/12/2026).
    if nome_ruolo == RUOLO_USCITA and utente.livello_accesso == 'base' and not utente.profilo_ra:
        utente.profilo_ra = True
        campi.append('profilo_ra')
    utente.save(update_fields=campi)
    _traccia(utente, data, tipo, descrizione, autore)
    return True


def comunicazione_inviata(percorso):
    from .models import ComunicazioneDestinazioni
    return ComunicazioneDestinazioni.objects.filter(data_nomina=percorso.data_nomina).exists()


def applica_automatismi(percorso, oggi=None, autore=None):
    """Esegue gli automatismi dovuti per un percorso. Restituisce le azioni fatte (testo)."""
    oggi = oggi or timezone.localdate()
    utente = percorso.utente
    # Circuito chiuso: dopo 12 mesi (Storico GWU) il percorso non tocca più l'account.
    if utente is None or percorso.in_storico(oggi):
        return []
    fatto, aggiornati = [], []
    etichetta = f'Percorso GWU RA-TM {percorso.edizione}'.strip()

    if not percorso.ruolo_inizio_applicato and percorso.data_start <= oggi and not percorso.esito_negativo \
            and oggi < percorso.data_nomina:
        if _cambia_ruolo(utente, RUOLO_PERCORSO, percorso.data_start, 'cambio_ruolo',
                         f'{etichetta}: inizio percorso ({percorso.get_provenienza_display()})', autore):
            fatto.append(f'ruolo {RUOLO_PERCORSO}')
        percorso.ruolo_inizio_applicato = True
        aggiornati.append('ruolo_inizio_applicato')
    elif not percorso.ruolo_inizio_applicato and (percorso.esito_negativo or oggi >= percorso.data_nomina):
        # Percorso già chiuso: il ruolo d'inizio non serve più.
        percorso.ruolo_inizio_applicato = True
        aggiornati.append('ruolo_inizio_applicato')

    if not percorso.esito_applicato:
        esito = percorso.esito_finale
        if esito and esito != 'positivo' and oggi < (percorso.downgrade_dal or oggi):
            pass  # esito negativo: il ritorno a Retail Assistant scatta dal 1° del mese successivo
        elif esito and esito != 'positivo':
            if _cambia_ruolo(utente, RUOLO_USCITA, oggi, 'cambio_ruolo',
                             f'{etichetta}: esito "{dict(PercorsoGWU.ESITO_CHOICES)[esito]}"', autore):
                fatto.append(f'ruolo {RUOLO_USCITA}')
            percorso.esito_applicato = True
            aggiornati.append('esito_applicato')
        elif esito == 'positivo' and oggi >= percorso.data_nomina:
            nome = RUOLO_NOMINA.get(percorso.ruolo_target, RUOLO_NOMINA['TM'])
            if _cambia_ruolo(utente, nome, percorso.data_nomina, 'promozione',
                             f'{etichetta}: nomina a {nome} di ruolo', autore):
                fatto.append(f'ruolo {nome}')
            percorso.esito_applicato = True
            aggiornati.append('esito_applicato')

    # Il trasferimento parte solo se l'Admin ha dato la conferma definitiva con COMUNICAZIONE
    # (decisione del 17/12/2026): senza, la persona resta nel suo negozio.
    if (not percorso.trasferimento_applicato and percorso.esito_finale == 'positivo'
            and percorso.store_destinazione_id and oggi >= percorso.scadenza_trasferimento
            and comunicazione_inviata(percorso)):
        if utente.store_id != percorso.store_destinazione_id:
            utente.store = percorso.store_destinazione
            utente.save(update_fields=['store', 'updated_at'])
            _traccia(utente, percorso.scadenza_trasferimento, 'trasferimento',
                     f'{etichetta}: trasferimento al negozio di destinazione', autore)
            fatto.append(f'negozio {percorso.store_destinazione.nome}')
        percorso.trasferimento_applicato = True
        aggiornati.append('trasferimento_applicato')

    if aggiornati:
        percorso.save(update_fields=aggiornati + ['updated_at'])
    return fatto


def percorsi_aperti():
    """Percorsi con almeno un automatismo ancora da fare."""
    from django.db.models import Q
    return (PercorsoGWU.objects.filter(utente__isnull=False)
            .filter(Q(ruolo_inizio_applicato=False) | Q(esito_applicato=False) | Q(trasferimento_applicato=False))
            .select_related('utente', 'utente__ruolo', 'utente__store', 'store_destinazione'))


def esegui_automatismi_giornalieri(oggi=None):
    oggi = oggi or timezone.localdate()
    ConfigurazioneGWU.get()
    vinto = (ConfigurazioneGWU.objects.filter(pk=1).exclude(ultimo_controllo_giornaliero=oggi)
             .update(ultimo_controllo_giornaliero=oggi))
    if not vinto:
        return None
    azioni = 0
    for percorso in percorsi_aperti():
        with transaction.atomic():
            azioni += len(applica_automatismi(percorso, oggi))
    logger.info('Automatismi GWU giornalieri: %s azioni', azioni)
    # Avvisi in campanella sull'apertura delle valutazioni (22/12/2026): mai bloccanti.
    try:
        from .avvisi import avvisa_finestre
        logger.info('Avvisi GWU: %s', avvisa_finestre(oggi))
    except Exception:
        logger.exception('Avvisi GWU giornalieri non riusciti')
    return azioni


def utenti_in_percorso_aperto(oggi=None):
    """Id degli account guidati da un percorso ancora aperto: l'aggiornamento dal vecchio portale
    non ne cambia ruolo e negozio e non li disattiva."""
    oggi = oggi or timezone.localdate()
    return {p.utente_id for p in PercorsoGWU.objects.filter(utente__isnull=False) if p.aperto(oggi)}


def attiva_se_in_percorso(percorso, oggi=None):
    """Chi è in un percorso aperto ha l'account attivo (chi è uscito resta com'è: non si
    disattiva mai in automatico). True se l'ha riattivato."""
    oggi = oggi or timezone.localdate()
    utente = percorso.utente
    if utente is None or utente.is_active or not percorso.aperto(oggi):
        return False
    utente.is_active = True
    utente.save(update_fields=['is_active', 'updated_at'])
    return True


def fasi_in_corso(oggi=None):
    """{id utente: 'ra' | 'tm_training'} per chi oggi è in percorso (per il segnale accanto al nome)."""
    oggi = oggi or timezone.localdate()
    risultato = {}
    qs = PercorsoGWU.objects.filter(utente__isnull=False, data_start__lte=oggi, data_nomina__gt=oggi)
    for p in qs.only('utente_id', 'data_start', 'data_nomina', 'provenienza', 'esito_ra', 'esito_tm_training'):
        fase = p.fase(oggi)
        if fase in ('ra', 'tm_training'):
            risultato[p.utente_id] = fase
    return risultato
