"""API di Matrix. Tutto dietro il PIN dell'Area Riservata. I calcoli (Team, Vacancies, Aree,
simulazioni) li fa la pagina a partire da /matrix/dati/: così una simulazione si vede subito."""
import datetime

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from gwu.pin import controlla_pin
from stores.models import Store, StoreCluster
from users.models import AuditLog, Role, User

from .models import MossaSimulazione, Simulazione, SpostamentoPianificato
from .services import (CAMPI_IDEALE, CHIAVE_RUOLO, RUOLI_MATRIX, _ruolo_per_chiave, attiva_spostamento, ha_matrix, ideale,
                       proponi_spostamento,
                       in_attesa_destinazione, negozi_matrix, persone_matrix, puo_decidere, riga_persona)


class AccessoMatrix(BasePermission):
    message = 'Non hai accesso a Matrix.'

    def has_permission(self, request, view):
        return ha_matrix(request.user) and controlla_pin(request)


class SoloAdminMatrix(BasePermission):
    message = "Solo l'Admin può farlo."

    def has_permission(self, request, view):
        return puo_decidere(request.user) and controlla_pin(request)


def _data(valore):
    try:
        return datetime.date.fromisoformat(str(valore))
    except (TypeError, ValueError):
        return None


class AccessoView(APIView):
    """GET /matrix/accesso/ — per il menu (senza PIN)."""

    def get(self, request):
        return Response({'matrix': ha_matrix(request.user), 'admin': puo_decidere(request.user)})


class DatiView(APIView):
    """GET /matrix/dati/ — negozi (area, Team Ideal), persone (manager + GWU), spostamenti programmati."""
    permission_classes = [AccessoMatrix]

    def get(self, request):
        negozi = list(negozi_matrix())
        persone = persone_matrix([n.id for n in negozi])
        spostamenti = (SpostamentoPianificato.objects.filter(stato='programmato')
                       .select_related('utente', 'negozio_a', 'negozio_da', 'ruolo_a', 'ruolo_da', 'creato_da', 'simulazione'))
        return Response({
            'oggi': datetime.date.today(),
            'ruoli': [k for k, _ in RUOLI_MATRIX],
            'negozi': [{
                'id': n.id, 'nome': n.nome, 'codice': n.codice_store,
                'area': (lambda a: {'id': a.id, 'numero': a.numero, 'manager': a.area_manager_retail, 'bp': a.area_bp} if a else None)(
                    next(iter(n.aree.all()), None)),
                'ideale': ideale(n),
                # Zona del negozio (Gestione cluster): per il riequilibrio guidato tra TeM.
                'zona': getattr(getattr(n, 'cluster', None), 'area_territoriale', ''),
            } for n in negozi],
            'persone': [riga_persona(u) for u in persone],
            'spostamenti': [_riga_spostamento(s) for s in spostamenti],
            'in_attesa': in_attesa_destinazione(),
            'proposte': [_riga_spostamento(x) for x in SpostamentoPianificato.objects.filter(stato='proposto')
                         .select_related('utente', 'negozio_a', 'negozio_da', 'ruolo_a', 'ruolo_da', 'creato_da', 'simulazione')]
            if puo_decidere(request.user) else [],
            'admin': puo_decidere(request.user),
        })


class RecapExcelView(APIView):
    """GET /matrix/recap/excel/ — la tabella RECAP (vacancies per negozio) in Excel."""
    permission_classes = [AccessoMatrix]

    def get(self, request):
        from django.http import HttpResponse
        from users.audit import log_download
        from .recap import excel_recap
        oggi = datetime.date.today()
        risposta = HttpResponse(excel_recap(oggi),
                                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        risposta['Content-Disposition'] = f'attachment; filename="RECAP_vacancies_{oggi:%Y%m%d}.xlsx"'
        log_download(request.user, 'Matrix RECAP (Excel)', f'dati al {oggi:%d/%m/%Y}')
        return risposta


class IdealeView(APIView):
    """PATCH /matrix/ideale/<negozio>/ {SM, AM, DM, TM, VM} — il Team Ideal (Admin)."""
    permission_classes = [SoloAdminMatrix]

    def patch(self, request, pk):
        negozio = get_object_or_404(Store, pk=pk)
        cluster, _ = StoreCluster.objects.get_or_create(store=negozio)
        prima = ideale(negozio)
        for k, campo in CAMPI_IDEALE.items():
            if k in request.data:
                try:
                    v = int(request.data[k])
                except (TypeError, ValueError):
                    return Response({'detail': f'Valore non valido per {k}.'}, status=400)
                if not 0 <= v <= 99:
                    return Response({'detail': f'{k}: da 0 a 99.'}, status=400)
                setattr(cluster, campo, v)
        cluster.save()
        dopo = {k: getattr(cluster, campo) for k, campo in CAMPI_IDEALE.items()}
        diff = ', '.join(f'{k} {prima[k]}→{dopo[k]}' for k in dopo if prima[k] != dopo[k])
        if diff:
            AuditLog.objects.create(actor=request.user, azione='modifica', target_tipo='Team Ideal',
                                    target_id=negozio.id, target_repr=negozio.nome, dettaglio=diff)
        return Response(dopo)


def _mosse_valide(mosse):
    """[{utente, negozio_a, ruolo_a?, data_effettiva?}] → oggetti, oppure un messaggio d'errore."""
    risultato = []
    for m in mosse or []:
        u = User.objects.filter(pk=m.get('utente'), is_active=True).first()
        n = Store.objects.filter(pk=m.get('negozio_a'), is_active=True).first()
        if not u or not n:
            return None, 'Persona o negozio non trovati.'
        ruolo = _ruolo_per_chiave(m['ruolo_a']) if m.get('ruolo_a') else None
        if m.get('ruolo_a') and not ruolo:
            return None, f'Ruolo non valido: {m.get("ruolo_a")}.'
        risultato.append((u, n, ruolo, _data(m.get('data_effettiva'))))
    return risultato, None


def _ritocchi_validi(valore):
    """{negozio_id: {ruolo: intero}} → dizionario pulito (solo negozi esistenti, ruoli Matrix, ±50)."""
    if not valore:
        return {}, None
    if not isinstance(valore, dict):
        return None, 'Ritocchi non validi.'
    ruoli = {k for k, _ in RUOLI_MATRIX}
    ids = set(Store.objects.filter(pk__in=[k for k in valore if str(k).isdigit()]).values_list('id', flat=True))
    pulito = {}
    for neg, per_ruolo in valore.items():
        if not str(neg).isdigit() or int(neg) not in ids or not isinstance(per_ruolo, dict):
            return None, 'Ritocchi non validi.'
        riga = {}
        for r, v in per_ruolo.items():
            if r not in ruoli or not isinstance(v, int) or isinstance(v, bool) or not -50 <= v <= 50:
                return None, 'Ritocchi non validi.'
            if v:
                riga[r] = v
        if riga:
            pulito[str(neg)] = riga
    return pulito, None


def _simulazione(s):
    return {'id': s.id, 'nome': s.nome, 'aggiornata_il': s.aggiornata_il,
            'creata_da': s.creata_da.email, 'autore': s.creata_da.nome_completo, 'ritocchi': s.ritocchi or {},
            'mosse': [{'utente': m.utente_id, 'negozio_a': m.negozio_a_id,
                       'ruolo_a': next((k for k, nomi in RUOLI_MATRIX if m.ruolo_a and m.ruolo_a.nome in nomi), None),
                       'data_effettiva': m.data_effettiva} for m in s.mosse.select_related('ruolo_a')]}


class SimulazioniView(APIView):
    """GET/POST /matrix/simulazioni/ — le proprie simulazioni salvate."""
    permission_classes = [AccessoMatrix]

    def get(self, request):
        from .services import pulisci_simulazioni
        pulisci_simulazioni()
        return Response([_simulazione(s) for s in Simulazione.objects.filter(creata_da=request.user)])

    def post(self, request):
        nome = (request.data.get('nome') or '').strip()[:120]
        if not nome:
            return Response({'detail': 'Dai un nome alla simulazione.'}, status=400)
        mosse, errore = _mosse_valide(request.data.get('mosse'))
        ritocchi, errore_r = _ritocchi_validi(request.data.get('ritocchi'))
        if errore or errore_r:
            return Response({'detail': errore or errore_r}, status=400)
        with transaction.atomic():
            s = Simulazione.objects.create(nome=nome, creata_da=request.user, ritocchi=ritocchi)
            MossaSimulazione.objects.bulk_create([MossaSimulazione(simulazione=s, utente=u, negozio_a=n, ruolo_a=r,
                                                                   data_effettiva=d) for u, n, r, d in mosse])
        return Response(_simulazione(s), status=201)


class SimulazioneView(APIView):
    """PUT/DELETE /matrix/simulazioni/<id>/ — solo chi l'ha creata."""
    permission_classes = [AccessoMatrix]

    def put(self, request, pk):
        s = get_object_or_404(Simulazione, pk=pk, creata_da=request.user)
        mosse, errore = _mosse_valide(request.data.get('mosse'))
        ritocchi, errore_r = _ritocchi_validi(request.data.get('ritocchi'))
        if errore or errore_r:
            return Response({'detail': errore or errore_r}, status=400)
        with transaction.atomic():
            s.nome = (request.data.get('nome') or s.nome).strip()[:120]
            s.ritocchi = ritocchi
            s.save()
            s.mosse.all().delete()
            MossaSimulazione.objects.bulk_create([MossaSimulazione(simulazione=s, utente=u, negozio_a=n, ruolo_a=r,
                                                                   data_effettiva=d) for u, n, r, d in mosse])
        return Response(_simulazione(s))

    def delete(self, request, pk):
        get_object_or_404(Simulazione, pk=pk, creata_da=request.user).delete()
        return Response(status=204)


def _riga_spostamento(s):
    return {
        'id': s.id, 'utente': s.utente_id, 'nome': f'{s.utente.cognome} {s.utente.nome}',
        'negozio_da': s.negozio_da.nome if s.negozio_da_id else '', 'negozio_a': s.negozio_a.nome,
        'negozio_a_id': s.negozio_a_id,
        'ruolo_da': s.ruolo_da.nome if s.ruolo_da_id else '', 'ruolo_a': s.ruolo_a.nome if s.ruolo_a_id else '',
        'ruolo_a_chiave': CHIAVE_RUOLO.get(s.ruolo_a.nome) if s.ruolo_a_id else None,
        'data_effettiva': s.data_effettiva, 'nota': s.nota, 'stato': s.stato,
        'creato_da': s.creato_da.nome_completo if s.creato_da_id else '',
        'creato_il': s.creato_il,
        'simulazione': s.simulazione.nome if s.simulazione_id else '',
        'comunicazione_il': s.comunicazione_il,
    }


class ProposteView(APIView):
    """POST /matrix/proposte/ {mosse:[…], simulazione?} — chi lavora in Matrix invia all'Admin gli
    spostamenti di persone precise della sua simulazione. Non cambia nulla: compaiono in
    Spostamenti programmati e diventano veri solo con la COMUNICAZIONE dell'Admin."""
    permission_classes = [AccessoMatrix]

    def post(self, request):
        from avvisi.views import crea_avviso
        mosse, errore = _mosse_valide(request.data.get('mosse'))
        if errore:
            return Response({'detail': errore}, status=400)
        if not mosse:
            return Response({'detail': 'Nessuno spostamento da inviare.'}, status=400)
        gwu = {x['utente'] for x in in_attesa_destinazione()}
        mosse = [m for m in mosse if m[0].id not in gwu]  # i GWU in attesa passano da Destinazioni GWU
        if not mosse:
            return Response({'detail': 'Le destinazioni dei GWU RA-TM si applicano da Destinazioni GWU.'}, status=400)
        sim = Simulazione.objects.filter(pk=request.data.get('simulazione'), creata_da=request.user).first()
        with transaction.atomic():
            for u, n, r, d in mosse:
                proponi_spostamento(u, n, r, d, request.user, simulazione=sim)
            crea_avviso(f'Matrix: {len(mosse)} spostamenti proposti da {request.user.nome_completo}',
                        'Li trovi in Matrix → Spostamenti programmati: diventano veri con COMUNICAZIONE.',
                        link='/matrix', livelli=['admin'], autore=request.user)
        return Response({'inviati': len(mosse)}, status=201)


class SpostamentoView(APIView):
    """Solo Admin. PATCH /matrix/spostamenti/<id>/ {data_effettiva} — corregge la data (non applicati);
    DELETE — rifiuta la proposta o annulla lo spostamento programmato."""
    permission_classes = [SoloAdminMatrix]

    def patch(self, request, pk):
        s = get_object_or_404(SpostamentoPianificato, pk=pk, stato__in=['proposto', 'programmato'])
        data = _data(request.data.get('data_effettiva'))
        if data is None:
            return Response({'detail': 'Data non valida.'}, status=400)
        if s.stato == 'programmato' and data <= datetime.date.today():
            return Response({'detail': 'Per uno spostamento già comunicato scegli una data futura.'}, status=400)
        s.data_effettiva = data
        s.save(update_fields=['data_effettiva'])
        return Response(_riga_spostamento(s))

    def delete(self, request, pk):
        s = get_object_or_404(SpostamentoPianificato, pk=pk, stato__in=['proposto', 'programmato'])
        era = s.stato
        s.stato = 'annullato'
        s.annullato_da = request.user
        s.save(update_fields=['stato', 'annullato_da'])
        AuditLog.objects.create(actor=request.user, azione='elimina', target_tipo='spostamento Matrix',
                                target_id=s.utente_id, target_repr=str(s.utente),
                                dettaglio=('Rifiutata la proposta' if era == 'proposto' else 'Annullato lo spostamento')
                                + f' verso {s.negozio_a.nome}')
        return Response(status=204)


class ComunicazioneSpostamentoView(APIView):
    """POST /matrix/spostamenti/<id>/comunicazione/ — solo Admin: accende la COMUNICAZIONE (la proposta
    diventa programmata e si applica alla sua data) o la spegne (torna proposta, se non ancora applicata)."""
    permission_classes = [SoloAdminMatrix]

    @transaction.atomic
    def post(self, request, pk):
        s = get_object_or_404(SpostamentoPianificato.objects.select_for_update(), pk=pk, stato__in=['proposto', 'programmato'])
        if s.stato == 'programmato':
            s.stato = 'proposto'
            s.comunicazione_da = None
            s.comunicazione_il = None
            s.save(update_fields=['stato', 'comunicazione_da', 'comunicazione_il'])
            return Response(_riga_spostamento(s))
        if not s.data_effettiva:
            return Response({'detail': 'Metti prima la data in cui avviene lo spostamento.'}, status=400)
        if SpostamentoPianificato.objects.filter(utente=s.utente, stato='programmato').exclude(pk=s.pk).exists():
            return Response({'detail': 'Questa persona ha già uno spostamento comunicato: annullalo prima.'}, status=400)
        attiva_spostamento(s, request.user)
        return Response(_riga_spostamento(s))


class CompleannoView(APIView):
    """PATCH /matrix/compleanno/<utente>/ {giorno, mese} — senza anno. Vuoti = cancella."""
    permission_classes = [AccessoMatrix]

    def patch(self, request, pk):
        if getattr(request.user, 'visualizzato_da', None) or request.user.sola_lettura:
            return Response({'detail': 'Sola lettura.'}, status=403)
        u = get_object_or_404(User, pk=pk)
        g, m = request.data.get('giorno'), request.data.get('mese')
        if g in (None, '') and m in (None, ''):
            u.compleanno_giorno = u.compleanno_mese = None
        else:
            try:
                g, m = int(g), int(m)
                datetime.date(2000, m, g)  # anno bisestile: il 29/02 vale
            except (TypeError, ValueError):
                return Response({'detail': 'Data non valida: giorno e mese.'}, status=400)
            u.compleanno_giorno, u.compleanno_mese = g, m
        u.save(update_fields=['compleanno_giorno', 'compleanno_mese'])
        return Response({'giorno': u.compleanno_giorno, 'mese': u.compleanno_mese})


class AccessiView(APIView):
    """GET /matrix/accessi/?q= — chi ha Matrix; POST {utente, accesso} — sblocca/blocca (Admin)."""
    permission_classes = [SoloAdminMatrix]

    def get(self, request):
        q = (request.query_params.get('q') or '').strip()
        qs = User.objects.filter(is_active=True).exclude(livello_accesso__in=('admin', 'area', 'fornitore', 'store'))
        if q:
            for parola in q.split():
                qs = qs.filter(Q(cognome__icontains=parola) | Q(nome__icontains=parola) | Q(email__icontains=parola))
            qs = qs.order_by('cognome', 'nome')[:30]
        else:
            qs = qs.filter(accesso_matrix=True).order_by('cognome', 'nome')
        return Response([{'id': u.id, 'nome': f'{u.cognome} {u.nome}', 'email': u.email,
                          'livello': u.livello_accesso, 'accesso': u.accesso_matrix} for u in qs])

    def post(self, request):
        u = get_object_or_404(User, pk=request.data.get('utente'))
        u.accesso_matrix = bool(request.data.get('accesso'))
        u.save(update_fields=['accesso_matrix'])
        AuditLog.objects.create(actor=request.user, azione='modifica', target_tipo='utente', target_id=u.id,
                                target_repr=str(u), dettaglio=f'Accesso Matrix {"sbloccato" if u.accesso_matrix else "bloccato"}')
        return Response({'accesso': u.accesso_matrix})



class SoloPrevisionale(BasePermission):
    message = 'Non hai accesso al Mapping previsionale.'

    def has_permission(self, request, view):
        from .previsionale import ha_previsionale
        return ha_previsionale(request.user) and controlla_pin(request)


class MappingPrevisionaleView(APIView):
    """GET /matrix/mapping-previsionale/<store_id>/?data=AAAA-MM-GG — il Mapping del negozio a quella data."""
    permission_classes = [SoloPrevisionale]

    def get(self, request, store_id):
        from stores.serializers import StoreClusterSerializer
        from .previsionale import mapping_previsionale
        store = get_object_or_404(Store, pk=store_id, is_active=True)
        oggi = datetime.date.today()
        data = _data(request.query_params.get('data')) or oggi
        if data < oggi:
            return Response({'detail': 'Scegli oggi o una data futura.'}, status=400)
        collaboratori, usciti = mapping_previsionale(store, data, oggi)
        cluster, _ = StoreCluster.objects.get_or_create(store=store)
        area = store.aree.first()
        return Response({
            'store': {'id': store.id, 'nome': store.nome}, 'data': data,
            'cluster': StoreClusterSerializer(cluster).data,
            'collaboratori': collaboratori, 'usciti': usciti,
            'area': {'numero': area.numero, 'area_manager_retail': area.area_manager_retail, 'area_bp': area.area_bp} if area else None,
        })


class AccessiPrevisionaleView(APIView):
    """GET /matrix/accessi-previsionale/?q= — chi vede il Mapping previsionale; POST {utente, accesso} (Admin)."""
    permission_classes = [SoloAdminMatrix]

    def get(self, request):
        q = (request.query_params.get('q') or '').strip()
        qs = User.objects.filter(is_active=True).exclude(livello_accesso__in=('admin', 'fornitore', 'store'))
        if q:
            for parola in q.split():
                qs = qs.filter(Q(cognome__icontains=parola) | Q(nome__icontains=parola) | Q(email__icontains=parola))
            qs = qs.order_by('cognome', 'nome')[:30]
        else:
            qs = qs.filter(accesso_mapping_previsionale=True).order_by('cognome', 'nome')
        return Response([{'id': u.id, 'nome': f'{u.cognome} {u.nome}', 'email': u.email,
                          'livello': u.livello_accesso, 'accesso': u.accesso_mapping_previsionale} for u in qs])

    def post(self, request):
        u = get_object_or_404(User, pk=request.data.get('utente'))
        u.accesso_mapping_previsionale = bool(request.data.get('accesso'))
        u.save(update_fields=['accesso_mapping_previsionale'])
        AuditLog.objects.create(actor=request.user, azione='modifica', target_tipo='utente', target_id=u.id, target_repr=str(u),
                                dettaglio=f'Accesso Mapping previsionale {"sbloccato" if u.accesso_mapping_previsionale else "bloccato"}')
        return Response({'accesso': u.accesso_mapping_previsionale})
