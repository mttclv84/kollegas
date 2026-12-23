from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from users.models import User

from .models import ArgomentoGuida

def png():
    """Immagine PNG minima valida, per provare il caricamento dello screenshot."""
    from io import BytesIO
    from PIL import Image
    buf = BytesIO()
    Image.new('RGB', (2, 2), 'white').save(buf, 'PNG')
    return buf.getvalue()


class GuidaTest(TestCase):
    def _client(self, livello):
        c = APIClient()
        c.force_authenticate(User.objects.create_user(email=f'{livello}@g.it', password='x', cognome='X', nome='Y',
                                                      livello_accesso=livello))
        return c

    def test_contenuto_iniziale_per_area(self):
        titoli = [a['titolo'] for a in self._client('area').get('/api/guida/').json()]
        self.assertEqual(titoli[0], 'Primo accesso e password')
        self.assertEqual(len(titoli), 10)  # + Area Riservata e PIN (11/12/2026)
        store = self._client('store').get('/api/guida/').json()
        self.assertEqual((len(store), store[2]['titolo']), (16, 'Iscrivere le persone a una formazione'))
        bp = next(x for x in store if x['titolo'] == 'P&C BP: lavorare su più negozi')
        self.assertIn('**P&C BP**', bp['contenuto'])
        self.assertEqual(store[-4]['titolo'], 'Retail Assistant')
        self.assertEqual(store[-1]['titolo'], 'P&C BP: reset password dei negozi')  # 23/12/2026
        titoli_store = [x['titolo'] for x in store]
        self.assertEqual(titoli_store[titoli_store.index('Panel Formazione EHS') + 1], 'EHS: registrare una formazione già svolta')
        self.assertTrue(all(x['immagine_percorso'] for x in store[:9]))
        forn = self._client('fornitore').get('/api/guida/').json()
        self.assertEqual((len(forn), forn[2]['titolo']), (11, 'Rispondere a una richiesta'))
        self.assertEqual(sum(1 for x in forn if x['immagine_percorso']), 10)  # 10 dal 17/12/2026: immagine dei Simboli
        ehs = self._client('admin_ehs')
        self.assertEqual(len(ehs.get('/api/guida/').json()), 11)  # di default la guida fornitore
        self.assertEqual(len(ehs.get('/api/guida/', {'profilo': 'store'}).json()), 16)
        # Il People&Culture legge la guida dello Store.
        self.assertEqual(len(self._client('pc').get('/api/guida/').json()), 16)
        self.assertEqual(len(self._client('pcbp').get('/api/guida/').json()), 16)
        self.assertEqual(len(ehs.get('/api/guida/', {'profilo': 'ho'}).json()), 11)  # altri profili no
        primo = ehs.get('/api/guida/').json()[0]['id']
        self.assertEqual(ehs.post('/api/guida/', {'profilo': 'store', 'titolo': 'X'}, format='json').status_code, 403)
        self.assertEqual(ehs.patch(f'/api/guida/{primo}/', {'titolo': 'X'}, format='json').status_code, 403)
        self.assertEqual(ehs.delete(f'/api/guida/{primo}/').status_code, 403)
        ho = self._client('ho').get('/api/guida/').json()
        self.assertEqual((len(ho), ho[2]['titolo']), (11, 'Creare una formazione'))
        self.assertTrue(all(x['immagine_percorso'] for x in ho[:9]))  # l'ultimo argomento è senza screenshot
        testi = {x['titolo']: x['contenuto'] for x in ho}
        self.assertIn('solo le formazioni create da te', testi['Creare una formazione'])
        self.assertIn('profilo **Base**', testi['Gestione Account'])
        self.assertIn('**creata da te**', testi['Richieste di Modifica'])
        self.assertIn("solo l'Admin può eliminarli", testi['Report: Completamento, Dettaglio e Mapping'])
        self.assertIn('Non vedo il pulsante Elimina', testi['Eccezioni Calendario e domande frequenti'])

    def test_solo_admin_modifica_e_gli_altri_vedono_gli_attivi(self):
        admin, area = self._client('admin'), self._client('area')
        self.assertEqual(area.post('/api/guida/', {'profilo': 'area', 'titolo': 'X'}, format='json').status_code, 403)
        r = admin.post('/api/guida/', {'profilo': 'area', 'titolo': 'Nuovo argomento', 'contenuto': 'Testo',
                                       'immagine': SimpleUploadedFile('s.png', png(), content_type='image/png')},
                       format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        nuovo = ArgomentoGuida.objects.get(pk=r.data['id'])
        self.assertEqual(nuovo.ordine, 11)  # in coda ai 10 esistenti
        self.assertTrue(r.data['immagine_percorso'].startswith('guida/'))
        self.assertEqual(self.client.get(f"/media/{r.data['immagine_percorso']}").status_code, 200)  # pubblica
        self.assertIn('Nuovo argomento', [a['titolo'] for a in area.get('/api/guida/').json()])
        self.assertEqual(admin.patch(f'/api/guida/{nuovo.id}/', {'attivo': False}, format='json').status_code, 200)
        self.assertNotIn('Nuovo argomento', [a['titolo'] for a in area.get('/api/guida/').json()])
        self.assertIn('Nuovo argomento', [a['titolo'] for a in admin.get('/api/guida/', {'profilo': 'area'}).json()])
        self.assertEqual(area.delete(f'/api/guida/{nuovo.id}/').status_code, 403)
        self.assertEqual(admin.delete(f'/api/guida/{nuovo.id}/').status_code, 204)
