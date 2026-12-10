import datetime

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from stores.models import Store
from users.models import PercorsoCrescita, Role, User

from . import regole
from .models import PercorsoGWU
from .services import applica_automatismi, fasi_in_corso

D = datetime.date


class RegoleTest(TestCase):
    def test_esempio_utente(self):
        # INT dal 7/01: nomina il 1° del mese dopo la fine (01/04), richiesta esiti 40 giorni prima,
        # trasferimento entro il 1° del mese dopo la nomina.
        self.assertEqual(regole.fine_percorso(D(2027, 1, 7), 'INT'), D(2027, 4, 1))
        self.assertEqual(regole.fine_percorso(D(2027, 1, 16), 'INT'), D(2027, 4, 1))
        self.assertEqual(regole.data_richiesta_feedback(D(2027, 4, 1)), D(2027, 2, 20))
        self.assertEqual(regole.scadenza_trasferimento(D(2027, 4, 1)), D(2027, 5, 1))
        # EST: 6 mesi, TM in training dal 4° mese.
        self.assertEqual(regole.fine_percorso(D(2027, 1, 7), 'EST'), D(2027, 7, 1))
        self.assertEqual(regole.inizio_tm_training(D(2027, 1, 7), 'EST'), D(2027, 4, 1))
        self.assertEqual(regole.fine_percorso(D(2026, 11, 2), 'EST'), D(2027, 5, 1))

    def test_storico_dopo_12_mesi(self):
        self.assertEqual(regole.data_ingresso_storico(D(2027, 1, 7)), D(2028, 1, 1))
        self.assertEqual(regole.data_ingresso_storico(D(2025, 12, 1)), D(2026, 12, 1))

    def test_mesi(self):
        self.assertEqual(regole.mese_del_percorso(D(2027, 1, 31), D(2027, 2, 1)), 2)
        self.assertEqual(regole.mesi_tra(D(2024, 5, 1), D(2024, 11, 30)), 6)


class AutomatismiTest(TestCase):
    def setUp(self):
        self.s1 = Store.objects.create(nome='Arese', comune='Arese', provincia='MI', codice_store='270', email_store='a@s.it')
        self.s2 = Store.objects.create(nome='Firenze', comune='Firenze', provincia='FI', codice_store='271', email_store='f@s.it')
        ra = Role.objects.get_or_create(nome='Retail Assistant')[0]
        self.u = User.objects.create_user(email='p@x.it', password='x', cognome='Rossi', nome='Anna', store=self.s1, ruolo=ra)

    def percorso(self, **kw):
        dati = dict(utente=self.u, cognome='Rossi', nome='Anna', provenienza='INT', data_start=D(2027, 1, 7),
                    data_nomina=D(2027, 3, 31), store_partenza=self.s1, esito_ra='na')
        dati.update(kw)
        return PercorsoGWU.objects.create(**dati)

    def test_percorso_int_positivo(self):
        p = self.percorso()
        applica_automatismi(p, D(2027, 1, 10))
        self.u.refresh_from_db()
        self.assertEqual(self.u.ruolo.nome, 'GWU RA-TM')
        self.assertEqual(fasi_in_corso(D(2027, 1, 10)), {self.u.id: 'tm_training'})
        p.esito_tm_training = 'positivo'
        p.store_destinazione = self.s2
        p.save()
        applica_automatismi(p, D(2027, 3, 30))
        self.u.refresh_from_db()
        self.assertEqual(self.u.ruolo.nome, 'GWU RA-TM')  # nomina non ancora arrivata
        applica_automatismi(p, D(2027, 3, 31))
        self.u.refresh_from_db()
        self.assertEqual(self.u.ruolo.nome, 'Team Manager')
        self.assertEqual(self.u.store, self.s1)  # trasferimento entro il 1/05
        applica_automatismi(p, D(2027, 5, 1))
        self.u.refresh_from_db()
        self.assertEqual(self.u.store, self.s2)
        self.assertEqual(PercorsoCrescita.objects.filter(user=self.u).count(), 3)
        self.assertEqual(applica_automatismi(p, D(2027, 6, 1)), [])  # una volta sola

    def test_est_fasi_e_vm(self):
        p = self.percorso(provenienza='EST', esito_ra='', data_nomina=D(2027, 6, 30), ruolo_target='VM')
        self.assertEqual(p.fase(D(2027, 3, 31)), 'ra')
        self.assertEqual(p.fase(D(2027, 4, 1)), 'tm_training')
        p.esito_tm_training = 'positivo'
        self.assertEqual(p.esito_finale, '')  # manca l'esito della fase RA
        p.esito_ra = 'positivo'
        p.save()
        applica_automatismi(p, D(2027, 7, 1))
        self.u.refresh_from_db()
        self.assertEqual(self.u.ruolo.nome, 'Team Visual Manager')

    def test_negativo_torna_retail_assistant_e_resta_attivo(self):
        p = self.percorso()
        applica_automatismi(p, D(2027, 1, 10))
        p.esito_tm_training = 'dimesso'
        p.downgrade_dal = D(2027, 3, 1)  # esito dato a febbraio: downgrade dal 1° marzo
        p.save()
        self.assertEqual(p.downgrade_dal, D(2027, 3, 1))
        applica_automatismi(p, D(2027, 2, 10))
        self.u.refresh_from_db()
        self.assertEqual(self.u.ruolo.nome, 'GWU RA-TM')  # non ancora
        applica_automatismi(p, D(2027, 3, 1))
        self.u.refresh_from_db()
        self.assertEqual(self.u.ruolo.nome, 'Retail Assistant')
        self.assertTrue(self.u.is_active)


class PermessiTest(TestCase):
    def setUp(self):
        self.store = Store.objects.create(nome='Arese', comune='Arese', provincia='MI', codice_store='270', email_store='a@s.it')
        self.admin, self.ho, self.area = APIClient(), APIClient(), APIClient()
        self.admin.force_authenticate(User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A', livello_accesso='admin'))
        self.utente_ho = User.objects.create_user(email='h@x.it', password='x', cognome='H', nome='H', livello_accesso='ho')
        self.ho.force_authenticate(self.utente_ho)
        self.area.force_authenticate(User.objects.create_user(email='r@x.it', password='x', cognome='R', nome='R', livello_accesso='area'))

    def test_sblocca_e_blocca(self):
        self.assertEqual(self.ho.get('/api/gwu/percorsi/').status_code, 403)
        self.assertEqual(self.ho.post(f'/api/gwu/accessi/{self.utente_ho.id}/', {'attivo': True}).status_code, 403)
        self.assertEqual(self.admin.post(f'/api/gwu/accessi/{self.utente_ho.id}/', {'attivo': True}, format='json').status_code, 200)
        self.utente_ho.refresh_from_db()  # in Kollegas ogni richiesta rilegge il profilo
        self.assertEqual(self.ho.get('/api/gwu/percorsi/').status_code, 200)
        self.admin.post(f'/api/gwu/accessi/{self.utente_ho.id}/', {'attivo': False}, format='json')
        self.utente_ho.refresh_from_db()
        self.assertEqual(self.ho.get('/api/gwu/percorsi/').status_code, 403)

    def test_area_solo_destinazioni(self):
        self.assertEqual(self.area.get('/api/gwu/percorsi/').status_code, 403)
        self.assertEqual(self.area.get('/api/gwu/destinazioni/').status_code, 200)
        self.assertEqual(self.area.get('/api/gwu/accesso/').json()['sezione'], False)

    def test_crea_percorso_con_profilo(self):
        r = self.admin.post('/api/gwu/percorsi/', {
            'cognome': 'Bianchi', 'nome': 'Luca', 'sesso': 'M', 'provenienza': 'EST', 'data_start': '2027-01-16',
            'store_partenza': self.store.id, 'crea_profilo': True}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['data_nomina'], '2027-07-01')
        self.assertEqual(r.json()['conferma_ti'], 'da_confermare')
        utente = User.objects.get(pk=r.json()['utente'])
        self.assertTrue(utente.email.endswith('@kollegas.it'))
        self.assertEqual(utente.ruolo.nome, 'GWU RA-TM')

    def test_area_sceglie_destinazione_e_nso(self):
        u = User.objects.create_user(email='p@x.it', password='x', cognome='P', nome='P', store=self.store)
        p = PercorsoGWU.objects.create(utente=u, cognome='P', nome='P', provenienza='INT', data_start=D(2026, 10, 5),
                                       data_nomina=D(2026, 12, 31), esito_ra='na', esito_tm_training='positivo')
        r = self.area.patch(f'/api/gwu/destinazioni/{p.id}/', {'nso': True}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        p.refresh_from_db()
        self.assertTrue(p.nso)
        self.assertIsNone(p.store_destinazione)  # NSO da solo non tocca la destinazione
        self.area.patch(f'/api/gwu/destinazioni/{p.id}/', {'store_destinazione': self.store.id}, format='json')
        p.refresh_from_db()
        self.assertEqual(p.store_destinazione, self.store)
        self.assertTrue(p.nso)


class AccountTest(TestCase):
    """Il percorso guida l'account: aperto -> attivo; chiuso -> resta com'è."""

    def setUp(self):
        self.s = Store.objects.create(nome='Arese', comune='Arese', provincia='MI', codice_store='270', email_store='a@s.it')

    def nuovo(self, **kw):
        dati = dict(cognome='Verdi', nome='Lia', provenienza='INT', data_start=D(2026, 11, 2),
                    data_nomina=D(2027, 1, 31), store_partenza=self.s, esito_ra='na')
        dati.update(kw)
        return PercorsoGWU.objects.create(**dati)

    def test_aperto_e_chiuso(self):
        oggi = D(2026, 12, 10)
        self.assertTrue(self.nuovo().aperto(oggi))
        self.assertFalse(self.nuovo(esito_tm_training='dimesso').aperto(oggi))
        nominato = self.nuovo(data_start=D(2026, 6, 1), data_nomina=D(2026, 8, 31), esito_tm_training='positivo')
        self.assertTrue(nominato.aperto(oggi))  # trasferimento non ancora fatto
        nominato.trasferimento_applicato = True
        self.assertFalse(nominato.aperto(oggi))

    def test_allinea_crea_e_riattiva(self):
        from io import StringIO
        from django.core.management import call_command
        senza = self.nuovo()
        spento = User.objects.create_user(email='x@x.it', password='x', cognome='Neri', nome='Ugo', is_active=False)
        self.nuovo(cognome='Neri', nome='Ugo', utente=spento)
        uscito = User.objects.create_user(email='y@x.it', password='x', cognome='Gialli', nome='Ida', is_active=False)
        self.nuovo(cognome='Gialli', nome='Ida', utente=uscito, esito_tm_training='negativo')
        call_command('allinea_account_gwu', stdout=StringIO())  # prova: nulla cambia
        self.assertIsNone(PercorsoGWU.objects.get(pk=senza.pk).utente)
        call_command('allinea_account_gwu', applica=True, stdout=StringIO())
        creato = PercorsoGWU.objects.get(pk=senza.pk).utente
        self.assertTrue(creato.is_active)
        self.assertEqual((creato.livello_accesso, creato.ruolo.nome), ('base', 'GWU RA-TM'))
        self.assertTrue(creato.email.endswith('@kollegas.it'))
        spento.refresh_from_db()
        uscito.refresh_from_db()
        self.assertTrue(spento.is_active)
        self.assertFalse(uscito.is_active)  # i vecchi/usciti restano nei disattivati

    def test_portale_non_tocca_chi_e_in_percorso(self):
        from .services import utenti_in_percorso_aperto
        u = User.objects.create_user(email='z@x.it', password='x', cognome='Blu', nome='Eva')
        self.nuovo(cognome='Blu', nome='Eva', utente=u)
        self.assertIn(u.id, utenti_in_percorso_aperto(D(2026, 12, 10)))


class CircuitoChiusoTest(TestCase):
    """Nei 12 mesi si modifica; poi il percorso è sola consultazione e non tocca più l'account."""

    def setUp(self):
        self.admin = APIClient()
        self.admin.force_authenticate(User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A', livello_accesso='admin'))
        self.u = User.objects.create_user(email='p@x.it', password='x', cognome='Rossi', nome='Ada',
                                          ruolo=Role.objects.get_or_create(nome='Department Manager')[0])
        self.vecchio = PercorsoGWU.objects.create(utente=self.u, cognome='Rossi', nome='Ada', provenienza='INT',
                                                  data_start=D(2024, 5, 8), data_nomina=D(2024, 7, 31),
                                                  esito_ra='na', esito_tm_training='positivo')

    def test_storico_sola_consultazione(self):
        self.assertEqual(self.admin.get(f'/api/gwu/percorsi/{self.vecchio.id}/').status_code, 200)
        r = self.admin.patch(f'/api/gwu/percorsi/{self.vecchio.id}/', {'esito_tm_training': 'negativo'}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.admin.delete(f'/api/gwu/percorsi/{self.vecchio.id}/').status_code, 403)
        self.assertEqual(self.admin.patch(f'/api/gwu/destinazioni/{self.vecchio.id}/', {'nso': True}, format='json').status_code, 403)

    def test_il_profilo_prosegue_da_solo(self):
        # Cresciuto dopo il percorso (da Gestione Account): il percorso chiuso non lo riporta indietro.
        self.assertEqual(applica_automatismi(self.vecchio), [])
        self.u.refresh_from_db()
        self.assertEqual(self.u.ruolo.nome, 'Department Manager')
        PercorsoCrescita.objects.create(user=self.u, data=D(2025, 9, 1), tipo_evento='promozione', ruolo_nome='Department Manager')
        dati = self.admin.get(f'/api/gwu/percorsi/{self.vecchio.id}/crescita/').json()
        self.assertEqual(dati['profilo']['ruolo'], 'Department Manager')
        self.assertEqual(len(dati['eventi']), 1)


class BlocchiDestinazioniTest(TestCase):
    """Blocco 12.26 Int (nomina 28/02/2027): visibile dal 30/12, aperto dal 19/01, sparisce dal 01/04."""

    def setUp(self):
        from . import destinazioni
        self.dest = destinazioni
        self.s = Store.objects.create(nome='Arese', comune='Arese', provincia='MI', codice_store='270', email_store='a@s.it')
        self.area_u = User.objects.create_user(email='r@x.it', password='x', cognome='R', nome='R', livello_accesso='area')
        self.admin_u = User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A', livello_accesso='admin')
        self.area, self.admin = APIClient(), APIClient()
        self.area.force_authenticate(self.area_u)
        self.admin.force_authenticate(self.admin_u)
        self.pos = self.crea('Pos', 'positivo')
        self.attesa = self.crea('Attesa', '')
        self.neg = self.crea('Neg', 'dimesso')

    def crea(self, cognome, esito):
        u = User.objects.create_user(email=f'{cognome}@x.it', password='x', cognome=cognome, nome='X', store=self.s)
        return PercorsoGWU.objects.create(utente=u, cognome=cognome, nome='X', provenienza='INT', edizione='12.26',
                                          data_start=D(2026, 12, 1), data_nomina=D(2027, 2, 28), esito_ra='na',
                                          esito_tm_training=esito)

    def test_calendario(self):
        self.assertEqual(self.dest.gruppi(self.area_u, D(2026, 12, 29)), [])
        g = self.dest.gruppi(self.area_u, D(2026, 12, 30))[0]
        self.assertFalse(g['modificabile'])  # visibile, sola lettura
        self.assertEqual(len(g['persone']), 3)  # anche i negativi
        self.assertTrue(self.dest.gruppi(self.area_u, D(2027, 1, 19))[0]['modificabile'])
        self.assertEqual(self.dest.gruppi(self.area_u, D(2027, 4, 1)), [])
        self.assertEqual(len(self.dest.gruppi(self.admin_u, D(2027, 4, 1))), 1)  # l'Admin vede ancora chi manca

    def test_comunicazione_solo_admin_acceso_spento(self):
        from unittest import mock
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 1, 20)):
            chiave = self.dest.gruppi(self.area_u)[0]['chiave']
            url = '/api/gwu/destinazioni/comunicazione/'
            self.assertEqual(self.area.post(url, {'chiave': chiave}, format='json').status_code, 403)
            self.admin.post('/api/gwu/destinazioni/blocca/', {'chiave': chiave}, format='json')  # anche se bloccata
            self.assertTrue(self.admin.post(url, {'chiave': chiave}, format='json').data['comunicazione'])
            self.assertTrue(self.dest.gruppi(self.area_u)[0]['comunicazione'])  # la vede l'Area Manager
            self.assertFalse(self.admin.post(url, {'chiave': chiave}, format='json').data['comunicazione'])
            self.assertFalse(self.dest.gruppi(self.area_u)[0]['comunicazione'])

    def test_salva_blocca_e_sblocco(self):
        from unittest import mock
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 1, 20)):
            chiave = self.dest.gruppi(self.area_u)[0]['chiave']
            self.assertEqual(self.area.patch(f'/api/gwu/destinazioni/{self.neg.id}/', {'store_destinazione': self.s.id}, format='json').status_code, 403)
            self.area.patch(f'/api/gwu/destinazioni/{self.pos.id}/', {'store_destinazione': self.s.id}, format='json')
            r = self.area.post('/api/gwu/destinazioni/blocca/', {'chiave': chiave}, format='json')
            self.assertEqual(r.status_code, 400)  # manca "Attesa"
            self.area.patch(f'/api/gwu/destinazioni/{self.attesa.id}/', {'store_destinazione': self.s.id}, format='json')
            self.assertEqual(self.area.post('/api/gwu/destinazioni/blocca/', {'chiave': chiave}, format='json').status_code, 200)
            self.assertEqual(self.area.patch(f'/api/gwu/destinazioni/{self.pos.id}/', {'nso': True}, format='json').status_code, 403)
            # Bloccata: non modifica più nessuno, nemmeno l'Admin.
            self.assertEqual(self.admin.patch(f'/api/gwu/destinazioni/{self.pos.id}/', {'nso': True}, format='json').status_code, 403)
            self.assertEqual(self.area.post('/api/gwu/destinazioni/sblocca/', {'chiave': chiave}, format='json').status_code, 403)
            self.area.post('/api/gwu/destinazioni/sblocco/', {'chiave': chiave, 'motivo': 'cambio'}, format='json')
            richieste = self.admin.get('/api/gwu/sblocchi/').json()
            self.assertEqual(richieste[0]['motivo'], 'cambio')
            self.assertEqual(self.area.post(f'/api/gwu/sblocchi/{richieste[0]["id"]}/', {'approva': True}, format='json').status_code, 403)
            self.admin.post(f'/api/gwu/sblocchi/{richieste[0]["id"]}/', {'approva': True}, format='json')
            self.assertEqual(self.area.patch(f'/api/gwu/destinazioni/{self.pos.id}/', {'nso': False}, format='json').status_code, 200)

    def test_admin_sblocca_subito(self):
        from unittest import mock
        from .models import BloccoDestinazioni
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 1, 20)):
            chiave = self.dest.gruppi(self.admin_u)[0]['chiave']
            BloccoDestinazioni.objects.create(edizione='12.26', provenienza='INT', data_nomina=D(2027, 2, 28), bloccato_da=self.area_u)
            self.assertTrue(self.dest.gruppi(self.admin_u)[0]['puo_sbloccare'])
            self.assertEqual(self.admin.post('/api/gwu/destinazioni/sblocca/', {'chiave': chiave}, format='json').status_code, 200)
            self.assertFalse(BloccoDestinazioni.objects.exists())
            self.assertEqual(self.admin.patch(f'/api/gwu/destinazioni/{self.pos.id}/', {'nso': True}, format='json').status_code, 200)


class ValutazioniBPTest(TestCase):
    """P&C BP: vede solo le persone dei suoi negozi e le valuta con VALUTA nelle finestre dei 40 giorni."""

    def setUp(self):
        self.s1 = Store.objects.create(nome='Arese', comune='Arese', provincia='MI', codice_store='270', email_store='a@s.it')
        self.s2 = Store.objects.create(nome='Firenze', comune='Firenze', provincia='FI', codice_store='271', email_store='f@s.it')
        self.bp_u = User.objects.create_user(email='bp@x.it', password='x', cognome='B', nome='P', livello_accesso='pcbp')
        self.bp_u.negozi_gestiti.set([self.s1])
        self.bp = APIClient()
        self.bp.force_authenticate(self.bp_u)
        u = User.objects.create_user(email='e@x.it', password='x', cognome='Est', nome='Uno', store=self.s1)
        # EST da novembre 2026: fine RA 31/01/27 (VALUTA RA dal 22/12), nomina 30/04/27 (VALUTA TM dal 21/03)
        self.est = PercorsoGWU.objects.create(utente=u, cognome='Est', nome='Uno', provenienza='EST', edizione='11.26',
                                              data_start=D(2026, 11, 2), data_nomina=D(2027, 4, 30), store_partenza=self.s1)
        PercorsoGWU.objects.create(cognome='Altro', nome='Negozio', provenienza='INT', edizione='11.26', esito_ra='na',
                                   data_start=D(2026, 11, 2), data_nomina=D(2027, 1, 31), store_partenza=self.s2)

    def test_vede_solo_i_suoi_negozi(self):
        self.assertEqual([r['cognome'] for r in self.bp.get('/api/gwu/valutazioni/').json()], ['Est'])
        self.assertEqual(self.bp.get('/api/gwu/percorsi/').status_code, 403)

    def test_solo_il_negozio_selezionato(self):
        self.bp_u.negozi_gestiti.set([self.s1, self.s2])
        self.bp_u._negozio_attivo = self.s1
        self.assertEqual([r['cognome'] for r in self.bp.get('/api/gwu/valutazioni/').json()], ['Est'])
        self.bp_u._negozio_attivo = self.s2  # cambia negozio in alto: vede solo quello
        self.assertEqual([r['cognome'] for r in self.bp.get('/api/gwu/valutazioni/').json()], ['Altro'])

    def test_valuta_ra_chiude_15_giorni_dopo_inizio_tmt(self):
        from unittest import mock
        # EST da novembre: TMT dal 01/02/2027, VALUTA RA fino al 15/02 compreso.
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 2, 15)):
            self.assertTrue(next(r for r in self.bp.get('/api/gwu/valutazioni/').json() if r['cognome'] == 'Est')['valuta_ra'])
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 2, 16)):
            self.assertFalse(next(r for r in self.bp.get('/api/gwu/valutazioni/').json() if r['cognome'] == 'Est')['valuta_ra'])
            r = self.bp.post(f'/api/gwu/valutazioni/{self.est.id}/valuta/', {'fase': 'ra', 'esito': 'positivo'}, format='json')
            self.assertEqual(r.status_code, 403)

    def test_valuta_ra_e_tm(self):
        from unittest import mock
        with mock.patch('django.utils.timezone.localdate', return_value=D(2026, 12, 21)):
            r = self.bp.post(f'/api/gwu/valutazioni/{self.est.id}/valuta/', {'fase': 'ra', 'esito': 'positivo'}, format='json')
            self.assertEqual(r.status_code, 403)  # prima dei 40 giorni
        with mock.patch('django.utils.timezone.localdate', return_value=D(2026, 12, 22)):
            r = self.bp.post(f'/api/gwu/valutazioni/{self.est.id}/valuta/',
                             {'fase': 'ra', 'esito': 'positivo', 'commento': 'Ottima'}, format='json')
            self.assertEqual(r.status_code, 200, r.content)
            self.assertEqual(r.json()['commento_ra'], 'Ottima')
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 3, 21)):
            r = self.bp.post(f'/api/gwu/valutazioni/{self.est.id}/valuta/', {'fase': 'tm', 'esito': 'positivo'}, format='json')
            self.assertEqual(r.status_code, 400)  # manca lo store consigliato
            r = self.bp.post(f'/api/gwu/valutazioni/{self.est.id}/valuta/',
                             {'fase': 'tm', 'esito': 'positivo', 'store_consigliato': 'alto'}, format='json')
            self.assertEqual(r.json()['store_consigliato'], 'alto')
            # Gli Area Manager salvano e bloccano l'edizione: la valutazione non si cambia più.
            from .models import BloccoDestinazioni
            BloccoDestinazioni.objects.create(edizione='11.26', provenienza='EST', data_nomina=D(2027, 4, 30))
            r = self.bp.post(f'/api/gwu/valutazioni/{self.est.id}/valuta/', {'fase': 'tm', 'esito': 'negativo'}, format='json')
            self.assertEqual(r.status_code, 403)
            self.assertEqual(self.bp.post(f'/api/gwu/valutazioni/{self.est.id}/sblocco/', {'motivo': 'errore'}, format='json').status_code, 200)

    def test_negativo_downgrade_dal_mese_dopo(self):
        from unittest import mock
        with mock.patch('django.utils.timezone.localdate', return_value=D(2026, 12, 22)):
            r = self.bp.post(f'/api/gwu/valutazioni/{self.est.id}/valuta/', {'fase': 'ra', 'esito': 'negativo'}, format='json')
            self.assertEqual(r.json()['downgrade_dal'], '2027-01-01')

    def test_valuta_sparisce_alla_data_di_trasferimento(self):
        from unittest import mock
        from .valutazioni import stato_valutazione
        # nomina 01/05/2027 -> trasferimento entro il 01/06/2027
        self.est.esito_ra = 'positivo'
        self.est.data_nomina = D(2027, 5, 1)
        self.assertTrue(stato_valutazione(self.est, D(2027, 5, 31), None)['valuta_tm'])
        self.assertFalse(stato_valutazione(self.est, D(2027, 5, 31), None)['valuta_ra'])  # chiusa dal 16/02
        self.assertFalse(stato_valutazione(self.est, D(2027, 6, 1), None)['valuta_tm'])


class FaseRANonPositivaTest(TestCase):
    def test_niente_tmt_senza_ra_positiva(self):
        admin = APIClient()
        admin.force_authenticate(User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A', livello_accesso='admin'))
        p = PercorsoGWU.objects.create(cognome='E', nome='S', provenienza='EST', data_start=D(2026, 11, 2),
                                       data_nomina=D(2027, 4, 30), esito_ra='negativo')
        r = admin.patch(f'/api/gwu/percorsi/{p.id}/', {'esito_tm_training': 'positivo'}, format='json')
        self.assertEqual(r.status_code, 400)


class DisattivazioneManualeTest(TestCase):
    def test_modificare_il_percorso_non_riattiva(self):
        admin = APIClient()
        admin.force_authenticate(User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A', livello_accesso='admin'))
        u = User.objects.create_user(email='c@x.it', password='x', cognome='Cammisa', nome='Luca', is_active=False)
        p = PercorsoGWU.objects.create(utente=u, cognome='Cammisa', nome='Luca', provenienza='EST',
                                       data_start=D(2026, 10, 5), data_nomina=D(2027, 3, 31))
        admin.patch(f'/api/gwu/percorsi/{p.id}/', {'esito_ra': 'positivo'}, format='json')
        u.refresh_from_db()
        self.assertFalse(u.is_active)
        self.assertEqual(len(admin.get('/api/users/disattivati/').json()), 1)  # elenco completo, non paginato


class AnalyticsAccessoTest(TestCase):
    """Analytics GWU: l'Admin sempre, gli altri solo se aggiunti (e tolti) dall'Admin."""

    def test_accesso(self):
        admin_u = User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A', livello_accesso='admin')
        ho_u = User.objects.create_user(email='h@x.it', password='x', cognome='H', nome='O', livello_accesso='ho')
        admin, ho = APIClient(), APIClient()
        admin.force_authenticate(admin_u); ho.force_authenticate(ho_u)
        PercorsoGWU.objects.create(cognome='X', nome='Y', provenienza='INT', edizione='11.26', esito_ra='na',
                                   data_start=D(2026, 11, 2), data_nomina=D(2027, 2, 1))
        self.assertEqual(admin.get('/api/gwu/analytics/').status_code, 200)
        self.assertEqual(len(admin.get('/api/gwu/analytics/').json()['righe']), 1)
        self.assertEqual(ho.get('/api/gwu/analytics/').status_code, 403)
        self.assertEqual(ho.post('/api/gwu/analytics/accessi/', {'utente': ho_u.id, 'attivo': True}, format='json').status_code, 403)
        admin.post('/api/gwu/analytics/accessi/', {'utente': ho_u.id, 'attivo': True}, format='json')
        ho_u.refresh_from_db(); ho.force_authenticate(ho_u)
        self.assertEqual(ho.get('/api/gwu/analytics/').status_code, 200)
        self.assertTrue(ho.get('/api/gwu/accesso/').json()['analytics'])
        admin.post('/api/gwu/analytics/accessi/', {'utente': ho_u.id, 'attivo': False}, format='json')
        ho_u.refresh_from_db(); ho.force_authenticate(ho_u)
        self.assertEqual(ho.get('/api/gwu/analytics/').status_code, 403)


from django.test import override_settings  # noqa: E402


@override_settings(PIN_AREA_RISERVATA=True)
class PinAreaRiservataTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(email='a@x.it', password='pw-admin', cognome='A', nome='A', livello_accesso='admin')
        self.am = User.objects.create_user(email='r@x.it', password='x', cognome='R', nome='R', livello_accesso='area')
        self.c = APIClient()
        self.c.force_authenticate(self.am)

    def test_senza_pin_area_bloccata_e_menu_libero(self):
        r = self.c.get('/api/gwu/destinazioni/')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.data['code'], 'pin_richiesto')
        self.assertEqual(self.c.get('/api/gwu/accesso/').status_code, 200)

    def test_crea_verifica_e_blocco(self):
        self.assertEqual(self.c.post('/api/gwu/pin/crea/', {'pin': '111111', 'conferma': '111111'}, format='json').status_code, 400)
        self.assertEqual(self.c.post('/api/gwu/pin/crea/', {'pin': '123456', 'conferma': '123456'}, format='json').status_code, 400)
        r = self.c.post('/api/gwu/pin/crea/', {'pin': '482917', 'conferma': '482917'}, format='json')
        self.assertEqual(r.status_code, 201)
        chiave = r.data['chiave']
        self.assertEqual(self.c.get('/api/gwu/destinazioni/', HTTP_X_PIN=chiave).status_code, 200)
        self.assertEqual(self.c.get('/api/gwu/destinazioni/', HTTP_X_PIN='sbagliata').status_code, 403)
        # 30 minuti senza uso: la verifica scade
        from .models import SessionePin
        SessionePin.objects.update(ultimo_uso=timezone.now() - datetime.timedelta(minutes=31))
        self.assertEqual(self.c.get('/api/gwu/destinazioni/', HTTP_X_PIN=chiave).status_code, 403)
        # 5 PIN sbagliati: bloccato, anche col PIN giusto
        for _ in range(4):
            self.assertEqual(self.c.post('/api/gwu/pin/verifica/', {'pin': '000001'}, format='json').status_code, 400)
        self.assertEqual(self.c.post('/api/gwu/pin/verifica/', {'pin': '000001'}, format='json').status_code, 429)
        self.assertEqual(self.c.post('/api/gwu/pin/verifica/', {'pin': '482917'}, format='json').status_code, 429)

    def test_reset_su_richiesta_e_admin_con_password(self):
        self.c.post('/api/gwu/pin/crea/', {'pin': '482917', 'conferma': '482917'}, format='json')
        self.assertEqual(self.c.post('/api/gwu/pin/dimenticato/', {}, format='json').status_code, 201)
        admin = APIClient(); admin.force_authenticate(self.admin)
        richieste = admin.get('/api/gwu/pin/richieste/').data
        self.assertEqual(len(richieste), 1)
        self.assertEqual(admin.post(f"/api/gwu/pin/richieste/{richieste[0]['id']}/", {'azione': 'azzera'}, format='json').status_code, 200)
        self.assertFalse(self.c.get('/api/gwu/pin/').data['ha_pin'])
        # l'Admin azzera il proprio PIN solo con la password giusta
        admin.post('/api/gwu/pin/crea/', {'pin': '482917', 'conferma': '482917'}, format='json')
        self.assertEqual(admin.post('/api/gwu/pin/dimenticato/', {'password': 'no'}, format='json').status_code, 400)
        self.assertEqual(admin.post('/api/gwu/pin/dimenticato/', {'password': 'pw-admin'}, format='json').status_code, 200)
        self.assertFalse(admin.get('/api/gwu/pin/').data['ha_pin'])
