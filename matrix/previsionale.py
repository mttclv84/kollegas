"""Mapping previsionale (18/12/2026): il Mapping di un negozio come sarà a una data futura.

Tutti vedono il Mapping di oggi; questo lo vedono solo l'Admin e chi ha l'accesso. Si parte dalle
persone di oggi e si applicano, in ordine di data, i cambi già decisi fino alla data scelta:
- spostamenti di Matrix con la COMUNICAZIONE dell'Admin (stato 'programmato');
- percorsi GWU RA-TM: inizio percorso, nomina (esito positivo), ritorno a Retail Assistant
  (esito negativo) e trasferimento al negozio di destinazione (solo con la COMUNICAZIONE).
Non cambia nulla in Kollegas."""
import datetime

from django.db.models import Q
from django.utils import timezone

from users.models import Role, User
from users.negozio import LIVELLI_ACCOUNT_SERVIZIO

from .models import SpostamentoPianificato


def ha_previsionale(user):
    return bool(user and user.is_authenticated and (
        user.livello_accesso == 'admin' or getattr(user, 'accesso_mapping_previsionale', False)))


def _cambi(data, oggi):
    """[(data, utente_id, negozio_id|None, ruolo|None, testo)] tra domani e `data` compresa."""
    from gwu.models import PercorsoGWU
    from gwu.services import RUOLO_NOMINA, RUOLO_PERCORSO, RUOLO_USCITA, comunicazione_inviata
    ruoli = {r.nome: r for r in Role.objects.all()}
    cambi = []
    for s in (SpostamentoPianificato.objects.filter(stato='programmato', data_effettiva__gt=oggi, data_effettiva__lte=data)
              .select_related('negozio_a', 'ruolo_a')):
        cambi.append((s.data_effettiva, s.utente_id, s.negozio_a_id, s.ruolo_a,
                      f'spostamento a {s.negozio_a.nome}' + (f' come {s.ruolo_a.nome}' if s.ruolo_a_id else '')))
    percorsi = (PercorsoGWU.objects.filter(utente__isnull=False, data_start__lte=data)
                .filter(Q(ruolo_inizio_applicato=False) | Q(esito_applicato=False) | Q(trasferimento_applicato=False))
                .select_related('store_destinazione'))
    for p in percorsi:
        if p.in_storico(oggi):
            continue
        if not p.ruolo_inizio_applicato and not p.esito_negativo and oggi < p.data_start <= data and p.data_start < p.data_nomina:
            cambi.append((p.data_start, p.utente_id, None, ruoli.get(RUOLO_PERCORSO), 'inizio percorso GWU RA-TM'))
        esito = p.esito_finale
        if not p.esito_applicato and esito == 'positivo' and oggi < p.data_nomina <= data:
            nome = RUOLO_NOMINA.get(p.ruolo_target, RUOLO_NOMINA['TM'])
            cambi.append((p.data_nomina, p.utente_id, None, ruoli.get(nome), f'nomina a {nome}'))
        if not p.esito_applicato and esito and esito != 'positivo' and p.downgrade_dal and oggi < p.downgrade_dal <= data:
            cambi.append((p.downgrade_dal, p.utente_id, None, ruoli.get(RUOLO_USCITA), 'ritorno a Retail Assistant'))
        if (not p.trasferimento_applicato and esito == 'positivo' and p.store_destinazione_id
                and oggi < p.scadenza_trasferimento <= data and comunicazione_inviata(p)):
            cambi.append((p.scadenza_trasferimento, p.utente_id, p.store_destinazione_id, None,
                          f'trasferimento a {p.store_destinazione.nome}'))
    cambi.sort(key=lambda c: c[0])
    return cambi


def mapping_previsionale(store, data, oggi=None):
    """Le persone del negozio alla data, con i cambi che le riguardano; più chi esce."""
    from users.serializers import UserListSerializer
    oggi = oggi or timezone.localdate()
    cambi = _cambi(data, oggi) if data > oggi else []
    coinvolti = {c[1] for c in cambi}
    utenti = (User.objects.filter(is_active=True, profilo_ra=False)
              .exclude(livello_accesso__in=LIVELLI_ACCOUNT_SERVIZIO)
              .filter(Q(store=store) | Q(pk__in=coinvolti)).select_related('ruolo'))
    stato = {u.id: {'utente': u, 'negozio': u.store_id, 'ruolo': u.ruolo, 'cambi': []} for u in utenti}
    for quando, uid, negozio, ruolo, testo in cambi:
        st = stato.get(uid)
        if st is None:
            continue
        if negozio:
            st['negozio'] = negozio
        if ruolo:
            st['ruolo'] = ruolo
        st['cambi'].append({'data': quando, 'testo': testo})
    presenti = [s for s in stato.values() if s['negozio'] == store.id]
    righe = UserListSerializer([s['utente'] for s in presenti], many=True).data
    for riga, s in zip(righe, presenti):
        riga['ruolo_nome'] = s['ruolo'].nome if s['ruolo'] else riga.get('ruolo_nome')
        riga['cambi_previsti'] = s['cambi']
        riga['arriva'] = s['utente'].store_id != store.id
    usciti = [{'id': s['utente'].id, 'nome': f"{s['utente'].cognome} {s['utente'].nome}", 'cambi': s['cambi']}
              for s in stato.values() if s['utente'].store_id == store.id and s['negozio'] != store.id]
    return righe, usciti
