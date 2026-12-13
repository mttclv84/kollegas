"""Valutazioni GWU dei P&C BP (decisioni dell'utente del 10/12/2026).

- Ogni P&C BP vede solo le persone con negozio di partenza tra i suoi negozi (anche dopo che si
  sono spostate: è lo storico del negozio). Nei 12 mesi le valuta, poi le trova nello Storico.
- VALUTA si attiva 40 giorni prima della fine di una fase e resta attivo finché la valutazione non
  si blocca, e comunque mai dalla data del trasferimento definitivo in poi:
  - fase RA (solo EST, fine del 3° mese): esito + commento;
  - TM in training (nomina): esito + store consigliato (alto/medio/basso flusso) + commento.
- La valutazione si può rifare finché gli Area Manager non salvano e bloccano l'edizione
  (BloccoDestinazioni); poi per cambiarla si chiede lo sblocco all'Admin.
- Un esito negativo riporta la persona a Retail Assistant dal 1° del mese successivo."""
import datetime

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from . import regole
from .models import BloccoDestinazioni, PercorsoGWU
from .services import applica_automatismi

ESITI_VALUTAZIONE = [v for v, _ in PercorsoGWU.ESITO_CHOICES if v != 'na']

from .pin import controlla_pin  # noqa: E402


def e_bp(user):
    return user.is_authenticated and user.livello_accesso in ('pcbp', 'storemgr')


class SoloBP(BasePermission):
    message = 'Sezione riservata ai P&C BP.'

    def has_permission(self, request, view):
        return e_bp(request.user) and controlla_pin(request)


def percorsi_del_bp(user):
    # Solo il negozio selezionato in alto (non tutti quelli che gestisce), per non confondersi.
    from users.negozio import negozio_attivo_id
    return (PercorsoGWU.objects.filter(store_partenza_id=negozio_attivo_id(user))
            .select_related('utente', 'utente__ruolo', 'utente__store', 'store_partenza', 'store_destinazione',
                            'valutazione_ra_da', 'valutazione_tm_da'))


def blocco_di(p):
    return BloccoDestinazioni.objects.filter(edizione=p.edizione, provenienza=p.provenienza,
                                             data_nomina=p.data_nomina).first()


def apertura_ra(p):
    return p.fine_fase_ra - datetime.timedelta(days=regole.GIORNI_PREAVVISO_FEEDBACK)


GIORNI_VALUTA_RA_DOPO_TMT = 15


def chiusura_ra(p):
    """La valutazione RA si chiude 15 giorni dopo l'inizio del TM in training (EST)."""
    return regole.inizio_tm_training(p.data_start, p.provenienza) + datetime.timedelta(days=GIORNI_VALUTA_RA_DOPO_TMT)


def stato_valutazione(p, oggi, blocco):
    """Cosa può fare oggi il BP su questa persona."""
    storico = p.in_storico(oggi)
    bloccata = blocco is not None
    ra_aperta = p.provenienza == 'EST' and apertura_ra(p) <= oggi < chiusura_ra(p)
    tm_aperta = oggi >= p.data_richiesta_feedback and (p.provenienza == 'INT' or p.esito_ra == 'positivo')
    # Dalla data del trasferimento definitivo (1° del mese dopo la nomina) VALUTA sparisce per sempre.
    entro_trasferimento = oggi < p.scadenza_trasferimento
    liberi = not storico and not bloccata and p.utente_id is not None and entro_trasferimento
    return {
        'valuta_ra': liberi and ra_aperta and p.esito_tm_training == '',
        'valuta_tm': liberi and tm_aperta,
        'ra_dal': apertura_ra(p) if p.provenienza == 'EST' else None,
        'ra_fino_al': chiusura_ra(p) if p.provenienza == 'EST' else None,
        'tm_dal': p.data_richiesta_feedback,
        'bloccata': bloccata and not storico and entro_trasferimento,  # dopo il trasferimento niente sblocco
        'sblocco_richiesto': bool(blocco and blocco.stato == 'richiesta'),
    }


class ValutazioneSerializer(serializers.ModelSerializer):
    store_partenza_nome = serializers.CharField(source='store_partenza.nome', read_only=True, default='')
    store_destinazione_nome = serializers.CharField(source='store_destinazione.nome', read_only=True, default='')
    utente_ruolo = serializers.CharField(source='utente.ruolo.nome', read_only=True, default='')
    utente_store = serializers.CharField(source='utente.store.nome', read_only=True, default='')
    utente_attivo = serializers.BooleanField(source='utente.is_active', read_only=True, default=None)
    valutazione_ra_da_nome = serializers.CharField(source='valutazione_ra_da.nome_completo', read_only=True, default='')
    valutazione_tm_da_nome = serializers.CharField(source='valutazione_tm_da.nome_completo', read_only=True, default='')
    esito_finale = serializers.CharField(read_only=True)

    class Meta:
        model = PercorsoGWU
        fields = ['id', 'utente', 'cognome', 'nome', 'edizione', 'ruolo_target', 'provenienza', 'store_partenza',
                  'store_partenza_nome', 'data_start', 'data_nomina', 'esito_ra', 'esito_tm_training', 'esito_finale',
                  'commento_ra', 'commento_tm', 'store_consigliato', 'valutazione_ra_da_nome', 'valutazione_ra_il',
                  'valutazione_tm_da_nome', 'valutazione_tm_il', 'downgrade_dal', 'esito_applicato',
                  'store_destinazione_nome', 'utente_ruolo', 'utente_store', 'utente_attivo']


def righe(percorsi, oggi):
    blocchi = {(b.edizione, b.provenienza, b.data_nomina): b for b in BloccoDestinazioni.objects.all()}
    dati = []
    for p, riga in zip(percorsi, ValutazioneSerializer(percorsi, many=True).data):
        riga.update(stato_valutazione(p, oggi, blocchi.get((p.edizione, p.provenienza, p.data_nomina))))
        riga['fase'] = p.fase(oggi)
        riga['in_storico'] = p.in_storico(oggi)
        riga['scadenza_trasferimento'] = p.scadenza_trasferimento
        riga['mese_percorso'] = (regole.mese_della_fase(p.provenienza, p.data_start, oggi)
                                 if riga['fase'] in ('ra', 'tm_training') else None)
        dati.append(riga)
    return dati


class ValutazioniView(APIView):
    """GET /gwu/valutazioni/?storico=1 — le persone dei negozi del P&C BP.
    ?tutte=1 (13/12/2026): in corso e storico insieme, per la Full list che li mostra in un'unica tabella.
    L'SM vede gli esiti ma non valuta e non chiede sblocchi (sola lettura)."""
    permission_classes = [SoloBP]

    def get(self, request):
        oggi = timezone.localdate()
        tutte = request.query_params.get('tutte') == '1'
        storico = request.query_params.get('storico') == '1'
        percorsi = [p for p in percorsi_del_bp(request.user).order_by('-data_start', 'cognome')
                    if tutte or p.in_storico(oggi) == storico]
        dati = righe(percorsi, oggi)
        if request.user.livello_accesso == 'storemgr':
            for riga in dati:
                riga.update(valuta_ra=False, valuta_tm=False, bloccata=False)
        return Response(dati)


class ValutaView(APIView):
    """POST /gwu/valutazioni/<id>/valuta/ {fase: 'ra'|'tm', esito, commento, store_consigliato}."""
    permission_classes = [SoloBP]

    @transaction.atomic
    def post(self, request, pk):
        oggi = timezone.localdate()
        p = get_object_or_404(percorsi_del_bp(request.user), pk=pk)
        stato = stato_valutazione(p, oggi, blocco_di(p))
        fase = request.data.get('fase')
        esito = request.data.get('esito')
        if fase not in ('ra', 'tm') or not stato[f'valuta_{fase}']:
            raise PermissionDenied('Valutazione non disponibile adesso (prima dei 40 giorni, edizione bloccata '
                                   'o percorso nello Storico).')
        if esito not in ESITI_VALUTAZIONE:
            return Response({'detail': "Scegli l'esito."}, status=status.HTTP_400_BAD_REQUEST)
        commento = (request.data.get('commento') or '').strip()
        if fase == 'ra':
            p.esito_ra, p.commento_ra = esito, commento
            p.valutazione_ra_da, p.valutazione_ra_il = request.user, timezone.now()
        else:
            consigliato = request.data.get('store_consigliato') or ''
            if esito == 'positivo' and consigliato not in dict(PercorsoGWU.FLUSSO_CHOICES):
                return Response({'detail': 'Scegli lo store consigliato (alto, medio o basso flusso).'},
                                status=status.HTTP_400_BAD_REQUEST)
            p.esito_tm_training, p.commento_tm = esito, commento
            p.store_consigliato = consigliato if esito == 'positivo' else ''
            p.valutazione_tm_da, p.valutazione_tm_il = request.user, timezone.now()
        p.save()
        applica_automatismi(p, autore=request.user)
        return Response(righe([p], oggi)[0])


class SbloccoValutazioneView(APIView):
    """POST /gwu/valutazioni/<id>/sblocco/ {motivo} — l'edizione è bloccata: si chiede all'Admin di
    riaprirla (riapre anche le destinazioni)."""
    permission_classes = [SoloBP]

    def post(self, request, pk):
        p = get_object_or_404(percorsi_del_bp(request.user), pk=pk)
        blocco = blocco_di(p)
        if blocco is None or blocco.stato != 'bloccato':
            raise PermissionDenied('Edizione non bloccata, o sblocco già richiesto.')
        blocco.stato = 'richiesta'
        blocco.richiesta_da = request.user
        blocco.richiesta_il = timezone.now()
        blocco.motivo = f'[Valutazione {p.cognome} {p.nome}] ' + (request.data.get('motivo') or '').strip()[:250]
        blocco.save(update_fields=['stato', 'richiesta_da', 'richiesta_il', 'motivo'])
        return Response({'sblocco_richiesto': True})
