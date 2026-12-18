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
from gwu.views import ha_destinazioni
from stores.models import Store, StoreCluster
from users.models import AuditLog, Role, User

from .models import MossaSimulazione, Simulazione, SpostamentoPianificato
from .services import (CAMPI_IDEALE, CHIAVE_RUOLO, RUOLI_MATRIX, _ruolo_per_chiave, crea_spostamento, ha_matrix, ideale,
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
                       .select_related('utente', 'negozio_a', 'negozio_da', 'ruolo_a', 'ruolo_da', 'creato_da'))
        return Response({
            'oggi': datetime.date.today(),
            'ruoli': [k for k, _ in RUOLI_MATRIX],
            'negozi': [{
                'id': n.id, 'nome': n.nome, 'codice': n.codice_store,
                'area': (lambda a: {'id': a.id, 'numero': a.numero, 'manager': a.area_manager_retail, 'bp': a.area_bp} if a else None)(
                    next(iter(n.aree.all()), None)),
                'ideale': ideale(n),
            } for n in negozi],
            'persone': [riga_persona(u) for u in persone],
            'spostamenti': [{
                'id': s.id, 'utente': s.utente_id, 'nome': f'{s.utente.cognome} {s.utente.nome}',
                'negozio_da': s.negozio_da.nome if s.negozio_da_id else '', 'negozio_a': s.negozio_a.nome,
                'negozio_a_id': s.negozio_a_id,
                'ruolo_da': s.ruolo_da.nome if s.ruolo_da_id else '', 'ruolo_a': s.ruolo_a.nome if s.ruolo_a_id else '',
                'ruolo_a_chiave': CHIAVE_RUOLO.get(s.ruolo_a.nome) if s.ruolo_a_id else None,
                'data_effettiva': s.data_effettiva, 'nota': s.nota,
                'creato_da': s.creato_da.email if s.creato_da_id else '',
            } for s in spostamenti],
            'in_attesa': in_attesa_destinazione(),
            'admin': puo_decidere(request.user),
            # Chi può proporre la destinazione dei GWU (come in Destinazioni GWU): Admin, sezione, Area Manager.
            'puo_proporre': ha_destinazioni(request.user),
        })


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
            'creata_da': s.creata_da.email, 'ritocchi': s.ritocchi or {},
            'mosse': [{'utente': m.utente_id, 'negozio_a': m.negozio_a_id,
                       'ruolo_a': next((k for k, nomi in RUOLI_MATRIX if m.ruolo_a and m.ruolo_a.nome in nomi), None),
                       'data_effettiva': m.data_effettiva} for m in s.mosse.select_related('ruolo_a')]}


class SimulazioniView(APIView):
    """GET/POST /matrix/simulazioni/ — le proprie simulazioni salvate."""
    permission_classes = [AccessoMatrix]

    def get(self, request):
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


class SpostamentiView(APIView):
    """POST /matrix/spostamenti/ {mosse:[…], nota?} — l'Admin rende effettivi gli spostamenti:
    ciascuno si applica il giorno della sua data (oggi o prima = subito)."""
    permission_classes = [SoloAdminMatrix]

    def post(self, request):
        mosse, errore = _mosse_valide(request.data.get('mosse'))
        if errore:
            return Response({'detail': errore}, status=400)
        if not mosse:
            return Response({'detail': 'Nessuno spostamento.'}, status=400)
        if any(d is None for *_, d in mosse):
            return Response({'detail': 'Ogni spostamento ha bisogno della data in cui diventa effettivo.'}, status=400)
        gia = set(SpostamentoPianificato.objects.filter(stato='programmato', utente__in=[u for u, *_ in mosse])
                  .values_list('utente_id', flat=True))
        if gia:
            nomi = ', '.join(str(u) for u, *_ in mosse if u.id in gia)
            return Response({'detail': f'Hanno già uno spostamento programmato: {nomi}. Annullalo prima.'}, status=400)
        sim = Simulazione.objects.filter(pk=request.data.get('simulazione')).first()
        nota = (request.data.get('nota') or '').strip()[:300]
        with transaction.atomic():
            fatti = [crea_spostamento(u, n, r, d, request.user, nota, sim) for u, n, r, d in mosse]
        return Response({'creati': len(fatti), 'applicati_subito': sum(1 for s in fatti if s.stato == 'applicato')},
                        status=201)


class SpostamentoView(APIView):
    """DELETE /matrix/spostamenti/<id>/ — annulla uno spostamento non ancora applicato."""
    permission_classes = [SoloAdminMatrix]

    def delete(self, request, pk):
        s = get_object_or_404(SpostamentoPianificato, pk=pk, stato='programmato')
        s.stato = 'annullato'
        s.annullato_da = request.user
        s.save(update_fields=['stato', 'annullato_da'])
        AuditLog.objects.create(actor=request.user, azione='elimina', target_tipo='spostamento Matrix',
                                target_id=s.utente_id, target_repr=str(s.utente),
                                dettaglio=f'Annullato lo spostamento del {s.data_effettiva:%d/%m/%Y} verso {s.negozio_a.nome}')
        return Response(status=204)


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


class DestinazioneGWUView(APIView):
    """POST /matrix/destinazione/ {utente, negozio|null} — da Matrix si propone (o si toglie) il negozio
    di destinazione di un GWU RA-TM in attesa: compare subito in Destinazioni GWU. Non conferma nulla:
    la conferma è solo dell'Admin, con "Salva e blocca" in Destinazioni GWU."""
    permission_classes = [AccessoMatrix]

    @transaction.atomic
    def post(self, request):
        from django.utils import timezone
        from gwu.destinazioni import gruppo_di
        from gwu.models import PercorsoGWU
        from gwu.services import applica_automatismi
        if not ha_destinazioni(request.user):
            return Response({'detail': 'Non puoi proporre destinazioni GWU.'}, status=403)
        voce = next((x for x in in_attesa_destinazione() if str(x['utente']) == str(request.data.get('utente'))), None)
        if voce is None:
            return Response({'detail': 'Questa persona non è in attesa di destinazione.'}, status=400)
        percorso = PercorsoGWU.objects.select_for_update().get(pk=voce['percorso'])
        gruppo = gruppo_di(percorso, request.user)
        if gruppo is None or not gruppo['modificabile']:
            return Response({'detail': 'Le destinazioni di questa edizione non sono modificabili adesso.'}, status=403)
        negozio_id = request.data.get('negozio')
        percorso.store_destinazione = get_object_or_404(Store, pk=negozio_id, is_active=True) if negozio_id else None
        percorso.destinazione_inserita_da = request.user
        percorso.destinazione_inserita_il = timezone.now()
        percorso.save(update_fields=['store_destinazione', 'destinazione_inserita_da', 'destinazione_inserita_il', 'updated_at'])
        applica_automatismi(percorso, autore=request.user)
        return Response({'utente': percorso.utente_id, 'proposta': percorso.store_destinazione_id})
