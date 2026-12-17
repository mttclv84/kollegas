from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from users.models import User

from .views import crea_avviso


@override_settings(PIN_AREA_RISERVATA=False)
class CampanellaTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='D', livello_accesso='admin')
        self.ho = User.objects.create_user(email='h@x.it', password='x', cognome='H', nome='O', livello_accesso='ho')
        self.base = User.objects.create_user(email='b@x.it', password='x', cognome='B', nome='A')

    def c(self, u):
        c = APIClient(); c.force_authenticate(u); return c

    def test_lampeggia_finche_non_visto(self):
        r = self.c(self.admin).post('/api/avvisi/', {'titolo': 'Novità', 'livelli': ['ho']}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.c(self.ho).get('/api/avvisi/').json()['da_vedere'], 1)
        self.assertEqual(self.c(self.base).get('/api/avvisi/').json()['da_vedere'], 0)  # non è per i Base
        self.c(self.ho).post('/api/avvisi/visti/')
        self.assertEqual(self.c(self.ho).get('/api/avvisi/').json()['da_vedere'], 0)

    def test_personale_e_solo_admin_crea(self):
        crea_avviso('Solo per te', utente=self.base)
        self.assertEqual(self.c(self.base).get('/api/avvisi/').json()['da_vedere'], 1)
        self.assertEqual(self.c(self.ho).get('/api/avvisi/').json()['da_vedere'], 0)
        self.assertEqual(self.c(self.ho).post('/api/avvisi/', {'titolo': 'x'}, format='json').status_code, 403)


    def test_avviso_a_una_persona(self):
        r = self.c(self.admin).get('/api/avvisi/persone/', {'q': 'b a'})
        self.assertEqual([x['id'] for x in r.data], [self.base.id])
        self.assertEqual(self.c(self.ho).get('/api/avvisi/persone/', {'q': 'b'}).status_code, 403)
        r = self.c(self.admin).post('/api/avvisi/', {'titolo': 'Per Base', 'utente': self.base.id, 'livelli': ['ho']}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.c(self.base).get('/api/avvisi/').json()['da_vedere'], 1)
        self.assertEqual(self.c(self.ho).get('/api/avvisi/').json()['da_vedere'], 0)
        inviati = self.c(self.admin).get('/api/avvisi/').json()['inviati']
        self.assertEqual([(i['titolo'], i['letto']) for i in inviati], [('Per Base', False)])
        self.c(self.base).post('/api/avvisi/visti/')
        self.assertTrue(self.c(self.admin).get('/api/avvisi/').json()['inviati'][0]['letto'])
