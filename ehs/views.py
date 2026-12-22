import mimetypes
import random

from django.db import transaction
from django.db.models import ProtectedError, Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import generics
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from events.models import Evento
from stores.models import Store

from django.contrib.auth import get_user_model

from users.models import Role
from users.negozio import etichetta_profilo, negozio_attivo, negozio_attivo_id, opera_per_negozio
from users.permissions import IsAdmin, IsAdminEHS, IsAdminOrHOEHS

from . import services
from .models import (
    EHSConfigurazione,
    EHSCorso,
    EHSEsportazioneDocumenti,
    EHSFormazione,
    EHSMansione,
    EHSNotificaNuovaRichiesta,
    EHSObbligo,
    EHSPartecipante,
    EHSSessione,
    EHSRichiestaInserimento,
    EHSSessioneDocumento,
)
from .serializers import (
    EHSCalendarioEventoSerializer,
    EHSCorsoSerializer,
    EHSFormazioneSerializer,
    EHSFornitoreSerializer,
    EHSMansioneSerializer,
    EHSObbligoSerializer,
    EHSPersonaSerializer,
    EHSSessioneDetailSerializer,
    EHSSessioneDocumentoSerializer,
    EHSSessioneListSerializer,
)
from .services import TransizioneNonValida

User = get_user_model()

# Livelli con accesso alla sezione EHS (§4: la matrice permessi copre esplicitamente
# solo STORE/FORNITORE/ADMIN; HO è incluso per coerenza con il resto di Kollegas,
# dove è trattato quasi ovunque come equivalente ad ADMIN — vedi step 3).
# 'area' entra solo in lettura: le scritture le blocca SolaVisioneEHSMiddleware.
RUOLI_EHS = ('store', 'pc', 'pcbp', 'storemgr', 'fornitore', 'admin', 'admin_ehs', 'ho', 'area')


def _parse_data(value):
    if not value:
        return None
    dt = parse_datetime(value)
    return dt


def _genera_codice_corso():
    """Codice EHS + 4 cifre random, univoco. Il numero di combinazioni (10000) rende
    la collisione rara: si ritenta finché non se ne trova una libera."""
    while True:
        codice = f'EHS{random.randint(0, 9999):04d}'
        if not EHSCorso.objects.filter(codice=codice).exists():
            return codice


class EHSCorsoListCreateView(generics.ListCreateAPIView):
    """Catalogo dei corsi EHS selezionabili in 'Nuova Richiesta'. Store/fornitore
    vedono solo i corsi attivi (per la tendina); Admin/HO vedono anche quelli
    disattivati, per poterli gestire/riattivare dalla pagina di gestione."""
    serializer_class = EHSCorsoSerializer
    pagination_class = None  # il frontend si aspetta un array semplice, non paginato

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminOrHOEHS()]

    def get_queryset(self):
        user = self.request.user
        if user.livello_accesso not in RUOLI_EHS:
            return EHSCorso.objects.none()
        qs = EHSCorso.objects.prefetch_related('offerte__fornitore', 'offerte__negozi').order_by('nome')
        if user.livello_accesso not in ('admin', 'admin_ehs', 'ho'):
            qs = qs.filter(attivo=True)
        # ?richiedibili=1: solo i corsi con almeno un fornitore (tendina di 'Nuova Richiesta').
        if self.request.query_params.get('richiedibili'):
            qs = qs.filter(attivo=True, offerte__isnull=False).distinct()
            # Negozi (22/12/2026): solo i corsi in cui il negozio è nel perimetro di un fornitore principale.
            if opera_per_negozio(user):
                negozio = negozio_attivo(user)
                qs = qs.filter(Q(offerte__secondario=False) & (Q(offerte__tutti_negozi=True) | Q(offerte__negozi=negozio))).distinct()
        return qs

    def perform_create(self, serializer):
        serializer.save(codice=_genera_codice_corso())


class EHSCorsoDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = EHSCorsoSerializer
    queryset = EHSCorso.objects.prefetch_related('offerte__fornitore', 'offerte__negozi')

    def get_permissions(self):
        # Disattivare un corso: Admin e Admin EHS. Riattivarlo solo l'Admin generale,
        # l'unico che vede la sezione Disattivati > Corsi disattivati.
        if self.request.method == 'DELETE':
            return [IsAdminEHS()]
        if 'attivo' in self.request.data:
            return [IsAdmin()]
        return [IsAdminOrHOEHS()]

    def perform_destroy(self, instance):
        # Non elimina fisicamente: potrebbe essere referenziato da sessioni storiche.
        instance.attivo = False
        instance.save(update_fields=['attivo'])


class EHSCorsoFornitoriView(APIView):
    """GET /ehs/corsi/<pk>/fornitori/?negozio=<id> — fornitori che erogano il corso
    per il negozio ('idonei') e quelli richiedibili solo in via eccezionale. Per lo
    store il negozio è sempre il proprio."""
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        user = request.user
        if user.livello_accesso not in ('store', 'pc', 'pcbp', 'storemgr', 'admin', 'admin_ehs', 'ho'):
            return Response({'detail': 'Non autorizzato.'}, status=403)
        corso = get_object_or_404(EHSCorso, pk=pk)
        if opera_per_negozio(user):
            negozio = negozio_attivo(user)
        else:
            negozio_id = request.query_params.get('negozio')
            negozio = Store.objects.filter(pk=negozio_id).first() if negozio_id else None
        if negozio is None:
            return Response({'idonei': [], 'eccezionali': []})
        secondari = set(corso.offerte.filter(secondario=True).values_list('fornitore_id', flat=True))
        idonei = EHSFornitoreSerializer(services.fornitori_idonei(corso, negozio), many=True).data
        for f in idonei:
            f['secondario'] = f['id'] in secondari
        # I principali per primi: i secondari richiedono la validazione dell'EHS Admin.
        idonei.sort(key=lambda f: f['secondario'])
        return Response({
            'idonei': idonei,
            'eccezionali': EHSFornitoreSerializer(services.fornitori_eccezionali(corso, negozio), many=True).data,
        })


class EHSVerificaPartecipanteView(APIView):
    """GET /ehs/verifica-partecipante/?utente=<id>&corso=<id>[&evento=<id>] — dice se
    l'utente ha già questo corso valido (dal registro formazioni) e, se è indicato
    l'evento, se può iscriversi: un corso valido si rinnova solo negli ultimi
    GIORNI_RINNOVO_ANTICIPATO giorni prima della scadenza."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        utente_id = request.query_params.get('utente')
        corso_id = request.query_params.get('corso')
        if not utente_id or not corso_id:
            return Response({'valido': False})
        utente = get_object_or_404(User, pk=utente_id)
        corso = get_object_or_404(EHSCorso, pk=corso_id)
        f = services.ultima_formazione(utente, corso)
        oggi = timezone.now().date()
        if not f or (f.scadenza and f.scadenza < oggi):
            return Response({'valido': False})
        risposta = {'valido': True, 'corso_nome': corso.nome, 'scadenza_formazione': f.scadenza,
                    'rinnovabile_dal': services.rinnovabile_dal(f), 'bloccato': False}
        evento = Evento.objects.filter(pk=request.query_params.get('evento')).first() \
            if request.query_params.get('evento') else None
        if evento and risposta['rinnovabile_dal'] and evento.data < risposta['rinnovabile_dal']:
            risposta['bloccato'] = True
        return Response(risposta)


class EHSSessioneListCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def get_queryset_per_ruolo(self, user):
        qs = EHSSessione.objects.select_related('corso', 'negozio', 'fornitore', 'fornitore_richiesto', 'creata_da').prefetch_related('documenti')
        if opera_per_negozio(user):
            qs = qs.filter(negozio=negozio_attivo(user))
        elif user.livello_accesso == 'fornitore':
            # Ogni fornitore vede ed agisce solo ed esclusivamente sulle proprie sessioni.
            qs = qs.filter(fornitore=user)
        return qs

    def get(self, request):
        user = request.user
        if user.livello_accesso not in RUOLI_EHS:
            return Response([])
        qs = self.get_queryset_per_ruolo(user)
        stato = request.query_params.get('stato')
        if stato:
            qs = qs.filter(stato=stato)
        return Response(EHSSessioneListSerializer(qs.order_by('-creata_il'), many=True).data)

    def post(self, request):
        user = request.user
        if user.livello_accesso not in ('store', 'pc', 'pcbp', 'storemgr', 'admin', 'admin_ehs', 'ho'):
            return Response({'detail': 'Non autorizzato.'}, status=403)

        corso_id = request.data.get('corso')
        contatto_nome = (request.data.get('contatto_negozio_nome') or '').strip()
        note = request.data.get('note', '')
        partecipanti_previsti = request.data.get('partecipanti_previsti') or None
        data_suggerita_store = _parse_data(request.data.get('data_suggerita_store'))

        if not corso_id or not contatto_nome:
            return Response({'detail': 'Corso e contatto negozio sono obbligatori.'}, status=400)

        try:
            corso = EHSCorso.objects.get(pk=corso_id, attivo=True)
        except EHSCorso.DoesNotExist:
            return Response({'detail': 'Corso non trovato.'}, status=404)

        if opera_per_negozio(user):
            negozio = negozio_attivo(user)
            if not negozio:
                return Response({'detail': 'Utente senza negozio associato.'}, status=400)
        else:
            negozio_id = request.data.get('negozio')
            if not negozio_id:
                return Response({'detail': 'Negozio obbligatorio.'}, status=400)
            negozio = get_object_or_404(Store, pk=negozio_id)

        # Il fornitore va scelto tra quelli che erogano il corso per il negozio (se è
        # uno solo viene assegnato in automatico); con 'eccezionale' può essere un
        # fornitore fuori perimetro, e la richiesta passa prima dall'EHS Admin.
        fornitore = None
        fornitore_id = request.data.get('fornitore')
        if fornitore_id:
            fornitore = get_object_or_404(User, pk=fornitore_id, livello_accesso='fornitore')
        eccezionale = str(request.data.get('eccezionale', '')).lower() in ('true', '1', 'on')

        try:
            sessione = services.crea_richiesta(
                user, corso, negozio, contatto_nome, '', note, fornitore=fornitore,
                partecipanti_previsti=partecipanti_previsti, data_suggerita_store=data_suggerita_store,
                modalita=request.data.get('modalita') or 'PRESENZA',
                eccezionale=eccezionale,
                motivazione_eccezione=request.data.get('motivazione_eccezione') or '',
            )
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=400)
        return Response(EHSSessioneDetailSerializer(sessione, context={'request': request}).data, status=201)


class BaseEHSSessioneActionView(APIView):
    """Base comune alle azioni sulla macchina a stati: recupera la sessione applicando
    la stessa visibilità per ruolo della lista (§4), senza duplicare la logica."""
    permission_classes = [IsAuthenticated]

    def get_sessione_visibile(self, request, pk):
        user = request.user
        qs = EHSSessioneListCreateView().get_queryset_per_ruolo(user)
        if user.livello_accesso in ('admin', 'admin_ehs', 'ho', 'area'):
            qs = EHSSessione.objects.select_related('corso', 'negozio', 'fornitore', 'fornitore_richiesto', 'creata_da')
        return get_object_or_404(qs, pk=pk)

    def risposta(self, request, sessione):
        return Response(EHSSessioneDetailSerializer(sessione, context={'request': request}).data)

    def esegui(self, request, pk, azione, status_errore=403):
        """Recupera la sessione visibile, applica l'azione di servizio e risponde
        con il dettaglio aggiornato (o con l'errore della macchina a stati)."""
        sessione = self.get_sessione_visibile(request, pk)
        try:
            sessione = azione(sessione) or sessione
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=status_errore)
        sessione.refresh_from_db()
        return self.risposta(request, sessione)


TESTO_CONFERMA_ELIMINAZIONE = 'ELIMINA DEFINITIVAMENTE'


class EHSSessioneDetailView(BaseEHSSessioneActionView):
    def get(self, request, pk):
        sessione = self.get_sessione_visibile(request, pk)
        return self.risposta(request, sessione)

    def delete(self, request, pk):
        """Eliminazione definitiva di una formazione pianificata: solo Admin / Admin EHS,
        con la frase di conferma digitata per esteso."""
        if request.user.livello_accesso not in ('admin', 'admin_ehs'):
            return Response({'detail': 'Solo Admin e Admin EHS possono eliminare una formazione.'}, status=403)
        if (request.data.get('conferma') or '').strip() != TESTO_CONFERMA_ELIMINAZIONE:
            return Response({'detail': f'Per confermare digita {TESTO_CONFERMA_ELIMINAZIONE}.'}, status=400)
        services.elimina_sessione(get_object_or_404(EHSSessione, pk=pk))
        return Response(status=204)


class EHSProponiDataView(BaseEHSSessioneActionView):
    def patch(self, request, pk):
        sessione = self.get_sessione_visibile(request, pk)
        data_proposta = _parse_data(request.data.get('data_proposta'))
        docente_nome = (request.data.get('docente_nome') or '').strip()
        docente_telefono = (request.data.get('docente_telefono') or '').strip()
        if not data_proposta:
            return Response({'detail': 'data_proposta obbligatoria (ISO datetime).'}, status=400)
        if not docente_nome or not docente_telefono:
            return Response({'detail': 'Nome del docente e telefono (docente o ente) sono obbligatori.'}, status=400)
        link_online = request.data.get('link_online')
        link_online = link_online.strip() if isinstance(link_online, str) else None
        try:
            sessione = services.proponi_data(sessione, request.user, data_proposta, docente_nome, docente_telefono,
                                             link_online=link_online,
                                             partecipanti_min=request.data.get('partecipanti_min'),
                                             partecipanti_max=request.data.get('partecipanti_max'),
                                             modalita=request.data.get('modalita'))
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=403)
        return self.risposta(request, sessione)


class EHSRispondiDataView(BaseEHSSessioneActionView):
    def patch(self, request, pk):
        sessione = self.get_sessione_visibile(request, pk)
        accetta = bool(request.data.get('accetta'))
        nuova_data = _parse_data(request.data.get('nuova_data'))
        try:
            sessione = services.rispondi_data(sessione, request.user, accetta, nuova_data)
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=403)
        return self.risposta(request, sessione)


class EHSAccettaContropropostaView(BaseEHSSessioneActionView):
    """Il fornitore accetta così com'è la data contro-proposta dallo store."""
    def patch(self, request, pk):
        sessione = self.get_sessione_visibile(request, pk)
        try:
            sessione = services.accetta_controproposta(sessione, request.user)
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=403)
        return self.risposta(request, sessione)


class EHSChiudiAulaView(BaseEHSSessioneActionView):
    """'Aula completata': il fornitore indica solo presenti e assenti
    ('presente_<id>' bool, 'motivo_<id>' opzionale per gli assenti). I documenti si
    caricano dopo, dal menù Richieste (sezioni Presenze e Attestati)."""
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, pk):
        sessione = self.get_sessione_visibile(request, pk)
        presenze, assenze_motivo = {}, {}
        for p in sessione.partecipanti.all():
            presenze[p.id] = str(request.data.get(f'presente_{p.id}', '')).lower() in ('true', '1', 'on')
            # Il motivo dell'assenza non è un'informazione del fornitore: lo indica solo l'Admin.
            motivo = request.data.get(f'motivo_{p.id}') if request.user.livello_accesso != 'fornitore' else None
            if motivo:
                assenze_motivo[p.id] = motivo
        try:
            sessione = services.chiudi_aula(sessione, presenze, None, request.user, assenze_motivo)
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=403)
        return self.risposta(request, sessione)


class EHSModificaPresenzeView(BaseEHSSessioneActionView):
    """Admin / Admin EHS correggono presenti e assenti di un'aula già completata
    (stessi campi della chiusura: 'presente_<id>', 'motivo_<id>')."""
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, pk):
        sessione = self.get_sessione_visibile(request, pk)
        presenze, assenze_motivo = {}, {}
        for p in sessione.partecipanti.all():
            valore = request.data.get(f'presente_{p.id}')
            if valore is None:
                continue
            presenze[p.id] = str(valore).lower() in ('true', '1', 'on')
            motivo = request.data.get(f'motivo_{p.id}')
            if motivo:
                assenze_motivo[p.id] = motivo
        try:
            sessione = services.modifica_presenze(sessione, request.user, presenze, assenze_motivo)
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=403)
        return self.risposta(request, sessione)


class EHSAssegnaFornitoreView(BaseEHSSessioneActionView):
    """Assegna un fornitore idoneo a una richiesta ancora senza fornitore o rimasta
    senza fornitore disponibile (store o Admin/HO) — necessario perché un fornitore
    vede solo le proprie sessioni: senza assegnazione nessuno riceverebbe la richiesta."""
    def patch(self, request, pk):
        sessione = self.get_sessione_visibile(request, pk)
        fornitore_id = request.data.get('fornitore')
        if not fornitore_id:
            return Response({'detail': 'fornitore obbligatorio.'}, status=400)
        fornitore = get_object_or_404(User, pk=fornitore_id, livello_accesso='fornitore')
        try:
            sessione = services.assegna_fornitore(sessione, request.user, fornitore)
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=403)
        return self.risposta(request, sessione)


class EHSAnnullaView(BaseEHSSessioneActionView):
    def patch(self, request, pk):
        sessione = self.get_sessione_visibile(request, pk)
        try:
            sessione = services.annulla_sessione(sessione, request.user)
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=400)
        return self.risposta(request, sessione)


class EHSNonDisponibileView(BaseEHSSessioneActionView):
    """Il fornitore segnala di non poter erogare la formazione richiesta."""
    def patch(self, request, pk):
        motivo = (request.data.get('motivo') or '').strip()
        return self.esegui(request, pk, lambda s: services.dichiara_non_disponibile(s, request.user, motivo))


class EHSRichiestaEccezionaleView(BaseEHSSessioneActionView):
    """Lo store chiede un fornitore fuori dal proprio perimetro (da approvare EHS Admin)."""
    def patch(self, request, pk):
        fornitore_id = request.data.get('fornitore')
        if not fornitore_id:
            return Response({'detail': 'fornitore obbligatorio.'}, status=400)
        fornitore = get_object_or_404(User, pk=fornitore_id, livello_accesso='fornitore')
        motivazione = request.data.get('motivazione') or ''
        return self.esegui(request, pk, lambda s: services.richiedi_eccezione(s, request.user, fornitore, motivazione))


class EHSDecidiEccezioneView(BaseEHSSessioneActionView):
    """L'EHS Admin approva ('approva': true) o rifiuta una richiesta eccezionale."""
    def patch(self, request, pk):
        approva = bool(request.data.get('approva'))
        nota = (request.data.get('nota') or '').strip()
        return self.esegui(request, pk, lambda s: services.decidi_eccezione(s, request.user, approva, nota))


class EHSLinkOnlineView(BaseEHSSessioneActionView):
    def patch(self, request, pk):
        link = (request.data.get('link_online') or '').strip()
        return self.esegui(request, pk, lambda s: services.aggiorna_link_online(s, request.user, link))


class EHSRimuoviPartecipanteView(BaseEHSSessioneActionView):
    """DELETE /ehs/sessioni/<pk>/partecipanti/<partecipante_id>/ — cancella l'iscrizione
    (store, fornitore o Admin), fino a 3 giorni prima della formazione."""
    def delete(self, request, pk, partecipante_id):
        sessione = self.get_sessione_visibile(request, pk)
        partecipante = get_object_or_404(EHSPartecipante.objects.select_related('utente'),
                                         pk=partecipante_id, sessione=sessione)
        try:
            services.rimuovi_partecipante(sessione, partecipante, request.user)
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=403)
        return self.risposta(request, sessione)


class EHSAttestatiCaricatiView(BaseEHSSessioneActionView):
    """Il fornitore conferma di aver caricato gli attestati su SharePoint."""
    def patch(self, request, pk):
        return self.esegui(request, pk, lambda s: services.segna_attestati_caricati(s, request.user))


class EHSDocumentiView(BaseEHSSessioneActionView):
    """POST /ehs/sessioni/<pk>/documenti/ — il fornitore carica file ('files', ripetuto)
    nella sezione 'tipo' (presenze | attestati), entro 45 giorni dalla chiusura.
    DELETE /ehs/sessioni/<pk>/documenti/<documento_id>/ — rimuove un file caricato per
    errore, finché la sezione non è segnata come completa."""
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, pk):
        tipo = request.data.get('tipo')
        files = request.FILES.getlist('files') or request.FILES.getlist('file')
        return self.esegui(request, pk, lambda s: services.carica_documenti(s, request.user, tipo, files))

    def delete(self, request, pk, documento_id):
        sessione = self.get_sessione_visibile(request, pk)
        documento = get_object_or_404(EHSSessioneDocumento, pk=documento_id, sessione=sessione)
        try:
            services.elimina_documento(sessione, request.user, documento)
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=403)
        sessione.refresh_from_db()
        return self.risposta(request, sessione)


class EHSSezioneCompletaView(BaseEHSSessioneActionView):
    """PATCH /ehs/sessioni/<pk>/sezione-completa/ {tipo} — il fornitore ha terminato
    il caricamento della sezione Presenze o Attestati (la "V" diventa verde)."""
    def patch(self, request, pk):
        tipo = request.data.get('tipo')
        return self.esegui(request, pk, lambda s: services.segna_sezione_completa(s, request.user, tipo))


def _esportazione_json(e):
    if e is None:
        return None
    nome = lambda u: u.nome_completo if u else None
    return {
        'id': e.id, 'creata_il': e.creata_il, 'creata_da': nome(e.creata_da),
        'numero_file': e.numero_file, 'dimensione': e.dimensione,
        'scaricata_il': e.scaricata_il, 'scaricata_da': nome(e.scaricata_da),
        'svuotata_il': e.svuotata_il, 'svuotata_da': nome(e.svuotata_da),
    }


class EHSArchivioDocumentiView(APIView):
    """GET /ehs/archivio-documenti/ — riepilogo dell'archivio mensile (Admin / Admin EHS).
    POST — prepara l'esportazione con i documenti da archiviare (o restituisce quella aperta)."""
    permission_classes = [IsAdminEHS]

    def get(self, request):
        stato = services.stato_archivio()
        stato['esportazione_aperta'] = _esportazione_json(stato['esportazione_aperta'])
        stato['storico'] = [_esportazione_json(e) for e in stato['storico']]
        return Response(stato)

    def post(self, request):
        try:
            esportazione = services.crea_esportazione(request.user)
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=400)
        return Response(_esportazione_json(esportazione))


class EHSArchivioZipView(APIView):
    """GET /ehs/archivio-documenti/<pk>/zip/ — scarica lo ZIP dell'esportazione."""
    permission_classes = [IsAdminEHS]

    def get(self, request, pk):
        import tempfile
        esportazione = get_object_or_404(EHSEsportazioneDocumenti, pk=pk)
        tmp = tempfile.TemporaryFile()
        try:
            services.scrivi_zip_esportazione(esportazione, tmp, request.user)
        except TransizioneNonValida as e:
            tmp.close()
            return Response({'detail': str(e)}, status=400)
        tmp.seek(0)
        nome = f'Kollegas_EHS_documenti_{timezone.localtime(esportazione.creata_il):%Y-%m-%d}.zip'
        from users.audit import log_download
        log_download(request.user, 'Archivio EHS (ZIP)', nome, target_id=esportazione.id)
        return FileResponse(tmp, as_attachment=True, filename=nome, content_type='application/zip')


class EHSArchivioSvuotaView(APIView):
    """POST /ehs/archivio-documenti/<pk>/svuota/ {conferma: 'SVUOTA'} — cancella da
    Kollegas i file già scaricati nello ZIP."""
    permission_classes = [IsAdminEHS]

    def post(self, request, pk):
        esportazione = get_object_or_404(EHSEsportazioneDocumenti, pk=pk)
        try:
            services.svuota_esportazione(esportazione, request.user, request.data.get('conferma'))
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=400)
        return Response(_esportazione_json(esportazione))


class EHSRiapriSezioneView(BaseEHSSessioneActionView):
    """PATCH /ehs/sessioni/<pk>/riapri-sezione/ {tipo} — Admin / Admin EHS riaprono una
    sezione completa per sostituire o aggiungere documenti."""
    def patch(self, request, pk):
        tipo = request.data.get('tipo')
        return self.esegui(request, pk, lambda s: services.riapri_sezione(s, request.user, tipo))


class EHSAulaFornitoreView(APIView):
    """GET /ehs/aula-fornitore/ — corsi erogati dal fornitore con i negozi serviti.
    POST — il fornitore crea in autonomia un'aula, subito confermata sul calendario
    (nessuna conferma del negozio)."""
    permission_classes = [IsAuthenticated]

    # Admin e Admin EHS (22/12/2026) creano l'aula per conto di un fornitore (?fornitore= / campo fornitore).
    LIVELLI_PER_CONTO = ('admin', 'admin_ehs')

    def _fornitore(self, request, valore):
        user = request.user
        if user.livello_accesso == 'fornitore':
            return user, None
        if user.livello_accesso not in self.LIVELLI_PER_CONTO:
            return None, Response({'detail': 'Solo i fornitori EHS, l\'Admin e l\'Admin EHS possono creare un\'aula.'}, status=403)
        if not valore:
            return None, Response({'detail': 'Scegli il fornitore.'}, status=400)
        return get_object_or_404(User, pk=valore, livello_accesso='fornitore', is_active=True), None

    def get(self, request):
        fornitore, errore = self._fornitore(request, request.query_params.get('fornitore'))
        if errore:
            return errore
        return Response(services.opzioni_aula_fornitore(fornitore))

    def post(self, request):
        user = request.user
        fornitore, errore = self._fornitore(request, request.data.get('fornitore'))
        if errore:
            return errore
        d = request.data
        if not d.get('corso') or not d.get('negozio'):
            return Response({'detail': 'Corso e negozio sono obbligatori.'}, status=400)
        corso = get_object_or_404(EHSCorso, pk=d.get('corso'))
        negozio = get_object_or_404(Store, pk=d.get('negozio'))
        try:
            sessione = services.crea_aula_fornitore(
                fornitore, corso, negozio, _parse_data(d.get('data')),
                d.get('docente_nome'), d.get('docente_telefono'),
                d.get('partecipanti_min'), d.get('partecipanti_max'),
                modalita=d.get('modalita') or 'PRESENZA', link_online=d.get('link_online') or '',
                note=d.get('note') or '', operatore=user,
            )
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=400)
        return Response(EHSSessioneDetailSerializer(sessione, context={'request': request}).data, status=201)


class EHSCalendarioView(APIView):
    """GET /api/ehs/calendario/ — eventi del calendario principale (EHS e non, §5.6:
    'restano visibili in sola lettura tutti gli altri eventi'), nessun filtro per
    negozio: stessa visibilità del calendario Kollegas esistente (che oggi non
    restringe per store neanche per il ruolo store — vedi EventoListCreateView).
    Il fornitore vede in chiaro solo le proprie sessioni: ogni altra attività, in
    qualunque store, gli appare solo come 'Occupato' con il nome dello store."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.livello_accesso not in RUOLI_EHS:
            return Response([])
        qs = Evento.objects.select_related(
            'attivita', 'location_store', 'ehs_sessione__corso', 'ehs_sessione__negozio',
        ).prefetch_related('iscrizioni')
        params = request.query_params
        if params.get('anno') and params.get('mese'):
            qs = qs.filter(data__year=params['anno'], data__month=params['mese'])
        qs = qs.order_by('data', 'ora_inizio')
        if request.user.livello_accesso != 'fornitore':
            return Response(EHSCalendarioEventoSerializer(qs, many=True).data)

        risultato = []
        for ev in qs:
            sessione = getattr(ev, 'ehs_sessione', None) if ev.is_ehs else None
            if sessione and sessione.fornitore_id == request.user.id:
                risultato.append(EHSCalendarioEventoSerializer(ev).data)
            else:
                risultato.append(self._occupato(ev))
        return Response(risultato)

    @staticmethod
    def _occupato(ev):
        return {
            'id': ev.id, 'data': ev.data, 'ora_inizio': ev.ora_inizio, 'ora_fine': ev.ora_fine,
            'attivita_nome': 'Occupato', 'attivita_tipologia': 'altro',
            'location_display': ev.location_store.nome if ev.location_store else '',
            'max_partecipanti': 0, 'iscritti_count': 0, 'posti_disponibili': None,
            'is_ehs': False, 'ehs_luogo': '', 'ehs_sessione_id': None, 'ehs_sessione_stato': None,
            'ehs_corso_nome': None, 'ehs_negozio_codice': None, 'ehs_negozio_id': None, 'occupato': True,
        }


DEFAULT_FORNITORE_PASSWORD = 'Primark01!'


class EHSFornitoreListCreateView(APIView):
    """Anagrafica fornitori EHS: gestita solo da Admin/HO, ma leggibile anche da
    Store/Fornitore (serve per il menù a tendina nella nuova richiesta)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.livello_accesso not in RUOLI_EHS:
            return Response([])
        qs = User.objects.filter(livello_accesso='fornitore')
        if request.user.livello_accesso not in ('admin', 'admin_ehs', 'ho'):
            qs = qs.filter(is_active=True)
        return Response(EHSFornitoreSerializer(qs.order_by('fornitore_ragione_sociale'), many=True).data)

    def post(self, request):
        if request.user.livello_accesso not in ('admin', 'admin_ehs', 'ho'):
            return Response({'detail': 'Solo Admin/HO possono creare fornitori EHS.'}, status=403)

        email = (request.data.get('email') or '').strip().lower()
        ragione_sociale = (request.data.get('fornitore_ragione_sociale') or '').strip()
        nome = (request.data.get('nome') or '').strip()
        telefono = (request.data.get('telefono') or '').strip()
        indirizzo = (request.data.get('indirizzo') or '').strip()
        if not email or not ragione_sociale or not nome or not telefono or not indirizzo:
            return Response(
                {'detail': 'Email, nome azienda, nome di riferimento, indirizzo e telefono sono obbligatori.'},
                status=400,
            )

        if User.objects.filter(email=email).exists():
            return Response({'detail': 'Email già in uso.'}, status=400)

        fornitore = User.objects.create_user(
            email=email, password=DEFAULT_FORNITORE_PASSWORD,
            cognome=request.data.get('cognome', ''), nome=nome,
            livello_accesso='fornitore',
            fornitore_ragione_sociale=ragione_sociale,
            telefono=telefono,
            indirizzo=indirizzo,
        )
        fornitore.imposta_password_temporanea(DEFAULT_FORNITORE_PASSWORD)
        fornitore.save()
        data = EHSFornitoreSerializer(fornitore).data
        data['password_iniziale'] = DEFAULT_FORNITORE_PASSWORD
        return Response(data, status=201)


class EHSFornitoreDetailView(APIView):
    permission_classes = [IsAdminOrHOEHS]

    def get_object(self, pk):
        return get_object_or_404(User, pk=pk, livello_accesso='fornitore')

    def patch(self, request, pk):
        fornitore = self.get_object(pk)
        for field in ('fornitore_ragione_sociale', 'cognome', 'nome', 'telefono', 'indirizzo'):
            if field in request.data:
                setattr(fornitore, field, (request.data.get(field) or '').strip())
        if 'email' in request.data:
            nuova_email = (request.data.get('email') or '').strip().lower()
            if nuova_email and User.objects.exclude(pk=fornitore.pk).filter(email=nuova_email).exists():
                return Response({'detail': 'Email già in uso.'}, status=400)
            fornitore.email = nuova_email
        fornitore.save()
        return Response(EHSFornitoreSerializer(fornitore).data)

    def delete(self, request, pk):
        fornitore = self.get_object(pk)
        if request.data.get('definitivo'):
            return self._elimina_definitivamente(request, fornitore)
        fornitore.is_active = False
        fornitore.save(update_fields=['is_active'])
        return Response(status=204)

    def _elimina_definitivamente(self, request, fornitore):
        """Cancellazione definitiva del fornitore (solo Admin / Admin EHS), con la frase
        di conferma. Bloccata se ha ancora formazioni in corso: vanno prima eliminate o
        annullate. Le sessioni storiche restano, senza fornitore collegato."""
        if request.user.livello_accesso not in ('admin', 'admin_ehs'):
            return Response({'detail': 'Solo Admin e Admin EHS possono eliminare un fornitore.'}, status=403)
        if (request.data.get('conferma') or '').strip() != TESTO_CONFERMA_ELIMINAZIONE:
            return Response({'detail': f'Per confermare digita {TESTO_CONFERMA_ELIMINAZIONE}.'}, status=400)
        in_corso = list(EHSSessione.objects.filter(
            Q(fornitore=fornitore) | Q(fornitore_richiesto=fornitore),
        ).exclude(stato__in=('COMPLETATA', 'ANNULLATA', 'RIFIUTATA'))
            .select_related('corso', 'negozio').order_by('data_confermata', 'creata_il'))
        if in_corso:
            # Elenca quali sono, così si trovano subito in EHS Calendar & Aule.
            def descrivi(s):
                data = s.data_confermata or s.data_proposta
                quando = timezone.localtime(data).strftime('%d/%m/%Y') if data else 'senza data'
                return f'• {s.corso.nome} — {s.negozio.nome} — {quando} ({s.get_stato_display()}, aula n. {s.id})'
            elenco = '\n'.join(descrivi(s) for s in in_corso)
            return Response({
                'detail': f'Il fornitore ha ancora {len(in_corso)} formazioni in corso: annullale (o eliminale) '
                          f'da EHS Calendar & Aule prima di cancellarlo.\n{elenco}',
                'formazioni_in_corso': [
                    {'id': s.id, 'corso': s.corso.nome, 'negozio': s.negozio.nome, 'stato': s.stato,
                     'stato_label': s.get_stato_display(), 'data': s.data_confermata or s.data_proposta}
                    for s in in_corso
                ],
            }, status=400)
        try:
            with transaction.atomic():
                fornitore.ehs_offerte.all().delete()
                fornitore.delete()
        except ProtectedError:
            return Response({'detail': 'Il fornitore è collegato ad altri dati e non può essere eliminato: '
                                       'puoi solo disattivarlo.'}, status=400)
        return Response(status=204)


class EHSNotificaNuovaRichiestaView(APIView):
    """Popup + pallino sulla home del fornitore quando gli arriva una nuova richiesta."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if user.livello_accesso != 'fornitore':
            return Response([])
        qs = EHSNotificaNuovaRichiesta.objects.filter(
            fornitore=user, letta=False
        ).select_related('sessione__corso', 'sessione__negozio').order_by('creata_il')
        return Response([
            {
                'id': n.id,
                'sessione_id': n.sessione_id,
                'corso_nome': n.sessione.corso.nome,
                'negozio_nome': str(n.sessione.negozio),
            }
            for n in qs
        ])

    def patch(self, request, pk):
        try:
            n = EHSNotificaNuovaRichiesta.objects.get(pk=pk, fornitore=request.user)
        except EHSNotificaNuovaRichiesta.DoesNotExist:
            return Response(status=404)
        n.letta = True
        n.save(update_fields=['letta'])
        return Response({'ok': True})


class EHSRegistriView(APIView):
    """Sezione 'Registri': sessioni completate con i relativi documenti di chiusura,
    consultabile ma non scaricabile (vedi EHSRegistroFileView). Admin/HO vedono tutto
    e possono filtrare per negozio/fornitore/corso (query params: negozio, fornitore,
    corso) — necessario dato il volume su tutti i negozi/fornitori."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if user.livello_accesso not in RUOLI_EHS:
            return Response([])
        qs = (EHSSessione.objects.filter(stato='COMPLETATA')
              .select_related('corso', 'negozio', 'fornitore')
              .prefetch_related('partecipanti__utente__store', 'documenti'))
        if opera_per_negozio(user):
            qs = qs.filter(negozio=negozio_attivo(user))
        elif user.livello_accesso == 'fornitore':
            qs = qs.filter(fornitore=user)
        elif user.livello_accesso in ('admin', 'admin_ehs', 'ho', 'area'):
            params = request.query_params
            if params.get('negozio'):
                qs = qs.filter(negozio_id=params['negozio'])
            if params.get('fornitore'):
                qs = qs.filter(fornitore_id=params['fornitore'])
            if params.get('corso'):
                qs = qs.filter(corso_id=params['corso'])
        return Response([
            {
                'id': s.id,
                'corso_nome': s.corso.nome,
                'negozio_nome': str(s.negozio),
                'negozio_id': s.negozio_id,
                'data_confermata': s.data_confermata,
                'docente_nome': s.docente_nome,
                'fornitore_nome': s.fornitore.fornitore_ragione_sociale if s.fornitore else None,
                'fornitore_id': s.fornitore_id,
                'partecipanti_count': s.partecipanti.count(),
                'partecipanti': [
                    {'utente_nome': p.utente.nome_completo, 'utente_long_absence': p.utente.long_absence,
                     'presente': p.presente}
                    for p in s.partecipanti.all()
                ],
                # Con archiviato_il e disponibile la pagina segna ARK e i file da ricaricare.
                'documenti': EHSSessioneDocumentoSerializer(s.documenti.all(), many=True).data,
                'presenze_caricate_il': s.presenze_caricate_il,
                'attestati_caricati_il': s.attestati_caricati_il,
            }
            for s in qs.order_by('-data_confermata')
        ])


class EHSRegistroDeleteView(APIView):
    """DELETE /ehs/registri/<pk>/ — elimina definitivamente l'intera sessione EHS
    completata (documenti di chiusura, presenze, evento sul calendario collegato e
    relative iscrizioni). Azione irreversibile, riservata ad Admin e Admin EHS:
    richiede la conferma testuale esatta 'ELIMINARE DEFINITIVAMENTE' nel body."""
    permission_classes = [IsAdminEHS]

    def delete(self, request, pk):
        sessione = get_object_or_404(EHSSessione, pk=pk, stato='COMPLETATA')
        conferma = (request.data.get('conferma') or '').strip()
        if conferma != 'ELIMINARE DEFINITIVAMENTE':
            return Response({'detail': 'Conferma non valida.'}, status=400)

        for doc in sessione.documenti.all():
            doc.file.delete(save=False)
        if sessione.calendario_evento_id:
            from participants.models import Iscrizione
            Iscrizione.objects.filter(evento_id=sessione.calendario_evento_id).delete()
            sessione.calendario_evento.delete()
        sessione.delete()
        return Response(status=204)


class EHSRegistroFileView(APIView):
    """Serve un documento di chiusura in streaming (mai un URL statico diretto): il
    frontend lo mostra inline (iframe da blob) senza esporre un link scaricabile.
    Senza documento_id serve il primo documento della sessione."""
    permission_classes = [IsAuthenticated]

    def get(self, request, pk, documento_id=None):
        user = request.user
        sessione = get_object_or_404(EHSSessione, pk=pk, stato='COMPLETATA')
        autorizzato = user.livello_accesso in ('admin', 'admin_ehs', 'ho', 'area') or (
            opera_per_negozio(user) and sessione.negozio_id == negozio_attivo_id(user)
        ) or (user.livello_accesso == 'fornitore' and sessione.fornitore_id == user.id)
        if not autorizzato:
            return Response(status=404)
        docs = sessione.documenti.all()
        doc = docs.filter(pk=documento_id).first() if documento_id else docs.first()
        if not doc:
            return Response(status=404)
        content_type = mimetypes.guess_type(doc.nome_originale or doc.file.name)[0] or 'application/octet-stream'
        if doc.archiviato_il:
            return Response({'detail': f'Documento archiviato il {timezone.localtime(doc.archiviato_il):%d/%m/%Y}: '
                                       f"consultare l'archivio aziendale."}, status=410)
        try:
            contenuto = doc.file.open('rb')
        except FileNotFoundError:
            # File caricato prima dell'archivio nel database: è andato perso con un deploy.
            return Response({'detail': 'File non più disponibile sul server: va ricaricato.'}, status=410)
        from users.audit import log_download
        log_download(user, 'Documento aula EHS', f'{doc.nome_originale or doc.file.name} — {sessione}', target_id=doc.id)
        return FileResponse(contenuto, content_type=content_type)

    def delete(self, request, pk, documento_id=None):
        """Solo Admin: cancella il documento dall'aula (la sezione si riapre)."""
        sessione = get_object_or_404(EHSSessione, pk=pk)
        documento = get_object_or_404(EHSSessioneDocumento, pk=documento_id, sessione=sessione)
        try:
            services.elimina_documento_admin(sessione, request.user, documento)
        except TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=403)
        return Response(status=204)


class EHSScadenzeView(APIView):
    """Pannello 'Alert scadenze': formazioni che scadono entro 45 giorni (o già
    scadute) con il countdown. Lo store vede i collaboratori in forza nel proprio
    negozio; Admin/HO tutti, con filtro opzionale ?negozio=<id>."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if opera_per_negozio(user):
            if not negozio_attivo_id(user):
                return Response([])
            negozio = negozio_attivo(user)
        elif user.livello_accesso in ('admin', 'admin_ehs', 'ho'):
            negozio_id = request.query_params.get('negozio')
            negozio = get_object_or_404(Store, pk=negozio_id) if negozio_id else None
        else:
            return Response([])
        # ?ra=1 solo Retail Assistant, ?ra=0 manager e altri ruoli; senza: tutti (contatore della scheda)
        ra = {'1': True, '0': False}.get(request.query_params.get('ra'))
        return Response(services.scadenze_in_arrivo(negozio=negozio, ra=ra))


class EHSConfigurazioneView(APIView):
    """Impostazioni globali EHS (link alla cartella SharePoint degli attestati):
    leggibili da tutti i ruoli EHS, modificabili solo da Admin/EHS Admin."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.livello_accesso not in RUOLI_EHS:
            return Response(status=403)
        config = EHSConfigurazione.get()
        return Response({'sharepoint_attestati_url': config.sharepoint_attestati_url})

    def patch(self, request):
        if request.user.livello_accesso not in ('admin', 'admin_ehs'):
            return Response({'detail': 'Solo Admin/EHS Admin possono modificare la configurazione EHS.'}, status=403)
        url = (request.data.get('sharepoint_attestati_url') or '').strip()
        if url and not url.lower().startswith('https://'):
            return Response({'detail': 'Il link deve iniziare con https://'}, status=400)
        config = EHSConfigurazione.get()
        config.sharepoint_attestati_url = url
        config.save()
        return Response({'sharepoint_attestati_url': config.sharepoint_attestati_url})


# --- Formazione obbligatoria ----------------------------------------------------

# Chi può consultare matrice e registro: Area e Store compresi (lo store solo per il
# proprio negozio). Le modifiche alla matrice sono riservate ad Admin/EHS Admin.
RUOLI_LETTURA_OBBLIGHI = ('admin', 'admin_ehs', 'ho', 'area', 'store', 'pc', 'pcbp', 'storemgr')


def _negozio_consentito(request, negozio_id):
    """Negozio richiesto se l'utente può vederlo: lo store vede solo il proprio."""
    user = request.user
    if opera_per_negozio(user):
        return negozio_attivo(user)
    if user.livello_accesso in RUOLI_LETTURA_OBBLIGHI and negozio_id:
        return Store.objects.filter(pk=negozio_id).first()
    return None


class EHSMatriceView(APIView):
    """GET /ehs/matrice/ — matrice obblighi completa (corsi, ruoli, mansioni, celle).
    PUT /ehs/matrice/ {corso, ruolo|mansione, stato} — imposta una cella:
    stato 'obbligatorio', 'facoltativo' o null per toglierla."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # La matrice "cosa deve fare chi" è consultabile da tutti gli utenti.
        return Response({
            'corsi': EHSCorsoSerializer(services.ordina_colonne_panel(EHSCorso.objects.filter(attivo=True)), many=True).data,
            'ruoli': [{'id': r.id, 'nome': r.nome} for r in
                      Role.objects.order_by('nome')],
            'mansioni': EHSMansioneSerializer(EHSMansione.objects.filter(attivo=True), many=True).data,
            'obblighi': EHSObbligoSerializer(EHSObbligo.objects.all(), many=True).data,
        })

    def put(self, request):
        if request.user.livello_accesso not in ('admin', 'admin_ehs'):
            return Response({'detail': 'Solo Admin/EHS Admin possono modificare la matrice.'}, status=403)
        corso = get_object_or_404(EHSCorso, pk=request.data.get('corso'))
        ruolo_id, mansione_id = request.data.get('ruolo'), request.data.get('mansione')
        if bool(ruolo_id) == bool(mansione_id):
            return Response({'detail': 'Indicare un ruolo oppure una mansione.'}, status=400)
        stato = request.data.get('stato')
        if stato not in ('obbligatorio', 'facoltativo', None):
            return Response({'detail': 'Stato non valido.'}, status=400)
        obbligo = services.imposta_cella_matrice(
            corso,
            ruolo=get_object_or_404(Role, pk=ruolo_id) if ruolo_id else None,
            mansione=get_object_or_404(EHSMansione, pk=mansione_id) if mansione_id else None,
            stato=stato,
        )
        return Response(EHSObbligoSerializer(obbligo).data if obbligo else None)


class EHSMansioneListCreateView(generics.ListCreateAPIView):
    serializer_class = EHSMansioneSerializer
    pagination_class = None
    queryset = EHSMansione.objects.all()

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminEHS()]


class EHSPersoneView(APIView):
    """GET /ehs/persone/?negozio=<id> — persone del negozio soggette alla matrice,
    con mansioni e registro formazioni."""
    permission_classes = [IsAuthenticated]

    LIMITE_RICERCA = 50

    def get(self, request):
        # ?q=<testo>: ricerca "aperta" per cognome, nome o matricola, su tutti i negozi
        # (lo store solo sul proprio). Anche solo il cognome basta.
        testo = (request.query_params.get('q') or '').strip()
        ra = request.query_params.get('ra') == '1'
        if len(testo) >= 2:
            user = request.user
            if opera_per_negozio(user):
                qs = services.persone_monitorate(negozio_attivo(user), ra) if negozio_attivo_id(user) else None
            elif user.livello_accesso in RUOLI_LETTURA_OBBLIGHI:
                qs = services._persone_monitorate_tutte(ra).order_by('cognome', 'nome')
            else:
                qs = None
            if qs is None:
                return Response([])
            for parola in testo.split():
                qs = qs.filter(Q(cognome__icontains=parola) | Q(nome__icontains=parola)
                               | Q(codice_matricola__icontains=parola))
            qs = qs.select_related('store').prefetch_related('ehs_formazioni__corso')[:self.LIMITE_RICERCA]
            return Response(EHSPersonaSerializer(qs, many=True).data)

        negozio = _negozio_consentito(request, request.query_params.get('negozio'))
        if negozio is None:
            return Response([])
        persone = services.persone_monitorate(negozio, ra).prefetch_related('ehs_formazioni__corso')
        return Response(EHSPersonaSerializer(persone, many=True).data)


class EHSPersonaMansioniView(APIView):
    """PUT /ehs/persone/<pk>/mansioni/ {mansioni: [id]} — Admin/EHS Admin per tutti,
    lo store per i collaboratori del proprio negozio."""
    permission_classes = [IsAuthenticated]

    def put(self, request, pk):
        user = request.user
        persona = get_object_or_404(User, pk=pk)
        consentito = (user.livello_accesso in ('admin', 'admin_ehs')
                      or (opera_per_negozio(user) and negozio_attivo_id(user) and persona.store_id == negozio_attivo_id(user)))
        if not consentito:
            return Response({'detail': 'Non autorizzato.'}, status=403)
        mansioni = EHSMansione.objects.filter(pk__in=request.data.get('mansioni') or [])
        persona.ehs_mansioni.set(mansioni)
        return Response({'id': persona.id, 'mansioni': [m.id for m in mansioni]})


class EHSFormazioneCreateView(generics.CreateAPIView):
    """Inserimento manuale nel registro (formazioni svolte fuori dalle aule EHS)."""
    serializer_class = EHSFormazioneSerializer
    permission_classes = [IsAdminEHS]

    def perform_create(self, serializer):
        serializer.save(fonte='manuale', creata_da=self.request.user)


class EHSFormazioneDetailView(generics.DestroyAPIView):
    queryset = EHSFormazione.objects.all()
    permission_classes = [IsAdminEHS]


class EHSCompletamentoView(APIView):
    """GET /ehs/completamento/ — % di completamento della formazione obbligatoria per
    Italia, area e negozio (Admin, EHS Admin, HO, Area)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.livello_accesso not in ('admin', 'admin_ehs', 'ho', 'area'):
            return Response(status=403)
        return Response(services.completamento_obbligatori(ra=request.query_params.get('ra') == '1'))


class EHSCompletamentoNegozioView(APIView):
    """GET /ehs/completamento/negozio/<pk>/ — semaforo persona × corso del negozio.
    Lo store vede solo il proprio."""
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        negozio = _negozio_consentito(request, pk)
        if negozio is None or negozio.pk != pk:
            return Response(status=403)
        return Response(services.completamento_negozio(negozio, ra=request.query_params.get('ra') == '1'))


class EHSCercaFormazioniView(APIView):
    """GET /ehs/cerca-formazioni/ — aule confermate ancora da svolgere, di tutti i negozi,
    con filtri: corso, negozio, citta, dal, al (YYYY-MM-DD), modalita, solo_posti=1.
    Serve allo store per trovare un'aula a cui iscrivere i propri collaboratori senza
    scorrere il calendario mese per mese. Il fornitore vede solo le proprie."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if user.livello_accesso not in RUOLI_EHS:
            return Response([])
        qs = (EHSSessione.objects.filter(stato='CONFERMATA', data_confermata__gte=timezone.now())
              .select_related('corso', 'negozio', 'fornitore').order_by('data_confermata'))
        if user.livello_accesso == 'fornitore':
            qs = qs.filter(fornitore=user)
        p = request.query_params
        if p.get('corso'):
            qs = qs.filter(corso_id=p['corso'])
        if p.get('negozio'):
            qs = qs.filter(negozio_id=p['negozio'])
        if p.get('citta'):
            qs = qs.filter(negozio__comune__icontains=p['citta'].strip())
        if p.get('dal'):
            qs = qs.filter(data_confermata__date__gte=p['dal'])
        if p.get('al'):
            qs = qs.filter(data_confermata__date__lte=p['al'])
        if p.get('modalita') in ('PRESENZA', 'ONLINE', 'ELEARNING'):
            qs = qs.filter(modalita=p['modalita'])
        risultato = []
        for s in qs:
            iscritti = s.partecipanti.count()
            posti = s.partecipanti_max - iscritti if s.partecipanti_max else None
            if p.get('solo_posti') == '1' and posti is not None and posti <= 0:
                continue
            risultato.append({
                'id': s.id, 'corso_id': s.corso_id, 'corso_nome': s.corso.nome,
                'negozio_id': s.negozio_id, 'negozio_nome': s.negozio.nome, 'negozio_comune': s.negozio.comune,
                'data': s.data_confermata, 'durata_ore': s.durata_ore, 'modalita': s.modalita,
                'iscritti': iscritti, 'minimo': services.minimo_partecipanti(s), 'massimo': s.partecipanti_max,
                'posti_liberi': posti, 'evento_id': s.calendario_evento_id,
                'mio_negozio': opera_per_negozio(user) and s.negozio_id == negozio_attivo_id(user),
            })
        return Response(risultato)


class EHSStatsView(APIView):
    """GET /ehs/stats/ — Stats EHS (solo Admin e Admin EHS), separate dalle Stats generali.
    Filtri: corso, fornitore, negozio, data_da, data_a."""
    permission_classes = [IsAdminEHS]

    def get(self, request):
        from .stats import calcola_stats_ehs
        return Response(calcola_stats_ehs(request.query_params))


class EHSStatsExportView(APIView):
    """GET /ehs/stats/export/ — le Stats EHS in Excel, un foglio per vista."""
    permission_classes = [IsAdminEHS]

    def get(self, request):
        import openpyxl
        from django.http import HttpResponse
        from openpyxl.styles import Alignment, Font, PatternFill
        from .stats import calcola_stats_ehs
        from users.audit import filtri_leggibili, log_download

        dati = calcola_stats_ehs(request.query_params)
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        colonne = ['Aule completate', 'Ore erogate', 'Presenti', 'Assenti', 'Maschi', 'Femmine', 'In presenza', 'Online']
        chiavi = ['aule', 'ore_erogate', 'presenti', 'assenti', 'maschi', 'femmine', 'presenza', 'online']

        def foglio(titolo, intestazioni, righe):
            ws = wb.create_sheet(titolo)
            ws.append(intestazioni)
            for c in ws[1]:
                c.font = Font(bold=True, color='FFFFFF')
                c.fill = PatternFill('solid', fgColor='C00000')
                c.alignment = Alignment(horizontal='center', wrap_text=True)
            for r in righe:
                ws.append(r)
            ws.column_dimensions['A'].width = 40
            for i in range(2, len(intestazioni) + 1):
                ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = 14
            ws.freeze_panes = 'A2'

        tot = dati['totale']
        foglio('Totale', ['Voce', 'Valore'],
               [['Aule (tutti gli stati)', dati['aule_totali']], ['Persone formate (uniche)', tot['persone_formate']]]
               + [[n, tot[k]] for n, k in zip(colonne, chiavi)]
               + [[f'Aule {s["etichetta"].lower()}', s['aule']] for s in dati['stati']])
        for titolo, chiave in (('Per corso', 'per_corso'), ('Per fornitore', 'per_fornitore'), ('Per negozio', 'per_negozio')):
            foglio(titolo, [titolo.replace('Per ', '').capitalize()] + colonne,
                   [[r['nome']] + [r[k] for k in chiavi] for r in dati[chiave]])
        foglio('Registro formazioni', ['Corso', 'Totale', 'Da aula', 'Da import file', 'Manuali'],
               [[r['corso'], r['totale'], r['aula'], r['import'], r['manuale']] for r in dati['registro']])

        risposta = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        risposta['Content-Disposition'] = 'attachment; filename="stats_ehs.xlsx"'
        wb.save(risposta)
        log_download(request.user, 'Export Excel Stats EHS', f'{tot["aule"]} aule completate',
                     filtri_leggibili(request.query_params, ('data_da', 'data_a', 'corso', 'fornitore', 'negozio')))
        return risposta


def _richiesta_inserimento_json(r):
    return {
        'id': r.id, 'stato': r.stato, 'data': r.data, 'motivazione': r.motivazione,
        'utente': r.utente_id, 'utente_nome': r.utente.nome_completo,
        'utente_ruolo': r.utente.ruolo.nome if r.utente.ruolo else None,
        'corso': r.corso_id, 'corso_nome': r.corso.nome,
        'negozio_nome': r.utente.store.nome if r.utente.store else None,
        'richiedente_nome': r.richiedente.nome_completo if r.richiedente else None,
        'richiedente_profilo': etichetta_profilo(r.richiedente),
        'processed_by_nome': r.processed_by.nome_completo if r.processed_by else None,
        'created_at': r.created_at,
    }


class EHSRichiesteInserimentoView(APIView):
    """GET /ehs/richieste-inserimento/?stato= — lo store vede le richieste del proprio
    negozio, Admin ed EHS Admin tutte. POST {utente, corso, data, motivazione} — solo store."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        qs = EHSRichiestaInserimento.objects.select_related(
            'utente', 'utente__ruolo', 'utente__store', 'corso', 'richiedente', 'processed_by')
        if opera_per_negozio(user):
            qs = qs.filter(utente__store_id=negozio_attivo_id(user)) if negozio_attivo_id(user) else qs.none()
        elif user.livello_accesso not in services.LIVELLI_APPROVA_INSERIMENTO:
            return Response(status=403)
        stato = request.query_params.get('stato')
        if stato:
            qs = qs.filter(stato=stato)
        return Response([_richiesta_inserimento_json(r) for r in qs])

    def post(self, request):
        from django.utils.dateparse import parse_date

        data = parse_date(str(request.data.get('data') or ''))
        try:
            r = services.crea_richiesta_inserimento(
                request.user, request.data.get('utente'), request.data.get('corso'), data,
                request.data.get('motivazione'))
        except services.TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=400)
        return Response(_richiesta_inserimento_json(r), status=201)


class EHSRichiestaInserimentoDecisioneView(APIView):
    """POST /ehs/richieste-inserimento/<pk>/ {azione: 'approva'|'rifiuta'} — Admin, EHS Admin."""
    permission_classes = [IsAdminEHS]

    def post(self, request, pk):
        richiesta = get_object_or_404(EHSRichiestaInserimento, pk=pk)
        azione = request.data.get('azione')
        if azione not in ('approva', 'rifiuta'):
            return Response({'detail': 'Azione non valida.'}, status=400)
        try:
            services.decidi_richiesta_inserimento(richiesta, request.user, approva=azione == 'approva')
        except services.TransizioneNonValida as e:
            return Response({'detail': str(e)}, status=400)
        return Response(_richiesta_inserimento_json(richiesta))


# --- Storico delle richieste di modifica EHS decise -----------------------------

LIVELLI_DECISORI_EHS = ('admin', 'admin_ehs')


def _negozio_nome(store):
    return store.nome if store else None


class EHSStoricoRichiesteView(APIView):
    """GET /ehs/storico-richieste/ — le richieste di modifica EHS già decise (fornitori da
    validare, inserimenti manuali di formazione, cancellazioni di iscritti), con esito, chi
    ha deciso e quando. L'Admin vede le decisioni di Admin e EHS Admin, l'EHS Admin solo le sue."""
    permission_classes = [IsAdminEHS]

    def get(self, request):
        from participants.models import RichiestaCancellazione
        from participants.views import TIPOLOGIA_EHS
        from .models import EHSSessioneLog

        user = request.user

        def filtro(campo):
            """Chi ha deciso: per l'Admin Admin ed EHS Admin, per l'EHS Admin solo sé stesso."""
            if user.livello_accesso == 'admin':
                return Q(**{f'{campo}__livello_accesso__in': LIVELLI_DECISORI_EHS})
            return Q(**{campo: user})

        righe = []

        # Fornitori secondari e richieste eccezionali: la decisione è nel log della sessione.
        for l in (EHSSessioneLog.objects.filter(filtro('utente'), stato_precedente='IN_APPROVAZIONE')
                  .exclude(stato_nuovo='IN_APPROVAZIONE')
                  .select_related('utente', 'sessione', 'sessione__corso', 'sessione__negozio',
                                  'sessione__creata_da', 'sessione__fornitore_richiesto')):
            s = l.sessione
            rifiutata = l.stato_nuovo == 'RIFIUTATA' or 'non validato' in (l.nota or '')
            righe.append({
                'chiave': f'f{l.id}', 'tipo': 'fornitore', 'tipo_label': 'Fornitore da validare',
                'esito': 'rifiutata' if rifiutata else 'approvata', 'deciso_il': l.timestamp,
                'deciso_da': l.utente.nome_completo if l.utente else None,
                'deciso_da_livello': l.utente.livello_accesso if l.utente else None,
                'negozio': _negozio_nome(s.negozio), 'corso': s.corso.nome, 'persona': None,
                'oggetto': (s.fornitore_richiesto.fornitore_ragione_sociale or s.fornitore_richiesto.nome_completo)
                if s.fornitore_richiesto else None,
                'richiesta_da': s.creata_da.nome_completo if s.creata_da else None,
                'richiesta_il': s.creata_il, 'nota': l.nota,
            })

        for r in (EHSRichiestaInserimento.objects.filter(filtro('processed_by')).exclude(stato='pending')
                  .select_related('utente', 'utente__store', 'corso', 'richiedente', 'processed_by')):
            righe.append({
                'chiave': f'i{r.id}', 'tipo': 'inserimento', 'tipo_label': 'Inserimento formazione',
                'esito': r.stato, 'deciso_il': r.processed_at,
                'deciso_da': r.processed_by.nome_completo, 'deciso_da_livello': r.processed_by.livello_accesso,
                'negozio': _negozio_nome(r.utente.store), 'corso': r.corso.nome, 'persona': r.utente.nome_completo,
                'oggetto': f'Svolta il {r.data.strftime("%d/%m/%Y")}',
                'richiesta_da': r.richiedente.nome_completo if r.richiedente else None,
                'richiesta_il': r.created_at, 'nota': r.motivazione,
            })

        for r in (RichiestaCancellazione.objects.filter(filtro('processed_by'), snap_tipologia=TIPOLOGIA_EHS)
                  .exclude(stato='pending')
                  .select_related('processed_by', 'richiedente', 'negozio', 'iscrizione__user',
                                  'iscrizione__evento__attivita')):
            isc = r.iscrizione
            data_evento = isc.evento.data if isc else r.snap_evento_data
            righe.append({
                'chiave': f'c{r.id}', 'tipo': 'cancellazione', 'tipo_label': 'Cancellazione iscritto',
                'esito': r.stato, 'deciso_il': r.processed_at,
                'deciso_da': r.processed_by.nome_completo, 'deciso_da_livello': r.processed_by.livello_accesso,
                'negozio': _negozio_nome(r.negozio) or r.snap_store_nome or None,
                'corso': (isc.evento.attivita.nome if isc and isc.evento.attivita else r.snap_attivita_nome) or None,
                'persona': (isc.user.nome_completo if isc else r.snap_partecipante_nome) or None,
                'oggetto': f'Aula del {data_evento.strftime("%d/%m/%Y")}' if data_evento else None,
                'richiesta_da': r.richiedente.nome_completo if r.richiedente else None,
                'richiesta_il': r.created_at, 'nota': r.motivazione,
            })

        minimo = timezone.make_aware(timezone.datetime(2000, 1, 1))
        righe.sort(key=lambda x: x['deciso_il'] or minimo, reverse=True)
        return Response(righe)


# --- Dati per gli attestati (17/12/2026) ---------------------------------------------

class EHSDatiAttestatoSessioneView(BaseEHSSessioneActionView):
    """GET /ehs/sessioni/<id>/dati-attestato/ — leggono i dati in chiaro solo il fornitore dell'aula,
    l'Admin e l'Admin EHS (17/12/2026). Ogni lettura resta nell'Audit Log (senza i dati)."""

    def get(self, request, pk):
        from users.audit import log_download
        from .dati_attestato import COLONNE, decifra, riga, tipo_dati
        sessione = self.get_sessione_visibile(request, pk)
        u = request.user
        fornitore = u.livello_accesso == 'fornitore' and sessione.fornitore_id == u.id
        if not (fornitore or u.livello_accesso in ('admin', 'admin_ehs')):
            return Response({'detail': "I dati per gli attestati li vedono solo il fornitore dell'aula, l'Admin e l'Admin EHS."},
                            status=403)
        tipo = tipo_dati(sessione.modalita)
        righe = []
        for p in (sessione.partecipanti.select_related('utente__ruolo', 'dati_attestato')
                  .prefetch_related('utente__ehs_mansioni').order_by('utente__cognome', 'utente__nome')):
            dati = getattr(p, 'dati_attestato', None)
            dati = decifra(dati.dati) if dati else None
            righe.append({'partecipante': p.id, 'cognome': p.utente.cognome, 'nome': p.utente.nome, 'presente': p.presente,
                          'dati': dati, 'valori': riga(p, sessione.modalita, dati) if dati else None})
        formato = request.query_params.get('formato')
        log_download(request.user, 'Dati attestati EHS' + (f' ({formato.upper()})' if formato else ''),
                     f'Aula {sessione.id} — {sessione.corso.nome}', target_id=sessione.id)
        if formato in ('csv', 'xlsx'):
            # Solo chi ha i dati e non è assente ad aula chiusa: l'elenco che serve al fornitore.
            valori = [r['valori'] for r in righe if r['valori'] and not (sessione.stato == 'COMPLETATA' and not r['presente'])]
            return _file_dati_attestato(sessione, COLONNE[tipo], valori, formato)
        return Response({'stato': sessione.stato, 'modalita': sessione.modalita, 'tipo': tipo, 'colonne': COLONNE[tipo],
                         'partecipanti': righe,
                         'cancellati': sessione.stato == 'COMPLETATA' and bool(sessione.attestati_caricati_il)})


def _file_dati_attestato(sessione, colonne, righe, formato):
    import csv
    import io
    from django.http import HttpResponse
    nome = f"dati_iscritti_{sessione.corso.nome}_{timezone.localtime(sessione.data_confermata or timezone.now()):%Y%m%d}"
    nome = ''.join(c if c.isalnum() or c in '-_' else '_' for c in nome)
    if formato == 'csv':
        buffer = io.StringIO()
        # Punto e virgola: così Excel in italiano apre il file già diviso in colonne.
        scrittore = csv.writer(buffer, delimiter=';')
        scrittore.writerow(colonne)
        scrittore.writerows(righe)
        risposta = HttpResponse('\ufeff' + buffer.getvalue(), content_type='text/csv; charset=utf-8')
        risposta['Content-Disposition'] = f'attachment; filename="{nome}.csv"'
        return risposta
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = 'Iscritti'
    ws.append(colonne)
    for cella in ws[1]:
        cella.font = Font(bold=True)
    for r in righe:
        ws.append(r)
    for i, titolo in enumerate(colonne, start=1):
        larghezza = max([len(str(titolo))] + [len(str(r[i - 1])) for r in righe])
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(larghezza + 2, 45)
    buffer = io.BytesIO()
    wb.save(buffer)
    risposta = HttpResponse(buffer.getvalue(),
                            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    risposta['Content-Disposition'] = f'attachment; filename="{nome}.xlsx"'
    return risposta


class EHSCodiceFiscaleView(APIView):
    """POST /ehs/codice-fiscale/ {codice_fiscale} — sesso, data, comune e provincia di nascita ricavati
    dal codice fiscale, per precompilare l'overlay d'iscrizione. Non salva nulla e non va nel registro."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from .dati_attestato import da_codice_fiscale
        if request.user.livello_accesso not in ('store', 'pc', 'pcbp', 'admin', 'admin_ehs'):
            return Response({'detail': 'Non autorizzato.'}, status=403)
        ricavati = da_codice_fiscale(request.data.get('codice_fiscale'))
        if not ricavati:
            return Response({'detail': 'Codice fiscale non valido: controllalo.'}, status=400)
        return Response(ricavati)


class EHSDatiAttestatoView(APIView):
    """GET /ehs/dati-attestato/?evento=<id> — chi ha già i dati (solo sì/no, mai i valori).
    PUT /ehs/dati-attestato/ {evento, utente, dati_attestato} — completa i dati di un iscritto
    (chi può iscriverlo: il suo negozio, Admin, Admin EHS). Non si possono rileggere."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        evento = get_object_or_404(Evento, pk=request.query_params.get('evento'), is_ehs=True)
        from .dati_attestato import completi, decifra, tipo_dati
        from .models import EHSDatiAttestato
        sessione = getattr(evento, 'ehs_sessione', None)
        modalita = sessione.modalita if sessione else 'PRESENZA'
        # Conta solo chi ha i dati giusti per la modalità attuale (un'aula può passare da presenza a e-learning).
        con_dati = [d.partecipante.utente_id for d in
                    EHSDatiAttestato.objects.filter(partecipante__sessione__calendario_evento=evento).select_related('partecipante')
                    if completi(decifra(d.dati), modalita)]
        return Response({'con_dati': con_dati, 'modalita': modalita, 'tipo': tipo_dati(modalita)})

    def put(self, request):
        from .dati_attestato import partecipante_di, salva, valida
        u = request.user
        if getattr(u, 'visualizzato_da', None) or u.sola_lettura:
            return Response({'detail': 'Sola lettura.'}, status=403)
        evento = get_object_or_404(Evento, pk=request.data.get('evento'), is_ehs=True)
        persona = get_object_or_404(User, pk=request.data.get('utente'))
        if u.livello_accesso not in ('admin', 'admin_ehs') and not (
                opera_per_negozio(u) and persona.store_id == negozio_attivo_id(u)):
            return Response({'detail': 'Puoi completare solo i dati delle persone del tuo negozio.'}, status=403)
        partecipante = partecipante_di(evento, persona)
        if not partecipante:
            return Response({'detail': 'La persona non è iscritta a questa aula.'}, status=404)
        sessione = partecipante.sessione
        if sessione.attestati_caricati_il or (sessione.stato == 'COMPLETATA' and not partecipante.presente):
            return Response({'detail': "Gli attestati di quest'aula sono già chiusi: i dati non servono più."}, status=400)
        dati, errore = valida(request.data.get('dati_attestato'), sessione.modalita)
        if errore:
            return Response({'detail': errore}, status=400)
        salva(partecipante, dati, u)
        return Response({'ok': True})
