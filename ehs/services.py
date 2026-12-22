import logging
from datetime import timedelta

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from users.negozio import LIVELLI_ACCOUNT_SERVIZIO, negozio_attivo, negozio_attivo_id, opera_per_negozio

from .models import EHSSessioneLog

logger = logging.getLogger(__name__)

RUOLI_FORNITORE = ('fornitore', 'admin', 'admin_ehs', 'ho')
RUOLI_STORE = ('store', 'pc', 'pcbp', 'storemgr', 'admin', 'admin_ehs', 'ho')
RUOLI_ADMIN = ('admin', 'admin_ehs', 'ho')
# Solo l'EHS Admin (e l'Admin generale) decide sulle richieste eccezionali.
RUOLI_APPROVAZIONE_ECCEZIONI = ('admin', 'admin_ehs')

# Store e fornitore possono cancellare iscritti o l'intera formazione confermata solo
# fino a questo numero di giorni prima della data; dopo resta possibile solo all'Admin.
# Preavviso EHS (17/12/2026): annullare l'aula e togliere un iscritto si può fino a 5 giorni
# lavorativi prima (lunedì-venerdì; le festività non sono contate). Prima erano 3 giorni.
GIORNI_LAVORATIVI_ANNULLAMENTO_AULA = 5
GIORNI_LIMITE_CANCELLAZIONE = GIORNI_LAVORATIVI_ANNULLAMENTO_AULA
# Finestra del pannello "Alert scadenze" e del popup di scadenza per lo store.
GIORNI_ALERT_SCADENZA = 45
# Un'aula non parte mai con meno di PARTECIPANTI_MINIMI iscritti: GIORNI_AVVISO_MINIMO
# giorni prima della data store, fornitore ed EHS Admin ricevono l'avviso, e se il
# giorno dopo il minimo non è ancora raggiunto l'aula viene annullata in automatico.
PARTECIPANTI_MINIMI = 3
GIORNI_AVVISO_MINIMO = 4
# Chi ha una formazione ancora valida può rifarla solo negli ultimi N giorni prima della scadenza.
GIORNI_RINNOVO_ANTICIPATO = 120
# Dopo la chiusura dell'aula il fornitore ha questo numero di giorni per caricare i
# documenti delle sezioni Presenze e Attestati.
GIORNI_CARICAMENTO_DOCUMENTI = 45
SEZIONI_DOCUMENTI = ('presenze', 'attestati')
# "Aula completata" (presenti/assenti): il fornitore la chiude il giorno dell'aula o
# entro questo numero di giorni dopo. Admin e Admin EHS intervengono senza limiti
# (chiusura in qualunque giorno, presenze modificabili anche dopo, partecipanti
# aggiunti o tolti anche ad aula completata).
GIORNI_CHIUSURA_DOPO_AULA = 1
# E-learning (22/12/2026): il fornitore chiude l'aula entro 60 giorni dalla data.
GIORNI_CHIUSURA_ELEARNING = 60
MODALITA = ('PRESENZA', 'ONLINE', 'ELEARNING')
# Modalità senza minimo di partecipanti (nessun avviso, nessun annullamento automatico).
MODALITA_SENZA_MINIMO = ('ONLINE', 'ELEARNING')
RUOLI_SENZA_LIMITI = ('admin', 'admin_ehs')


def senza_limiti(utente):
    return getattr(utente, 'livello_accesso', None) in RUOLI_SENZA_LIMITI


def giorno_aula(sessione):
    """Giorno di svolgimento dell'aula (data confermata, in ora locale)."""
    return timezone.localtime(sessione.data_confermata).date() if sessione.data_confermata else None


def chiusura_consentita(sessione, utente):
    """Il fornitore (e HO) chiude l'aula dal giorno di svolgimento fino al giorno
    successivo (e-learning: fino a 60 giorni dopo); Admin e Admin EHS in qualunque momento."""
    if senza_limiti(utente):
        return True
    giorno = giorno_aula(sessione)
    if giorno is None:
        return False
    return giorno <= timezone.localdate() <= giorno + timedelta(days=giorni_chiusura(sessione))


def giorni_chiusura(sessione):
    return GIORNI_CHIUSURA_ELEARNING if sessione.modalita == 'ELEARNING' else GIORNI_CHIUSURA_DOPO_AULA


class TransizioneNonValida(Exception):
    """Azione richiesta da uno stato o un ruolo non ammessi dalla macchina a stati EHS."""


def _log(sessione, stato_precedente, stato_nuovo, utente, nota=''):
    EHSSessioneLog.objects.create(
        sessione=sessione, stato_precedente=stato_precedente, stato_nuovo=stato_nuovo,
        utente=utente, nota=nota,
    )


def _valida_mezzora(dt, campo='data'):
    """Gli orari EHS sono sempre a 00 o 30 minuti, per calcolare ore intere o mezz'ore."""
    if dt is not None and dt.minute not in (0, 30):
        raise TransizioneNonValida(f'{campo}: l\'orario deve essere in punto o e mezza (es. 14:00 o 14:30).')


def _nome_fornitore(fornitore):
    return fornitore.fornitore_ragione_sociale or fornitore.nome_completo


# --- Email -------------------------------------------------------------------

def _url_app():
    return getattr(settings, 'FRONTEND_URL', '').rstrip('/')


def _invia_email(destinatari, oggetto, corpo, allegati=None):
    """Alert email di sistema: invito a controllare la sezione EHS sull'app. Inviata
    dopo il commit della transazione e mai bloccante — se l'SMTP non è configurato o
    fallisce, l'azione in app resta valida e l'errore viene solo loggato.
    Nessun invio finché EHS_EMAIL_ATTIVE è disattivato (vedi settings)."""
    if not getattr(settings, 'EHS_EMAIL_ATTIVE', False):
        return
    destinatari = [d for d in dict.fromkeys(destinatari or []) if d]
    if not destinatari:
        return
    url = _url_app()
    if url:
        corpo = f'{corpo}\n\nAccedi a Kollegas per i dettagli: {url}/ehs'
    corpo = f'{corpo}\n\n— Messaggio automatico Kollegas EHS, non rispondere a questa email.'

    def _send():
        try:
            email = EmailMessage(subject=f'[Kollegas EHS] {oggetto}', body=corpo, to=destinatari)
            for nome, contenuto in allegati or []:
                email.attach(nome, contenuto)
            email.send(fail_silently=False)
        except Exception:
            logger.exception('Invio email EHS fallito (%s) a %s', oggetto, destinatari)

    transaction.on_commit(_send)


def _email_fornitore(sessione):
    return [sessione.fornitore.email] if sessione.fornitore_id and sessione.fornitore.email else []


def _email_store(sessione):
    return [sessione.negozio.email_store] if sessione.negozio.email_store else []


def _email_admin_ehs():
    from django.contrib.auth import get_user_model
    User = get_user_model()
    return list(User.objects.filter(livello_accesso='admin_ehs', is_active=True)
                .exclude(email='').values_list('email', flat=True))


def _descrizione(sessione):
    return f'{sessione.corso.nome} — {sessione.negozio}'


def _fmt(dt):
    return timezone.localtime(dt).strftime('%d/%m/%Y %H:%M') if dt else '—'


# --- Perimetro fornitori (offerte corso) --------------------------------------

def fornitori_idonei(corso, negozio):
    """Fornitori attivi che erogano il corso per questo negozio (offerta valida per
    tutti i negozi o che include esplicitamente il negozio)."""
    from django.contrib.auth import get_user_model
    User = get_user_model()
    return User.objects.filter(
        Q(ehs_offerte__tutti_negozi=True) | Q(ehs_offerte__negozi=negozio),
        ehs_offerte__corso=corso, livello_accesso='fornitore', is_active=True,
    ).distinct().order_by('fornitore_ragione_sociale')


def fornitore_secondario(corso, fornitore):
    return corso.offerte.filter(fornitore=fornitore, secondario=True).exists()


def _richiede_validazione_secondario(utente, corso, fornitore):
    # L'EHS Admin e l'Admin non devono validare le proprie scelte.
    return utente.livello_accesso not in RUOLI_APPROVAZIONE_ECCEZIONI and fornitore_secondario(corso, fornitore)


def fornitori_eccezionali(corso, negozio):
    """Fornitori attivi che erogano il corso ma NON per questo negozio: richiedibili
    solo con una richiesta eccezionale da approvare dall'EHS Admin."""
    from django.contrib.auth import get_user_model
    User = get_user_model()
    idonei = fornitori_idonei(corso, negozio).values_list('pk', flat=True)
    return (User.objects.filter(ehs_offerte__corso=corso, livello_accesso='fornitore', is_active=True)
            .exclude(pk__in=list(idonei)).distinct().order_by('fornitore_ragione_sociale'))


# --- Creazione richiesta e assegnazione fornitore ----------------------------

def crea_richiesta(store_user, corso, negozio, contatto_negozio_nome, contatto_negozio_telefono,
                    note='', fornitore=None, partecipanti_previsti=None, data_suggerita_store=None,
                    modalita='PRESENZA', eccezionale=False, motivazione_eccezione=''):
    if store_user.livello_accesso not in RUOLI_STORE:
        raise TransizioneNonValida('Solo uno Store (o Admin/HO) può creare una richiesta EHS.')
    if modalita not in MODALITA:
        raise TransizioneNonValida('Modalità non valida.')
    _valida_mezzora(data_suggerita_store, 'Data suggerita')

    idonei = list(fornitori_idonei(corso, negozio))
    if eccezionale:
        if fornitore is None:
            raise TransizioneNonValida('Seleziona il fornitore per la richiesta eccezionale.')
        if not motivazione_eccezione.strip():
            raise TransizioneNonValida('La motivazione è obbligatoria per una richiesta eccezionale.')
        if not fornitori_eccezionali(corso, negozio).filter(pk=fornitore.pk).exists():
            raise TransizioneNonValida('Il fornitore selezionato non è richiedibile in via eccezionale per questo corso.')
    else:
        principali = [f for f in idonei if not fornitore_secondario(corso, f)]
        if fornitore is None and len(principali) == 1:
            fornitore = principali[0]
        if fornitore is None:
            if not idonei:
                raise TransizioneNonValida(
                    'Nessun fornitore disponibile per questo corso nel tuo negozio: invia una richiesta eccezionale.'
                )
            raise TransizioneNonValida('Seleziona il fornitore.')
        if fornitore not in idonei:
            raise TransizioneNonValida('Il fornitore selezionato non eroga questo corso per il negozio.')

    from .models import EHSSessione

    secondario = not eccezionale and _richiede_validazione_secondario(store_user, corso, fornitore)
    in_approvazione = eccezionale or secondario
    with transaction.atomic():
        sessione = EHSSessione.objects.create(
            corso=corso, negozio=negozio, creata_da=store_user,
            fornitore=None if in_approvazione else fornitore,
            fornitore_richiesto=fornitore if in_approvazione else None,
            eccezionale=eccezionale,
            fornitore_secondario=secondario,
            motivazione_eccezione=motivazione_eccezione.strip() if eccezionale else '',
            stato='IN_APPROVAZIONE' if in_approvazione else 'RICHIESTA_INVIATA',
            modalita=modalita,
            durata_ore=corso.durata_ore,
            contatto_negozio_nome=contatto_negozio_nome,
            contatto_negozio_telefono=contatto_negozio_telefono,
            note=note,
            partecipanti_previsti=partecipanti_previsti,
            data_suggerita_store=data_suggerita_store,
        )
        if eccezionale:
            _log(sessione, '', sessione.stato, store_user,
                 f'Richiesta eccezionale per {_nome_fornitore(fornitore)}: {sessione.motivazione_eccezione}')
            _email_richiesta_eccezionale(sessione)
        elif secondario:
            _log(sessione, '', sessione.stato, store_user,
                 f'Richiesta al fornitore secondario {_nome_fornitore(fornitore)}: in validazione EHS Admin')
            _email_richiesta_eccezionale(sessione)
        else:
            _log(sessione, '', sessione.stato, store_user,
                 f'Richiesta creata dallo store — assegnata a {_nome_fornitore(fornitore)}')
            _notifica_nuova_richiesta(sessione, fornitore)
    return sessione


def _notifica_nuova_richiesta(sessione, fornitore):
    from .models import EHSNotificaNuovaRichiesta
    EHSNotificaNuovaRichiesta.objects.create(sessione=sessione, fornitore=fornitore)
    if fornitore.email:
        corpo = (f'Hai ricevuto una nuova richiesta di formazione EHS.\n\n'
                 f'Corso: {sessione.corso.nome}\nNegozio: {sessione.negozio}\n'
                 f'Partecipanti previsti: {sessione.partecipanti_previsti or "—"}\n'
                 f'Data suggerita dallo store: {_fmt(sessione.data_suggerita_store)}\n\n'
                 f'Accedi all\'app per confermare la data (indicando modalità e partecipanti), '
                 f'proporne un\'altra o segnalare la tua non disponibilità.')
        _invia_email([fornitore.email], f'Nuova richiesta: {_descrizione(sessione)}', corpo)


def _email_richiesta_eccezionale(sessione):
    tipo = 'a un fornitore secondario' if sessione.fornitore_secondario else 'eccezionale'
    corpo = (f'Lo store {sessione.negozio} ha inviato una richiesta {tipo} da approvare.\n\n'
             f'Corso: {sessione.corso.nome}\n'
             f'Fornitore richiesto: {_nome_fornitore(sessione.fornitore_richiesto)}\n'
             f'Motivazione: {sessione.motivazione_eccezione}')
    _invia_email(_email_admin_ehs(), f'Richiesta eccezionale da approvare: {_descrizione(sessione)}', corpo)


def assegna_fornitore(sessione, utente, fornitore):
    """Assegna un fornitore idoneo a una richiesta ancora senza fornitore oppure
    dopo che il fornitore precedente si è dichiarato non disponibile."""
    if utente.livello_accesso not in RUOLI_STORE:
        raise TransizioneNonValida('Solo lo Store (o Admin/HO) può assegnare un fornitore.')
    if not (sessione.stato == 'NON_DISPONIBILE' or (sessione.stato == 'RICHIESTA_INVIATA' and not sessione.fornitore_id)):
        raise TransizioneNonValida(f'Non è possibile assegnare un fornitore dallo stato {sessione.stato}.')
    if fornitore.livello_accesso != 'fornitore':
        raise TransizioneNonValida('Il fornitore selezionato non è un utente di livello Fornitore EHS.')
    # Admin/HO possono forzare qualunque fornitore; lo store resta nel proprio perimetro
    # (fuori perimetro deve passare dalla richiesta eccezionale).
    if opera_per_negozio(utente) and not fornitori_idonei(sessione.corso, sessione.negozio).filter(pk=fornitore.pk).exists():
        raise TransizioneNonValida('Il fornitore non eroga questo corso per il tuo negozio: usa la richiesta eccezionale.')

    with transaction.atomic():
        stato_precedente = sessione.stato
        sessione.data_proposta = None
        sessione.docente_nome = None
        sessione.docente_telefono = None
        if _richiede_validazione_secondario(utente, sessione.corso, fornitore):
            sessione.fornitore = None
            sessione.fornitore_richiesto = fornitore
            sessione.fornitore_secondario = True
            sessione.stato = 'IN_APPROVAZIONE'
            sessione.save()
            _log(sessione, stato_precedente, sessione.stato, utente,
                 f'Richiesta al fornitore secondario {_nome_fornitore(fornitore)}: in validazione EHS Admin')
            _email_richiesta_eccezionale(sessione)
            return sessione
        sessione.fornitore = fornitore
        sessione.stato = 'RICHIESTA_INVIATA'
        sessione.save()
        _notifica_nuova_richiesta(sessione, fornitore)
        _log(sessione, stato_precedente, sessione.stato, utente,
             f'Fornitore assegnato: {_nome_fornitore(fornitore)}')
    return sessione


def dichiara_non_disponibile(sessione, fornitore, motivo=''):
    """Il fornitore segnala che non può erogare la formazione: lo store potrà
    assegnare un altro fornitore idoneo o inviare una richiesta eccezionale."""
    if fornitore.livello_accesso not in RUOLI_FORNITORE:
        raise TransizioneNonValida('Solo il Fornitore (o Admin/HO) può dichiararsi non disponibile.')
    if sessione.stato not in ('RICHIESTA_INVIATA', 'DATA_CONTROPROPOSTA') or not sessione.fornitore_id:
        raise TransizioneNonValida(f'Non è possibile dichiarare non disponibilità dallo stato {sessione.stato}.')

    with transaction.atomic():
        stato_precedente = sessione.stato
        sessione.stato = 'NON_DISPONIBILE'
        sessione.save(update_fields=['stato', 'aggiornata_il'])
        nota = f'{_nome_fornitore(sessione.fornitore)} non disponibile'
        if motivo:
            nota += f': {motivo}'
        _log(sessione, stato_precedente, sessione.stato, fornitore, nota)
        _invia_email(_email_store(sessione), f'Fornitore non disponibile: {_descrizione(sessione)}',
                     f'{nota}.\n\nPuoi assegnare la richiesta a un altro fornitore oppure inviare una '
                     f'richiesta eccezionale a un fornitore esterno alla tua rete.')
    return sessione


def richiedi_eccezione(sessione, utente, fornitore, motivazione):
    """Trasforma una richiesta senza fornitore disponibile in richiesta eccezionale
    verso un fornitore fuori perimetro, da approvare dall'EHS Admin."""
    if utente.livello_accesso not in RUOLI_STORE:
        raise TransizioneNonValida('Solo lo Store (o Admin/HO) può inviare una richiesta eccezionale.')
    if not (sessione.stato == 'NON_DISPONIBILE' or (sessione.stato == 'RICHIESTA_INVIATA' and not sessione.fornitore_id)):
        raise TransizioneNonValida(f'Non è possibile inviare una richiesta eccezionale dallo stato {sessione.stato}.')
    if not (motivazione or '').strip():
        raise TransizioneNonValida('La motivazione è obbligatoria per una richiesta eccezionale.')
    if not fornitori_eccezionali(sessione.corso, sessione.negozio).filter(pk=fornitore.pk).exists():
        raise TransizioneNonValida('Il fornitore selezionato non è richiedibile in via eccezionale per questo corso.')

    with transaction.atomic():
        stato_precedente = sessione.stato
        sessione.eccezionale = True
        sessione.fornitore_richiesto = fornitore
        sessione.motivazione_eccezione = motivazione.strip()
        sessione.fornitore = None
        sessione.data_proposta = None
        sessione.stato = 'IN_APPROVAZIONE'
        sessione.save()
        _log(sessione, stato_precedente, sessione.stato, utente,
             f'Richiesta eccezionale per {_nome_fornitore(fornitore)}: {sessione.motivazione_eccezione}')
        _email_richiesta_eccezionale(sessione)
    return sessione


def decidi_eccezione(sessione, admin, approva, nota=''):
    """L'EHS Admin approva (la richiesta parte verso il fornitore richiesto) o
    rifiuta (stato terminale RIFIUTATA) una richiesta eccezionale."""
    if admin.livello_accesso not in RUOLI_APPROVAZIONE_ECCEZIONI:
        raise TransizioneNonValida('Solo l\'EHS Admin può approvare o rifiutare una richiesta eccezionale.')
    if sessione.stato != 'IN_APPROVAZIONE':
        raise TransizioneNonValida(f'La richiesta non è in approvazione (stato {sessione.stato}).')
    if not approva and not (nota or '').strip():
        raise TransizioneNonValida('Indica il motivo del rifiuto.')

    with transaction.atomic():
        if approva:
            fornitore = sessione.fornitore_richiesto
            if not fornitore or not fornitore.is_active:
                raise TransizioneNonValida('Il fornitore richiesto non è più attivo.')
            sessione.fornitore = fornitore
            sessione.stato = 'RICHIESTA_INVIATA'
            sessione.save()
            testo = f'Richiesta eccezionale approvata — inviata a {_nome_fornitore(fornitore)}'
            if nota:
                testo += f' ({nota})'
            _log(sessione, 'IN_APPROVAZIONE', sessione.stato, admin, testo)
            _notifica_nuova_richiesta(sessione, fornitore)
            _invia_email(_email_store(sessione), f'Richiesta eccezionale approvata: {_descrizione(sessione)}',
                         f'{testo}.')
        elif sessione.fornitore_secondario:
            # Fornitore secondario non validato: la richiesta torna allo store senza
            # fornitore, così può assegnarla al fornitore principale.
            sessione.stato = 'RICHIESTA_INVIATA'
            sessione.fornitore = None
            sessione.fornitore_secondario = False
            sessione.save()
            _log(sessione, 'IN_APPROVAZIONE', sessione.stato, admin, f'Fornitore secondario non validato: {nota}')
            _invia_email(_email_store(sessione), f'Fornitore secondario non validato: {_descrizione(sessione)}',
                         f"L'EHS Admin non ha validato il fornitore richiesto.\nMotivo: {nota}\n\n"
                         f"Assegna la richiesta a un altro fornitore dall'app.")
        else:
            sessione.stato = 'RIFIUTATA'
            sessione.save(update_fields=['stato', 'aggiornata_il'])
            _log(sessione, 'IN_APPROVAZIONE', sessione.stato, admin, f'Richiesta eccezionale rifiutata: {nota}')
            _invia_email(_email_store(sessione), f'Richiesta eccezionale rifiutata: {_descrizione(sessione)}',
                         f'La richiesta eccezionale è stata rifiutata dall\'EHS Admin.\nMotivo: {nota}')
    return sessione


# --- Negoziazione data --------------------------------------------------------

def minimo_partecipanti(sessione):
    # Le formazioni online si svolgono a prescindere dal numero di iscritti: nessun
    # minimo, quindi nessun avviso e nessun annullamento automatico.
    if sessione.modalita in MODALITA_SENZA_MINIMO:
        return 0
    return max(PARTECIPANTI_MINIMI, sessione.partecipanti_min or 0)


def _valida_min_max(partecipanti_min, partecipanti_max, online=False):
    """Minimo (almeno PARTECIPANTI_MINIMI) e massimo. Online il minimo non c'è: si
    indica solo il massimo e il minimo salvato è vuoto."""
    if online:
        try:
            massimo = int(partecipanti_max)
        except (TypeError, ValueError):
            raise TransizioneNonValida('Indica il numero massimo di partecipanti.')
        if massimo < 1:
            raise TransizioneNonValida('Il massimo di partecipanti deve essere almeno 1.')
        return None, massimo
    try:
        minimo, massimo = int(partecipanti_min), int(partecipanti_max)
    except (TypeError, ValueError):
        raise TransizioneNonValida('Indica il numero minimo e massimo di partecipanti.')
    if minimo < PARTECIPANTI_MINIMI:
        raise TransizioneNonValida(f'Il minimo di partecipanti non può essere inferiore a {PARTECIPANTI_MINIMI}.')
    if massimo < minimo:
        raise TransizioneNonValida('Il massimo di partecipanti non può essere inferiore al minimo.')
    return minimo, massimo


def data_proposta_dallo_store(sessione):
    """Data e ora che lo store ha chiesto al fornitore: la contro-proposta, oppure la
    data suggerita nella richiesta."""
    if sessione.stato == 'DATA_CONTROPROPOSTA':
        return sessione.data_proposta
    return sessione.data_suggerita_store


def proponi_data(sessione, fornitore, data_proposta, docente_nome, docente_telefono, link_online=None,
                 partecipanti_min=None, partecipanti_max=None, modalita=None):
    """Il fornitore indica data, docente, modalità (in presenza/online, con il link per
    l'online) e minimo/massimo di partecipanti. Se la data è quella chiesta dallo store
    la formazione è confermata subito; altrimenti diventa una proposta che lo store
    accetta o a cui contro-propone (§3: il ciclo si ripete fino alla conferma)."""
    if fornitore.livello_accesso not in RUOLI_FORNITORE:
        raise TransizioneNonValida('Solo il Fornitore (o Admin/HO) può proporre una data.')
    if sessione.stato not in ('RICHIESTA_INVIATA', 'DATA_CONTROPROPOSTA'):
        raise TransizioneNonValida(f'Non è possibile proporre una data dallo stato {sessione.stato}.')
    if not docente_nome or not docente_telefono:
        raise TransizioneNonValida('Nome del docente e telefono (docente o ente) sono obbligatori.')
    online = (modalita or sessione.modalita) in MODALITA_SENZA_MINIMO
    sessione.partecipanti_min, sessione.partecipanti_max = _valida_min_max(partecipanti_min, partecipanti_max, online)
    _valida_mezzora(data_proposta, 'Data proposta')
    if modalita is not None:
        if modalita not in MODALITA:
            raise TransizioneNonValida('Indica se la formazione sarà in presenza, online o e-learning.')
        sessione.modalita = modalita
    if link_online is not None:
        sessione.link_online = link_online
    if sessione.modalita == 'ONLINE' and not sessione.link_online:
        raise TransizioneNonValida('Per una formazione online il link alla call è obbligatorio.')
    conferma_diretta = data_proposta == data_proposta_dallo_store(sessione)

    with transaction.atomic():
        if conferma_diretta:
            sessione.data_proposta = data_proposta
            sessione.docente_nome = docente_nome
            sessione.docente_telefono = docente_telefono
            if fornitore.livello_accesso == 'fornitore':
                sessione.fornitore = fornitore
            _conferma_sessione(sessione, fornitore,
                               f'Fornitore ha confermato la data chiesta dallo store — docente: {docente_nome} — '
                               f'partecipanti min {sessione.partecipanti_min or 'nessuno (online)'}, max {sessione.partecipanti_max}',
                               notifica_lato='store')
            return sessione
        stato_precedente = sessione.stato
        sessione.data_proposta = data_proposta
        # Non sovrascrivere un fornitore già assegnato quando l'azione è compiuta da
        # Admin/HO per suo conto — altrimenti la sessione risulterebbe erroneamente
        # "posseduta" dall'Admin, invisibile poi al vero fornitore assegnato.
        if fornitore.livello_accesso == 'fornitore':
            sessione.fornitore = fornitore
        sessione.docente_nome = docente_nome
        sessione.docente_telefono = docente_telefono
        sessione.stato = 'DATA_PROPOSTA'
        sessione.save()
        _log(sessione, stato_precedente, sessione.stato, fornitore,
             f'Data proposta: {data_proposta} — docente: {docente_nome} — '
             f'partecipanti min {sessione.partecipanti_min or 'nessuno (online)'}, max {sessione.partecipanti_max}')
        _notifica_data_proposta(sessione)
    return sessione


def _notifica_data_proposta(sessione):
    # Nessun popup in app (automatismi popup disattivati): resta solo l'email.
    _invia_email(_email_store(sessione), f'Data proposta: {_descrizione(sessione)}',
                 f'Il fornitore ha proposto il {_fmt(sessione.data_proposta)} '
                 f'(docente: {sessione.docente_nome}).\n\nAccedi all\'app per accettare o proporre un\'altra data.')


def _crea_evento_calendario(sessione):
    """Crea l'evento 'leggero' sul calendario principale al raggiungimento di CONFERMATA (§5).
    Riusa un Host fisso, dedicato, così da non toccare i vincoli esistenti su Evento.host
    (FK obbligatoria, vedi ricognizione step 1). L'Attività Catalogo è invece agganciata al
    nome dello specifico corso EHS (non più a una voce fissa 'EHS' generica): così Report e
    Stats, che raggruppano per attività, mostrano il dettaglio per singolo corso EHS."""
    from events.models import (AttivitaCatalogo, Evento, Host, ModalitaPartecipazione, TipologiaAttivita,
                               copre_pausa_pranzo)

    host, _ = Host.objects.get_or_create(
        descrizione='Fornitore Esterno EHS', defaults={'posizione': 'esterno'}
    )
    attivita, _ = AttivitaCatalogo.objects.get_or_create(
        nome=sessione.corso.nome, defaults={'tipologia': TipologiaAttivita.EHS}
    )

    inizio = timezone.localtime(sessione.data_confermata)
    fine = inizio + timedelta(hours=float(sessione.durata_ore))
    # La durata del corso è al netto della pausa pranzo: se l'aula la attraversa, finisce un'ora dopo.
    con_pausa = fine + timedelta(hours=1)
    if con_pausa.date() == inizio.date() and copre_pausa_pranzo(inizio.time(), fine.time()):
        fine = con_pausa
    online = sessione.modalita in MODALITA_SENZA_MINIMO

    evento = Evento.objects.create(
        data=inizio.date(),
        ora_inizio=inizio.time(),
        ora_fine=fine.time(),
        attivita=attivita,
        host=host,
        location_store=sessione.negozio,
        max_partecipanti=sessione.partecipanti_max or 0,
        created_by=sessione.fornitore,
        modalita_partecipazione=ModalitaPartecipazione.ONLINE if online else ModalitaPartecipazione.PRESENZA,
        is_ehs=True,
        ehs_luogo=sessione.get_modalita_display() if online else (sessione.negozio.indirizzo or sessione.negozio.nome),
    )
    sessione.calendario_evento = evento
    sessione.save(update_fields=['calendario_evento'])
    return evento


def _conferma_sessione(sessione, utente, nota, notifica_lato='fornitore'):
    """Transizione condivisa verso CONFERMATA: fissa data_confermata, sincronizza il
    calendario e avvisa via email store e fornitore — usata sia quando lo store accetta
    la proposta, sia quando il fornitore accetta una contro-proposta. I popup in app
    sono disattivati; `notifica_lato` resta per compatibilità con i chiamanti."""
    stato_precedente = sessione.stato
    sessione.data_confermata = sessione.data_proposta
    sessione.stato = 'CONFERMATA'
    sessione.save()
    _crea_evento_calendario(sessione)
    _log(sessione, stato_precedente, sessione.stato, utente, nota)

    corpo = f'Formazione confermata per il {_fmt(sessione.data_confermata)}.\nDocente: {sessione.docente_nome or "—"}'
    corpo_store = corpo
    if sessione.modalita == 'ONLINE' and sessione.link_online:
        corpo_store += f'\n\nFormazione ONLINE — link per partecipare alla call:\n{sessione.link_online}'
    _invia_email(_email_store(sessione), f'Formazione confermata: {_descrizione(sessione)}', corpo_store)
    _invia_email(_email_fornitore(sessione), f'Formazione confermata: {_descrizione(sessione)}', corpo)


def rispondi_data(sessione, store_user, accetta, nuova_data=None):
    """Lo store accetta la data proposta (la sessione diventa CONFERMATA subito,
    l'aula appare sul calendario EHS e il fornitore riceve un popup di notifica)
    oppure contro-propone una nuova data (torna al fornitore per una nuova proposta)."""
    if store_user.livello_accesso not in RUOLI_STORE:
        raise TransizioneNonValida('Solo lo Store (o Admin/HO) può rispondere alla data proposta.')
    if sessione.stato != 'DATA_PROPOSTA':
        raise TransizioneNonValida(f'Non è possibile rispondere a una data dallo stato {sessione.stato}.')

    with transaction.atomic():
        if accetta:
            _conferma_sessione(sessione, store_user, 'Store ha accettato la data proposta: sessione confermata')
        else:
            if not nuova_data:
                raise TransizioneNonValida('Serve una nuova data per la contro-proposta.')
            _valida_mezzora(nuova_data, 'Nuova data')
            stato_precedente = sessione.stato
            sessione.data_proposta = nuova_data
            sessione.stato = 'DATA_CONTROPROPOSTA'
            sessione.save()
            _log(sessione, stato_precedente, sessione.stato, store_user, f'Contro-proposta: {nuova_data}')
            _invia_email(_email_fornitore(sessione), f'Nuova data proposta dallo store: {_descrizione(sessione)}',
                         f'Lo store ha proposto il {_fmt(nuova_data)}.\n\nAccedi all\'app per accettare o proporre un\'altra data.')
    return sessione


def accetta_controproposta(sessione, fornitore):
    """Il fornitore accetta la data contro-proposta dallo store così com'è: la sessione
    diventa CONFERMATA (stessa transizione condivisa di rispondi_data(accetta=True))."""
    if fornitore.livello_accesso not in RUOLI_FORNITORE:
        raise TransizioneNonValida('Solo il Fornitore (o Admin/HO) può accettare la contro-proposta.')
    if sessione.stato != 'DATA_CONTROPROPOSTA':
        raise TransizioneNonValida(f'Non è possibile accettare una contro-proposta dallo stato {sessione.stato}.')
    if sessione.modalita == 'ONLINE' and not sessione.link_online:
        raise TransizioneNonValida('Per una formazione online inserisci prima il link alla call.')

    with transaction.atomic():
        _conferma_sessione(sessione, fornitore, 'Fornitore ha accettato la contro-proposta: sessione confermata',
                           notifica_lato='store')
    return sessione


def aggiorna_link_online(sessione, utente, link):
    """Il fornitore inserisce o aggiorna il link alla call di una sessione online
    ancora da svolgere; se la sessione è già confermata lo store riceve il nuovo link."""
    if utente.livello_accesso not in RUOLI_FORNITORE:
        raise TransizioneNonValida('Solo il Fornitore (o Admin/HO) può modificare il link della call.')
    if sessione.modalita not in MODALITA_SENZA_MINIMO:
        raise TransizioneNonValida('La sessione non è in modalità online o e-learning.')
    if sessione.stato in ('COMPLETATA', 'ANNULLATA', 'RIFIUTATA'):
        raise TransizioneNonValida(f'Non è possibile modificare il link dallo stato {sessione.stato}.')
    if not link:
        raise TransizioneNonValida('Il link è obbligatorio.')

    with transaction.atomic():
        sessione.link_online = link
        sessione.save(update_fields=['link_online', 'aggiornata_il'])
        _log(sessione, sessione.stato, sessione.stato, utente, 'Link della call aggiornato')
        if sessione.stato == 'CONFERMATA':
            _invia_email(_email_store(sessione), f'Link call aggiornato: {_descrizione(sessione)}',
                         f'Formazione del {_fmt(sessione.data_confermata)}.\n\nNuovo link per partecipare alla call:\n{link}')
    return sessione


# --- Cancellazioni (regola dei 7 giorni) --------------------------------------

def cancellazione_consentita(sessione, utente):
    """Store e fornitore possono cancellare iscritti o la formazione confermata solo
    fino a 5 giorni lavorativi prima della data; Admin/HO sempre.
    Prima della conferma non c'è ancora una data fissata e la regola non si applica."""
    if utente.livello_accesso in RUOLI_ADMIN:
        return True
    if sessione.stato != 'CONFERMATA' or not sessione.data_confermata:
        return True
    return timezone.localdate() <= ultimo_giorno_annullamento(sessione)


def ultimo_giorno_preavviso(giorno):
    """Ultimo giorno utile per annullare o togliere iscritti: 5 giorni lavorativi prima di `giorno`."""
    contati = 0
    while contati < GIORNI_LAVORATIVI_ANNULLAMENTO_AULA:
        giorno -= timedelta(days=1)
        if giorno.weekday() < 5:
            contati += 1
    return giorno


def ultimo_giorno_annullamento(sessione):
    if not sessione.data_confermata:
        return None
    return ultimo_giorno_preavviso(timezone.localtime(sessione.data_confermata).date())


def annullamento_aula_consentito(sessione, utente):
    if utente.livello_accesso in RUOLI_ADMIN:
        return True
    if sessione.stato != 'CONFERMATA' or not sessione.data_confermata:
        return True
    return timezone.localdate() <= ultimo_giorno_annullamento(sessione)


def _verifica_cancellazione(sessione, utente, cosa):
    if not cancellazione_consentita(sessione, utente):
        raise TransizioneNonValida(
            f'Non è più possibile cancellare {cosa}: andava fatto almeno {GIORNI_LIMITE_CANCELLAZIONE} giorni '
            f'lavorativi prima (entro il {ultimo_giorno_annullamento(sessione):%d/%m/%Y}). Contatta l\'EHS Admin.'
        )


def rimuovi_partecipante(sessione, partecipante, utente):
    """Cancella l'iscrizione di un partecipante a una sessione confermata (store o Admin),
    nel rispetto della regola dei 7 giorni. Il fornitore non toglie persone: decisione
    del 02/12/2026, su richiesta dei fornitori stessi."""
    if utente.livello_accesso == 'fornitore':
        raise TransizioneNonValida("Le iscrizioni le gestisce lo store: chiedi a lui di togliere la persona.")
    completata = sessione.stato == 'COMPLETATA' and senza_limiti(utente)
    if sessione.stato != 'CONFERMATA' and not completata:
        raise TransizioneNonValida(f'Non è possibile rimuovere partecipanti dallo stato {sessione.stato}.')
    if opera_per_negozio(utente) and negozio_attivo_id(utente) not in (sessione.negozio_id, partecipante.utente.store_id):
        raise TransizioneNonValida('Puoi rimuovere solo partecipanti della tua sessione o del tuo negozio.')
    _verifica_cancellazione(sessione, utente, "l'iscrizione")

    from participants.models import Iscrizione

    with transaction.atomic():
        nome = partecipante.utente.nome_completo
        if sessione.calendario_evento_id:
            Iscrizione.objects.filter(evento_id=sessione.calendario_evento_id, user=partecipante.utente).delete()
        if completata:
            rimuovi_partecipante_completata(sessione, partecipante.utente)
        # Il signal su Iscrizione rimuove già il partecipante; questo copre i dati incoerenti.
        type(partecipante).objects.filter(pk=partecipante.pk).delete()
        _log(sessione, sessione.stato, sessione.stato, utente, f'Iscrizione cancellata: {nome}')
        if utente.livello_accesso == 'fornitore':
            _invia_email(_email_store(sessione), f'Iscrizione cancellata: {_descrizione(sessione)}',
                         f'Il fornitore ha cancellato l\'iscrizione di {nome} alla formazione del {_fmt(sessione.data_confermata)}.')
        elif opera_per_negozio(utente):
            _invia_email(_email_fornitore(sessione), f'Iscrizione cancellata: {_descrizione(sessione)}',
                         f'Lo store ha cancellato l\'iscrizione di {nome} alla formazione del {_fmt(sessione.data_confermata)}.')


def _annulla(sessione, utente, nota):
    """Cascata comune di annullamento: evento di calendario, iscrizioni e partecipanti."""
    # Import locale: evita una dipendenza a livello di modulo tra le app ehs e participants.
    from participants.models import Iscrizione

    stato_precedente = sessione.stato
    sessione.stato = 'ANNULLATA'
    sessione.save()
    if sessione.calendario_evento:
        Iscrizione.objects.filter(evento=sessione.calendario_evento).delete()
        sessione.calendario_evento.delete()
    sessione.partecipanti.all().delete()
    _log(sessione, stato_precedente, 'ANNULLATA', utente, nota)
    return stato_precedente


def elimina_sessione(sessione):
    """Eliminazione definitiva (solo Admin / Admin EHS): rimuove evento di calendario,
    iscrizioni e la sessione con partecipanti, log e notifiche. Il registro delle
    formazioni svolte resta: le righe già registrate perdono solo il collegamento."""
    from participants.models import Iscrizione

    with transaction.atomic():
        evento = sessione.calendario_evento
        if evento:
            Iscrizione.objects.filter(evento=evento).delete()
        sessione.delete()
        if evento:
            evento.delete()


def annulla_sessione(sessione, utente):
    """Cascata definita in §5: rimuove evento di calendario e iscrizioni collegate,
    senza step di conferma intermedi. Raggiungibile da qualunque stato precedente a
    COMPLETATA; per una sessione confermata servono 5 giorni lavorativi di preavviso."""
    if sessione.stato in ('COMPLETATA', 'ANNULLATA', 'RIFIUTATA'):
        raise TransizioneNonValida(f'Non è possibile annullare una sessione nello stato {sessione.stato}.')
    if not annullamento_aula_consentito(sessione, utente):
        raise TransizioneNonValida(
            f"Non è più possibile annullare l'aula: va fatto almeno {GIORNI_LAVORATIVI_ANNULLAMENTO_AULA} giorni "
            f"lavorativi prima (entro il {ultimo_giorno_annullamento(sessione):%d/%m/%Y}). Contatta l'EHS Admin.")

    with transaction.atomic():
        stato_precedente = _annulla(sessione, utente, 'Sessione annullata: evento e iscrizioni rimossi automaticamente')

        oggetto = f'Formazione annullata: {_descrizione(sessione)}'
        corpo = f'La formazione {_descrizione(sessione)} è stata annullata da {utente.nome_completo}.'
        if stato_precedente == 'CONFERMATA':
            corpo += f'\nData prevista: {_fmt(sessione.data_confermata)}'
        if not opera_per_negozio(utente):
            _invia_email(_email_store(sessione), oggetto, corpo)
        if utente.livello_accesso != 'fornitore':
            _invia_email(_email_fornitore(sessione), oggetto, corpo)
    return sessione


# --- Chiusura aula e attestati -------------------------------------------------

def invia_email_documenti(sessione, tipo):
    """Invio di sistema dei documenti di una sezione (Presenze o Attestati) quando il
    fornitore la segna come completa: non è un'azione manuale, lui carica solo in app."""
    destinatario = getattr(settings, 'EHS_EMAIL_ATTESTATI', 'vspampinato@primark.it')
    allegati = []
    for doc in sessione.documenti.filter(tipo=tipo):
        try:
            doc.file.open('rb')
            try:
                allegati.append((doc.nome_originale or doc.file.name.rsplit('/', 1)[-1], doc.file.read()))
            finally:
                doc.file.close()
        except Exception:
            logger.exception('Lettura documento %s fallita per sessione %s', doc.id, sessione.id)
    etichetta = 'Presenze' if tipo == 'presenze' else 'Attestati'
    _invia_email(
        [destinatario], f'{etichetta} — {_descrizione(sessione)}',
        f'{etichetta} del corso {sessione.corso.nome} presso {sessione.negozio}, '
        f'sessione del {_fmt(sessione.data_confermata)}.',
        allegati=allegati,
    )


def chiudi_aula(sessione, presenze, files=None, utente_fornitore=None, assenze_motivo=None):
    """Azione del fornitore a fine sessione: indica solo presenti e assenti, chiude
    formalmente l'aula (COMPLETATA) e calcola le scadenze. I documenti (Presenze e
    Attestati) si caricano dopo, entro GIORNI_CARICAMENTO_DOCUMENTI giorni.
    presenze: {partecipante_id: bool}. `files` è ignorato (compatibilità)."""
    assenze_motivo = assenze_motivo or {}
    if utente_fornitore is None or utente_fornitore.livello_accesso not in RUOLI_FORNITORE:
        raise TransizioneNonValida("Solo il Fornitore (o Admin/HO) può chiudere l'aula.")
    if sessione.stato != 'CONFERMATA':
        raise TransizioneNonValida(f"Non è possibile chiudere l'aula dallo stato {sessione.stato}.")
    if not chiusura_consentita(sessione, utente_fornitore):
        giorno = giorno_aula(sessione)
        if giorno and timezone.localdate() < giorno:
            raise TransizioneNonValida(
                f"L'aula si può chiudere dal giorno della formazione ({giorno.strftime('%d/%m/%Y')}).")
        termine = ('60 giorni dalla data della formazione' if sessione.modalita == 'ELEARNING'
                   else 'giorno della formazione e giorno successivo')
        raise TransizioneNonValida(
            f"Termine per comunicare presenti e assenti scaduto ({termine}). Contatta l'EHS Admin.")

    with transaction.atomic():
        now = timezone.now()
        sessione.data_chiusura = now
        sessione.chiusa_da = utente_fornitore
        sessione.stato = 'COMPLETATA'
        sessione.save()

        for partecipante in sessione.partecipanti.select_related('utente'):
            _applica_presenza(sessione, partecipante, bool(presenze.get(partecipante.id, False)),
                              assenze_motivo.get(partecipante.id, ''), now)

        presenti = sessione.partecipanti.filter(presente=True).count()
        # Dati per gli attestati (17/12/2026): agli assenti l'attestato non serve, si cancellano subito.
        from .dati_attestato import cancella_assenti
        cancella_assenti(sessione)
        _log(sessione, 'CONFERMATA', 'COMPLETATA', utente_fornitore,
             f'Chiusura aula: {presenti} presenti su {sessione.partecipanti.count()}')
    return sessione


def _applica_presenza(sessione, partecipante, presente, motivo, now):
    """Registra presente/assente di un partecipante: registro formazioni (con la data
    dell'aula, anche se la chiusura avviene il giorno dopo) e iscrizione standard."""
    from participants.models import Iscrizione
    from .models import EHSFormazione

    data_formazione = giorno_aula(sessione) or now.date()
    partecipante.presente = presente
    if presente:
        partecipante.completato = True
        partecipante.completato_il = partecipante.completato_il or now
        partecipante.assente_motivo = ''
        partecipante.scadenza_formazione = (
            data_formazione + timedelta(days=sessione.corso.scadenza_giorni)
            if sessione.corso.scadenza_giorni else None
        )
    else:
        partecipante.completato = False
        partecipante.completato_il = None
        partecipante.scadenza_formazione = None
        partecipante.assente_motivo = motivo or ''
    partecipante.save()
    if presente:
        registra_formazione_da_aula(partecipante, data_formazione)
    else:
        # Presenza tolta in un secondo momento (Admin): via la riga dal registro.
        EHSFormazione.objects.filter(partecipante=partecipante, fonte='aula').delete()

    # Allinea l'iscrizione standard (Report/Completamento generali di Kollegas):
    # un assente EHS deve risultare "assente" anche fuori dalla sezione EHS.
    if sessione.calendario_evento_id:
        Iscrizione.objects.filter(
            evento_id=sessione.calendario_evento_id, user=partecipante.utente
        ).update(stato='partecipato' if presente else 'assente')


def modifica_presenze(sessione, utente, presenze, assenze_motivo=None):
    """Admin / Admin EHS correggono presenti e assenti di un'aula già completata
    (anche dopo partecipanti aggiunti in un secondo momento), senza limiti di tempo.
    presenze: {partecipante_id: bool}; i partecipanti non indicati restano invariati."""
    assenze_motivo = assenze_motivo or {}
    if not senza_limiti(utente):
        raise TransizioneNonValida('Solo Admin e Admin EHS possono modificare le presenze di un\'aula completata.')
    if sessione.stato != 'COMPLETATA':
        raise TransizioneNonValida(f'Non è possibile modificare le presenze dallo stato {sessione.stato}.')

    with transaction.atomic():
        now = timezone.now()
        modificati = 0
        for partecipante in sessione.partecipanti.select_related('utente'):
            if partecipante.id not in presenze:
                continue
            _applica_presenza(sessione, partecipante, presenze[partecipante.id],
                              assenze_motivo.get(partecipante.id, ''), now)
            modificati += 1
        presenti = sessione.partecipanti.filter(presente=True).count()
        _log(sessione, sessione.stato, sessione.stato, utente,
             f'Presenze modificate: {presenti} presenti su {sessione.partecipanti.count()}')
    return sessione


def rimuovi_partecipante_completata(sessione, utente_target):
    """Partecipante tolto da un'aula già completata (Admin / Admin EHS): rimuove anche
    la riga del registro formazioni nata da quell'aula."""
    from .models import EHSFormazione, EHSPartecipante

    partecipante = EHSPartecipante.objects.filter(sessione=sessione, utente=utente_target).first()
    if partecipante is None:
        return
    EHSFormazione.objects.filter(partecipante=partecipante, fonte='aula').delete()
    partecipante.delete()


def scadenza_caricamento_documenti(sessione):
    """Ultimo giorno utile per caricare i documenti (data di chiusura + 45 giorni)."""
    if not sessione.data_chiusura:
        return None
    return timezone.localtime(sessione.data_chiusura).date() + timedelta(days=GIORNI_CARICAMENTO_DOCUMENTI)


def sezione_completa(sessione, tipo):
    return bool(sessione.presenze_caricate_il if tipo == 'presenze' else sessione.attestati_caricati_il)


def _verifica_caricamento(sessione, utente, tipo):
    if utente.livello_accesso not in RUOLI_FORNITORE:
        raise TransizioneNonValida('Solo il Fornitore (o Admin/HO) può caricare i documenti.')
    if utente.livello_accesso == 'fornitore' and sessione.fornitore_id != utente.id:
        raise TransizioneNonValida('Puoi caricare documenti solo sulle tue aule.')
    if tipo not in SEZIONI_DOCUMENTI:
        raise TransizioneNonValida('Sezione documenti non valida.')
    if sessione.stato != 'COMPLETATA':
        raise TransizioneNonValida("I documenti si caricano dopo la chiusura dell'aula.")
    if sezione_completa(sessione, tipo):
        raise TransizioneNonValida('Sezione già segnata come completa.')
    scadenza = scadenza_caricamento_documenti(sessione)
    # L'Admin può intervenire anche oltre il termine.
    if utente.livello_accesso == 'fornitore' and scadenza and timezone.localdate() > scadenza:
        raise TransizioneNonValida(
            f"Termine per il caricamento scaduto ({GIORNI_CARICAMENTO_DOCUMENTI} giorni dalla chiusura "
            f"dell'aula, il {scadenza.strftime('%d/%m/%Y')}). Contatta l'EHS Admin."
        )


def carica_documenti(sessione, utente, tipo, files):
    """Il fornitore carica uno o più documenti nella sezione Presenze o Attestati."""
    from .models import EHSSessioneDocumento

    _verifica_caricamento(sessione, utente, tipo)
    if not files:
        raise TransizioneNonValida('Seleziona almeno un file.')
    with transaction.atomic():
        for f in files:
            EHSSessioneDocumento.objects.create(
                sessione=sessione, tipo=tipo, file=f, nome_originale=getattr(f, 'name', '')[:255],
                caricato_da=utente,
            )
        _log(sessione, sessione.stato, sessione.stato, utente,
             f'{len(files)} documento/i caricato/i in {tipo.capitalize()}')
    return sessione


def elimina_documento(sessione, utente, documento):
    """Rimuove un documento caricato per errore, finché la sezione non è completa."""
    _verifica_caricamento(sessione, utente, documento.tipo)
    with transaction.atomic():
        nome, tipo = documento.nome_originale, documento.tipo
        documento.file.delete(save=False)
        documento.delete()
        _log(sessione, sessione.stato, sessione.stato, utente, f'Documento rimosso da {tipo.capitalize()}: {nome}')
    return sessione


def segna_sezione_completa(sessione, utente, tipo):
    """Il fornitore ha finito di caricare i documenti di una sezione: la "V" diventa
    verde e i documenti vengono inviati via email all'EHS. Per gli Attestati non serve
    un file se nessun partecipante era presente."""
    _verifica_caricamento(sessione, utente, tipo)
    if not sessione.documenti.filter(tipo=tipo).exists():
        nessun_presente = not sessione.partecipanti.filter(presente=True).exists()
        if not (tipo == 'attestati' and nessun_presente):
            raise TransizioneNonValida('Carica almeno un documento prima di segnare la sezione come completa.')
    with transaction.atomic():
        now = timezone.now()
        if tipo == 'presenze':
            sessione.presenze_caricate_il, sessione.presenze_caricate_da = now, utente
            campi = ['presenze_caricate_il', 'presenze_caricate_da', 'aggiornata_il']
        else:
            sessione.attestati_caricati_il, sessione.attestati_caricati_da = now, utente
            campi = ['attestati_caricati_il', 'attestati_caricati_da', 'aggiornata_il']
        sessione.save(update_fields=campi)
        if tipo == 'attestati':
            # Attestati caricati: i dati anagrafici non servono più, si cancellano per tutti.
            from .dati_attestato import cancella_sessione
            cancella_sessione(sessione)
        _log(sessione, sessione.stato, sessione.stato, utente, f'{tipo.capitalize()}: caricamento completato')
        invia_email_documenti(sessione, tipo)
    return sessione


def riapri_sezione(sessione, utente, tipo):
    """Admin / Admin EHS riaprono una sezione già segnata come completa (la V torna
    grigia), per sostituire o aggiungere documenti, anche oltre il termine."""
    if not senza_limiti(utente):
        raise TransizioneNonValida('Solo Admin e Admin EHS possono riaprire una sezione.')
    if tipo not in SEZIONI_DOCUMENTI:
        raise TransizioneNonValida('Sezione documenti non valida.')
    if sessione.stato != 'COMPLETATA':
        raise TransizioneNonValida("La sezione si riapre solo su un'aula completata.")
    if not sezione_completa(sessione, tipo):
        raise TransizioneNonValida('La sezione è già aperta.')
    with transaction.atomic():
        if tipo == 'presenze':
            sessione.presenze_caricate_il, sessione.presenze_caricate_da = None, None
            campi = ['presenze_caricate_il', 'presenze_caricate_da', 'aggiornata_il']
        else:
            sessione.attestati_caricati_il, sessione.attestati_caricati_da = None, None
            campi = ['attestati_caricati_il', 'attestati_caricati_da', 'aggiornata_il']
        sessione.save(update_fields=campi)
        _log(sessione, sessione.stato, sessione.stato, utente, f'{tipo.capitalize()}: sezione riaperta')
    return sessione


def elimina_documento_admin(sessione, utente, documento):
    """Dai Registri l'Admin generale cancella un documento caricato, anche da una
    sezione già completa: sparisce dall'aula e la sezione si riapre, così il
    fornitore può caricarne un altro."""
    if utente.livello_accesso != 'admin':
        raise TransizioneNonValida("Solo l'Admin può cancellare i documenti dai Registri.")
    if documento.sessione_id != sessione.id:
        raise TransizioneNonValida('Documento non trovato in questa aula.')
    with transaction.atomic():
        tipo, nome = documento.tipo, documento.nome_originale
        if documento.file and not documento.archiviato_il:
            documento.file.storage.delete(documento.file.name)
        documento.delete()
        nota = f'Documento cancellato da {tipo.capitalize()} (Admin): {nome}'
        if sezione_completa(sessione, tipo):
            if tipo == 'presenze':
                sessione.presenze_caricate_il, sessione.presenze_caricate_da = None, None
                campi = ['presenze_caricate_il', 'presenze_caricate_da', 'aggiornata_il']
            else:
                sessione.attestati_caricati_il, sessione.attestati_caricati_da = None, None
                campi = ['attestati_caricati_il', 'attestati_caricati_da', 'aggiornata_il']
            sessione.save(update_fields=campi)
            nota += ' — sezione riaperta'
        _log(sessione, sessione.stato, sessione.stato, utente, nota)
    return sessione


def segna_attestati_caricati(sessione, utente):
    """Compatibilità con il vecchio endpoint: equivale a completare la sezione Attestati."""
    return segna_sezione_completa(sessione, utente, 'attestati')


# --- Aula creata direttamente dal fornitore ---------------------------------------

def crea_aula_fornitore(fornitore, corso, negozio, data, docente_nome, docente_telefono,
                        partecipanti_min, partecipanti_max, modalita='PRESENZA', link_online='', note='',
                        operatore=None):
    """Il fornitore crea in autonomia un'aula sul calendario EHS per un corso che eroga
    al negozio: nessun passaggio di richiesta/proposta, l'aula è subito CONFERMATA e
    visibile sul calendario, senza attendere la conferma del negozio. Da qui in poi
    vale la gestione normale (iscrizioni, minimo partecipanti, cancellazioni, chiusura)."""
    from .models import EHSSessione

    # Admin e Admin EHS possono crearla per conto del fornitore (22/12/2026).
    operatore = operatore or fornitore
    if fornitore.livello_accesso != 'fornitore':
        raise TransizioneNonValida("Scegli il fornitore EHS che terrà l'aula.")
    if operatore != fornitore and operatore.livello_accesso not in RUOLI_SENZA_LIMITI:
        raise TransizioneNonValida("Solo il fornitore, l'Admin e l'Admin EHS possono creare un'aula.")
    if not corso.attivo:
        raise TransizioneNonValida('Corso non attivo.')
    if not fornitori_idonei(corso, negozio).filter(pk=fornitore.pk).exists():
        raise TransizioneNonValida('Non eroghi questo corso per il negozio selezionato.')
    if not data:
        raise TransizioneNonValida('Data e ora sono obbligatorie.')
    _valida_mezzora(data, 'Data')
    if data <= timezone.now():
        raise TransizioneNonValida("La data dell'aula deve essere futura.")
    docente_nome, docente_telefono = (docente_nome or '').strip(), (docente_telefono or '').strip()
    if not docente_nome or not docente_telefono:
        raise TransizioneNonValida('Nome del docente e telefono (docente o ente) sono obbligatori.')
    minimo, massimo = _valida_min_max(partecipanti_min, partecipanti_max, modalita in MODALITA_SENZA_MINIMO)
    if modalita not in MODALITA:
        raise TransizioneNonValida('Indica se la formazione sarà in presenza, online o e-learning.')
    link_online = (link_online or '').strip()
    if modalita == 'ONLINE' and not link_online:
        raise TransizioneNonValida('Per una formazione online il link alla call è obbligatorio.')

    with transaction.atomic():
        sessione = EHSSessione.objects.create(
            corso=corso, negozio=negozio, creata_da=operatore, fornitore=fornitore,
            stato='CONFERMATA', modalita=modalita, link_online=link_online if modalita in MODALITA_SENZA_MINIMO else '',
            durata_ore=corso.durata_ore,
            data_proposta=data, data_confermata=data,
            docente_nome=docente_nome, docente_telefono=docente_telefono,
            contatto_negozio_nome='', contatto_negozio_telefono='',
            partecipanti_min=minimo, partecipanti_max=massimo, note=note or '',
        )
        _crea_evento_calendario(sessione)
        _log(sessione, '', 'CONFERMATA', operatore,
             f'Aula creata {"dal fornitore" if operatore == fornitore else f"da {operatore.nome_completo} per il fornitore"} e confermata sul calendario — docente: {docente_nome} — '
             f'partecipanti min {minimo}, max {massimo}')
        corpo = (f"Il fornitore {_nome_fornitore(fornitore)} ha programmato un'aula per il tuo negozio.\n\n"
                 f'Corso: {corso.nome}\nData: {_fmt(data)}\nDocente: {docente_nome}\n'
                 f'Partecipanti: min {minimo}, max {massimo}\n\n'
                 f"L'aula è già confermata sul calendario EHS: iscrivi i partecipanti dall'app.")
        if modalita == 'ONLINE':
            corpo += f'\n\nFormazione ONLINE — link alla call:\n{link_online}'
        _invia_email(_email_store(sessione), f'Nuova aula programmata: {_descrizione(sessione)}', corpo)
    return sessione


def opzioni_aula_fornitore(fornitore):
    """Corsi che il fornitore eroga, ciascuno con i negozi per cui può creare un'aula."""
    from stores.models import Store
    from .models import EHSOffertaCorso

    negozi_tutti = None
    risultato = []
    offerte = (EHSOffertaCorso.objects.filter(fornitore=fornitore, corso__attivo=True)
               .select_related('corso').prefetch_related('negozi').order_by('corso__nome'))
    for o in offerte:
        if o.tutti_negozi:
            if negozi_tutti is None:
                negozi_tutti = list(Store.objects.filter(is_active=True).order_by('nome'))
            negozi = negozi_tutti
        else:
            negozi = sorted((n for n in o.negozi.all() if n.is_active), key=lambda n: n.nome)
        risultato.append({
            'corso_id': o.corso_id, 'corso_nome': o.corso.nome, 'durata_ore': o.corso.durata_ore,
            'negozi': [{'id': n.id, 'nome': n.nome, 'codice': n.codice_store} for n in negozi],
        })
    return risultato


# --- Scadenze ------------------------------------------------------------------

def _ultime_formazioni_con_scadenza(negozio=None, ra=None):
    """Per ogni utente attivo e corso, l'ultima formazione registrata (aula, import o
    manuale), se ha una scadenza. Una formazione rinnovata in seguito non conta più."""
    from .models import EHSFormazione

    qs = (EHSFormazione.objects
          .filter(utente__is_active=True)
          .select_related('utente__store', 'corso')
          .order_by('data'))
    if negozio is not None:
        qs = qs.filter(utente__store=negozio)
    if ra is not None:  # True: solo Retail Assistant; False: manager e altri ruoli; None: tutti
        qs = qs.filter(utente__ruolo__nome__in=RUOLI_RA) if ra else qs.exclude(utente__ruolo__nome__in=RUOLI_RA)
    base = mappa_corsi_base()
    ultime = {}
    for f in qs:
        # ordinate per data: resta l'ultima; un aggiornamento rinnova il corso base
        ultime[(f.utente_id, base.get(f.corso_id, f.corso_id))] = f
    return [f for f in ultime.values() if f.scadenza]


def scadenze_in_arrivo(negozio=None, giorni=GIORNI_ALERT_SCADENZA, ra=None):
    """Formazioni (dal registro) con scadenza entro `giorni`, comprese quelle già
    scadute. Il negozio considerato è quello dove l'utente è in forza oggi
    (`User.store`). Ritorna una lista di dict ordinata per giorni mancanti."""
    from .models import EHSPartecipante

    oggi = timezone.now().date()
    soglia = oggi + timedelta(days=giorni)
    in_scadenza = [f for f in _ultime_formazioni_con_scadenza(negozio, ra) if f.scadenza <= soglia]
    if not in_scadenza:
        return []

    # Rinnovo già pianificato: l'utente è iscritto a una sessione futura dello stesso
    # corso o del suo aggiornamento (confronto sul corso base).
    base = mappa_corsi_base()
    pianificati = {(u, base.get(c, c)) for u, c in EHSPartecipante.objects.filter(
        sessione__stato='CONFERMATA', sessione__data_confermata__gte=timezone.now(),
        utente_id__in={f.utente_id for f in in_scadenza},
    ).values_list('utente_id', 'sessione__corso_id')}

    risultato = [
        {
            'formazione_id': f.id,
            'utente_id': f.utente_id,
            'utente_nome': f.utente.nome_completo,
            'utente_long_absence': f.utente.long_absence,
            'negozio_id': f.utente.store_id,
            'negozio_nome': f.utente.store.nome if f.utente.store else None,
            'corso_id': f.corso_id,
            'corso_nome': f.corso.nome,
            'scadenza_formazione': f.scadenza,
            'giorni_mancanti': (f.scadenza - oggi).days,
            'rinnovo_pianificato': (f.utente_id, base.get(f.corso_id, f.corso_id)) in pianificati,
        }
        for f in in_scadenza
    ]
    risultato.sort(key=lambda r: (r['giorni_mancanti'], r['utente_nome']))
    return risultato


def esegui_automatismi_giornalieri():
    """Automatismi EHS da eseguire una volta al giorno. Non c'è uno schedulatore:
    li fa partire il primo accesso del giorno (vedi ehs.middleware). L'update
    condizionale garantisce che, anche con più processi, parta una sola volta."""
    from .models import EHSConfigurazione

    oggi = timezone.now().date()
    EHSConfigurazione.get()
    vinto = (EHSConfigurazione.objects.filter(pk=1)
             .exclude(ultimo_controllo_giornaliero=oggi)
             .update(ultimo_controllo_giornaliero=oggi))
    if not vinto:
        return None
    # Niente popup di scadenza: le scadenze restano visibili nel pannello Scadenze e nel Completamento.
    avvisate, annullate = controlla_minimo_partecipanti()
    from .dati_attestato import pulizia_scaduti
    pulizia_scaduti()
    logger.info('Automatismi EHS giornalieri: %s aule sotto il minimo avvisate, %s annullate',
                avvisate, annullate)
    return avvisate


# --- Minimo partecipanti -------------------------------------------------------

def _avvisa(sessione, tipo, testo, oggetto):
    """Email a negozio richiedente, fornitore ed EHS Admin (i popup in app sono
    disattivati: `tipo` resta per compatibilità)."""
    _invia_email(_email_store(sessione) + _email_fornitore(sessione) + _email_admin_ehs(),
                 f'{oggetto}: {_descrizione(sessione)}', testo)


def controlla_minimo_partecipanti(adesso=None):
    """Aule confermate sotto il minimo di partecipanti: a GIORNI_AVVISO_MINIMO giorni
    dalla data parte l'avviso (annullamento entro 24 ore); dal giorno dopo l'avviso,
    se il minimo non è ancora raggiunto, l'aula viene annullata in automatico.
    Ritorna (avvisate, annullate)."""
    from .models import EHSSessione

    adesso = adesso or timezone.now()
    oggi = timezone.localtime(adesso).date()
    avvisate = annullate = 0
    sessioni = (EHSSessione.objects.filter(stato='CONFERMATA', data_confermata__gt=adesso)
                .exclude(modalita__in=MODALITA_SENZA_MINIMO)  # online ed e-learning: nessun minimo
                .select_related('corso', 'negozio', 'fornitore', 'calendario_evento'))
    for sessione in sessioni:
        iscritti = sessione.partecipanti.count()
        minimo = minimo_partecipanti(sessione)
        if iscritti >= minimo:
            continue
        giorni = (timezone.localtime(sessione.data_confermata).date() - oggi).days
        quando = _fmt(sessione.data_confermata)
        with transaction.atomic():
            if sessione.avviso_minimo_il is None:
                if giorni > GIORNI_AVVISO_MINIMO:
                    continue
                sessione.avviso_minimo_il = adesso
                sessione.save(update_fields=['avviso_minimo_il', 'aggiornata_il'])
                testo = (f'La formazione {_descrizione(sessione)} del {quando} ha {iscritti} iscritti su un minimo '
                         f'di {minimo}. Se entro 24 ore non si raggiunge il minimo, la formazione verrà '
                         f'cancellata automaticamente.')
                _log(sessione, sessione.stato, sessione.stato, None, f'Avviso minimo partecipanti ({iscritti}/{minimo})')
                _avvisa(sessione, 'minimo_partecipanti', testo, 'Minimo partecipanti non raggiunto')
                avvisate += 1
            elif timezone.localtime(sessione.avviso_minimo_il).date() < oggi:
                _annulla(sessione, None, f'Annullata automaticamente: {iscritti} iscritti su un minimo di {minimo}')
                testo = (f'La formazione {_descrizione(sessione)} del {quando} è stata cancellata automaticamente: '
                         f'{iscritti} iscritti su un minimo di {minimo}.')
                _avvisa(sessione, 'annullata_minimo', testo, 'Formazione cancellata')
                annullate += 1
    return avvisate, annullate


# --- Iscrizioni alle aule --------------------------------------------------------

def mappa_corsi_base():
    """{id corso di aggiornamento: id corso base che rinnova}. Nel registro un
    aggiornamento completato vale come rinnovo del corso base (es. Aggiornamento
    Preposti -> Preposti): stato e scadenza vengono dall'ultima formazione tra i due."""
    from .models import EHSCorso
    return dict(EHSCorso.objects.filter(rinnova__isnull=False).values_list('id', 'rinnova_id'))


def corsi_famiglia(corso):
    """Id del corso base e di tutti i suoi corsi di aggiornamento."""
    from .models import EHSCorso
    base = corso.rinnova_id or corso.id
    return [base, *EHSCorso.objects.filter(rinnova_id=base).values_list('id', flat=True)]


def ultima_formazione(utente, corso):
    from .models import EHSFormazione
    return (EHSFormazione.objects.filter(utente=utente, corso_id__in=corsi_famiglia(corso))
            .order_by('-data').first())


def rinnovabile_dal(formazione):
    """Primo giorno in cui si può rifare un corso ancora valido (None = nessun vincolo)."""
    if not formazione or not formazione.scadenza:
        return None
    return formazione.scadenza - timedelta(days=GIORNI_RINNOVO_ANTICIPATO)


def verifica_iscrizione(evento, utente, operatore=None):
    """Regole per iscrivere una persona a un'aula EHS: posti entro il massimo indicato
    dal fornitore (non per Admin / Admin EHS) e, se ha già la formazione valida,
    rinnovo solo negli ultimi GIORNI_RINNOVO_ANTICIPATO giorni prima della scadenza."""
    sessione = getattr(evento, 'ehs_sessione', None)
    if sessione is None:
        return
    if sessione.stato in ('ANNULLATA', 'RIFIUTATA'):
        raise TransizioneNonValida('La formazione è annullata: non si possono aggiungere partecipanti.')
    if (not senza_limiti(operatore) and sessione.partecipanti_max
            and sessione.partecipanti.count() >= sessione.partecipanti_max):
        raise TransizioneNonValida(f'Posti esauriti: massimo {sessione.partecipanti_max} partecipanti.')
    formazione = ultima_formazione(utente, sessione.corso)
    dal = rinnovabile_dal(formazione)
    if dal and evento.data < dal:
        raise TransizioneNonValida(
            f'{utente.nome_completo} ha {sessione.corso.nome} valido fino al '
            f'{formazione.scadenza.strftime("%d/%m/%Y")}: si può rinnovare solo negli ultimi '
            f'{GIORNI_RINNOVO_ANTICIPATO} giorni prima della scadenza, cioè con un\'aula dal '
            f'{dal.strftime("%d/%m/%Y")}.'
        )


# --- Formazione obbligatoria ----------------------------------------------------

# Ruoli dei Retail Assistant: nel Panel EHS hanno la loro sezione (% Completamento RA).
RUOLI_RA = ('Retail Assistant',)
RUOLI_ESCLUSI_OBBLIGHI = RUOLI_RA  # nome storico, usato dai comandi di import


def registra_formazione_da_aula(partecipante, data):
    """Riporta nel registro formazioni la presenza confermata a un'aula EHS. Se per
    lo stesso giorno esiste già una registrazione (es. da import), la collega all'aula."""
    from .models import EHSFormazione

    sessione = partecipante.sessione
    formazione = (EHSFormazione.objects.filter(partecipante=partecipante).first()
                  or EHSFormazione.objects.filter(utente=partecipante.utente, corso=sessione.corso, data=data).first()
                  or EHSFormazione(utente=partecipante.utente, corso=sessione.corso, data=data))
    formazione.data = data
    formazione.ore = sessione.durata_ore
    formazione.partecipante = partecipante
    formazione.fonte = 'aula'
    formazione.save()
    return formazione


def _filtra_ra(qs, ra):
    """Panel EHS: i Retail Assistant hanno la loro sezione (% Completamento RA, 10/12/2026)."""
    return qs.filter(ruolo__nome__in=RUOLI_RA) if ra else qs.exclude(ruolo__nome__in=RUOLI_RA)


# Lavoratori nel Completamento non RA (13/12/2026): Formazione generale, Rischio basso e Rischio medio
# valgono anche per gli altri ruoli; Rischio alto resta fuori (in attesa di decisione).
CORSI_LAVORATORI_SOLO_RA = ('LAV_RISCHIO_ALTO',)


def corsi_esclusi(ra):
    """Corsi tolti dal Panel: nella sezione non RA solo Lavoratori - Rischio alto."""
    from .models import EHSCorso
    return set() if ra else set(EHSCorso.objects.filter(codice__in=CORSI_LAVORATORI_SOLO_RA).values_list('id', flat=True))


def persone_monitorate(negozio, ra=False):
    """Utenti attivi del negozio soggetti alla matrice obblighi: esclusi account
    negozio/fornitore; con ra=True solo i Retail Assistant, altrimenti tutti gli altri."""
    from django.contrib.auth import get_user_model

    return (_filtra_ra(get_user_model().objects
            .filter(store=negozio, is_active=True)
            .exclude(livello_accesso__in=LIVELLI_ACCOUNT_SERVIZIO), ra)
            .select_related('ruolo')
            .prefetch_related('ehs_mansioni')
            .order_by('cognome', 'nome'))


def imposta_cella_matrice(corso, ruolo=None, mansione=None, stato=None):
    """stato: 'obbligatorio', 'facoltativo' o None (nessun obbligo)."""
    from .models import EHSObbligo

    filtro = {'corso': corso, 'ruolo': ruolo, 'mansione': mansione}
    if stato is None:
        EHSObbligo.objects.filter(**filtro).delete()
        return None
    obbligo, _ = EHSObbligo.objects.update_or_create(**filtro, defaults={'facoltativo': stato == 'facoltativo'})
    return obbligo


# --- Completamento formazione obbligatoria --------------------------------------

STATI_CONFORMI = ('valida', 'in_scadenza')


def _persone_monitorate_tutte(ra=False):
    from django.contrib.auth import get_user_model

    return (_filtra_ra(get_user_model().objects
            .filter(is_active=True, store__isnull=False)
            .exclude(livello_accesso__in=LIVELLI_ACCOUNT_SERVIZIO), ra)
            .select_related('ruolo', 'store')
            .prefetch_related('ehs_mansioni'))


def calcola_stati(persone, escludi=()):
    """Per ogni persona, lo stato di ciascun corso previsto dalla matrice per il suo
    ruolo o le sue mansioni: {user_id: {corso_id: {'stato', 'facoltativo', 'scadenza', 'data'}}}.
    Stati: valida, in_scadenza (entro GIORNI_ALERT_SCADENZA), scaduta, mancante, iscritta
    (aula confermata già in calendario: vale solo se la formazione non è valida)."""
    from .models import EHSFormazione, EHSObbligo, EHSPartecipante

    persone = list(persone)
    ids = [p.id for p in persone]
    per_ruolo, per_mansione = {}, {}
    for o in EHSObbligo.objects.filter(corso__attivo=True):
        if o.ruolo_id:
            per_ruolo.setdefault(o.ruolo_id, {})[o.corso_id] = o.facoltativo
        else:
            per_mansione.setdefault(o.mansione_id, {})[o.corso_id] = o.facoltativo

    base = mappa_corsi_base()
    ultime = {}
    for f in EHSFormazione.objects.filter(utente_id__in=ids).order_by('data'):
        # ordinate per data: resta l'ultima; un aggiornamento conta sul corso base
        ultime[(f.utente_id, base.get(f.corso_id, f.corso_id))] = f
    iscritte = {(u, base.get(c, c)) for u, c in EHSPartecipante.objects.filter(
        utente_id__in=ids, sessione__stato='CONFERMATA', completato=False,
    ).values_list('utente_id', 'sessione__corso_id')}

    oggi = timezone.now().date()
    soglia = oggi + timedelta(days=GIORNI_ALERT_SCADENZA)
    risultato = {}
    for p in persone:
        richiesti = dict(per_ruolo.get(p.ruolo_id, {}))
        for m in p.ehs_mansioni.all():
            for corso_id, facoltativo in per_mansione.get(m.id, {}).items():
                # Se un corso è obbligatorio per il ruolo o per una mansione, prevale l'obbligo.
                richiesti[corso_id] = richiesti.get(corso_id, True) and facoltativo
        stati = {}
        for corso_id, facoltativo in richiesti.items():
            if corso_id in escludi:
                continue
            f = ultime.get((p.id, corso_id))
            if f is None:
                stato = 'mancante'
            elif f.scadenza is None or f.scadenza > soglia:
                stato = 'valida'
            elif f.scadenza >= oggi:
                stato = 'in_scadenza'
            else:
                stato = 'scaduta'
            if stato in ('mancante', 'scaduta') and (p.id, corso_id) in iscritte:
                stato = 'iscritta'
            stati[corso_id] = {'stato': stato, 'facoltativo': facoltativo,
                               'scadenza': f.scadenza if f else None, 'data': f.data if f else None}
        risultato[p.id] = stati
    return risultato


def riepiloga(stati_persone, corsi_ids):
    """Conteggi per corso su un insieme di persone: gli obblighi entrano nella
    percentuale, i facoltativi sono contati a parte ('pronti per la promozione')."""
    out = {}
    for corso_id in corsi_ids:
        c = {'dovuti': 0, 'valida': 0, 'in_scadenza': 0, 'scaduta': 0, 'mancante': 0, 'iscritta': 0,
             'facoltativi': 0, 'facoltativi_fatti': 0}
        for stati in stati_persone:
            s = stati.get(corso_id)
            if s is None:
                continue
            if s['facoltativo']:
                c['facoltativi'] += 1
                c['facoltativi_fatti'] += s['stato'] in STATI_CONFORMI
            else:
                c['dovuti'] += 1
                c[s['stato']] += 1
        c['conformi'] = c['valida'] + c['in_scadenza']
        c['percentuale'] = round(100 * c['conformi'] / c['dovuti']) if c['dovuti'] else None
        out[corso_id] = c
    return out


# Ordine delle colonne del Panel (02/12/2026): Dirigenti e Preposti per primi, Compattatore e
# Transpallet vicini in fondo a destra, gli altri in mezzo in ordine alfabetico.
COLONNE_PANEL_PRIMA = ('lavoratori - formazione generale', 'lavoratori - rischio basso', 'lavoratori - rischio medio',
                       'lavoratori - rischio alto', 'dirigenti', 'preposti', 'antincendio', 'primo soccorso')
COLONNE_PANEL_ULTIME = ('compattatore', 'transpallet')


def ordina_colonne_panel(corsi):
    def chiave(c):
        for gruppo, elenco in ((0, COLONNE_PANEL_PRIMA), (2, COLONNE_PANEL_ULTIME)):
            for i, nome in enumerate(elenco):
                if c.codice.replace('_', ' ').lower() == nome or c.nome.lower().startswith(nome):
                    return (gruppo, i, '')
        return (1, 0, c.nome.lower())
    return sorted(corsi, key=chiave)


def _corsi_json(corsi):
    # richiedibile: ha almeno un fornitore, quindi si può chiedere un'aula da 'Nuova Richiesta'.
    return [{'id': c.id, 'nome': c.nome, 'durata_ore': c.durata_ore, 'richiedibile': c.offerte.exists()}
            for c in corsi]


def completamento_obbligatori(ra=False):
    """Riepilogo Italia, per area e per negozio di tutti i corsi della matrice
    (con ra=True solo i Retail Assistant e i loro corsi)."""
    from stores.models import Area
    from .models import EHSCorso

    persone = list(_persone_monitorate_tutte(ra))
    stati = calcola_stati(persone, corsi_esclusi(ra))
    previsti = {cid for st in stati.values() for cid in st}
    corsi = ordina_colonne_panel(EHSCorso.objects.filter(attivo=True, obblighi__isnull=False, id__in=previsti).distinct())
    corsi_ids = [c.id for c in corsi]

    aree = list(Area.objects.prefetch_related('stores').order_by('numero'))
    area_di = {}
    for a in aree:
        for s in a.stores.all():
            area_di.setdefault(s.id, a.numero)

    # Chi è in Long Absence non entra nelle percentuali (resta negli elenchi per persona).
    conteggiate = [p for p in persone if not p.long_absence]
    per_negozio = {}
    for p in conteggiate:
        per_negozio.setdefault(p.store, []).append(stati[p.id])
    per_area = {}
    for p in conteggiate:
        per_area.setdefault(area_di.get(p.store_id), []).append(stati[p.id])

    return {
        'corsi': _corsi_json(corsi),
        'italia': riepiloga([stati[p.id] for p in conteggiate], corsi_ids),
        'aree': [
            {'numero': a.numero, 'area_manager_retail': a.area_manager_retail, 'area_bp': a.area_bp,
             'corsi': riepiloga(per_area[a.numero], corsi_ids)}
            for a in aree if a.numero in per_area
        ],
        'negozi': [
            {'id': n.id, 'nome': n.nome, 'codice_store': n.codice_store, 'area': area_di.get(n.id),
             'persone': len(lista), 'corsi': riepiloga(lista, corsi_ids)}
            for n, lista in sorted(per_negozio.items(), key=lambda x: x[0].nome)
        ],
    }


def completamento_negozio(negozio, ra=False):
    """Dettaglio persona per persona di un negozio, con il riepilogo per corso."""
    from .models import EHSCorso

    persone = list(persone_monitorate(negozio, ra))
    stati = calcola_stati(persone, corsi_esclusi(ra))
    corsi = ordina_colonne_panel(EHSCorso.objects.filter(id__in={cid for s in stati.values() for cid in s}))
    return {
        'negozio': {'id': negozio.id, 'nome': negozio.nome},
        'corsi': _corsi_json(corsi),
        # Long Absence esclusi dal riepilogo, ma presenti nell'elenco delle persone.
        'riepilogo': riepiloga([stati[p.id] for p in persone if not p.long_absence], [c.id for c in corsi]),
        'persone': [
            {'id': p.id, 'nome_completo': p.nome_completo, 'long_absence': p.long_absence,
             'ruolo_nome': p.ruolo.nome if p.ruolo else None,
             'mansioni': [m.nome for m in p.ehs_mansioni.all()], 'stati': stati[p.id]}
            for p in persone
        ],
    }


# --- Archivio mensile dei documenti EHS -----------------------------------------
# Admin / Admin EHS scaricano una volta al mese in un unico ZIP i documenti delle
# sezioni completate e poi svuotano Kollegas: resta la riga del documento (nome,
# data, sezione) con la data di archiviazione, il contenuto vive nell'archivio aziendale.

TESTO_CONFERMA_SVUOTA = 'SVUOTA'


def _documenti_esportabili():
    """Documenti non ancora archiviati né in un'esportazione aperta, di sezioni già
    segnate come complete (una sezione a metà non si archivia) e con il file presente."""
    from .models import EHSSessioneDocumento
    qs = (EHSSessioneDocumento.objects
          .filter(archiviato_il__isnull=True, esportazione__isnull=True, sessione__stato='COMPLETATA')
          .filter(Q(tipo='presenze', sessione__presenze_caricate_il__isnull=False)
                  | Q(tipo='attestati', sessione__attestati_caricati_il__isnull=False))
          .select_related('sessione__corso', 'sessione__negozio'))
    return [d for d in qs if d.file and d.file.storage.exists(d.file.name)]


def _dimensione(documento):
    try:
        return documento.file.size
    except (FileNotFoundError, OSError):
        return 0


def stato_archivio():
    """Riepilogo per la pagina Archivio documenti EHS."""
    from .models import EHSEsportazioneDocumenti, EHSSessioneDocumento
    esportabili = _documenti_esportabili()
    inizio_mese = timezone.localdate().replace(day=1)
    in_sezioni_aperte = (EHSSessioneDocumento.objects
                         .filter(archiviato_il__isnull=True, esportazione__isnull=True)
                         .exclude(id__in=[d.id for d in esportabili]).count())
    aperta = EHSEsportazioneDocumenti.objects.filter(svuotata_il__isnull=True).first()
    return {
        'da_archiviare': len(esportabili),
        'dimensione': sum(_dimensione(d) for d in esportabili),
        # Per il promemoria: documenti caricati prima del mese corrente ancora in Kollegas.
        'mesi_precedenti': sum(1 for d in esportabili if timezone.localtime(d.caricato_il).date() < inizio_mese),
        'in_sezioni_aperte': in_sezioni_aperte,
        'esportazione_aperta': aperta,
        'storico': list(EHSEsportazioneDocumenti.objects.filter(svuotata_il__isnull=False)[:24]),
    }


def crea_esportazione(utente):
    """Raccoglie i documenti esportabili in una nuova esportazione (una alla volta)."""
    from .models import EHSEsportazioneDocumenti, EHSSessioneDocumento
    if not senza_limiti(utente):
        raise TransizioneNonValida('Solo Admin e Admin EHS gestiscono l\'archivio documenti.')
    aperta = EHSEsportazioneDocumenti.objects.filter(svuotata_il__isnull=True).first()
    if aperta:
        return aperta
    documenti = _documenti_esportabili()
    if not documenti:
        raise TransizioneNonValida('Nessun documento da archiviare.')
    with transaction.atomic():
        esportazione = EHSEsportazioneDocumenti.objects.create(
            creata_da=utente, numero_file=len(documenti), dimensione=sum(_dimensione(d) for d in documenti),
        )
        EHSSessioneDocumento.objects.filter(id__in=[d.id for d in documenti]).update(esportazione=esportazione)
    return esportazione


def _pulisci(nome):
    vietati = '<>:"/|?*' + chr(92)
    pulito = ''.join('_' if ch in vietati or ord(ch) < 32 else ch for ch in (nome or '')).strip(' .')
    return pulito or 'senza_nome'


def scrivi_zip_esportazione(esportazione, destinazione, utente):
    """Scrive lo ZIP nel file-like `destinazione`, con cartelle
    Negozio/Corso/AAAA-MM-GG (aula N)/Presenze|Attestati/<file>."""
    import zipfile
    if not senza_limiti(utente):
        raise TransizioneNonValida('Solo Admin e Admin EHS gestiscono l\'archivio documenti.')
    if esportazione.svuotata_il:
        raise TransizioneNonValida('Esportazione già svuotata: i file non sono più in Kollegas.')
    usati = set()
    with zipfile.ZipFile(destinazione, 'w', zipfile.ZIP_DEFLATED) as z:
        for d in esportazione.documenti.select_related('sessione__corso', 'sessione__negozio').order_by('id'):
            s = d.sessione
            giorno = giorno_aula(s) or timezone.localtime(d.caricato_il).date()
            cartella = '/'.join([
                _pulisci(s.negozio.nome), _pulisci(s.corso.nome),
                f'{giorno:%Y-%m-%d} (aula {s.id})', 'Presenze' if d.tipo == 'presenze' else 'Attestati',
            ])
            nome = _pulisci(d.nome_originale or d.file.name.rsplit('/', 1)[-1])
            percorso, base, n = f'{cartella}/{nome}', nome, 1
            while percorso in usati:
                n += 1
                radice, punto, est = base.rpartition('.')
                percorso = f'{cartella}/{radice} ({n}).{est}' if punto else f'{cartella}/{base} ({n})'
            usati.add(percorso)
            with d.file.open('rb') as f:
                z.writestr(percorso, f.read())
    esportazione.scaricata_il, esportazione.scaricata_da = timezone.now(), utente
    esportazione.save(update_fields=['scaricata_il', 'scaricata_da'])


def svuota_esportazione(esportazione, utente, conferma):
    """Cancella da Kollegas il contenuto dei soli file inclusi nell'esportazione già
    scaricata. Le righe restano, con la data di archiviazione."""
    if not senza_limiti(utente):
        raise TransizioneNonValida('Solo Admin e Admin EHS gestiscono l\'archivio documenti.')
    if conferma != TESTO_CONFERMA_SVUOTA:
        raise TransizioneNonValida(f'Per confermare digita {TESTO_CONFERMA_SVUOTA}.')
    if esportazione.svuotata_il:
        raise TransizioneNonValida('Esportazione già svuotata.')
    if not esportazione.scaricata_il:
        raise TransizioneNonValida('Scarica prima lo ZIP: si svuota solo ciò che è stato scaricato.')
    with transaction.atomic():
        now = timezone.now()
        for d in esportazione.documenti.all():
            if d.file:
                d.file.storage.delete(d.file.name)
            d.archiviato_il = now
            d.save(update_fields=['archiviato_il'])
        esportazione.svuotata_il, esportazione.svuotata_da = now, utente
        esportazione.save(update_fields=['svuotata_il', 'svuotata_da'])
    return esportazione


# --- Inserimento manuale chiesto dallo store (con approvazione) ----------------

LIVELLI_APPROVA_INSERIMENTO = ('admin', 'admin_ehs')


def crea_richiesta_inserimento(richiedente, utente_id, corso_id, data, motivazione):
    """Lo store chiede di registrare una formazione già svolta da un proprio collaboratore."""
    from datetime import date as _date

    from .models import EHSCorso, EHSFormazione, EHSRichiestaInserimento

    negozio = negozio_attivo(richiedente)
    if not opera_per_negozio(richiedente) or negozio is None:
        raise TransizioneNonValida('Solo lo store invia richieste di inserimento: Admin ed EHS Admin registrano direttamente.')
    motivazione = (motivazione or '').strip()
    if not (utente_id and corso_id and data and motivazione):
        raise TransizioneNonValida('Formazione, data e motivazione sono obbligatorie.')
    utente = (persone_monitorate(negozio).filter(pk=utente_id).first()
              or persone_monitorate(negozio, ra=True).filter(pk=utente_id).first())
    if utente is None:
        raise TransizioneNonValida('La persona non è del tuo negozio.')
    corso = EHSCorso.objects.filter(pk=corso_id, attivo=True).first()
    if corso is None:
        raise TransizioneNonValida('Formazione non trovata.')
    if data > _date.today():
        raise TransizioneNonValida('La data non può essere futura: si registra una formazione già svolta.')
    if EHSFormazione.objects.filter(utente=utente, corso=corso, data=data).exists():
        raise TransizioneNonValida('Questa formazione con questa data è già registrata per la persona.')
    if EHSRichiestaInserimento.objects.filter(utente=utente, corso=corso, data=data, stato='pending').exists():
        raise TransizioneNonValida("C'è già una richiesta in attesa per questa persona, formazione e data.")
    return EHSRichiestaInserimento.objects.create(
        richiedente=richiedente, utente=utente, corso=corso, data=data, motivazione=motivazione)


@transaction.atomic
def decidi_richiesta_inserimento(richiesta, decisore, approva):
    """Approvata: la formazione entra nel registro (fonte 'manuale'). Rifiutata: nulla cambia."""
    from .models import EHSFormazione

    if decisore.livello_accesso not in LIVELLI_APPROVA_INSERIMENTO:
        raise TransizioneNonValida('Solo Admin ed EHS Admin approvano gli inserimenti manuali.')
    if richiesta.stato != 'pending':
        raise TransizioneNonValida('La richiesta è già stata decisa.')
    if approva:
        if EHSFormazione.objects.filter(utente=richiesta.utente, corso=richiesta.corso, data=richiesta.data).exists():
            raise TransizioneNonValida('Questa formazione con questa data è già registrata per la persona.')
        richiesta.formazione = EHSFormazione.objects.create(
            utente=richiesta.utente, corso=richiesta.corso, data=richiesta.data,
            ore=richiesta.corso.durata_ore, fonte='manuale', creata_da=richiesta.richiedente,
            note=f'Richiesta dello store: {richiesta.motivazione}'[:300])
    richiesta.stato = 'approvata' if approva else 'rifiutata'
    richiesta.processed_by = decisore
    richiesta.processed_at = timezone.now()
    richiesta.save()
    return richiesta
