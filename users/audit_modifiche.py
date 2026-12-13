"""Per l'Audit Log: cosa è cambiato davvero durante una richiesta, con i valori prima → dopo
e i nomi al posto dei codici (negozio, persona, corso...).

AuditMiddleware apre una "raccolta" per ogni richiesta che modifica dati; i segnali dei modelli
annotano lì le modifiche (salvataggi, creazioni, eliminazioni, elenchi molti-a-molti). Fuori da
una raccolta (comandi, thread delle email) i segnali non fanno nulla."""
import contextvars
import datetime
import decimal
import re

from django.db import models
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone

_raccolta = contextvars.ContextVar('audit_raccolta', default=None)

MAX_OGGETTI = 30        # oltre, non si legge più lo stato precedente (operazioni massive)
MAX_RIGHE = 20
MAX_VALORE = 120

# Modelli che non sono modifiche dell'utente.
MODELLI_ESCLUSI = {'users.auditlog', 'token_blacklist.outstandingtoken', 'token_blacklist.blacklistedtoken',
                   'sessions.session', 'admin.logentry',
                   # Effetti secondari che riempirebbero il dettaglio senza dire nulla in più.
                   'ehs.ehssessionelog', 'ehs.ehsesportazionedocumenti', 'gwu.sessionepin', 'gwu.pinareariservata',
                   'posta.destinatarioinvio'}
APP_ESCLUSE = {'archivio', 'contenttypes'}
CAMPI_IGNORATI = {'id', 'password', 'last_login', 'created_at', 'updated_at', 'creata_il', 'aggiornata_il',
                  'tentativi_falliti', 'bloccato_fino', 'notifica_letta', 'portale_password'}
CAMPI_NASCOSTI = re.compile(r'password|token|pin|segreto|secret', re.I)

# Etichette italiane dove il nome del campo non basta.
ETICHETTE = {
    'store': 'Negozio', 'negozio': 'Negozio', 'negozi_gestiti': 'Negozi gestiti', 'codice_matricola': 'Matricola',
    'livello_accesso': 'Livello di accesso', 'is_active': 'Attivo', 'long_absence': 'Long Absence',
    'commento_mapping': 'Commento mapping', 'user': 'Persona', 'utente': 'Persona', 'evento': 'Formazione',
    'attivita': 'Attività', 'corso': 'Corso', 'fornitore': 'Fornitore', 'ruolo': 'Ruolo', 'stato': 'Stato',
    'data': 'Data', 'ora_inizio': 'Ora inizio', 'ora_fine': 'Ora fine', 'host': 'Host', 'aree': 'Aree',
    'email': 'Email', 'nome': 'Nome', 'cognome': 'Cognome', 'sesso': 'Sesso', 'telefono': 'Telefono',
    'profilo_ra': 'Profilo RA', 'sola_lettura': 'Sola lettura', 'deve_cambiare_password': 'Password da cambiare',
    'password_scadenza': 'Scadenza password', 'email_store': 'Email negozio', 'codice_store': 'Codice negozio',
    'data_confermata': 'Data confermata', 'data_proposta': 'Data proposta', 'durata_ore': 'Durata (ore)',
    'docente_nome': 'Docente', 'fornitore_richiesto': 'Fornitore richiesto', 'motivazione': 'Motivazione',
}


class _Raccolta:
    def __init__(self):
        self.prima = {}
        self.voci = []      # (tipo: 'crea'|'modifica'|'elimina', istanza o testo, [(etichetta, prima, dopo)])
        self.letti = 0


def avvia():
    return _raccolta.set(_Raccolta())


def chiudi(token):
    _raccolta.reset(token)


def raccolta_attiva():
    return _raccolta.get()


def _escluso(modello):
    meta = modello._meta
    return (meta.label_lower in MODELLI_ESCLUSI or meta.app_label in APP_ESCLUSE
            or 'notifica' in meta.model_name)


def etichetta(campo):
    if campo.name in ETICHETTE:
        return ETICHETTE[campo.name]
    testo = str(getattr(campo, 'verbose_name', '') or campo.name).replace('_', ' ')
    return testo[:1].upper() + testo[1:]


def _breve(testo):
    testo = ' '.join(str(testo).split())
    return testo if len(testo) <= MAX_VALORE else testo[:MAX_VALORE - 1] + '…'


def valore(istanza, campo):
    """Il valore come lo leggerebbe una persona: nomi al posto dei codici, Sì/No, date italiane."""
    if campo.is_relation and (campo.many_to_one or campo.one_to_one):
        try:
            collegato = getattr(istanza, campo.name, None)
        except Exception:  # noqa: BLE001 — oggetto collegato già eliminato
            collegato = None
        return _breve(collegato) if collegato is not None else '—'
    v = getattr(istanza, campo.attname, None)
    if campo.choices:
        v = dict(campo.flatchoices).get(v, v)
    if v is None or v == '':
        return '—'
    if isinstance(v, bool):
        return 'Sì' if v else 'No'
    if isinstance(v, datetime.datetime):
        v = timezone.localtime(v) if timezone.is_aware(v) else v
        return v.strftime('%d/%m/%Y %H:%M')
    if isinstance(v, datetime.date):
        return v.strftime('%d/%m/%Y')
    if isinstance(v, datetime.time):
        return v.strftime('%H:%M')
    if isinstance(v, decimal.Decimal):
        return format(v.normalize(), 'f').replace('.', ',')
    if isinstance(v, models.fields.files.FieldFile):
        return v.name.rsplit('/', 1)[-1] if v.name else '—'
    return _breve(v)


def _campi(modello):
    for c in modello._meta.concrete_fields:
        if c.name in CAMPI_IGNORATI or CAMPI_NASCOSTI.search(c.name) or c.primary_key:
            continue
        if getattr(c, 'auto_now', False) or getattr(c, 'auto_now_add', False):
            continue
        yield c


@receiver(pre_save)
def _prima_del_salvataggio(sender, instance, raw=False, **kwargs):
    r = _raccolta.get()
    if r is None or raw or instance.pk is None or _escluso(sender) or r.letti >= MAX_OGGETTI:
        return
    r.letti += 1
    try:
        r.prima[(sender, instance.pk)] = sender._base_manager.filter(pk=instance.pk).first()
    except Exception:  # noqa: BLE001 — il registro non deve mai bloccare il salvataggio
        pass


@receiver(post_save)
def _dopo_il_salvataggio(sender, instance, created=False, raw=False, update_fields=None, **kwargs):
    r = _raccolta.get()
    if r is None or raw or _escluso(sender):
        return
    if created:
        r.voci.append(('crea', instance, []))
        return
    vecchio = r.prima.pop((sender, instance.pk), None)
    if vecchio is None:
        return
    cambi = []
    for c in _campi(sender):
        if update_fields is not None and c.name not in update_fields and c.attname not in update_fields:
            continue
        if getattr(vecchio, c.attname) != getattr(instance, c.attname):
            cambi.append((etichetta(c), valore(vecchio, c), valore(instance, c)))
    if cambi:
        r.voci.append(('modifica', instance, cambi))


@receiver(post_delete)
def _dopo_l_eliminazione(sender, instance, **kwargs):
    r = _raccolta.get()
    if r is None or _escluso(sender):
        return
    r.voci.append(('elimina', instance, []))


@receiver(m2m_changed)
def _elenco_cambiato(sender, instance, action, reverse, model, pk_set, **kwargs):
    r = _raccolta.get()
    if r is None or reverse or action not in ('post_add', 'post_remove') or not pk_set or _escluso(type(instance)):
        return
    campo = next((f for f in type(instance)._meta.many_to_many if f.remote_field.through is sender), None)
    if campo is None:
        return
    nomi = ', '.join(sorted(_breve(o) for o in model._base_manager.filter(pk__in=pk_set)))
    prima, dopo = ('—', f'+ {nomi}') if action == 'post_add' else (f'− {nomi}', '—')
    r.voci.append(('modifica', instance, [(etichetta(campo), prima, dopo)]))


def _nome_oggetto(istanza):
    tipo = str(istanza._meta.verbose_name)
    tipo = f'{tipo[:1].upper()}{tipo[1:]}'
    nome = _breve(istanza)
    # Modelli senza un nome leggibile ("PercorsoCrescita object (1)"): basta il tipo.
    return tipo if re.fullmatch(r'\w+ object \(\d+\)', nome) else f'{tipo} «{nome}»'


def testo_modifiche(raccolta, corpo=None):
    """Le righe del dettaglio, unite da ' · ' (il frontend le mostra una per riga)."""
    if raccolta is None or not raccolta.voci:
        return ''
    # Il primo oggetto toccato è quello dell'operazione; per gli altri ogni riga dice a quale si riferisce.
    principale = (type(raccolta.voci[0][1]), raccolta.voci[0][1].pk)
    righe = []
    for tipo, istanza, cambi in raccolta.voci:
        if tipo == 'modifica':
            prefisso = '' if (type(istanza), istanza.pk) == principale else f'{_nome_oggetto(istanza)} — '
            righe += [f'{prefisso}{campo}: {prima} → {dopo}' for campo, prima, dopo in cambi]
        elif tipo == 'elimina':
            righe.append(f'Eliminato: {_nome_oggetto(istanza)}')
        else:
            righe.append(f'Creato: {_nome_oggetto(istanza)}')
            # I campi indicati nella richiesta, letti dall'oggetto creato (nomi, non codici).
            for c in _campi(type(istanza)):
                if corpo and (c.name in corpo or c.attname in corpo):
                    v = valore(istanza, c)
                    if v != '—':
                        righe.append(f'{etichetta(c)}: {v}')
            corpo = None  # solo per il primo oggetto creato, quello della richiesta
    if len(righe) > MAX_RIGHE:
        righe = righe[:MAX_RIGHE] + [f'… e altre {len(righe) - MAX_RIGHE} modifiche']
    return ' · '.join(righe)
