from django.core import mail
from django.test import TestCase
from rest_framework.test import APIClient

from stores.models import Area, Store
from users.models import Role, User

from .models import InvioEmail
from .testo import corpo_html


def utente(email, livello='store', **extra):
    return User.objects.create_user(email=email, password='x', cognome=extra.pop('cognome', 'C'), nome=extra.pop('nome', 'N'),
                                    livello_accesso=livello, **extra)


class TestoTest(TestCase):
    def test_formattazione_e_sicurezza(self):
        h = corpo_html('Ciao **Anna**\n\n- uno\n- [link](https://kollegas.it/x)\n\n<script>alert(1)</script>')
        self.assertIn('<strong>Anna</strong>', h)
        self.assertIn('<li>uno</li>', h)
        self.assertIn('href="https://kollegas.it/x"', h)
        self.assertNotIn('<script>', h)
        self.assertIn('&lt;script&gt;', h)


class PannelloTest(TestCase):
    def setUp(self):
        self.s1 = Store.objects.create(nome='Arese', comune='Arese', provincia='MI', codice_store='270', email_store='a@s.it')
        self.s2 = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', codice_store='280', email_store='r@s.it')
        area = Area.objects.create(numero=3)
        area.stores.add(self.s1)
        self.ruolo = Role.objects.create(nome='Store Manager')
        self.admin_u = utente('admin@primark.it', 'admin', nome='Mario', cognome='Admin')
        self.admin = APIClient(); self.admin.force_authenticate(self.admin_u)
        self.a = utente('anna@primark.it', 'store', store=self.s1, ruolo=self.ruolo, nome='Anna')
        self.b = utente('bea@primark.it', 'area', store=self.s2)
        utente('999@kollegas.it', 'store', store=self.s1)            # email finta: esclusa
        utente('spento@primark.it', 'store', store=self.s1, is_active=False)

    def dest(self, **filtri):
        return self.admin.post('/api/posta/destinatari/', {'filtri': filtri}, format='json').json()

    def test_solo_admin(self):
        c = APIClient(); c.force_authenticate(self.a)
        self.assertEqual(c.get('/api/posta/opzioni/').status_code, 403)
        self.assertEqual(c.post('/api/posta/invia/', {}, format='json').status_code, 403)

    def test_destinatari(self):
        self.assertEqual(self.dest()['totale'], 0)
        r = self.dest(livelli=['store'])
        self.assertEqual([p['email'] for p in r['elenco']], ['anna@primark.it'])
        self.assertEqual(r['esclusi'], 1)
        self.assertEqual(self.dest(aree=[Area.objects.get().id])['totale'], 1)
        self.assertEqual(self.dest(negozi=[self.s2.id])['totale'], 1)
        self.assertEqual(self.dest(ruoli=[self.ruolo.id], livelli=['area'])['totale'], 0)  # E tra categorie
        self.assertEqual(self.dest(livelli=['store'], utenti=[self.b.id])['totale'], 2)   # + persone singole

    def test_test_e_invio(self):
        r = self.admin.post('/api/posta/test/', {'oggetto': 'Prova', 'corpo': 'Ciao {nome}'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(mail.outbox[0].to, ['admin@primark.it'])
        self.assertIn('Ciao Mario', mail.outbox[0].body)
        filtri = {'livelli': ['store', 'area']}
        # Conferma con un numero sbagliato: non parte nulla.
        r = self.admin.post('/api/posta/invia/', {'oggetto': 'Avviso', 'corpo': 'Ciao {nome}', 'filtri': filtri, 'conferma': 5}, format='json')
        self.assertEqual(r.status_code, 409)
        r = self.admin.post('/api/posta/invia/', {'oggetto': 'Avviso', 'corpo': 'Ciao {nome}', 'filtri': filtri, 'conferma': 2}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(len(mail.outbox), 3)
        self.assertTrue(all(len(m.to) == 1 for m in mail.outbox))  # una email per persona
        self.assertIn('Ciao Anna', next(m for m in mail.outbox if m.to == ['anna@primark.it']).body)
        invio = InvioEmail.objects.get(test=False)
        self.assertEqual((invio.stato, invio.inviati, invio.falliti), ('completato', 2, 0))
        d = self.admin.get(f'/api/posta/invii/{invio.id}/').json()
        self.assertEqual(len(d['destinatari']), 2)

    def test_modelli(self):
        r = self.admin.post('/api/posta/modelli/', {'nome': 'Benvenuto', 'oggetto': 'Ciao', 'corpo': 'Testo'}, format='json')
        self.assertEqual(r.status_code, 201)
        mid = r.json()['id']
        self.admin.put(f'/api/posta/modelli/{mid}/', {'nome': 'Benvenuto', 'oggetto': 'Ciao!', 'corpo': 'Testo 2'}, format='json')
        self.assertEqual(self.admin.get('/api/posta/modelli/').json()[0]['oggetto'], 'Ciao!')
        self.assertEqual(self.admin.delete(f'/api/posta/modelli/{mid}/').status_code, 204)
