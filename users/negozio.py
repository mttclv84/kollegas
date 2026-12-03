"""Profili che lavorano "come un negozio".

Lo Store lavora sempre sul proprio negozio. Il People&Culture (livello 'pc') gestisce
uno o più negozi e ne sceglie uno alla volta: il frontend lo indica nell'header
X-Negozio, e qui si accetta solo se è davvero tra i suoi negozi (altrimenti vale il
primo in ordine alfabetico). Per tutto il resto il P&C fa esattamente ciò che fa lo Store.
"""

PROFILI_NEGOZIO = ('store', 'pc')
# Account di servizio, non persone: esclusi da percentuali, Panel EHS, Mapping e iscrizioni.
# Il People&Culture è un account di negozio (sm<codice>@primark.it), come lo Store.
LIVELLI_ACCOUNT_SERVIZIO = ('store', 'fornitore', 'pc')
HEADER_NEGOZIO = 'HTTP_X_NEGOZIO'


def opera_per_negozio(user):
    return getattr(user, 'livello_accesso', None) in PROFILI_NEGOZIO


def imposta_negozio_attivo(user, negozio_id=None):
    if getattr(user, 'livello_accesso', None) != 'pc':
        return
    gestiti = user.negozi_gestiti.order_by('nome')
    scelto = None
    if negozio_id and str(negozio_id).isdigit():
        scelto = gestiti.filter(pk=int(negozio_id)).first()
    user._negozio_attivo = scelto or gestiti.first()


def negozio_attivo(user):
    """Il negozio su cui l'utente sta lavorando (None per gli altri profili)."""
    livello = getattr(user, 'livello_accesso', None)
    if livello == 'store':
        return user.store
    if livello == 'pc':
        if not hasattr(user, '_negozio_attivo'):
            imposta_negozio_attivo(user)
        return user._negozio_attivo
    return None


def negozio_attivo_id(user):
    negozio = negozio_attivo(user)
    return negozio.id if negozio else None


def etichetta_profilo(user):
    """'People&Culture' se la richiesta l'ha fatta un P&C, altrimenti stringa vuota."""
    return 'People&Culture' if getattr(user, 'livello_accesso', None) == 'pc' else ''
