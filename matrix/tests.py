import datetime

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from stores.models import Area, Store, StoreCluster
from users.models import PercorsoCrescita, Role, User

from .models import ControlloGiornalieroMatrix, SpostamentoPianificato
from .services import esegui_automatismi_giornalieri


@override_settings(PIN_AREA_RISERVATA=False)
class MatrixTest(TestCase):
    def setUp(self):
        self.a = Store.objects.create(nome='Arese 270', comune='Arese', provincia='MI', codice_store='270', email_store='a@s.it')
        self.b = Store.objects.create(nome='Bari 284', comune='Bari', provincia='BA', codice_store='284', email_store='b@s.it')
        StoreCluster.objects.create(store=self.a, department_managers=3, team_managers=5)
        area = Area.objects.create(numero=1, area_manager_retail='Mario')
        area.stores.add(self.a, self.b)
        self.dm = Role.objects.create(nome='Department Manager')
        self.tm = Role.objects.create(nome='Team Manager')
        Role.objects.create(nome='Visual Manager')
        self.admin = User.objects.create_user(email='ad@x.it', password='x', cognome='A', nome='D', livello_accesso='admin')
        self.area = User.objects.create_user(email='ar@x.it', password='x', cognome='Ar', nome='Ea', livello_accesso='area')
        self.ho = User.objects.create_user(email='ho@x.it', password='x', cognome='H', nome='O', livello_accesso='ho')
        self.p = User.objects.create_user(email='p@x.it', password='x', cognome='Rossi', nome='Anna', store=self.a, ruolo=self.dm, sesso='F')
        User.objects.create_user(email='q@x.it', password='x', cognome='Verdi', nome='Luca', store=self.a, ruolo=self.tm, long_absence=True)

    def c(self, u):
        c = APIClient(); c.force_authenticate(u); return c

    def test_accessi(self):
        self.assertEqual(self.c(self.ho).get('/api/matrix/dati/').status_code, 403)
        self.assertEqual(self.c(self.area).get('/api/matrix/dati/').status_code, 200)
        self.c(self.admin).post('/api/matrix/accessi/', {'utente': self.ho.id, 'accesso': True}, format='json')
        self.ho.refresh_from_db()
        self.assertEqual(self.c(self.ho).get('/api/matrix/dati/').status_code, 200)
        # gli Area non decidono gli spostamenti
        r = self.c(self.area).post('/api/matrix/spostamenti/', {'mosse': []}, format='json')
        self.assertEqual(r.status_code, 403)

    def test_ricerca_accessi(self):
        r = self.c(self.admin).get('/api/matrix/accessi/', {'q': 'ross'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x['nome'] for x in r.data], ['Rossi Anna'])
        r = self.c(self.admin).get('/api/matrix/accessi/', {'q': 'anna ross'})
        self.assertEqual(len(r.data), 1)
        r = self.c(self.admin).get('/api/matrix/accessi/')
        self.assertEqual(r.status_code, 200)

    def test_dati(self):
        d = self.c(self.admin).get('/api/matrix/dati/').json()
        arese = next(n for n in d['negozi'] if n['id'] == self.a.id)
        self.assertEqual((arese['ideale']['DM'], arese['ideale']['TM'], arese['area']['numero']), (3, 5, 1))
        self.assertEqual({p['cognome']: (p['ruolo'], p['long_absence']) for p in d['persone']},
                         {'Rossi': ('DM', False), 'Verdi': ('TM', True)})

    def test_spostamento_alla_data(self):
        domani = datetime.date.today() + datetime.timedelta(days=1)
        r = self.c(self.admin).post('/api/matrix/spostamenti/', {'mosse': [
            {'utente': self.p.id, 'negozio_a': self.b.id, 'ruolo_a': 'TM', 'data_effettiva': domani.isoformat()}]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.p.refresh_from_db()
        self.assertEqual(self.p.store_id, self.a.id)  # fino al giorno prima resta com'è
        ControlloGiornalieroMatrix.objects.all().delete()
        esegui_automatismi_giornalieri(domani)
        self.p.refresh_from_db()
        self.assertEqual((self.p.store_id, self.p.ruolo_id), (self.b.id, self.tm.id))
        self.assertEqual(SpostamentoPianificato.objects.get().stato, 'applicato')
        self.assertTrue(PercorsoCrescita.objects.filter(user=self.p, tipo_evento='trasferimento').exists())

    def test_oggi_subito_e_annullamento(self):
        oggi = datetime.date.today().isoformat()
        self.c(self.admin).post('/api/matrix/spostamenti/', {'mosse': [
            {'utente': self.p.id, 'negozio_a': self.b.id, 'data_effettiva': oggi}]}, format='json')
        self.p.refresh_from_db()
        self.assertEqual((self.p.store_id, self.p.ruolo_id), (self.b.id, self.dm.id))
        futura = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
        self.c(self.admin).post('/api/matrix/spostamenti/', {'mosse': [
            {'utente': self.p.id, 'negozio_a': self.a.id, 'data_effettiva': futura}]}, format='json')
        s = SpostamentoPianificato.objects.get(stato='programmato')
        self.assertEqual(self.c(self.admin).delete(f'/api/matrix/spostamenti/{s.id}/').status_code, 204)
        self.assertEqual(SpostamentoPianificato.objects.get(pk=s.id).stato, 'annullato')

    def test_simulazione_non_cambia_nulla(self):
        r = self.c(self.area).post('/api/matrix/simulazioni/', {'nome': 'Prova', 'mosse': [
            {'utente': self.p.id, 'negozio_a': self.b.id}]}, format='json')
        self.assertEqual(r.status_code, 201)
        self.p.refresh_from_db()
        self.assertEqual(self.p.store_id, self.a.id)
        self.assertEqual(len(self.c(self.area).get('/api/matrix/simulazioni/').json()), 1)
        self.assertEqual(len(self.c(self.admin).get('/api/matrix/simulazioni/').json()), 0)  # solo le proprie

    def test_simulazione_con_ritocchi(self):
        r = self.c(self.area).post('/api/matrix/simulazioni/', {'nome': 'Numeri', 'mosse': [],
                                   'ritocchi': {str(self.a.id): {'TM': 2, 'DM': -1, 'SM': 0}}}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()['ritocchi'], {str(self.a.id): {'TM': 2, 'DM': -1}})
        sid = r.json()['id']
        r = self.c(self.area).put(f'/api/matrix/simulazioni/{sid}/', {'nome': 'Numeri', 'mosse': [], 'ritocchi': {}}, format='json')
        self.assertEqual(r.json()['ritocchi'], {})
        for sbagliati in ({'999999': {'TM': 1}}, {str(self.a.id): {'XX': 1}}, {str(self.a.id): {'TM': 'a'}}, [1]):
            r = self.c(self.area).post('/api/matrix/simulazioni/', {'nome': 'X', 'ritocchi': sbagliati}, format='json')
            self.assertEqual(r.status_code, 400, sbagliati)

    def test_in_attesa_di_destinazione(self):
        from gwu.models import BloccoDestinazioni, PercorsoGWU
        gwu = Role.objects.create(nome='GWU RA-TM')
        u = User.objects.create_user(email='g@x.it', password='x', cognome='Bianchi', nome='Gio', store=self.a, ruolo=gwu)
        v = User.objects.create_user(email='v@x.it', password='x', cognome='Verdi', nome='Ugo', store=self.a, ruolo=gwu)
        oggi = datetime.date.today()
        base = dict(provenienza='INT', data_start=oggi - datetime.timedelta(days=60),
                    data_nomina=oggi + datetime.timedelta(days=30), store_partenza=self.a, edizione='12.26')
        bianchi = PercorsoGWU.objects.create(utente=u, cognome='Bianchi', nome='Gio', esito_tm_training='positivo', **base)
        PercorsoGWU.objects.create(utente=v, cognome='Verdi', nome='Ugo', **base)  # feedback non ancora arrivato
        PercorsoGWU.objects.create(cognome='Senza', nome='Profilo', esito_tm_training='positivo', **base)
        lontano = {**base, 'data_nomina': oggi + datetime.timedelta(days=60), 'edizione': '01.27'}
        PercorsoGWU.objects.create(utente=self.p, cognome='Rossi', nome='Anna', esito_tm_training='positivo', **lontano)  # finestra non aperta
        dati = self.c(self.area).get('/api/matrix/dati/').json()
        self.assertEqual([(x['utente'], x['ruolo_target'], x['proposta']) for x in dati['in_attesa']], [(u.id, 'TM', None)])
        self.assertTrue(dati['puo_proporre'])

        # La destinazione scelta in Matrix arriva in Destinazioni GWU come proposta.
        r = self.c(self.area).post('/api/matrix/destinazione/', {'utente': u.id, 'negozio': self.b.id}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        bianchi.refresh_from_db()
        self.assertEqual(bianchi.store_destinazione_id, self.b.id)
        self.assertEqual(self.c(self.area).get('/api/matrix/dati/').json()['in_attesa'][0]['proposta'], self.b.id)
        self.assertEqual(self.c(self.area).post('/api/matrix/destinazione/', {'utente': v.id, 'negozio': self.b.id},
                                                format='json').status_code, 400)
        # Bloccata dall'Admin: non è più in attesa.
        BloccoDestinazioni.objects.create(edizione='12.26', provenienza='INT', data_nomina=base['data_nomina'], bloccato_da=self.admin)
        self.assertEqual(self.c(self.area).get('/api/matrix/dati/').json()['in_attesa'], [])

    def test_compleanno_senza_anno(self):
        r = self.c(self.area).patch(f'/api/matrix/compleanno/{self.p.id}/', {'giorno': 29, 'mese': 2}, format='json')
        self.assertEqual(r.json(), {'giorno': 29, 'mese': 2})
        self.assertEqual(self.c(self.area).patch(f'/api/matrix/compleanno/{self.p.id}/', {'giorno': 31, 'mese': 4},
                                                 format='json').status_code, 400)

    def test_team_ideal_solo_admin(self):
        self.assertEqual(self.c(self.area).patch(f'/api/matrix/ideale/{self.a.id}/', {'DM': 4}, format='json').status_code, 403)
        self.assertEqual(self.c(self.admin).patch(f'/api/matrix/ideale/{self.a.id}/', {'DM': 4}, format='json').json()['DM'], 4)
