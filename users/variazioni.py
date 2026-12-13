"""Variazioni mensili (13/12/2026): a inizio mese l'Admin carica tre Excel (Cognome, Nome, Negozio, Ruolo)
per le variazioni che i negozi non hanno inserito.

- Dimessi: il profilo viene disattivato (storico, formazioni e percorsi restano).
- Crescite: nuovo ruolo (e nuovo negozio se diverso); voce "Promozione" o "Cambio ruolo" in Development.
- Trasferimenti: nuovo negozio (e nuovo ruolo se diverso); voce "Trasferimento" in Development.

Prima l'anteprima (nessun salvataggio), poi l'Admin conferma le righe. Le persone si riconoscono da cognome
e nome; il negozio serve a distinguere gli omonimi. Le variazioni già fatte dai negozi vengono saltate."""
import re
import unicodedata

import openpyxl
from django.db import transaction
from django.utils import timezone
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from stores.models import Store

from .models import AuditLog, PercorsoCrescita, Role, User
from .permissions import IsAdmin

TIPI = {'dimessi': 'Dimessi', 'crescite': 'Crescite', 'trasferimenti': 'Trasferimenti'}
# Profili che non si toccano da qui: account dei negozi, fornitori e Admin.
LIVELLI_ESCLUSI = ('store', 'pc', 'fornitore', 'admin')
MAX_RIGHE = 2000

# Ordine dei ruoli: salire di livello è una "Promozione", il resto un "Cambio ruolo" (come in Gestione Account).
RUOLO_LEVEL = {
    'Retail Assistant': 1,
    'Team Manager': 2, 'Team Manager Visual': 2,
    'Department Manager': 3, 'Visual Manager': 3,
    'Assistant Manager': 4,
    'Store Manager': 5,
}

INTESTAZIONI = {
    'cognome': ('cognome',),
    'nome': ('nome',),
    'negozio': ('negozio', 'store', 'punto vendita', 'workplace'),
    'ruolo': ('ruolo', 'mansione', 'job', 'posizione'),
}


def chiave(testo):
    """Confronto tollerante: senza accenti, maiuscole, apostrofi e spazi doppi."""
    t = unicodedata.normalize('NFKD', str(testo or '')).encode('ascii', 'ignore').decode()
    return ' '.join(re.sub(r"[`'’.]", ' ', t).lower().split())


def leggi_excel(file):
    """[(numero riga, {cognome, nome, negozio, ruolo})] dal primo foglio; intestazione cercata nelle prime 10 righe."""
    try:
        foglio = openpyxl.load_workbook(file, read_only=True, data_only=True).worksheets[0]
    except Exception as e:  # noqa: BLE001
        raise ValueError(f'File Excel non leggibile: {e}')
    righe = list(foglio.iter_rows(values_only=True))
    colonne, inizio = None, 0
    for i, riga in enumerate(righe[:10]):
        celle = [chiave(c) for c in riga]
        trovate = {campo: next((j for j, c in enumerate(celle) if c in nomi), None) for campo, nomi in INTESTAZIONI.items()}
        if trovate['cognome'] is not None and trovate['nome'] is not None:
            colonne, inizio = trovate, i + 1
            break
    if colonne is None:
        raise ValueError('Intestazione non trovata: servono almeno le colonne Cognome e Nome.')
    dati = []
    for n, riga in enumerate(righe[inizio:], start=inizio + 1):
        valori = {campo: (str(riga[j]).strip() if j is not None and j < len(riga) and riga[j] is not None else '')
                  for campo, j in colonne.items()}
        if valori['cognome'] or valori['nome']:
            dati.append((n, valori))
    if len(dati) > MAX_RIGHE:
        raise ValueError(f'Troppe righe ({len(dati)}): massimo {MAX_RIGHE}.')
    return dati


class Indici:
    """Negozi, ruoli e persone caricati una volta sola per tutto il file."""

    def __init__(self):
        self.negozi = list(Store.objects.all())
        self.ruoli = {chiave(r.nome): r for r in Role.objects.all()}
        self.persone = {}
        for u in User.objects.exclude(livello_accesso__in=LIVELLI_ESCLUSI).select_related('store', 'ruolo'):
            for k in {chiave(f'{u.cognome} {u.nome}'), chiave(f'{u.nome} {u.cognome}')}:
                self.persone.setdefault(k, []).append(u)

    def negozio(self, testo):
        """(Store, errore). Accetta il codice (270), il nome (Arese) o entrambi (Arese 270)."""
        k = chiave(testo)
        if not k:
            return None, None
        codice = re.search(r'\b(\d{3})\b', k)
        if codice:
            trovati = [s for s in self.negozi if str(s.codice_store or '').strip() == codice.group(1)]
            if len(trovati) == 1:
                return trovati[0], None
        trovati = [s for s in self.negozi if chiave(s.nome) == k] or [s for s in self.negozi if k in chiave(s.nome)]
        if len(trovati) == 1:
            return trovati[0], None
        return None, (f'Negozio "{testo}" non trovato.' if not trovati
                      else f'Negozio "{testo}" ambiguo: ' + ', '.join(s.nome for s in trovati[:4]))

    def ruolo(self, testo):
        k = chiave(testo)
        if not k:
            return None, None
        r = self.ruoli.get(k)
        return (r, None) if r else (None, f'Ruolo "{testo}" non trovato in Gestione Ruoli.')

    def candidati(self, cognome, nome):
        return self.persone.get(chiave(f'{cognome} {nome}'), [])


def _persona(u):
    return {'id': u.id, 'nome': u.nome_completo, 'negozio': u.store.nome if u.store_id else '',
            'ruolo': u.ruolo.nome if u.ruolo_id else '', 'attivo': u.is_active,
            'livello': u.get_livello_accesso_display()}


def analizza_riga(tipo, valori, idx):
    """Esito di una riga: da_applicare, gia_fatto, non_trovato, ambiguo, errore."""
    esito = {'cognome': valori['cognome'], 'nome': valori['nome'], 'negozio_file': valori['negozio'],
             'ruolo_file': valori['ruolo'], 'cambi': [], 'candidati': []}
    negozio, err_negozio = idx.negozio(valori['negozio'])
    ruolo, err_ruolo = idx.ruolo(valori['ruolo'])
    # Ruolo e negozio letti dal file: la pagina li rimanda con la persona scelta (anche tra omonimi).
    esito['ruolo_file_id'] = ruolo.id if ruolo and tipo != 'dimessi' else None
    esito['negozio_file_id'] = negozio.id if negozio and tipo != 'dimessi' else None
    if tipo == 'crescite' and not valori['ruolo']:
        return {**esito, 'esito': 'errore', 'messaggio': 'Manca il nuovo ruolo.'}
    if tipo == 'trasferimenti' and not valori['negozio']:
        return {**esito, 'esito': 'errore', 'messaggio': 'Manca il nuovo negozio.'}
    errori = [e for e in (err_ruolo if tipo != 'dimessi' else None, err_negozio if tipo == 'trasferimenti' else None) if e]
    if errori:
        return {**esito, 'esito': 'errore', 'messaggio': ' '.join(errori)}

    tutti = idx.candidati(valori['cognome'], valori['nome'])
    # Per i dimessi contano anche i profili già disattivati (variazione già fatta dal negozio).
    attivi = [u for u in tutti if u.is_active]
    if len(attivi) > 1 and negozio:
        stesso = [u for u in attivi if u.store_id == negozio.id]
        attivi = stesso or attivi
    if not attivi:
        if tipo == 'dimessi' and tutti:
            u = tutti[0]
            return {**esito, 'esito': 'gia_fatto', 'messaggio': 'Profilo già disattivato.', 'utente': _persona(u)}
        return {**esito, 'esito': 'non_trovato', 'messaggio': 'Nessun profilo attivo con questo nome.'}
    if len(attivi) > 1:
        return {**esito, 'esito': 'ambiguo', 'messaggio': 'Più profili con questo nome: scegli quello giusto.',
                'candidati': [_persona(u) for u in attivi]}
    u = attivi[0]
    return {**esito, **proposta(tipo, u, negozio, ruolo)}


def proposta(tipo, u, negozio, ruolo):
    """Cosa cambierebbe per la persona u."""
    base = {'utente': _persona(u), 'store': None, 'ruolo': None}
    if tipo == 'dimessi':
        return {**base, 'esito': 'da_applicare', 'messaggio': 'Verrà disattivato.',
                'cambi': [{'campo': 'Stato', 'prima': 'Attivo', 'dopo': 'Disattivato'}]}
    cambi = []
    if ruolo and ruolo.id != u.ruolo_id:
        cambi.append({'campo': 'Ruolo', 'prima': u.ruolo.nome if u.ruolo_id else '—', 'dopo': ruolo.nome})
        base['ruolo'] = ruolo.id
    if negozio and negozio.id != u.store_id:
        cambi.append({'campo': 'Negozio', 'prima': u.store.nome if u.store_id else '—', 'dopo': negozio.nome})
        base['store'] = negozio.id
    if not cambi:
        return {**base, 'esito': 'gia_fatto', 'messaggio': 'Ruolo e negozio sono già aggiornati.'}
    return {**base, 'esito': 'da_applicare', 'messaggio': '', 'cambi': cambi}


class AnteprimaVariazioniView(APIView):
    """POST /api/variazioni-mensili/anteprima/ (multipart: tipo, file) — solo lettura, nessun salvataggio."""
    permission_classes = [IsAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        tipo = request.data.get('tipo')
        file = request.FILES.get('file')
        if tipo not in TIPI or not file:
            return Response({'detail': 'Scegli il tipo e carica il file Excel.'}, status=400)
        try:
            righe = leggi_excel(file)
        except ValueError as e:
            return Response({'detail': str(e)}, status=400)
        idx = Indici()
        risultato = [{'riga': n, **analizza_riga(tipo, valori, idx)} for n, valori in righe]
        conteggi = {}
        for r in risultato:
            conteggi[r['esito']] = conteggi.get(r['esito'], 0) + 1
        return Response({'tipo': tipo, 'file': file.name, 'righe': risultato, 'conteggi': conteggi})


class ApplicaVariazioniView(APIView):
    """POST /api/variazioni-mensili/applica/ {tipo, righe: [{utente, ruolo?, store?}]} — applica le righe confermate.
    Ogni riga viene ricontrollata: si applica solo ciò che è ancora diverso."""
    permission_classes = [IsAdmin]
    parser_classes = [JSONParser]

    def post(self, request):
        tipo = request.data.get('tipo')
        righe = request.data.get('righe') or []
        if tipo not in TIPI or not isinstance(righe, list) or not righe:
            return Response({'detail': 'Nessuna riga da applicare.'}, status=400)
        oggi = timezone.localdate()
        applicate, saltate = 0, []
        with transaction.atomic():
            for r in righe:
                u = (User.objects.select_related('store', 'ruolo').exclude(livello_accesso__in=LIVELLI_ESCLUSI)
                     .filter(pk=r.get('utente')).first())
                if u is None:
                    saltate.append({'utente': r.get('utente'), 'motivo': 'Profilo non trovato o non modificabile da qui.'})
                    continue
                if tipo == 'dimessi':
                    if not u.is_active:
                        saltate.append({'utente': u.id, 'motivo': 'Già disattivato.'})
                        continue
                    u.is_active = False
                    u.save(update_fields=['is_active'])
                    self._log(request.user, 'disattiva', u, 'Variazioni mensili · Dimessi · Stato: Attivo → Disattivato')
                    applicate += 1
                    continue
                if not u.is_active:
                    saltate.append({'utente': u.id, 'motivo': 'Profilo disattivato.'})
                    continue
                ruolo = Role.objects.filter(pk=r.get('ruolo')).first() if r.get('ruolo') else None
                negozio = Store.objects.filter(pk=r.get('store')).first() if r.get('store') else None
                cambi = self._applica(u, ruolo, negozio, oggi, request.user)
                if cambi:
                    self._log(request.user, 'modifica', u, f'Variazioni mensili · {TIPI[tipo]} · ' + ' · '.join(cambi))
                    applicate += 1
                else:
                    saltate.append({'utente': u.id, 'motivo': 'Nessuna differenza da applicare.'})
        return Response({'applicate': applicate, 'saltate': saltate})

    @staticmethod
    def _applica(u, ruolo, negozio, oggi, admin):
        cambi = []
        vecchio_ruolo = u.ruolo.nome if u.ruolo_id else ''
        vecchio_negozio = u.store.nome if u.store_id else ''
        campi = []
        if ruolo and ruolo.id != u.ruolo_id:
            u.ruolo = ruolo
            campi.append('ruolo')
        if negozio and negozio.id != u.store_id:
            u.store = negozio
            campi.append('store')
        if not campi:
            return cambi
        u.save(update_fields=campi)
        if 'ruolo' in campi:
            tipo = 'promozione' if RUOLO_LEVEL.get(ruolo.nome, 0) > RUOLO_LEVEL.get(vecchio_ruolo, 0) else 'cambio_ruolo'
            PercorsoCrescita.objects.create(
                user=u, data=oggi, tipo_evento=tipo, ruolo_nome=ruolo.nome,
                store_nome=u.store.nome if u.store_id else '',
                descrizione=f'Da {vecchio_ruolo} a {ruolo.nome}' if vecchio_ruolo else ruolo.nome, created_by=admin)
            cambi.append(f'Ruolo: {vecchio_ruolo or "—"} → {ruolo.nome}')
        if 'store' in campi:
            PercorsoCrescita.objects.create(
                user=u, data=oggi, tipo_evento='trasferimento', ruolo_nome=u.ruolo.nome if u.ruolo_id else '',
                store_nome=negozio.nome,
                descrizione=f'Trasferimento da {vecchio_negozio} a {negozio.nome}' if vecchio_negozio else negozio.nome,
                created_by=admin)
            cambi.append(f'Negozio: {vecchio_negozio or "—"} → {negozio.nome}')
        return cambi

    @staticmethod
    def _log(admin, azione, u, dettaglio):
        AuditLog.objects.create(actor=admin, azione=azione, target_tipo='utente', target_id=u.id,
                                target_repr=str(u), dettaglio=dettaglio)
