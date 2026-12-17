"""PIN personale dell'Area Riservata.

- Ognuno crea il suo PIN di 6 cifre al primo ingresso; è salvato cifrato (come le password).
- Una verifica riuscita vale 8 ore su quel browser e scade prima dopo 30 minuti senza usare
  l'Area Riservata. Il browser manda la chiave della verifica nell'header X-Pin.
- 5 PIN sbagliati: Area Riservata bloccata per 15 minuti. Tutto finisce nell'Audit Log.
- PIN dimenticato: richiesta all'Admin, che lo azzera. Il PIN di un Admin lo azzera un altro Admin
  (mai sé stesso, né con la sola password: chi ruba la password non deve poter aggirare il PIN).
- Admin e Admin EHS (13/12/2026): il PIN serve per entrare in tutta Kollegas, subito dopo la password.
"""
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.models import AuditLog

from .models import PinAreaRiservata, RichiestaResetPin, SessionePin

DURATA = timedelta(hours=8)
INATTIVITA = timedelta(minutes=30)
MAX_TENTATIVI = 5
BLOCCO = timedelta(minutes=15)


class PinRichiesto(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = 'pin_richiesto'

    def __init__(self):
        super().__init__({'detail': "Inserisci il PIN dell'Area Riservata.", 'code': 'pin_richiesto'})


def _attivo():
    return getattr(settings, 'PIN_AREA_RISERVATA', True)


def sessione_valida(request):
    """La verifica del PIN di questo browser, se ancora valida (e ne rinnova l'uso)."""
    return _sessione_di(request.user, request.META.get('HTTP_X_PIN', ''))


def _sessione_di(user, chiave):
    if not chiave or not user.is_authenticated:
        return None
    s = SessionePin.objects.filter(utente=user, chiave=chiave).first()
    if not s:
        return None
    ora = timezone.now()
    if ora - s.creata_il > DURATA or ora - s.ultimo_uso > INATTIVITA:
        s.delete()
        return None
    if ora - s.ultimo_uso > timedelta(seconds=60):
        SessionePin.objects.filter(pk=s.pk).update(ultimo_uso=ora)
    return s


def controlla_pin(request):
    """Da chiamare nei permessi dell'Area Riservata, dopo aver verificato l'accesso."""
    if not _attivo() or getattr(request.user, 'visualizzato_da', None):
        return True  # "Visualizza come" dell'Admin: sola lettura, il PIN non è della persona
    if sessione_valida(request) is None:
        raise PinRichiesto()
    return True


# ---------------------------------------------------------------- Area EHS (12/12/2026)
# Stesso PIN dell'Area Riservata anche per le pagine EHS, per tutti i profili tranne i fornitori.
# Una verifica vale per entrambe le aree. Restano libere solo le chiamate EHS che servono
# fuori dall'area EHS: i contatori del menu e le pagine Retail Assistant, Gestione Partecipanti
# e Corsi disattivati.
LIVELLI_SENZA_PIN_EHS = ('fornitore',)
ESENTI_PIN_EHS = (
    (re.compile(r'^/api/ehs/richieste-inserimento/$'), ('GET',)),
    (re.compile(r'^/api/ehs/archivio-documenti/$'), ('GET',)),
    (re.compile(r'^/api/ehs/verifica-partecipante/$'), None),
    # Dati attestato da Gestione Partecipanti (17/12/2026): qui non si leggono mai i valori.
    (re.compile(r'^/api/ehs/dati-attestato/$'), None),
    (re.compile(r'^/api/ehs/mansioni/$'), None),
    (re.compile(r'^/api/ehs/persone/\d+/mansioni/$'), None),
    (re.compile(r'^/api/ehs/corsi/(\d+/)?$'), None),
)


def pin_ehs_richiesto(request, user):
    """True se questa chiamata all'area EHS deve avere una verifica del PIN valida."""
    if not _attivo() or not request.path.startswith('/api/ehs/'):
        return False
    if getattr(user, 'visualizzato_da', None) or user.livello_accesso in LIVELLI_SENZA_PIN_EHS:
        return False
    for regola, metodi in ESENTI_PIN_EHS:
        if regola.match(request.path) and (metodi is None or request.method in metodi):
            return False
    return True


# ---------------------------------------------------------------- Ingresso (13/12/2026)
# Admin e Admin EHS: dopo la password serve il PIN per qualunque chiamata, non solo nelle due aree.
# Restano libere solo quelle che servono a entrare: login e cambio password, il proprio profilo,
# lo stato del PIN, crearlo, verificarlo, uscire e chiedere il reset.
LIVELLI_PIN_ALL_INGRESSO = ('admin', 'admin_ehs')
ESENTI_PIN_INGRESSO = re.compile(r'^/api/(auth/.*|me/|gwu/pin/(crea/|verifica/|esci/|dimenticato/)?)$')


def pin_ingresso_richiesto(request, user):
    if not _attivo() or not request.path.startswith('/api/') or getattr(user, 'visualizzato_da', None):
        return False
    return user.livello_accesso in LIVELLI_PIN_ALL_INGRESSO and not ESENTI_PIN_INGRESSO.match(request.path)


def controlla_pin_ehs(request, user):
    """Chiamata dall'autenticazione JWT: ferma le chiamate EHS senza PIN verificato, e ogni
    chiamata di Admin e Admin EHS senza PIN verificato."""
    if not (pin_ingresso_richiesto(request, user) or pin_ehs_richiesto(request, user)):
        return
    if _sessione_di(user, request.META.get('HTTP_X_PIN', '')) is None:
        raise PinRichiesto()


def _log(attore, azione, utente, dettaglio):
    AuditLog.objects.create(actor=attore, azione=azione, target_tipo='PIN Area Riservata',
                            target_id=utente.id, target_repr=utente.nome_completo, dettaglio=dettaglio)


def _nuova_sessione(user):
    SessionePin.objects.filter(utente=user, creata_il__lt=timezone.now() - DURATA).delete()
    return SessionePin.objects.create(utente=user, chiave=secrets.token_urlsafe(32), ultimo_uso=timezone.now()).chiave


def pin_debole(pin):
    if len(set(pin)) == 1:
        return True
    return pin in '0123456789' or pin in '9876543210'


class AdminSenzaPin(BasePermission):
    """Gestione dei PIN (richieste, azzera): solo Admin, senza chiedere a sua volta il PIN."""
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.livello_accesso == 'admin' \
            and not getattr(request.user, 'visualizzato_da', None)


class StatoPinView(APIView):
    """GET /api/gwu/pin/ → se il PIN c'è, se questo browser è già verificato, eventuale blocco."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        u = request.user
        pin = PinAreaRiservata.objects.filter(utente=u).first()
        bloccato = pin.bloccato_fino if pin and pin.bloccato_fino and pin.bloccato_fino > timezone.now() else None
        return Response({
            'attivo': _attivo() and not getattr(u, 'visualizzato_da', None),
            'ha_pin': bool(pin),
            'verificato': sessione_valida(request) is not None,
            'bloccato_fino': bloccato,
            'reset_in_attesa': RichiestaResetPin.objects.filter(utente=u, stato='pending').exists(),
            'serve_in_ehs': u.livello_accesso not in LIVELLI_SENZA_PIN_EHS,
            'serve_all_ingresso': u.livello_accesso in LIVELLI_PIN_ALL_INGRESSO,
        })


class CreaPinView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        u = request.user
        if getattr(u, 'visualizzato_da', None):
            return Response({'detail': 'Sola lettura.'}, status=403)
        if PinAreaRiservata.objects.filter(utente=u).exists():
            return Response({'detail': 'Hai già un PIN. Se lo hai dimenticato, usa "Ho dimenticato il PIN".'}, status=400)
        pin, conferma = str(request.data.get('pin', '')), str(request.data.get('conferma', ''))
        if not re.fullmatch(r'\d{6}', pin):
            return Response({'detail': 'Il PIN deve essere di 6 cifre.'}, status=400)
        if pin != conferma:
            return Response({'detail': 'I due PIN non coincidono.'}, status=400)
        if pin_debole(pin):
            return Response({'detail': 'PIN troppo semplice: evita cifre tutte uguali o in sequenza.'}, status=400)
        PinAreaRiservata.objects.create(utente=u, pin_hash=make_password(pin))
        _log(u, 'crea', u, 'PIN dell\'Area Riservata creato')
        return Response({'chiave': _nuova_sessione(u)}, status=201)


class VerificaPinView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        u = request.user
        pin = PinAreaRiservata.objects.filter(utente=u).first()
        if not pin:
            return Response({'detail': 'Devi prima creare il tuo PIN.', 'code': 'pin_da_creare'}, status=400)
        ora = timezone.now()
        if pin.bloccato_fino and pin.bloccato_fino > ora:
            return Response({'detail': 'Troppi tentativi sbagliati: riprova più tardi.', 'bloccato_fino': pin.bloccato_fino}, status=429)
        if not check_password(str(request.data.get('pin', '')), pin.pin_hash):
            pin.tentativi += 1
            rimasti = MAX_TENTATIVI - pin.tentativi
            if rimasti <= 0:
                pin.tentativi, pin.bloccato_fino = 0, ora + BLOCCO
                pin.save(update_fields=['tentativi', 'bloccato_fino'])
                _log(u, 'accesso_fallito', u, f'Area Riservata bloccata per {int(BLOCCO.total_seconds() // 60)} minuti dopo {MAX_TENTATIVI} PIN sbagliati')
                return Response({'detail': 'Troppi tentativi sbagliati: Area Riservata bloccata per 15 minuti.', 'bloccato_fino': pin.bloccato_fino}, status=429)
            pin.save(update_fields=['tentativi'])
            _log(u, 'accesso_fallito', u, 'PIN dell\'Area Riservata sbagliato')
            return Response({'detail': f'PIN sbagliato. Tentativi rimasti: {rimasti}.', 'rimasti': rimasti}, status=400)
        pin.tentativi, pin.bloccato_fino = 0, None
        pin.save(update_fields=['tentativi', 'bloccato_fino'])
        _log(u, 'accesso', u, 'Accesso all\'Area Riservata con PIN')
        return Response({'chiave': _nuova_sessione(u)})


class EsciPinView(APIView):
    """All'uscita (logout) la verifica di questo browser viene cancellata."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        chiave = request.META.get('HTTP_X_PIN', '')
        if chiave:
            SessionePin.objects.filter(utente=request.user, chiave=chiave).delete()
        return Response(status=204)


def azzera_pin(utente, admin):
    PinAreaRiservata.objects.filter(utente=utente).delete()
    SessionePin.objects.filter(utente=utente).delete()
    RichiestaResetPin.objects.filter(utente=utente, stato='pending').update(stato='azzerato', gestita_da=admin, gestita_il=timezone.now())


class DimenticatoView(APIView):
    """Richiesta di reset del PIN, per tutti: la gestisce l'Admin (per un Admin, un altro Admin)."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        u = request.user
        if getattr(u, 'visualizzato_da', None):
            return Response({'detail': 'Sola lettura.'}, status=403)
        if u.livello_accesso == 'admin':
            if not RichiestaResetPin.objects.filter(utente=u, stato='pending').exists():
                RichiestaResetPin.objects.create(utente=u)
                _log(u, 'crea', u, 'Richiesta di reset del PIN')
            return Response({'detail': 'Richiesta inviata: il tuo PIN lo può azzerare solo un altro Admin.'}, status=201)
        if not RichiestaResetPin.objects.filter(utente=u, stato='pending').exists():
            RichiestaResetPin.objects.create(utente=u)
            _log(u, 'crea', u, 'Richiesta di reset del PIN')
        return Response({'detail': "Richiesta inviata all'Admin: ti avviserà quando il PIN è azzerato."}, status=201)


class RichiesteResetPinView(APIView):
    """Admin: elenco delle richieste in attesa, e azzera / rifiuta."""
    permission_classes = [AdminSenzaPin]

    def get(self, request):
        return Response([{
            'id': r.id, 'utente': r.utente_id, 'nome': r.utente.nome_completo, 'email': r.utente.email,
            'livello': r.utente.get_livello_accesso_display(), 'creata_il': r.creata_il,
        } for r in RichiestaResetPin.objects.filter(stato='pending').exclude(utente=request.user).select_related('utente')])

    def post(self, request, pk):
        r = RichiestaResetPin.objects.filter(pk=pk, stato='pending').select_related('utente').first()
        if not r:
            return Response({'detail': 'Richiesta non trovata o già gestita.'}, status=404)
        if r.utente_id == request.user.id:
            return Response({'detail': 'Il tuo PIN lo può azzerare solo un altro Admin.'}, status=403)
        if request.data.get('azione') == 'rifiuta':
            r.stato, r.gestita_da, r.gestita_il = 'rifiutata', request.user, timezone.now()
            r.save()
            _log(request.user, 'modifica', r.utente, 'Richiesta di reset del PIN rifiutata')
            return Response({'detail': 'Richiesta rifiutata.'})
        azzera_pin(r.utente, request.user)
        _log(request.user, 'modifica', r.utente, 'PIN dell\'Area Riservata azzerato su richiesta')
        return Response({'detail': f'PIN di {r.utente.nome_completo} azzerato.'})


class AzzeraPinView(APIView):
    """Admin: azzera il PIN di una persona anche senza richiesta (es. da Gestione Account)."""
    permission_classes = [AdminSenzaPin]

    def post(self, request):
        utente = get_user_model().objects.filter(pk=request.data.get('utente')).first()
        if not utente:
            return Response({'detail': 'Profilo non trovato.'}, status=404)
        if utente.id == request.user.id:
            return Response({'detail': 'Il tuo PIN lo può azzerare solo un altro Admin.'}, status=403)
        if not PinAreaRiservata.objects.filter(utente=utente).exists():
            return Response({'detail': f'{utente.nome_completo} non ha ancora un PIN.'}, status=400)
        azzera_pin(utente, request.user)
        _log(request.user, 'modifica', utente, 'PIN dell\'Area Riservata azzerato dall\'Admin')
        return Response({'detail': f'PIN di {utente.nome_completo} azzerato.'})
