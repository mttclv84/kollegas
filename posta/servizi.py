"""Scelta dei destinatari e invio delle comunicazioni email."""
import logging
import sys
import threading

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db import close_old_connections, transaction
from django.db.models import Q
from django.utils import timezone

from users.models import User

from .models import DestinatarioInvio, InvioEmail
from .testo import corpo_testo, pagina_html, personalizza

logger = logging.getLogger(__name__)

# Piano gratuito Brevo: 300 email al giorno. Oltre, il pannello avvisa (non blocca).
LIMITE_GIORNALIERO = 300
DOMINI_FINTI = ('@kollegas.it',)  # profili creati da Kollegas (es. GWU) senza una casella vera


def email_vera(email):
    e = (email or '').strip().lower()
    return bool(e) and '@' in e and not e.endswith(DOMINI_FINTI)


def _lista(filtri, chiave):
    valori = filtri.get(chiave) or []
    return [v for v in valori if v not in (None, '')]


def candidati(filtri):
    """Profili attivi che corrispondono ai filtri. Tra categorie diverse vale E (es. livello Store
    E area 3); dentro la stessa categoria vale O. Le persone scelte una per una si aggiungono sempre."""
    base = User.objects.filter(is_active=True, profilo_ra=False).select_related('store', 'ruolo')
    livelli, negozi, aree, ruoli = (_lista(filtri, k) for k in ('livelli', 'negozi', 'aree', 'ruoli'))
    gruppo = None
    if livelli or negozi or aree or ruoli:
        gruppo = base
        if livelli:
            gruppo = gruppo.filter(livello_accesso__in=livelli)
        if negozi:
            gruppo = gruppo.filter(Q(store_id__in=negozi) | Q(negozi_gestiti__in=negozi))
        if aree:
            gruppo = gruppo.filter(Q(store__aree__in=aree) | Q(negozi_gestiti__aree__in=aree))
        if ruoli:
            gruppo = gruppo.filter(ruolo_id__in=ruoli)
    utenti = _lista(filtri, 'utenti')
    q = Q(pk__in=[])
    if gruppo is not None:
        q |= Q(pk__in=gruppo.values('pk'))
    if utenti:
        q |= Q(pk__in=utenti)
    return base.filter(q).distinct().order_by('cognome', 'nome')


def destinatari(filtri):
    """(con email vera, esclusi perché senza email vera). Un indirizzo compare una volta sola."""
    validi, esclusi, visti = [], [], set()
    for u in candidati(filtri):
        if not email_vera(u.email):
            esclusi.append(u)
            continue
        chiave = u.email.strip().lower()
        if chiave not in visti:
            visti.add(chiave)
            validi.append(u)
    return validi, esclusi


def inviati_oggi():
    oggi = timezone.localdate()
    return DestinatarioInvio.objects.filter(invio__inviato_il__date=oggi, esito='inviato').count()


def _messaggio(oggetto, corpo, email, nome='', cognome='', connection=None):
    testo = personalizza(corpo, nome, cognome)
    msg = EmailMultiAlternatives(subject=personalizza(oggetto, nome, cognome), body=corpo_testo(testo),
                                 to=[email], connection=connection)
    msg.attach_alternative(pagina_html(oggetto, testo), 'text/html')
    return msg


def invia_test(oggetto, corpo, utente):
    """Prova a sé stessi: invio immediato, l'errore torna al pannello."""
    invio = InvioEmail.objects.create(oggetto=oggetto, corpo=corpo, test=True, inviato_da=utente, totale=1)
    riga = DestinatarioInvio.objects.create(invio=invio, utente=utente, email=utente.email, nome=utente.nome_completo)
    try:
        _messaggio(oggetto, corpo, utente.email, utente.nome, utente.cognome).send(fail_silently=False)
        riga.esito, invio.inviati, invio.stato = 'inviato', 1, 'completato'
    except Exception as e:  # noqa: BLE001 — l'errore SMTP va mostrato all'Admin
        riga.esito, riga.errore, invio.falliti, invio.stato = 'errore', str(e)[:300], 1, 'errori'
    riga.save()
    invio.save()
    return invio, riga


def _invia(invio_id):
    """Invio vero e proprio, una email per persona (nessuno vede gli altri indirizzi)."""
    invio = InvioEmail.objects.get(pk=invio_id)
    connessione = get_connection()
    try:
        connessione.open()
    except Exception as e:  # noqa: BLE001
        invio.destinatari.filter(esito='attesa').update(esito='errore', errore=f'Connessione SMTP: {e}'[:300])
    for riga in invio.destinatari.filter(esito='attesa').select_related('utente'):
        u = riga.utente
        try:
            _messaggio(invio.oggetto, invio.corpo, riga.email, u.nome if u else '', u.cognome if u else '',
                       connection=connessione).send(fail_silently=False)
            riga.esito = 'inviato'
        except Exception as e:  # noqa: BLE001
            riga.esito, riga.errore = 'errore', str(e)[:300]
            logger.exception('Invio email fallito a %s', riga.email)
        riga.save(update_fields=['esito', 'errore'])
    try:
        connessione.close()
    except Exception:  # noqa: BLE001
        pass
    invio.inviati = invio.destinatari.filter(esito='inviato').count()
    invio.falliti = invio.destinatari.filter(esito='errore').count()
    invio.stato = 'errori' if invio.falliti else 'completato'
    invio.save(update_fields=['inviati', 'falliti', 'stato'])


def _invia_in_background(invio_id):
    """Il thread ha la sua connessione al DB: la apre e la chiude da sé."""
    close_old_connections()
    try:
        _invia(invio_id)
    except Exception:  # noqa: BLE001
        logger.exception('Invio email %s interrotto', invio_id)
    finally:
        close_old_connections()


def avvia_invio(oggetto, corpo, filtri, utente):
    validi, _ = destinatari(filtri)
    invio = InvioEmail.objects.create(oggetto=oggetto, corpo=corpo, filtri=filtri, inviato_da=utente, totale=len(validi))
    DestinatarioInvio.objects.bulk_create([
        DestinatarioInvio(invio=invio, utente=u, email=u.email.strip(), nome=u.nome_completo) for u in validi])
    # In background: con centinaia di destinatari la richiesta web andrebbe in timeout.
    # Nei test l'invio è immediato.
    if getattr(settings, 'POSTA_INVIO_SINCRONO', 'test' in sys.argv):
        _invia(invio.id)
    else:
        # Dopo il commit: il thread deve già vedere l'invio e i destinatari salvati.
        transaction.on_commit(lambda: threading.Thread(target=_invia_in_background, args=(invio.id,), daemon=True).start())
    return invio
