"""Sezione riservata "Percorsi GWU RA-TM".

- Sezione completa: Admin e le persone a cui l'Admin l'ha sbloccata (User.accesso_gwu).
  Chi è abilitato vede tutto e modifica.
- Pagina "Destinazioni GWU": anche tutti gli Area Manager. Vedono solo chi ha esito
  positivo e inseriscono il negozio di destinazione.
- Il segnale "TM in training" accanto ai nomi lo vedono tutti."""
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

from .excel import excel_feedback, excel_percorsi
from .models import ConfigurazioneGWU, PercorsoGWU
from .serializers import DestinazioneSerializer, PercorsoGWUSerializer
from .services import RUOLO_PERCORSO, applica_automatismi, attiva_se_in_percorso, fasi_in_corso


def ha_sezione(user):
    return user.is_authenticated and (user.livello_accesso == 'admin' or user.accesso_gwu)


def ha_destinazioni(user):
    return ha_sezione(user) or (user.is_authenticated and user.livello_accesso == 'area')


class AccessoSezione(BasePermission):
    message = 'Sezione Percorsi GWU RA-TM non abilitata per il tuo profilo.'

    def has_permission(self, request, view):
        return ha_sezione(request.user)


class AccessoDestinazioni(BasePermission):
    def has_permission(self, request, view):
        return ha_destinazioni(request.user)


class SoloAdmin(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.livello_accesso == 'admin'


def _queryset():
    return PercorsoGWU.objects.select_related(
        'utente', 'utente__ruolo', 'utente__store', 'store_partenza', 'store_destinazione',
        'destinazione_inserita_da')


def prossima_matricola():
    """Stessa numerazione di Gestione Account: il numero più alto + 1, a 5 cifre."""
    massimo = 0
    for m in User.objects.exclude(codice_matricola='').values_list('codice_matricola', flat=True):
        if str(m).isdigit():
            massimo = max(massimo, int(m))
    return str(massimo + 1).zfill(5)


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


class AccessoView(APIView):
    """GET /gwu/accesso/ — cosa può vedere chi è collegato (per menu e pagine)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        config = ConfigurazioneGWU.get()
        sezione = ha_sezione(request.user)
        return Response({
            'sezione': sezione,
            'destinazioni': ha_destinazioni(request.user),
            'gestione_accessi': request.user.livello_accesso == 'admin',
            'link_sharepoint': config.link_sharepoint if sezione else '',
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
        attiva_se_in_percorso(percorso)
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


def da_destinare():
    """Esito positivo e trasferimento non ancora fatto."""
    oggi = timezone.localdate()
    return [p for p in _queryset().filter(trasferimento_applicato=False, data_uscita__isnull=True,
                                          esito_tm_training='positivo').order_by('data_nomina', 'cognome')
            if p.esito_finale == 'positivo' and p.utente_id and not p.in_storico(oggi)]


class DestinazioniView(APIView):
    """GET /gwu/destinazioni/ — per Area Manager e sezione."""
    permission_classes = [AccessoDestinazioni]

    def get(self, request):
        return Response(DestinazioneSerializer(da_destinare(), many=True).data)


class DestinazioneDetailView(APIView):
    """PATCH /gwu/destinazioni/<id>/ {store_destinazione} e/o {nso} — gli Area Manager scelgono il
    negozio di destinazione e segnano se è un NSO; solo finché il trasferimento non è fatto."""
    permission_classes = [AccessoDestinazioni]

    @transaction.atomic
    def patch(self, request, pk):
        percorso = get_object_or_404(_queryset(), pk=pk)
        blocca_se_storico(percorso)
        if percorso.esito_finale != 'positivo' or percorso.trasferimento_applicato:
            raise PermissionDenied('La destinazione si inserisce solo per chi ha esito positivo e non è ancora trasferito.')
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


class CrescitaView(APIView):
    """GET /gwu/percorsi/<id>/crescita/ — sola lettura: come prosegue il profilo Kollegas (ruoli e
    negozi registrati da Gestione Account e dal percorso), per lo Storico GWU."""
    permission_classes = [AccessoSezione]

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
