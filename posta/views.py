"""Pannello Comunicazioni email: solo l'Admin. Si scrive, si scelgono i destinatari,
si prova su sé stessi e si invia a mano. Nessuna automazione."""
from datetime import timedelta

from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from stores.models import Area, Store
from users.models import Role, User

from .models import InvioEmail, ModelloEmail
from .servizi import LIMITE_GIORNALIERO, avvia_invio, destinatari, email_vera, inviati_oggi, invia_test
from .testo import pagina_html, personalizza

MAX_OGGETTO = 200


class SoloAdmin(BasePermission):
    message = "Le comunicazioni email sono riservate all'Admin."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.livello_accesso == 'admin')


def _testi(request):
    oggetto = (request.data.get('oggetto') or '').strip()
    corpo = (request.data.get('corpo') or '').strip()
    if not oggetto or not corpo:
        return None, None, Response({'detail': 'Scrivi oggetto e testo.'}, status=400)
    if len(oggetto) > MAX_OGGETTO:
        return None, None, Response({'detail': f"L'oggetto può avere al massimo {MAX_OGGETTO} caratteri."}, status=400)
    return oggetto, corpo, None


def _filtri(request):
    f = request.data.get('filtri') or {}
    return {k: list(f.get(k) or []) for k in ('livelli', 'negozi', 'aree', 'ruoli', 'utenti')}


def _persona(u):
    return {'id': u.id, 'nome': u.nome_completo, 'email': u.email, 'livello': u.get_livello_accesso_display(),
            'negozio': u.store.nome if u.store_id else ''}


class OpzioniView(APIView):
    """GET /posta/opzioni/ — voci dei filtri e contatore di oggi."""
    permission_classes = [SoloAdmin]

    def get(self, request):
        return Response({
            'livelli': [{'id': k, 'nome': v} for k, v in User.LIVELLO_CHOICES if k != 'base'],
            'negozi': [{'id': s.id, 'nome': f'{s.codice_store} {s.nome}'.strip()} for s in Store.objects.filter(is_active=True).order_by('codice_store', 'nome')],
            'aree': [{'id': a.id, 'nome': f'Area {a.numero}' + (f' – {a.area_manager_retail}' if a.area_manager_retail else '')} for a in Area.objects.order_by('numero')],
            'ruoli': [{'id': r.id, 'nome': r.nome} for r in Role.objects.order_by('nome')],
            'inviati_oggi': inviati_oggi(),
            'limite_giornaliero': LIMITE_GIORNALIERO,
            'tua_email': request.user.email,
        })


class CercaPersoneView(APIView):
    """GET /posta/persone/?q= — persone attive con una email vera, da aggiungere una per una."""
    permission_classes = [SoloAdmin]

    def get(self, request):
        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            return Response([])
        qs = User.objects.filter(is_active=True, profilo_ra=False).select_related('store')
        for parola in q.split():
            qs = qs.filter(Q(cognome__icontains=parola) | Q(nome__icontains=parola) | Q(email__icontains=parola))
        return Response([_persona(u) for u in qs.distinct().order_by('cognome', 'nome')[:20] if email_vera(u.email)])


class DestinatariView(APIView):
    """POST /posta/destinatari/ {filtri} — chi riceverà l'email e chi resta fuori (senza email vera)."""
    permission_classes = [SoloAdmin]

    def post(self, request):
        validi, esclusi = destinatari(_filtri(request))
        return Response({'totale': len(validi), 'elenco': [_persona(u) for u in validi],
                         'esclusi': len(esclusi), 'elenco_esclusi': [_persona(u) for u in esclusi[:200]]})


class AnteprimaView(APIView):
    """POST /posta/anteprima/ {oggetto, corpo} — l'email come la vedrà chi la riceve (con il tuo nome)."""
    permission_classes = [SoloAdmin]

    def post(self, request):
        oggetto = request.data.get('oggetto') or ''
        corpo = personalizza(request.data.get('corpo') or '', request.user.nome, request.user.cognome)
        return Response({'html': pagina_html(personalizza(oggetto, request.user.nome, request.user.cognome), corpo)})


class TestView(APIView):
    """POST /posta/test/ {oggetto, corpo} — prova inviata solo a te."""
    permission_classes = [SoloAdmin]

    def post(self, request):
        oggetto, corpo, errore = _testi(request)
        if errore:
            return errore
        if not email_vera(request.user.email):
            return Response({'detail': 'Il tuo profilo non ha una email vera a cui mandare la prova.'}, status=400)
        invio, riga = invia_test(oggetto, corpo, request.user)
        if riga.esito != 'inviato':
            return Response({'detail': f'Prova non inviata: {riga.errore}'}, status=502)
        return Response({'detail': f'Prova inviata a {request.user.email}.'})


class InviaView(APIView):
    """POST /posta/invia/ {oggetto, corpo, filtri, conferma: totale} — invio vero, solo a mano.
    `conferma` deve essere il numero di destinatari visto nel pannello: se nel frattempo è cambiato,
    l'invio non parte."""
    permission_classes = [SoloAdmin]

    def post(self, request):
        oggetto, corpo, errore = _testi(request)
        if errore:
            return errore
        filtri = _filtri(request)
        validi, _ = destinatari(filtri)
        if not validi:
            return Response({'detail': 'Nessun destinatario con una email vera.'}, status=400)
        if str(request.data.get('conferma')) != str(len(validi)):
            return Response({'detail': f'I destinatari sono cambiati (ora {len(validi)}): ricontrolla e conferma di nuovo.'},
                            status=409)
        invio = avvia_invio(oggetto, corpo, filtri, request.user)
        return Response({'id': invio.id, 'totale': invio.totale}, status=status.HTTP_201_CREATED)


def _riga_invio(i, oggi=None):
    stato = i.stato
    # Un invio rimasto "in corso" da più di un'ora si è interrotto (es. riavvio del server).
    if stato == 'in_corso' and i.inviato_il < timezone.now() - timedelta(hours=1):
        stato = 'interrotto'
    fatti = i.destinatari.exclude(esito='attesa').count() if stato == 'in_corso' else i.inviati + i.falliti
    return {'id': i.id, 'oggetto': i.oggetto, 'test': i.test, 'stato': stato, 'totale': i.totale,
            'inviati': i.destinatari.filter(esito='inviato').count() if stato in ('in_corso', 'interrotto') else i.inviati,
            'falliti': i.destinatari.filter(esito='errore').count() if stato in ('in_corso', 'interrotto') else i.falliti,
            'fatti': fatti, 'inviato_il': i.inviato_il,
            'inviato_da': i.inviato_da.nome_completo if i.inviato_da_id else ''}


class InviiView(APIView):
    """GET /posta/invii/ — storico degli invii (ultimi 100)."""
    permission_classes = [SoloAdmin]

    def get(self, request):
        return Response([_riga_invio(i) for i in InvioEmail.objects.select_related('inviato_da')[:100]])


class InvioDettaglioView(APIView):
    """GET /posta/invii/<id>/ — testo, filtri e destinatari con l'esito."""
    permission_classes = [SoloAdmin]

    def get(self, request, pk):
        i = get_object_or_404(InvioEmail.objects.select_related('inviato_da'), pk=pk)
        dati = _riga_invio(i)
        dati.update({'corpo': i.corpo, 'filtri': i.filtri,
                     'destinatari': list(i.destinatari.values('nome', 'email', 'esito', 'errore'))})
        return Response(dati)


class ModelliView(APIView):
    """GET/POST /posta/modelli/ — email salvate da riusare."""
    permission_classes = [SoloAdmin]

    @staticmethod
    def _dati(m):
        return {'id': m.id, 'nome': m.nome, 'oggetto': m.oggetto, 'corpo': m.corpo, 'aggiornato_il': m.aggiornato_il}

    def get(self, request):
        return Response([self._dati(m) for m in ModelloEmail.objects.all()])

    def post(self, request):
        oggetto, corpo, errore = _testi(request)
        if errore:
            return errore
        nome = (request.data.get('nome') or '').strip()[:120] or oggetto[:120]
        m = ModelloEmail.objects.create(nome=nome, oggetto=oggetto, corpo=corpo, creato_da=request.user)
        return Response(self._dati(m), status=201)


class ModelloView(APIView):
    """PUT/DELETE /posta/modelli/<id>/"""
    permission_classes = [SoloAdmin]

    def put(self, request, pk):
        m = get_object_or_404(ModelloEmail, pk=pk)
        oggetto, corpo, errore = _testi(request)
        if errore:
            return errore
        m.nome = (request.data.get('nome') or '').strip()[:120] or m.nome
        m.oggetto, m.corpo = oggetto, corpo
        m.save()
        return Response(ModelliView._dati(m))

    def delete(self, request, pk):
        get_object_or_404(ModelloEmail, pk=pk).delete()
        return Response(status=204)


class ModelliStaticiGWUView(APIView):
    """GET /posta/modelli-statici/gwu/ — le finestre di valutazione GWU aperte (o in arrivo), con le
    persone: il pannello ne ricava le grafiche da incollare nelle email (23/12/2026)."""
    permission_classes = [SoloAdmin]

    def get(self, request):
        from gwu.avvisi import finestre_valutazione
        return Response({'oggi': timezone.localdate(), 'finestre': finestre_valutazione(timezone.localdate())})
