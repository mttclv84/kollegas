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


class DocumentiNegozio24OreTest(TestCase):
    """17/12/2026: il negozio elimina un documento solo entro 24 ore; l'Admin sempre."""
    def setUp(self):
        from stores.models import Store
        self.negozio = Store.objects.create(nome='Arese 270', comune='Arese', provincia='MI', email_store='s@s.it')
        self.store = User.objects.create_user(email='st@x.it', password='x', cognome='S', nome='T', livello_accesso='store', store=self.negozio)
        self.admin = User.objects.create_user(email='ad@x.it', password='x', cognome='A', nome='D', livello_accesso='admin')
        self.p = User.objects.create_user(email='p@x.it', password='x', cognome='Verdi', nome='Bruno', store=self.negozio)

    def _doc(self):
        c = APIClient(); c.force_authenticate(self.store)
        f = SimpleUploadedFile('doc.pdf', b'%PDF-1.4 prova', content_type='application/pdf')
        c.post(f'/api/users/{self.p.id}/docs/', {'file': f, 'nome_file': 'doc.pdf'}, format='multipart')
        return UserDocument.objects.latest('id')

    def test_entro_e_oltre_24_ore(self):
        from datetime import timedelta
        from django.utils import timezone
        c = APIClient(); c.force_authenticate(self.store)
        d = self._doc()
        self.assertEqual(c.delete(f'/api/docs/{d.id}/').status_code, 204)
        d = self._doc()
        UserDocument.objects.filter(pk=d.pk).update(created_at=timezone.now() - timedelta(hours=25))
        r = c.delete(f'/api/docs/{d.id}/')
        self.assertEqual(r.status_code, 403)
        self.assertIn('Admin', r.json()['detail'])
        a = APIClient(); a.force_authenticate(self.admin)
        self.assertEqual(a.delete(f'/api/docs/{d.id}/').status_code, 204)


class FotoTest(TestCase):
    def setUp(self):
        from stores.models import Store
        self.negozio = Store.objects.create(nome='Arese 270', comune='Arese', provincia='MI', email_store='s@s.it')
        self.altro = Store.objects.create(nome='Bari 284', comune='Bari', provincia='BA', email_store='b@s.it')
        self.store = User.objects.create_user(email='st@x.it', password='x', cognome='S', nome='T', livello_accesso='store', store=self.negozio)
        self.p = User.objects.create_user(email='p@x.it', password='x', cognome='Verdi', nome='Bruno', store=self.negozio)
        self.q = User.objects.create_user(email='q@x.it', password='x', cognome='Neri', nome='Ada', store=self.altro)

    def _png(self):
        from io import BytesIO
        from PIL import Image
        b = BytesIO(); Image.new('RGB', (900, 600), 'red').save(b, 'PNG')
        return SimpleUploadedFile('f.png', b.getvalue(), content_type='image/png')

    def test_store_cambia_foto_del_suo_negozio(self):
        c = APIClient(); c.force_authenticate(self.store)
        r = c.post(f'/api/users/{self.p.id}/foto/', {'foto': self._png()}, format='multipart')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()['foto'].startswith('/media/foto_utenti/'))
        self.p.refresh_from_db()
        from PIL import Image
        self.assertLessEqual(max(Image.open(self.p.foto.open('rb')).size), 400)
        self.assertEqual(c.post(f'/api/users/{self.q.id}/foto/', {'foto': self._png()}, format='multipart').status_code, 403)


class ChiediEliminazioneTest(DocumentiNegozio24OreTest):
    """Dopo 24 ore il negozio chiede all'Admin; l'Admin approva o rifiuta; avvisi in campanella."""
    def test_entro_e_oltre_24_ore(self):
        pass  # già coperto dalla classe madre

    def test_richiesta_e_approvazione(self):
        from datetime import timedelta
        from django.utils import timezone
        from avvisi.models import Avviso
        d = self._doc()
        UserDocument.objects.filter(pk=d.pk).update(created_at=timezone.now() - timedelta(hours=30))
        s = APIClient(); s.force_authenticate(self.store)
        self.assertEqual(s.post(f'/api/docs/{d.id}/chiedi-eliminazione/', {'motivo': ''}, format='json').status_code, 400)
        r = s.post(f'/api/docs/{d.id}/chiedi-eliminazione/', {'motivo': 'Caricato per errore'}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(s.post(f'/api/docs/{d.id}/chiedi-eliminazione/', {'motivo': 'x'}, format='json').status_code, 400)
        self.assertTrue(s.get(f'/api/users/{self.p.id}/docs/').json()[0]['eliminazione_richiesta'])
        self.assertTrue(Avviso.objects.filter(livelli=['admin']).exists())
        a = APIClient(); a.force_authenticate(self.admin)
        rid = a.get('/api/richieste-eliminazione-documenti/').json()[0]['id']
        self.assertEqual(a.post(f'/api/richieste-eliminazione-documenti/{rid}/', {'azione': 'approva'}, format='json').status_code, 200)
        self.assertFalse(UserDocument.objects.filter(pk=d.pk).exists())
        self.assertTrue(Avviso.objects.filter(utente=self.store).exists())
