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


def _fmt(d):
    return d.strftime('%d/%m/%Y')


def ho_recruiting():
    return User.objects.filter(is_active=True, livello_accesso='ho', ruolo__nome=RUOLO_HO_RECRUITING)


def _invia(titolo, testo, autore=None, scade_il=None):
    """Stesso avviso ad Admin e Area Manager (per livello) e a ogni HO con ruolo Recruiting."""
    avvisi = [crea_avviso(titolo, testo, link=LINK['admin'], livelli=['admin'], autore=autore, scade_il=scade_il),
              crea_avviso(titolo, testo, link=LINK['area'], livelli=['area'], autore=autore, scade_il=scade_il)]
    for persona in ho_recruiting():
        avvisi.append(crea_avviso(titolo, testo, link=LINK['ho'], utente=persona, autore=autore, scade_il=scade_il))
    return avvisi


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
    nomine = sorted(set(_in_corso(PercorsoGWU.objects.filter(data_nomina__gte=da, data_nomina__lte=a))
                        .values_list('data_nomina', flat=True)))
    for nomina in nomine:
        with transaction.atomic():
            if _gia_inviato('finale', nomina):
                continue
            persone = list(_in_corso(PercorsoGWU.objects.filter(data_nomina=nomina)))
            apertura = regole.data_apertura_destinazioni(nomina)
            _invia(
                f'GWU: aperta la valutazione dei percorsi con nomina il {_fmt(nomina)}',
                f'Dal {_fmt(apertura)} i P&C BP danno la valutazione finale e gli Area Manager indicano lo store di '
                f'destinazione. Persone: {len(persone)} (edizioni {_edizioni(persone)}). Trasferimento entro il '
                f'{_fmt(regole.scadenza_trasferimento(nomina))}. La comunicazione ai negozi non è ancora stata inviata.',
                scade_il=regole.scadenza_trasferimento(nomina))
            inviati += 1
    # Valutazione della fase RA (solo EST): per data di apertura.
    from .valutazioni import apertura_ra
    candidati = _in_corso(PercorsoGWU.objects.filter(provenienza='EST', data_nomina__gt=oggi))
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
                scade_il=fine_ra + datetime.timedelta(days=30))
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
