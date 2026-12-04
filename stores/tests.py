import io

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Store

User = get_user_model()


class PasswordPortaleTest(TestCase):
    def setUp(self):
        self.store = Store.objects.create(nome='Caserta 280', comune='Caserta', provincia='CE',
                                          codice_store='280', email_store='manager280@x.it',
                                          portale_password='segreta')

    def _get(self, livello, url):
        utente, _ = User.objects.get_or_create(
            email=f'{livello}@x.it', defaults={'cognome': livello, 'nome': 'x', 'livello_accesso': livello})
        c = APIClient()
        c.force_authenticate(utente)
        return c.get(url).json()

    def test_password_visibile_solo_ad_admin_e_ho(self):
        for livello in ('base', 'store', 'fornitore', 'area', 'admin_ehs'):
            lista = self._get(livello, '/api/stores/')['results']
            self.assertNotIn('portale_password', lista[0], livello)
            self.assertNotIn('portale_password', self._get(livello, f'/api/stores/{self.store.id}/'), livello)
        self.assertEqual(self._get('admin', '/api/stores/')['results'][0]['portale_password'], 'segreta')
        self.assertEqual(self._get('ho', f'/api/stores/{self.store.id}/')['portale_password'], 'segreta')

    def test_imposta_password_store(self):
        call_command('imposta_password_store', password='Nuova01!', stdout=io.StringIO())
        self.store.refresh_from_db()
        self.assertEqual(self.store.portale_password, 'segreta')  # prova: nulla salvato
        call_command('imposta_password_store', password='Nuova01!', applica=True, stdout=io.StringIO())
        self.store.refresh_from_db()
        account = User.objects.get(email='manager280@x.it')
        self.assertEqual(self.store.portale_password, 'Nuova01!')
        self.assertTrue(account.check_password('Nuova01!'))
        self.assertEqual(account.livello_accesso, 'store')


class ProfiloStorePersonaleTest(TestCase):
    """Un P&C Business Partner con un proprio profilo Store sullo stesso negozio del profilo del negozio."""

    def setUp(self):
        from users.models import Role
        self.store = Store.objects.create(nome='Milano Via Torino 275', comune='Milano', provincia='MI',
                                          codice_store='275', email_store='manager275@x.it')
        self.negozio = User.objects.create_user(email='manager275@x.it', password='x', cognome='Milano Via Torino 275',
                                                nome='', livello_accesso='store', store=self.store)
        self.pnc = User.objects.create_user(email='sm275@x.it', password='x', cognome='Bianchi', nome='Carla',
                                            livello_accesso='store', store=self.store,
                                            ruolo=Role.objects.create(nome='Store Manager'))
        self.persona = User.objects.create_user(email='p@x.it', password='x', cognome='Rossi', nome='Giulia',
                                                store=self.store, ruolo=Role.objects.get(nome='Store Manager'))
        self.admin = User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A', livello_accesso='admin')

    def _client(self, utente):
        c = APIClient()
        c.force_authenticate(utente)
        return c

    def test_profilo_del_negozio_si_modifica_solo_da_gestione_store(self):
        admin = self._client(self.admin)
        r = admin.patch(f'/api/users/{self.negozio.id}/', {'email': 'altra@x.it'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(admin.delete(f'/api/users/{self.negozio.id}/').status_code, 400)
        # Password e dati non legati al negozio restano modificabili.
        self.assertEqual(admin.patch(f'/api/users/{self.negozio.id}/', {'commento_mapping': 'x'},
                                     format='json').status_code, 200)
        lista = {u['id']: u['profilo_negozio'] for u in admin.get('/api/users/').json()}
        self.assertTrue(lista[self.negozio.id])
        self.assertFalse(lista[self.pnc.id])
        # Il profilo Store personale (es. di un BP) si può ancora cambiare, anche di livello.
        r = admin.patch(f'/api/users/{self.pnc.id}/', {'livello_accesso': 'pcbp'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)

    def test_modificare_il_negozio_aggiorna_solo_il_profilo_del_negozio(self):
        r = self._client(self.admin).patch(f'/api/stores/{self.store.id}/', {'email_store': 'nuova275@x.it'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.negozio.refresh_from_db()
        self.pnc.refresh_from_db()
        self.assertEqual(self.negozio.email, 'nuova275@x.it')
        self.assertEqual((self.pnc.email, self.pnc.cognome, self.pnc.nome), ('sm275@x.it', 'Bianchi', 'Carla'))
        self.assertEqual(User.objects.filter(livello_accesso='store', store=self.store).count(), 2)

    def test_entrambi_vedono_le_stesse_persone(self):
        def persone(utente):
            dati = self._client(utente).get('/api/users/').json()
            return {u['email'] for u in (dati['results'] if isinstance(dati, dict) else dati)}
        self.assertEqual(persone(self.negozio), persone(self.pnc))
        self.assertIn('p@x.it', persone(self.pnc))

    def test_il_profilo_store_non_e_una_persona_nel_mapping(self):
        dati = self._client(self.pnc).get(f'/api/stores/{self.store.id}/mapping/').json()
        email = {u['email'] for u in dati['collaboratori']}
        self.assertIn('p@x.it', email)
        self.assertNotIn('sm275@x.it', email)


class CompletamentoZoomTest(TestCase):
    def test_zoom_corsi_fatti_per_persona(self):
        from datetime import date, time
        from events.models import AttivitaCatalogo, Evento, Host
        from participants.models import Iscrizione
        from users.models import Role

        negozio = Store.objects.create(nome='Firenze', comune='Firenze', provincia='FI', email_store='fi@x.it')
        altro = Store.objects.create(nome='Roma', comune='Roma', provincia='RM', email_store='rm@x.it')
        tm = Role.objects.create(nome='Team Manager')
        anna = User.objects.create_user(email='anna@x.it', password='x', cognome='Rossi', nome='Anna',
                                        store=negozio, ruolo=tm)
        User.objects.create_user(email='bruno@x.it', password='x', cognome='Verdi', nome='Bruno',
                                 store=negozio, ruolo=Role.objects.create(nome='Cassiere'))
        corso = AttivitaCatalogo.objects.create(nome='GWU RA-TM / Valutazione e Feedback | OBBLIGATORIO', tipologia='ld')
        evento = Evento.objects.create(data=date(2026, 1, 10), ora_inizio=time(9), ora_fine=time(13), attivita=corso,
                                       host=Host.objects.create(descrizione='T', posizione='interno'))
        Iscrizione.objects.create(evento=evento, user=anna, stato='partecipato')

        c = APIClient()
        c.force_authenticate(User.objects.create_user(email='s@x.it', password='x', cognome='S', nome='S',
                                                      livello_accesso='store', store=negozio))
        r = c.get(f'/api/stores/{negozio.id}/completamento/zoom/').json()
        self.assertEqual([u['cognome'] for u in r['utenti']], ['Rossi'])  # solo GWU RA-TM e TM
        self.assertEqual(r['corsi'][0]['nome_breve'], 'Valutazione e Feedback')
        self.assertEqual(r['utenti'][0]['fatti'], [corso.id])
        self.assertEqual(c.get(f'/api/stores/{altro.id}/completamento/zoom/').status_code, 403)
        # Iscritta (non ancora svolto) a un altro corso: compare la data dell'aula.
        corso2 = AttivitaCatalogo.objects.create(nome='GWU RA-TM / Report&Sistemi | OBBLIGATORIO', tipologia='ld')
        ev2 = Evento.objects.create(data=date(2026, 12, 3), ora_inizio=time(9), ora_fine=time(13), attivita=corso2,
                                    host=Host.objects.first())
        Iscrizione.objects.create(evento=ev2, user=anna, stato='iscritto')
        r = c.get(f'/api/stores/{negozio.id}/completamento/zoom/').json()
        self.assertEqual(r['utenti'][0]['iscritti'], {str(corso2.id): '2026-12-03'})


class ProgrammiCompletamentoTest(TestCase):
    """GWU TM-DM: target i Department Manager; con le vecchie aule separate vale il percorso completo."""

    def setUp(self):
        from datetime import date, time
        from events.models import AttivitaCatalogo, Evento, Host
        from participants.models import Iscrizione
        from users.models import Role
        from .models import Area

        self.negozio = Store.objects.create(nome='Firenze', comune='Firenze', provincia='FI', email_store='fi@x.it')
        Area.objects.create(numero=1).stores.add(self.negozio)
        dm = Role.objects.create(nome='Department Manager')
        anna = User.objects.create_user(email='a@x.it', password='x', cognome='Rossi', nome='Anna', store=self.negozio, ruolo=dm)
        bruno = User.objects.create_user(email='b@x.it', password='x', cognome='Verdi', nome='Bruno', store=self.negozio, ruolo=dm)
        tm = User.objects.create_user(email='t@x.it', password='x', cognome='Neri', nome='Tea', store=self.negozio,
                                      ruolo=Role.objects.create(nome='Team Manager'))
        host = Host.objects.create(descrizione='T', posizione='interno')
        aule = []
        for n, giorno in (('1/2', date(2026, 3, 1)), ('2/2', date(2026, 12, 20))):
            attivita = AttivitaCatalogo.objects.create(nome=f'GWU TM-DM - Leadership - Aula {n}', tipologia='ld')
            aule.append(Evento.objects.create(data=giorno, ora_inizio=time(9), ora_fine=time(17), attivita=attivita, host=host))
        self.aula2 = aule[1].attivita
        for utente, evento, stato in ((anna, aule[0], 'partecipato'), (anna, aule[1], 'partecipato'),
                                      (bruno, aule[0], 'partecipato'), (bruno, aule[1], 'iscritto'),
                                      (tm, aule[0], 'partecipato')):
            Iscrizione.objects.create(evento=evento, user=utente, stato=stato)
        self.anna = anna
        self.c = APIClient()
        self.c.force_authenticate(User.objects.create_user(email='ad@x.it', password='x', cognome='A', nome='D',
                                                           livello_accesso='admin'))

    def _riassunto(self, corsi):
        return [(c['nome_breve'], c['completato'], c['in_procinto'], c['totale']) for c in corsi]

    def test_negozio_italia_e_area(self):
        atteso = [('Aula 1/2', 2, 0, 2), ('Aula 2/2', 1, 1, 2), ('Percorso completo', 1, 1, 2)]
        params = {'programma': 'gwu-tm-dm'}
        negozio = self.c.get(f'/api/stores/{self.negozio.id}/completamento/', params).json()
        self.assertEqual(self._riassunto(negozio['corsi']), atteso)
        self.assertEqual(negozio['corsi'][2]['ruoli'][0]['etichetta'], 'DM')
        italia = self.c.get('/api/completamento/italia/', params).json()
        self.assertEqual(self._riassunto(italia['italia']), atteso)
        self.assertEqual(self._riassunto(italia['aree'][0]['corsi']), atteso)
        area = self.c.get('/api/completamento/area/1/', params).json()
        self.assertEqual(self._riassunto(area['stores'][0]['corsi']), atteso)
        self.assertEqual(area['stores'][0]['total_untrained'], 1)  # solo Bruno, per l'aula 2/2

    def test_zoom_e_programma_sconosciuto(self):
        r = self.c.get(f'/api/stores/{self.negozio.id}/completamento/zoom/', {'programma': 'gwu-tm-dm'}).json()
        self.assertEqual([u['cognome'] for u in r['utenti']], ['Rossi', 'Verdi'])
        self.assertIn('percorso', r['utenti'][0]['fatti'])
        self.assertNotIn('percorso', r['utenti'][1]['fatti'])
        self.assertEqual(r['utenti'][1]['iscritti'], {str(self.aula2.id): '2026-12-20'})
        self.assertEqual(self.c.get('/api/completamento/italia/', {'programma': 'altro'}).status_code, 404)

    def test_elenco_persone_dell_area(self):
        url = '/api/completamento/area/1/persone/'
        r = self.c.get(url, {'programma': 'gwu-tm-dm'}).json()
        self.assertEqual([c['nome_breve'] for c in r['corsi']], ['Aula 1/2', 'Aula 2/2', 'Percorso completo'])
        self.assertEqual([(p['cognome'], p['negozio'], p['ruolo']) for p in r['persone']],
                         [('Rossi', 'Firenze', 'DM'), ('Verdi', 'Firenze', 'DM')])  # solo il target, non la TM
        self.assertIn('percorso', r['persone'][0]['fatti'])
        self.assertNotIn('percorso', r['persone'][1]['fatti'])
        for livello, atteso in (('ho', 200), ('area', 200), ('admin_ehs', 403), ('store', 403)):
            c = APIClient()
            c.force_authenticate(User.objects.create_user(email=f'{livello}@y.it', password='x', cognome='X', nome='Y',
                                                          livello_accesso=livello))
            self.assertEqual(c.get(url).status_code, atteso, livello)

    def test_long_absence_negli_elenchi_ma_non_nelle_percentuali(self):
        from users.models import Role
        User.objects.create_user(email='la@x.it', password='x', cognome='Zeta', nome='LA', store=self.negozio,
                                 ruolo=Role.objects.get(nome='Department Manager'), long_absence=True)
        params = {'programma': 'gwu-tm-dm'}
        corsi = self.c.get(f'/api/stores/{self.negozio.id}/completamento/', params).json()['corsi']
        self.assertEqual([c['totale'] for c in corsi], [2, 2, 2])  # la persona in LA non conta
        self.assertEqual(self.c.get('/api/completamento/italia/', params).json()['italia'][0]['totale'], 2)
        persone = self.c.get('/api/completamento/area/1/persone/', params).json()['persone']
        self.assertEqual([(p['cognome'], p['long_absence']) for p in persone],
                         [('Rossi', False), ('Verdi', False), ('Zeta', True)])
        zoom = self.c.get(f'/api/stores/{self.negozio.id}/completamento/zoom/', params).json()
        self.assertIn('Zeta', [u['cognome'] for u in zoom['utenti']])


class ProfiloPeopleCultureAutomaticoTest(TestCase):
    def test_nuovo_negozio_crea_il_profilo_sm_e_la_disattivazione_lo_spegne(self):
        admin = APIClient()
        admin.force_authenticate(User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A',
                                                          livello_accesso='admin'))
        r = admin.post('/api/stores/', {'codice_store': '298', 'nome': 'Pisa 298', 'comune': 'Pisa',
                                        'provincia': 'PI', 'email_store': 'pi@x.it'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        sm = User.objects.get(email='sm298@primark.it')
        self.assertEqual((sm.livello_accesso, sm.cognome, sm.nome, sm.store.nome), ('pc', 'SM298', 'Pisa 298', 'Pisa 298'))
        self.assertEqual([n.nome for n in sm.negozi_gestiti.all()], ['Pisa 298'])
        self.assertFalse(sm.has_usable_password())
        # Senza codice numerico nessun profilo sm.
        admin.post('/api/stores/', {'nome': 'Sede', 'comune': 'Milano', 'provincia': 'MI', 'email_store': 's@x.it'},
                   format='json')
        self.assertEqual(User.objects.filter(livello_accesso='pc').count(), 1)
        admin.delete(f"/api/stores/{r.data['id']}/")
        sm.refresh_from_db()
        self.assertFalse(sm.is_active)

    def test_gestione_store_mostra_i_due_profili_del_negozio(self):
        admin = APIClient()
        admin.force_authenticate(User.objects.create_user(email='a@x.it', password='x', cognome='A', nome='A',
                                                          livello_accesso='admin'))
        r = admin.post('/api/stores/', {'codice_store': '299', 'nome': 'Lucca 299', 'comune': 'Lucca',
                                        'provincia': 'LU', 'email_store': 'lu@x.it'}, format='json')
        riga = next(s for s in admin.get('/api/stores/').json()['results'] if s['id'] == r.data['id'])
        self.assertEqual((riga['profilo_store']['email'], riga['profilo_sm']['email']), ('lu@x.it', 'sm299@primark.it'))
        admin.patch(f"/api/stores/{r.data['id']}/", {'nome': 'Lucca Centro 299'}, format='json')
        self.assertEqual(User.objects.get(email='sm299@primark.it').nome, 'Lucca Centro 299')
