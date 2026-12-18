"""Matrix: chi vede cosa, dati per i calcoli, spostamenti alla data."""
import datetime
import logging

from django.db import transaction
from django.utils import timezone

from stores.models import Store, StoreCluster
from users.models import AuditLog, Role, User
from users.negozio import LIVELLI_ACCOUNT_SERVIZIO

from .models import ControlloGiornalieroMatrix, SpostamentoPianificato

logger = logging.getLogger(__name__)

# Ruoli del Team (solo manager). VM conta anche i Team Visual Manager, come nel file Mapping Manager.
RUOLI_MATRIX = [
    ('SM', ['Store Manager']),
    ('AM', ['Assistant Manager']),
    ('DM', ['Department Manager']),
    ('TM', ['Team Manager']),
    ('VM', ['Visual Manager', 'Team Visual Manager']),
]
RUOLO_GWU = 'GWU RA-TM'   # contato a parte: "GWU RA-TM in training"
CAMPI_IDEALE = {'SM': 'store_managers', 'AM': 'assistant_managers', 'DM': 'department_managers',
                'TM': 'team_managers', 'VM': 'visual_managers'}
CHIAVE_RUOLO = {nome: k for k, nomi in RUOLI_MATRIX for nome in nomi}
CHIAVE_RUOLO[RUOLO_GWU] = 'GWU'
NOMI_RUOLO = list(CHIAVE_RUOLO)


def ha_matrix(user):
    return bool(user and user.is_authenticated and (
        user.livello_accesso in ('admin', 'area') or getattr(user, 'accesso_matrix', False)))


def puo_decidere(user):
    """Rendere effettivi gli spostamenti, cambiare il Team Ideal e gli accessi: solo l'Admin."""
    return bool(user and user.is_authenticated and user.livello_accesso == 'admin'
                and not getattr(user, 'visualizzato_da', None))


def negozi_matrix():
    return (Store.objects.filter(is_active=True).exclude(nome__icontains='regional office')
            .prefetch_related('aree').order_by('codice_store', 'nome'))


def ideale(store):
    try:
        c = store.cluster
    except StoreCluster.DoesNotExist:
        c = None
    return {k: (getattr(c, campo) if c else 0) for k, campo in CAMPI_IDEALE.items()}


def persone_matrix(negozi_ids):
    """Manager e GWU RA-TM attivi dei negozi: la base di tutti i conteggi (oggi)."""
    return (User.objects.filter(is_active=True, profilo_ra=False, store_id__in=negozi_ids, ruolo__nome__in=NOMI_RUOLO)
            .exclude(livello_accesso__in=LIVELLI_ACCOUNT_SERVIZIO).select_related('ruolo', 'store')
            .order_by('cognome', 'nome'))


def riga_persona(u):
    return {
        'id': u.id, 'cognome': u.cognome, 'nome': u.nome, 'negozio': u.store_id,
        'ruolo': CHIAVE_RUOLO.get(u.ruolo.nome if u.ruolo_id else '', ''), 'ruolo_nome': u.ruolo.nome if u.ruolo_id else '',
        'long_absence': u.long_absence, 'sesso': u.sesso,
        'foto': u.foto.url if u.foto else None,
        'compleanno': ({'giorno': u.compleanno_giorno, 'mese': u.compleanno_mese}
                       if u.compleanno_giorno and u.compleanno_mese else None),
    }


def _ruolo_per_chiave(chiave):
    """Ruolo Kollegas di una chiave Matrix (VM → Visual Manager)."""
    nomi = dict(RUOLI_MATRIX).get(chiave) or ([RUOLO_GWU] if chiave == 'GWU' else None)
    return Role.objects.filter(nome=nomi[0]).first() if nomi else None


def proponi_spostamento(utente, negozio_a, ruolo_a, data, autore, nota='', simulazione=None):
    """Proposta inviata all'Admin da una simulazione: non cambia nulla finché l'Admin non preme
    COMUNICAZIONE. Una nuova proposta per la stessa persona sostituisce quella in attesa."""
    SpostamentoPianificato.objects.filter(utente=utente, stato='proposto').update(stato='annullato', annullato_da=autore)
    return SpostamentoPianificato.objects.create(
        utente=utente, negozio_da_id=utente.store_id, ruolo_da_id=utente.ruolo_id, negozio_a=negozio_a,
        ruolo_a=ruolo_a, data_effettiva=data, nota=nota, simulazione=simulazione, creato_da=autore, stato='proposto')


def attiva_spostamento(s, admin):
    """COMUNICAZIONE dell'Admin: la proposta diventa programmata e si applica alla sua data
    (se la data è oggi o passata, subito)."""
    s.stato = 'programmato'
    s.comunicazione_da = admin
    s.comunicazione_il = timezone.now()
    s.save(update_fields=['stato', 'comunicazione_da', 'comunicazione_il'])
    u = s.utente
    AuditLog.objects.create(
        actor=admin, azione='crea', target_tipo='spostamento Matrix', target_id=u.id, target_repr=str(u),
        dettaglio=f'COMUNICAZIONE: spostamento dal {s.data_effettiva:%d/%m/%Y}: '
                  f'{s.negozio_da.nome if s.negozio_da_id else "—"} → {s.negozio_a.nome}'
                  + (f', ruolo {s.ruolo_a.nome}' if s.ruolo_a_id and s.ruolo_a_id != s.ruolo_da_id else ''))
    if s.data_effettiva <= timezone.localdate():
        applica(s)
    return s


def crea_spostamento(utente, negozio_a, ruolo_a, data, autore, nota='', simulazione=None):
    """Programma lo spostamento. Se la data è oggi o passata si applica subito."""
    s = SpostamentoPianificato.objects.create(
        utente=utente, negozio_da_id=utente.store_id, ruolo_da_id=utente.ruolo_id, negozio_a=negozio_a,
        ruolo_a=ruolo_a, data_effettiva=data, nota=nota, simulazione=simulazione, creato_da=autore)
    AuditLog.objects.create(
        actor=autore, azione='crea', target_tipo='spostamento Matrix', target_id=utente.id, target_repr=str(utente),
        dettaglio=f'Spostamento programmato dal {data:%d/%m/%Y}: '
                  f'{utente.store.nome if utente.store_id else "—"} → {negozio_a.nome}'
                  + (f', ruolo {ruolo_a.nome}' if ruolo_a and ruolo_a.id != utente.ruolo_id else ''))
    if data <= timezone.localdate():
        applica(s)
    return s


def applica(s, oggi=None):
    """Porta la persona nel nuovo negozio (e ruolo) e lascia la traccia nel Percorso di crescita."""
    from users.variazioni import ApplicaVariazioniView
    oggi = oggi or timezone.localdate()
    with transaction.atomic():
        u = User.objects.select_for_update().get(pk=s.utente_id)
        cambi = ApplicaVariazioniView._applica(u, s.ruolo_a, s.negozio_a, s.data_effettiva or oggi, s.creato_da)
        s.stato = 'applicato'
        s.applicato_il = timezone.now()
        s.save(update_fields=['stato', 'applicato_il'])
        if cambi:
            AuditLog.objects.create(actor=s.creato_da, azione='modifica', target_tipo='utente', target_id=u.id,
                                    target_repr=str(u), dettaglio='Matrix, spostamento alla data: ' + '; '.join(cambi))
    return s


GIORNI_SIMULAZIONE = 30


def pulisci_simulazioni():
    """Le simulazioni salvate si cancellano da sole 30 giorni dopo l'ultimo salvataggio (18/12/2026)."""
    from .models import Simulazione
    limite = timezone.now() - datetime.timedelta(days=GIORNI_SIMULAZIONE)
    return Simulazione.objects.filter(aggiornata_il__lt=limite).delete()[0]


def esegui_automatismi_giornalieri(oggi=None):
    """Applica gli spostamenti arrivati alla loro data (una volta al giorno)."""
    oggi = oggi or timezone.localdate()
    ControlloGiornalieroMatrix.get()
    vinto = ControlloGiornalieroMatrix.objects.filter(pk=1).exclude(ultimo_controllo=oggi).update(ultimo_controllo=oggi)
    if not vinto:
        return None
    fatti = 0
    for s in SpostamentoPianificato.objects.filter(stato='programmato', data_effettiva__lte=oggi):
        try:
            applica(s, oggi)
            fatti += 1
        except Exception:
            logger.exception('Spostamento Matrix %s non applicato', s.id)
    logger.info('Matrix: %s spostamenti applicati, %s righe di simulazioni scadute cancellate', fatti, pulisci_simulazioni())
    return fatti


def in_attesa_destinazione(oggi=None):
    """GWU RA-TM in attesa di sapere il negozio di destinazione (decisione del 17/12/2026): esito
    positivo, finestra di valutazione aperta (da 40 giorni prima della nomina fino alla scadenza del
    trasferimento), con profilo attivo, non ancora trasferiti e con l'edizione non ancora bloccata
    dall'Admin. La destinazione già proposta (da Matrix o da Destinazioni GWU) arriva in 'proposta'."""
    from django.utils import timezone
    from gwu import regole
    from gwu.destinazioni import da_destinare
    from gwu.models import BloccoDestinazioni, PercorsoGWU, chiave_gruppo
    oggi = oggi or timezone.localdate()
    bloccati = {b.chiave for b in BloccoDestinazioni.objects.all()}
    qs = (PercorsoGWU.objects
          .filter(utente__isnull=False, utente__is_active=True,
                  data_nomina__lte=oggi + datetime.timedelta(days=regole.GIORNI_PREAVVISO_FEEDBACK),
                  data_nomina__gte=oggi - datetime.timedelta(days=62))
          .select_related('utente', 'utente__store', 'store_destinazione', 'destinazione_inserita_da')
          .order_by('data_nomina', 'cognome', 'nome'))
    risultato = []
    for p in qs:
        if (p.esito_finale != 'positivo' or not da_destinare(p) or p.in_storico(oggi)
                or not (p.data_richiesta_feedback <= oggi < p.scadenza_trasferimento)
                or chiave_gruppo(p.edizione, p.provenienza, p.data_nomina) in bloccati):
            continue
        risultato.append({
            'percorso': p.id, 'utente': p.utente_id, 'cognome': p.utente.cognome, 'nome': p.utente.nome,
            'ruolo_target': p.ruolo_target, 'negozio': p.utente.store_id,
            'negozio_nome': p.utente.store.nome if p.utente.store_id else '',
            'edizione': p.edizione, 'provenienza': p.provenienza, 'data_nomina': p.data_nomina,
            'preferenza': p.get_preferenza_territoriale_display() if p.preferenza_territoriale else '',
            'preferenza_note': p.preferenza_note, 'sesso': p.sesso or p.utente.sesso,
            'proposta': p.store_destinazione_id,
            'proposta_da': p.destinazione_inserita_da.nome_completo if p.destinazione_inserita_da_id else '',
        })
    return risultato
