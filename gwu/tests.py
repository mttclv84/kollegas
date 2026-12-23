import datetime

from django.test import TestCase, override_settings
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
        from .models import ComunicazioneDestinazioni  # conferma definitiva dell'Admin
        ComunicazioneDestinazioni.objects.create(edizione=p.edizione, provenienza=p.provenienza, data_nomina=p.data_nomina)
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

    def test_avvisi_apertura_valutazione(self):
        from avvisi.models import Avviso
        from avvisi.views import avvisi_di
        from .avvisi import avvisa_finestre
        recruiting = Role.objects.create(nome='Recruiting')
        ho_rec = User.objects.create_user(email='rec@x.it', password='x', cognome='Rec', nome='R', livello_accesso='ho', ruolo=recruiting)
        ho_altro = User.objects.create_user(email='ho@x.it', password='x', cognome='Ho', nome='H', livello_accesso='ho')
        self.assertEqual(avvisa_finestre(D(2027, 1, 18)), 0)  # apertura il 19/01 (nomina 28/02 − 40 giorni)
        self.assertEqual(avvisa_finestre(D(2027, 1, 19)), 1)
        self.assertEqual(avvisa_finestre(D(2027, 1, 20)), 0)  # una volta sola
        for u in (self.admin_u, self.area_u, ho_rec):
            titoli = [a.titolo for a in avvisi_di(u)]
            self.assertIn('GWU: aperta la valutazione dei percorsi con nomina il 28/02/2027', titoli)
        self.assertEqual(avvisi_di(ho_altro), [])
        testo = Avviso.objects.filter(livelli=['area']).first().testo
        self.assertIn('Persone: 2', testo)  # il dimesso non conta
        # finestra aperta da più di 7 giorni (es. all'attivazione): nessun avviso
        from .models import AvvisoAutomaticoGWU
        AvvisoAutomaticoGWU.objects.all().delete()
        self.assertEqual(avvisa_finestre(D(2027, 1, 27)), 0)

    def test_modelli_statici_finestre(self):
        from .avvisi import finestre_valutazione
        self.assertEqual(finestre_valutazione(D(2027, 1, 11)), [])
        f = finestre_valutazione(D(2027, 1, 12))[0]  # si apre fra 7 giorni: già pronta, non ancora aperta
        self.assertFalse(f['aperta'])
        f = finestre_valutazione(D(2027, 1, 20))[0]
        self.assertEqual((f['tipo'], f['apertura'], f['entro'], f['aperta'], f['edizioni']),
                         ('finale', D(2027, 1, 19), D(2027, 2, 2), True, ['12.26 INT']))
        self.assertEqual([p['cognome'] for p in f['persone']], ['Attesa', 'Pos'])  # il dimesso no
        self.assertIn('origine', f['persone'][0])
        self.assertEqual(finestre_valutazione(D(2027, 4, 1)), [])  # dopo il trasferimento
        self.assertEqual(self.admin.get('/api/posta/modelli-statici/gwu/').status_code, 200)
        self.assertEqual(self.area.get('/api/posta/modelli-statici/gwu/').status_code, 403)

    def test_disattivato_resta_ma_non_si_valuta(self):
        from .avvisi import finestre_valutazione
        from .valutazioni import stato_valutazione
        oggi = D(2027, 1, 20)
        self.assertTrue(stato_valutazione(self.attesa, oggi, None)['valuta_tm'])
        User.objects.filter(pk=self.attesa.utente_id).update(is_active=False)
        self.attesa.refresh_from_db()
        self.assertFalse(stato_valutazione(self.attesa, oggi, None)['valuta_tm'])
        self.assertEqual([p['cognome'] for p in finestre_valutazione(oggi)[0]['persone']], ['Pos'])
        # nella Full list resta
        self.assertIn('Attesa', [r['cognome'] for r in self.admin.get('/api/gwu/full-list/').json()])

    def test_avviso_fase_ra(self):
        from .avvisi import avvisa_finestre
        from .valutazioni import apertura_ra
        u = User.objects.create_user(email='est@x.it', password='x', cognome='Est', nome='E', store=self.s)
        p = PercorsoGWU.objects.create(utente=u, cognome='Est', nome='E', provenienza='EST', edizione='03.27',
                                       data_start=D(2027, 3, 1), data_nomina=D(2027, 9, 1))
        self.assertEqual(avvisa_finestre(apertura_ra(p)), 1)
        self.assertEqual(avvisa_finestre(apertura_ra(p)), 0)

    def test_comunicazione_solo_admin_acceso_spento(self):
        from unittest import mock
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 1, 20)):
            chiave = self.dest.gruppi(self.area_u)[0]['chiave']
            url = '/api/gwu/destinazioni/comunicazione/'
            self.assertEqual(self.area.post(url, {'chiave': chiave}, format='json').status_code, 403)
            self.admin.post('/api/gwu/destinazioni/blocca/', {'chiave': chiave}, format='json')  # anche se bloccata
            self.assertTrue(self.admin.post(url, {'chiave': chiave}, format='json').data['comunicazione'])
            self.assertTrue(self.dest.gruppi(self.area_u)[0]['comunicazione'])  # la vede l'Area Manager
            from avvisi.views import avvisi_di
            self.assertIn('GWU: destinazioni comunicate ai negozi (nomina 28/02/2027)', [a.titolo for a in avvisi_di(self.area_u)])
            self.assertFalse(self.admin.post(url, {'chiave': chiave}, format='json').data['comunicazione'])
            self.assertFalse(self.dest.gruppi(self.area_u)[0]['comunicazione'])

    def test_trasferimento_solo_dopo_comunicazione(self):
        from .models import ComunicazioneDestinazioni
        from .services import applica_automatismi
        b = Store.objects.create(nome='Brescia', comune='Brescia', provincia='BS', codice_store='278', email_store='b@s.it')
        self.pos.store_destinazione = b
        self.pos.save()
        applica_automatismi(self.pos, oggi=D(2027, 4, 2))  # scadenza passata, ma senza COMUNICAZIONE
        self.pos.refresh_from_db(); self.pos.utente.refresh_from_db()
        self.assertFalse(self.pos.trasferimento_applicato)
        self.assertEqual(self.pos.utente.store_id, self.s.id)
        ComunicazioneDestinazioni.objects.create(edizione='12.26', provenienza='INT', data_nomina=D(2027, 2, 28), inviata_da=self.admin_u)
        applica_automatismi(self.pos, oggi=D(2027, 4, 2))
        self.pos.refresh_from_db(); self.pos.utente.refresh_from_db()
        self.assertTrue(self.pos.trasferimento_applicato)
        self.assertEqual(self.pos.utente.store_id, b.id)

    def test_applica_scelte_della_simulazione(self):
        from unittest import mock
        from matrix.models import MossaSimulazione, Simulazione
        b = Store.objects.create(nome='Brescia', comune='Brescia', provincia='BS', codice_store='278', email_store='b@s.it')
        sim = Simulazione.objects.create(nome='Prova', creata_da=self.area_u, ritocchi={str(b.id): {'DM': 1}})
        MossaSimulazione.objects.create(simulazione=sim, utente=self.pos.utente, negozio_a=b)
        MossaSimulazione.objects.create(simulazione=sim, utente=self.neg.utente, negozio_a=b)  # negativo: non è un GWU da destinare
        Simulazione.objects.create(nome='Di un altro', creata_da=self.admin_u)
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 1, 20)):
            dati = self.area.get('/api/gwu/destinazioni/simulazioni/').json()
            self.assertEqual([x['nome'] for x in dati], ['Prova'])  # solo le proprie
            self.assertEqual([(g['cognome'], g['a'], g['applicabile']) for g in dati[0]['gwu']], [('Pos', 'Brescia', True)])
            self.assertEqual(len(dati[0]['altre']), 1)
            self.assertEqual(dati[0]['numeri'], [{'negozio_id': b.id, 'negozio': 'Brescia', 'codice': '278', 'ruolo': 'DM', 'delta': 1}])
            from stores.models import StoreCluster
            StoreCluster.objects.create(store=b, area_territoriale='nord', flusso='alto')
            negozi = {n['codice']: n for n in self.area.get('/api/gwu/destinazioni/negozi/').json()}
            self.assertEqual((negozi['278']['area_territoriale'], negozi['278']['flusso']), ('nord', 'alto'))
            self.assertEqual((negozi['278']['ideale_tm'], negozi['278']['tm']), (1, 0))
            chiave = dati[0]['gwu'][0]['chiave']
            self.assertEqual(self.area.get('/api/gwu/destinazioni/simulazioni/', {'chiave': 'altra'}).json()[0]['gwu'], [])
            self.assertEqual(len(self.area.get('/api/gwu/destinazioni/simulazioni/', {'chiave': chiave}).json()[0]['gwu']), 1)
            self.pos.refresh_from_db()
            self.assertIsNone(self.pos.store_destinazione_id)  # la simulazione da sola non cambia nulla
            r = self.area.post(f'/api/gwu/destinazioni/simulazioni/{sim.id}/applica/', {'chiave': chiave, 'utente': self.attesa.utente_id}, format='json')
            self.assertEqual(r.json()['applicate'], [])  # "Applica" su una persona che non è nella simulazione
            r = self.area.post(f'/api/gwu/destinazioni/simulazioni/{sim.id}/applica/', {'chiave': chiave, 'utente': self.pos.utente_id}, format='json')
            self.assertEqual(r.json()['applicate'], ['Pos X → Brescia'])
        self.pos.refresh_from_db(); self.attesa.refresh_from_db()
        self.assertEqual(self.pos.store_destinazione_id, b.id)
        self.assertIsNone(self.attesa.store_destinazione_id)  # non era nella simulazione: resta in attesa
        self.assertEqual(self.admin.post(f'/api/gwu/destinazioni/simulazioni/{sim.id}/applica/').status_code, 404)

    def test_tutto_chiuso_prima_della_finestra(self):
        from unittest import mock
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 1, 10)):  # si apre il 19/01
            g = self.dest.gruppi(self.admin_u)[0]
            self.assertFalse(g['modificabile'] or g['puo_bloccare'])
            self.assertEqual(self.admin.patch(f'/api/gwu/destinazioni/{self.pos.id}/', {'store_destinazione': self.s.id}, format='json').status_code, 403)
            self.assertEqual(self.admin.post('/api/gwu/destinazioni/blocca/', {'chiave': g['chiave']}, format='json').status_code, 403)
            self.assertEqual(self.admin.post('/api/gwu/destinazioni/comunicazione/', {'chiave': g['chiave']}, format='json').status_code, 403)

    def test_flusso_suggerito_solo_admin_sempre(self):
        from unittest import mock
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 1, 10)):  # edizione non ancora aperta
            url = f'/api/gwu/destinazioni/{self.pos.id}/'
            self.assertEqual(self.area.patch(url, {'store_consigliato': 'alto'}, format='json').status_code, 403)
            self.assertEqual(self.admin.patch(url, {'store_consigliato': 'alto'}, format='json').status_code, 200)
            self.assertEqual(self.admin.patch(url, {'store_consigliato': 'xx'}, format='json').status_code, 400)
        self.pos.refresh_from_db()
        self.assertEqual(self.pos.store_consigliato, 'alto')
        from .models import BloccoDestinazioni
        BloccoDestinazioni.objects.create(edizione='', provenienza='', data_nomina=D(2027, 2, 28), bloccato_da=self.admin_u)
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 1, 20)):
            self.assertEqual(self.admin.patch(f'/api/gwu/destinazioni/{self.pos.id}/', {'store_consigliato': 'basso'}, format='json').status_code, 403)

    def test_edizioni_con_la_stessa_scadenza_insieme(self):
        from unittest import mock
        u = User.objects.create_user(email='est@x.it', password='x', cognome='Est', nome='X', store=self.s)
        PercorsoGWU.objects.create(utente=u, cognome='Est', nome='X', provenienza='EST', edizione='9.26',
                                   data_start=D(2026, 9, 1), data_nomina=D(2027, 2, 28), esito_ra='positivo',
                                   esito_tm_training='positivo')
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 1, 20)):
            gruppi = self.dest.gruppi(self.admin_u)
            self.assertEqual(len(gruppi), 1)
            self.assertEqual([(e['edizione'], e['provenienza']) for e in gruppi[0]['edizioni']], [('9.26', 'EST'), ('12.26', 'INT')])
            self.assertEqual(len(gruppi[0]['persone']), 4)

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

    def test_full_list_e_analytics_solo_del_negozio_scelto(self):
        # 13/12/2026: al posto dello Storico, Full list e Analytics con le sole persone partite dal negozio scelto.
        self.bp_u.negozi_gestiti.set([self.s1, self.s2])
        self.assertTrue(self.bp.get('/api/gwu/accesso/').json()['full_list'])
        self.assertTrue(self.bp.get('/api/gwu/accesso/').json()['analytics'])
        self.bp_u._negozio_attivo = self.s1
        self.assertEqual([r['cognome'] for r in self.bp.get('/api/gwu/full-list/').json()], ['Est'])
        self.assertEqual([r['store_partenza'] for r in self.bp.get('/api/gwu/analytics/').json()['righe']], ['Arese'])
        analytics = self.bp.get('/api/gwu/analytics/').json()
        self.assertEqual(analytics['mio_negozio'], 'Arese')
        self.assertEqual(sorted(r['store_partenza'] for r in analytics['confronto_negozi']), ['Arese', 'Firenze'])
        self.assertNotIn('cognome', analytics['confronto_negozi'][0])  # nel confronto nessun dato personale
        self.bp_u._negozio_attivo = self.s2
        self.assertEqual([r['cognome'] for r in self.bp.get('/api/gwu/full-list/').json()], ['Altro'])
        self.assertEqual(self.bp.get('/api/gwu/full-list/excel/').status_code, 403)  # Excel solo Admin
        # Le valutazioni (in corso e storico insieme) per la Full list; dal 23/12/2026 anche l'SM valuta.
        self.bp_u._negozio_attivo = self.s1
        from unittest import mock
        with mock.patch('django.utils.timezone.localdate', return_value=D(2027, 1, 10)):
            tutte = self.bp.get('/api/gwu/valutazioni/', {'tutte': 1}).json()
            self.assertEqual([r['cognome'] for r in tutte], ['Est'])
            self.assertTrue(tutte[0]['valuta_ra'])
            User.objects.filter(pk=self.bp_u.pk).update(livello_accesso='storemgr')
            self.bp_u.livello_accesso = 'storemgr'
            self.assertTrue(self.bp.get('/api/gwu/valutazioni/', {'tutte': 1}).json()[0]['valuta_ra'])
            r = self.bp.post(f'/api/gwu/valutazioni/{self.est.id}/valuta/', {'fase': 'ra', 'esito': 'positivo'}, format='json')
            self.assertEqual(r.status_code, 200, r.content)
        # La sola lettura dell'SM lascia passare solo valutazione e sblocco GWU.
        from users.middleware import SolaLetturaMiddleware
        ok = SolaLetturaMiddleware.CONSENTITI_LETTURA
        self.assertTrue(ok.search('/api/gwu/valutazioni/12/valuta/'))
        self.assertTrue(ok.search('/api/gwu/valutazioni/12/sblocco/'))
        self.assertFalse(ok.search('/api/gwu/percorsi/12/'))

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
    """Analytics GWU: Admin, Area Manager e HO sempre (12/12/2026); gli altri solo se aggiunti dall'Admin."""

    def test_accesso(self):
        admin_u = User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A', livello_accesso='admin')
        ho_u = User.objects.create_user(email='h@x.it', password='x', cognome='H', nome='O', livello_accesso='ho')
        st_u = User.objects.create_user(email='s@x.it', password='x', cognome='S', nome='S', livello_accesso='store')
        admin, ho, st = APIClient(), APIClient(), APIClient()
        admin.force_authenticate(admin_u); ho.force_authenticate(ho_u); st.force_authenticate(st_u)
        PercorsoGWU.objects.create(cognome='X', nome='Y', provenienza='INT', edizione='11.26', esito_ra='na',
                                   data_start=D(2026, 11, 2), data_nomina=D(2027, 2, 1))
        self.assertEqual(len(admin.get('/api/gwu/analytics/').json()['righe']), 1)
        self.assertEqual(ho.get('/api/gwu/analytics/').status_code, 200)
        self.assertTrue(ho.get('/api/gwu/accesso/').json()['analytics'])
        self.assertEqual(ho.post('/api/gwu/analytics/accessi/', {'utente': ho_u.id, 'attivo': True}, format='json').status_code, 403)
        self.assertEqual(st.get('/api/gwu/analytics/').status_code, 403)
        admin.post('/api/gwu/analytics/accessi/', {'utente': st_u.id, 'attivo': True}, format='json')
        st_u.refresh_from_db(); st.force_authenticate(st_u)
        self.assertEqual(st.get('/api/gwu/analytics/').status_code, 200)
        admin.post('/api/gwu/analytics/accessi/', {'utente': st_u.id, 'attivo': False}, format='json')
        st_u.refresh_from_db(); st.force_authenticate(st_u)
        self.assertEqual(st.get('/api/gwu/analytics/').status_code, 403)


class FullListSolaVisioneTest(TestCase):
    """Full list GWU: tutte le edizioni (anche in corso), Area Manager e HO in sola consultazione,
    filtri, Excel solo Admin (12/12/2026)."""

    def setUp(self):
        self.s1 = Store.objects.create(nome='Arese', comune='Arese', provincia='MI', codice_store='270', email_store='a@s.it')
        self.s2 = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', codice_store='280', email_store='r@s.it')
        self.c = {}
        for liv in ('admin', 'ho', 'area', 'store'):
            u = User.objects.create_user(email=f'{liv}@x.it', password='x', cognome=liv, nome='X', livello_accesso=liv)
            self.c[liv] = APIClient(); self.c[liv].force_authenticate(u)
        oggi = timezone.localdate()
        vecchio = D(oggi.year - 2, 3, 10)
        self.p1 = PercorsoGWU.objects.create(cognome='Rossi', nome='Anna', provenienza='INT', edizione='03.24', fy='23/24',
                                             esito_ra='na', esito_tm_training='positivo', data_start=vecchio,
                                             data_nomina=D(oggi.year - 2, 7, 1), store_partenza=self.s1,
                                             note='nota interna', commento_tm='commento BP')
        self.p2 = PercorsoGWU.objects.create(cognome='Verdi', nome='Bea', provenienza='EST', edizione='03.24', fy='23/24',
                                             esito_ra='dimesso', data_start=vecchio, data_nomina=D(oggi.year - 2, 10, 1),
                                             store_partenza=self.s2)
        self.recente = PercorsoGWU.objects.create(cognome='Neri', nome='Ciro', provenienza='INT', esito_ra='na',
                                                  data_start=oggi, data_nomina=oggi + datetime.timedelta(days=100))

    def test_sola_consultazione(self):
        for liv in ('ho', 'area'):
            r = self.c[liv].get('/api/gwu/full-list/')
            self.assertEqual(r.status_code, 200)
            self.assertEqual({x['cognome'] for x in r.json()}, {'Rossi', 'Verdi', 'Neri'})  # anche in corso
            riga = next(x for x in r.json() if x['cognome'] == 'Rossi')
            self.assertNotIn('note', riga)
            self.assertNotIn('commento_tm', riga)
            accesso = self.c[liv].get('/api/gwu/accesso/').json()
            self.assertTrue(accesso['full_list'])
            self.assertFalse(accesso['sezione'])
            self.assertFalse(accesso['excel_full_list'])
            # Nessuna azione: niente elenco di lavoro, modifiche, eliminazioni, Excel.
            self.assertEqual(self.c[liv].get('/api/gwu/percorsi/').status_code, 403)
            self.assertEqual(self.c[liv].patch(f'/api/gwu/percorsi/{self.recente.id}/', {'note': 'x'}, format='json').status_code, 403)
            self.assertEqual(self.c[liv].delete(f'/api/gwu/percorsi/{self.p1.id}/').status_code, 403)
            self.assertEqual(self.c[liv].post('/api/gwu/full-list/', {}).status_code, 403)
            self.assertEqual(self.c[liv].get('/api/gwu/full-list/excel/').status_code, 403)
            self.assertEqual(self.c[liv].get(f'/api/gwu/percorsi/{self.recente.id}/crescita/').status_code, 200)
        self.assertEqual(self.c['store'].get('/api/gwu/full-list/').status_code, 403)
        self.assertEqual(next(x for x in self.c['admin'].get('/api/gwu/full-list/').json() if x['cognome'] == 'Rossi')['note'], 'nota interna')

    def test_filtri_ed_excel(self):
        get = lambda **p: {x['cognome'] for x in self.c['ho'].get('/api/gwu/full-list/', p).json()}
        self.assertEqual(get(stato='in_corso'), {'Neri'})
        self.assertEqual(get(stato='storico'), {'Rossi', 'Verdi'})
        self.assertEqual(get(provenienza='EST'), {'Verdi'})
        self.assertEqual(get(esito='positivo'), {'Rossi'})
        self.assertEqual(get(esito='dimesso'), {'Verdi'})
        self.assertEqual(get(partenza=self.s1.id), {'Rossi'})
        self.assertEqual(get(q='ver'), {'Verdi'})
        self.assertEqual(get(profilo='senza'), {'Rossi', 'Verdi', 'Neri'})
        self.assertEqual(get(nomina=f'{self.p1.data_nomina.year}-07'), {'Rossi'})
        r = self.c['admin'].get('/api/gwu/full-list/excel/', {'provenienza': 'INT'})
        self.assertEqual(r.status_code, 200)
        import io, openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        self.assertEqual(ws.max_row, 3)  # intestazione + Rossi + Neri


@override_settings(PIN_AREA_RISERVATA=True)
class PinAreaEHSTest(TestCase):
    """Area EHS: stesso PIN dell'Area Riservata per tutti, tranne i fornitori (12/12/2026).
    Qui servono token veri: force_authenticate salterebbe il controllo, che sta nell'autenticazione."""

    def _client(self, livello):
        from rest_framework_simplejwt.tokens import RefreshToken
        u = User.objects.create_user(email=f'{livello}@x.it', password='x', cognome=livello, nome='X', livello_accesso=livello)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(u).access_token}')
        return c

    def test_pin_in_ehs(self):
        c = self._client('store')
        r = c.get('/api/ehs/calendario/')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.data['code'], 'pin_richiesto')
        self.assertTrue(c.get('/api/gwu/pin/').json()['serve_in_ehs'])
        # Fuori dall'area EHS nessun PIN; esenti i contatori e le pagine fuori area.
        self.assertEqual(c.get('/api/me/').status_code, 200)
        self.assertNotEqual(c.get('/api/ehs/mansioni/').status_code, 403)
        chiave = c.post('/api/gwu/pin/crea/', {'pin': '482917', 'conferma': '482917'}, format='json').data['chiave']
        self.assertEqual(c.get('/api/ehs/calendario/', HTTP_X_PIN=chiave).status_code, 200)

    def test_fornitore_senza_pin(self):
        c = self._client('fornitore')
        self.assertNotEqual(c.get('/api/ehs/calendario/').status_code, 403)
        self.assertFalse(c.get('/api/gwu/pin/').json()['serve_in_ehs'])


from django.test import override_settings  # noqa: E402
from .models import RichiestaResetPin  # noqa: E402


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
        # L'Admin non azzera mai il proprio PIN (né con la password): lo fa un altro Admin.
        admin.post('/api/gwu/pin/crea/', {'pin': '482917', 'conferma': '482917'}, format='json')
        self.assertEqual(admin.post('/api/gwu/pin/dimenticato/', {'password': 'pw-admin'}, format='json').status_code, 201)
        self.assertTrue(admin.get('/api/gwu/pin/').data['ha_pin'])
        self.assertEqual(admin.get('/api/gwu/pin/richieste/').data, [])
        propria = RichiestaResetPin.objects.get(utente=self.admin, stato='pending')
        self.assertEqual(admin.post(f'/api/gwu/pin/richieste/{propria.id}/', {}, format='json').status_code, 403)
        self.assertEqual(admin.post('/api/gwu/pin/azzera/', {'utente': self.admin.id}, format='json').status_code, 403)
        altro = User.objects.create_user(email='a2@x.it', password='x', cognome='B', nome='B', livello_accesso='admin')
        c2 = APIClient(); c2.force_authenticate(altro)
        self.assertEqual(c2.post(f'/api/gwu/pin/richieste/{propria.id}/', {}, format='json').status_code, 200)
        self.assertFalse(admin.get('/api/gwu/pin/').data['ha_pin'])


@override_settings(PIN_AREA_RISERVATA=True)
class PinIngressoAdminTest(TestCase):
    """Admin e Admin EHS (13/12/2026): dopo la password serve il PIN per entrare in tutta Kollegas."""

    def _client(self, livello):
        from rest_framework_simplejwt.tokens import RefreshToken
        u = User.objects.create_user(email=f'{livello}@x.it', password='x', cognome=livello, nome='X', livello_accesso=livello)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(u).access_token}')
        return c

    def test_admin_e_admin_ehs_senza_pin_fermi_ovunque(self):
        for livello in ('admin', 'admin_ehs'):
            c = self._client(livello)
            r = c.get('/api/eventi/')
            self.assertEqual(r.status_code, 403, livello)
            self.assertEqual(r.data['code'], 'pin_richiesto')
            # Per entrare restano libere solo le chiamate del PIN e il proprio profilo.
            self.assertEqual(c.get('/api/me/').status_code, 200)
            stato = c.get('/api/gwu/pin/').json()
            self.assertTrue(stato['serve_all_ingresso'])
            chiave = c.post('/api/gwu/pin/crea/', {'pin': '482917', 'conferma': '482917'}, format='json').data['chiave']
            self.assertEqual(c.get('/api/eventi/', HTTP_X_PIN=chiave).status_code, 200)

    def test_altri_profili_senza_pin_fuori_dalle_aree(self):
        c = self._client('ho')
        self.assertEqual(c.get('/api/eventi/').status_code, 200)
        self.assertFalse(c.get('/api/gwu/pin/').json()['serve_all_ingresso'])
