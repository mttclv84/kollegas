"""Stats EHS (02/12/2026): numeri di tutte le attività EHS, separati dalle Stats generali.

Le aule si contano dal giorno dell'aula (data confermata, altrimenti la data della
richiesta); ore e partecipanti solo sulle aule completate. Il registro formazioni comprende
anche lo storico importato dai file dei negozi e gli inserimenti manuali."""
from collections import Counter, defaultdict

from django.db.models import Q

from .models import EHSFormazione, EHSSessione

STATI_ORDINE = ['IN_APPROVAZIONE', 'RICHIESTA_INVIATA', 'NON_DISPONIBILE', 'DATA_PROPOSTA',
                'DATA_CONTROPROPOSTA', 'CONFERMATA', 'COMPLETATA', 'ANNULLATA', 'RIFIUTATA']
FONTI = ('aula', 'import', 'manuale')


def _filtra_sessioni(params):
    qs = EHSSessione.objects.select_related('corso', 'negozio', 'fornitore').prefetch_related('partecipanti__utente')
    if params.get('corso'):
        qs = qs.filter(corso_id=params['corso'])
    if params.get('fornitore'):
        qs = qs.filter(fornitore_id=params['fornitore'])
    if params.get('negozio'):
        qs = qs.filter(negozio_id=params['negozio'])
    if params.get('data_da'):
        qs = qs.filter(Q(data_confermata__date__gte=params['data_da'])
                       | Q(data_confermata__isnull=True, creata_il__date__gte=params['data_da']))
    if params.get('data_a'):
        qs = qs.filter(Q(data_confermata__date__lte=params['data_a'])
                       | Q(data_confermata__isnull=True, creata_il__date__lte=params['data_a']))
    return qs


def _vuota():
    return {'aule': 0, 'ore_erogate': 0.0, 'presenti': 0, 'assenti': 0, 'maschi': 0, 'femmine': 0,
            'presenza': 0, 'online': 0}


def _somma(voce, s, presenti, assenti):
    voce['aule'] += 1
    voce['ore_erogate'] += float(s.durata_ore or 0) * len(presenti)
    voce['presenti'] += len(presenti)
    voce['assenti'] += assenti
    voce['maschi'] += sum(1 for p in presenti if p.utente.sesso == 'M')
    # Come nelle Stats generali: chi non ha il sesso indicato conta tra le donne.
    voce['femmine'] += sum(1 for p in presenti if p.utente.sesso != 'M')
    voce['presenza' if s.modalita == 'PRESENZA' else 'online'] += 1


def _righe(gruppi, nomi):
    righe = []
    for chiave, voce in gruppi.items():
        voce['ore_erogate'] = round(voce['ore_erogate'], 2)
        righe.append({'id': chiave, 'nome': nomi.get(chiave) or '—', **voce})
    return sorted(righe, key=lambda r: (-r['aule'], r['nome']))


def calcola_stats_ehs(params):
    sessioni = list(_filtra_sessioni(params))
    stati = Counter(s.stato for s in sessioni)
    totale = _vuota()
    per_corso, per_fornitore, per_negozio = defaultdict(_vuota), defaultdict(_vuota), defaultdict(_vuota)
    nomi_corso, nomi_fornitore, nomi_negozio = {}, {}, {}
    formati = set()
    for s in sessioni:
        if s.stato != 'COMPLETATA':
            continue
        partecipanti = list(s.partecipanti.all())
        presenti = [p for p in partecipanti if p.presente]
        assenti = len(partecipanti) - len(presenti)
        formati.update(p.utente_id for p in presenti)
        _somma(totale, s, presenti, assenti)
        _somma(per_corso[s.corso_id], s, presenti, assenti)
        _somma(per_fornitore[s.fornitore_id], s, presenti, assenti)
        _somma(per_negozio[s.negozio_id], s, presenti, assenti)
        nomi_corso[s.corso_id] = s.corso.nome
        nomi_fornitore[s.fornitore_id] = s.fornitore.fornitore_ragione_sociale if s.fornitore else None
        nomi_negozio[s.negozio_id] = str(s.negozio)
    totale['ore_erogate'] = round(totale['ore_erogate'], 2)
    totale['persone_formate'] = len(formati)

    # Registro: ogni formazione svolta, comprese quelle storiche dei file dei negozi.
    registro = EHSFormazione.objects.select_related('corso')
    if params.get('corso'):
        registro = registro.filter(corso_id=params['corso'])
    if params.get('negozio'):
        registro = registro.filter(utente__store_id=params['negozio'])
    if params.get('data_da'):
        registro = registro.filter(data__gte=params['data_da'])
    if params.get('data_a'):
        registro = registro.filter(data__lte=params['data_a'])
    per_corso_registro = defaultdict(lambda: {f: 0 for f in FONTI})
    for corso_nome, fonte in registro.values_list('corso__nome', 'fonte'):
        per_corso_registro[corso_nome][fonte] += 1

    return {
        'stati': [{'stato': k, 'etichetta': dict(EHSSessione.STATO_CHOICES)[k], 'aule': stati[k]}
                  for k in STATI_ORDINE if stati[k]],
        'aule_totali': len(sessioni),
        'totale': totale,
        'per_corso': _righe(per_corso, nomi_corso),
        'per_fornitore': _righe(per_fornitore, nomi_fornitore),
        'per_negozio': _righe(per_negozio, nomi_negozio),
        'registro': sorted(({'corso': c, **v, 'totale': sum(v.values())} for c, v in per_corso_registro.items()),
                           key=lambda r: (-r['totale'], r['corso'])),
    }
