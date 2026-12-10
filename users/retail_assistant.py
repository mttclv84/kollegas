"""Retail Assistant "leggeri" (decisione 10/12/2026).

Servono alla bacheca EHS e alle iscrizioni (es. assessment): solo cognome, nome, ruolo e
negozio, senza login, senza approvazione dell'Admin e senza automatismi. Il negozio li crea
in batteria incollando le righe da Excel e li disattiva a mano uno per uno.
Se cambiano ruolo (es. entrano nel percorso GWU) diventano profili normali (User.save).
"""
import re
import secrets
import unicodedata

from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from stores.models import Store

from .models import AuditLog, Role
from .negozio import negozio_attivo, opera_per_negozio

User = get_user_model()
RUOLO_RA = 'Retail Assistant'
MAX_RIGHE = 1000
LIVELLI_GLOBALI = ('admin', 'admin_ehs')


def norm(s):
    testo = unicodedata.normalize('NFKD', str(s or ''))
    testo = ''.join(c for c in testo if not unicodedata.combining(c))
    return ' '.join(re.sub(r'[^\w\s\'-]', ' ', testo).split()).lower()


def titolo(s):
    """'ROSSI maria' -> 'Rossi Maria' (anche con apostrofi: D'Angelo)."""
    testo = ' '.join(str(s or '').split()).lower()
    return re.sub(r"(^|[\s'’-])(\w)", lambda m: m.group(1) + m.group(2).upper(), testo)


def negozio_consentito(user, negozio_id=None):
    """Il negozio su cui si lavora: lo store/P&C il proprio, Admin e Admin EHS quello scelto."""
    if opera_per_negozio(user):
        return negozio_attivo(user)
    if user.livello_accesso in LIVELLI_GLOBALI and negozio_id:
        return Store.objects.filter(pk=negozio_id).first()
    return None


def crea_ra(cognome, nome, negozio, ruolo=None):
    ruolo = ruolo or Role.objects.get_or_create(nome=RUOLO_RA)[0]
    u = User(email=f'ra.{secrets.token_hex(6)}@ra.kollegas.it', cognome=titolo(cognome), nome=titolo(nome),
             store=negozio, ruolo=ruolo, livello_accesso='base', profilo_ra=True)
    u.set_unusable_password()
    u.save()
    return u


def leggi_righe(dati):
    """Righe incollate da Excel: 'Cognome<TAB>Nome' (o separate da ';'), oppure una lista di dict."""
    if isinstance(dati, list):
        return [(str(r.get('cognome', '')).strip(), str(r.get('nome', '')).strip()) for r in dati if isinstance(r, dict)]
    righe = []
    for riga in str(dati or '').splitlines():
        if not riga.strip():
            continue
        parti = [p.strip() for p in re.split(r'\t|;', riga)]
        if len(parti) == 1:  # "Cognome Nome" con lo spazio: la prima parola è il cognome
            pezzi = parti[0].split(' ', 1)
            parti = [pezzi[0], pezzi[1] if len(pezzi) > 1 else '']
        righe.append((parti[0], parti[1] if len(parti) > 1 else ''))
    if righe and norm(righe[0][0]) == 'cognome':
        righe = righe[1:]  # riga di intestazione copiata insieme ai dati
    return righe


def _riga(u):
    return {'id': u.id, 'cognome': u.cognome, 'nome': u.nome, 'store': u.store_id,
            'store_nome': u.store.nome if u.store else None, 'attivo': u.is_active,
            'mansioni': [m.nome for m in u.ehs_mansioni.all()], 'mansioni_ids': [m.id for m in u.ehs_mansioni.all()]}


class RetailAssistantView(APIView):
    """GET /api/retail-assistant/?negozio=<id>&disattivati=1 — i Retail Assistant del negozio
    (profili leggeri e profili normali con ruolo Retail Assistant)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        negozio = negozio_consentito(request.user, request.query_params.get('negozio'))
        if negozio is None:
            return Response({'detail': 'Scegli un negozio.'}, status=400)
        qs = (User.objects.filter(store=negozio, ruolo__nome=RUOLO_RA, is_active=request.query_params.get('disattivati') != '1')
              .select_related('store').prefetch_related('ehs_mansioni').order_by('cognome', 'nome'))
        return Response({'negozio': {'id': negozio.id, 'nome': negozio.nome}, 'persone': [_riga(u) for u in qs]})


class ImportaRetailAssistantView(APIView):
    """POST /api/retail-assistant/importa/ {negozio, righe, conferma}
    Senza conferma restituisce solo l'anteprima: da creare, già presenti, righe non valide."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        if getattr(user, 'visualizzato_da', None):
            return Response({'detail': 'Sola lettura.'}, status=403)
        negozio = negozio_consentito(user, request.data.get('negozio'))
        if negozio is None:
            return Response({'detail': 'Scegli un negozio.'}, status=400)
        righe = leggi_righe(request.data.get('righe'))
        if not righe:
            return Response({'detail': 'Incolla almeno una riga con Cognome e Nome.'}, status=400)
        if len(righe) > MAX_RIGHE:
            return Response({'detail': f'Al massimo {MAX_RIGHE} righe per volta.'}, status=400)

        presenti = {}
        for u in User.objects.filter(is_active=True).select_related('store', 'ruolo'):
            presenti.setdefault(norm(f'{u.cognome} {u.nome}'), []).append(u)
        da_creare, gia_presenti, non_valide, altrove, viste = [], [], [], [], set()
        for cognome, nome in righe:
            chiave = norm(f'{cognome} {nome}')
            if not norm(cognome) or not norm(nome):
                non_valide.append({'cognome': cognome, 'nome': nome, 'motivo': 'manca il cognome o il nome'})
                continue
            if chiave in viste:
                non_valide.append({'cognome': cognome, 'nome': nome, 'motivo': 'ripetuto nell\'elenco'})
                continue
            viste.add(chiave)
            stessi = presenti.get(chiave, [])
            qui = [u for u in stessi if u.store_id == negozio.id]
            if qui:
                gia_presenti.append({'cognome': qui[0].cognome, 'nome': qui[0].nome, 'ruolo': qui[0].ruolo.nome if qui[0].ruolo else None})
                continue
            riga = {'cognome': titolo(cognome), 'nome': titolo(nome)}
            if stessi:
                riga['anche_in'] = ', '.join(sorted({u.store.nome for u in stessi if u.store}))
                altrove.append(riga)
            da_creare.append(riga)

        esito = {'negozio': negozio.nome, 'da_creare': da_creare, 'gia_presenti': gia_presenti,
                 'non_valide': non_valide, 'omonimi_altri_negozi': len(altrove), 'creati': 0}
        if not request.data.get('conferma') or not da_creare:
            return Response(esito)
        ruolo = Role.objects.get_or_create(nome=RUOLO_RA)[0]
        with transaction.atomic():
            for r in da_creare:
                crea_ra(r['cognome'], r['nome'], negozio, ruolo)
            AuditLog.objects.create(actor=user, azione='crea', target_tipo='Retail Assistant', target_id=negozio.id,
                                    target_repr=negozio.nome, dettaglio=f'{len(da_creare)} Retail Assistant creati in batteria')
        esito['creati'] = len(da_creare)
        return Response(esito, status=201)


class StatoRetailAssistantView(APIView):
    """POST /api/retail-assistant/<id>/stato/ {attivo} — disattivazione (o riattivazione) manuale."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        user = request.user
        if getattr(user, 'visualizzato_da', None):
            return Response({'detail': 'Sola lettura.'}, status=403)
        persona = get_object_or_404(User, pk=pk, ruolo__nome=RUOLO_RA)
        negozio = negozio_consentito(user, persona.store_id)
        if negozio is None or negozio.id != persona.store_id:
            return Response({'detail': 'La persona non è del tuo negozio.'}, status=403)
        persona.is_active = bool(request.data.get('attivo'))
        persona.save(update_fields=['is_active'])
        AuditLog.objects.create(actor=user, azione='riattiva' if persona.is_active else 'disattiva', target_tipo='Retail Assistant',
                                target_id=persona.id, target_repr=persona.nome_completo, dettaglio=f'Negozio {negozio.nome}')
        return Response(_riga(persona))
