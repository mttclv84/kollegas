"""Dati anagrafici per gli attestati EHS (17/12/2026), cifrati e temporanei. Vedi EHSDatiAttestato."""
import base64
import datetime
import functools
import hashlib
import json
import re
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone

from .models import EHSDatiAttestato, EHSPartecipante

# Codice fiscale con eventuali sostituzioni per omocodia (cifre → lettere LMNPQRSTUV).
CF = re.compile(r'^[A-Z]{6}[0-9LMNPQRSTUV]{2}[ABCDEHLMPRST][0-9LMNPQRSTUV]{2}[A-Z][0-9LMNPQRSTUV]{3}[A-Z]$')
DISPARI = [1, 0, 5, 7, 9, 13, 15, 17, 19, 21, 2, 4, 18, 20, 11, 3, 6, 8, 12, 14, 16, 10, 22, 25, 24, 23]


def _fernet():
    chiave = getattr(settings, 'EHS_DATI_CHIAVE', '') or ''
    if not chiave:
        # Senza una chiave dedicata se ne ricava una dalla SECRET_KEY del server (mai salvata nel DB).
        chiave = base64.urlsafe_b64encode(hashlib.sha256(b'ehs-dati-attestato:' + settings.SECRET_KEY.encode()).digest())
    return Fernet(chiave)


def cifra(dati):
    return _fernet().encrypt(json.dumps(dati).encode()).decode()


def decifra(testo):
    try:
        return json.loads(_fernet().decrypt(testo.encode()))
    except (InvalidToken, ValueError):
        return None


def carattere_controllo_ok(cf):
    somma = 0
    for i, ch in enumerate(cf[:15]):
        v = int(ch) if ch.isdigit() else ord(ch) - 65
        somma += DISPARI[v] if i % 2 == 0 else v
    return chr(65 + somma % 26) == cf[15]


# --- Dati per modalità (22/12/2026) ---------------------------------------------
# E-learning: Nome, Cognome, email, mansione, codice ATECO, società.
# In presenza (e online): Società, Nome, Cognome, Sesso, Data di nascita, Comune di nascita,
# Sigla provincia di nascita, Codice fiscale, Ruolo.
# Nome, cognome, ruolo e mansione vengono dal profilo Kollegas; società e ATECO sono fissi;
# sesso, data, comune e provincia si ricavano dal codice fiscale (il negozio li può correggere).
SOCIETA = 'PRIMARK'
CODICE_ATECO = '47.71.10'
MESI_CF = 'ABCDEHLMPRST'
OMOCODIA = 'LMNPQRSTUV'
DOMINI_FINTI = ('@kollegas.it',)  # email create da Kollegas (GWU): non ricevono nulla

COLONNE = {
    'ELEARNING': ['Nome', 'Cognome', 'Email', 'Mansione', 'Codice ATECO', 'Società'],
    'PRESENZA': ['Società', 'Nome', 'Cognome', 'Sesso', 'Data di nascita', 'Comune di nascita',
                 'Sigla provincia di nascita', 'Codice fiscale', 'Ruolo'],
}


def tipo_dati(modalita):
    return 'ELEARNING' if modalita == 'ELEARNING' else 'PRESENZA'


@functools.lru_cache(maxsize=1)
def _comuni():
    """Codice catastale → [comune, sigla provincia], dall'elenco ISTAT dei comuni (dicembre 2026)."""
    with open(Path(__file__).resolve().parent / 'dati' / 'comuni_catastali.json', encoding='utf-8') as f:
        return json.load(f)


def _cifre(testo):
    return ''.join(str(OMOCODIA.index(c)) if c in OMOCODIA else c for c in testo)


def da_codice_fiscale(cf):
    """Sesso, data, comune e provincia di nascita ricavati da un codice fiscale valido.
    Per i nati all'estero (codice Zxxx) la provincia è EE e il comune (lo Stato) resta da indicare;
    per un comune soppresso o fuso il comune resta da indicare."""
    cf = re.sub(r'\s', '', str(cf or '')).upper()
    if not CF.match(cf) or not carattere_controllo_ok(cf):
        return None
    anno, giorno = int(_cifre(cf[6:8])), int(_cifre(cf[9:11]))
    sesso = 'F' if giorno > 40 else 'M'
    giorno -= 40 if giorno > 40 else 0
    oggi = timezone.localdate()
    anno += 2000 if 2000 + anno <= oggi.year - 14 else 1900
    try:
        nascita = datetime.date(anno, MESI_CF.index(cf[8]) + 1, giorno).isoformat()
    except ValueError:
        nascita = None
    catastale = cf[11] + _cifre(cf[12:15])
    if catastale.startswith('Z'):
        comune, provincia = '', 'EE'
    else:
        comune, provincia = _comuni().get(catastale, ['', ''])
    return {'codice_fiscale': cf, 'sesso': sesso, 'data_nascita': nascita,
            'comune_nascita': comune, 'provincia_nascita': provincia}


def valida(dati, modalita='PRESENZA'):
    """Dati inseriti all'iscrizione → (dati puliti, errore). E-learning: {email}; altrimenti
    {codice_fiscale, [data_nascita, comune_nascita, provincia_nascita]}: ciò che manca si ricava dal CF."""
    dati = dati or {}
    if tipo_dati(modalita) == 'ELEARNING':
        email = str(dati.get('email') or '').strip().lower()
        try:
            validate_email(email)
        except ValidationError:
            return None, "Per completare l'iscrizione serve un'email valida."
        if email.endswith(DOMINI_FINTI):
            return None, "Serve l'email reale della persona: quelle @kollegas.it non ricevono nulla."
        return {'email': email[:200]}, None

    ricavati = da_codice_fiscale(dati.get('codice_fiscale'))
    if not str(dati.get('codice_fiscale') or '').strip():
        return None, "Per completare l'iscrizione serve il codice fiscale."
    if not ricavati:
        return None, 'Codice fiscale non valido: controllalo.'
    try:
        nascita = datetime.date.fromisoformat(str(dati.get('data_nascita') or ricavati['data_nascita'] or ''))
    except ValueError:
        nascita = None
    oggi = timezone.localdate()
    if not nascita or not (oggi.replace(year=oggi.year - 80) <= nascita <= oggi.replace(year=oggi.year - 15)):
        return None, 'Data di nascita non valida.'
    comune = ' '.join(str(dati.get('comune_nascita') or '').split())[:100] or ricavati['comune_nascita']
    provincia = re.sub(r'[^A-Za-z]', '', str(dati.get('provincia_nascita') or '')).upper()[:2] or ricavati['provincia_nascita']
    if not comune:
        return None, 'Indica il comune di nascita (per chi è nato all\'estero, lo Stato).'
    if len(provincia) != 2:
        return None, 'Indica la sigla della provincia di nascita (EE per chi è nato all\'estero).'
    return {'codice_fiscale': ricavati['codice_fiscale'], 'sesso': ricavati['sesso'], 'data_nascita': nascita.isoformat(),
            'comune_nascita': comune, 'provincia_nascita': provincia}, None


def completi(dati, modalita):
    """I dati salvati bastano per la modalità attuale dell'aula?"""
    if not dati:
        return False
    if tipo_dati(modalita) == 'ELEARNING':
        return bool(dati.get('email'))
    return bool(dati.get('codice_fiscale'))


def _normalizza(dati):
    """Dati del 17/12 (solo luogo_nascita): comune dal luogo, il resto dal codice fiscale."""
    if not dati or not dati.get('codice_fiscale') or dati.get('comune_nascita'):
        return dati or {}
    ricavati = da_codice_fiscale(dati['codice_fiscale']) or {}
    return {**ricavati, **dati, 'comune_nascita': dati.get('luogo_nascita') or ricavati.get('comune_nascita', '')}


def riga(partecipante, modalita, dati):
    """Valori nell'ordine di COLONNE per un partecipante."""
    u = partecipante.utente
    ruolo = u.ruolo.nome if u.ruolo_id else ''
    if tipo_dati(modalita) == 'ELEARNING':
        mansione = ', '.join(sorted(m.nome for m in u.ehs_mansioni.all())) or ruolo
        return [u.nome, u.cognome, dati.get('email', ''), mansione, CODICE_ATECO, SOCIETA]
    d = _normalizza(dati)
    nascita = d.get('data_nascita') or ''
    if nascita:
        nascita = datetime.date.fromisoformat(nascita).strftime('%d/%m/%Y')
    return [SOCIETA, u.nome, u.cognome, d.get('sesso', ''), nascita, d.get('comune_nascita', ''),
            d.get('provincia_nascita', ''), d.get('codice_fiscale', ''), ruolo]


def salva(partecipante, dati, autore):
    EHSDatiAttestato.objects.update_or_create(partecipante=partecipante,
                                              defaults={'dati': cifra(dati), 'inserito_da': autore})


def cancella_assenti(sessione):
    return EHSDatiAttestato.objects.filter(partecipante__sessione=sessione, partecipante__presente=False).delete()[0]


def cancella_sessione(sessione):
    return EHSDatiAttestato.objects.filter(partecipante__sessione=sessione).delete()[0]


def pulizia_scaduti(oggi=None):
    """Rete di sicurezza giornaliera: niente dati oltre i 45 giorni dalla chiusura dell'aula."""
    from .services import GIORNI_CARICAMENTO_DOCUMENTI
    limite = timezone.now() - datetime.timedelta(days=GIORNI_CARICAMENTO_DOCUMENTI)
    return EHSDatiAttestato.objects.filter(partecipante__sessione__data_chiusura__lt=limite).delete()[0]


def partecipante_di(evento, utente):
    try:
        sessione = evento.ehs_sessione
    except Exception:
        return None
    return EHSPartecipante.objects.filter(sessione=sessione, utente=utente).first()
