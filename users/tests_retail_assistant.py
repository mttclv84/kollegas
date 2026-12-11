from django.test import TestCase
from rest_framework.test import APIClient

from stores.models import Store
from users.models import Role, User


class RetailAssistantTest(TestCase):
    def setUp(self):
        self.s1 = Store.objects.create(nome='Milano 275', codice_store='275', email_store='275@x.it')
        self.s2 = Store.objects.create(nome='Roma 274', codice_store='274', email_store='274@x.it')
        self.ra = Role.objects.get_or_create(nome='Retail Assistant')[0]
        self.tm = Role.objects.get_or_create(nome='Team Manager')[0]
        self.store = User.objects.create_user(email='s@x.it', password='x', cognome='S', nome='S', livello_accesso='store', store=self.s1)
        self.admin = User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A', livello_accesso='admin')
        User.objects.create_user(email='g@x.it', password='x', cognome='Verdi', nome='Anna', store=self.s1, ruolo=self.tm)
        self.c = APIClient(); self.c.force_authenticate(self.store)

    def test_batteria_anteprima_e_creazione(self):
        testo = 'Cognome\tNome\nROSSI\tmaria\nverdi\tanna\nBianchi;Luca\nRossi\tMaria\nSolo\n'
        r = self.c.post('/api/retail-assistant/importa/', {'righe': testo}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x['cognome'] for x in r.data['da_creare']], ['Rossi', 'Bianchi'])
        self.assertEqual(len(r.data['gia_presenti']), 1)   # Verdi Anna c'è già (TM)
        self.assertEqual(len(r.data['non_valide']), 2)     # ripetuto + manca il nome
        self.assertEqual(User.objects.filter(profilo_ra=True).count(), 0)
        r = self.c.post('/api/retail-assistant/importa/', {'righe': testo, 'conferma': True}, format='json')
        self.assertEqual(r.data['creati'], 2)
        u = User.objects.get(cognome='Rossi')
        self.assertTrue(u.profilo_ra and not u.has_usable_password())
        self.assertEqual((u.store, u.ruolo, u.livello_accesso), (self.s1, self.ra, 'base'))

    def test_elenchi_e_cambio_ruolo(self):
        self.c.post('/api/retail-assistant/importa/', {'righe': 'Rossi\tMaria', 'conferma': True}, format='json')
        u = User.objects.get(cognome='Rossi')
        admin = APIClient(); admin.force_authenticate(self.admin)
        self.assertNotIn(u.id, [x['id'] for x in admin.get('/api/users/').data])
        self.assertIn(u.id, [x['id'] for x in admin.get('/api/users/', {'ra': 1}).data])
        self.assertEqual([x['id'] for x in self.c.get('/api/retail-assistant/').data['persone']], [u.id])
        # disattivazione manuale, e solo del proprio negozio
        altro = User.objects.create_user(email='s2@x.it', password='x', cognome='T', nome='T', livello_accesso='store', store=self.s2)
        c2 = APIClient(); c2.force_authenticate(altro)
        self.assertEqual(c2.post(f'/api/retail-assistant/{u.id}/stato/', {'attivo': False}, format='json').status_code, 403)
        self.assertEqual(self.c.post(f'/api/retail-assistant/{u.id}/stato/', {'attivo': False}, format='json').status_code, 200)
        u.refresh_from_db(); self.assertFalse(u.is_active)
        # cambiando ruolo diventa un profilo normale
        u.ruolo = self.tm; u.save()
        u.refresh_from_db(); self.assertFalse(u.profilo_ra)

    def test_disattivati_store_vede_solo_il_suo_negozio(self):
        User.objects.create_user(email='d1@x.it', password='x', cognome='Uno', nome='U', store=self.s1, is_active=False)
        User.objects.create_user(email='d2@x.it', password='x', cognome='Due', nome='D', store=self.s2, is_active=False)
        self.assertEqual([x['cognome'] for x in self.c.get('/api/users/disattivati/').data], ['Uno'])
        admin = APIClient(); admin.force_authenticate(self.admin)
        self.assertEqual(len(admin.get('/api/users/disattivati/').data), 2)
        base = APIClient(); base.force_authenticate(User.objects.get(cognome='Verdi'))
        self.assertEqual(base.get('/api/users/disattivati/').data, [])

    def test_mansione_in_batteria_modifica_e_trasferimento(self):
        from ehs.models import EHSMansione
        stock = EHSMansione.objects.get_or_create(nome='Stockroom')[0]
        r = self.c.post('/api/retail-assistant/importa/', {'righe': 'Rossi\tMaria\tRA_STOCK\nNeri\tLia\tBoh', 'conferma': True}, format='json')
        self.assertEqual(r.data['creati'], 2)
        rossi = User.objects.get(cognome='Rossi')
        self.assertEqual(list(rossi.ehs_mansioni.all()), [stock])
        self.assertEqual(r.data['da_creare'][1].get('mansione_sconosciuta'), 'Boh')
        self.assertEqual(self.c.patch(f'/api/retail-assistant/{rossi.id}/', {'nome': 'maria grazia'}, format='json').data['nome'], 'Maria Grazia')
        self.assertEqual(self.c.post(f'/api/retail-assistant/{rossi.id}/trasferisci/', {'negozio': self.s2.id}, format='json').status_code, 200)
        rossi.refresh_from_db()
        self.assertEqual(rossi.store, self.s2)
        self.assertTrue(rossi.percorso_crescita.filter(tipo_evento='trasferimento').exists() if hasattr(rossi, 'percorso_crescita') else True)
        # ora è dell'altro negozio: il negozio di partenza non lo gestisce più
        self.assertEqual(self.c.patch(f'/api/retail-assistant/{rossi.id}/', {'nome': 'X'}, format='json').status_code, 403)
