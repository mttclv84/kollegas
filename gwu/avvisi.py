"""Avvisi automatici GWU (22/12/2026), nella campanella di Admin, Area Manager e HO Recruiting.

1. Apertura delle finestre di valutazione, una volta per data:
   - valutazione finale e destinazioni: 40 giorni prima della nomina (VALUTA dei BP e destinazioni degli AM);
   - valutazione della fase RA (solo EST): 40 giorni prima della fine dei mesi RA.
2. Comunicazione delle destinazioni inviata ai negozi (📣 COMUNICAZIONE dell'Admin).

Se il controllo giornaliero salta qualche giorno, l'avviso parte lo stesso nei 7 giorni dopo l'apertura;
oltre, no: all'attivazione non arrivano avvisi per finestre aperte da tempo."""
import datetime

from django.db import transaction

from avvisi.views import crea_avviso
from users.models import User

from . import regole
from .models import AvvisoAutomaticoGWU, PercorsoGWU

GIORNI_RECUPERO = 7
RUOLO_HO_RECRUITING = 'Recruiting'
ESITI_USCITI = ('negativo', 'dimesso', 'interruzione', 'pdp')
LINK = {'admin': '/gwu', 'area': '/gwu/destinazioni', 'ho': '/gwu/full-list'}
# All'apertura di una finestra l'Admin va ai Modelli statici: le grafiche da mandare via email (23/12/2026).
LINK_ADMIN_FINESTRA = '/comunicazioni?scheda=modelli-statici'


def _fmt(d):
    return d.strftime('%d/%m/%Y')


def ho_recruiting():
    return User.objects.filter(is_active=True, livello_accesso='ho', ruolo__nome=RUOLO_HO_RECRUITING)


def _invia(titolo, testo, autore=None, scade_il=None, link_admin=LINK['admin']):
    """Stesso avviso ad Admin e Area Manager (per livello) e a ogni HO con ruolo Recruiting."""
    avvisi = [crea_avviso(titolo, testo, link=link_admin, livelli=['admin'], autore=autore, scade_il=scade_il),
              crea_avviso(titolo, testo, link=LINK['area'], livelli=['area'], autore=autore, scade_il=scade_il)]
    for persona in ho_recruiting():
        avvisi.append(crea_avviso(titolo, testo, link=LINK['ho'], utente=persona, autore=autore, scade_il=scade_il))
    return avvisi


def _da_valutare(qs):
    """Chi entra nelle persone da valutare: in corso e con il profilo Kollegas attivo (23/12/2026)."""
    return _in_corso(qs).filter(utente__isnull=False, utente__is_active=True)


def _in_corso(qs):
    return qs.exclude(esito_tm_training__in=ESITI_USCITI).exclude(esito_ra__in=ESITI_USCITI)


def _edizioni(percorsi):
    return ', '.join(sorted({f'{p.edizione} {p.provenienza}'.strip() for p in percorsi})) or '—'


def _gia_inviato(tipo, data):
    """Registra l'invio; False se era già stato fatto (anche da un'altra richiesta in parallelo)."""
    _, creato = AvvisoAutomaticoGWU.objects.get_or_create(tipo=tipo, data_riferimento=data)
    return not creato


def avvisa_finestre(oggi):
    inviati = 0
    finestra = (oggi - datetime.timedelta(days=GIORNI_RECUPERO), oggi)
    # Valutazione finale e destinazioni: per data di nomina.
    da = finestra[0] + datetime.timedelta(days=regole.GIORNI_APERTURA_DESTINAZIONI)
    a = oggi + datetime.timedelta(days=regole.GIORNI_APERTURA_DESTINAZIONI)
    nomine = sorted(set(_da_valutare(PercorsoGWU.objects.filter(data_nomina__gte=da, data_nomina__lte=a))
                        .values_list('data_nomina', flat=True)))
    for nomina in nomine:
        with transaction.atomic():
            if _gia_inviato('finale', nomina):
                continue
            persone = list(_da_valutare(PercorsoGWU.objects.filter(data_nomina=nomina)))
            apertura = regole.data_apertura_destinazioni(nomina)
            _invia(
                f'GWU: aperta la valutazione dei percorsi con nomina il {_fmt(nomina)}',
                f'Dal {_fmt(apertura)} i P&C BP danno la valutazione finale e gli Area Manager indicano lo store di '
                f'destinazione. Persone: {len(persone)} (edizioni {_edizioni(persone)}). Trasferimento entro il '
                f'{_fmt(regole.scadenza_trasferimento(nomina))}. La comunicazione ai negozi non è ancora stata inviata.',
                scade_il=regole.scadenza_trasferimento(nomina), link_admin=LINK_ADMIN_FINESTRA)
            inviati += 1
    # Valutazione della fase RA (solo EST): per data di apertura.
    from .valutazioni import apertura_ra
    candidati = _da_valutare(PercorsoGWU.objects.filter(provenienza='EST', data_nomina__gt=oggi))
    per_data = {}
    for p in candidati:
        if finestra[0] <= apertura_ra(p) <= finestra[1]:
            per_data.setdefault(apertura_ra(p), []).append(p)
    for apertura, persone in sorted(per_data.items()):
        with transaction.atomic():
            if _gia_inviato('ra', apertura):
                continue
            fine_ra = persone[0].fine_fase_ra
            _invia(
                f'GWU: aperta la valutazione della fase RA ({len(persone)} persone)',
                f'Dal {_fmt(apertura)} i P&C BP valutano la fase RA dei percorsi EST (edizioni {_edizioni(persone)}), '
                f'che finisce il {_fmt(fine_ra)}.',
                scade_il=fine_ra + datetime.timedelta(days=30), link_admin=LINK_ADMIN_FINESTRA)
            inviati += 1
    return inviati


def avvisa_comunicazione(data_nomina, admin):
    """L'Admin ha acceso 📣 COMUNICAZIONE: le destinazioni sono state comunicate ai negozi."""
    persone = list(_in_corso(PercorsoGWU.objects.filter(data_nomina=data_nomina)))
    con_destinazione = [p for p in persone if p.store_destinazione_id]
    trasferimento = regole.scadenza_trasferimento(data_nomina)
    return _invia(
        f'GWU: destinazioni comunicate ai negozi (nomina {_fmt(data_nomina)})',
        f'Il {_fmt(datetime.date.today())} è stata inviata ai negozi la comunicazione delle destinazioni: '
        f'{len(con_destinazione)} persone su {len(persone)} con lo store di destinazione (edizioni {_edizioni(persone)}). '
        f'Il trasferimento diventa effettivo il {_fmt(trasferimento)}.',
        autore=admin, scade_il=trasferimento)


# --- Modelli statici (23/12/2026) ---------------------------------------------------
# Per ogni finestra di valutazione aperta il pannello Comunicazioni genera due grafiche da incollare in
# un'email: le istruzioni (con i passaggi) e l'elenco delle persone con origine e domicilio.
GIORNI_SCADENZA_VALUTAZIONE = 14   # termine indicativo, come la cornice "DA VALUTARE ENTRO" della Full list
GIORNI_ANTEPRIMA = 7               # le finestre che si aprono nei prossimi giorni, per prepararsi


def _persona(p):
    return {'id': p.id, 'cognome': p.cognome, 'nome': p.nome, 'edizione': p.edizione, 'provenienza': p.provenienza,
            'negozio_partenza': p.store_partenza.nome if p.store_partenza_id else '',
            'origine': p.citta_origine, 'domicilio': p.citta_residenza}


def finestre_valutazione(oggi):
    """Finestre aperte oggi (o che si aprono entro GIORNI_ANTEPRIMA giorni), dalla più recente."""
    from .valutazioni import apertura_ra, chiusura_ra
    limite = oggi + datetime.timedelta(days=GIORNI_ANTEPRIMA)
    finestre = []
    qs = _da_valutare(PercorsoGWU.objects.select_related('store_partenza').filter(data_nomina__gt=oggi - datetime.timedelta(days=60)))
    per_nomina, per_ra = {}, {}
    for p in qs:
        if p.provenienza == 'INT' or p.esito_ra == 'positivo':
            apertura = regole.data_apertura_destinazioni(p.data_nomina)
            if apertura <= limite and oggi < regole.scadenza_trasferimento(p.data_nomina):
                per_nomina.setdefault(p.data_nomina, []).append(p)
        if p.provenienza == 'EST' and not p.esito_tm_training and apertura_ra(p) <= limite and oggi < chiusura_ra(p):
            per_ra.setdefault(apertura_ra(p), []).append(p)
    for nomina, persone in per_nomina.items():
        finestre.append(('finale', regole.data_apertura_destinazioni(nomina), nomina, persone))
    for apertura, persone in per_ra.items():
        finestre.append(('ra', apertura, persone[0].data_nomina, persone))
    risultato = []
    for tipo, apertura, nomina, persone in finestre:
        persone.sort(key=lambda p: (p.cognome, p.nome))
        risultato.append({
            'chiave': f'{tipo}-{apertura.isoformat()}', 'tipo': tipo,
            'fase': 'valutazione finale (TM in training)' if tipo == 'finale' else 'valutazione della fase RA',
            'apertura': apertura, 'entro': apertura + datetime.timedelta(days=GIORNI_SCADENZA_VALUTAZIONE),
            'aperta': apertura <= oggi, 'data_nomina': nomina,
            'edizioni': sorted({f'{p.edizione} {p.provenienza}'.strip() for p in persone}),
            'persone': [_persona(p) for p in persone],
        })
    return sorted(risultato, key=lambda f: f['apertura'], reverse=True)
