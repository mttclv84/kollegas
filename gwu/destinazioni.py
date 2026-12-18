"""Destinazioni GWU per blocchi (decisioni dell'utente del 10/12/2026).

Un blocco è l'insieme delle persone della stessa edizione e della stessa provenienza (INT/EST):
hanno tutte la stessa data di nomina, quindi lo stesso calendario.
- 60 giorni prima della nomina il blocco compare agli Area Manager, in sola lettura.
- 40 giorni prima si apre: scelgono il negozio di destinazione di chi non è negativo
  (positivo o esito ancora da arrivare), poi "Salva e blocca" l'intero blocco.
- Per cambiare un blocco bloccato chiedono lo sblocco; l'Admin lo autorizza.
- Alla scadenza del trasferimento (1° del mese dopo la nomina) il blocco sparisce dalla loro pagina.
Dopo "Salva e blocca" nessuno modifica più, Admin compreso: l'Admin sblocca subito (senza richiesta),
gli altri (Area Manager, sezione) chiedono lo sblocco. Per Admin e sezione il blocco resta visibile
finché c'è qualcuno ancora da destinare."""
import datetime
from collections import defaultdict

from django.utils import timezone

from . import regole
from .models import BloccoDestinazioni, ComunicazioneDestinazioni, PercorsoGWU, chiave_gruppo


def ha_sezione(user):
    return user.is_authenticated and (user.livello_accesso == 'admin' or user.accesso_gwu)


def da_destinare(p):
    """Chi deve avere un negozio di destinazione: non negativo, con profilo, non ancora trasferito."""
    return not p.esito_negativo and p.utente_id and not p.trasferimento_applicato


def gruppi(user, oggi=None):
    """I blocchi che l'utente vede oggi, ciascuno con le sue persone e cosa può fare."""
    oggi = oggi or timezone.localdate()
    sezione = ha_sezione(user)
    qs = (PercorsoGWU.objects
          .filter(data_nomina__lte=oggi + datetime.timedelta(days=regole.GIORNI_VISIBILITA_DESTINAZIONI),
                  data_nomina__gte=oggi - datetime.timedelta(days=400))
          .select_related('utente', 'store_partenza', 'store_destinazione', 'destinazione_inserita_da')
          .order_by('cognome', 'nome'))
    per_chiave = defaultdict(list)
    for p in qs:
        if not p.in_storico(oggi):
            per_chiave[chiave_gruppo(p.edizione, p.provenienza, p.data_nomina)].append(p)
    blocchi = {b.chiave: b for b in BloccoDestinazioni.objects.select_related('bloccato_da', 'richiesta_da')}
    comunicazioni = {c.chiave: c for c in ComunicazioneDestinazioni.objects.all()}

    risultato = []
    for chiave, persone in per_chiave.items():
        # Più edizioni con la stessa scadenza stanno insieme; dentro, le persone per edizione.
        persone.sort(key=lambda p: (p.provenienza, p.edizione, p.cognome, p.nome))
        edizioni = list(dict.fromkeys((p.edizione, p.provenienza) for p in persone))
        primo = persone[0]
        nomina = primo.data_nomina
        visibile_dal = regole.data_visibilita_destinazioni(nomina)
        aperto_dal = regole.data_apertura_destinazioni(nomina)
        scadenza = regole.scadenza_trasferimento(nomina)
        ancora_da_fare = any(da_destinare(p) and not p.store_destinazione_id for p in persone)
        if oggi < visibile_dal:
            continue
        if oggi >= scadenza and not (sezione and ancora_da_fare):
            continue
        blocco = blocchi.get(chiave)
        # Dopo "Salva e blocca" nessuno modifica più, Admin compreso, finché l'Admin non sblocca.
        if blocco is not None:
            modificabile = False
        elif sezione:
            # Anche Admin e sezione aspettano la finestra di valutazione (decisione del 18/12/2026).
            modificabile = oggi >= aperto_dal
        else:
            modificabile = aperto_dal <= oggi < scadenza
        risultato.append({
            'chiave': chiave, 'edizione': ' + '.join(f'{e} {pr}' for e, pr in edizioni), 'provenienza': '',
            'edizioni': [{'edizione': e, 'provenienza': pr} for e, pr in edizioni],
            'data_nomina': nomina, 'visibile_dal': visibile_dal, 'aperto_dal': aperto_dal,
            'scadenza_trasferimento': scadenza, 'aperto': oggi >= aperto_dal,
            'modificabile': modificabile,
            # "Salva e blocca" lo premono gli Area Manager; la conferma definitiva dell'Admin è la
            # COMUNICAZIONE (decisione del 17/12/2026).
            'puo_bloccare': blocco is None and modificabile,
            # Solo l'Admin sblocca, subito e senza richiesta; gli altri chiedono lo sblocco.
            'puo_sbloccare': blocco is not None and user.livello_accesso == 'admin',
            'stato': blocco.stato if blocco else 'aperto',
            'bloccato_da': blocco.bloccato_da.nome_completo if blocco and blocco.bloccato_da else '',
            'bloccato_da_email': blocco.bloccato_da.email if blocco and blocco.bloccato_da else '',
            'bloccato_da_admin': bool(blocco and blocco.bloccato_da and blocco.bloccato_da.livello_accesso == 'admin'),
            'bloccato_il': blocco.bloccato_il if blocco else None,
            'richiesta_da': blocco.richiesta_da.nome_completo if blocco and blocco.richiesta_da else '',
            'richiesta_il': blocco.richiesta_il if blocco else None,
            'motivo': blocco.motivo if blocco else '',
            'comunicazione': chiave in comunicazioni,
            'comunicazione_il': comunicazioni[chiave].inviata_il if chiave in comunicazioni else None,
            'mancanti': sum(1 for p in persone if da_destinare(p) and not p.store_destinazione_id),
            'persone': persone,
        })
    risultato.sort(key=lambda g: g['data_nomina'])
    return risultato


def gruppo_di(percorso, user, oggi=None):
    chiave = chiave_gruppo(percorso.edizione, percorso.provenienza, percorso.data_nomina)
    return next((g for g in gruppi(user, oggi) if g['chiave'] == chiave), None)


def trova_gruppo(chiave, user, oggi=None):
    return next((g for g in gruppi(user, oggi) if g['chiave'] == chiave), None)
