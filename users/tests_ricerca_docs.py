"""Ricerca dei disattivati e documenti caricati dagli HO (17/12/2026)."""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from users.models import User, UserDocument


class RicercaDisattivatiTest(TestCase):
    def setUp(self):
        self.ho = User.objects.create_user(email='ho@x.it', password='x', cognome='Capo', nome='Ufficio', livello_accesso='ho')
        User.objects.create_user(email='a@x.it', password='x', cognome='Rossi', nome='Mario')
        User.objects.create_user(email='d@x.it', password='x', cognome='Rossini', nome='Gioacchino', is_active=False)
        self.c = APIClient()
        self.c.force_authenticate(self.ho)

    def test_trova_solo_i_disattivati(self):
        r = self.c.get('/api/users/cerca-disattivati/', {'q': 'ross'})
        self.assertEqual([p['cognome'] for p in r.json()], ['Rossini'])

    def test_testo_troppo_corto(self):
        self.assertEqual(self.c.get('/api/users/cerca-disattivati/', {'q': 'r'}).json(), [])

    def test_elenco_attivi_invariato(self):
        r = self.c.get('/api/users/')
        dati = r.json()
        nomi = [u['cognome'] for u in (dati['results'] if isinstance(dati, dict) else dati)]
        self.assertNotIn('Rossini', nomi)


class DocumentiHOTest(TestCase):
    def setUp(self):
        self.ho = User.objects.create_user(email='ho@x.it', password='x', cognome='Capo', nome='Ufficio', livello_accesso='ho')
        self.ho2 = User.objects.create_user(email='ho2@x.it', password='x', cognome='Altro', nome='Ufficio', livello_accesso='ho')
        self.p = User.objects.create_user(email='p@x.it', password='x', cognome='Verdi', nome='Bruno')

    def _carica(self, chi):
        c = APIClient(); c.force_authenticate(chi)
        f = SimpleUploadedFile('doc.pdf', b'%PDF-1.4 prova', content_type='application/pdf')
        return c.post(f'/api/users/{self.p.id}/docs/', {'file': f, 'nome_file': 'doc.pdf'}, format='multipart')

    def test_ho_carica_e_si_vede_chi(self):
        self.assertEqual(self._carica(self.ho).status_code, 201)
        c = APIClient(); c.force_authenticate(self.ho2)
        self.assertEqual(c.get(f'/api/users/{self.p.id}/docs/').json()[0]['caricato_da'], 'ho@x.it')

    def test_ho_elimina_solo_i_propri(self):
        self._carica(self.ho)
        doc = UserDocument.objects.get()
        c2 = APIClient(); c2.force_authenticate(self.ho2)
        self.assertEqual(c2.delete(f'/api/docs/{doc.id}/').status_code, 403)
        c1 = APIClient(); c1.force_authenticate(self.ho)
        self.assertEqual(c1.delete(f'/api/docs/{doc.id}/').status_code, 204)
