"""Profili che lavorano "come un negozio".

Lo Store lavora sempre sul proprio negozio. Il People&Culture (livello 'pc', account di
negozio sm<codice>) è legato a un solo negozio, gestito da Gestione Store. Il P&C BP
(livello 'pcbp', persona) gestisce uno o più negozi e ne sceglie uno alla volta: il frontend lo indica nell'header
X-Negozio, e qui si accetta solo se è davvero tra i suoi negozi (altrimenti vale il
primo in ordine alfabetico). Per tutto il resto il P&C fa esattamente ciò che fa lo Store.
"""

PROFILI_MULTI_NEGOZIO = ('pc', 'pcbp', 'storemgr')
PROFILI_NEGOZIO = ('store',) + PROFILI_MULTI_NEGOZIO
# Account di servizio, non persone: esclusi da percentuali, Panel EHS, Mapping e iscrizioni.
# Il People&Culture è un account di negozio (sm<codice>@primark.it), come lo Store.
LIVELLI_ACCOUNT_SERVIZIO = ('store', 'fornitore', 'pc')
HEADER_NEGOZIO = 'HTTP_X_NEGOZIO'


def opera_per_negozio(user):
    return getattr(user, 'livello_accesso', None) in PROFILI_NEGOZIO


def imposta_negozio_attivo(user, negozio_id=None):
    if getattr(user, 'livello_accesso', None) not in PROFILI_MULTI_NEGOZIO:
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
    if livello in PROFILI_MULTI_NEGOZIO:
        if not hasattr(user, '_negozio_attivo'):
            imposta_negozio_attivo(user)
        return user._negozio_attivo
    return None


def negozio_attivo_id(user):
    negozio = negozio_attivo(user)
    return negozio.id if negozio else None


ETICHETTE_PROFILO = {'pc': 'People&Culture', 'pcbp': 'P&C BP', 'storemgr': 'SM'}


def gestisce_piu_negozi(user):
    return getattr(user, 'livello_accesso', None) in PROFILI_MULTI_NEGOZIO


def etichetta_profilo(user):
    """'People&Culture' o 'P&C BP' se la richiesta l'ha fatta uno di loro, altrimenti stringa vuota."""
    return ETICHETTE_PROFILO.get(getattr(user, 'livello_accesso', None), '')


def e_profilo_del_negozio(user):
    """Il profilo Store del negozio, quello che Gestione Store crea e riscrive (email del
    negozio, oppure nome del negozio senza nome di persona). I profili Store personali no."""
    negozio = user.store if getattr(user, 'livello_accesso', None) == 'store' else None
    if negozio is None:
        return False
    email_negozio = (negozio.email_store or '').strip().lower()
    return bool(email_negozio and user.email.lower() == email_negozio) or (user.cognome == negozio.nome and not user.nome)


def profilo_pc_del_negozio(store):
    """Il profilo People&Culture del negozio (uno per negozio, gestito da Gestione Store)."""
    from .models import User
    return (User.objects.filter(livello_accesso='pc', store=store)
            .order_by('-is_active', 'id').first())
