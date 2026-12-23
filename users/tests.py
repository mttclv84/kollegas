from datetime import date, time, timedelta

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from events.models import AttivitaCatalogo, Evento, Host
from stores.models import Store

from .models import AuditLog, User


class AuditAutomaticoTest(TestCase):
    def setUp(self):
        self.negozio = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', email_store='rm@x.it')
        self.store_user = User.objects.create_user(email='s@x.it', password='x', cognome='Store', nome='Roma',
                                                   livello_accesso='store', store=self.negozio)
        self.persona = User.objects.create_user(email='p@x.it', password='x', cognome='Verdi', nome='Bruno',
                                                store=self.negozio)
        self.evento = Evento.objects.create(
            data=date.today() + timedelta(days=10), ora_inizio=time(9), ora_fine=time(13),
            attivita=AttivitaCatalogo.objects.create(nome='Corso vendita', tipologia='ld'),
            host=Host.objects.create(descrizione='Trainer', posizione='interno'))

    def test_iscrizione_di_uno_store_finisce_nel_log(self):
        c = APIClient()
        c.force_authenticate(self.store_user)
        r = c.post('/api/iscrizioni/', {'evento': self.evento.id, 'user': self.persona.id, 'stato': 'iscritto'},
                   format='json')
        self.assertEqual(r.status_code, 201)
        log = AuditLog.objects.get()
        self.assertEqual((log.actor, log.azione, log.target_tipo), (self.store_user, 'crea', 'Iscrizione'))
        self.assertIn('Verdi Bruno', log.target_repr)

    def test_operazione_fallita_non_registrata(self):
        c = APIClient()
        c.force_authenticate(self.store_user)
        c.post('/api/eventi/', {}, format='json')  # lo store non crea formazioni: 403
        self.assertFalse(AuditLog.objects.exists())

    def test_accesso_registrato(self):
        r = APIClient().post('/api/auth/login/', {'email': 's@x.it', 'password': 'x'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(AuditLog.objects.get().azione, 'accesso')


class AccessoProfiliBaseTest(TestCase):
    def setUp(self):
        self.base = User.objects.create_user(email='base@x.it', password='x', cognome='B', nome='B')
        self.store = User.objects.create_user(email='store@x.it', password='x', cognome='S', nome='S',
                                              livello_accesso='store')

    def _login(self, email, password='x'):
        return APIClient().post('/api/auth/login/', {'email': email, 'password': password}, format='json')

    def test_base_non_entra_e_non_viene_registrato_accesso(self):
        r = self._login('base@x.it')
        self.assertEqual(r.status_code, 403)
        self.assertIn('non ha accesso', r.data['detail'])
        self.assertNotIn('access', r.data)
        self.assertFalse(AuditLog.objects.filter(actor=self.base, azione='accesso').exists())
        # Il tentativo resta nell'Audit Log come accesso non riuscito.
        self.assertTrue(AuditLog.objects.filter(actor=self.base, azione='accesso_fallito',
                                                dettaglio='Profilo senza accesso a Kollegas').exists())

    def test_password_errata_non_rivela_il_livello(self):
        self.assertEqual(self._login('base@x.it', 'sbagliata').status_code, 401)

    def test_sessione_gia_aperta_viene_chiusa(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        token = RefreshToken.for_user(self.base)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {token.access_token}')
        self.assertEqual(c.get('/api/me/').status_code, 401)
        self.assertEqual(APIClient().post('/api/auth/refresh/', {'refresh': str(token)}, format='json').status_code, 401)

    def test_altri_profili_entrano(self):
        r = self._login('store@x.it')
        self.assertEqual(r.status_code, 200)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {r.data['access']}")
        self.assertEqual(c.get('/api/me/').status_code, 200)


class HOSolaVisioneEHSTest(TestCase):
    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        from participants.models import Iscrizione
        self.ho = User.objects.create_user(email='ho@x.it', password='x', cognome='H', nome='O', livello_accesso='ho')
        self.persona = User.objects.create_user(email='p@x.it', password='x', cognome='P', nome='P')
        self.altra = User.objects.create_user(email='q@x.it', password='x', cognome='Q', nome='Q')
        host = Host.objects.create(descrizione='T', posizione='interno')

        def evento(tipologia, is_ehs):
            return Evento.objects.create(
                data=date.today() + timedelta(days=1), ora_inizio=time(9), ora_fine=time(13), is_ehs=is_ehs, host=host,
                attivita=AttivitaCatalogo.objects.create(nome=f'Corso {tipologia}', tipologia=tipologia))

        self.ehs = evento('ehs', True)
        self.normale = evento('ld', False)
        self.iscrizione_ehs = Iscrizione.objects.create(evento=self.ehs, user=self.persona, stato='assente')
        self.c = APIClient()
        self.c.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(self.ho).access_token}')

    def test_legge_ma_non_scrive_nelle_api_ehs(self):
        self.assertEqual(self.c.get('/api/ehs/corsi/').status_code, 200)
        self.assertEqual(self.c.get('/api/ehs/fornitori/').status_code, 200)
        for metodo, url in (('post', '/api/ehs/corsi/'), ('post', '/api/ehs/sessioni/'), ('post', '/api/ehs/fornitori/'),
                            ('patch', '/api/ehs/sessioni/1/annulla/'), ('delete', '/api/ehs/fornitori/1/')):
            self.assertEqual(getattr(self.c, metodo)(url, {}, format='json').status_code, 403, url)

    def test_non_tocca_iscrizioni_ed_eventi_ehs(self):
        from participants.models import Iscrizione
        dati = {'evento': self.ehs.id, 'user': self.altra.id, 'stato': 'iscritto'}
        self.assertEqual(self.c.post('/api/iscrizioni/', dati, format='json').status_code, 403)
        self.assertEqual(self.c.patch(f'/api/iscrizioni/{self.iscrizione_ehs.id}/', {'stato': 'partecipato'},
                                      format='json').status_code, 403)
        self.assertEqual(self.c.post('/api/richieste-cancellazione/', {
            'iscrizione': self.iscrizione_ehs.id, 'motivazione': 'x'}, format='json').status_code, 403)
        self.assertEqual(self.c.patch(f'/api/eventi/{self.ehs.id}/', {'nota': 'x'}, format='json').status_code, 403)
        self.assertEqual(self.c.delete(f'/api/eventi/{self.ehs.id}/?motivazione=x').status_code, 403)
        self.c.delete('/api/iscrizioni/assenti/')
        self.assertTrue(Iscrizione.objects.filter(pk=self.iscrizione_ehs.pk).exists())

    def test_audit_archivio_e_richieste_ehs_non_accessibili(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        from participants.models import RichiestaCancellazione
        self.assertEqual(self.c.get('/api/users/audit/').status_code, 403)
        self.assertEqual(self.c.get('/api/ehs/archivio-documenti/').status_code, 403)
        ehs = RichiestaCancellazione.objects.create(richiedente=self.persona, motivazione='x', snap_tipologia='ehs')
        altra = RichiestaCancellazione.objects.create(richiedente=self.persona, motivazione='x', snap_tipologia='ld')
        self.assertEqual({r['id'] for r in self.c.get('/api/richieste-cancellazione/', {'ambito': 'ehs'}).json()}, set())
        self.assertEqual({r['id'] for r in self.c.get('/api/richieste-cancellazione/').json()}, set())  # solo formazioni proprie
        self.assertNotEqual(ehs.id, altra.id)
        admin_ehs = User.objects.create_user(email='ae@x.it', password='x', cognome='A', nome='E', livello_accesso='admin_ehs')
        admin = User.objects.create_user(email='ad@x.it', password='x', cognome='A', nome='D', livello_accesso='admin')
        for utente, atteso in ((admin_ehs, 403), (admin, 200)):
            c = APIClient()
            c.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(utente).access_token}')
            self.assertEqual(c.get('/api/users/audit/').status_code, atteso)

    def test_fuori_da_ehs_resta_operativo(self):
        dati = {'evento': self.normale.id, 'user': self.altra.id, 'stato': 'iscritto'}
        self.assertEqual(self.c.post('/api/iscrizioni/', dati, format='json').status_code, 201)
        Evento.objects.filter(pk=self.normale.pk).update(created_by=self.ho)  # gli HO modificano solo le proprie
        self.assertEqual(self.c.patch(f'/api/eventi/{self.normale.id}/', {'nota': 'x'}, format='json').status_code, 200)


@override_settings(KOLLEGAS_PASSWORD_COMUNE='Comune-Test-9x')
class PasswordTemporaneaTest(TestCase):
    NUOVA = 'Girasole-Blu-47'

    def setUp(self):
        self.negozio = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', email_store='rm@x.it')
        self.admin = User.objects.create_user(email='admin@x.it', password='Admin-Pwd-77', cognome='A', nome='A',
                                              livello_accesso='admin')
        self.utente = User.objects.create_user(email='area@x.it', password='x', cognome='Rossi', nome='Anna',
                                               livello_accesso='area', store=self.negozio)
        self.utente.imposta_password_temporanea('Comune-Test-9x')
        self.utente.save()

    def _login(self, email='area@x.it', password='Comune-Test-9x'):
        return APIClient().post('/api/auth/login/', {'email': email, 'password': password}, format='json')

    def _client(self, access):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')
        return c

    def _admin(self):
        return self._client(self._login('admin@x.it', 'Admin-Pwd-77').data['access'])

    def test_obbligo_di_cambio_al_primo_accesso(self):
        r = self._login()
        self.assertTrue(r.data['user']['deve_cambiare_password'])
        c = self._client(r.data['access'])
        bloccata = c.get('/api/stores/')
        self.assertEqual((bloccata.status_code, bloccata.data['codice']), (403, 'cambio_password_richiesto'))
        self.assertEqual(c.get('/api/me/').status_code, 200)
        url = '/api/auth/cambia-password/'
        self.assertEqual(c.post(url, {'password_attuale': 'no', 'nuova_password': self.NUOVA}, format='json').status_code, 400)
        for debole in ('Comune-Test-9x', 'Primark99!', '12345678'):
            self.assertEqual(c.post(url, {'password_attuale': 'Comune-Test-9x', 'nuova_password': debole},
                                    format='json').status_code, 400, debole)
        ok = c.post(url, {'password_attuale': 'Comune-Test-9x', 'nuova_password': self.NUOVA}, format='json')
        self.assertEqual(ok.status_code, 200)
        self.assertFalse(ok.data['user']['deve_cambiare_password'])
        self.assertEqual(self._client(ok.data['access']).get('/api/stores/').status_code, 200)
        self.utente.refresh_from_db()
        self.assertEqual(self._login().status_code, 401)
        self.assertEqual(self._login(password=self.NUOVA).status_code, 200)

    def test_vecchia_sessione_chiusa_dopo_il_cambio(self):
        from datetime import timedelta as td
        from django.utils import timezone
        from rest_framework_simplejwt.tokens import RefreshToken
        vecchio = RefreshToken.for_user(self.utente)
        User.objects.filter(pk=self.utente.pk).update(
            deve_cambiare_password=False, password_cambiata_il=timezone.now() + td(seconds=5))
        self.assertEqual(self._client(vecchio.access_token).get('/api/me/').status_code, 401)

    def test_password_temporanea_scaduta(self):
        from datetime import timedelta as td
        from django.utils import timezone
        access = self._login().data['access']
        User.objects.filter(pk=self.utente.pk).update(password_scadenza=timezone.now() - td(minutes=1))
        r = self._login()
        self.assertEqual(r.status_code, 403)
        self.assertIn('scaduta', r.data['detail'])
        self.assertEqual(self._client(access).get('/api/me/').status_code, 401)

    def test_admin_non_scade(self):
        self.admin.imposta_password_temporanea('Admin-Pwd-77')
        self.assertIsNone(self.admin.password_scadenza)

    def test_richiesta_reset_e_password_individuale(self):
        from .models import RichiestaResetPassword
        base = User.objects.create_user(email='b@x.it', password='x', cognome='B', nome='B')
        url = '/api/auth/richiedi-reset/'
        risposte = [APIClient().post(url, {'email': e}, format='json') for e in ('AREA@x.it', 'area@x.it', 'ignoto@x.it', base.email)]
        self.assertEqual(len({(r.status_code, r.data['detail']) for r in risposte}), 1)
        richiesta = RichiestaResetPassword.objects.get()
        self.assertEqual(richiesta.user, self.utente)
        ho = User.objects.create_user(email='ho@x.it', password='Ho-Pwd-5533', cognome='H', nome='O', livello_accesso='ho')
        c_ho = self._client(self._login(ho.email, 'Ho-Pwd-5533').data['access'])
        self.assertEqual(c_ho.get('/api/richieste-reset-password/').status_code, 403)
        self.assertEqual(c_ho.post(f'/api/richieste-reset-password/{richiesta.id}/', {'azione': 'reset'}, format='json').status_code, 403)
        admin = self._admin()
        self.assertEqual(len(admin.get('/api/richieste-reset-password/').json()), 1)
        r = admin.post(f'/api/richieste-reset-password/{richiesta.id}/', {'azione': 'reset'}, format='json')
        nuova = r.data['password_temporanea']
        self.assertNotEqual(nuova, 'Comune-Test-9x')
        self.assertEqual(admin.get('/api/richieste-reset-password/').json(), [])
        self.assertEqual(self._login().status_code, 401)
        self.assertTrue(self._login(password=nuova).data['user']['deve_cambiare_password'])
        self.assertFalse(AuditLog.objects.filter(dettaglio__contains=nuova).exists())

    def test_reset_password_dal_bp_del_negozio(self):
        from avvisi.models import Avviso
        from avvisi.views import avvisi_di
        from .models import RichiestaResetPassword
        altro = Store.objects.create(nome='Milano', comune='Milano', provincia='MI', email_store='mi2@x.it')
        account = User.objects.create_user(email='sm270@x.it', password='Store-Pwd-81', cognome='S', nome='S',
                                           livello_accesso='store', store=self.negozio)
        senza_bp = User.objects.create_user(email='sm999@x.it', password='Store-Pwd-81', cognome='S', nome='M',
                                            livello_accesso='store', store=altro)
        bp = User.objects.create_user(email='bp@x.it', password='Bp-Pwd-4471', cognome='B', nome='P', livello_accesso='pcbp')
        bp.negozi_gestiti.set([self.negozio])
        url = '/api/auth/richiedi-reset/'
        r = APIClient().post(url, {'email': account.email}, format='json')
        self.assertTrue(r.data.get('bp'))
        self.assertIn('Store P&C BP', r.data['detail'])
        APIClient().post(url, {'email': account.email}, format='json')  # ripetuta: un solo avviso
        self.assertEqual(len([a for a in avvisi_di(bp) if a.titolo.startswith('Reset password')]), 1)
        # negozio senza BP: come prima, solo Admin
        self.assertNotIn('bp', APIClient().post(url, {'email': senza_bp.email}, format='json').data)
        c_bp = self._client(self._login(bp.email, 'Bp-Pwd-4471').data['access'])
        visibili = c_bp.get('/api/richieste-reset-password/').json()
        self.assertEqual([x['email'] for x in visibili], [account.email])
        altra = RichiestaResetPassword.objects.get(user=senza_bp)
        self.assertEqual(c_bp.post(f'/api/richieste-reset-password/{altra.id}/', {'azione': 'reset'}, format='json').status_code, 404)
        r = c_bp.post(f'/api/richieste-reset-password/{visibili[0]["id"]}/', {'azione': 'reset'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(self._login(account.email, r.data['password_temporanea']).data['user']['deve_cambiare_password'])
        self.assertFalse(Avviso.objects.filter(titolo__startswith='Reset password', attivo=True).exists())

    def test_blocco_dopo_troppi_tentativi(self):
        for _ in range(10):
            self.assertEqual(self._login(password='errata').status_code, 401)
        self.assertEqual(self._login().status_code, 429)

    def test_solo_admin_reimposta_e_store_non_cambia_livello(self):
        account = User.objects.create_user(email='s@x.it', password='Store-Pwd-81', cognome='S', nome='S',
                                           livello_accesso='store', store=self.negozio)
        collega = User.objects.create_user(email='c@x.it', password='x', cognome='C', nome='C', store=self.negozio)
        c = self._client(self._login(account.email, 'Store-Pwd-81').data['access'])
        self.assertEqual(c.patch(f'/api/users/{collega.id}/', {'password': self.NUOVA}, format='json').status_code, 403)
        self.assertEqual(c.patch(f'/api/users/{collega.id}/', {'livello_accesso': 'admin'}, format='json').status_code, 400)
        c.patch('/api/me/', {'password': self.NUOVA}, format='json')
        account.refresh_from_db()
        collega.refresh_from_db()
        self.assertTrue(account.check_password('Store-Pwd-81'))
        self.assertFalse(collega.check_password(self.NUOVA))
        self.assertEqual(collega.livello_accesso, 'base')

    def test_proprio_profilo_non_modificabile_e_admin_protetto_da_ho(self):
        altro = Store.objects.create(nome='Milano', comune='Milano', provincia='MI', email_store='mi@x.it')
        account = User.objects.create_user(email='s@x.it', password='Store-Pwd-81', cognome='S', nome='S',
                                           livello_accesso='store', store=self.negozio)
        c = self._client(self._login(account.email, 'Store-Pwd-81').data['access'])
        self.assertEqual(c.patch('/api/me/', {'store': altro.id, 'is_active': False}, format='json').status_code, 405)
        account.refresh_from_db()
        self.assertEqual((account.store_id, account.is_active), (self.negozio.id, True))

        ho = User.objects.create_user(email='ho@x.it', password='Ho-Pwd-5533', cognome='H', nome='O', livello_accesso='ho')
        admin_ehs = User.objects.create_user(email='ae@x.it', password='x', cognome='A', nome='E', livello_accesso='admin_ehs')
        c_ho = self._client(self._login(ho.email, 'Ho-Pwd-5533').data['access'])
        for target in (self.admin, admin_ehs):
            self.assertEqual(c_ho.patch(f'/api/users/{target.id}/', {'livello_accesso': 'base'}, format='json').status_code, 403)
            self.assertEqual(c_ho.patch(f'/api/users/{target.id}/', {'email': 'x@x.it'}, format='json').status_code, 403)
            self.assertEqual(c_ho.delete(f'/api/users/{target.id}/').status_code, 403)
            target.refresh_from_db()
            self.assertTrue(target.is_active)
        self.assertEqual((self.admin.livello_accesso, self.admin.email), ('admin', 'admin@x.it'))
        # L'HO modifica solo i profili Base: l'Area Manager no.
        self.assertEqual(c_ho.patch(f'/api/users/{self.utente.id}/', {'nome': 'Anna Maria'}, format='json').status_code, 403)
        base = User.objects.create_user(email='base@x.it', password='x', cognome='B', nome='B', livello_accesso='base', store=self.negozio)
        self.assertEqual(c_ho.patch(f'/api/users/{base.id}/', {'nome': 'Bea'}, format='json').status_code, 200)

    def test_refresh_restituisce_un_nuovo_token_e_invalida_il_vecchio(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        self.utente.imposta_password_personale(self.NUOVA)
        self.utente.save()
        vecchio = str(RefreshToken.for_user(self.utente))
        r = APIClient().post('/api/auth/refresh/', {'refresh': vecchio}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertIn('refresh', r.data)
        self.assertEqual(APIClient().post('/api/auth/refresh/', {'refresh': vecchio}, format='json').status_code, 401)
        self.assertEqual(APIClient().post('/api/auth/refresh/', {'refresh': r.data['refresh']}, format='json').status_code, 200)

    def test_modifica_negozio_non_riscrive_la_password(self):
        from stores.views import _sync_store_user
        self.negozio.portale_password = 'Vecchia-Pwd-1'
        self.negozio.save()
        account = User.objects.create(email='rm@x.it', cognome='Roma', livello_accesso='store', store=self.negozio)
        account.imposta_password_personale(self.NUOVA)
        account.save()
        _sync_store_user(self.negozio)
        account.refresh_from_db()
        self.assertTrue(account.check_password(self.NUOVA))

    def test_comando_di_lancio_con_data_di_scadenza(self):
        from datetime import timedelta as td
        from io import StringIO
        from django.core.management import call_command
        from django.core.management.base import CommandError
        from django.utils import timezone
        User.objects.filter(pk=self.utente.pk).update(password_cambiata_il=None, deve_cambiare_password=False,
                                                      password_scadenza=None)
        giorno = timezone.localdate() + td(days=20)
        with self.assertRaises(CommandError):
            call_command('avvia_password_temporanea', scadenza='2020-01-01', stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command('avvia_password_temporanea', scadenza='24/12/2026', stdout=StringIO())
        call_command('avvia_password_temporanea', scadenza=giorno.isoformat(), applica=True, stdout=StringIO())
        self.utente.refresh_from_db()
        fine = timezone.localtime(self.utente.password_scadenza)
        self.assertEqual((fine.date(), fine.hour, fine.minute), (giorno, 23, 59))

    def test_comando_di_lancio(self):
        from io import StringIO
        from django.core.management import call_command
        from django.core.management.base import CommandError
        User.objects.filter(pk=self.utente.pk).update(password_cambiata_il=None, deve_cambiare_password=False,
                                                      password_scadenza=None)
        base = User.objects.create_user(email='b@x.it', password='base-pwd', cognome='B', nome='B')
        fatto = User.objects.create_user(email='f@x.it', password='x', cognome='F', nome='F', livello_accesso='ho')
        fatto.imposta_password_personale(self.NUOVA)
        fatto.save()
        call_command('avvia_password_temporanea', stdout=StringIO())
        self.utente.refresh_from_db()
        self.assertFalse(self.utente.deve_cambiare_password)
        call_command('avvia_password_temporanea', applica=True, stdout=StringIO())
        for u in (self.utente, self.admin, base, fatto):
            u.refresh_from_db()
        self.assertTrue(self.utente.deve_cambiare_password and self.utente.check_password('Comune-Test-9x'))
        self.assertIsNotNone(self.utente.password_scadenza)
        self.assertTrue(self.admin.deve_cambiare_password and self.admin.check_password('Admin-Pwd-77'))
        self.assertIsNone(self.admin.password_scadenza)
        self.assertTrue(base.check_password('base-pwd') and not base.deve_cambiare_password)
        self.assertTrue(fatto.check_password(self.NUOVA) and not fatto.deve_cambiare_password)
        with override_settings(KOLLEGAS_PASSWORD_COMUNE=''):
            with self.assertRaises(CommandError):
                call_command('avvia_password_temporanea', stdout=StringIO())


class StatsOrePersonaTest(TestCase):
    def test_ore_per_persone_e_ns_come_donne(self):
        from participants.models import Iscrizione
        from .views import _compute_stats
        evento = Evento.objects.create(  # 9-13, senza pausa pranzo = 4 ore
            data=date(2026, 1, 10), ora_inizio=time(9), ora_fine=time(13),
            attivita=AttivitaCatalogo.objects.create(nome='Corso', tipologia='ld'),
            host=Host.objects.create(descrizione='T', posizione='interno'))
        for i, sesso in enumerate(['M', 'F', 'NS']):
            u = User.objects.create_user(email=f'u{i}@x.it', password='x', cognome=f'C{i}', nome='N', sesso=sesso,
                                         is_active=(sesso != 'NS'))
            Iscrizione.objects.create(evento=evento, user=u, stato='partecipato')
        _, totale = _compute_stats({})
        self.assertEqual(totale['ore_erogate'], 12.0)  # 4 ore x 3 persone, disattivati compresi
        self.assertEqual((totale['maschi'], totale['femmine'], totale['ns']), (1, 2, 0))


class SolaLetturaTest(TestCase):
    """Il profilo guest (creato dalla migrazione) vede tutto come Admin ma non modifica né esporta."""

    def setUp(self):
        self.c = APIClient()
        r = self.c.post('/api/auth/login/', {'email': 'guest@primark.it', 'password': 'Primark01!'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data['user']['sola_lettura'])
        self.c.credentials(HTTP_AUTHORIZATION=f"Bearer {r.data['access']}")

    def test_legge_come_admin(self):
        self.assertEqual(self.c.get('/api/users/').status_code, 200)
        self.assertEqual(self.c.get('/api/users/audit/').status_code, 200)

    def test_non_scrive(self):
        conteggio = AttivitaCatalogo.objects.count()
        r = self.c.post('/api/attivita/', {'nome': 'Nuova', 'tipologia': 'ld'}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(AttivitaCatalogo.objects.count(), conteggio)
        guest = User.objects.get(email='guest@primark.it')
        self.assertEqual(self.c.patch(f'/api/users/{guest.id}/', {'nome': 'X'}, format='json').status_code, 403)
        self.assertEqual(self.c.delete(f'/api/users/{guest.id}/').status_code, 403)

    def test_non_esporta(self):
        self.assertEqual(self.c.get('/api/report/excel/').status_code, 403)
        self.assertEqual(self.c.get('/api/stats/export/').status_code, 403)

    def test_password_non_visibili(self):
        guest = User.objects.get(email='guest@primark.it')
        self.assertFalse(self.c.get(f'/api/users/{guest.id}/').json().get('raw_password'))

    def test_development_solo_alaimo(self):
        negozio = Store.objects.create(nome='Torino', comune='Torino', provincia='TO', email_store='to@x.it')
        alaimo = User.objects.create_user(email='a@x.it', password='x', cognome='Alaimo', nome='Valentina', store=negozio)
        altro = User.objects.create_user(email='b@x.it', password='x', cognome='Rossi', nome='Valentina', store=negozio)
        r = self.c.get('/api/users/search/', {'nome': 'Rossi Mario'})
        self.assertEqual([u['id'] for u in r.json()], [alaimo.id])
        self.assertEqual(self.c.get(f'/api/users/{alaimo.id}/development/').status_code, 200)
        self.assertEqual(self.c.get(f'/api/users/{altro.id}/development/').status_code, 404)

    def test_dati_personali_anonimizzati(self):
        negozio = Store.objects.create(nome='Torino', comune='Torino', provincia='TO', email_store='to@x.it',
                                       portale_password='segreta')
        persona = User.objects.create_user(email='v.verdi@x.it', password='x', cognome='Verdi', nome='Bruno',
                                           store=negozio, telefono='333', codice_matricola='M1')
        u = self.c.get(f'/api/users/{persona.id}/').json()
        self.assertEqual((u['cognome'], u['nome'], u['email'], u['codice_matricola']), ('Rossi', 'Mario', '', ''))
        s = self.c.get(f'/api/stores/{negozio.id}/').json()
        self.assertEqual((s['nome'], s['email_store'], s['portale_password']), ('Torino', '', ''))


class LimitiHOTest(TestCase):
    """HO: crea e modifica solo profili Base, non elimina percorsi Development,
    decide solo le richieste di modifica delle formazioni create da sé."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.negozio = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', email_store='rm@x.it')
        self.ho = User.objects.create_user(email='ho@x.it', password='x', cognome='H', nome='O', livello_accesso='ho')
        self.ho2 = User.objects.create_user(email='ho2@x.it', password='x', cognome='H2', nome='O', livello_accesso='ho')
        self.store = User.objects.create_user(email='st@x.it', password='x', cognome='S', nome='T', livello_accesso='store',
                                              store=self.negozio)
        self.c = APIClient()
        self.c.force_authenticate(self.ho)

    def test_crea_solo_profili_base(self):
        dati = {'cognome': 'Nuovo', 'nome': 'N', 'store': self.negozio.id}
        self.assertEqual(self.c.post('/api/users/', {**dati, 'email': 'a@x.it', 'livello_accesso': 'area'}, format='json').status_code, 400)
        self.assertEqual(self.c.post('/api/users/', {**dati, 'email': 'b@x.it', 'livello_accesso': 'base'}, format='json').status_code, 201)
        self.assertEqual(self.c.patch(f'/api/users/{self.store.id}/', {'nome': 'X'}, format='json').status_code, 403)
        self.assertEqual(self.c.delete(f'/api/users/{self.store.id}/').status_code, 403)

    def test_richieste_profilo_solo_base(self):
        from .models import RichiestaCreazioneProfilo, RichiestaEliminazioneProfilo
        area = RichiestaCreazioneProfilo.objects.create(richiedente=self.store, cognome='A', nome='A', email='na@x.it',
                                                        livello_accesso='area', store=self.negozio)
        base = RichiestaCreazioneProfilo.objects.create(richiedente=self.store, cognome='B', nome='B', email='nb@x.it',
                                                        livello_accesso='base', store=self.negozio)
        self.assertEqual(self.c.get('/api/account-badge/').json()['count'], 1)
        self.assertEqual(self.c.patch(f'/api/richieste-creazione/{area.id}/', {'stato': 'rifiutata'}, format='json').status_code, 403)
        self.assertEqual(self.c.patch(f'/api/richieste-creazione/{base.id}/', {'stato': 'rifiutata'}, format='json').status_code, 200)
        elim = RichiestaEliminazioneProfilo.objects.create(richiedente=self.store, target_user=self.ho2, snap_nome='H2 O')
        self.assertEqual(self.c.patch(f'/api/richieste-eliminazione/{elim.id}/', {'stato': 'approvata'}, format='json').status_code, 403)
        self.ho2.refresh_from_db()
        self.assertTrue(self.ho2.is_active)

    def test_percorso_development_solo_admin(self):
        from .models import PercorsoCrescita
        from datetime import date
        p = PercorsoCrescita.objects.create(user=self.store, data=date.today(), tipo_evento='nota')
        self.assertEqual(self.c.delete(f'/api/percorso/{p.id}/').status_code, 403)
        self.assertTrue(PercorsoCrescita.objects.filter(pk=p.pk).exists())

    def test_richieste_di_modifica_solo_formazioni_proprie(self):
        from datetime import date, time
        from events.models import AttivitaCatalogo, Evento, Host
        from participants.models import Iscrizione, RichiestaCancellazione
        att = AttivitaCatalogo.objects.create(nome='CS', tipologia='ld')
        host = Host.objects.create(descrizione='T', posizione='interno')
        persona = User.objects.create_user(email='p@x.it', password='x', cognome='P', nome='P', livello_accesso='base',
                                           store=self.negozio)

        def richiesta(autore):
            ev = Evento.objects.create(data=date(2027, 3, 1), ora_inizio=time(9), ora_fine=time(13), attivita=att,
                                       host=host, created_by=autore)
            isc = Iscrizione.objects.create(evento=ev, user=persona, stato='iscritto')
            return RichiestaCancellazione.objects.create(iscrizione=isc, richiedente=self.store, motivazione='x',
                                                         snap_tipologia='ld')
        mia, altrui = richiesta(self.ho), richiesta(self.ho2)
        self.assertEqual({r['id'] for r in self.c.get('/api/richieste-cancellazione/').json()}, {mia.id})
        url = '/api/richieste-cancellazione/{}/'
        self.assertEqual(self.c.patch(url.format(altrui.id), {'stato': 'rifiutata'}, format='json').status_code, 403)
        self.assertEqual(self.c.patch(url.format(mia.id), {'stato': 'rifiutata'}, format='json').status_code, 200)


class RegistroAccessiTest(TestCase):
    """Audit Log: accessi riusciti e non riusciti (mai la password digitata); ultimo accesso solo per l'Admin."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.c = APIClient()
        self.negozio = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', email_store='rm@x.it')
        self.area = User.objects.create_user(email='area@x.it', password='x', cognome='Rossi', nome='Anna',
                                             livello_accesso='area', store=self.negozio)
        self.area.imposta_password_personale('Girasole-Blu-47')
        self.area.save()

    def _login(self, email, password):
        return self.c.post('/api/auth/login/', {'email': email, 'password': password}, format='json')

    def test_accessi_registrati(self):
        from .models import AuditLog
        self.assertEqual(self._login('area@x.it', 'Sbagliata-123').status_code, 401)
        self.assertEqual(self._login('nessuno@x.it', 'Sbagliata-123').status_code, 401)
        ok = self._login('area@x.it', 'Girasole-Blu-47')
        self.assertEqual((ok.status_code, ok.data['user']['ruolo_nome']), (200, ''))  # il ruolo arriva con il login
        falliti = list(AuditLog.objects.filter(azione='accesso_fallito').order_by('id'))
        self.assertEqual([f.actor_id for f in falliti], [self.area.id, None])
        self.assertIn('Password errata', falliti[0].dettaglio)
        self.assertEqual((falliti[1].target_repr, falliti[1].dettaglio), ('nessuno@x.it', 'Email non registrata in Kollegas'))
        self.assertFalse(AuditLog.objects.filter(dettaglio__icontains='Sbagliata').exists())  # mai la password
        self.assertEqual(AuditLog.objects.filter(azione='accesso', actor=self.area).count(), 1)
        self.area.refresh_from_db()
        self.assertIsNotNone(self.area.last_login)

    def test_ultimo_accesso_visibile_solo_all_admin(self):
        from rest_framework.test import APIClient
        self._login('area@x.it', 'Girasole-Blu-47')

        def ultimo(livello):
            c = APIClient()
            c.force_authenticate(User.objects.create_user(email=f'{livello}@y.it', password='x', cognome='Z',
                                                          nome='Z', livello_accesso=livello))
            righe = c.get('/api/users/').json()
            righe = righe['results'] if isinstance(righe, dict) else righe
            return next(r for r in righe if r['id'] == self.area.id)['last_login']
        self.assertIsNotNone(ultimo('admin'))
        self.assertIsNone(ultimo('ho'))


class AdozioneEDownloadTest(TestCase):
    """Audit Log: riepilogo dell'adozione e registrazione dei download (solo Admin li vede)."""

    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        from rest_framework.test import APIClient
        self.admin = User.objects.create_user(email='adm@x.it', password='x', cognome='Adm', nome='A', livello_accesso='admin')
        self.c = APIClient()
        self.c.force_authenticate(self.admin)
        self.mai = User.objects.create_user(email='mai@x.it', password='x', cognome='Mai', nome='M', livello_accesso='area')
        self.mai.imposta_password_temporanea('Temporanea-Test-55')
        self.mai.save()
        self.attivo = User.objects.create_user(email='att@x.it', password='x', cognome='Att', nome='A', livello_accesso='area')
        User.objects.filter(pk=self.attivo.pk).update(last_login=timezone.now() - timedelta(days=10))
        User.objects.create_user(email='base@x.it', password='x', cognome='Base', nome='B', livello_accesso='base')

    def test_adozione(self):
        r = self.c.get('/api/users/audit/adozione/')
        self.assertEqual(r.status_code, 200)
        area = next(x for x in r.data['livelli'] if x['livello'] == 'area')
        self.assertEqual((area['totale'], area['entrati'], area['mai_entrati'], area['attivi_7'], area['attivi_30'],
                          area['password_temporanea']), (2, 1, 1, 0, 1, 1))
        self.assertNotIn('base', [x['livello'] for x in r.data['livelli']])  # senza accesso: esclusi
        self.assertEqual([p['nome'] for p in r.data['password_temporanea']], ['Mai M'])
        altro = APIClient_ho()
        self.assertEqual(altro.get('/api/users/audit/adozione/').status_code, 403)

    def test_download_registrati(self):
        from .models import AuditLog
        self.assertEqual(self.c.get('/api/stats/export/').status_code, 200)
        self.assertEqual(self.c.post('/api/users/audit/download/', {'tipo': 'pdf_iscritti', 'oggetto': 'CS — 2027-03-01',
                                                                    'oggetto_id': 5}, format='json').status_code, 201)
        self.assertEqual(self.c.post('/api/users/audit/download/', {'tipo': 'altro'}, format='json').status_code, 400)
        tipi = list(AuditLog.objects.filter(azione='download').values_list('target_tipo', flat=True).order_by('id'))
        self.assertEqual(tipi, ['Export Excel Stats', 'PDF iscritti'])
        self.assertEqual(AuditLog.objects.filter(azione='download').count(), 2)  # nessun doppione dal middleware


def APIClient_ho():
    from rest_framework.test import APIClient
    c = APIClient()
    c.force_authenticate(User.objects.create_user(email='ho9@x.it', password='x', cognome='H', nome='O', livello_accesso='ho'))
    return c


class PeopleCultureTest(TestCase):
    """Il People&Culture lavora come lo Store sul negozio scelto (header X-Negozio),
    solo tra quelli che l'Admin gli ha assegnato; le sue richieste lo dichiarano."""

    def setUp(self):
        self.roma = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', email_store='rm@x.it')
        self.milano = Store.objects.create(nome='Milano', comune='Milano', provincia='MI', email_store='mi@x.it')
        self.torino = Store.objects.create(nome='Torino', comune='Torino', provincia='TO', email_store='to@x.it')
        self.admin = User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A', livello_accesso='admin')
        self.store_roma = User.objects.create_user(email='sr@x.it', password='x', cognome='Store', nome='Roma',
                                                   livello_accesso='store', store=self.roma)
        self.pc = User.objects.create_user(email='pc@x.it', password='x', cognome='Bianchi', nome='Paola',
                                           store=self.torino)
        self.persona_roma = User.objects.create_user(email='pr@x.it', password='x', cognome='Verdi', nome='Rita',
                                                     store=self.roma)
        self.persona_milano = User.objects.create_user(email='pm@x.it', password='x', cognome='Neri', nome='Mario',
                                                       store=self.milano)
        self.persona_torino = User.objects.create_user(email='pt@x.it', password='x', cognome='Gialli', nome='Tino',
                                                       store=self.torino)

    def _client(self, user, negozio=None):
        from rest_framework_simplejwt.tokens import RefreshToken
        c = APIClient()
        extra = {'HTTP_X_NEGOZIO': str(negozio.id)} if negozio else {}
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(user).access_token}', **extra)
        return c

    def _rendi_pc(self):
        admin = APIClient()
        admin.force_authenticate(self.admin)
        r = admin.patch(f'/api/users/{self.pc.id}/', {'livello_accesso': 'pcbp',
                                                      'negozi_gestiti': [self.roma.id, self.milano.id]}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.pc.refresh_from_db()

    def test_solo_admin_assegna_i_negozi(self):
        store = APIClient()
        store.force_authenticate(self.store_roma)
        r = store.patch(f'/api/users/{self.persona_roma.id}/', {'negozi_gestiti': [self.milano.id]}, format='json')
        self.assertEqual(r.status_code, 403)
        self._rendi_pc()
        self.assertEqual(self.pc.livello_accesso, 'pcbp')
        self.assertEqual(set(self.pc.negozi_gestiti.all()), {self.roma, self.milano})
        me = self._client(self.pc).get('/api/me/').json()
        self.assertEqual([n['nome'] for n in me['negozi_elenco']], ['Milano', 'Roma'])

    def test_lavora_sul_negozio_scelto_e_solo_sui_suoi(self):
        self._rendi_pc()

        def persone(negozio):
            return {u['cognome'] for u in self._client(self.pc, negozio).get('/api/users/').json()}

        self.assertIn('Verdi', persone(self.roma))
        self.assertNotIn('Neri', persone(self.roma))
        self.assertIn('Neri', persone(self.milano))
        # Un negozio non suo non si apre: resta sul primo dei suoi (Milano, in ordine alfabetico).
        torino = persone(self.torino)
        self.assertNotIn('Gialli', torino)
        self.assertIn('Neri', torino)
        # Non modifica persone di un negozio diverso da quello scelto.
        r = self._client(self.pc, self.roma).patch(f'/api/users/{self.persona_milano.id}/',
                                                   {'commento_mapping': 'x'}, format='json')
        self.assertEqual(r.status_code, 404)

    def test_richieste_dichiarano_il_people_culture(self):
        from participants.models import Iscrizione
        self._rendi_pc()
        evento = Evento.objects.create(
            data=date.today() + timedelta(days=5), ora_inizio=time(9), ora_fine=time(13),
            attivita=AttivitaCatalogo.objects.create(nome='Corso vendita', tipologia='ld'),
            host=Host.objects.create(descrizione='Trainer', posizione='interno'))
        isc = Iscrizione.objects.create(evento=evento, user=self.persona_roma, stato='iscritto')
        pc_roma = self._client(self.pc, self.roma)
        r = pc_roma.post('/api/richieste-cancellazione/', {'iscrizione': isc.id, 'motivazione': 'malattia'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.data['richiedente_profilo'], r.data['richiedente_store']), ('P&C BP', 'Roma'))
        # La vede lo Store di Roma e il P&C su Roma, non il P&C su Milano.
        store = APIClient()
        store.force_authenticate(self.store_roma)
        self.assertEqual(len(store.get('/api/richieste-cancellazione/').json()), 1)
        self.assertEqual(len(pc_roma.get('/api/richieste-cancellazione/').json()), 1)
        self.assertEqual(len(self._client(self.pc, self.milano).get('/api/richieste-cancellazione/').json()), 0)
        # Eliminazione profilo: solo persone del negozio scelto.
        r = pc_roma.post('/api/richieste-eliminazione/', {'target_user': self.persona_milano.id}, format='json')
        self.assertEqual(r.status_code, 403)
        r = pc_roma.post('/api/richieste-eliminazione/', {'target_user': self.persona_roma.id}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.data['richiedente_profilo'], r.data['richiedente_store']), ('P&C BP', 'Roma'))

    def test_account_di_servizio_e_creazione_per_negozio(self):
        from io import StringIO
        from django.core.management import call_command
        from ehs.services import persone_monitorate
        User.objects.filter(pk=self.pc.pk).update(livello_accesso='pc')
        self.pc.negozi_gestiti.set([self.torino])
        # Come lo Store, il People&Culture non è una persona da formare.
        self.assertNotIn(self.pc, persone_monitorate(self.torino))
        self.assertIn(self.persona_torino, persone_monitorate(self.torino))
        Store.objects.filter(pk=self.roma.pk).update(codice_store='270')
        Store.objects.filter(pk=self.milano.pk).update(codice_store='271')
        call_command('crea_profili_people_culture', stdout=StringIO())
        self.assertFalse(User.objects.filter(email='sm270@primark.it').exists())  # solo prova
        call_command('crea_profili_people_culture', '--applica', stdout=StringIO())
        sm = User.objects.get(email='sm270@primark.it')
        self.assertEqual((sm.livello_accesso, sm.store, list(sm.negozi_gestiti.all())), ('pc', self.roma, [self.roma]))
        self.assertFalse(sm.has_usable_password())
        self.assertTrue(User.objects.filter(email='sm271@primark.it', negozi_gestiti=self.milano).exists())
        call_command('crea_profili_people_culture', '--applica', stdout=StringIO())
        self.assertEqual(User.objects.filter(email__startswith='sm27').count(), 2)  # non duplica

    def test_pc_bp_persona_che_gestisce_piu_negozi(self):
        from ehs.services import persone_monitorate
        from participants.models import Iscrizione
        admin = APIClient()
        admin.force_authenticate(self.admin)
        r = admin.patch(f'/api/users/{self.pc.id}/', {'livello_accesso': 'pcbp',
                                                      'negozi_gestiti': [self.roma.id, self.milano.id]}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.pc.refresh_from_db()
        # A differenza del People&Culture è una persona: resta da formare nel suo negozio.
        self.assertIn(self.pc, persone_monitorate(self.torino))
        bp_milano = self._client(self.pc, self.milano)
        self.assertEqual({u['cognome'] for u in bp_milano.get('/api/users/').json()}, {'Neri'})
        self.assertEqual([n['nome'] for n in bp_milano.get('/api/me/').json()['negozi_elenco']], ['Milano', 'Roma'])
        evento = Evento.objects.create(
            data=date.today() + timedelta(days=5), ora_inizio=time(9), ora_fine=time(13),
            attivita=AttivitaCatalogo.objects.create(nome='Corso vendita', tipologia='ld'),
            host=Host.objects.create(descrizione='Trainer', posizione='interno'))
        isc = Iscrizione.objects.create(evento=evento, user=self.persona_milano, stato='iscritto')
        r = bp_milano.post('/api/richieste-cancellazione/', {'iscrizione': isc.id, 'motivazione': 'ferie'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.data['richiedente_profilo'], r.data['richiedente_store']), ('P&C BP', 'Milano'))


class PeopleCultureDaGestioneStoreTest(TestCase):
    """Il People&Culture è il profilo di un solo negozio: si gestisce da Gestione Store,
    non da Gestione Account."""

    def setUp(self):
        self.roma = Store.objects.create(codice_store='270', nome='Roma', comune='Roma', provincia='RM', email_store='rm@x.it')
        self.milano = Store.objects.create(nome='Milano', comune='Milano', provincia='MI', email_store='mi@x.it')
        self.admin = APIClient()
        self.admin.force_authenticate(User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A',
                                                               livello_accesso='admin'))
        self.sm = User.objects.create_user(email='sm270@primark.it', password='x', cognome='SM270', nome='Roma',
                                           livello_accesso='pc', store=self.roma)
        self.sm.negozi_gestiti.set([self.roma])
        self.persona = User.objects.create_user(email='p@x.it', password='x', cognome='P', nome='P', store=self.roma)

    def test_gestione_account_non_modifica_il_people_culture(self):
        r = self.admin.patch(f'/api/users/{self.sm.id}/', {'negozi_gestiti': [self.roma.id, self.milano.id]}, format='json')
        self.assertEqual(r.status_code, 400)
        r = self.admin.patch(f'/api/users/{self.sm.id}/', {'email': 'altro@x.it'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.admin.delete(f'/api/users/{self.sm.id}/').status_code, 400)
        r = self.admin.patch(f'/api/users/{self.persona.id}/', {'livello_accesso': 'pc'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.sm.refresh_from_db()
        self.assertEqual((self.sm.email, self.sm.is_active, list(self.sm.negozi_gestiti.all())),
                         ('sm270@primark.it', True, [self.roma]))

    def test_gestione_store_cambia_la_mail_people_culture(self):
        r = self.admin.get(f'/api/stores/{self.roma.id}/')
        self.assertEqual(r.json()['email_pc'], 'sm270@primark.it')
        r = self.admin.patch(f'/api/stores/{self.roma.id}/', {'email_pc': 'PC.Roma@primark.it'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.sm.refresh_from_db()
        self.assertEqual(self.sm.email, 'pc.roma@primark.it')
        # Vuota: non cambia nulla.
        self.admin.patch(f'/api/stores/{self.roma.id}/', {'email_pc': '', 'nome': 'Roma Est'}, format='json')
        self.sm.refresh_from_db()
        self.assertEqual((self.sm.email, self.sm.nome), ('pc.roma@primark.it', 'Roma Est'))
        # Email di un altro profilo: rifiutata.
        r = self.admin.patch(f'/api/stores/{self.roma.id}/', {'email_pc': 'p@x.it'}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_negozio_senza_profilo_lo_crea_solo_se_si_indica_la_mail(self):
        self.admin.patch(f'/api/stores/{self.milano.id}/', {'comune': 'Milano'}, format='json')
        self.assertFalse(User.objects.filter(livello_accesso='pc', store=self.milano).exists())
        r = self.admin.patch(f'/api/stores/{self.milano.id}/', {'email_pc': 'pc.mi@primark.it'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        pc = User.objects.get(livello_accesso='pc', store=self.milano)
        self.assertEqual((pc.email, list(pc.negozi_gestiti.all())), ('pc.mi@primark.it', [self.milano]))
        self.assertFalse(pc.has_usable_password())


class VisualizzaComeTest(TestCase):
    """L'Admin vede Kollegas come un'altra persona, in sola lettura e con traccia nell'Audit Log."""

    def setUp(self):
        from rest_framework.test import APIClient
        from stores.models import Store
        self.s = Store.objects.create(nome='Arese', comune='Arese', provincia='MI', codice_store='270', email_store='a@s.it')
        self.admin = User.objects.create_user(email='adm@x.it', password='x', cognome='A', nome='A', livello_accesso='admin')
        self.area = User.objects.create_user(email='area@x.it', password='x', cognome='Area', nome='Uno',
                                             livello_accesso='area', deve_cambiare_password=True)
        self.client_admin = APIClient()
        self.client_admin.force_authenticate(self.admin)

    def test_visualizza_in_sola_lettura(self):
        from rest_framework.test import APIClient
        r = self.client_admin.post(f'/api/users/{self.area.id}/visualizza-come/')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['user']['livello_accesso'], 'area')
        self.assertTrue(AuditLog.objects.filter(actor=self.admin, target_tipo='Visualizza come').exists())
        come = APIClient()
        come.credentials(HTTP_AUTHORIZATION=f"Bearer {r.json()['access']}")
        me = come.get('/api/me/')
        self.assertEqual(me.status_code, 200)  # anche se la persona deve ancora cambiare password
        self.assertEqual(me.json()['email'], 'area@x.it')
        self.assertEqual(come.get('/api/gwu/destinazioni/').status_code, 200)  # vede come un Area
        self.assertEqual(come.get('/api/gwu/percorsi/').status_code, 403)
        scrittura = come.post('/api/assistenza/', {'tipo': 'idea', 'testo': 'x'}, format='json')
        self.assertEqual(scrittura.status_code, 403)
        self.assertIn('sola lettura', scrittura.json()['detail'])
        # Non si può aprire una seconda visualizzazione da dentro la prima.
        self.assertEqual(come.post(f'/api/users/{self.admin.id}/visualizza-come/').status_code, 403)

    def test_solo_admin_e_non_su_admin(self):
        from rest_framework.test import APIClient
        altro = APIClient()
        altro.force_authenticate(self.area)
        self.assertEqual(altro.post(f'/api/users/{self.admin.id}/visualizza-come/').status_code, 403)
        self.assertEqual(self.client_admin.post(f'/api/users/{self.admin.id}/visualizza-come/').status_code, 400)

    def test_admin_non_piu_admin_chiude_la_visualizzazione(self):
        from rest_framework.test import APIClient
        token = self.client_admin.post(f'/api/users/{self.area.id}/visualizza-come/').json()['access']
        User.objects.filter(pk=self.admin.pk).update(livello_accesso='ho')
        come = APIClient()
        come.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(come.get('/api/me/').status_code, 401)


class MatricolaRichiesteCreazioneTest(TestCase):
    """Due richieste di creazione aperte insieme non devono prendere la stessa email."""

    def setUp(self):
        from rest_framework.test import APIClient
        from .models import RichiestaCreazioneProfilo
        self.R = RichiestaCreazioneProfilo
        self.admin = User.objects.create_user(email='adm@x.it', password='x', cognome='A', nome='A',
                                              livello_accesso='admin', codice_matricola='00100')
        self.c = APIClient(); self.c.force_authenticate(self.admin)

    def test_numero_successivo_conta_le_richieste_in_attesa(self):
        primo = self.c.get('/api/users/next-matricola/').data['codice_matricola']
        self.R.objects.create(richiedente=self.admin, cognome='Di Biase', nome='X',
                              email=f'{primo}@kollegas.it', codice_matricola=primo)
        secondo = self.c.get('/api/users/next-matricola/').data['codice_matricola']
        self.assertEqual(primo, '00101'); self.assertEqual(secondo, '00102')

    def test_approvazione_riassegna_email_automatica_occupata(self):
        a = self.R.objects.create(richiedente=self.admin, cognome='Di Biase', nome='X',
                                  email='00101@kollegas.it', codice_matricola='00101')
        b = self.R.objects.create(richiedente=self.admin, cognome='Fiorillo', nome='Y',
                                  email='00101@kollegas.it', codice_matricola='00101')
        self.assertEqual(self.c.patch(f'/api/richieste-creazione/{a.id}/', {'stato': 'approvata'}, format='json').status_code, 200)
        r = self.c.patch(f'/api/richieste-creazione/{b.id}/', {'stato': 'approvata'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(User.objects.filter(cognome='Fiorillo', email='00102@kollegas.it', codice_matricola='00102').exists())


class StorePCSoloDaGestioneStoreTest(TestCase):
    """Store e People&Culture nascono solo da Gestione Store: da Account non si creano né si assegnano."""

    def setUp(self):
        self.negozio = Store.objects.create(nome='Negozio 1', codice_store='1')
        self.admin = User.objects.create_user(email='admin@x.it', password='x', cognome='A', nome='A',
                                              livello_accesso='admin', store=self.negozio)
        self.c = APIClient()
        self.c.force_authenticate(self.admin)

    def _crea(self, livello):
        return self.c.post('/api/users/', {'email': f'{livello}@nuovo.it', 'cognome': 'N', 'nome': 'N',
                                           'livello_accesso': livello, 'store': self.negozio.id}, format='json')

    def test_non_si_creano_store_e_pc(self):
        for livello in ('store', 'pc'):
            r = self._crea(livello)
            self.assertEqual(r.status_code, 400, livello)
            self.assertIn('Gestione Store', str(r.data['livello_accesso']))
        self.assertFalse(User.objects.filter(email__endswith='@nuovo.it').exists())

    def test_non_si_passa_a_store(self):
        u = User.objects.create_user(email='p@x.it', password='x', cognome='P', nome='P',
                                     livello_accesso='area', store=self.negozio)
        r = self.c.patch(f'/api/users/{u.id}/', {'livello_accesso': 'store'}, format='json')
        self.assertEqual(r.status_code, 400)
        u.refresh_from_db()
        self.assertEqual(u.livello_accesso, 'area')


class AuditPrimaDopoTest(TestCase):
    """Audit Log: il dettaglio dice cosa è cambiato, prima → dopo, con i nomi al posto dei codici."""

    def setUp(self):
        from users.models import Role
        self.roma = Store.objects.create(nome='Roma 270', comune='Roma', provincia='RM', email_store='r270@x.it')
        self.milano = Store.objects.create(nome='Milano 280', comune='Milano', provincia='MI', email_store='m280@x.it')
        self.admin = User.objects.create_user(email='admin@x.it', password='x', cognome='A', nome='A',
                                              livello_accesso='admin', store=self.roma)
        self.tm = Role.objects.create(nome='Team Manager')
        self.persona = User.objects.create_user(email='p@x.it', password='x', cognome='Verdi', nome='Bruno',
                                                store=self.roma, ruolo=self.tm)
        self.c = APIClient()
        self.c.force_authenticate(self.admin)

    def test_modifica_profilo_con_prima_e_dopo(self):
        r = self.c.patch(f'/api/users/{self.persona.id}/', {'store': self.milano.id, 'long_absence': True},
                         format='json')
        self.assertEqual(r.status_code, 200, r.data)
        log = AuditLog.objects.filter(azione='modifica', target_tipo='utente').get()
        self.assertTrue(log.dettaglio.startswith('Negozio: Roma 270 (Roma) → Milano 280 (Milano)'), log.dettaglio)
        self.assertIn('Long Absence: No → Sì', log.dettaglio)
        self.assertNotIn('Modificato:', log.dettaglio)

    def test_creazione_con_nomi(self):
        evento = Evento.objects.create(
            data=date.today() + timedelta(days=10), ora_inizio=time(9), ora_fine=time(13),
            attivita=AttivitaCatalogo.objects.create(nome='Corso vendita', tipologia='ld'),
            host=Host.objects.create(descrizione='Trainer', posizione='interno'))
        r = self.c.post('/api/iscrizioni/', {'evento': evento.id, 'user': self.persona.id, 'stato': 'iscritto'},
                        format='json')
        self.assertEqual(r.status_code, 201, r.data)
        log = AuditLog.objects.get(azione='crea')
        self.assertIn('Creato: Iscrizione', log.dettaglio)
        self.assertIn('Persona: ', log.dettaglio)
        self.assertIn('Verdi', log.dettaglio)
        self.assertNotIn(f'user: {self.persona.id}', log.dettaglio)


class DevelopmentRegionalOfficeTest(TestCase):
    """Development: le persone del Regional Office 979 le vede solo l'Admin (13/12/2026)."""

    def setUp(self):
        self.ro = Store.objects.create(nome='Regional Office 979', codice_store='979', email_store='ro@x.it')
        self.negozio = Store.objects.create(nome='Roma 270', codice_store='270', email_store='r270b@x.it')
        self.in_ro = User.objects.create_user(email='ro1@x.it', password='x', cognome='Sede', nome='Anna', store=self.ro)
        self.in_negozio = User.objects.create_user(email='n1@x.it', password='x', cognome='Sede', nome='Bruno', store=self.negozio)

    def _c(self, livello):
        u = User.objects.create_user(email=f'{livello}-dev@x.it', password='x', cognome='Z', nome='Z', livello_accesso=livello)
        c = APIClient()
        c.force_authenticate(u)
        return c

    def test_nascosti_tranne_admin(self):
        for livello in ('ho', 'area', 'admin_ehs'):
            c = self._c(livello)
            nomi = {r['nome'] for r in c.get('/api/users/search/', {'nome': 'Sede'}).json()}
            self.assertEqual(nomi, {'Bruno'}, livello)
            self.assertEqual(c.get(f'/api/users/{self.in_ro.id}/development/').status_code, 404, livello)
            self.assertEqual(c.get('/api/users/search/', {'store': self.ro.id}).json(), [], livello)
        admin = self._c('admin')
        self.assertEqual({r['nome'] for r in admin.get('/api/users/search/', {'nome': 'Sede'}).json()}, {'Anna', 'Bruno'})
        self.assertEqual(admin.get(f'/api/users/{self.in_ro.id}/development/').status_code, 200)


class RichiesteDiGruppoTest(TestCase):
    """Richieste di modifica (13/12/2026): le gestisce tutto il gruppo dell'autore (L&D o Recruiting);
    se decide un altro, l'autore la ritrova con i dettagli finché non clicca Visto."""

    def setUp(self):
        from datetime import date, time
        from rest_framework.test import APIClient
        from events.models import AttivitaCatalogo, Evento, Host
        from participants.models import Iscrizione, RichiestaCancellazione
        from .models import Role
        self.negozio = Store.objects.create(nome='Roma', codice_store='270', email_store='gr@x.it')
        ld, rec = Role.objects.create(nome='L&D'), Role.objects.create(nome='Recruiting')
        mk = lambda e, r: User.objects.create_user(email=e, password='x', cognome=e[:3], nome='X', livello_accesso='ho', ruolo=r)
        self.ld1, self.ld2, self.rec1, self.senza = mk('ld1@x.it', ld), mk('ld2@x.it', ld), mk('rec@x.it', rec), mk('sen@x.it', None)
        self.store = User.objects.create_user(email='st@x.it', password='x', cognome='S', nome='S', livello_accesso='store', store=self.negozio)
        persona = User.objects.create_user(email='pp@x.it', password='x', cognome='Verdi', nome='Bruno', store=self.negozio)
        att = AttivitaCatalogo.objects.create(nome='Customer Service', tipologia='ld')
        host = Host.objects.create(descrizione='T', posizione='interno')
        ev = Evento.objects.create(data=date(2027, 3, 1), ora_inizio=time(9), ora_fine=time(13), attivita=att, host=host,
                                   created_by=self.ld1)
        isc = Iscrizione.objects.create(evento=ev, user=persona, stato='iscritto')
        self.r = RichiestaCancellazione.objects.create(iscrizione=isc, richiedente=self.store, motivazione='malattia',
                                                       snap_tipologia='ld')
        def c(u):
            cl = APIClient(); cl.force_authenticate(u); return cl
        self.c = c

    def test_gruppo_vede_e_decide_autore_avvisato(self):
        vede = lambda u: {x['id'] for x in self.c(u).get('/api/richieste-cancellazione/').json()}
        self.assertEqual(self.r.autore_attivita, self.ld1)
        self.assertIn(self.r.id, vede(self.ld1))
        self.assertIn(self.r.id, vede(self.ld2))          # stesso gruppo L&D
        self.assertNotIn(self.r.id, vede(self.rec1))      # Recruiting no
        self.assertNotIn(self.r.id, vede(self.senza))     # HO senza gruppo no
        url = f'/api/richieste-cancellazione/{self.r.id}/'
        self.assertEqual(self.c(self.rec1).patch(url, {'stato': 'approvata'}, format='json').status_code, 403)
        self.assertEqual(self.c(self.ld2).patch(url, {'stato': 'approvata'}, format='json').status_code, 200)

        # L'autore ritrova la richiesta gestita da altri, con chi l'ha gestita, anche se l'iscrizione non c'è più.
        da_vedere = self.c(self.ld1).get('/api/richieste-cancellazione/', {'da_vedere': 1}).json()
        self.assertEqual([(x['id'], x['processed_by_nome'], x['stato'], x['partecipante_nome']) for x in da_vedere],
                         [(self.r.id, self.ld2.nome_completo, 'approvata', 'Verdi Bruno')])
        self.assertEqual(self.c(self.ld2).get('/api/richieste-cancellazione/', {'da_vedere': 1}).json(), [])
        # Visto: solo l'autore, poi sparisce.
        self.assertEqual(self.c(self.ld2).post(f'{url}visto/').status_code, 404)
        self.assertEqual(self.c(self.ld1).post(f'{url}visto/').status_code, 204)
        self.assertEqual(self.c(self.ld1).get('/api/richieste-cancellazione/', {'da_vedere': 1}).json(), [])

    def test_autore_che_decide_non_riceve_avviso(self):
        url = f'/api/richieste-cancellazione/{self.r.id}/'
        self.assertEqual(self.c(self.ld1).patch(url, {'stato': 'rifiutata'}, format='json').status_code, 200)
        self.assertEqual(self.c(self.ld1).get('/api/richieste-cancellazione/', {'da_vedere': 1}).json(), [])


class VariazioniMensiliTest(TestCase):
    """Variazioni mensili (13/12/2026): Dimessi, Crescite, Trasferimenti da Excel; anteprima e poi applica."""

    def setUp(self):
        from rest_framework.test import APIClient
        from .models import Role
        self.roma = Store.objects.create(nome='Roma 270', codice_store='270', email_store='vr@x.it')
        self.milano = Store.objects.create(nome='Milano 280', codice_store='280', email_store='vm@x.it')
        self.tm, self.dm = Role.objects.create(nome='Team Manager'), Role.objects.create(nome='Department Manager')
        self.admin = User.objects.create_user(email='va@x.it', password='x', cognome='Ad', nome='Min', livello_accesso='admin')
        mk = lambda e, c, n, s, r=None, attivo=True: User.objects.create_user(
            email=e, password='x', cognome=c, nome=n, store=s, ruolo=r or self.tm, is_active=attivo)
        self.rossi = mk('r@x.it', 'Rossi', 'Mario', self.roma)
        self.bianchi_roma = mk('b1@x.it', 'Bianchi', 'Anna', self.roma)
        self.bianchi_mi = mk('b2@x.it', "Bianchi", 'Anna', self.milano)
        self.verdi = mk('v@x.it', "D'Amico", 'Lucìa', self.roma)
        self.uscito = mk('u@x.it', 'Neri', 'Paolo', self.roma, attivo=False)
        self.c = APIClient()
        self.c.force_authenticate(self.admin)

    def _excel(self, righe, intestazione=('Cognome', 'Nome', 'Negozio', 'Ruolo')):
        import io
        import openpyxl
        from django.core.files.uploadedfile import SimpleUploadedFile
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(intestazione)
        for r in righe:
            ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        return SimpleUploadedFile('v.xlsx', buf.getvalue())

    def _anteprima(self, tipo, righe):
        r = self.c.post('/api/variazioni-mensili/anteprima/', {'tipo': tipo, 'file': self._excel(righe)}, format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        return r.json()['righe']

    def test_dimessi(self):
        righe = self._anteprima('dimessi', [
            ('ROSSI', 'mario', 'Roma 270', 'Team Manager'),
            ('Bianchi', 'Anna', '', ''),            # omonimi senza negozio
            ('Bianchi', 'Anna', '280', ''),         # omonimi: il negozio li distingue
            ('Neri', 'Paolo', 'Roma', ''),          # già disattivato
            ('Sconosciuto', 'Tizio', '', ''),
            ('D Amico', 'Lucia', '', ''),           # apostrofi e accenti
        ])
        self.assertEqual([r['esito'] for r in righe], ['da_applicare', 'ambiguo', 'da_applicare', 'gia_fatto', 'non_trovato', 'da_applicare'])
        self.assertEqual(righe[2]['utente']['id'], self.bianchi_mi.id)
        self.assertEqual(len(righe[1]['candidati']), 2)
        r = self.c.post('/api/variazioni-mensili/applica/', {'tipo': 'dimessi', 'righe': [
            {'utente': self.rossi.id}, {'utente': self.bianchi_mi.id}]}, format='json')
        self.assertEqual(r.json()['applicate'], 2)
        self.rossi.refresh_from_db()
        self.assertFalse(self.rossi.is_active)
        self.assertTrue(AuditLog.objects.filter(target_id=self.rossi.id, azione='disattiva', actor=self.admin).exists())

    def test_crescite_e_trasferimenti(self):
        from .models import PercorsoCrescita
        righe = self._anteprima('crescite', [('Rossi', 'Mario', 'Roma 270', 'Department Manager'),
                                             ('Rossi', 'Mario', 'Roma 270', 'Ruolo Inventato')])
        self.assertEqual(righe[0]['esito'], 'da_applicare')
        self.assertEqual(righe[0]['cambi'], [{'campo': 'Ruolo', 'prima': 'Team Manager', 'dopo': 'Department Manager'}])
        self.assertEqual(righe[1]['esito'], 'errore')
        self.c.post('/api/variazioni-mensili/applica/', {'tipo': 'crescite', 'righe': [
            {'utente': self.rossi.id, 'ruolo': righe[0]['ruolo']}]}, format='json')
        self.rossi.refresh_from_db()
        self.assertEqual(self.rossi.ruolo, self.dm)
        self.assertTrue(PercorsoCrescita.objects.filter(user=self.rossi, tipo_evento='promozione').exists())
        # Già fatta: alla seconda anteprima non c'è più nulla da applicare.
        self.assertEqual(self._anteprima('crescite', [('Rossi', 'Mario', 'Roma 270', 'Department Manager')])[0]['esito'], 'gia_fatto')

        t = self._anteprima('trasferimenti', [('Rossi', 'Mario', 'Milano 280', 'Department Manager')])[0]
        self.assertEqual(t['cambi'], [{'campo': 'Negozio', 'prima': 'Roma 270', 'dopo': 'Milano 280'}])
        self.c.post('/api/variazioni-mensili/applica/', {'tipo': 'trasferimenti', 'righe': [
            {'utente': self.rossi.id, 'store': t['store']}]}, format='json')
        self.rossi.refresh_from_db()
        self.assertEqual(self.rossi.store, self.milano)
        self.assertTrue(PercorsoCrescita.objects.filter(user=self.rossi, tipo_evento='trasferimento').exists())

    def test_solo_admin(self):
        from rest_framework.test import APIClient
        ho = User.objects.create_user(email='vh@x.it', password='x', cognome='H', nome='O', livello_accesso='ho')
        c = APIClient()
        c.force_authenticate(ho)
        self.assertEqual(c.post('/api/variazioni-mensili/applica/', {'tipo': 'dimessi', 'righe': [{'utente': self.rossi.id}]},
                                format='json').status_code, 403)


class StoreManagerTest(TestCase):
    """Store Manager (13/12/2026): come il P&C BP (uno o più negozi) ma tutto in sola lettura; scarica i file."""

    def setUp(self):
        self.roma = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', email_store='smr@x.it')
        self.milano = Store.objects.create(nome='Milano', comune='Milano', provincia='MI', email_store='smm@x.it')
        self.admin = User.objects.create_user(email='sma@x.it', password='x', cognome='A', nome='A', livello_accesso='admin')
        self.sm = User.objects.create_user(email='sm@x.it', password='x', cognome='Capo', nome='Negozio', store=self.roma)
        self.persona_roma = User.objects.create_user(email='smp1@x.it', password='x', cognome='Verdi', nome='Rita', store=self.roma)
        self.persona_milano = User.objects.create_user(email='smp2@x.it', password='x', cognome='Neri', nome='Mario', store=self.milano)
        admin = APIClient()
        admin.force_authenticate(self.admin)
        r = admin.patch(f'/api/users/{self.sm.id}/', {'livello_accesso': 'storemgr',
                                                      'negozi_gestiti': [self.roma.id, self.milano.id]}, format='json')
        self.assertEqual(r.status_code, 200, r.content)

    def _client(self, negozio):
        from rest_framework_simplejwt.tokens import RefreshToken
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(self.sm).access_token}',
                      HTTP_X_NEGOZIO=str(negozio.id))
        return c

    def test_vede_i_suoi_negozi_ma_non_modifica(self):
        from ehs.services import persone_monitorate
        milano = self._client(self.milano)
        self.assertEqual({u['cognome'] for u in milano.get('/api/users/').json()}, {'Neri'})
        self.assertEqual([n['nome'] for n in milano.get('/api/me/').json()['negozi_elenco']], ['Milano', 'Roma'])
        # Sola lettura: il server rifiuta ogni modifica, anche sul proprio negozio.
        r = milano.patch(f'/api/users/{self.persona_milano.id}/', {'commento_mapping': 'x'}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertIn('sola lettura', r.json()['detail'])
        self.assertEqual(milano.post('/api/richieste-eliminazione/', {'target_user': self.persona_milano.id},
                                     format='json').status_code, 403)
        # Restano consentiti PIN e registrazione dei download; gli export si scaricano.
        self.assertNotEqual(milano.post('/api/gwu/pin/crea/', {'pin': '482917', 'conferma': '482917'},
                                        format='json').status_code, 403)
        self.assertEqual(milano.get('/api/report/excel/').status_code != 403, True)
        # È una persona: conta nelle percentuali del suo negozio, come il BP.
        self.assertIn(self.sm, persone_monitorate(self.roma))
