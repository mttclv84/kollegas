from datetime import date, timedelta
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from django.db.models import Prefetch, Q
from django.utils import timezone
from .models import Iscrizione, RichiestaCancellazione
from .serializers import IscrizioneSerializer, RichiestaCancellazioneSerializer
from users.accesso import MESSAGGIO_SOLA_VISIONE_EHS, sola_visione_ehs
from users.negozio import LIVELLI_ACCOUNT_SERVIZIO, negozio_attivo_id, opera_per_negozio
from users.permissions import IsAdminOrHOEHS, IsAdminOrHOOrArea, CanManageUsers, IsAdminOrHOOrAreaEHS

GIORNI_BLOCCO = 12
# Per le formazioni EHS lo store può cancellare un iscritto fino a 3 giorni prima
# (5 giorni lavorativi, vedi ehs.services.ultimo_giorno_preavviso); dopo serve una richiesta di cancellazione.
GIORNI_BLOCCO_EHS = 5  # lavorativi: vedi oltre_soglia
TIPOLOGIA_EHS = 'ehs'

# Richieste di modifica sulle formazioni L&D (13/12/2026): le vede e le gestisce tutto il gruppo
# di chi ha creato la formazione. Gruppo = ruolo L&D o Recruiting; senza uno di questi, solo l'autore.
RUOLI_GRUPPO_RICHIESTE = ('L&D', 'Recruiting')


def gruppo_richieste(user):
    ruolo = user.ruolo.nome if getattr(user, 'ruolo_id', None) else ''
    return ruolo if ruolo in RUOLI_GRUPPO_RICHIESTE else None


def q_richieste_ho(user):
    """Richieste visibili a un HO: sulle proprie formazioni, su quelle del suo gruppo, e quelle che ha deciso."""
    q = Q(autore_attivita=user) | Q(processed_by=user)
    gruppo = gruppo_richieste(user)
    if gruppo:
        q |= Q(autore_attivita__ruolo__nome=gruppo)
    return q


def ho_puo_decidere(user, richiesta):
    autore = richiesta.autore_attivita
    if autore is None:
        return False  # formazioni senza autore (es. importate): solo l'Admin
    gruppo = gruppo_richieste(user)
    return autore.id == user.id or (gruppo is not None and gruppo_richieste(autore) == gruppo)


def giorni_blocco(evento):
    return GIORNI_BLOCCO_EHS if evento.is_ehs else GIORNI_BLOCCO


def oltre_soglia(evento):
    """True se lo store non può più togliere da solo un iscritto (serve la richiesta di cancellazione).
    EHS (17/12/2026): fino a 5 giorni lavorativi prima; altre formazioni: 12 giorni prima."""
    giorno = prima_data(evento)
    if evento.is_ehs:
        from ehs.services import ultimo_giorno_preavviso
        return date.today() > ultimo_giorno_preavviso(giorno)
    return (giorno - date.today()).days < GIORNI_BLOCCO


def testo_soglia(evento):
    return '5 giorni lavorativi' if evento.is_ehs else f'{GIORNI_BLOCCO} giorni'


# Trascorsi 7 giorni dalla data, l'aula è chiusa: i partecipanti restano consultabili,
# ma solo l'Admin può ancora iscrivere, modificare o cancellare.
GIORNI_CHIUSURA_AULA = 7
MSG_AULA_CHIUSA = 'Aula chiusa: sono passati più di 7 giorni, i partecipanti sono solo consultabili.'


# L'Area Manager vede i partecipanti delle aule ma non fa nessuna azione sulle iscrizioni.
MSG_SOLA_VISIONE_AREA = 'Il tuo profilo può solo visualizzare i partecipanti.'


def sola_visione_iscrizioni(utente):
    return utente.livello_accesso == 'area'


def senza_limiti(evento, utente):
    """L'Admin interviene su qualunque aula; l'Admin EHS su quelle EHS (aggiunge e
    toglie partecipanti anche ad aula chiusa o completata, oltre il limite posti)."""
    return utente.livello_accesso == 'admin' or (utente.livello_accesso == 'admin_ehs' and evento.is_ehs)


def aula_chiusa(evento, utente):
    return not senza_limiti(evento, utente) and evento.data < date.today() - timedelta(days=GIORNI_CHIUSURA_AULA)


class IscrizioneListCreateView(generics.ListCreateAPIView):
    serializer_class = IscrizioneSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        qs = Iscrizione.objects.select_related(
            'user', 'user__store', 'user__ruolo',
            'evento', 'evento__attivita', 'evento__location_store'
        ).prefetch_related(
            Prefetch(
                'richieste_cancellazione',
                queryset=RichiestaCancellazione.objects.filter(stato='pending').only('id', 'iscrizione_id'),
                to_attr='pending_richieste',
            )
        )
        evento_id = self.request.query_params.get('evento')
        if evento_id:
            qs = qs.filter(evento_id=evento_id)
        user_id = self.request.query_params.get('user')
        if user_id:
            qs = qs.filter(user_id=user_id)
        if opera_per_negozio(user) and not evento_id:
            qs = qs.filter(user__store_id=negozio_attivo_id(user))
        data_da = self.request.query_params.get('data_da')
        data_a = self.request.query_params.get('data_a')
        if data_da:
            qs = qs.filter(evento__data__gte=data_da)
        if data_a:
            qs = qs.filter(evento__data__lte=data_a)
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        target_user_id = serializer.validated_data['user'].id
        from django.contrib.auth import get_user_model
        User = get_user_model()
        target_user = User.objects.get(pk=target_user_id)
        if opera_per_negozio(user) and target_user.store_id != negozio_attivo_id(user):
            self.permission_denied(self.request, message='Puoi iscrivere solo collaboratori del tuo store.')
        # Gli account di servizio (negozio, fornitore) non sono persone da formare.
        if target_user.livello_accesso in LIVELLI_ACCOUNT_SERVIZIO:
            raise ValidationError({'detail': 'Questo account non può essere iscritto a una formazione.'})
        evento = serializer.validated_data['evento']
        if sola_visione_iscrizioni(user):
            self.permission_denied(self.request, message=MSG_SOLA_VISIONE_AREA)
        if evento.is_ehs and sola_visione_ehs(user):
            self.permission_denied(self.request, message=MESSAGGIO_SOLA_VISIONE_EHS)
        if aula_chiusa(evento, user):
            self.permission_denied(self.request, message=MSG_AULA_CHIUSA)
        # Ogni evento del calendario è aperto a tutti gli store fino a esaurimento posti
        # (max_partecipanti = 0 significa senza limite).
        if (not (evento.is_ehs and senza_limiti(evento, user)) and evento.max_partecipanti
                and evento.iscrizioni.count() >= evento.max_partecipanti):
            raise ValidationError({'detail': f'Posti esauriti: massimo {evento.max_partecipanti} partecipanti.'})
        if evento.is_ehs:
            from ehs.services import TransizioneNonValida, verifica_iscrizione
            try:
                verifica_iscrizione(evento, target_user, operatore=user)
            except TransizioneNonValida as e:
                raise ValidationError({'detail': str(e)})
            # Dati per l'attestato (17/12/2026): obbligatori per iscrivere, li vedrà solo il fornitore.
            from ehs.dati_attestato import valida
            sessione_ehs = getattr(evento, 'ehs_sessione', None)
            dati_attestato, errore = valida(self.request.data.get('dati_attestato'),
                                            sessione_ehs.modalita if sessione_ehs else 'PRESENZA')
            if errore:
                raise ValidationError({'detail': errore, 'code': 'dati_attestato'})
        iscrizione = serializer.save()
        if evento.is_ehs:
            from ehs.dati_attestato import partecipante_di, salva
            partecipante = partecipante_di(evento, target_user)
            if partecipante:
                salva(partecipante, dati_attestato, user)
        # Edizione su più giornate: l'iscrizione vale per tutte le giornate.
        if evento.edizione_id:
            from events.models import Evento
            for giornata in Evento.objects.filter(edizione_id=evento.edizione_id).exclude(pk=evento.pk):
                Iscrizione.objects.get_or_create(evento=giornata, user=iscrizione.user, defaults={'stato': 'iscritto'})


def giornate_sorelle(iscrizione):
    """Le iscrizioni della stessa persona alle altre giornate della stessa edizione."""
    if not iscrizione.evento.edizione_id:
        return Iscrizione.objects.none()
    return Iscrizione.objects.filter(user_id=iscrizione.user_id,
                                     evento__edizione_id=iscrizione.evento.edizione_id).exclude(pk=iscrizione.pk)


def prima_data(evento):
    if not evento.edizione_id:
        return evento.data
    from events.models import Evento
    return Evento.objects.filter(edizione_id=evento.edizione_id).order_by('data').values_list('data', flat=True).first()


class IscrizioneDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = IscrizioneSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        qs = Iscrizione.objects.select_related('user', 'user__store', 'evento', 'evento__attivita')
        if opera_per_negozio(user):
            qs = qs.filter(user__store_id=negozio_attivo_id(user))
        return qs

    def update(self, request, *args, **kwargs):
        if sola_visione_iscrizioni(request.user):
            return Response({'detail': MSG_SOLA_VISIONE_AREA}, status=status.HTTP_403_FORBIDDEN)
        evento = self.get_object().evento
        if evento.is_ehs and sola_visione_ehs(request.user):
            return Response({'detail': MESSAGGIO_SOLA_VISIONE_EHS}, status=status.HTTP_403_FORBIDDEN)
        if aula_chiusa(evento, request.user):
            return Response({'detail': MSG_AULA_CHIUSA}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        user = request.user
        iscrizione = self.get_object()
        evento = iscrizione.evento
        if aula_chiusa(evento, user):
            return Response({'detail': MSG_AULA_CHIUSA}, status=status.HTTP_403_FORBIDDEN)
        # Tra i ruoli di sede solo l'Admin elimina gli iscritti (l'Admin EHS anche, ma solo
        # sulle formazioni EHS): HO/Area segnano le presenze.
        if user.livello_accesso in ('ho', 'area') or (user.livello_accesso == 'admin_ehs' and not evento.is_ehs):
            return Response({'detail': 'Solo l\'Admin può eliminare un iscritto.'}, status=status.HTTP_403_FORBIDDEN)
        if evento.is_ehs and senza_limiti(evento, user):
            # Su un'aula EHS già completata il signal non tocca lo storico: qui si toglie
            # anche il partecipante e la riga del registro nata da quell'aula.
            from ehs.models import EHSSessione
            from ehs.services import rimuovi_partecipante_completata
            sessione = EHSSessione.objects.filter(calendario_evento=evento, stato='COMPLETATA').first()
            if sessione is not None:
                rimuovi_partecipante_completata(sessione, iscrizione.user)
        if opera_per_negozio(user):
            # Edizione su più giornate: conta la prima giornata.
            if oltre_soglia(iscrizione.evento):
                return Response(
                    {'detail': f'Eliminazione bloccata: mancano meno di {testo_soglia(iscrizione.evento)} all\'evento. Invia una richiesta di cancellazione.'},
                    status=status.HTTP_403_FORBIDDEN
                )
        giornate_sorelle(iscrizione).delete()
        return super().destroy(request, *args, **kwargs)


def filtra_profili(qs, request):
    """Dettaglio: di norma solo i profili attivi; con ?disattivati=1 solo i disattivati
    (pagina Dettaglio disattivati, Admin e Admin EHS). Le Stats non usano questo filtro."""
    from rest_framework.exceptions import PermissionDenied
    if request.query_params.get('disattivati'):
        if request.user.livello_accesso not in ('admin', 'admin_ehs'):
            raise PermissionDenied('Solo Admin e Admin EHS vedono il dettaglio dei profili disattivati.')
        return qs.filter(user__is_active=False)
    return qs.filter(user__is_active=True)


class DeleteAssentiView(APIView):
    """DELETE /iscrizioni/assenti/ — rimuove tutte le iscrizioni con stato='assente'."""
    permission_classes = [IsAdminOrHOOrAreaEHS]

    def delete(self, request):
        user = request.user
        if sola_visione_iscrizioni(user):
            return Response({'detail': MSG_SOLA_VISIONE_AREA}, status=403)
        qs = filtra_profili(Iscrizione.objects.filter(stato='assente'), request)
        if sola_visione_ehs(user):
            qs = qs.exclude(evento__is_ehs=True)
        if opera_per_negozio(user):
            qs = qs.filter(user__store_id=negozio_attivo_id(user))
        params = request.query_params
        if params.get('data_da'):
            qs = qs.filter(evento__data__gte=params['data_da'])
        if params.get('data_a'):
            qs = qs.filter(evento__data__lte=params['data_a'])
        if params.get('ruolo'):
            qs = qs.filter(user__ruolo_id=params['ruolo'])
        if params.get('tipologia'):
            qs = qs.filter(evento__attivita__tipologia=params['tipologia'])
        if params.get('store') and user.livello_accesso in ('admin', 'admin_ehs', 'ho', 'area'):
            qs = qs.filter(user__store_id=params['store'])
        count, _ = qs.delete()
        return Response({'eliminati': count})


class ReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.livello_accesso == 'base':
            return Response({'detail': 'Accesso negato.'}, status=403)
        serializer = IscrizioneSerializer(self.get_queryset(request), many=True)
        return Response(serializer.data)

    @staticmethod
    def get_queryset(request):
        user = request.user
        qs = Iscrizione.objects.select_related(
            'user', 'user__store', 'user__ruolo',
            'evento', 'evento__attivita', 'evento__location_store'
        ).filter(stato__in=['partecipato', 'assente', 'iscritto'])
        qs = filtra_profili(qs, request)

        if opera_per_negozio(user):
            qs = qs.filter(user__store_id=negozio_attivo_id(user))

        params = request.query_params
        if params.get('data_da'):
            qs = qs.filter(evento__data__gte=params['data_da'])
        if params.get('data_a'):
            qs = qs.filter(evento__data__lte=params['data_a'])
        if params.get('ruolo'):
            qs = qs.filter(user__ruolo_id=params['ruolo'])
        if params.get('tipologia'):
            qs = qs.filter(evento__attivita__tipologia=params['tipologia'])
        if params.get('store') and user.livello_accesso in ('admin', 'admin_ehs', 'ho', 'area'):
            qs = qs.filter(user__store_id=params['store'])
        return qs.order_by('-evento__data')


class ReportExcelView(APIView):
    """GET /report/excel/ — stesse righe e filtri del Dettaglio, in un file Excel
    pronto da leggere: intestazione fissa, filtri sulle colonne, stato colorato."""
    permission_classes = [IsAuthenticated]

    COLONNE = [('Data', 12), ('Attività', 48), ('Ore', 7), ('Tipologia', 12), ('Store', 26),
               ('Collaboratore', 30), ('Ruolo', 22), ('Sesso', 7), ('Location', 30), ('Stato', 13)]
    TIPOLOGIE = {'ld': 'L&D', 'recruiting': 'Recruiting', 'ehs': 'EHS', 'payroll': 'Payroll', 'altro': 'Altro'}
    STATI = {'partecipato': ('Partecipato', 'D1FAE5'), 'assente': ('Assente', 'FEE2E2'), 'iscritto': ('Iscritto', 'DBEAFE')}

    def get(self, request):
        from io import BytesIO
        from django.http import HttpResponse
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill

        if request.user.livello_accesso == 'base':
            return Response({'detail': 'Accesso negato.'}, status=403)

        wb = Workbook()
        ws = wb.active
        ws.title = 'Dettaglio'
        ws.append([nome for nome, _ in self.COLONNE])
        for i, (_, larghezza) in enumerate(self.COLONNE, start=1):
            cella = ws.cell(row=1, column=i)
            cella.font = Font(bold=True, color='FFFFFF')
            cella.fill = PatternFill('solid', fgColor='1F2937')
            cella.alignment = Alignment(vertical='center')
            ws.column_dimensions[cella.column_letter].width = larghezza

        for isc in ReportView.get_queryset(request):
            ev, u = isc.evento, isc.user
            stato, colore = self.STATI.get(isc.stato, (isc.stato, None))
            ws.append([
                ev.data, ev.attivita.nome, float(ev.ore_totali) if ev.ore_totali else None,
                self.TIPOLOGIE.get(ev.attivita.tipologia, ev.attivita.tipologia),
                u.store.nome if u.store else '', f'{u.cognome} {u.nome}',
                u.ruolo.nome if u.ruolo else '', u.sesso or '', ev.location_display or '', stato,
            ])
            ws.cell(row=ws.max_row, column=1).number_format = 'DD/MM/YYYY'
            if colore:
                ws.cell(row=ws.max_row, column=10).fill = PatternFill('solid', fgColor=colore)

        ws.freeze_panes = 'A2'
        ws.auto_filter.ref = ws.dimensions
        buffer = BytesIO()
        wb.save(buffer)
        risposta = HttpResponse(
            buffer.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        risposta['Content-Disposition'] = f'attachment; filename="dettaglio_{date.today():%Y%m%d}.xlsx"'
        from users.audit import filtri_leggibili, log_download
        log_download(request.user, 'Export Excel Dettaglio', f'{ws.max_row - 1} righe',
                     filtri_leggibili(request.query_params, ('data_da', 'data_a', 'store', 'ruolo', 'tipologia',
                                                             'attivita', 'stato', 'search', 'disattivati')))
        return risposta


class RichiestaCancellazioneListCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.query_params.get('da_vedere'):
            return self._da_vedere(request.user)
        from django.db.models import Q
        user = request.user
        qs = RichiestaCancellazione.objects.select_related(
            'richiedente', 'richiedente__store', 'negozio',
            'processed_by',
            'iscrizione', 'iscrizione__user', 'iscrizione__user__store',
            'iscrizione__evento', 'iscrizione__evento__attivita',
        )
        # Le richieste sulle formazioni EHS le valida l'EHS Admin (l'Admin le vede tutte):
        # ?ambito=ehs le mostra da sole, ?ambito=altro le esclude.
        ambito = request.query_params.get('ambito')
        if ambito == 'ehs':
            qs = qs.filter(snap_tipologia=TIPOLOGIA_EHS)
        elif ambito == 'altro':
            qs = qs.exclude(snap_tipologia=TIPOLOGIA_EHS)
        if opera_per_negozio(user):
            qs = qs.filter(negozio_id=negozio_attivo_id(user))
        elif user.livello_accesso == 'admin':
            pass  # vede tutto
        elif user.livello_accesso == 'admin_ehs':
            qs = qs.filter(snap_tipologia=TIPOLOGIA_EHS)
        elif user.livello_accesso == 'ho':
            # L'HO gestisce le richieste sulle formazioni create da sé o dal suo gruppo (L&D, Recruiting)
            # e rivede quelle che ha già deciso.
            qs = qs.exclude(snap_tipologia=TIPOLOGIA_EHS).filter(q_richieste_ho(user))
        else:
            return Response([], status=200)
        stato = request.query_params.get('stato')
        if stato:
            qs = qs.filter(stato=stato)
        return Response(RichiestaCancellazioneSerializer(qs, many=True).data)

    @staticmethod
    def _da_vedere(user):
        """?da_vedere=1: richieste sulle mie formazioni decise da altri, che non ho ancora segnato come viste."""
        qs = (RichiestaCancellazione.objects.filter(autore_attivita=user, autore_visto=False)
              .select_related('richiedente', 'richiedente__store', 'negozio', 'processed_by', 'autore_attivita')
              .order_by('-processed_at'))
        return Response(RichiestaCancellazioneSerializer(qs, many=True).data)

    def post(self, request):
        user = request.user
        if user.livello_accesso not in ('admin', 'ho') and not opera_per_negozio(user):
            return Response({'detail': 'Non autorizzato.'}, status=403)

        iscrizione_id = request.data.get('iscrizione')
        motivazione = request.data.get('motivazione', '').strip()
        if not iscrizione_id or not motivazione:
            return Response({'detail': 'Iscrizione e motivazione obbligatorie.'}, status=400)

        try:
            iscrizione = Iscrizione.objects.select_related(
                'user', 'user__store', 'evento', 'evento__attivita'
            ).get(pk=iscrizione_id)
        except Iscrizione.DoesNotExist:
            return Response({'detail': 'Iscrizione non trovata.'}, status=404)

        if iscrizione.evento.is_ehs and sola_visione_ehs(user):
            return Response({'detail': MESSAGGIO_SOLA_VISIONE_EHS}, status=403)
        if opera_per_negozio(user) and iscrizione.user.store_id != negozio_attivo_id(user):
            return Response({'detail': 'Iscrizione non di questo store.'}, status=403)

        if not oltre_soglia(iscrizione.evento):
            return Response({'detail': f'Puoi eliminare direttamente (più di {testo_soglia(iscrizione.evento)} all\'evento).'}, status=400)

        richiesta = RichiestaCancellazione.objects.create(
            iscrizione=iscrizione,
            richiedente=user,
            autore_attivita=iscrizione.evento.created_by,
            negozio=iscrizione.user.store,
            motivazione=motivazione,
            snap_attivita_nome=iscrizione.evento.attivita.nome,
            snap_evento_data=iscrizione.evento.data,
            snap_partecipante_nome=f'{iscrizione.user.cognome} {iscrizione.user.nome}',
            snap_store_nome=iscrizione.user.store.nome if iscrizione.user.store else '',
            snap_tipologia=iscrizione.evento.attivita.tipologia,
        )
        return Response(RichiestaCancellazioneSerializer(richiesta).data, status=201)


class RichiestaCancellazioneDetailView(APIView):
    permission_classes = [IsAdminOrHOEHS]

    def patch(self, request, pk):
        try:
            richiesta = RichiestaCancellazione.objects.select_related(
                'iscrizione', 'iscrizione__user', 'iscrizione__user__store',
                'iscrizione__evento', 'iscrizione__evento__attivita', 'autore_attivita__ruolo',
            ).get(pk=pk)
        except RichiestaCancellazione.DoesNotExist:
            return Response(status=404)

        ehs = richiesta.snap_tipologia == TIPOLOGIA_EHS
        livello = request.user.livello_accesso
        if (ehs and livello == 'ho') or (not ehs and livello == 'admin_ehs'):
            return Response({'detail': 'Le richieste EHS le valida l\'EHS Admin, le altre Admin/HO.'}, status=403)
        # L'HO decide sulle richieste delle formazioni create da sé o dal suo gruppo (L&D, Recruiting).
        if livello == 'ho' and not ho_puo_decidere(request.user, richiesta):
            return Response({'detail': "Puoi gestire solo le richieste sulle formazioni create da te o dal tuo gruppo "
                                       "(L&D o Recruiting): questa la gestisce chi ha creato la formazione o l'Admin."},
                            status=403)

        nuovo_stato = request.data.get('stato')
        if nuovo_stato not in ('approvata', 'rifiutata'):
            return Response({'detail': 'Stato non valido.'}, status=400)

        if richiesta.stato != 'pending':
            return Response({'detail': 'Richiesta già processata.'}, status=400)

        if nuovo_stato == 'approvata' and richiesta.iscrizione:
            giornate_sorelle(richiesta.iscrizione).delete()
            richiesta.iscrizione.delete()
            richiesta.iscrizione = None  # allinea oggetto in-memory al SET_NULL del DB

        richiesta.stato = nuovo_stato
        richiesta.processed_by = request.user
        richiesta.processed_at = timezone.now()
        richiesta.notifica_letta = False
        # Decisa da un'altra persona: l'autore della formazione la ritrova con i dettagli finché non clicca "Visto".
        if not ehs and richiesta.autore_attivita_id and richiesta.autore_attivita_id != request.user.id:
            richiesta.autore_visto = False
        richiesta.save()

        return Response(RichiestaCancellazioneSerializer(richiesta).data)




class RichiestaCancellazioneVistoView(APIView):
    """POST /richieste-cancellazione/<pk>/visto/ — l'autore della formazione toglie dal suo elenco
    una richiesta gestita da un'altra persona."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        aggiornate = RichiestaCancellazione.objects.filter(pk=pk, autore_attivita=request.user).update(autore_visto=True)
        if not aggiornate:
            return Response({'detail': 'Richiesta non trovata.'}, status=404)
        return Response(status=204)
