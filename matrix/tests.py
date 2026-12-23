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
        # gli Area propongono ma non danno la COMUNICAZIONE
        self.c(self.area).post('/api/matrix/proposte/', {'mosse': [{'utente': self.p.id, 'negozio_a': self.b.id}]}, format='json')
        s = SpostamentoPianificato.objects.get()
        self.assertEqual(self.c(self.area).post(f'/api/matrix/spostamenti/{s.id}/comunicazione/').status_code, 403)
        self.assertEqual(self.c(self.area).get('/api/matrix/dati/').json()['proposte'], [])
        self.assertEqual(len(self.c(self.admin).get('/api/matrix/dati/').json()['proposte']), 1)

    def test_recap_vacancies(self):
        from .recap import righe_recap
        gwu = Role.objects.create(nome='GWU RA-TM')
        User.objects.create_user(email='g@x.it', password='x', cognome='Neri', nome='G', store=self.a, ruolo=gwu)
        righe, totale = righe_recap()
        arese = righe[0]
        # Team Ideal 11 (3 DM + 5 TM + 1 SM, AM, VM di base); operativo 1 (la lunga assenza non conta); 1 GWU in training
        self.assertEqual((arese['negozio'], arese['ideale'], arese['operativo'], arese['vacancies'], arese['tm_training']),
                         ('270 Arese', 11, 1, -10, 1))
        self.assertAlmostEqual(arese['percentuale'], -10 / 11)
        self.assertEqual((totale['ideale'], totale['operativo'], totale['vacancies']), (11, 1, -10))
        r = self.c(self.area).get('/api/matrix/recap/excel/')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'PK'))
        self.assertEqual(self.c(self.ho).get('/api/matrix/recap/excel/').status_code, 403)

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

    def proponi(self, chi, data=None, negozio=None, ruolo=None):
        m = {'utente': self.p.id, 'negozio_a': (negozio or self.b).id}
        if data: m['data_effettiva'] = data.isoformat()
        if ruolo: m['ruolo_a'] = ruolo
        r = self.c(chi).post('/api/matrix/proposte/', {'mosse': [m]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return SpostamentoPianificato.objects.filter(stato='proposto').latest('id')

    def test_spostamento_alla_data(self):
        domani = datetime.date.today() + datetime.timedelta(days=1)
        s = self.proponi(self.area, ruolo='TM')  # senza data
        self.p.refresh_from_db()
        self.assertEqual(self.p.store_id, self.a.id)  # la proposta non cambia nulla
        self.assertEqual(self.c(self.admin).post(f'/api/matrix/spostamenti/{s.id}/comunicazione/').status_code, 400)  # manca la data
        self.c(self.admin).patch(f'/api/matrix/spostamenti/{s.id}/', {'data_effettiva': domani.isoformat()}, format='json')
        self.assertEqual(self.c(self.admin).post(f'/api/matrix/spostamenti/{s.id}/comunicazione/').json()['stato'], 'programmato')
        self.p.refresh_from_db()
        self.assertEqual(self.p.store_id, self.a.id)  # fino al giorno prima resta com'è
        ControlloGiornalieroMatrix.objects.all().delete()
        esegui_automatismi_giornalieri(domani)
        self.p.refresh_from_db()
        self.assertEqual((self.p.store_id, self.p.ruolo_id), (self.b.id, self.tm.id))
        self.assertEqual(SpostamentoPianificato.objects.get(pk=s.id).stato, 'applicato')
        self.assertTrue(PercorsoCrescita.objects.filter(user=self.p, tipo_evento='trasferimento').exists())

    def test_proposta_non_comunicata_non_si_applica(self):
        ieri = datetime.date.today() - datetime.timedelta(days=1)
        s = self.proponi(self.area, data=ieri)
        ControlloGiornalieroMatrix.objects.all().delete()
        esegui_automatismi_giornalieri()
        self.p.refresh_from_db()
        self.assertEqual(self.p.store_id, self.a.id)
        self.assertEqual(SpostamentoPianificato.objects.get(pk=s.id).stato, 'proposto')

    def test_oggi_subito_spegni_e_annullamento(self):
        s = self.proponi(self.area, data=datetime.date.today())
        self.c(self.admin).post(f'/api/matrix/spostamenti/{s.id}/comunicazione/')
        self.p.refresh_from_db()
        self.assertEqual((self.p.store_id, self.p.ruolo_id), (self.b.id, self.dm.id))  # data di oggi: subito
        futura = datetime.date.today() + datetime.timedelta(days=30)
        s = self.proponi(self.area, data=futura, negozio=self.a)
        self.c(self.admin).post(f'/api/matrix/spostamenti/{s.id}/comunicazione/')
        self.assertEqual(self.c(self.admin).post(f'/api/matrix/spostamenti/{s.id}/comunicazione/').json()['stato'], 'proposto')  # spenta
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

    def test_mapping_previsionale(self):
        futura = datetime.date.today() + datetime.timedelta(days=20)
        s = self.proponi(self.area, data=futura, ruolo='TM')
        self.c(self.admin).post(f'/api/matrix/spostamenti/{s.id}/comunicazione/')
        url_b = f'/api/matrix/mapping-previsionale/{self.b.id}/'
        prima = self.c(self.admin).get(url_b, {'data': (futura - datetime.timedelta(days=1)).isoformat()}).json()
        self.assertEqual(prima['collaboratori'], [])  # fino al giorno prima non cambia
        dopo = self.c(self.admin).get(url_b, {'data': futura.isoformat()}).json()
        self.assertEqual([(c['cognome'], c['ruolo_nome'], c['arriva']) for c in dopo['collaboratori']], [('Rossi', 'Team Manager', True)])
        a = self.c(self.admin).get(f'/api/matrix/mapping-previsionale/{self.a.id}/', {'data': futura.isoformat()}).json()
        self.assertEqual([u['nome'] for u in a['usciti']], ['Rossi Anna'])
        self.p.refresh_from_db()
        self.assertEqual(self.p.store_id, self.a.id)  # in Kollegas non cambia nulla
        # Accessi: solo Admin e chi sblocca l'Admin.
        self.assertEqual(self.c(self.area).get(url_b).status_code, 403)
        self.c(self.admin).post('/api/matrix/accessi-previsionale/', {'utente': self.ho.id, 'accesso': True}, format='json')
        self.ho.refresh_from_db()
        self.assertEqual(self.c(self.ho).get(url_b).status_code, 200)

    def test_simulazioni_scadute_dopo_30_giorni(self):
        from django.utils import timezone
        from .models import Simulazione
        vecchia = Simulazione.objects.create(nome='Vecchia', creata_da=self.area)
        Simulazione.objects.filter(pk=vecchia.pk).update(aggiornata_il=timezone.now() - datetime.timedelta(days=31))
        Simulazione.objects.create(nome='Nuova', creata_da=self.area)
        nomi = [x['nome'] for x in self.c(self.area).get('/api/matrix/simulazioni/').json()]
        self.assertEqual(nomi, ['Nuova'])
        sid = Simulazione.objects.get().id
        self.assertEqual(self.c(self.admin).delete(f'/api/matrix/simulazioni/{sid}/').status_code, 404)  # solo chi l'ha creata
        self.assertEqual(self.c(self.area).delete(f'/api/matrix/simulazioni/{sid}/').status_code, 204)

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
