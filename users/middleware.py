import json
import logging
import re

logger = logging.getLogger(__name__)

# Etichette leggibili per le risorse dell'API (prima parte del percorso dopo /api/).
TIPI = {
    'eventi': 'Formazione', 'iscrizioni': 'Iscrizione', 'attivita': 'Attività catalogo', 'host': 'Host',
    'eccezioni': 'Eccezione calendario', 'stores': 'Store', 'aree': 'Area', 'ruoli': 'Ruolo',
    'users': 'Utente', 'richieste-cancellazione': 'Richiesta cancellazione',
    'ehs/sessioni': 'Sessione EHS', 'ehs/corsi': 'Corso EHS', 'ehs/fornitori': 'Fornitore EHS',
    'ehs/formazioni': 'Formazione EHS svolta', 'ehs/registri': 'Registro EHS', 'ehs/mansioni': 'Mansione EHS',
    'ehs/configurazione': 'Configurazione EHS', 'ehs/matrice': 'Matrice EHS', 'ehs/persone': 'Persona EHS',
}
AZIONI = {'POST': 'crea', 'PUT': 'modifica', 'PATCH': 'modifica', 'DELETE': 'elimina'}
# Richieste che non sono azioni dell'utente (lettura notifiche, rinnovo del token).
# /ehs/codice-fiscale/ è solo una lettura (dati ricavati dal codice fiscale, nulla viene salvato).
ESCLUSI = re.compile(r'notifiche|/auth/|/avvisi?/|/ehs/codice-fiscale/')
# dati_attestato e codice_fiscale: dati personali per gli attestati EHS, mai nel registro (22/12/2026).
CAMPI_NASCOSTI = re.compile(r'password|token|pin|conferma|dati_attestato|codice_fiscale', re.I)
NOMI = ('nome_completo', 'attivita_nome', 'corso_nome', 'fornitore_ragione_sociale', 'nome', 'descrizione')


class AuditMiddleware:
    """Registra nell'audit log ogni operazione andata a buon fine che modifica dati
    (POST/PUT/PATCH/DELETE su /api/), di qualunque profilo. Le viste che scrivono già
    una voce esplicita (gestione account) non vengono duplicate."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method not in AZIONI or not request.path.startswith('/api/') or ESCLUSI.search(request.path):
            return self.get_response(request)

        corpo = self._leggi_corpo(request)
        try:
            from .models import AuditLog
            ultimo_id = AuditLog.objects.order_by('-id').values_list('id', flat=True).first() or 0
        except Exception:
            return self.get_response(request)

        from . import audit_modifiche
        token = audit_modifiche.avvia()
        try:
            response = self.get_response(request)
            raccolta = audit_modifiche.raccolta_attiva()
        finally:
            audit_modifiche.chiudi(token)
        try:
            self._registra(request, response, corpo, ultimo_id, raccolta)
        except Exception:
            # Il registro non deve mai bloccare l'operazione dell'utente.
            logger.exception('Audit automatico non riuscito per %s %s', request.method, request.path)
        return response

    @staticmethod
    def _leggi_corpo(request):
        if 'json' not in (request.content_type or '') or int(request.META.get('CONTENT_LENGTH') or 0) > 20000:
            return {}
        try:
            dati = json.loads(request.body or b'{}')
        except (ValueError, Exception):
            return {}
        return {k: v for k, v in dati.items() if not CAMPI_NASCOSTI.search(k)} if isinstance(dati, dict) else {}

    def _registra(self, request, response, corpo, ultimo_id, raccolta=None):
        from .audit_modifiche import testo_modifiche
        from .models import AuditLog

        utente = getattr(request, 'user', None)
        if response.status_code >= 400 or not utente or not utente.is_authenticated:
            return
        modifiche = testo_modifiche(raccolta, corpo)
        gia_scritta = AuditLog.objects.filter(id__gt=ultimo_id, actor=utente).order_by('-id').first()
        if gia_scritta:
            # La vista ha già scritto la sua voce: le si aggiunge il prima → dopo. "Modificato: Store"
            # diventa superfluo quando c'è "Negozio: Roma → Milano".
            if gia_scritta.azione == 'modifica' and modifiche and '→' not in gia_scritta.dettaglio:
                vecchio = gia_scritta.dettaglio
                gia_scritta.dettaglio = modifiche if vecchio.startswith(('Modificato:', 'Nessuna modifica')) or not vecchio \
                    else f'{vecchio} · {modifiche}'
                gia_scritta.save(update_fields=['dettaglio'])
            return

        parti = [p for p in request.path[len('/api/'):].strip('/').split('/') if p]
        ids = [int(p) for p in parti if p.isdigit()]
        risorsa = '/'.join(p for p in parti if not p.isdigit())
        chiave = next((k for k in sorted(TIPI, key=len, reverse=True) if risorsa.startswith(k)), parti[0] if parti else '')
        sotto_azione = risorsa[len(chiave):].strip('/')

        dati = getattr(response, 'data', None)
        dati = dati if isinstance(dati, dict) else {}
        target_id = ids[0] if ids else dati.get('id')
        nome = next((str(dati[k]) for k in NOMI if dati.get(k)), '')
        if dati.get('user_cognome'):
            nome = f"{dati['user_cognome']} {dati.get('user_nome', '')} — {dati.get('attivita_nome', '')}".strip(' —')

        dettaglio = []
        if sotto_azione:
            dettaglio.append(f'Azione: {sotto_azione.replace("-", " ").replace("/", " ")}')
        if modifiche:
            dettaglio.append(modifiche)
        elif corpo:
            dettaglio.append(', '.join(f'{k}: {v}' for k, v in list(corpo.items())[:8])[:500])

        AuditLog.objects.create(
            actor=utente,
            azione='modifica' if request.method == 'POST' and sotto_azione else AZIONI[request.method],
            target_tipo=TIPI.get(chiave, chiave or 'altro'),
            target_id=target_id if isinstance(target_id, int) else None,
            target_repr=(nome or (f'#{target_id}' if target_id else ''))[:300],
            dettaglio=' · '.join(dettaglio),
        )


class SolaLetturaMiddleware:
    """Profili in sola lettura (es. guest): rifiuta ogni richiesta che modifica dati
    e i download di export. Sono consentiti solo login/logout e la lettura delle notifiche.
    Nelle risposte lette i dati personali vengono sostituiti (vedi anonimizza)."""

    CONSENTITI = re.compile(r'^/api/auth/|notifiche')
    EXPORT = re.compile(r'/report/excel/|/stats/export/')
    # SM (13/12/2026): oltre a login e notifiche può usare il proprio PIN, segnare come letti
    # gli avvisi, chiedere assistenza e registrare i download. Nient'altro che modifichi dati.
    # Dal 23/12/2026 l'SM può anche dare la valutazione GWU e chiederne lo sblocco.
    CONSENTITI_LETTURA = re.compile(r'^/api/auth/|notifiche|^/api/gwu/pin/|^/api/ehs/avvisi/|^/api/assistenza/'
                                    r'|^/api/users/audit/download/|^/api/gwu/valutazioni/\d+/(valuta|sblocco)/$')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        modo = self._sola_lettura(request) if path.startswith('/api/') and not path.startswith('/api/auth/') else None
        if not modo:
            return self.get_response(request)
        scrittura = request.method not in ('GET', 'HEAD', 'OPTIONS')
        if modo == 'lettura':
            # SM: vede e scarica tutto ciò che vede il P&C BP, ma non modifica nulla.
            if scrittura and not self.CONSENTITI_LETTURA.search(path):
                from django.http import JsonResponse
                return JsonResponse({'detail': 'Profilo SM in sola lettura: operazione non consentita.'}, status=403)
            return self.get_response(request)
        if not self.CONSENTITI.search(path) and (scrittura or self.EXPORT.search(path)):
            from django.http import JsonResponse
            messaggio = ('Stai visualizzando Kollegas come un altro profilo: sola lettura, nessuna modifica.'
                         if modo == 'visualizza' else 'Profilo in sola lettura: operazione non consentita.')
            return JsonResponse({'detail': messaggio}, status=403)
        response = self.get_response(request)
        if modo == 'visualizza':
            return response  # l'Admin vede i dati veri, solo senza poterli cambiare
        if 'json' in response.get('Content-Type', '') and not getattr(response, 'streaming', False):
            try:
                dati = anonimizza(json.loads(response.content), host='/api/host' in path)
            except ValueError:
                return response
            response.content = json.dumps(dati, ensure_ascii=False).encode('utf-8')
            response['Content-Length'] = str(len(response.content))
        return response

    @staticmethod
    def _sola_lettura(request):
        """None, 'ospite' (profilo in sola lettura: dati anonimizzati) o 'visualizza' (Admin che
        guarda come un'altra persona: dati veri, nessuna scrittura)."""
        from rest_framework_simplejwt.authentication import JWTAuthentication
        from .accesso import CLAIM_VISUALIZZA_COME
        autenticatore = JWTAuthentication()
        try:
            intestazione = autenticatore.get_header(request)
            grezzo = autenticatore.get_raw_token(intestazione) if intestazione else None
            if grezzo is None:
                return None
            token = autenticatore.get_validated_token(grezzo)
            if token.get(CLAIM_VISUALIZZA_COME):
                return 'visualizza'
            utente = autenticatore.get_user(token)
        except Exception:
            return None
        if utente.livello_accesso == 'storemgr':
            return 'lettura'
        return 'ospite' if utente.sola_lettura else None


class SolaVisioneEHSMiddleware:
    """HO nella sezione EHS: rifiuta ogni scrittura su /api/ehs/. Restano consentite solo
    le spunte personali di lettura di notifiche e avvisi, che non toccano i dati EHS."""

    CONSENTITI = re.compile(r'^/api/ehs/(notifiche-|avvisi/)')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        if (request.method in ('GET', 'HEAD', 'OPTIONS') or not path.startswith('/api/ehs/')
                or self.CONSENTITI.search(path) or not self._sola_visione(request)):
            return self.get_response(request)
        from django.http import JsonResponse
        from .accesso import MESSAGGIO_SOLA_VISIONE_EHS
        return JsonResponse({'detail': MESSAGGIO_SOLA_VISIONE_EHS}, status=403)

    @staticmethod
    def _sola_visione(request):
        from rest_framework_simplejwt.authentication import JWTAuthentication
        from .accesso import sola_visione_ehs
        try:
            esito = JWTAuthentication().authenticate(request)
        except Exception:
            return False
        return bool(esito and sola_visione_ehs(esito[0]))


# ── Anonimizzazione per i profili in sola lettura: ogni persona diventa "Rossi Mario" ──
COGNOME_FINTO, NOME_FINTO = 'Rossi', 'Mario'
NOME_COMPLETO_FINTO = f'{COGNOME_FINTO} {NOME_FINTO}'
CAMPI_NOME_COMPLETO = {
    'nome_completo', 'utente_nome', 'richiedente_nome', 'processed_by_nome', 'created_by_nome',
    'creata_da_nome', 'actor_nome', 'partecipante_nome', 'snap_partecipante_nome', 'snap_nome',
    'snap_nome_utente', 'snap_creato_da', 'docente_nome', 'contatto_negozio_nome', 'host_nome',
    'area_manager_retail', 'area_bp',
}
CAMPI_SVUOTATI = {'telefono', 'docente_telefono', 'contatto_negozio_telefono', 'codice_matricola',
                  'portale_password', 'foto'}
TIPI_AUDIT_PERSONA = {'utente', 'accesso', 'iscrizione', 'host', 'persona ehs', 'richiesta cancellazione',
                      'formazione ehs svolta'}
EMAIL = re.compile(r'[\w.+-]+@[\w-]+(\.[\w-]+)+')


def anonimizza(dato, host=False):
    if isinstance(dato, list):
        return [anonimizza(v, host) for v in dato]
    if isinstance(dato, str):
        return EMAIL.sub('•••', dato)
    if not isinstance(dato, dict):
        return dato
    out = {}
    for k, v in dato.items():
        if v in (None, ''):
            out[k] = v
        elif k in CAMPI_NOME_COMPLETO:
            out[k] = NOME_COMPLETO_FINTO
        elif k in CAMPI_SVUOTATI or 'email' in k:
            out[k] = None if k == 'foto' else ''
        elif k in ('cognome', 'user_cognome', 'utente_cognome'):
            out[k] = COGNOME_FINTO
        elif k in ('user_nome',) or (k == 'nome' and 'cognome' in dato):
            out[k] = NOME_FINTO
        elif k == 'descrizione' and host and 'posizione' in dato:
            out[k] = NOME_COMPLETO_FINTO
        elif k == 'target_repr' and str(dato.get('target_tipo', '')).lower() in TIPI_AUDIT_PERSONA:
            out[k] = NOME_COMPLETO_FINTO
        else:
            out[k] = anonimizza(v, host)
    return out


class PermissionsPolicyMiddleware:
    """Aggiunge l'header Permissions-Policy a ogni risposta."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.conf import settings
        response = self.get_response(request)
        valore = getattr(settings, 'PERMISSIONS_POLICY', '')
        if valore and 'Permissions-Policy' not in response:
            response['Permissions-Policy'] = valore
        return response
