from rest_framework import generics
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework import serializers as drf_serializers
from django.shortcuts import get_object_or_404
from django.utils import timezone
from .models import Host, AttivitaCatalogo, Evento, EccezioneCalendario, NotificaEvento, RichiestaDisattivazioneAttivita
from .serializers import (
    HostSerializer, AttivitaCatalogoSerializer, EventoListSerializer, EventoDetailSerializer,
    RichiestaDisattivazioneAttivitaSerializer,
)
from users.accesso import MESSAGGIO_SOLA_VISIONE_EHS, sola_visione_ehs
from .permessi import MESSAGGIO_NON_TUA, puo_gestire_evento
from users.permissions import IsAdmin, IsAdminOrHO,IsAdminOrHOEHS, IsAdminOrHOOrArea, IsAdminOrHOOrAreaEHS


class HostListCreateView(generics.ListCreateAPIView):
    serializer_class = HostSerializer
    pagination_class = None  # elenco completo per tendine e gestione
    queryset = Host.objects.filter(is_active=True)

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminOrHOOrArea()]


class HostDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = HostSerializer
    queryset = Host.objects.all()

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminOrHOOrArea()]


class AttivitaCatalogoListCreateView(generics.ListCreateAPIView):
    """Catalogo attività: di default solo quelle attive (tendine, nuovi eventi).
    ?tutte=1 include le disattivate (filtri di Stats ed Elenco Attività: lo storico
    resta consultabile); ?disattivate=1 solo le disattivate (sezione Corsi disattivati)."""
    serializer_class = AttivitaCatalogoSerializer
    pagination_class = None  # elenco completo: oltre 50 voci la paginazione nascondeva attività

    def get_queryset(self):
        from django.db.models import Exists, OuterRef
        in_attesa = RichiestaDisattivazioneAttivita.objects.filter(attivita=OuterRef('pk'), stato='pending')
        qs = AttivitaCatalogo.objects.prefetch_related('ruoli_destinatari').annotate(disattivazione_in_attesa=Exists(in_attesa))
        params = self.request.query_params
        if params.get('disattivate'):
            return qs.filter(is_active=False)
        if params.get('tutte'):
            return qs
        return qs.filter(is_active=True)

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminOrHOOrArea()]


class AttivitaCatalogoDetailView(generics.RetrieveUpdateDestroyAPIView):
    """DELETE non elimina: disattiva l'attività (solo Admin). Eventi, iscrizioni e
    statistiche già registrati restano intatti; si riattiva con PATCH is_active=true."""
    serializer_class = AttivitaCatalogoSerializer
    queryset = AttivitaCatalogo.objects.all()

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        if self.request.method == 'DELETE' or 'is_active' in self.request.data:
            return [IsAdmin()]
        return [IsAdminOrHOOrArea()]

    def perform_destroy(self, instance):
        instance.is_active = False
        instance.save(update_fields=['is_active'])
        _chiudi_richieste_disattivazione(instance, self.request.user)


def _chiudi_richieste_disattivazione(attivita, admin, stato='approvata'):
    RichiestaDisattivazioneAttivita.objects.filter(attivita=attivita, stato='pending').update(
        stato=stato, processed_by=admin, processed_at=timezone.now())


class RichiediDisattivazioneAttivitaView(APIView):
    """POST /attivita/<pk>/richiedi-disattivazione/ — l'HO chiede la disattivazione:
    l'attività resta attiva finché l'Admin non approva."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if request.user.livello_accesso != 'ho':
            return Response({'detail': 'Solo gli HO inviano la richiesta: l\'Admin disattiva direttamente.'}, status=403)
        attivita = get_object_or_404(AttivitaCatalogo, pk=pk, is_active=True)
        richiesta, creata = RichiestaDisattivazioneAttivita.objects.get_or_create(
            attivita=attivita, stato='pending', defaults={'richiedente': request.user})
        if not creata:
            return Response({'detail': 'Disattivazione già in attesa di approvazione.'}, status=400)
        return Response(RichiestaDisattivazioneAttivitaSerializer(richiesta).data, status=201)


class RichiesteDisattivazioneAttivitaView(APIView):
    """GET — richieste in attesa (solo Admin)."""
    permission_classes = [IsAdmin]

    def get(self, request):
        qs = RichiestaDisattivazioneAttivita.objects.filter(stato='pending').select_related('attivita', 'richiedente')
        return Response(RichiestaDisattivazioneAttivitaSerializer(qs, many=True).data)


class RichiestaDisattivazioneAttivitaDetailView(APIView):
    """POST {azione: 'approva'|'rifiuta'} — con 'approva' l'attività viene disattivata."""
    permission_classes = [IsAdmin]

    def post(self, request, pk):
        richiesta = get_object_or_404(RichiestaDisattivazioneAttivita.objects.select_related('attivita'),
                                      pk=pk, stato='pending')
        azione = request.data.get('azione')
        if azione not in ('approva', 'rifiuta'):
            return Response({'detail': 'Azione non valida.'}, status=400)
        if azione == 'approva':
            richiesta.attivita.is_active = False
            richiesta.attivita.save(update_fields=['is_active'])
        _chiudi_richieste_disattivazione(richiesta.attivita, request.user,
                                         'approvata' if azione == 'approva' else 'rifiutata')
        return Response({'ok': True})


class EventoListCreateView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated]
    filter_backends = [OrderingFilter]
    ordering_fields = ['data', 'ora_inizio']
    ordering = ['data', 'ora_inizio']

    def get_serializer_class(self):
        if self.request.method == 'POST':
            return EventoDetailSerializer
        return EventoListSerializer

    def get_queryset(self):
        qs = Evento.objects.select_related(
            'attivita', 'host', 'location_store', 'created_by', 'ehs_sessione__corso', 'ehs_sessione__negozio',
        ).prefetch_related('iscrizioni')
        params = self.request.query_params
        if params.get('anno') and params.get('mese'):
            qs = qs.filter(data__year=params['anno'], data__month=params['mese'])
        if params.get('data_da'):
            qs = qs.filter(data__gte=params['data_da'])
        if params.get('data_a'):
            qs = qs.filter(data__lte=params['data_a'])
        if params.get('attivita'):
            qs = qs.filter(attivita_id=params['attivita'])
        if params.get('tipologia'):
            qs = qs.filter(attivita__tipologia=params['tipologia'])
        if params.get('location_store'):
            qs = qs.filter(location_store_id=params['location_store'])
        return qs

    def get_permissions(self):
        if self.request.method == 'POST':
            # L'utente Area visualizza soltanto: non crea formazioni.
            return [IsAdminOrHOEHS()]
        return [IsAuthenticated()]

    def _giornate_aggiuntive(self, prima_data):
        """Altre giornate della stessa formazione: [{data, ora_inizio, ora_fine}, ...]."""
        grezze = self.request.data.get('giornate') or []
        if not isinstance(grezze, list):
            raise drf_serializers.ValidationError({'detail': 'Giornate non valide.'})
        campo_data, campo_ora = drf_serializers.DateField(), drf_serializers.TimeField()
        giornate, date_viste = [], {prima_data}
        for i, g in enumerate(grezze, start=2):
            try:
                giornata = {'data': campo_data.to_internal_value(g.get('data')),
                            'ora_inizio': campo_ora.to_internal_value(g.get('ora_inizio')),
                            'ora_fine': campo_ora.to_internal_value(g.get('ora_fine'))}
            except (drf_serializers.ValidationError, AttributeError):
                raise drf_serializers.ValidationError({'detail': f'Giornata {i}: indica data, ora di inizio e ora di fine.'})
            if giornata['ora_fine'] <= giornata['ora_inizio']:
                raise drf_serializers.ValidationError({'detail': f'Giornata {i}: l\'ora di fine deve essere dopo l\'inizio.'})
            if giornata['data'] in date_viste:
                raise drf_serializers.ValidationError({'detail': f'Giornata {i}: c\'è già una giornata in questa data.'})
            date_viste.add(giornata['data'])
            giornate.append(giornata)
        return giornate

    def perform_create(self, serializer):
        from django.db import transaction
        from .edizioni import CAMPI_COMUNI
        from .models import Edizione
        dati = serializer.validated_data
        if sola_visione_ehs(self.request.user) and (dati.get('is_ehs') or dati['attivita'].tipologia == 'ehs'):
            self.permission_denied(self.request, message=MESSAGGIO_SOLA_VISIONE_EHS)
        giornate = self._giornate_aggiuntive(dati['data'])
        with transaction.atomic():
            super().perform_create(serializer)
            if giornate:
                evento = serializer.instance
                evento.edizione = Edizione.objects.create(created_by=self.request.user)
                evento.save(update_fields=['edizione', 'ore_totali'])
                comuni = {campo: getattr(evento, campo) for campo in CAMPI_COMUNI}
                for giornata in giornate:
                    Evento.objects.create(edizione=evento.edizione, created_by=self.request.user, **comuni, **giornata)
        actor = self.request.user
        if actor.livello_accesso in ('admin', 'admin_ehs', 'ho'):
            evento = serializer.instance
            location = evento.location_store.nome if evento.location_store else evento.location_esterna or '—'
            notifica = NotificaEvento.objects.create(
                snap_attivita_nome=evento.attivita.nome,
                snap_data=evento.data,
                snap_location=location,
                snap_creato_da=f'{actor.cognome} {actor.nome}',
            )
            notifica.letta_da.add(actor)


class NotificaEventoView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.livello_accesso not in ('store', 'pc', 'pcbp', 'ho', 'admin', 'admin_ehs'):
            return Response([])
        qs = NotificaEvento.objects.exclude(letta_da=request.user).filter(
            created_at__gt=request.user.created_at
        ).order_by('created_at')
        return Response([
            {
                'id': n.id,
                'tipo': n.tipo,
                'snap_attivita_nome': n.snap_attivita_nome,
                'snap_data': str(n.snap_data),
                'snap_location': n.snap_location,
                'snap_creato_da': n.snap_creato_da,
                'snap_motivazione': n.snap_motivazione,
            }
            for n in qs
        ])

    def patch(self, request, pk):
        try:
            n = NotificaEvento.objects.get(pk=pk)
        except NotificaEvento.DoesNotExist:
            return Response({'detail': 'Non trovata.'}, status=404)
        n.letta_da.add(request.user)
        return Response({'ok': True})


class EventoDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = EventoDetailSerializer
    queryset = Evento.objects.select_related('attivita', 'host', 'location_store', 'created_by', 'ehs_sessione')

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminOrHOEHS()]

    def perform_update(self, serializer):
        dati = serializer.validated_data
        attivita = dati.get('attivita', serializer.instance.attivita)
        if sola_visione_ehs(self.request.user) and (
                serializer.instance.is_ehs or dati.get('is_ehs') or attivita.tipologia == 'ehs'):
            self.permission_denied(self.request, message=MESSAGGIO_SOLA_VISIONE_EHS)
        if not puo_gestire_evento(self.request.user, serializer.instance):
            self.permission_denied(self.request, message=MESSAGGIO_NON_TUA)
        from datetime import timedelta
        from .permessi import GIORNI_MODIFICA_LIBERA
        prima = serializer.instance
        ora_inizio = dati.get('ora_inizio', prima.ora_inizio)
        ora_fine = dati.get('ora_fine', prima.ora_fine)
        if ora_inizio and ora_fine and ora_fine <= ora_inizio:
            raise drf_serializers.ValidationError({'detail': "L'ora di fine deve essere dopo l'ora di inizio."})
        oltre = bool(prima.created_at) and timezone.now() - prima.created_at > timedelta(days=GIORNI_MODIFICA_LIBERA)
        motivazione = (self.request.data.get('motivazione') or '').strip()
        if oltre and not motivazione:
            raise drf_serializers.ValidationError({'detail': f'Sono passati più di {GIORNI_MODIFICA_LIBERA} giorni dalla '
                                                             'creazione: indica la motivazione della modifica.'})
        vecchi = {'orario': f'{prima.ora_inizio:%H:%M}-{prima.ora_fine:%H:%M}', 'location': prima.location_display or '—'}
        evento = serializer.save()
        if evento.edizione_id:
            # Le giornate di un'edizione sono sempre uguali: cambiano solo data e orari.
            from .edizioni import CAMPI_COMUNI
            comuni = {campo: getattr(evento, campo) for campo in CAMPI_COMUNI}
            for giornata in Evento.objects.filter(edizione_id=evento.edizione_id).exclude(pk=evento.pk):
                for campo, valore in comuni.items():
                    setattr(giornata, campo, valore)
                giornata.save()
        nuovi = {'orario': f'{evento.ora_inizio:%H:%M}-{evento.ora_fine:%H:%M}', 'location': evento.location_display or '—'}
        cambi = [f'{k}: {vecchi[k]} → {nuovi[k]}' for k in vecchi if vecchi[k] != nuovi[k]]
        if motivazione:
            cambi.append(f'motivazione: {motivazione}')
        from users.views import log_audit
        log_audit(self.request.user, 'modifica', 'Formazione', evento,
                  ' · '.join([f'{evento.attivita.nome} del {evento.data:%d/%m/%Y}'] + (cambi or ['nessun cambio di orario o location'])))

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.is_ehs and sola_visione_ehs(request.user):
            self.permission_denied(request, message=MESSAGGIO_SOLA_VISIONE_EHS)
        if not puo_gestire_evento(request.user, instance):
            self.permission_denied(request, message=MESSAGGIO_NON_TUA)
        motivazione = (request.data.get('motivazione') or request.query_params.get('motivazione') or '').strip()
        if not motivazione:
            return Response({'detail': 'La motivazione è obbligatoria per annullare un evento.'}, status=400)
        location = instance.location_store.nome if instance.location_store else instance.location_esterna or '—'
        notifica = NotificaEvento.objects.create(
            tipo='annullata',
            snap_attivita_nome=instance.attivita.nome,
            snap_data=instance.data,
            snap_location=location,
            snap_creato_da=f'{request.user.cognome} {request.user.nome}',
            snap_motivazione=motivazione,
        )
        notifica.letta_da.add(request.user)
        # Annullare una giornata annulla l'intera edizione: una formazione a metà non esiste.
        if instance.edizione_id:
            edizione = instance.edizione
            Evento.objects.filter(edizione=edizione).delete()
            edizione.delete()
        else:
            instance.delete()
        return Response(status=204)


class EccezioneCalendarioSerializer(drf_serializers.ModelSerializer):
    class Meta:
        model = EccezioneCalendario
        fields = ['id', 'data', 'nome_evento', 'created_at']
        read_only_fields = ['created_at']


class EccezioneCalendarioListCreateView(APIView):
    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminOrHOOrAreaEHS()]

    def get(self, request):
        qs = EccezioneCalendario.objects.all()
        anno = request.query_params.get('anno')
        mese = request.query_params.get('mese')
        if anno and mese:
            qs = qs.filter(data__year=anno, data__month=mese)
        elif anno:
            qs = qs.filter(data__year=anno)
        return Response(EccezioneCalendarioSerializer(qs, many=True).data)

    def post(self, request):
        s = EccezioneCalendarioSerializer(data=request.data)
        if s.is_valid():
            s.save()
            return Response(s.data, status=201)
        return Response(s.errors, status=400)


class EccezioneCalendarioDetailView(APIView):
    permission_classes = [IsAdminOrHOOrAreaEHS]

    def delete(self, request, pk):
        try:
            EccezioneCalendario.objects.get(pk=pk).delete()
            return Response(status=204)
        except EccezioneCalendario.DoesNotExist:
            return Response(status=404)
