"""Sezione riservata "Percorsi GWU RA-TM".

- Sezione completa: Admin e le persone a cui l'Admin l'ha sbloccata (User.accesso_gwu).
  Chi è abilitato vede tutto e modifica.
- Pagina "Destinazioni GWU": anche tutti gli Area Manager. Vedono solo chi ha esito
  positivo e inseriscono il negozio di destinazione.
- Il segnale "TM in training" accanto ai nomi lo vedono tutti.
- Full list GWU (tutte le edizioni, anche in corso) e Analytics GWU: anche Area Manager e HO,
  in sola consultazione (12/12/2026). L'Excel della Full list lo scarica solo l'Admin."""
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from stores.models import Store
from users.models import Role, User

from .destinazioni import da_destinare, gruppi, gruppo_di, ha_sezione, trova_gruppo
from .excel import excel_feedback, excel_percorsi
from .models import BloccoDestinazioni, ComunicazioneDestinazioni, ConfigurazioneGWU, PercorsoGWU, chiave_gruppo
from .serializers import DestinazioneSerializer, PercorsoGWUSerializer
from .pin import controlla_pin
from matrix.services import ha_matrix
from matrix.previsionale import ha_previsionale
from .services import RUOLO_PERCORSO, applica_automatismi, attiva_se_in_percorso, fasi_in_corso


def ha_destinazioni(user):
    return ha_sezione(user) or (user.is_authenticated and user.livello_accesso == 'area')


# Livelli che vedono Full list e Analytics GWU in sola consultazione (decisione del 12/12/2026).
LIVELLI_SOLA_VISIONE_GWU = ('area', 'ho')


def sola_visione_gwu(user):
    return getattr(user, 'livello_accesso', None) in LIVELLI_SOLA_VISIONE_GWU


# P&C BP e SM (13/12/2026): Full list e Analytics solo con le persone partite dal negozio scelto in alto.
LIVELLI_GWU_DEL_NEGOZIO = ('pcbp', 'storemgr')


def gwu_del_negozio(user):
    return getattr(user, 'livello_accesso', None) in LIVELLI_GWU_DEL_NEGOZIO


def partenza_consentita(user):
    """Per BP e SM l'id del negozio scelto in alto (solo le persone partite da lì); per gli altri None."""
    if not gwu_del_negozio(user):
        return None
    from users.negozio import negozio_attivo_id
    return negozio_attivo_id(user) or 0


def ha_full_list(user):
    return ha_sezione(user) or (user.is_authenticated and (sola_visione_gwu(user) or gwu_del_negozio(user)))


class AccessoSezione(BasePermission):
    message = 'Sezione Percorsi GWU RA-TM non abilitata per il tuo profilo.'

    def has_permission(self, request, view):
        return ha_sezione(request.user) and controlla_pin(request)


class AccessoDestinazioni(BasePermission):
    def has_permission(self, request, view):
        return ha_destinazioni(request.user) and controlla_pin(request)


class AccessoFullList(BasePermission):
    """Full list GWU: la sezione, più Area Manager e HO in sola consultazione (solo GET)."""
    message = 'Full list GWU non disponibile per il tuo profilo.'

    def has_permission(self, request, view):
        if not ha_full_list(request.user):
            return False
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            return False
        return controlla_pin(request)


class SoloAdmin(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.livello_accesso == 'admin' and controlla_pin(request)


def _queryset():
    return PercorsoGWU.objects.select_related(
        'utente', 'utente__ruolo', 'utente__store', 'store_partenza', 'store_destinazione',
        'destinazione_inserita_da', 'valutazione_ra_da', 'valutazione_tm_da')


def prossima_matricola():
    """Stessa numerazione di Gestione Account (conta anche le richieste di creazione in attesa)."""
    from users.views import prossima_matricola_libera
    return prossima_matricola_libera()


def crea_profilo(cognome, nome, sesso, store, attivo=True, codice=None, ruolo=None):
    """Profilo Kollegas per chi entra nel percorso e non c'è ancora (livello Base).
    L'import passa matricola e ruolo già pronti, per non rileggerli a ogni profilo."""
    codice = codice or prossima_matricola()
    utente = User(cognome=cognome, nome=nome, email=f'{codice}@kollegas.it', codice_matricola=codice,
                  sesso=sesso if sesso in ('M', 'F') else 'NS', livello_accesso='base', store=store,
                  ruolo=ruolo or Role.objects.get_or_create(nome=RUOLO_PERCORSO)[0], is_active=attivo)
    utente.set_unusable_password()
    utente.save()
    return utente


def ha_analytics(user):
    return (getattr(user, 'livello_accesso', None) == 'admin' or bool(getattr(user, 'accesso_gwu_analytics', False))
            or sola_visione_gwu(user) or gwu_del_negozio(user))


class AccessoAnalytics(BasePermission):
    message = "Non hai accesso all'Analytics GWU."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and ha_analytics(request.user)) and controlla_pin(request)


class AccessoView(APIView):
    """GET /gwu/accesso/ — cosa può vedere chi è collegato (per menu e pagine)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        config = ConfigurazioneGWU.get()
        sezione = ha_sezione(request.user)
        return Response({
            'sezione': sezione,
            'full_list': ha_full_list(request.user),
            'excel_full_list': request.user.livello_accesso == 'admin',
            'destinazioni': ha_destinazioni(request.user),
            'valutazioni': request.user.livello_accesso in ('pcbp', 'storemgr'),
            'gestione_accessi': request.user.livello_accesso == 'admin',
            'analytics': ha_analytics(request.user),
            'matrix': ha_matrix(request.user),
            'mapping_previsionale': ha_previsionale(request.user),
            'link_sharepoint': config.link_sharepoint if sezione else '',
            # Pallino nel menu: richieste di sblocco delle destinazioni da decidere (Admin).
            'sblocchi_in_attesa': (BloccoDestinazioni.objects.filter(stato='richiesta').count()
                                   if request.user.livello_accesso == 'admin' else 0),
        })


class FasiView(APIView):
    """GET /gwu/fasi/ — {id utente: 'ra' | 'tm_training'}: chi oggi è in percorso."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({str(k): v for k, v in fasi_in_corso().items()})


class PercorsoListCreateView(generics.ListCreateAPIView):
    permission_classes = [AccessoSezione]
    serializer_class = PercorsoGWUSerializer
    pagination_class = None

    def get_queryset(self):
        qs = _queryset()
        p = self.request.query_params
        if p.get('fy'):
            qs = qs.filter(fy=p['fy'])
        if p.get('edizione'):
            qs = qs.filter(edizione=p['edizione'])
        if p.get('q'):
            for parola in p['q'].split():
                qs = qs.filter(Q(cognome__icontains=parola) | Q(nome__icontains=parola))
        return qs

    @transaction.atomic
    def perform_create(self, serializer):
        dati = serializer.validated_data
        if dati.pop('crea_profilo', False) and not dati.get('utente'):
            dati['utente'] = crea_profilo(dati['cognome'], dati['nome'], dati.get('sesso', ''),
                                          dati.get('store_partenza'))
        percorso = serializer.save()
        attiva_se_in_percorso(percorso)
        applica_automatismi(percorso, autore=self.request.user)


MESSAGGIO_STORICO = 'Percorso nello Storico GWU (oltre 12 mesi dall\'inizio): sola consultazione.'


def blocca_se_storico(percorso):
    """Circuito chiuso: i percorsi si modificano solo nei 12 mesi; poi sono sola consultazione."""
    if percorso.in_storico(timezone.localdate()):
        raise PermissionDenied(MESSAGGIO_STORICO)


class PercorsoDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [AccessoSezione]
    serializer_class = PercorsoGWUSerializer

    def get_queryset(self):
        return _queryset()

    def get_object(self):
        percorso = super().get_object()
        if self.request.method not in ('GET', 'HEAD', 'OPTIONS'):
            blocca_se_storico(percorso)
        return percorso

    @transaction.atomic
    def perform_update(self, serializer):
        serializer.validated_data.pop('crea_profilo', None)
        prima = serializer.instance.store_destinazione_id
        percorso = serializer.save()
        if percorso.store_destinazione_id != prima:
            percorso.destinazione_inserita_da = self.request.user
            percorso.destinazione_inserita_il = timezone.now()
            percorso.save(update_fields=['destinazione_inserita_da', 'destinazione_inserita_il'])
        # Niente riattivazione qui: un profilo disattivato a mano (es. eliminazione chiesta dal negozio)
        # resta disattivato anche se poi si aggiorna il suo percorso.
        applica_automatismi(percorso, autore=self.request.user)

    def perform_destroy(self, instance):
        if self.request.user.livello_accesso != 'admin':
            raise PermissionDenied("Solo l'Admin può eliminare un percorso.")
        instance.delete()


class PercorsiExcelView(APIView):
    """GET /gwu/percorsi/excel/ — tutto l'elenco (con gli stessi filtri della pagina)."""
    permission_classes = [AccessoSezione]

    def get(self, request):
        from users.audit import log_download
        vista = PercorsoListCreateView()
        vista.request = request
        log_download(request.user, 'Percorsi GWU RA-TM', 'Elenco completo (Excel)')
        return excel_percorsi(vista.get_queryset(), 'Percorsi_GWU_RA-TM')


def da_chiedere_feedback(oggi=None):
    """Chi è a 40 giorni (o meno) dalla nomina e non ha ancora l'esito finale."""
    oggi = oggi or timezone.localdate()
    risultato = []
    for p in _queryset().filter(data_start__lte=oggi, data_nomina__gte=oggi - timezone.timedelta(days=60)):
        if not p.esito_finale and not p.esito_negativo and oggi >= p.data_richiesta_feedback and not p.in_storico(oggi):
            risultato.append(p)
    return sorted(risultato, key=lambda p: (p.data_nomina, p.store_partenza.nome if p.store_partenza else '',
                                            p.cognome))


class FeedbackView(APIView):
    """GET /gwu/feedback/ — la lista da chiedere ai negozi."""
    permission_classes = [AccessoSezione]

    def get(self, request):
        return Response(PercorsoGWUSerializer(da_chiedere_feedback(), many=True).data)


class FeedbackExcelView(APIView):
    """GET /gwu/feedback/excel/ — l'Excel da girare ai negozi (si segna la data della richiesta)."""
    permission_classes = [AccessoSezione]

    def get(self, request):
        from users.audit import log_download
        percorsi = da_chiedere_feedback()
        oggi = timezone.localdate()
        PercorsoGWU.objects.filter(pk__in=[p.pk for p in percorsi], feedback_richiesto_il__isnull=True) \
            .update(feedback_richiesto_il=oggi)
        log_download(request.user, 'Percorsi GWU RA-TM', f'Richiesta esiti ai negozi ({len(percorsi)} persone)')
        return excel_feedback(percorsi, f'Richiesta_esiti_GWU_{oggi:%Y%m%d}')


class DestinazioniView(APIView):
    """GET /gwu/destinazioni/ — i blocchi (edizione + INT/EST) visibili oggi, con le persone."""
    permission_classes = [AccessoDestinazioni]

    def get(self, request):
        dati = []
        for g in gruppi(request.user):
            persone = g.pop('persone')
            righe = DestinazioneSerializer(persone, many=True).data
            for riga, p in zip(righe, persone):
                riga['esito_finale'] = p.esito_finale
                riga['esito_testo'] = dict(PercorsoGWU.ESITO_CHOICES).get(p.esito_finale, '')
                riga['da_destinare'] = bool(da_destinare(p))
            dati.append({**g, 'persone': righe})
        return Response(dati)


class DestinazioneDetailView(APIView):
    """PATCH /gwu/destinazioni/<id>/ {store_destinazione} e/o {nso}. Gli Area Manager solo nel blocco
    aperto (da 40 giorni prima della nomina) e non bloccato; Admin e sezione sempre."""
    permission_classes = [AccessoDestinazioni]

    @transaction.atomic
    def patch(self, request, pk):
        percorso = get_object_or_404(_queryset(), pk=pk)
        blocca_se_storico(percorso)
        # Il flusso suggerito (A/M/B) lo cambia solo l'Admin, sempre (decisione del 18/12/2026).
        if 'store_consigliato' in request.data:
            if request.user.livello_accesso != 'admin':
                raise PermissionDenied("Solo l'Admin modifica il flusso suggerito.")
            g = gruppo_di(percorso, request.user)
            if g is not None and g['stato'] != 'aperto':
                raise PermissionDenied('Scadenza bloccata: il flusso non si modifica più.')
            valore = request.data.get('store_consigliato') or ''
            if valore not in ('', *dict(PercorsoGWU.FLUSSO_CHOICES)):
                return Response({'detail': 'Flusso non valido.'}, status=status.HTTP_400_BAD_REQUEST)
            percorso.store_consigliato = valore
            percorso.save(update_fields=['store_consigliato', 'updated_at'])
            return Response(DestinazioneSerializer(percorso).data)
        gruppo = gruppo_di(percorso, request.user)
        if gruppo is None or not gruppo['modificabile']:
            raise PermissionDenied('Le destinazioni di questa edizione non sono modificabili adesso '
                                   '(prima dei 40 giorni dalla nomina, oppure edizione bloccata).')
        if not da_destinare(percorso):
            raise PermissionDenied('Destinazione non prevista: esito negativo o trasferimento già fatto.')
        campi = ['updated_at']
        if 'store_destinazione' in request.data:
            store_id = request.data.get('store_destinazione')
            percorso.store_destinazione = get_object_or_404(Store, pk=store_id, is_active=True) if store_id else None
            percorso.destinazione_inserita_da = request.user
            percorso.destinazione_inserita_il = timezone.now()
            campi += ['store_destinazione', 'destinazione_inserita_da', 'destinazione_inserita_il']
        if 'nso' in request.data:
            percorso.nso = bool(request.data.get('nso'))
            campi.append('nso')
        percorso.save(update_fields=campi)
        applica_automatismi(percorso, autore=request.user)
        return Response(DestinazioneSerializer(percorso).data)


class SalvaBloccaView(APIView):
    """POST /gwu/destinazioni/blocca/ {chiave} — "Salva e blocca": serve la destinazione di tutti
    quelli non negativi."""
    permission_classes = [AccessoDestinazioni]

    def post(self, request):
        gruppo = trova_gruppo(request.data.get('chiave'), request.user)
        if gruppo is None or not gruppo['puo_bloccare']:
            raise PermissionDenied('Questa edizione non si può bloccare adesso.')
        mancanti = [f'{p.cognome} {p.nome}' for p in gruppo['persone'] if da_destinare(p) and not p.store_destinazione_id]
        if mancanti:
            return Response({'detail': 'Manca la destinazione di: ' + ', '.join(mancanti)},
                            status=status.HTTP_400_BAD_REQUEST)
        BloccoDestinazioni.objects.get_or_create(
            edizione='', provenienza='', data_nomina=gruppo['data_nomina'],
            defaults={'bloccato_da': request.user})
        return Response({'stato': 'bloccato'})


class SbloccaView(APIView):
    """POST /gwu/destinazioni/sblocca/ {chiave} — solo Admin: riapre subito l'edizione (anche se c'è
    una richiesta in attesa, che così si considera accolta)."""
    permission_classes = [AccessoDestinazioni]

    def post(self, request):
        if request.user.livello_accesso != 'admin':
            raise PermissionDenied("Solo l'Admin sblocca: usa Richiedi sblocco.")
        gruppo = trova_gruppo(request.data.get('chiave'), request.user)
        if gruppo is None or not gruppo['puo_sbloccare']:
            raise PermissionDenied('Edizione non bloccata.')
        BloccoDestinazioni.objects.filter(data_nomina=gruppo['data_nomina']).delete()
        return Response({'stato': 'aperto'})


class ComunicazioneView(APIView):
    """POST /gwu/destinazioni/comunicazione/ {chiave} — solo Admin: accende o spegne la scritta
    "COMUNICAZIONE INVIATA AGLI STORE" sul blocco, senza nessun vincolo di blocco."""
    permission_classes = [AccessoDestinazioni]

    def post(self, request):
        if request.user.livello_accesso != 'admin':
            raise PermissionDenied("Solo l'Admin gestisce la comunicazione.")
        gruppo = trova_gruppo(request.data.get('chiave'), request.user)
        if gruppo is None:
            raise PermissionDenied('Edizione non trovata.')
        if not gruppo['aperto']:
            raise PermissionDenied('La finestra di valutazione di questa edizione non è ancora aperta.')
        esistente = ComunicazioneDestinazioni.objects.filter(data_nomina=gruppo['data_nomina'])
        if esistente.exists():
            esistente.delete()
            return Response({'comunicazione': False})
        ComunicazioneDestinazioni.objects.create(inviata_da=request.user, edizione='', provenienza='', data_nomina=gruppo['data_nomina'])
        # È la conferma definitiva: se la scadenza del trasferimento è già passata, si applica subito.
        for p in gruppo['persone']:
            applica_automatismi(p, autore=request.user)
        # Avviso in campanella ad Admin, Area Manager e HO Recruiting (22/12/2026).
        from .avvisi import avvisa_comunicazione
        avvisa_comunicazione(gruppo['data_nomina'], request.user)
        return Response({'comunicazione': True})


class RichiestaSbloccoView(APIView):
    """POST /gwu/destinazioni/sblocco/ {chiave, motivo} — l'Area Manager chiede di riaprire."""
    permission_classes = [AccessoDestinazioni]

    def post(self, request):
        gruppo = trova_gruppo(request.data.get('chiave'), request.user)
        blocco = BloccoDestinazioni.objects.filter(data_nomina=gruppo['data_nomina']).first() if gruppo else None
        if blocco is None or blocco.stato != 'bloccato':
            raise PermissionDenied('Edizione non bloccata, o sblocco già richiesto.')
        blocco.stato = 'richiesta'
        blocco.richiesta_da = request.user
        blocco.richiesta_il = timezone.now()
        blocco.motivo = (request.data.get('motivo') or '').strip()[:300]
        blocco.save(update_fields=['stato', 'richiesta_da', 'richiesta_il', 'motivo'])
        return Response({'stato': 'richiesta'})


class SblocchiView(APIView):
    """GET /gwu/sblocchi/ — richieste di sblocco in attesa (sezione); POST /gwu/sblocchi/<id>/
    {approva: true|false} — le decide l'Admin."""
    permission_classes = [AccessoSezione]

    def get(self, request):
        richieste = BloccoDestinazioni.objects.filter(stato='richiesta').select_related('richiesta_da', 'bloccato_da')
        return Response([{
            'id': b.id, 'chiave': b.chiave, 'edizione': b.edizione, 'provenienza': b.provenienza,
            'data_nomina': b.data_nomina, 'richiesta_da': b.richiesta_da.nome_completo if b.richiesta_da else '',
            'richiesta_il': b.richiesta_il, 'motivo': b.motivo,
            'bloccato_da': b.bloccato_da.nome_completo if b.bloccato_da else '', 'bloccato_il': b.bloccato_il,
        } for b in richieste.order_by('richiesta_il')])

    def post(self, request, pk):
        if request.user.livello_accesso != 'admin':
            raise PermissionDenied("Lo sblocco lo autorizza l'Admin.")
        blocco = get_object_or_404(BloccoDestinazioni, pk=pk, stato='richiesta')
        if request.data.get('approva'):
            blocco.delete()
            return Response({'stato': 'aperto'})
        blocco.stato = 'bloccato'
        blocco.richiesta_da, blocco.richiesta_il, blocco.motivo = None, None, ''
        blocco.save(update_fields=['stato', 'richiesta_da', 'richiesta_il', 'motivo'])
        return Response({'stato': 'bloccato'})


class CrescitaView(APIView):
    """GET /gwu/percorsi/<id>/crescita/ — sola lettura: come prosegue il profilo Kollegas (ruoli e
    negozi registrati da Gestione Account e dal percorso), per la Full list GWU."""
    permission_classes = [AccessoFullList]

    def get(self, request, pk):
        from users.models import PercorsoCrescita
        percorso = get_object_or_404(_queryset(), pk=pk)
        u = percorso.utente
        if u is None:
            return Response({'profilo': None, 'eventi': []})
        eventi = PercorsoCrescita.objects.filter(user=u).order_by('data', 'created_at')
        return Response({
            'profilo': {'ruolo': u.ruolo.nome if u.ruolo_id else '', 'negozio': u.store.nome if u.store_id else '',
                        'attivo': u.is_active, 'livello': u.get_livello_accesso_display()},
            'eventi': [{'data': e.data, 'tipo': e.get_tipo_evento_display(), 'ruolo': e.ruolo_nome,
                        'negozio': e.store_nome, 'descrizione': e.descrizione} for e in eventi],
        })


class PersoneView(APIView):
    """GET /gwu/persone/?q= — profili Kollegas (anche disattivati) da collegare a un percorso."""
    permission_classes = [AccessoSezione]

    def get(self, request):
        q = (request.query_params.get('q') or '').split()
        if not q:
            return Response([])
        qs = User.objects.select_related('store', 'ruolo').exclude(livello_accesso__in=('store', 'pc', 'fornitore'))
        for parola in q:
            qs = qs.filter(Q(cognome__icontains=parola) | Q(nome__icontains=parola))
        return Response([{'id': u.id, 'nome_completo': u.nome_completo, 'cognome': u.cognome, 'nome': u.nome,
                          'sesso': u.sesso, 'store': u.store_id, 'store_nome': u.store.nome if u.store_id else '',
                          'ruolo_nome': u.ruolo.nome if u.ruolo_id else '', 'is_active': u.is_active}
                         for u in qs.order_by('cognome', 'nome')[:20]])


class ConfigurazioneView(APIView):
    """GET/PATCH /gwu/configurazione/ — il link alla cartella SharePoint (lo cambia solo l'Admin)."""
    permission_classes = [AccessoSezione]

    def get(self, request):
        return Response({'link_sharepoint': ConfigurazioneGWU.get().link_sharepoint})

    def patch(self, request):
        if request.user.livello_accesso != 'admin':
            raise PermissionDenied("Solo l'Admin cambia il link SharePoint.")
        config = ConfigurazioneGWU.get()
        link = (request.data.get('link_sharepoint') or '').strip()
        if link and not link.lower().startswith('https://'):
            return Response({'detail': 'Il link deve iniziare con https://'}, status=status.HTTP_400_BAD_REQUEST)
        config.link_sharepoint = link
        config.save(update_fields=['link_sharepoint'])
        return Response({'link_sharepoint': config.link_sharepoint})


class AccessiView(APIView):
    """GET /gwu/accessi/?q= — chi ha la sezione e, con q, i profili da abilitare. Solo Admin."""
    permission_classes = [SoloAdmin]

    @staticmethod
    def _riga(u):
        return {'id': u.id, 'nome_completo': u.nome_completo, 'email': u.email, 'livello_accesso': u.livello_accesso,
                'store_nome': u.store.nome if u.store_id else '', 'accesso_gwu': u.accesso_gwu}

    def get(self, request):
        abilitati = User.objects.select_related('store').filter(accesso_gwu=True).order_by('cognome', 'nome')
        risultati = []
        q = (request.query_params.get('q') or '').split()
        if q:
            qs = (User.objects.select_related('store').filter(is_active=True, accesso_gwu=False)
                  .exclude(livello_accesso__in=('admin', 'base', 'fornitore')))
            for parola in q:
                qs = qs.filter(Q(cognome__icontains=parola) | Q(nome__icontains=parola) | Q(email__icontains=parola))
            risultati = [self._riga(u) for u in qs.order_by('cognome', 'nome')[:20]]
        return Response({'abilitati': [self._riga(u) for u in abilitati], 'risultati': risultati})


class AccessoUtenteView(APIView):
    """POST /gwu/accessi/<id>/ {attivo: true|false} — sblocca o blocca la sezione. Solo Admin."""
    permission_classes = [SoloAdmin]

    def post(self, request, pk):
        utente = get_object_or_404(User, pk=pk)
        attivo = bool(request.data.get('attivo'))
        if attivo and utente.livello_accesso in ('base', 'fornitore'):
            return Response({'detail': 'Questo profilo non può avere la sezione.'}, status=status.HTTP_400_BAD_REQUEST)
        User.objects.filter(pk=pk).update(accesso_gwu=attivo)
        utente.accesso_gwu = attivo
        return Response(AccessiView._riga(utente))


class AnalyticsView(APIView):
    """GET /gwu/analytics/ — una riga leggera per percorso: i grafici si calcolano nella pagina,
    così filtri e clic rispondono subito. Solo Admin e chi l'Admin abilita."""
    permission_classes = [AccessoAnalytics]

    def get(self, request):
        oggi = timezone.localdate()
        righe = []
        qs = PercorsoGWU.objects.select_related('utente', 'utente__ruolo', 'store_partenza', 'store_destinazione')
        partenza = partenza_consentita(request.user)
        if partenza is not None:
            qs = qs.filter(store_partenza_id=partenza)
        for p in qs:
            u = p.utente
            righe.append({
                'id': p.id, 'fy': p.fy, 'edizione': p.edizione, 'provenienza': p.provenienza,
                'ruolo_target': p.ruolo_target, 'esito_ra': p.esito_ra, 'esito_tm_training': p.esito_tm_training,
                'esito_finale': p.esito_finale, 'fase': p.fase(oggi), 'in_storico': p.in_storico(oggi),
                'data_start': p.data_start, 'data_nomina': p.data_nomina, 'scadenza_trasferimento': p.scadenza_trasferimento,
                'store_partenza': p.store_partenza.nome if p.store_partenza_id else '',
                'provincia_partenza': p.store_partenza.provincia if p.store_partenza_id else '',
                'store_destinazione': p.store_destinazione.nome if p.store_destinazione_id else '',
                'citta_origine': p.citta_origine,
                'ha_profilo': u is not None,
                'utente_attivo': u.is_active if u else None,
                'utente_ruolo': u.ruolo.nome if u and u.ruolo_id else '',
            })
        risposta = {'oggi': oggi, 'righe': righe}
        if partenza is not None:
            # BP e SM (13/12/2026): per "Successo per negozio" il confronto con tutti i negozi, senza nomi
            # né dati personali: solo negozio, INT/EST, ruolo, FY, edizione ed esito.
            from users.negozio import negozio_attivo
            negozio = negozio_attivo(request.user)
            risposta['mio_negozio'] = negozio.nome if negozio else ''
            risposta['confronto_negozi'] = [
                {'store_partenza': p.store_partenza.nome, 'provenienza': p.provenienza, 'ruolo_target': p.ruolo_target,
                 'fy': p.fy, 'edizione': p.edizione, 'esito_finale': p.esito_finale}
                for p in PercorsoGWU.objects.filter(store_partenza__isnull=False).select_related('store_partenza')]
        return Response(risposta)


class AccessiAnalyticsView(APIView):
    """GET /gwu/analytics/accessi/?q= — chi vede l'Analytics e, con q, i profili da aggiungere. Solo Admin."""
    permission_classes = [SoloAdmin]

    @staticmethod
    def _riga(u):
        return {'id': u.id, 'nome_completo': u.nome_completo, 'email': u.email, 'livello_accesso': u.livello_accesso,
                'store_nome': u.store.nome if u.store_id else '', 'attivo': u.accesso_gwu_analytics}

    def get(self, request):
        abilitati = User.objects.select_related('store').filter(accesso_gwu_analytics=True).order_by('cognome', 'nome')
        risultati = []
        q = (request.query_params.get('q') or '').split()
        if q:
            # Area Manager e HO la vedono già sempre.
            qs = (User.objects.select_related('store').filter(is_active=True, accesso_gwu_analytics=False)
                  .exclude(livello_accesso__in=('admin', 'base', 'fornitore') + LIVELLI_SOLA_VISIONE_GWU))
            for parola in q:
                qs = qs.filter(Q(cognome__icontains=parola) | Q(nome__icontains=parola) | Q(email__icontains=parola))
            risultati = [self._riga(u) for u in qs.order_by('cognome', 'nome')[:20]]
        return Response({'abilitati': [self._riga(u) for u in abilitati], 'risultati': risultati})

    def post(self, request):
        """{utente, attivo} — aggiunge o toglie una persona."""
        utente = get_object_or_404(User, pk=request.data.get('utente'))
        attivo = bool(request.data.get('attivo'))
        if attivo and utente.livello_accesso in ('base', 'fornitore'):
            return Response({'detail': "Questo profilo non può vedere l'Analytics."}, status=status.HTTP_400_BAD_REQUEST)
        User.objects.filter(pk=utente.pk).update(accesso_gwu_analytics=attivo)
        utente.accesso_gwu_analytics = attivo
        return Response(self._riga(utente))


# ---------------------------------------------------------------- Full list GWU
# Campi che chi vede la Full list solo in consultazione (Area Manager, HO) non riceve:
# commenti delle valutazioni P&C BP e note interne della sezione.
CAMPI_RISERVATI_STORICO = ('commento_ra', 'commento_tm', 'note', 'valutazione_ra_da_nome', 'valutazione_tm_da_nome')

STATI_PROFILO = ('attivo', 'disattivato', 'senza')
RUOLI_DEL_PERCORSO = ('GWU RA-TM', 'Team Manager', 'Team Visual Manager', 'Retail Assistant', '')


def _cresciuto(p):
    """Esito positivo e oggi un ruolo oltre quelli del percorso (cresciuto da Gestione Account)."""
    u = p.utente
    ruolo = u.ruolo.nome if u and u.ruolo_id else ''
    return p.esito_finale == 'positivo' and ruolo not in RUOLI_DEL_PERCORSO


def percorsi_full_list(params, oggi=None, partenza=None):
    """Tutti i percorsi (in corso e nello Storico), con i filtri della pagina.
    Gli stessi filtri valgono per l'Excel, così si scarica esattamente quello che si vede.
    partenza: per BP e SM, solo le persone partite da quel negozio."""
    oggi = oggi or timezone.localdate()
    qs = _queryset().order_by('-data_start', 'cognome', 'nome')
    if partenza is not None:
        qs = qs.filter(store_partenza_id=partenza)
    if params.get('fy'):
        qs = qs.filter(fy=params['fy'])
    if params.get('edizione'):
        qs = qs.filter(edizione=params['edizione'])
    if params.get('provenienza'):
        qs = qs.filter(provenienza=params['provenienza'])
    if params.get('ruolo'):
        qs = qs.filter(ruolo_target=params['ruolo'])
    if params.get('partenza'):
        qs = qs.filter(store_partenza_id=params['partenza'])
    if params.get('destinazione'):
        qs = qs.filter(store_destinazione_id=params['destinazione'])
    if params.get('negozio_oggi'):
        qs = qs.filter(utente__store_id=params['negozio_oggi'])
    if params.get('nomina'):  # "AAAA-MM" oppure "AAAA"
        anno, _, mese = params['nomina'].partition('-')
        if anno.isdigit():
            qs = qs.filter(data_nomina__year=int(anno))
        if mese.isdigit():
            qs = qs.filter(data_nomina__month=int(mese))
    if params.get('anno_start', '').isdigit():
        qs = qs.filter(data_start__year=int(params['anno_start']))
    profilo = params.get('profilo')
    if profilo == 'attivo':
        qs = qs.filter(utente__is_active=True)
    elif profilo == 'disattivato':
        qs = qs.filter(utente__isnull=False, utente__is_active=False)
    elif profilo == 'senza':
        qs = qs.filter(utente__isnull=True)
    for parola in (params.get('q') or '').split():
        qs = qs.filter(Q(cognome__icontains=parola) | Q(nome__icontains=parola) | Q(edizione__icontains=parola)
                       | Q(store_partenza__nome__icontains=parola) | Q(store_destinazione__nome__icontains=parola))
    esito = params.get('esito')
    fase = params.get('fase')
    stato = params.get('stato')  # 'in_corso' (primi 12 mesi) oppure 'storico' (dal 13° mese)
    risultato = []
    for p in qs:
        if stato and p.in_storico(oggi) != (stato == 'storico'):
            continue
        if esito == 'in_attesa':
            if p.esito_finale:
                continue
        elif esito and p.esito_finale != esito:
            continue
        if fase and p.fase(oggi) != fase:
            continue
        if params.get('cresciuto') and not _cresciuto(p):
            continue
        risultato.append(p)
    return risultato


class FullListView(APIView):
    """GET /gwu/full-list/ — tutte le edizioni, solo consultazione: la sezione, Area Manager e HO."""
    permission_classes = [AccessoFullList]

    def get(self, request):
        dati = PercorsoGWUSerializer(percorsi_full_list(request.query_params, partenza=partenza_consentita(request.user)),
                                     many=True).data
        if not ha_sezione(request.user):
            for riga in dati:
                for campo in CAMPI_RISERVATI_STORICO:
                    riga.pop(campo, None)
        return Response(dati)


class FullListExcelView(APIView):
    """GET /gwu/full-list/excel/ — Excel della Full list con i filtri applicati. Solo Admin."""
    permission_classes = [SoloAdmin]

    def get(self, request):
        from users.audit import log_download
        log_download(request.user, 'Full list GWU RA-TM', 'Full list filtrata (Excel)')
        return excel_percorsi(percorsi_full_list(request.query_params), 'Full_list_GWU_RA-TM')


# --- Simulazioni di Matrix dentro Destinazioni GWU (decisione del 18/12/2026) ---
# La simulazione non cambia nulla da sola. Qui chi lavora sulle destinazioni apre una delle SUE
# simulazioni, vede scelte e numeri e, se vuole, "Applica le scelte": i GWU RA-TM piazzati nella
# simulazione ricevono quel negozio come destinazione; gli altri restano in attesa.

def _percorso_da_destinare(utente_id, oggi):
    for p in (PercorsoGWU.objects.filter(utente_id=utente_id).select_related('store_destinazione')
              .order_by('-data_nomina')):
        if da_destinare(p) and not p.in_storico(oggi):
            return p
    return None


def _scelte_simulazione(sim, user, chiave=None):
    from matrix.services import RUOLI_MATRIX
    oggi = timezone.localdate()
    nomi_ruolo = {nome: k for k, nomi in RUOLI_MATRIX for nome in nomi}
    gwu, altre = [], []
    for m in sim.mosse.select_related('utente', 'utente__store', 'negozio_a', 'ruolo_a'):
        p = _percorso_da_destinare(m.utente_id, oggi)
        riga = {'utente': m.utente_id, 'cognome': m.utente.cognome, 'nome': m.utente.nome,
                'da': m.utente.store.nome if m.utente.store_id else '', 'a': m.negozio_a.nome, 'a_id': m.negozio_a_id}
        if p is None:
            altre.append({**riga, 'ruolo': nomi_ruolo.get(m.ruolo_a.nome, m.ruolo_a.nome) if m.ruolo_a_id else '',
                          'data_effettiva': m.data_effettiva})
            continue
        chiave_p = chiave_gruppo(p.edizione, p.provenienza, p.data_nomina)
        if chiave and chiave_p != chiave:
            continue  # aperta da un'edizione: solo le sue persone
        gruppo = gruppo_di(p, user, oggi)
        if gruppo is None:
            motivo = 'edizione non ancora visibile'
        elif gruppo['stato'] != 'aperto':
            motivo = 'edizione già bloccata'
        elif not gruppo['modificabile']:
            motivo = 'destinazioni non ancora aperte'
        else:
            motivo = ''
        gwu.append({**riga, 'percorso': p.id, 'chiave': chiave_p, 'edizione': f'{p.edizione} {p.provenienza}', 'ruolo_target': p.ruolo_target,
                    'attuale': p.store_destinazione.nome if p.store_destinazione_id else '',
                    'applicabile': not motivo, 'motivo': motivo})
    negozi = {s.id: s for s in Store.objects.filter(pk__in=[int(k) for k in (sim.ritocchi or {}) if str(k).isdigit()])}
    numeri = [{'negozio_id': int(k), 'negozio': negozi[int(k)].nome, 'codice': negozi[int(k)].codice_store, 'ruolo': r, 'delta': d}
              for k, ruoli in (sim.ritocchi or {}).items() if str(k).isdigit() and int(k) in negozi
              for r, d in ruoli.items() if d]
    return {'id': sim.id, 'nome': sim.nome, 'aggiornata_il': sim.aggiornata_il, 'autore': sim.creata_da.nome_completo, 'gwu': gwu, 'altre': altre, 'numeri': numeri}


class SimulazioniDestinazioniView(APIView):
    """GET /gwu/destinazioni/simulazioni/ — le proprie simulazioni di Matrix con le scelte e i numeri."""
    permission_classes = [AccessoDestinazioni]

    def get(self, request):
        from matrix.models import Simulazione
        from matrix.services import pulisci_simulazioni
        pulisci_simulazioni()
        chiave = request.query_params.get('chiave') or None
        return Response([_scelte_simulazione(s, request.user, chiave) for s in Simulazione.objects.filter(creata_da=request.user)])


class ApplicaSimulazioneView(APIView):
    """POST /gwu/destinazioni/simulazioni/<id>/applica/ — "Applica le scelte": i GWU RA-TM piazzati nella
    simulazione ricevono quel negozio come destinazione (solo nelle edizioni ancora modificabili)."""
    permission_classes = [AccessoDestinazioni]

    @transaction.atomic
    def post(self, request, pk):
        from matrix.models import Simulazione
        sim = get_object_or_404(Simulazione, pk=pk, creata_da=request.user)
        scelte = _scelte_simulazione(sim, request.user, request.data.get('chiave') or None)
        applicate = []
        solo = request.data.get('utente')  # "Applica" su una sola persona
        if solo:
            scelte['gwu'] = [g for g in scelte['gwu'] if str(g['utente']) == str(solo)]
        for g in scelte['gwu']:
            if not g['applicabile']:
                continue
            p = PercorsoGWU.objects.select_for_update().get(pk=g['percorso'])
            p.store_destinazione_id = g['a_id']
            p.destinazione_inserita_da = request.user
            p.destinazione_inserita_il = timezone.now()
            p.save(update_fields=['store_destinazione', 'destinazione_inserita_da', 'destinazione_inserita_il', 'updated_at'])
            applica_automatismi(p, autore=request.user)
            applicate.append(f"{g['cognome']} {g['nome']} → {g['a']}")
        saltate = [f"{g['cognome']} {g['nome']} ({g['motivo']})" for g in scelte['gwu'] if not g['applicabile']]
        return Response({'applicate': applicate, 'saltate': saltate})



class NegoziGuidataView(APIView):
    """GET /gwu/destinazioni/negozi/ — i negozi di Matrix con area territoriale e flusso (Gestione cluster),
    Area Kollegas, TeM ideali e TeM operativi di oggi: servono alla simulazione guidata per le percentuali."""
    permission_classes = [AccessoDestinazioni]

    def get(self, request):
        from collections import Counter
        from matrix.services import ideale, negozi_matrix, persone_matrix, riga_persona
        negozi = list(negozi_matrix().select_related('cluster'))
        tm = Counter(r['negozio'] for r in map(riga_persona, persone_matrix([n.id for n in negozi]))
                     if r['ruolo'] == 'TM' and not r['long_absence'])
        risultato = []
        for n in negozi:
            c = getattr(n, 'cluster', None)
            area = next(iter(n.aree.all()), None)
            risultato.append({
                'id': n.id, 'codice': n.codice_store, 'nome': n.nome, 'comune': n.comune,
                'area_territoriale': c.area_territoriale if c else '', 'flusso': c.flusso if c else '',
                'area': area.numero if area else None,
                'ideale_tm': ideale(n)['TM'], 'tm': tm.get(n.id, 0),
            })
        return Response(risultato)
