"""Import dei Retail Assistant dall'Elenco completo EHS (decisione 10/12/2026).

Per ogni RA "in forza" del file: crea il profilo leggero (se non c'è già nello stesso negozio),
assegna la mansione dal Job title e registra le formazioni EHS con le loro date.
Senza --applica è solo una prova: non salva nulla.

    python manage.py importa_ra_ehs Elenco_completo_formazioni_EHS_20261202.xlsx [--applica]
"""
import collections
import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ehs.models import EHSCorso, EHSFormazione, EHSMansione
from stores.models import Store
from users.models import Role
from users.retail_assistant import titolo

from .importa_formazione_ehs import (CORSI_DA_COLONNA, DIRIGENTI_MODULI, MANSIONE_ADDETTO, NOMI_CORSI, codice_negozio,
                                     data_valida, in_forza, leggi_foglio, norm, ore_valide)

User = get_user_model()

# Job title -> mansione EHS (RA_TILLS: per ora una mansione a sé, "poi vediamo")
MANSIONE_RA = {
    'RA_STOCK': 'Stockroom', 'RA STOCK': 'Stockroom',
    'RA_CASH': 'Cashoffice', 'RA CASH': 'Cashoffice',
    'RA_VM': 'Visual', 'RA_VISUAL': 'Visual',
    'RA_TILLS': 'Tills',
    'RA_D11': 'D11',
}
LAVORATORI = [('lav_generale', 'LAV_GENERALE'), ('lav_basso', 'LAV_RISCHIO_BASSO'),
              ('lav_medio', 'LAV_RISCHIO_MEDIO'), ('lav_alto', 'LAV_RISCHIO_ALTO')]


def e_ra(job_title):
    return norm(job_title).upper().startswith('RA')


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('file')
        parser.add_argument('--applica', action='store_true')

    def handle(self, *args, **opt):
        letto = leggi_foglio(opt['file'])
        if not letto:
            raise CommandError('Nessun foglio con Cognome e Nome.')
        _, col, righe = letto
        for k in ('negozio', 'job_title', 'in_forza'):
            if k not in col:
                raise CommandError(f'Colonna {k} non trovata nel file.')
        cella = lambda r, k: r[col[k]] if k in col and col[k] < len(r) else None

        negozi = {s.codice_store: s for s in Store.objects.exclude(codice_store='')}
        corsi = {c.codice: c for c in EHSCorso.objects.all()}
        for codice, nome in NOMI_CORSI.items():
            corsi.setdefault(codice, EHSCorso.objects.filter(nome__iexact=nome).first())
        mancano = [c for _, c in LAVORATORI if c not in corsi]
        if mancano:
            raise CommandError(f'Corsi mancanti (manca la migrazione ehs 0018?): {mancano}')
        corsi_agg = {c: EHSCorso.objects.filter(rinnova=b, attivo=True).order_by('id').first() or b
                     for c, b in corsi.items() if b}
        mansioni = {m.nome: m for m in EHSMansione.objects.all()}
        ruolo_ra = Role.objects.get_or_create(nome='Retail Assistant')[0]

        log = collections.defaultdict(list)
        conta = collections.Counter()

        # 1. Le righe degli RA in forza, raggruppate per persona e negozio (doppioni del file uniti)
        persone = collections.OrderedDict()
        for r in righe:
            if not e_ra(cella(r, 'job_title')):
                continue
            conta['righe RA nel file'] += 1
            if not in_forza(cella(r, 'in_forza')) or norm(cella(r, 'in_forza')) == '':
                continue
            cognome, nome = str(cella(r, 'cognome') or '').strip(), str(cella(r, 'nome') or '').strip()
            codice = codice_negozio(cella(r, 'negozio'))
            if not cognome or not nome or codice not in negozi:
                log['ATTENZIONE righe saltate (nome o negozio mancante)'].append((cognome, nome, cella(r, 'negozio')))
                continue
            chiave = (codice, norm(f'{cognome} {nome}'))
            if chiave in persone:
                log['righe doppie nel file (unite in una persona)'].append((codice, cognome, nome))
            persone.setdefault(chiave, []).append(r)
        conta['RA in forza (persone)'] = len(persone)

        # 2. Chi è già in Kollegas nello stesso negozio
        esistenti = collections.defaultdict(list)
        for u in User.objects.filter(is_active=True, store__isnull=False).select_related('ruolo'):
            esistenti[(u.store.codice_store if u.store_id else None, norm(f'{u.cognome} {u.nome}'))].append(u)

        def crea_tutto():
            nuovi, collegati = [], {}
            for (codice, nome_norm), rr in persone.items():
                trovati = esistenti.get((codice, nome_norm), [])
                if trovati:
                    u = trovati[0]
                    if u.ruolo_id == ruolo_ra.id:
                        collegati[(codice, nome_norm)] = u
                        conta['RA già presenti (collegati)'] += 1
                    else:
                        log['già in Kollegas con un altro ruolo (non toccati)'].append(
                            (codice, u.cognome, u.nome, u.ruolo.nome if u.ruolo else None))
                    continue
                r0 = rr[0]
                nuovi.append(User(email=f'ra.{secrets.token_hex(6)}@ra.kollegas.it',
                                  cognome=titolo(cella(r0, 'cognome')), nome=titolo(cella(r0, 'nome')),
                                  store=negozi[codice], ruolo=ruolo_ra, livello_accesso='base', profilo_ra=True,
                                  password=make_password(None)))
            User.objects.bulk_create(nuovi, batch_size=500)
            conta['RA creati'] = len(nuovi)
            # gli id dei nuovi (bulk_create su Postgres li restituisce; su SQLite li rileggo)
            emails = [u.email for u in nuovi]
            per_email = {u.email: u for u in User.objects.filter(email__in=emails)} if emails else {}
            for u in nuovi:
                collegati[(u.store.codice_store, norm(f'{u.cognome} {u.nome}'))] = per_email[u.email]
            return collegati

        def formazioni_e_mansioni(collegati):
            gia = set(EHSFormazione.objects.filter(utente__in=[u.id for u in collegati.values()])
                      .values_list('utente_id', 'corso_id', 'data'))
            nuove, legami = [], []
            Through = EHSMansione.utenti.through
            gia_mansioni = set(Through.objects.filter(user_id__in=[u.id for u in collegati.values()])
                               .values_list('user_id', 'ehsmansione_id'))

            def registra(u, corso, data, ore, aggiornamento, note):
                if not corso or (u.id, corso.id, data) in gia:
                    return
                gia.add((u.id, corso.id, data))
                giorni = corso.scadenza_giorni
                nuove.append(EHSFormazione(utente=u, corso=corso, data=data, ore=ore, aggiornamento=aggiornamento,
                                           fonte='import', note=note or 'Import Elenco completo EHS (RA)',
                                           scadenza=data + timedelta(days=giorni) if giorni else None))
                conta[f'formazioni: {corso.nome}{" (agg.)" if aggiornamento else ""}'] += 1

            def mansione(u, nome):
                m = mansioni.get(nome)
                if m and (u.id, m.id) not in gia_mansioni:
                    gia_mansioni.add((u.id, m.id))
                    legami.append(Through(user_id=u.id, ehsmansione_id=m.id))
                    conta[f'mansione: {nome}'] += 1

            for chiave, rr in persone.items():
                u = collegati.get(chiave)
                if not u:
                    continue
                for r in rr:
                    jt = str(cella(r, 'job_title') or '').strip().upper()
                    stock = MANSIONE_RA.get(jt) == 'Stockroom'
                    if MANSIONE_RA.get(jt):
                        mansione(u, MANSIONE_RA[jt])
                    for k, codice in LAVORATORI:
                        d = data_valida(cella(r, k))
                        if d:
                            registra(u, corsi[codice], d, None, False, '')
                    d = data_valida(cella(r, 'lav_agg'))
                    if d:  # l'aggiornamento rinnova la specifica di rischio della persona
                        registra(u, corsi['LAV_RISCHIO_MEDIO' if stock else 'LAV_RISCHIO_BASSO'], d, None, True,
                                 'Aggiornamento Lavoratori')
                    fatti = set()
                    for k, codice, agg, nota in CORSI_DA_COLONNA:
                        d = data_valida(cella(r, k))
                        if d and corsi.get(codice):
                            registra(u, corsi_agg[codice] if agg else corsi[codice], d, ore_valide(cella(r, f'{k}_ore')), agg, nota)
                            fatti.add(codice)
                    moduli = [data_valida(cella(r, k)) for k in DIRIGENTI_MODULI]
                    if any(moduli) and corsi.get('DIRIGENTI'):
                        registra(u, corsi['DIRIGENTI'], max(m for m in moduli if m), None, False, 'Dirigenti (file storico)')
                    for codice, nome in MANSIONE_ADDETTO.items():
                        if codice in fatti:
                            mansione(u, nome)
            EHSFormazione.objects.bulk_create(nuove, batch_size=1000)
            Through.objects.bulk_create(legami, batch_size=1000)

        with transaction.atomic():
            collegati = crea_tutto()
            formazioni_e_mansioni(collegati)
            for chiave in sorted(log, key=lambda k: (not k.startswith('ATTENZIONE'), k)):
                self.stdout.write(self.style.WARNING(f'=== {chiave}: {len(log[chiave])}'))
                for v in log[chiave][:60]:
                    self.stdout.write('    ' + ' | '.join(str(x) for x in v))
                if len(log[chiave]) > 60:
                    self.stdout.write(f'    … altri {len(log[chiave]) - 60}')
            self.stdout.write(self.style.SUCCESS('\n##### TOTALE #####'))
            for k, v in sorted(conta.items()):
                self.stdout.write(f'    {k}: {v}')
            per_negozio = collections.Counter(c for c, _ in collegati)
            self.stdout.write('    RA per negozio: ' + ', '.join(f'{c}: {n}' for c, n in sorted(per_negozio.items())))
            if opt['applica']:
                self.stdout.write(self.style.SUCCESS('\n##### MODIFICHE APPLICATE #####'))
            else:
                self.stdout.write(self.style.SUCCESS('\n##### PROVA - nessuna modifica salvata (usa --applica) #####'))
                transaction.set_rollback(True)
