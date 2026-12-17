"""Dati anagrafici per gli attestati EHS (17/12/2026), cifrati e temporanei. Vedi EHSDatiAttestato."""
import base64
import datetime
import hashlib
import json
import re

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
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


def valida(dati):
    """{codice_fiscale, data_nascita (AAAA-MM-GG), luogo_nascita} → (dati puliti, errore)."""
    dati = dati or {}
    cf = re.sub(r'\s', '', str(dati.get('codice_fiscale') or '')).upper()
    luogo = ' '.join(str(dati.get('luogo_nascita') or '').split())[:100]
    try:
        nascita = datetime.date.fromisoformat(str(dati.get('data_nascita') or ''))
    except ValueError:
        nascita = None
    if not cf or not nascita or not luogo:
        return None, 'Per completare l\'iscrizione servono codice fiscale, data e luogo di nascita.'
    if not CF.match(cf) or not carattere_controllo_ok(cf):
        return None, 'Codice fiscale non valido: controllalo.'
    oggi = timezone.localdate()
    if not (oggi.replace(year=oggi.year - 80) <= nascita <= oggi.replace(year=oggi.year - 15)):
        return None, 'Data di nascita non valida.'
    return {'codice_fiscale': cf, 'data_nascita': nascita.isoformat(), 'luogo_nascita': luogo}, None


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
