from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from participants.models import Iscrizione
from stores.models import Store

from . import services
from .models import EHSCorso, EHSOffertaCorso, EHSPartecipante, EHSSessione
from .services import TransizioneNonValida

User = get_user_model()


def _prossima_mezzora(giorni):
    dt = timezone.now() + timedelta(days=giorni)
    return dt.replace(minute=0, second=0, microsecond=0)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', EHS_EMAIL_ATTIVE=True)
class EHSFlussiTest(TestCase):
    def setUp(self):
        self.negozio = Store.objects.create(nome='Firenze', comune='Firenze', provincia='FI', email_store='fi@store.it')
        self.altro_negozio = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', email_store='rm@store.it')
        self.store_user = User.objects.create_user(
            email='store@x.it', password='x', cognome='Store', nome='Fi', livello_accesso='store', store=self.negozio)
        self.admin_ehs = User.objects.create_user(
            email='adminehs@x.it', password='x', cognome='Admin', nome='EHS', livello_accesso='admin_ehs')
        self.f_rete = User.objects.create_user(
            email='rete@forn.it', password='x', cognome='A', nome='A', livello_accesso='fornitore',
            fornitore_ragione_sociale='Rete Srl')
        self.f_fuori = User.objects.create_user(
            email='fuori@forn.it', password='x', cognome='B', nome='B', livello_accesso='fornitore',
            fornitore_ragione_sociale='Fuori Srl')
        self.collaboratore = User.objects.create_user(
            email='collab@x.it', password='x', cognome='Rossi', nome='Mario', store=self.negozio)

        self.corso = EHSCorso.objects.create(codice='EHS0001', nome='Antincendio', durata_ore=4, scadenza_giorni=365)
        EHSOffertaCorso.objects.create(corso=self.corso, fornitore=self.f_rete, tutti_negozi=True)
        offerta_fuori = EHSOffertaCorso.objects.create(corso=self.corso, fornitore=self.f_fuori, tutti_negozi=False)
        offerta_fuori.negozi.set([self.altro_negozio])

    def _client(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def _crea(self, **kw):
        return services.crea_richiesta(self.store_user, self.corso, self.negozio, 'Ref', '', **kw)

    def _a_oggi(self, sessione, giorni=0):
        """Sposta la data dell'aula a oggi (+/- giorni) per poterla chiudere."""
        nuova = timezone.now() + timedelta(days=giorni)
        EHSSessione.objects.filter(pk=sessione.pk).update(data_confermata=nuova)
        sessione.refresh_from_db()
        if sessione.calendario_evento_id:
            from events.models import Evento
            Evento.objects.filter(pk=sessione.calendario_evento_id).update(data=timezone.localtime(nuova).date())
            sessione.calendario_evento.refresh_from_db()
        return sessione

    def _conferma(self, sessione, giorni=10, link=None):
        services.proponi_data(sessione, self.f_rete, _prossima_mezzora(giorni), 'Docente', '333', link_online=link,
                              partecipanti_min=3, partecipanti_max=10)
        services.rispondi_data(sessione, self.store_user, accetta=True)
        sessione.refresh_from_db()
        return sessione

    # --- dati per gli attestati (17/12/2026): obbligatori, cifrati, solo il fornitore, poi cancellati ---
    DATI = {'codice_fiscale': 'rssmra80a01h501u', 'data_nascita': '1980-01-01', 'luogo_nascita': 'Roma'}

    def _iscrivi_con_dati(self, sessione, dati):
        return self._client(self.store_user).post('/api/iscrizioni/', {
            'evento': sessione.calendario_evento_id, 'user': self.collaboratore.id, 'stato': 'iscritto',
            'dati_attestato': dati}, format='json')

    def test_dati_attestato_obbligatori_e_solo_fornitore(self):
        from .models import EHSDatiAttestato
        sessione = self._conferma(self._crea(), giorni=10)
        r = self._iscrivi_con_dati(sessione, {})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()['code'], 'dati_attestato')
        self.assertEqual(self._iscrivi_con_dati(sessione, {**self.DATI, 'codice_fiscale': 'RSSMRA80A01H501X'}).status_code, 400)
        self.assertEqual(self._iscrivi_con_dati(sessione, self.DATI).status_code, 201)
        # nel database sono cifrati
        self.assertNotIn('RSSMRA', EHSDatiAttestato.objects.get().dati)
        url = f'/api/ehs/sessioni/{sessione.id}/dati-attestato/'
        self.assertEqual(self._client(self.store_user).get(url).status_code, 403)
        # Admin EHS sì (17/12/2026), un altro fornitore no
        self.assertEqual(self._client(self.admin_ehs).get(url).json()['partecipanti'][0]['dati']['comune_nascita'], 'Roma')
        altro = User.objects.create_user(email='altro@forn.it', password='x', cognome='Al', nome='Tro', livello_accesso='fornitore')
        self.assertEqual(self._client(altro).get(url).status_code, 404)
        d = self._client(self.f_rete).get(url).json()
        self.assertEqual(d['partecipanti'][0]['dati']['codice_fiscale'], 'RSSMRA80A01H501U')
        # lo store sa solo che ci sono, senza i valori
        stato = self._client(self.store_user).get('/api/ehs/dati-attestato/', {'evento': sessione.calendario_evento_id}).json()
        self.assertEqual(stato, {'con_dati': [self.collaboratore.id], 'modalita': 'PRESENZA', 'tipo': 'PRESENZA'})

    def test_dati_attestato_cancellati_assenti_attestati_e_45_giorni(self):
        from .dati_attestato import pulizia_scaduti, salva
        from .models import EHSDatiAttestato
        sessione = self._conferma(self._crea(), giorni=10)
        self._iscrivi_con_dati(sessione, self.DATI)
        sessione = self._a_oggi(sessione)
        services.chiudi_aula(sessione, {}, None, self.f_rete)  # assente
        self.assertFalse(EHSDatiAttestato.objects.exists())
        # presente: restano fino agli attestati completati
        p = EHSPartecipante.objects.get(sessione=sessione)
        EHSPartecipante.objects.filter(pk=p.pk).update(presente=True)
        p.refresh_from_db()
        salva(p, {'codice_fiscale': 'RSSMRA80A01H501U', 'data_nascita': '1980-01-01', 'luogo_nascita': 'Roma'}, None)
        services.carica_documenti(sessione, self.f_rete, 'attestati',
                                  [SimpleUploadedFile('a.pdf', b'%PDF-1.4', content_type='application/pdf')])
        services.segna_sezione_completa(sessione, self.f_rete, 'attestati')
        self.assertFalse(EHSDatiAttestato.objects.exists())
        # rete di sicurezza: oltre 45 giorni dalla chiusura
        salva(p, {'codice_fiscale': 'RSSMRA80A01H501U', 'data_nascita': '1980-01-01', 'luogo_nascita': 'Roma'}, None)
        EHSSessione.objects.filter(pk=sessione.pk).update(data_chiusura=timezone.now() - timedelta(days=46))
        self.assertEqual(pulizia_scaduti(), 1)

    # --- 22/12/2026: dati per modalità, e-learning, tendina corsi, aule dell'Admin EHS ---

    def _aula_elearning(self, giorni=10):
        return services.crea_aula_fornitore(self.f_rete, self.corso, self.negozio, _prossima_mezzora(giorni),
                                            'Docente', '333', None, 20, modalita='ELEARNING')

    def test_dati_ricavati_dal_codice_fiscale(self):
        from .dati_attestato import carattere_controllo_ok, da_codice_fiscale, valida
        d = da_codice_fiscale('RSSMRA80A01H501U')
        self.assertEqual((d['sesso'], d['data_nascita'], d['comune_nascita'], d['provincia_nascita']),
                         ('M', '1980-01-01', 'Roma', 'RM'))
        # donna nata a Milano il 15/03/1992: giorno + 40
        base = 'BNCLRA92C55F205'
        cf = next(base + c for c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' if carattere_controllo_ok(base + c))
        d = da_codice_fiscale(cf)
        self.assertEqual((d['sesso'], d['data_nascita'], d['comune_nascita'], d['provincia_nascita']),
                         ('F', '1992-03-15', 'Milano', 'MI'))
        # nato all'estero: provincia EE, lo Stato va indicato a mano
        base = 'RSSMRA80A01Z404'
        cf = next(base + c for c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' if carattere_controllo_ok(base + c))
        self.assertEqual(valida({'codice_fiscale': cf})[1], "Indica il comune di nascita (per chi è nato all'estero, lo Stato).")
        dati, errore = valida({'codice_fiscale': cf, 'comune_nascita': 'Stati Uniti'})
        self.assertIsNone(errore)
        self.assertEqual((dati['comune_nascita'], dati['provincia_nascita']), ('Stati Uniti', 'EE'))
        # anteprima dall'overlay: nessun salvataggio e nessuna riga nel registro
        from users.models import AuditLog
        r = self._client(self.store_user).post('/api/ehs/codice-fiscale/', {'codice_fiscale': 'RSSMRA80A01H501U'}, format='json')
        self.assertEqual(r.json()['comune_nascita'], 'Roma')
        self.assertFalse(AuditLog.objects.filter(dettaglio__icontains='RSSMRA').exists())

    def test_export_presenza_ordine_colonne(self):
        sessione = self._conferma(self._crea(), giorni=10)
        self.assertEqual(self._iscrivi_con_dati(sessione, {'codice_fiscale': 'RSSMRA80A01H501U'}).status_code, 201)
        url = f'/api/ehs/sessioni/{sessione.id}/dati-attestato/'
        r = self._client(self.f_rete).get(url, {'formato': 'csv'})
        righe = r.content.decode('utf-8-sig').splitlines()
        self.assertEqual(righe[0], 'Società;Nome;Cognome;Sesso;Data di nascita;Comune di nascita;'
                                   'Sigla provincia di nascita;Codice fiscale;Ruolo')
        self.assertEqual(righe[1], 'PRIMARK;Mario;Rossi;M;01/01/1980;Roma;RM;RSSMRA80A01H501U;')
        r = self._client(self.f_rete).get(url, {'formato': 'xlsx'})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'PK'))
        self.assertEqual(self._client(self.store_user).get(url, {'formato': 'csv'}).status_code, 403)
        # i dati del 17/12 (solo luogo di nascita) escono comunque completi
        from .dati_attestato import salva
        salva(EHSPartecipante.objects.get(sessione=sessione), self.DATI | {'codice_fiscale': 'RSSMRA80A01H501U'}, None)
        righe = self._client(self.f_rete).get(url, {'formato': 'csv'}).content.decode('utf-8-sig').splitlines()
        self.assertEqual(righe[1], 'PRIMARK;Mario;Rossi;M;01/01/1980;Roma;RM;RSSMRA80A01H501U;')

    def test_elearning_dati_email_e_chiusura_60_giorni(self):
        sessione = self._aula_elearning()
        self.assertEqual(services.minimo_partecipanti(sessione), 0)
        r = self._iscrivi_con_dati(sessione, {'codice_fiscale': 'RSSMRA80A01H501U'})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self._iscrivi_con_dati(sessione, {'email': 'mario@kollegas.it'}).status_code, 400)
        self.assertEqual(self._iscrivi_con_dati(sessione, {'email': 'Mario.Rossi@Gmail.com'}).status_code, 201)
        righe = self._client(self.f_rete).get(f'/api/ehs/sessioni/{sessione.id}/dati-attestato/',
                                              {'formato': 'csv'}).content.decode('utf-8-sig').splitlines()
        self.assertEqual(righe, ['Nome;Cognome;Email;Mansione;Codice ATECO;Società',
                                 'Mario;Rossi;mario.rossi@gmail.com;;47.71.10;PRIMARK'])
        # chiusura: fino a 60 giorni dopo la data dell'aula
        sessione = self._a_oggi(sessione, giorni=-59)
        self.assertTrue(services.chiusura_consentita(sessione, self.f_rete))
        sessione = self._a_oggi(sessione, giorni=-61)
        self.assertFalse(services.chiusura_consentita(sessione, self.f_rete))
        # in presenza resta il giorno stesso o il giorno dopo
        EHSSessione.objects.filter(pk=sessione.pk).update(modalita='PRESENZA')
        sessione = self._a_oggi(sessione, giorni=-2)
        self.assertFalse(services.chiusura_consentita(sessione, self.f_rete))

    def test_tendina_corsi_negozio_solo_fornitori_principali(self):
        solo_altro = EHSCorso.objects.create(codice='EHS0002', nome='Carrelli', durata_ore=2)
        o = EHSOffertaCorso.objects.create(corso=solo_altro, fornitore=self.f_rete, tutti_negozi=False)
        o.negozi.set([self.altro_negozio])
        secondario = EHSCorso.objects.create(codice='EHS0003', nome='Preposti', durata_ore=2)
        EHSOffertaCorso.objects.create(corso=secondario, fornitore=self.f_fuori, tutti_negozi=True, secondario=True)
        nomi = [c['nome'] for c in self._client(self.store_user).get('/api/ehs/corsi/', {'richiedibili': 1}).json()]
        self.assertEqual(nomi, ['Antincendio'])
        # l'Admin EHS continua a vederli tutti
        nomi = [c['nome'] for c in self._client(self.admin_ehs).get('/api/ehs/corsi/', {'richiedibili': 1}).json()]
        self.assertEqual(sorted(nomi), ['Antincendio', 'Carrelli', 'Preposti'])

    def test_admin_ehs_crea_aula_per_il_fornitore(self):
        c = self._client(self.admin_ehs)
        self.assertEqual(c.get('/api/ehs/aula-fornitore/').status_code, 400)
        opzioni = c.get('/api/ehs/aula-fornitore/', {'fornitore': self.f_rete.id}).json()
        self.assertEqual(opzioni[0]['corso_nome'], 'Antincendio')
        corpo = {'fornitore': self.f_rete.id, 'corso': self.corso.id, 'negozio': self.negozio.id,
                 'data': _prossima_mezzora(10).isoformat(), 'docente_nome': 'Doc', 'docente_telefono': '333',
                 'partecipanti_min': 3, 'partecipanti_max': 10, 'modalita': 'PRESENZA'}
        r = c.post('/api/ehs/aula-fornitore/', corpo, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        sessione = EHSSessione.objects.get(pk=r.json()['id'])
        self.assertEqual((sessione.fornitore, sessione.creata_da, sessione.stato), (self.f_rete, self.admin_ehs, 'CONFERMATA'))
        self.assertEqual(self._client(self.store_user).post('/api/ehs/aula-fornitore/', corpo, format='json').status_code, 403)
        # aperta a tutti: un negozio diverso iscrive le sue persone
        store_rm = User.objects.create_user(email='rm@x.it', password='x', cognome='S', nome='Rm',
                                            livello_accesso='store', store=self.altro_negozio)
        persona_rm = User.objects.create_user(email='p@x.it', password='x', cognome='Verdi', nome='Anna', store=self.altro_negozio)
        r = self._client(store_rm).post('/api/iscrizioni/', {
            'evento': sessione.calendario_evento_id, 'user': persona_rm.id, 'stato': 'iscritto',
            'dati_attestato': {'codice_fiscale': 'RSSMRA80A01H501U'}}, format='json')
        self.assertEqual(r.status_code, 201, r.content)

    def test_area_vede_calendario_e_sessioni_senza_azioni(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        sessione = self._conferma(self._crea())
        area = User.objects.create_user(email='am@x.it', password='x', cognome='A', nome='M', livello_accesso='area')
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(area).access_token}')
        self.assertEqual([s['id'] for s in c.get('/api/ehs/sessioni/').json()], [sessione.id])
        self.assertEqual(c.get(f'/api/ehs/sessioni/{sessione.id}/').status_code, 200)
        self.assertTrue(any(e.get('ehs_sessione_id') == sessione.id for e in c.get('/api/ehs/calendario/').json()))
        self.assertEqual(c.patch(f'/api/ehs/sessioni/{sessione.id}/annulla/', {}, format='json').status_code, 403)
        self.assertEqual(c.post('/api/ehs/sessioni/', {'corso': self.corso.id}, format='json').status_code, 403)
        sessione.refresh_from_db()
        self.assertEqual(sessione.stato, 'CONFERMATA')

    # --- eliminazione definitiva ---

    def test_elimina_definitivamente_solo_admin_con_conferma(self):
        sessione = self._conferma(self._crea())
        evento_id = sessione.calendario_evento_id
        self.assertIsNotNone(evento_id)
        url = f'/api/ehs/sessioni/{sessione.id}/'
        self.assertEqual(self._client(self.store_user).delete(
            url, {'conferma': 'ELIMINA DEFINITIVAMENTE'}, format='json').status_code, 403)
        self.assertEqual(self._client(self.admin_ehs).delete(
            url, {'conferma': 'elimina'}, format='json').status_code, 400)
        self.assertEqual(self._client(self.admin_ehs).delete(
            url, {'conferma': 'ELIMINA DEFINITIVAMENTE'}, format='json').status_code, 204)
        self.assertFalse(EHSSessione.objects.filter(pk=sessione.id).exists())
        from events.models import Evento
        self.assertFalse(Evento.objects.filter(pk=evento_id).exists())

    def test_elimina_fornitore_definitivamente(self):
        url = f'/api/ehs/fornitori/{self.f_fuori.id}/'
        corpo = {'definitivo': True, 'conferma': 'ELIMINA DEFINITIVAMENTE'}
        self.assertEqual(self._client(self.store_user).delete(url, corpo, format='json').status_code, 403)
        self.assertEqual(self._client(self.admin_ehs).delete(
            url, {'definitivo': True, 'conferma': 'no'}, format='json').status_code, 400)
        # Con una formazione in corso il fornitore non si può cancellare.
        self._crea()
        r = self._client(self.admin_ehs).delete(f'/api/ehs/fornitori/{self.f_rete.id}/', corpo, format='json')
        self.assertEqual(r.status_code, 400)
        # il messaggio elenca quali formazioni bloccano
        self.assertEqual(len(r.json()['formazioni_in_corso']), 1)
        self.assertEqual(r.json()['formazioni_in_corso'][0]['corso'], 'Antincendio')
        self.assertIn('Antincendio — Firenze', r.json()['detail'])
        self.assertEqual(self._client(self.admin_ehs).delete(url, corpo, format='json').status_code, 204)
        self.assertFalse(User.objects.filter(pk=self.f_fuori.id).exists())

    # --- perimetro fornitori ---

    def test_fornitori_idonei_ed_eccezionali(self):
        self.assertEqual(list(services.fornitori_idonei(self.corso, self.negozio)), [self.f_rete])
        self.assertEqual(list(services.fornitori_eccezionali(self.corso, self.negozio)), [self.f_fuori])
        self.assertCountEqual(services.fornitori_idonei(self.corso, self.altro_negozio), [self.f_rete, self.f_fuori])

    def test_unico_idoneo_assegnato_in_automatico_con_email(self):
        with self.captureOnCommitCallbacks(execute=True):
            sessione = self._crea()
        self.assertEqual(sessione.fornitore, self.f_rete)
        self.assertEqual(sessione.stato, 'RICHIESTA_INVIATA')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['rete@forn.it'])

    def test_fornitore_fuori_perimetro_rifiutato_senza_eccezione(self):
        with self.assertRaises(TransizioneNonValida):
            self._crea(fornitore=self.f_fuori)

    # --- richiesta eccezionale ---

    def test_richiesta_eccezionale_approvata(self):
        sessione = self._crea(fornitore=self.f_fuori, eccezionale=True, motivazione_eccezione='Nessuna data')
        self.assertEqual(sessione.stato, 'IN_APPROVAZIONE')
        self.assertIsNone(sessione.fornitore)
        # Il fornitore richiesto non la vede finché non è approvata
        r = self._client(self.f_fuori).get('/api/ehs/sessioni/')
        self.assertEqual(r.json(), [])
        with self.assertRaises(TransizioneNonValida):
            services.decidi_eccezione(sessione, self.store_user, True)
        services.decidi_eccezione(sessione, self.admin_ehs, True)
        sessione.refresh_from_db()
        self.assertEqual(sessione.stato, 'RICHIESTA_INVIATA')
        self.assertEqual(sessione.fornitore, self.f_fuori)
        self.assertEqual(len(self._client(self.f_fuori).get('/api/ehs/sessioni/').json()), 1)

    def test_richiesta_eccezionale_rifiutata_richiede_motivo(self):
        sessione = self._crea(fornitore=self.f_fuori, eccezionale=True, motivazione_eccezione='x')
        with self.assertRaises(TransizioneNonValida):
            services.decidi_eccezione(sessione, self.admin_ehs, False, '')
        services.decidi_eccezione(sessione, self.admin_ehs, False, 'Budget')
        self.assertEqual(sessione.stato, 'RIFIUTATA')

    def test_storico_richieste_decise(self):
        from .models import EHSRichiestaInserimento
        admin = User.objects.create_user(email='admin@x.it', password='x', cognome='Ad', nome='Min',
                                         livello_accesso='admin')
        altro_ehs = User.objects.create_user(email='ehs2@x.it', password='x', cognome='Altro', nome='EHS',
                                             livello_accesso='admin_ehs')
        sessione = self._crea(fornitore=self.f_fuori, eccezionale=True, motivazione_eccezione='x')
        services.decidi_eccezione(sessione, self.admin_ehs, False, 'Budget')
        EHSRichiestaInserimento.objects.create(utente=self.collaboratore, corso=self.corso,
                                               data=timezone.localdate(), motivazione='svolta', stato='pending')
        richiesta = EHSRichiestaInserimento.objects.get()
        services.decidi_richiesta_inserimento(richiesta, altro_ehs, approva=True)

        tutte = self._client(admin).get('/api/ehs/storico-richieste/').json()
        self.assertEqual({(r['tipo'], r['esito'], r['deciso_da']) for r in tutte},
                         {('fornitore', 'rifiutata', 'Admin EHS'), ('inserimento', 'approvata', 'Altro EHS')})
        fornitore = next(r for r in tutte if r['tipo'] == 'fornitore')
        self.assertEqual((fornitore['negozio'], fornitore['corso'], fornitore['oggetto']),
                         ('Firenze', 'Antincendio', 'Fuori Srl'))

        sue = self._client(self.admin_ehs).get('/api/ehs/storico-richieste/').json()
        self.assertEqual([(r['tipo'], r['deciso_da']) for r in sue], [('fornitore', 'Admin EHS')])
        self.assertEqual(self._client(self.store_user).get('/api/ehs/storico-richieste/').status_code, 403)

    def test_non_disponibile_poi_eccezione(self):
        sessione = self._crea()
        services.dichiara_non_disponibile(sessione, self.f_rete, 'Agenda piena')
        self.assertEqual(sessione.stato, 'NON_DISPONIBILE')
        services.richiedi_eccezione(sessione, self.store_user, self.f_fuori, 'Fornitore di rete non disponibile')
        self.assertEqual(sessione.stato, 'IN_APPROVAZIONE')
        self.assertIsNone(sessione.fornitore)

    # --- online ---

    def test_online_richiede_link_e_lo_invia_allo_store(self):
        sessione = self._crea(modalita='ONLINE')
        with self.assertRaises(TransizioneNonValida):
            services.proponi_data(sessione, self.f_rete, _prossima_mezzora(10), 'Doc', '333', partecipanti_min=3, partecipanti_max=10)
        with self.captureOnCommitCallbacks(execute=True):
            sessione = self._conferma(sessione, link='https://teams.microsoft.com/l/abc')
        self.assertEqual(sessione.calendario_evento.ehs_luogo, 'Online')
        email_store = [m for m in mail.outbox if m.to == ['fi@store.it'] and 'confermata' in m.subject]
        self.assertTrue(email_store)
        self.assertIn('https://teams.microsoft.com/l/abc', email_store[0].body)

    def test_online_senza_minimo_partecipanti(self):
        sessione = self._crea(modalita='ONLINE')
        # online basta il massimo
        services.proponi_data(sessione, self.f_rete, _prossima_mezzora(3), 'Doc', '333',
                              link_online='https://teams.microsoft.com/l/x', partecipanti_max=10, modalita='ONLINE')
        services.rispondi_data(sessione, self.store_user, accetta=True)
        sessione.refresh_from_db()
        self.assertEqual((sessione.partecipanti_min, services.minimo_partecipanti(sessione)), (None, 0))
        # nessun iscritto, a 3 giorni dalla data: nessun avviso e nessun annullamento
        self.assertEqual(services.controlla_minimo_partecipanti(), (0, 0))
        self.assertEqual(services.controlla_minimo_partecipanti(timezone.now() + timedelta(days=1)), (0, 0))
        sessione.refresh_from_db()
        self.assertEqual(sessione.stato, 'CONFERMATA')
        r = self._client(self.admin_ehs).get(f'/api/ehs/sessioni/{sessione.id}/').json()
        self.assertEqual((r['minimo_effettivo'], r['sotto_minimo']), (0, False))
        # in presenza il minimo resta obbligatorio
        altra = self._crea()
        with self.assertRaises(TransizioneNonValida):
            services.proponi_data(altra, self.f_rete, _prossima_mezzora(10), 'Doc', '333', partecipanti_max=10)

    def test_evento_calendario_in_ora_locale(self):
        sessione = self._conferma(self._crea())
        locale = timezone.localtime(sessione.data_confermata)
        self.assertEqual(sessione.calendario_evento.ora_inizio, locale.time())

    # --- regola dei 7 giorni ---

    def test_cancellazione_bloccata_negli_ultimi_7_giorni(self):
        sessione = self._conferma(self._crea(), giorni=3)
        Iscrizione.objects.create(evento=sessione.calendario_evento, user=self.collaboratore, stato='iscritto')
        p = EHSPartecipante.objects.get(sessione=sessione)
        for utente in (self.store_user, self.f_rete):
            with self.assertRaises(TransizioneNonValida):
                services.rimuovi_partecipante(sessione, p, utente)
            with self.assertRaises(TransizioneNonValida):
                services.annulla_sessione(sessione, utente)
        # l'EHS Admin può sempre
        services.rimuovi_partecipante(sessione, p, self.admin_ehs)
        self.assertFalse(EHSPartecipante.objects.filter(pk=p.pk).exists())
        self.assertFalse(Iscrizione.objects.filter(evento=sessione.calendario_evento).exists())

    def test_cancellazione_consentita_oltre_7_giorni(self):
        sessione = self._conferma(self._crea(), giorni=10)
        Iscrizione.objects.create(evento=sessione.calendario_evento, user=self.collaboratore, stato='iscritto')
        p = EHSPartecipante.objects.get(sessione=sessione)
        url = f'/api/ehs/sessioni/{sessione.id}/partecipanti/{p.id}/'
        # il fornitore non toglie persone (02/12/2026): le iscrizioni le gestisce lo store
        self.assertEqual(self._client(self.f_rete).delete(url).status_code, 403)
        r = self._client(self.store_user).delete(url)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['partecipanti'], [])
        services.annulla_sessione(sessione, self.store_user)
        self.assertEqual(sessione.stato, 'ANNULLATA')

    def test_annullamento_aula_5_giorni_lavorativi(self):
        """17/12/2026: aula e iscritti si cancellano fino a 5 giorni lavorativi prima."""
        sessione = self._conferma(self._crea(), giorni=4)  # 4 giorni di calendario: meno di 5 lavorativi
        Iscrizione.objects.create(evento=sessione.calendario_evento, user=self.collaboratore, stato='iscritto')
        self.assertFalse(services.cancellazione_consentita(sessione, self.store_user))
        self.assertFalse(services.annullamento_aula_consentito(sessione, self.store_user))
        with self.assertRaises(TransizioneNonValida):
            services.annulla_sessione(sessione, self.f_rete)
        self.assertTrue(services.annullamento_aula_consentito(sessione, self.admin_ehs))
        limite = services.ultimo_giorno_annullamento(sessione)
        self.assertLess(limite.weekday(), 5)
        giorno = timezone.localtime(sessione.data_confermata).date()
        lavorativi = sum(1 for i in range(1, (giorno - limite).days + 1)
                         if (limite + timedelta(days=i - 1)).weekday() < 5)
        self.assertEqual(lavorativi, 5)

    def test_store_cancellazione_iscrizione_standard_ehs_soglia_7(self):
        sessione = self._conferma(self._crea(), giorni=10)
        isc = Iscrizione.objects.create(evento=sessione.calendario_evento, user=self.collaboratore, stato='iscritto')
        r = self._client(self.store_user).delete(f'/api/iscrizioni/{isc.id}/')
        self.assertEqual(r.status_code, 204)

    # --- chiusura aula (solo presenze), documenti Presenze/Attestati entro 45 giorni ---

    def test_chiusura_solo_presenze_poi_documenti_per_sezione(self):
        sessione = self._conferma(self._crea(), giorni=10)
        Iscrizione.objects.create(evento=sessione.calendario_evento, user=self.collaboratore, stato='iscritto')
        p = EHSPartecipante.objects.get(sessione=sessione)
        self._a_oggi(sessione)
        c = self._client(self.f_rete)
        r = c.post(f'/api/ehs/sessioni/{sessione.id}/chiudi-aula/',
                   {f'presente_{p.id}': 'false', f'motivo_{p.id}': 'ferie'}, format='multipart')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['stato'], 'COMPLETATA')
        p.refresh_from_db()
        self.assertEqual(p.assente_motivo, '')  # il motivo dell'assenza non lo indica il fornitore
        self.assertEqual(r.json()['documenti'], [])
        self.assertIsNotNone(r.json()['scadenza_caricamento'])

        # La V non diventa verde senza documenti
        r = c.patch(f'/api/ehs/sessioni/{sessione.id}/sezione-completa/', {'tipo': 'presenze'}, format='json')
        self.assertEqual(r.status_code, 403)

        r = c.post(f'/api/ehs/sessioni/{sessione.id}/documenti/', {
            'tipo': 'presenze',
            'files': [SimpleUploadedFile('registro.pdf', b'%PDF-1', content_type='application/pdf'),
                      SimpleUploadedFile('foto.jpg', b'jpg', content_type='image/jpeg')],
        }, format='multipart')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['documenti_conteggio'], {'presenze': 2, 'attestati': 0})
        # rimozione di un file caricato per errore
        doc_id = r.json()['documenti'][1]['id']
        r = c.delete(f'/api/ehs/sessioni/{sessione.id}/documenti/{doc_id}/')
        self.assertEqual(r.json()['documenti_conteggio']['presenze'], 1)

        r = c.patch(f'/api/ehs/sessioni/{sessione.id}/sezione-completa/', {'tipo': 'presenze'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertIsNotNone(r.json()['presenze_caricate_il'])
        self.assertIsNone(r.json()['attestati_caricati_il'])
        # sezione completa: niente più caricamenti
        r = c.post(f'/api/ehs/sessioni/{sessione.id}/documenti/', {
            'tipo': 'presenze', 'files': [SimpleUploadedFile('x.pdf', b'x')]}, format='multipart')
        self.assertEqual(r.status_code, 403)

        r = c.post(f'/api/ehs/sessioni/{sessione.id}/documenti/', {
            'tipo': 'attestati', 'files': [SimpleUploadedFile('att.pdf', b'x')]}, format='multipart')
        self.assertEqual(r.status_code, 200)
        r = c.patch(f'/api/ehs/sessioni/{sessione.id}/sezione-completa/', {'tipo': 'attestati'}, format='json')
        self.assertIsNotNone(r.json()['attestati_caricati_il'])

        registri = self._client(self.store_user).get('/api/ehs/registri/').json()
        self.assertEqual(sorted(d['tipo'] for d in registri[0]['documenti']), ['attestati', 'presenze'])
        # lo store non può caricare
        r = self._client(self.store_user).post(f'/api/ehs/sessioni/{sessione.id}/documenti/', {
            'tipo': 'attestati', 'files': [SimpleUploadedFile('y.pdf', b'x')]}, format='multipart')
        self.assertEqual(r.status_code, 403)
        for d in sessione.documenti.all():
            d.file.delete(save=False)

    def test_stats_ehs_separate_dalle_stats_generali(self):
        sessione = self._a_oggi(self._conferma(self._crea()))
        Iscrizione.objects.create(evento=sessione.calendario_evento, user=self.collaboratore, stato='iscritto')
        p = EHSPartecipante.objects.get(sessione=sessione)
        services.chiudi_aula(sessione, {p.id: True}, None, self.f_rete)
        self._crea()  # una richiesta ancora aperta conta tra le aule, non nelle ore
        self.assertEqual(self._client(self.store_user).get('/api/ehs/stats/').status_code, 403)
        dati = self._client(self.admin_ehs).get('/api/ehs/stats/').json()
        self.assertEqual(dati['aule_totali'], 2)
        self.assertEqual((dati['totale']['aule'], dati['totale']['presenti'], dati['totale']['ore_erogate']),
                         (1, 1, float(sessione.durata_ore)))
        self.assertEqual(dati['per_corso'][0]['nome'], 'Antincendio')
        self.assertEqual(dati['registro'][0]['aula'], 1)
        r = self._client(self.admin_ehs).get('/api/ehs/stats/export/')
        self.assertEqual(r.status_code, 200)
        # Admin EHS non vede più le Stats generali, e lì le aule EHS non si sommano
        self.assertEqual(self._client(self.admin_ehs).get('/api/stats/').status_code, 403)
        admin = User.objects.create_user(email='adm-st@x.it', password='x', cognome='A', nome='A', livello_accesso='admin')
        nomi = [r['attivita_nome'] for r in self._client(admin).get('/api/stats/').json()['per_attivita']]
        self.assertNotIn('Antincendio', nomi)

    def test_calendario_ehs_presenze_complete(self):
        sessione = self._a_oggi(self._conferma(self._crea()))
        Iscrizione.objects.create(evento=sessione.calendario_evento, user=self.collaboratore, stato='iscritto')
        p = EHSPartecipante.objects.get(sessione=sessione)
        oggi = timezone.localdate()
        stato = lambda u: next(e for e in self._client(u).get(
            '/api/ehs/calendario/', {'anno': oggi.year, 'mese': oggi.month}).json()
            if e['id'] == sessione.calendario_evento_id).get('presenze_complete')
        self.assertFalse(stato(self.admin_ehs))
        services.chiudi_aula(sessione, {p.id: True}, None, self.f_rete)
        self.assertTrue(stato(self.admin_ehs))
        self.assertTrue(stato(self.f_rete))  # il fornitore dell'aula lo vede
        self.assertIsNone(stato(self.f_fuori))  # per gli altri fornitori l'aula è solo "Occupato"

    def test_archivio_mensile_zip_e_svuota(self):
        import io
        import zipfile
        from archivio.models import FileArchiviato
        sessione = self._a_oggi(self._conferma(self._crea(), giorni=10))
        services.chiudi_aula(sessione, {}, None, self.f_rete)
        services.carica_documenti(sessione, self.f_rete, 'presenze', [SimpleUploadedFile('Registro.pdf', b'%PDF-reg')])
        services.carica_documenti(sessione, self.f_rete, 'attestati', [SimpleUploadedFile('Att.pdf', b'%PDF-att')])
        services.segna_sezione_completa(sessione, self.f_rete, 'presenze')  # attestati ancora aperta
        url = '/api/ehs/archivio-documenti/'
        self.assertEqual(self._client(self.f_rete).get(url).status_code, 403)
        self.assertEqual(self._client(self.store_user).get(url).status_code, 403)
        c = self._client(self.admin_ehs)
        stato = c.get(url).json()
        self.assertEqual((stato['da_archiviare'], stato['in_sezioni_aperte']), (1, 1))

        esp = c.post(url).json()
        self.assertEqual(esp['numero_file'], 1)
        self.assertEqual(c.post(url).json()['id'], esp['id'])  # una alla volta
        # svuotare prima di scaricare non è ammesso
        self.assertEqual(c.post(f'{url}{esp["id"]}/svuota/', {'conferma': 'SVUOTA'}, format='json').status_code, 400)

        r = c.get(f'{url}{esp["id"]}/zip/')
        self.assertEqual(r.status_code, 200)
        z = zipfile.ZipFile(io.BytesIO(b''.join(r.streaming_content)))
        nomi = z.namelist()
        self.assertEqual(len(nomi), 1)
        self.assertTrue(nomi[0].startswith('Firenze/Antincendio/'), nomi)
        self.assertTrue(nomi[0].endswith('/Presenze/Registro.pdf'), nomi)
        self.assertEqual(z.read(nomi[0]), b'%PDF-reg')

        # un documento caricato dopo lo scarico non viene toccato dallo svuotamento
        services.segna_sezione_completa(sessione, self.f_rete, 'attestati')
        self.assertEqual(c.post(f'{url}{esp["id"]}/svuota/', {'conferma': 'no'}, format='json').status_code, 400)
        r = c.post(f'{url}{esp["id"]}/svuota/', {'conferma': 'SVUOTA'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(FileArchiviato.objects.exclude(nome__startswith='guida/').count(), 1)  # resta solo l'attestato (gli screenshot della guida a parte)
        docs = {d['tipo']: d for d in c.get(f'/api/ehs/sessioni/{sessione.id}/').json()['documenti']}
        self.assertIsNotNone(docs['presenze']['archiviato_il'])
        self.assertFalse(docs['presenze']['disponibile'])
        self.assertTrue(docs['attestati']['disponibile'])
        # i Registri sanno quali documenti sono in archivio (in pagina: ARK)
        reg = next(x for x in c.get('/api/ehs/registri/').json() if x['id'] == sessione.id)
        self.assertEqual({d['tipo']: d['archiviato_il'] is not None for d in reg['documenti']},
                         {'presenze': True, 'attestati': False})
        r = c.get(f'/api/ehs/registri/{sessione.id}/file/{docs["presenze"]["id"]}/')
        self.assertEqual(r.status_code, 410)
        self.assertIn('archiviato', r.json()['detail'])
        stato = c.get(url).json()
        self.assertEqual((stato['da_archiviare'], len(stato['storico'])), (1, 1))
        self.assertIsNone(stato['esportazione_aperta'])

    def test_solo_admin_cancella_documento_dai_registri_e_riapre_sezione(self):
        admin = User.objects.create_user(email='adm2@x.it', password='x', cognome='A', nome='A', livello_accesso='admin')
        sessione = self._a_oggi(self._conferma(self._crea(), giorni=10))
        services.chiudi_aula(sessione, {}, None, self.f_rete)
        services.carica_documenti(sessione, self.f_rete, 'presenze', [SimpleUploadedFile('r.pdf', b'%PDF')])
        services.segna_sezione_completa(sessione, self.f_rete, 'presenze')
        doc = sessione.documenti.get()
        url = f'/api/ehs/registri/{sessione.id}/file/{doc.id}/'
        for u in (self.admin_ehs, self.f_rete, self.store_user):
            self.assertEqual(self._client(u).delete(url).status_code, 403)
        self.assertEqual(self._client(admin).delete(url).status_code, 204)
        sessione.refresh_from_db()
        self.assertFalse(sessione.documenti.exists())
        self.assertIsNone(sessione.presenze_caricate_il)
        # il fornitore può ricaricare
        services.carica_documenti(sessione, self.f_rete, 'presenze', [SimpleUploadedFile('nuovo.pdf', b'%PDF2')])
        self.assertEqual(sessione.documenti.count(), 1)

    def test_ricerca_persone_per_cognome(self):
        self.collaboratore.livello_accesso = 'base'
        self.collaboratore.save()
        r = self._client(self.admin_ehs).get('/api/ehs/persone/', {'q': 'ross'})
        self.assertEqual([p['id'] for p in r.json()], [self.collaboratore.id])
        self.assertEqual(r.json()[0]['store_nome'], 'Firenze')
        self.assertEqual(self._client(self.admin_ehs).get('/api/ehs/persone/', {'q': 'rossi mario'}).json()[0]['id'],
                         self.collaboratore.id)
        self.assertEqual(self._client(self.f_rete).get('/api/ehs/persone/', {'q': 'ross'}).json(), [])

    def test_admin_ehs_riapre_sezione_completa(self):
        sessione = self._a_oggi(self._conferma(self._crea(), giorni=10))
        services.chiudi_aula(sessione, {}, None, self.f_rete)
        services.carica_documenti(sessione, self.f_rete, 'presenze', [SimpleUploadedFile('r.pdf', b'%PDF')])
        services.segna_sezione_completa(sessione, self.f_rete, 'presenze')
        url = f'/api/ehs/sessioni/{sessione.id}/riapri-sezione/'
        self.assertEqual(self._client(self.f_rete).patch(url, {'tipo': 'presenze'}, format='json').status_code, 403)
        r = self._client(self.admin_ehs).patch(url, {'tipo': 'presenze'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNone(r.json()['presenze_caricate_il'])
        self.assertTrue(r.json()['documenti'][0]['disponibile'])
        # file del documento leggibile dall'endpoint autenticato
        doc_id = r.json()['documenti'][0]['id']
        r = self._client(self.admin_ehs).get(f'/api/ehs/registri/{sessione.id}/file/{doc_id}/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b''.join(r.streaming_content), b'%PDF')
        # contenuto perso (vecchio file su disco): 410 e disponibile=False
        from archivio.models import FileArchiviato
        FileArchiviato.objects.all().delete()
        r = self._client(self.admin_ehs).get(f'/api/ehs/registri/{sessione.id}/file/{doc_id}/')
        self.assertEqual(r.status_code, 410)
        r = self._client(self.admin_ehs).get(f'/api/ehs/sessioni/{sessione.id}/')
        self.assertFalse(r.json()['documenti'][0]['disponibile'])

    def test_caricamento_documenti_entro_45_giorni(self):
        sessione = self._a_oggi(self._conferma(self._crea(), giorni=10))
        services.chiudi_aula(sessione, {}, None, self.f_rete)
        EHSSessione.objects.filter(pk=sessione.pk).update(data_chiusura=timezone.now() - timedelta(days=46))
        sessione.refresh_from_db()
        with self.assertRaises(TransizioneNonValida):
            services.carica_documenti(sessione, self.f_rete, 'presenze', [SimpleUploadedFile('r.pdf', b'x')])
        # entro i 45 giorni sì; attestati completabili senza file se nessuno era presente
        EHSSessione.objects.filter(pk=sessione.pk).update(data_chiusura=timezone.now() - timedelta(days=44))
        sessione.refresh_from_db()
        services.segna_sezione_completa(sessione, self.f_rete, 'attestati')
        self.assertIsNotNone(sessione.attestati_caricati_il)

    # --- aula creata dal fornitore ---

    def test_fornitore_crea_aula_subito_confermata(self):
        c = self._client(self.f_rete)
        opzioni = c.get('/api/ehs/aula-fornitore/').json()
        self.assertEqual([o['corso_id'] for o in opzioni], [self.corso.id])
        self.assertIn(self.negozio.id, [n['id'] for n in opzioni[0]['negozi']])
        dati = {
            'corso': self.corso.id, 'negozio': self.negozio.id, 'data': _prossima_mezzora(8).isoformat(),
            'docente_nome': 'Doc', 'docente_telefono': '333', 'partecipanti_min': 3, 'partecipanti_max': 12,
            'modalita': 'PRESENZA',
        }
        r = c.post('/api/ehs/aula-fornitore/', dati, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        sessione = EHSSessione.objects.get(pk=r.json()['id'])
        self.assertEqual((sessione.stato, sessione.fornitore, sessione.creata_da), ('CONFERMATA', self.f_rete, self.f_rete))
        self.assertIsNotNone(sessione.calendario_evento)
        self.assertEqual(sessione.calendario_evento.max_partecipanti, 12)
        self.assertTrue(r.json()['creata_dal_fornitore'])
        # visibile allo store, che iscrive come sempre
        self.assertIn(sessione.id, [s['id'] for s in self._client(self.store_user).get('/api/ehs/sessioni/').json()])
        # fuori perimetro: il fornitore 'fuori' non serve Firenze
        r = self._client(self.f_fuori).post('/api/ehs/aula-fornitore/', dati, format='json')
        self.assertEqual(r.status_code, 400)
        # store e admin non usano questo canale
        self.assertEqual(self._client(self.store_user).post('/api/ehs/aula-fornitore/', dati, format='json').status_code, 403)
        # data passata rifiutata
        r = c.post('/api/ehs/aula-fornitore/', {**dati, 'data': _prossima_mezzora(-1).isoformat()}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_calendario_fornitore_vede_solo_occupato_altrui(self):
        sessione = self._conferma(self._crea(), giorni=10)
        mese = timezone.localtime(sessione.data_confermata)
        params = {'anno': mese.year, 'mese': mese.month}
        mio = self._client(self.f_rete).get('/api/ehs/calendario/', params).json()
        self.assertEqual(mio[0]['ehs_corso_nome'], 'Antincendio')
        altrui = self._client(self.f_fuori).get('/api/ehs/calendario/', params).json()
        self.assertEqual(altrui[0]['attivita_nome'], 'Occupato')
        self.assertEqual(altrui[0]['location_display'], 'Firenze')
        self.assertTrue(altrui[0]['occupato'])
        self.assertIsNone(altrui[0]['ehs_sessione_id'])

    # --- scadenze ---

    def test_scadenze_45_giorni_solo_ultima_formazione(self):
        from .models import EHSFormazione
        oggi = timezone.now().date()
        # Corso con validità 365 giorni: fatto 345 giorni fa, scade tra 20.
        EHSFormazione.objects.create(utente=self.collaboratore, corso=self.corso,
                                     data=oggi - timedelta(days=345), fonte='import')
        sessione = self._conferma(self._crea(), giorni=10)
        EHSPartecipante.objects.create(sessione=sessione, utente=self.collaboratore)
        r = self._client(self.store_user).get('/api/ehs/scadenze/').json()
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]['giorni_mancanti'], 20)
        self.assertTrue(r[0]['rinnovo_pianificato'])
        # Un rinnovo con scadenza lontana fa sparire l'alert
        EHSFormazione.objects.create(utente=self.collaboratore, corso=self.corso,
                                     data=oggi - timedelta(days=65), fonte='manuale')
        self.assertEqual(self._client(self.store_user).get('/api/ehs/scadenze/').json(), [])

    def test_automatismi_giornalieri_senza_popup_scadenza(self):
        from .models import EHSConfigurazione, EHSFormazione, EHSNotificaScadenza
        oggi = timezone.now().date()
        EHSFormazione.objects.create(utente=self.collaboratore, corso=self.corso,
                                     data=oggi - timedelta(days=345), fonte='import')
        EHSConfigurazione.objects.update_or_create(pk=1, defaults={'ultimo_controllo_giornaliero': None})
        self.assertEqual(services.esegui_automatismi_giornalieri(), 0)
        self.assertIsNone(services.esegui_automatismi_giornalieri())  # stesso giorno: non riparte
        self.assertEqual(EHSNotificaScadenza.objects.count(), 0)

    # --- gestione corsi con offerte ---

    def test_crea_corso_con_offerte(self):
        c = self._client(self.admin_ehs)
        r = c.post('/api/ehs/corsi/', {
            'nome': 'Primo soccorso', 'durata_ore': '8',
            'offerte': [{'fornitore': self.f_rete.id, 'tutti_negozi': False, 'negozi': [self.negozio.id]}],
        }, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['offerte'][0]['negozi'], [self.negozio.id])
        # Senza fornitori il corso si crea, ma non è richiedibile.
        r = c.post('/api/ehs/corsi/', {'nome': 'Senza', 'durata_ore': '0.25', 'offerte': []}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        richiedibili = [x['nome'] for x in c.get('/api/ehs/corsi/', {'richiedibili': 1}).json()]
        self.assertIn('Primo soccorso', richiedibili)
        self.assertNotIn('Senza', richiedibili)
        r = c.post('/api/ehs/corsi/', {
            'nome': 'Vuoto', 'durata_ore': '1',
            'offerte': [{'fornitore': self.f_rete.id, 'tutti_negozi': False, 'negozi': []}],
        }, format='json')
        self.assertEqual(r.status_code, 400)

    # --- finestra di chiusura aula e interventi Admin / Admin EHS ---

    def test_fornitore_chiude_il_giorno_e_il_giorno_dopo_non_prima_ne_oltre(self):
        for giorni, ok in ((1, False), (-2, False), (-1, True)):
            sessione = self._a_oggi(self._conferma(self._crea()), giorni)
            self.assertEqual(services.chiusura_consentita(sessione, self.f_rete), ok, giorni)
            if not ok:
                with self.assertRaises(TransizioneNonValida):
                    services.chiudi_aula(sessione, {}, None, self.f_rete)
        self.assertEqual(sessione.stato, 'CONFERMATA')
        services.chiudi_aula(sessione, {}, None, self.f_rete)
        self.assertEqual(sessione.stato, 'COMPLETATA')

    def test_admin_ehs_chiude_in_qualunque_giorno(self):
        sessione = self._a_oggi(self._conferma(self._crea()), -20)
        r = self._client(self.admin_ehs).get(f'/api/ehs/sessioni/{sessione.id}/')
        self.assertTrue(r.json()['chiusura_consentita'])
        r = self._client(self.f_rete).get(f'/api/ehs/sessioni/{sessione.id}/')
        self.assertFalse(r.json()['chiusura_consentita'])
        services.chiudi_aula(sessione, {}, None, self.admin_ehs)
        self.assertEqual(sessione.stato, 'COMPLETATA')

    def test_admin_ehs_aggiunge_partecipante_e_modifica_presenze_dopo_chiusura(self):
        from .models import EHSFormazione
        sessione = self._a_oggi(self._conferma(self._crea()), -20)
        services.chiudi_aula(sessione, {}, None, self.admin_ehs)
        evento = sessione.calendario_evento
        # aula chiusa da oltre 7 giorni: lo store non aggiunge, l'Admin EHS sì
        corpo = {'evento': evento.id, 'user': self.collaboratore.id, 'stato': 'iscritto', 'dati_attestato': {'codice_fiscale': 'RSSMRA80A01H501U', 'data_nascita': '1980-01-01', 'luogo_nascita': 'Roma'}}
        self.assertEqual(self._client(self.store_user).post('/api/iscrizioni/', corpo, format='json').status_code, 403)
        r = self._client(self.admin_ehs).post('/api/iscrizioni/', corpo, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        p = EHSPartecipante.objects.get(sessione=sessione, utente=self.collaboratore)

        url = f'/api/ehs/sessioni/{sessione.id}/modifica-presenze/'
        self.assertEqual(self._client(self.f_rete).post(url, {f'presente_{p.id}': 'true'}).status_code, 403)
        r = self._client(self.admin_ehs).post(url, {f'presente_{p.id}': 'true'})
        self.assertEqual(r.status_code, 200, r.content)
        f = EHSFormazione.objects.get(utente=self.collaboratore)
        self.assertEqual(f.data, timezone.localtime(sessione.data_confermata).date())
        self.assertEqual(Iscrizione.objects.get(evento=evento, user=self.collaboratore).stato, 'partecipato')

        # tolta la presenza, sparisce dal registro
        self._client(self.admin_ehs).post(url, {f'presente_{p.id}': 'false', f'motivo_{p.id}': 'Malattia'})
        self.assertFalse(EHSFormazione.objects.filter(utente=self.collaboratore).exists())
        p.refresh_from_db()
        self.assertEqual((p.presente, p.assente_motivo), (False, 'Malattia'))

        # rimozione del partecipante da aula completata
        self._client(self.admin_ehs).post(url, {f'presente_{p.id}': 'true'})
        r = self._client(self.admin_ehs).delete(f'/api/ehs/sessioni/{sessione.id}/partecipanti/{p.id}/')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(EHSPartecipante.objects.filter(pk=p.pk).exists())
        self.assertFalse(EHSFormazione.objects.filter(utente=self.collaboratore).exists())

    def test_admin_ehs_supera_posti_massimi(self):
        sessione = self._conferma(self._crea())
        EHSSessione.objects.filter(pk=sessione.pk).update(partecipanti_max=1)
        sessione.refresh_from_db()
        services.verifica_iscrizione(sessione.calendario_evento, self.collaboratore)
        EHSPartecipante.objects.create(sessione=sessione, utente=self.store_user)
        with self.assertRaises(TransizioneNonValida):
            services.verifica_iscrizione(sessione.calendario_evento, self.collaboratore, operatore=self.store_user)
        services.verifica_iscrizione(sessione.calendario_evento, self.collaboratore, operatore=self.admin_ehs)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', EHS_EMAIL_ATTIVE=False)
class EHSEmailBloccateTest(TestCase):
    def test_nessuna_email_con_interruttore_spento(self):
        negozio = Store.objects.create(nome='Fi', comune='Fi', provincia='FI', email_store='fi@s.it')
        store_user = User.objects.create_user(email='s@x.it', password='x', cognome='S', nome='S',
                                              livello_accesso='store', store=negozio)
        f = User.objects.create_user(email='f@x.it', password='x', cognome='F', nome='F', livello_accesso='fornitore')
        corso = EHSCorso.objects.create(codice='EHS0002', nome='C', durata_ore=2)
        EHSOffertaCorso.objects.create(corso=corso, fornitore=f)
        with self.captureOnCommitCallbacks(execute=True):
            sessione = services.crea_richiesta(store_user, corso, negozio, 'Ref', '')
            services.dichiara_non_disponibile(sessione, f)
        self.assertEqual(mail.outbox, [])


class EHSFormazioneObbligatoriaTest(TestCase):
    def setUp(self):
        from users.models import Role
        from .models import EHSMansione
        self.negozio = Store.objects.create(nome='Caserta', comune='Caserta', provincia='CE', email_store='ce@store.it')
        self.altro = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', email_store='rm2@store.it')
        self.tm = Role.objects.get_or_create(nome='Team Manager')[0]
        self.ra = Role.objects.get_or_create(nome='Retail Assistant')[0]
        self.store_user = User.objects.create_user(
            email='st@x.it', password='x', cognome='Store', nome='Ce', livello_accesso='store', store=self.negozio)
        self.area = User.objects.create_user(email='area@x.it', password='x', cognome='A', nome='A', livello_accesso='area')
        self.admin_ehs = User.objects.create_user(
            email='ae@x.it', password='x', cognome='E', nome='E', livello_accesso='admin_ehs')
        self.tm_user = User.objects.create_user(
            email='tm@x.it', password='x', cognome='Bianchi', nome='Anna', store=self.negozio, ruolo=self.tm)
        self.ra_user = User.objects.create_user(
            email='ra@x.it', password='x', cognome='Verdi', nome='Luca', store=self.negozio, ruolo=self.ra)
        self.altro_user = User.objects.create_user(
            email='ro@x.it', password='x', cognome='Neri', nome='Sara', store=self.altro, ruolo=self.tm)
        self.corso = EHSCorso.objects.create(codice='PREP', nome='Preposti test', durata_ore=12, scadenza_giorni=730)
        self.mansione = EHSMansione.objects.create(nome='Stockroom test')

    def _client(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def test_inserimento_manuale_store_con_approvazione(self):
        from .models import EHSFormazione
        store, ehs = self._client(self.store_user), self._client(self.admin_ehs)
        ieri = (timezone.now().date() - timedelta(days=1)).isoformat()
        dati = {'utente': self.tm_user.id, 'corso': self.corso.id, 'data': ieri, 'motivazione': 'Aula esterna'}
        # Motivazione obbligatoria, niente date future, solo persone del proprio negozio.
        self.assertEqual(store.post('/api/ehs/richieste-inserimento/', {**dati, 'motivazione': ' '}, format='json').status_code, 400)
        domani = (timezone.now().date() + timedelta(days=1)).isoformat()
        self.assertEqual(store.post('/api/ehs/richieste-inserimento/', {**dati, 'data': domani}, format='json').status_code, 400)
        self.assertEqual(store.post('/api/ehs/richieste-inserimento/', {**dati, 'utente': self.altro_user.id},
                                    format='json').status_code, 400)
        r = store.post('/api/ehs/richieste-inserimento/', dati, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertFalse(EHSFormazione.objects.filter(utente=self.tm_user).exists())  # non ancora nel registro
        self.assertEqual(store.post('/api/ehs/richieste-inserimento/', dati, format='json').status_code, 400)  # doppione
        # Lo store non decide, l'area non vede.
        self.assertEqual(store.post(f"/api/ehs/richieste-inserimento/{r.data['id']}/", {'azione': 'approva'},
                                    format='json').status_code, 403)
        self.assertEqual(self._client(self.area).get('/api/ehs/richieste-inserimento/').status_code, 403)
        self.assertEqual([x['id'] for x in ehs.get('/api/ehs/richieste-inserimento/', {'stato': 'pending'}).json()],
                         [r.data['id']])
        a = ehs.post(f"/api/ehs/richieste-inserimento/{r.data['id']}/", {'azione': 'approva'}, format='json')
        self.assertEqual((a.status_code, a.data['stato']), (200, 'approvata'))
        f = EHSFormazione.objects.get(utente=self.tm_user, corso=self.corso)
        self.assertEqual((f.fonte, str(f.data), f.creata_da), ('manuale', ieri, self.store_user))
        self.assertEqual(ehs.post(f"/api/ehs/richieste-inserimento/{r.data['id']}/", {'azione': 'rifiuta'},
                                  format='json').status_code, 400)  # già decisa
        # Rifiutata: il registro non cambia.
        r2 = store.post('/api/ehs/richieste-inserimento/', {**dati, 'data': '2025-01-10'}, format='json')
        ehs.post(f"/api/ehs/richieste-inserimento/{r2.data['id']}/", {'azione': 'rifiuta'}, format='json')
        self.assertEqual(EHSFormazione.objects.filter(utente=self.tm_user).count(), 1)

    def test_scadenza_calcolata_dal_corso(self):
        from .models import EHSFormazione
        f = EHSFormazione.objects.create(utente=self.tm_user, corso=self.corso,
                                         data=timezone.now().date(), fonte='manuale')
        self.assertEqual(f.scadenza, f.data + timedelta(days=730))

    def test_chiusura_aula_registra_formazione(self):
        fornitore = User.objects.create_user(
            email='f@x.it', password='x', cognome='F', nome='F', livello_accesso='fornitore', fornitore_ragione_sociale='F')
        EHSOffertaCorso.objects.create(corso=self.corso, fornitore=fornitore)
        sessione = services.crea_richiesta(self.store_user, self.corso, self.negozio, 'Ref', '', fornitore=fornitore)
        services.proponi_data(sessione, fornitore, _prossima_mezzora(5), 'Doc', '333',
                              partecipanti_min=3, partecipanti_max=10)
        services.rispondi_data(sessione, self.store_user, accetta=True)
        sessione.refresh_from_db()
        p = EHSPartecipante.objects.create(sessione=sessione, utente=self.tm_user)
        # chiusura il giorno dopo l'aula: la formazione resta datata al giorno dell'aula
        EHSSessione.objects.filter(pk=sessione.pk).update(data_confermata=timezone.now() - timedelta(days=1))
        sessione.refresh_from_db()
        services.chiudi_aula(sessione, {p.id: True}, None, fornitore)
        f = self.tm_user.ehs_formazioni.get()
        self.assertEqual((f.corso, f.fonte, f.partecipante), (self.corso, 'aula', p))
        self.assertEqual(f.data, timezone.localtime(sessione.data_confermata).date())
        self.assertIsNotNone(f.scadenza)

    def test_aggiornamento_rinnova_il_corso_base(self):
        from .models import EHSFormazione
        oggi = timezone.now().date()
        services.imposta_cella_matrice(self.corso, ruolo=self.tm, stato='obbligatorio')
        agg = EHSCorso.objects.create(codice='AGGPREP', nome='Aggiornamento Preposti', durata_ore=6,
                                      scadenza_giorni=1825, rinnova=self.corso)
        EHSFormazione.objects.create(utente=self.tm_user, corso=self.corso, data=oggi - timedelta(days=800),
                                     fonte='manuale')
        self.assertEqual(services.calcola_stati([self.tm_user])[self.tm_user.id][self.corso.id]['stato'], 'scaduta')
        self.assertEqual(len(services.scadenze_in_arrivo()), 1)

        f = EHSFormazione.objects.create(utente=self.tm_user, corso=agg, data=oggi, fonte='manuale')
        stato = services.calcola_stati([self.tm_user])[self.tm_user.id][self.corso.id]
        # torna verde con la scadenza dell'aggiornamento
        self.assertEqual((stato['stato'], stato['scadenza']), ('valida', oggi + timedelta(days=1825)))
        self.assertEqual(services.scadenze_in_arrivo(), [])
        self.assertEqual(services.ultima_formazione(self.tm_user, self.corso), f)
        self.assertEqual(services.ultima_formazione(self.tm_user, agg), f)

    def test_disattiva_admin_ehs_riattiva_solo_admin(self):
        admin = User.objects.create_user(email='adm@x.it', password='x', cognome='A', nome='A', livello_accesso='admin')
        url = f'/api/ehs/corsi/{self.corso.id}/'
        self.assertEqual(self._client(self.area).delete(url).status_code, 403)
        self.assertEqual(self._client(self.admin_ehs).delete(url).status_code, 204)
        self.corso.refresh_from_db()
        self.assertFalse(self.corso.attivo)
        self.assertEqual(self._client(self.admin_ehs).patch(url, {'attivo': True}, format='json').status_code, 403)
        self.assertEqual(self._client(admin).patch(url, {'attivo': True}, format='json').status_code, 200)

    def test_rinnova_non_concatenabile(self):
        agg = EHSCorso.objects.create(codice='AGGPREP', nome='Aggiornamento Preposti', durata_ore=6,
                                      rinnova=self.corso)
        url = f'/api/ehs/corsi/{self.corso.id}/'
        r = self._client(self.admin_ehs).patch(url, {'rinnova': agg.id}, format='json')
        self.assertEqual(r.status_code, 400, r.content)

    def test_matrice_modificabile_solo_da_admin_ehs(self):
        body = {'corso': self.corso.id, 'ruolo': self.tm.id, 'stato': 'obbligatorio'}
        self.assertEqual(self._client(self.area).put('/api/ehs/matrice/', body, format='json').status_code, 403)
        self.assertEqual(self._client(self.admin_ehs).put('/api/ehs/matrice/', body, format='json').status_code, 200)
        self.assertTrue(self.corso.obblighi.filter(ruolo=self.tm, facoltativo=False).exists())
        body['stato'] = None
        self._client(self.admin_ehs).put('/api/ehs/matrice/', body, format='json')
        self.assertFalse(self.corso.obblighi.exists())
        r = self._client(self.area).get('/api/ehs/matrice/')
        self.assertEqual(r.status_code, 200)
        # dal 10/12/2026 anche i Retail Assistant sono nella matrice
        self.assertIn('Retail Assistant', [x['nome'] for x in r.json()['ruoli']])

    def test_persone_escludono_retail_assistant_e_store_vede_solo_il_suo(self):
        ids = [p['id'] for p in self._client(self.store_user).get('/api/ehs/persone/', {'negozio': self.altro.id}).json()]
        self.assertEqual(ids, [self.tm_user.id])
        ids = [p['id'] for p in self._client(self.area).get('/api/ehs/persone/', {'negozio': self.altro.id}).json()]
        self.assertEqual(ids, [self.altro_user.id])

    def test_mansioni_store_solo_propri_collaboratori(self):
        url = '/api/ehs/persone/{}/mansioni/'
        c = self._client(self.store_user)
        self.assertEqual(c.put(url.format(self.tm_user.id), {'mansioni': [self.mansione.id]}, format='json').status_code, 200)
        self.assertEqual(c.put(url.format(self.altro_user.id), {'mansioni': [self.mansione.id]}, format='json').status_code, 403)
        self.assertEqual(list(self.tm_user.ehs_mansioni.all()), [self.mansione])

    def test_stati_e_completamento(self):
        from .models import EHSFormazione, EHSObbligo
        EHSObbligo.objects.create(corso=self.corso, ruolo=self.tm)
        oggi = timezone.now().date()
        stati = services.calcola_stati([self.tm_user, self.altro_user])
        self.assertEqual(stati[self.tm_user.id][self.corso.id]['stato'], 'mancante')
        # 700 giorni fa con validità 730: scade tra 30 giorni -> in scadenza (soglia 45)
        EHSFormazione.objects.create(utente=self.tm_user, corso=self.corso, data=oggi - timedelta(days=700), fonte='manuale')
        EHSFormazione.objects.create(utente=self.altro_user, corso=self.corso, data=oggi - timedelta(days=800), fonte='manuale')
        stati = services.calcola_stati([self.tm_user, self.altro_user])
        self.assertEqual(stati[self.tm_user.id][self.corso.id]['stato'], 'in_scadenza')
        self.assertEqual(stati[self.altro_user.id][self.corso.id]['stato'], 'scaduta')
        r = services.riepiloga(stati.values(), [self.corso.id])[self.corso.id]
        self.assertEqual((r['dovuti'], r['conformi'], r['percentuale']), (2, 1, 50))

    def test_permessi_completamento(self):
        self.assertEqual(self._client(self.store_user).get('/api/ehs/completamento/').status_code, 403)
        self.assertEqual(self._client(self.area).get('/api/ehs/completamento/').status_code, 200)
        url = '/api/ehs/completamento/negozio/{}/'
        self.assertEqual(self._client(self.store_user).get(url.format(self.negozio.id)).status_code, 200)
        self.assertEqual(self._client(self.store_user).get(url.format(self.altro.id)).status_code, 403)
        persone = self._client(self.area).get(url.format(self.negozio.id)).json()['persone']
        self.assertEqual([p['id'] for p in persone], [self.tm_user.id])


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', EHS_EMAIL_ATTIVE=True)
class EHSRegoleAuleTest(TestCase):
    """Fornitori secondari, minimo/massimo partecipanti, rinnovo anticipato, richieste EHS."""
    setUp = EHSFlussiTest.setUp
    _client = EHSFlussiTest._client
    _crea = EHSFlussiTest._crea

    def _conferma(self, sessione, giorni=10, minimo=3, massimo=10):
        services.proponi_data(sessione, self.f_rete, _prossima_mezzora(giorni), 'Doc', '333',
                              partecipanti_min=minimo, partecipanti_max=massimo)
        services.rispondi_data(sessione, self.store_user, accetta=True)
        sessione.refresh_from_db()
        return sessione

    def _iscrivi(self, sessione, n):
        for i in range(n):
            u = User.objects.create_user(email=f'p{sessione.id}_{i}@x.it', password='x', cognome=f'P{i}', nome='X',
                                         store=self.negozio)
            Iscrizione.objects.create(evento=sessione.calendario_evento, user=u, stato='iscritto')

    def test_fornitore_secondario_va_validato(self):
        f_sec = User.objects.create_user(email='sec@forn.it', password='x', cognome='S', nome='S',
                                         livello_accesso='fornitore', fornitore_ragione_sociale='Sec Srl')
        EHSOffertaCorso.objects.create(corso=self.corso, fornitore=f_sec, secondario=True)
        sessione = self._crea(fornitore=f_sec)
        self.assertEqual((sessione.stato, sessione.fornitore, sessione.fornitore_secondario),
                         ('IN_APPROVAZIONE', None, True))
        services.decidi_eccezione(sessione, self.admin_ehs, approva=False, nota='usa il principale')
        self.assertEqual((sessione.stato, sessione.fornitore), ('RICHIESTA_INVIATA', None))
        services.assegna_fornitore(sessione, self.store_user, f_sec)
        self.assertEqual(sessione.stato, 'IN_APPROVAZIONE')
        services.decidi_eccezione(sessione, self.admin_ehs, approva=True)
        self.assertEqual((sessione.stato, sessione.fornitore), ('RICHIESTA_INVIATA', f_sec))
        # il principale non va validato ed è l'unico assegnato in automatico
        self.assertEqual(self._crea().fornitore, self.f_rete)

    def test_minimo_e_massimo_dal_fornitore(self):
        sessione = self._crea()
        with self.assertRaises(TransizioneNonValida):
            services.proponi_data(sessione, self.f_rete, _prossima_mezzora(10), 'Doc', '333',
                                  partecipanti_min=2, partecipanti_max=10)
        with self.assertRaises(TransizioneNonValida):
            services.proponi_data(sessione, self.f_rete, _prossima_mezzora(10), 'Doc', '333',
                                  partecipanti_min=5, partecipanti_max=4)
        sessione = self._conferma(sessione, massimo=3)
        self.assertEqual(sessione.calendario_evento.max_partecipanti, 3)
        self._iscrivi(sessione, 3)
        r = self._client(self.store_user).post('/api/iscrizioni/', {
            'evento': sessione.calendario_evento_id, 'user': self.collaboratore.id, 'stato': 'iscritto'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Posti esauriti', r.json()['detail'])

    def test_avviso_e_annullamento_sotto_minimo(self):
        from .models import EHSAvviso
        lontana = self._conferma(self._crea(), giorni=10)
        vicina = self._conferma(self._crea(), giorni=4)
        piena = self._conferma(self._crea(), giorni=4)
        self._iscrivi(vicina, 2)
        self._iscrivi(piena, 3)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(services.controlla_minimo_partecipanti(), (1, 0))
        # nessun popup in app: restano le email
        self.assertFalse(EHSAvviso.objects.exists())
        self.assertTrue(any('Minimo partecipanti' in m.subject for m in mail.outbox))

        # stesso giorno nessun annullamento, il giorno dopo sì
        self.assertEqual(services.controlla_minimo_partecipanti(), (0, 0))
        self.assertEqual(services.controlla_minimo_partecipanti(timezone.now() + timedelta(days=1)), (0, 1))
        for s in (lontana, vicina, piena):
            s.refresh_from_db()
        self.assertEqual((lontana.stato, vicina.stato, piena.stato), ('CONFERMATA', 'ANNULLATA', 'CONFERMATA'))
        self.assertIsNone(vicina.calendario_evento)
        self.assertFalse(EHSAvviso.objects.exists())

    def test_rinnovo_solo_negli_ultimi_120_giorni(self):
        from .models import EHSFormazione
        sessione = self._conferma(self._crea(), giorni=10)
        f = EHSFormazione.objects.create(utente=self.collaboratore, corso=self.corso, fonte='manuale',
                                         data=timezone.now().date())  # valida per altri 365 giorni
        dati = {'evento': sessione.calendario_evento_id, 'user': self.collaboratore.id, 'stato': 'iscritto', 'dati_attestato': {'codice_fiscale': 'RSSMRA80A01H501U', 'data_nascita': '1980-01-01', 'luogo_nascita': 'Roma'}}
        r = self._client(self.store_user).post('/api/iscrizioni/', dati, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('120 giorni', r.json()['detail'])
        v = self._client(self.store_user).get('/api/ehs/verifica-partecipante/', {
            'utente': self.collaboratore.id, 'corso': self.corso.id, 'evento': sessione.calendario_evento_id}).json()
        self.assertTrue(v['bloccato'])
        f.data = timezone.now().date() - timedelta(days=300)  # scade tra 65 giorni
        f.save()
        self.assertEqual(self._client(self.store_user).post('/api/iscrizioni/', dati, format='json').status_code, 201)

    def test_richieste_cancellazione_ehs_all_admin_ehs(self):
        from participants.models import RichiestaCancellazione
        ho = User.objects.create_user(email='ho@x.it', password='x', cognome='H', nome='O', livello_accesso='ho')
        ehs = RichiestaCancellazione.objects.create(richiedente=self.store_user, motivazione='x', snap_tipologia='ehs')
        altra = RichiestaCancellazione.objects.create(richiedente=self.store_user, motivazione='x', snap_tipologia='ld')

        def visibili(u):
            return {x['id'] for x in self._client(u).get('/api/richieste-cancellazione/').json()}

        def decidi(u, r):
            return self._client(u).patch(f'/api/richieste-cancellazione/{r.id}/', {'stato': 'rifiutata'}).status_code

        self.assertEqual(visibili(self.admin_ehs), {ehs.id})
        self.assertEqual(visibili(ho), set())  # l'HO vede solo le richieste sulle formazioni create da sé
        self.assertNotEqual(altra.id, ehs.id)
        self.assertEqual(decidi(ho, ehs), 403)
        self.assertEqual(decidi(self.admin_ehs, altra), 403)
        self.assertEqual(decidi(self.admin_ehs, ehs), 200)

    def test_cerca_formazioni_e_matrice_per_tutti(self):
        sessione = self._conferma(self._crea(), giorni=10)
        altro_store = User.objects.create_user(email='rm@x.it', password='x', cognome='S', nome='R',
                                               livello_accesso='store', store=self.altro_negozio)
        trovate = self._client(altro_store).get('/api/ehs/cerca-formazioni/', {'citta': 'fire'}).json()
        self.assertEqual([t['id'] for t in trovate], [sessione.id])
        self.assertEqual((trovate[0]['minimo'], trovate[0]['massimo'], trovate[0]['mio_negozio']), (3, 10, False))
        self.assertEqual(self._client(altro_store).get('/api/ehs/cerca-formazioni/', {'citta': 'roma'}).json(), [])
        self.assertEqual(self._client(self.collaboratore).get('/api/ehs/matrice/').status_code, 200)

    def test_fornitore_conferma_la_data_dello_store_e_sceglie_la_modalita(self):
        data_store = _prossima_mezzora(12)
        sessione = self._crea(data_suggerita_store=data_store)
        with self.assertRaises(TransizioneNonValida):  # online senza link
            services.proponi_data(sessione, self.f_rete, data_store, 'Doc', '333', partecipanti_min=3,
                                  partecipanti_max=8, modalita='ONLINE')
        services.proponi_data(sessione, self.f_rete, data_store, 'Doc', '333', partecipanti_min=3,
                              partecipanti_max=8, modalita='ONLINE', link_online='https://call.example/x')
        sessione.refresh_from_db()
        self.assertEqual((sessione.stato, sessione.modalita, sessione.data_confermata),
                         ('CONFERMATA', 'ONLINE', data_store))
        self.assertEqual(sessione.calendario_evento.ehs_luogo, 'Online')
        # data diversa da quella dello store: resta una proposta da accettare
        altra = self._crea(data_suggerita_store=data_store)
        services.proponi_data(altra, self.f_rete, _prossima_mezzora(13), 'Doc', '333', partecipanti_min=3,
                              partecipanti_max=8, modalita='PRESENZA')
        self.assertEqual(altra.stato, 'DATA_PROPOSTA')


class ImportaFormazioneEHSTest(TestCase):
    """Il comando riconosce le colonne dall'intestazione: i file dei negozi hanno fogli,
    righe di intestazione e colonne in posizioni diverse."""

    def _file(self, cartella, nome, foglio, righe_sopra, colonne, dati):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = foglio
        for _ in range(righe_sopra):
            ws.append(['Riga di gruppo'])
        ws.append(colonne)
        for r in dati:
            ws.append(r)
        percorso = f'{cartella}/{nome}'
        wb.save(percorso)
        return percorso

    def test_cartella_con_formati_diversi(self):
        import datetime
        import io
        import tempfile
        from django.core.management import call_command
        from users.models import Role
        from .models import EHSFormazione
        tm = Role.objects.get_or_create(nome='Team Manager')[0]
        bari = Store.objects.create(nome='Bari', comune='Bari', provincia='BA', email_store='ba@s.it', codice_store='284')
        torino = Store.objects.create(nome='Torino', comune='Torino', provincia='TO', email_store='to@s.it', codice_store='279')
        anna = User.objects.create_user(email='a@x.it', password='x', cognome='Rossi', nome='Anna', store=bari, ruolo=tm)
        luca = User.objects.create_user(email='l@x.it', password='x', cognome='Neri', nome='Luca', store=torino, ruolo=tm)
        vania = User.objects.create_user(email='v@x.it', password='x', cognome='Bar Tarus', nome='Vania Camila',
                                         store=bari, ruolo=tm)
        d1, d2 = datetime.datetime(2024, 5, 10), datetime.datetime(2025, 3, 2)
        futura = datetime.datetime.now() + datetime.timedelta(days=30)
        with tempfile.TemporaryDirectory() as cartella:
            # Bari: foglio standard, intestazione sulla riga 3, colonne spostate.
            self._file(cartella, '284 BARI_EHS.xlsx', 'ELENCO FORMAZIONI', 2,
                       ['ID', 'Cognome', 'Nome', 'Ore Compattatore', 'Data Particolare e aggiuntiva Preposti',
                        'Ore Particolare e aggiuntiva Preposti', 'Data formazione scale'],
                       [[1, 'Rossi', 'Anna', 2, d1, 12, 'FORMARE'],
                        # accento e secondo nome: "Bär Tarus Vania" è "Bar Tarus Vania Camila" di Bari
                        [2, 'Bär Tarus', 'Vania', None, d2, 8, None],
                        # nome parziale ma in un altro negozio: non si abbina
                        [3, 'Neri', 'Lu', None, d2, 8, None]])
            # Torino: altro foglio, intestazione sulla riga 2, niente Job Title, data futura.
            self._file(cartella, '279 TORINO_EHS.xlsx', 'Foglio1', 1,
                       ['Cognome', 'Nome', 'Data Transpallet manuale + elettrico MMC', 'Ore MMC',
                        'Data Aggiornamento Preposti', 'Ore Aggiornamento Preposti'],
                       [['Neri', 'Luca', d2, 4, futura, 6], ['Sconosciuto', 'X', d2, 4, None, None]])
            out = io.StringIO()
            call_command('importa_formazione_ehs', cartella, stdout=out)
            self.assertEqual(EHSFormazione.objects.count(), 0)  # prova: nulla salvato
            call_command('importa_formazione_ehs', cartella, '--applica', stdout=out)
        reg = {(f.utente_id, f.corso.codice, f.data, f.ore) for f in EHSFormazione.objects.select_related('corso')}
        self.assertEqual(reg, {(anna.id, 'PREPOSTI', d1.date(), 12), (luca.id, 'TRANSPALLET', d2.date(), 4),
                               (vania.id, 'PREPOSTI', d2.date(), 8)})


class OrdineColonnePanelTest(TestCase):
    def test_dirigenti_preposti_prima_compattatore_transpallet_in_fondo(self):
        from types import SimpleNamespace as C
        corsi = [C(codice=c, nome=n) for c, n in [
            ('TRANSPALLET', 'Transpallet'), ('SCALE', 'SCALE'), ('EHS0007', 'Primo soccorso'),
            ('COMPATTATORE', 'Compattatore'), ('PREPOSTI', 'Preposti'), ('X1', 'Antincendio'),
            ('DIRIGENTI', 'Dirigenti'), ('PINS', 'PiNS')]]
        self.assertEqual([c.nome for c in services.ordina_colonne_panel(corsi)],
                         ['Dirigenti', 'Preposti', 'Antincendio', 'Primo soccorso', 'PiNS', 'SCALE',
                          'Compattatore', 'Transpallet'])


class ImportaElencoCompletoTest(TestCase):
    """Formato "Elenco completo": un solo foglio, negozio in colonna, intestazioni su due righe."""

    def test_antincendio_primo_soccorso_e_addetti(self):
        import datetime
        import io
        import tempfile
        import openpyxl
        from django.core.management import call_command
        from users.models import Role
        from .models import EHSFormazione
        tm = Role.objects.get_or_create(nome='Team Manager')[0]
        bari = Store.objects.create(nome='Bari', comune='Bari', provincia='BA', email_store='ba@s.it', codice_store='284')
        roma = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', email_store='rm@s.it', codice_store='274')
        anna = User.objects.create_user(email='a@x.it', password='x', cognome='Rossi', nome='Anna', store=bari, ruolo=tm)
        luca = User.objects.create_user(email='l@x.it', password='x', cognome='Neri', nome='Luca', store=roma, ruolo=tm)
        d1, d2, d3 = (datetime.datetime(2023, 3, 1), datetime.datetime(2024, 6, 5), datetime.datetime(2025, 1, 9))
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Elenco completo'
        ws.append(['Anagrafica', None, None, None, None, 'Attrezzature', None, 'Preposti', None,
                   'Antincendio', None, None, None, 'Primo soccorso', None])
        ws.append(['Negozio', 'Cognome', 'Nome', 'In forza', 'Job title', 'Compattatore', 'Transpallet',
                   'Particolare e aggiuntiva', 'Aggiornamento', 'Rischio 2', 'Agg. rischio 2', 'Rischio 3 (alto)',
                   'Agg. rischio 3', 'Formazione', 'Aggiornamento'])
        ws.append(['284 Bari', 'Rossi', 'Anna', 'Sì', 'TM', d1, None, None, None, d2, None, None, None, d3, None])
        ws.append(['274 Roma Est', 'Neri', 'Luca', 'No', 'TM', None, d1, d2, d3, None, None, d1, None, None, None])
        with tempfile.TemporaryDirectory() as cartella:
            percorso = f'{cartella}/Elenco_completo.xlsx'
            wb.save(percorso)
            call_command('importa_formazione_ehs', percorso, '--applica', stdout=io.StringIO())
        reg = {(f.utente_id, f.corso.codice, f.data, f.note) for f in EHSFormazione.objects.select_related('corso')}
        self.assertEqual(reg, {
            (anna.id, 'COMPATTATORE', d1.date(), 'Import file formazione negozio'),
            (anna.id, 'ANTINCENDIO', d2.date(), 'Rischio 2'),
            (anna.id, 'PRIMO_SOCCORSO', d3.date(), 'Import file formazione negozio'),
            (luca.id, 'TRANSPALLET', d1.date(), 'Import file formazione negozio'),
            (luca.id, 'PREPOSTI', d2.date(), 'Import file formazione negozio'),
            (luca.id, 'PREPOSTI', d3.date(), 'Import file formazione negozio'),
            (luca.id, 'ANTINCENDIO', d1.date(), 'Rischio 3'),
        })
        # addetti: Anna (in forza) prende le due mansioni, Luca (non in forza) nessuna
        self.assertEqual(sorted(m.nome for m in anna.ehs_mansioni.all()), ['Addetto Antincendio', 'Addetto Primo Soccorso'])
        self.assertFalse(luca.ehs_mansioni.exists())
        # e quindi il Panel le chiede solo agli addetti
        stati = services.calcola_stati([anna, luca])
        codici = lambda u: {EHSCorso.objects.get(pk=c).codice for c in stati[u.id]}
        self.assertTrue({'ANTINCENDIO', 'PRIMO_SOCCORSO'} <= codici(anna))
        self.assertFalse({'ANTINCENDIO', 'PRIMO_SOCCORSO'} & codici(luca))


class LavoratoriNonRATest(TestCase):
    """Completamento non RA (13/12/2026): compaiono Lavoratori Generale, Rischio basso e medio; Rischio alto no."""

    def test_colonne_lavoratori(self):
        from users.models import Role
        from .models import EHSCorso, EHSObbligo
        negozio = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', email_store='lav@x.it')
        tm = Role.objects.create(nome='Team Manager')
        User.objects.create_user(email='lavtm@x.it', password='x', cognome='T', nome='M', store=negozio, ruolo=tm)
        for codice in ('LAV_GENERALE', 'LAV_RISCHIO_BASSO', 'LAV_RISCHIO_MEDIO', 'LAV_RISCHIO_ALTO'):
            corso, _ = EHSCorso.objects.get_or_create(codice=codice, defaults={'nome': codice, 'durata_ore': 4,
                                                                                'scadenza_giorni': 1825})
            EHSObbligo.objects.create(corso=corso, ruolo=tm)
        codici = {EHSCorso.objects.get(pk=c['id']).codice for c in services.completamento_obbligatori(ra=False)['corsi']}
        self.assertEqual(codici, {'LAV_GENERALE', 'LAV_RISCHIO_BASSO', 'LAV_RISCHIO_MEDIO'})


class ImportaLavoratoriNonRATest(TestCase):
    """--solo-lavoratori (13/12/2026): dall'Elenco completo solo Lavoratori Generale, Rischio basso e medio,
    per chi ha quei corsi come obbligo del proprio ruolo; nient'altro, e nessun doppione."""

    def test_solo_lavoratori(self):
        import datetime
        import io
        import tempfile
        import openpyxl
        from django.core.management import call_command
        from users.models import Role
        from .models import EHSCorso, EHSFormazione, EHSObbligo
        tm, dm = Role.objects.get_or_create(nome='Team Manager')[0], Role.objects.get_or_create(nome='Area BP')[0]
        for codice in ('LAV_GENERALE', 'LAV_RISCHIO_BASSO', 'LAV_RISCHIO_MEDIO'):
            EHSObbligo.objects.get_or_create(corso=EHSCorso.objects.get(codice=codice), ruolo=tm)
        bari = Store.objects.create(nome='Bari', comune='Bari', provincia='BA', email_store='bl@s.it', codice_store='284')
        anna = User.objects.create_user(email='al@x.it', password='x', cognome='Rossi', nome='Anna', store=bari, ruolo=tm)
        User.objects.create_user(email='sl@x.it', password='x', cognome='Sede', nome='Sara', store=bari, ruolo=dm)
        d1, d2 = datetime.datetime(2022, 3, 1), datetime.datetime(2022, 3, 8)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Elenco completo'
        ws.append(['Anagrafica', None, None, None, None, 'Preposti', 'Lavoratori', None, None, None])
        ws.append(['Negozio', 'Cognome', 'Nome', 'In forza', 'Job title', 'Particolare e aggiuntiva',
                   'Lavoratori generale', 'Lavoratori specifica rischio basso', 'Lavoratori specifica rischio medio',
                   'Lavoratori specifica rischio alto'])
        ws.append(['284 Bari', 'Rossi', 'Anna', 'Sì', 'TM', d1, d1, d2, None, d2])
        ws.append(['284 Bari', 'Sede', 'Sara', 'Sì', '', None, d1, d2, d2, None])
        with tempfile.TemporaryDirectory() as cartella:
            percorso = f'{cartella}/Elenco_completo.xlsx'
            wb.save(percorso)
            for _ in range(2):  # la seconda volta non crea doppioni
                call_command('importa_formazione_ehs', percorso, '--solo-lavoratori', '--applica', stdout=io.StringIO())
        reg = {(f.utente_id, f.corso.codice, f.data) for f in EHSFormazione.objects.select_related('corso')}
        self.assertEqual(reg, {(anna.id, 'LAV_GENERALE', d1.date()), (anna.id, 'LAV_RISCHIO_BASSO', d2.date())})
