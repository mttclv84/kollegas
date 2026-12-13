import collections
import datetime
import re
import unicodedata
from pathlib import Path

import openpyxl
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ehs.models import EHSCorso, EHSFormazione, EHSMansione
from ehs.services import RUOLI_ESCLUSI_OBBLIGHI
from stores.models import Store
from users.negozio import LIVELLI_ACCOUNT_SERVIZIO

User = get_user_model()

# Due formati:
# - i file formazione dei negozi: stesso modello, ma ogni negozio lo ha un po' modificato
#   (nome del foglio, riga di intestazione e posizione delle colonne cambiano);
# - l'"Elenco completo" (02/12/2026): un solo foglio con tutti i negozi, il negozio nella
#   colonna Negozio e le intestazioni su due righe (gruppo sopra, colonna sotto).
# Le colonne si riconoscono quindi dall'intestazione, non dalla lettera: ogni regola si prova
# sulla sola intestazione e su "gruppo + intestazione" (minuscolo, senza accenti).
COLONNE = {
    'negozio': r'^negozio$',
    'cognome': r'^cognome$',
    'nome': r'^nome$',
    'in_forza': r'in forza',
    'job_title': r'^job title',
    'compattatore_transpallet': r'^data compattatore transpallet',  # corso combinato
    'compattatore_bramidan': r'^data compattatore bramidan',
    'compattatore': r'^attrezzature compattatore$',
    'transpallet': r'^data (mmc )?transpallet manuale|^data transpallet|^attrezzature transpallet$',
    'preposti': r'^data particolare e aggiuntiva|^preposti particolare e aggiuntiva$',
    'preposti_agg': r'^data aggiornamento preposti|^preposti aggiornamento$',
    'scale': r'^data formazione scale|^scale formazione scale$',
    'dirigenti_12': r'^data dirigenti moduli 1-2|^dirigenti moduli 1-2$',
    'dirigenti_34': r'^data dirigenti moduli 3-4|^dirigenti moduli 3-4$',
    'dirigenti_agg': r'^data aggiornamento dirigenti|^dirigenti aggiornamento$',
    'antincendio_r2': r'^data antincendio rischio 2|^antincendio rischio 2$',
    'antincendio_r2_agg': r'^data aggiornamento antincendio rischio 2|^antincendio agg\.? rischio 2$',
    'antincendio_r3': r'^data antincendio rischio 3|^antincendio rischio 3',
    'antincendio_r3_agg': r'^data aggiornamento antincendio rischio 3|^antincendio agg\.? rischio 3$',
    'primo_soccorso': r'^data primo soccorso|^primo soccorso formazione$',
    'primo_soccorso_agg': r'^data aggiornamento ps$|^primo soccorso aggiornamento$',
    'primo_soccorso_agg2': r'^aggiornamento ps 2$',
    # Formazione Lavoratori (solo nell'Elenco completo; serve all'import dei Retail Assistant)
    'lav_generale': r'^lavoratori generale',
    'lav_basso': r'^lavoratori specifica rischio basso',
    'lav_medio': r'^lavoratori specifica rischio medio',
    'lav_alto': r'^lavoratori specifica rischio alto',
    'lav_agg': r'^lavoratori aggiornamento$',
}
COLONNE_SOLO_RA = ('lav_generale', 'lav_basso', 'lav_medio', 'lav_alto', 'lav_agg')
# --solo-lavoratori: colonne Lavoratori -> corso (Rischio alto escluso, in attesa di decisione).
LAVORATORI_NON_RA = [('lav_generale', 'LAV_GENERALE'), ('lav_basso', 'LAV_RISCHIO_BASSO'), ('lav_medio', 'LAV_RISCHIO_MEDIO')]
OBBLIGATORIE = ('cognome', 'nome')

ANTINCENDIO, PRIMO_SOCCORSO = 'ANTINCENDIO', 'PRIMO_SOCCORSO'
# Corsi cercati per codice, oppure per nome se in Kollegas hanno un codice diverso.
NOMI_CORSI = {ANTINCENDIO: 'Antincendio', PRIMO_SOCCORSO: 'Primo soccorso'}

# (colonna, codice corso, aggiornamento, nota)
CORSI_DA_COLONNA = [
    ('preposti', 'PREPOSTI', False, ''),
    ('preposti_agg', 'PREPOSTI', True, ''),
    ('dirigenti_agg', 'DIRIGENTI', True, ''),
    ('transpallet', 'TRANSPALLET', False, ''),
    ('compattatore_transpallet', 'TRANSPALLET', False, ''),
    ('compattatore_transpallet', 'COMPATTATORE', False, ''),
    ('compattatore_bramidan', 'COMPATTATORE', False, ''),
    ('compattatore', 'COMPATTATORE', False, ''),
    ('scale', 'SCALE', False, ''),
    # Antincendio è un corso unico: il livello di rischio resta nella nota (decisione 02/12/2026).
    ('antincendio_r2', ANTINCENDIO, False, 'Rischio 2'),
    ('antincendio_r2_agg', ANTINCENDIO, True, 'Rischio 2'),
    ('antincendio_r3', ANTINCENDIO, False, 'Rischio 3'),
    ('antincendio_r3_agg', ANTINCENDIO, True, 'Rischio 3'),
    ('primo_soccorso', PRIMO_SOCCORSO, False, ''),
    ('primo_soccorso_agg', PRIMO_SOCCORSO, True, ''),
    ('primo_soccorso_agg2', PRIMO_SOCCORSO, True, ''),
]
# Dirigenti nel vecchio formato: moduli 1-2 e 3-4 (8 + 8 ore).
DIRIGENTI_MODULI = ('dirigenti_12', 'dirigenti_34')

# Job title del file -> mansione EHS (solo per le persone monitorate, non per i Retail Assistant)
MANSIONE_DA_JOB_TITLE = {
    'RA_STOCK': 'Stockroom', 'TM_STOCK': 'Stockroom',
    'RA_CASH': 'Cashoffice',
    'RA_VM': 'Visual',
    'EHS OP MNG': 'EHS OPS in Store Lead',
}
# Chi ha fatto Antincendio o Primo Soccorso è un addetto nominato: prende la mansione.
MANSIONE_ADDETTO = {ANTINCENDIO: 'Addetto Antincendio', PRIMO_SOCCORSO: 'Addetto Primo Soccorso'}


def norm(s):
    """Minuscolo, spazi normalizzati e senza accenti: "Bär" nel file è "Bar" in Kollegas."""
    testo = unicodedata.normalize('NFKD', str(s or ''))
    testo = ''.join(c for c in testo if not unicodedata.combining(c))
    return ' '.join(testo.split()).lower()


def nomi_compatibili(nome_file, nome_kollegas):
    """Un nome è l'inizio dell'altro, parola per parola: "Vania" e "Vania Camila"."""
    a, b = norm(nome_file).split(), norm(nome_kollegas).split()
    return bool(a) and bool(b) and (a == b[:len(a)] or b == a[:len(b)])


def data_valida(v):
    """Le celle contengono date vere, 'FORMARE', '#N/A' o lo 'zero' di Excel (1904): solo le prime
    contano. Una data futura è un corso solo pianificato, non ancora svolto."""
    if isinstance(v, datetime.datetime):
        v = v.date()
    if isinstance(v, datetime.date) and v.year >= 2000 and v <= datetime.date.today():
        return v
    return None


def ore_valide(v):
    try:
        ore = float(str(v).replace(',', '.'))
    except (TypeError, ValueError):
        return None
    return ore if 0 < ore < 100 else None


def in_forza(v):
    """[1]/[0] nei file dei negozi, Sì/No nell'Elenco completo; vuoto = non indicato."""
    testo = norm(v)
    if testo in ('0', 'no', 'false'):
        return False
    return True


def trova_colonne(intestazione, gruppi=()):
    """{chiave: indice} delle colonne riconosciute; per le date anche 'chiave_ore' se la
    colonna dopo è quella delle ore."""
    colonne = {}
    gruppo = ''
    for i, cella in enumerate(intestazione):
        if i < len(gruppi) and gruppi[i] not in (None, ''):
            gruppo = norm(gruppi[i])
        testo = norm(cella)
        for chiave, regola in COLONNE.items():
            if chiave not in colonne and testo and (re.search(regola, testo) or re.search(regola, f'{gruppo} {testo}')):
                colonne[chiave] = i
                if i + 1 < len(intestazione) and norm(intestazione[i + 1]).startswith('ore'):
                    colonne[f'{chiave}_ore'] = i + 1
                break
    return colonne


def leggi_foglio(percorso):
    """Il foglio con più colonne riconosciute: (nome foglio, colonne, righe di dati)."""
    wb = openpyxl.load_workbook(percorso, read_only=True, data_only=True)
    try:
        migliore = None
        for ws in wb.worksheets:
            testa = list(ws.iter_rows(min_row=1, max_row=12, values_only=True))
            for n, riga in enumerate(testa):
                if any(norm(c) == 'cognome' for c in riga):
                    colonne = trova_colonne(riga, testa[n - 1] if n > 0 else ())
                    if all(k in colonne for k in OBBLIGATORIE) and (migliore is None or len(colonne) > len(migliore[1])):
                        migliore = (ws, colonne, n + 2)
                    break
        if migliore is None:
            return None
        ws, colonne, prima_riga = migliore
        ultima = max(colonne.values()) + 1
        righe = [r for r in ws.iter_rows(min_row=prima_riga, max_col=ultima, values_only=True)
                 if r and r[colonne['cognome']]]
        return ws.title, colonne, righe
    finally:
        wb.close()


def codice_negozio(testo):
    """Il codice negozio (es. 280) nel nome del file o nella colonna Negozio ("280 Caserta")."""
    codici = re.findall(r'(?<!\d)(2\d\d)(?!\d)', str(testo or ''))
    return codici[0] if len(set(codici)) == 1 else None


class Command(BaseCommand):
    help = ('Importa nel registro EHS lo storico formazioni dai file Excel dei negozi o dall\'Elenco '
            'completo. Accetta un file (il negozio dal nome del file, da --negozio o dalla colonna '
            'Negozio) o una cartella di file. Senza --applica esegue solo una prova e non salva nulla.')

    def add_arguments(self, parser):
        parser.add_argument('percorso', help='File .xlsx o cartella di file .xlsx')
        parser.add_argument('--negozio', help='Codice negozio (es. 280); di default dal nome del file')
        parser.add_argument('--applica', action='store_true')
        # 13/12/2026: Lavoratori Generale, Rischio basso e medio anche per i ruoli di negozio non RA.
        parser.add_argument('--solo-lavoratori', action='store_true',
                            help='Importa solo le colonne Lavoratori (Generale, Rischio basso, Rischio medio) '
                                 'per chi ha quei corsi come obbligo del proprio ruolo')

    def handle(self, *args, **options):
        self.solo_lavoratori = options['solo_lavoratori']
        percorso = Path(options['percorso'])
        if percorso.is_dir():
            if options['negozio']:
                raise CommandError('--negozio vale solo con un singolo file')
            files = sorted(p for p in percorso.glob('*.xlsx') if not p.name.startswith('~$'))
        elif percorso.is_file():
            files = [percorso]
        else:
            raise CommandError(f'{percorso} non trovato')

        negozi = {s.codice_store: s for s in Store.objects.exclude(codice_store='')}
        lavori = []  # (nome sorgente, negozio, colonne, righe)
        for f in files:
            letto = leggi_foglio(f)
            if letto is None:
                self.stdout.write(self.style.WARNING(f'ATTENZIONE {f.name}: nessun foglio con Cognome e Nome, saltato'))
                continue
            foglio, col, righe = letto
            if 'negozio' in col and not options['negozio']:
                gruppi = collections.defaultdict(list)
                for r in righe:
                    gruppi[codice_negozio(r[col['negozio']])].append(r)
                for codice, righe_negozio in sorted(gruppi.items(), key=lambda x: str(x[0])):
                    if codice not in negozi:
                        raise CommandError(f'{f.name}: negozio {codice or "?"} non trovato in Kollegas')
                    lavori.append((f'{f.name} [{foglio}]', negozi[codice], col, righe_negozio))
            else:
                codice = options['negozio'] or codice_negozio(f.stem)
                if codice not in negozi:
                    raise CommandError(f'{f.name}: negozio {codice or "?"} non trovato (usa --negozio)')
                lavori.append((f'{f.name} [{foglio}]', negozi[codice], col, righe))

        codici = {c[1] for c in CORSI_DA_COLONNA} | {'DIRIGENTI'} | {c for _, c in LAVORATORI_NON_RA}
        corsi = {c.codice: c for c in EHSCorso.objects.filter(codice__in=codici)}
        # Ruoli che hanno ciascun corso Lavoratori come obbligo (per --solo-lavoratori).
        from ehs.models import EHSObbligo
        self.ruoli_con_obbligo = collections.defaultdict(set)
        for o in EHSObbligo.objects.filter(corso__codice__in=[c for _, c in LAVORATORI_NON_RA], ruolo__isnull=False):
            self.ruoli_con_obbligo[o.corso.codice].add(o.ruolo_id)
        for codice, nome in NOMI_CORSI.items():
            if codice not in corsi:
                trovato = EHSCorso.objects.filter(nome__iexact=nome).first()
                if trovato:
                    corsi[codice] = trovato
        # Se esiste un corso di aggiornamento separato (es. "Aggiornamento Preposti"), è lì che va
        # l'aggiornamento: rinnova il corso base con la sua scadenza.
        self.corsi_agg = {
            codice: EHSCorso.objects.filter(rinnova=base, attivo=True).order_by('id').first() or base
            for codice, base in corsi.items()
        }
        self.mansioni = {m.nome: m for m in EHSMansione.objects.all()}
        self.utenti = list(User.objects.filter(is_active=True).exclude(livello_accesso__in=LIVELLI_ACCOUNT_SERVIZIO)
                           .exclude(ruolo__nome__in=RUOLI_ESCLUSI_OBBLIGHI).select_related('store', 'ruolo'))
        self.per_nome = collections.defaultdict(list)
        self.per_cognome = collections.defaultdict(list)
        for u in self.utenti:
            self.per_nome[norm(f'{u.cognome} {u.nome}')].append(u)
            self.per_nome[norm(f'{u.nome} {u.cognome}')].append(u)
            self.per_cognome[norm(u.cognome)].append(u)

        self.totali = collections.Counter()
        with transaction.atomic():
            for sorgente, negozio, col, righe in lavori:
                self.importa_righe(sorgente, negozio, col, righe, corsi)
            self.stdout.write(self.style.SUCCESS('\n##### TOTALE #####'))
            for k, v in sorted(self.totali.items()):
                self.stdout.write(f'    {k}: {v}')
            titolo = 'MODIFICHE APPLICATE' if options['applica'] else 'PROVA - nessuna modifica salvata (usa --applica)'
            self.stdout.write(self.style.SUCCESS(f'\n##### {titolo} #####'))
            if not options['applica']:
                transaction.set_rollback(True)

    def abbina(self, cognome, nome, negozio):
        """(utente, abbinato con il nome scritto in parte) oppure (None, numero di candidati)."""
        nome_file = ' '.join(f'{cognome} {nome or ""}'.split())
        candidati = {u.id: u for u in self.per_nome.get(norm(nome_file), [])}
        parziale = False
        if not candidati and nome:
            # Nome scritto solo in parte (un secondo nome in più o in meno): vale solo nello
            # stesso negozio del file e se la persona è una sola, per non confondere omonimi.
            candidati = {u.id: u for u in self.per_cognome.get(norm(cognome), [])
                         if u.store_id == negozio.id and nomi_compatibili(nome, u.nome)}
            parziale = len(candidati) == 1
        if len(candidati) > 1:
            stesso_negozio = {k: u for k, u in candidati.items() if u.store_id == negozio.id}
            candidati = stesso_negozio if len(stesso_negozio) == 1 else candidati
        if len(candidati) != 1:
            return None, len(candidati)
        return next(iter(candidati.values())), parziale

    def importa_righe(self, sorgente, negozio, col, righe, corsi):
        self.log = collections.defaultdict(list)
        self.conteggi = collections.Counter()
        self.stdout.write(self.style.SUCCESS(f'\n##### {negozio.codice_store} {negozio.nome} - {sorgente}'))
        mancanti = [k for k in COLONNE if k not in col and k not in ('negozio', 'compattatore', 'compattatore_transpallet',
                                                                     'compattatore_bramidan', 'primo_soccorso_agg2', *COLONNE_SOLO_RA)]
        if mancanti:
            self.stdout.write(f'    colonne non trovate: {", ".join(mancanti)}')
        cella = lambda riga, chiave: riga[col[chiave]] if chiave in col and col[chiave] < len(riga) else None

        abbinati = set()
        for riga in righe:
            cognome, nome = cella(riga, 'cognome'), cella(riga, 'nome')
            if not cognome or not str(cognome).strip():
                continue
            nome_file = ' '.join(f'{cognome} {nome or ""}'.split())
            u, info = self.abbina(cognome, nome, negozio)
            if u is None:
                if info > 1:
                    self.log['ATTENZIONE omonimi (riga saltata)'].append((nome_file, info))
                else:
                    self.conteggi['righe senza persona monitorata in Kollegas (RA, usciti, ...)'] += 1
                continue
            if u.id in abbinati:
                continue
            abbinati.add(u.id)
            if info:
                self.log['abbinati con il nome scritto in parte (da verificare)'].append(
                    (nome_file, f'{u.cognome} {u.nome}', u.ruolo.nome if u.ruolo else None))
            if u.store_id != negozio.id:
                self.log['abbinati in altro negozio (trasferiti?)'].append(
                    (nome_file, u.store.nome if u.store else None))

            if self.solo_lavoratori:
                for chiave, codice in LAVORATORI_NON_RA:
                    data = data_valida(cella(riga, chiave))
                    if data and codice in corsi and u.ruolo_id in self.ruoli_con_obbligo[codice]:
                        self.registra(u, corsi[codice], data, ore_valide(cella(riga, f'{chiave}_ore')), False, nome_file,
                                      note='Import Elenco completo (Lavoratori)')
                continue

            fatti_corsi = set()
            for chiave, codice, aggiornamento, nota in CORSI_DA_COLONNA:
                data = data_valida(cella(riga, chiave))
                if data and codice in corsi:
                    corso = self.corsi_agg[codice] if aggiornamento else corsi[codice]
                    self.registra(u, corso, data, ore_valide(cella(riga, f'{chiave}_ore')), aggiornamento, nome_file,
                                  note=nota)
                    fatti_corsi.add(codice)

            # Anche un solo modulo vale come formazione Dirigenti svolta (deciso con EHS).
            fatti = [(data_valida(cella(riga, k)), ore_valide(cella(riga, f'{k}_ore'))) for k in DIRIGENTI_MODULI]
            fatti = [(d, o) for d, o in fatti if d]
            if fatti and 'DIRIGENTI' in corsi:
                note = 'Moduli 1-2 e 3-4' if len(fatti) == 2 else 'Un solo modulo nel file storico'
                self.registra(u, corsi['DIRIGENTI'], max(d for d, _ in fatti),
                              sum(o or 8 for _, o in fatti), False, nome_file, note=note)

            # Le mansioni valgono solo per chi lavora ancora in questo negozio (e risulta in forza).
            if u.store_id != negozio.id or not in_forza(cella(riga, 'in_forza')):
                continue
            nomi_mansioni = [MANSIONE_DA_JOB_TITLE.get(str(cella(riga, 'job_title') or '').strip())]
            nomi_mansioni += [MANSIONE_ADDETTO[c] for c in MANSIONE_ADDETTO if c in fatti_corsi]
            for nome_mansione in filter(None, nomi_mansioni):
                mansione = self.mansioni.get(nome_mansione)
                if mansione and not u.ehs_mansioni.filter(pk=mansione.pk).exists():
                    u.ehs_mansioni.add(mansione)
                    self.log['mansioni assegnate'].append((nome_file, mansione.nome))
                    self.totali['mansioni assegnate'] += 1

        for u in self.utenti:
            if u.store_id == negozio.id and u.id not in abbinati:
                self.log['persone del negozio in Kollegas non trovate nel file'].append(
                    (u.cognome, u.nome, u.ruolo.nome if u.ruolo else None))
        self.totali['persone abbinate'] += len(abbinati)
        self.totali['persone del negozio non trovate nel file'] += len(self.log.get('persone del negozio in Kollegas non trovate nel file', []))
        self.totali['omonimi saltati'] += len(self.log.get('ATTENZIONE omonimi (riga saltata)', []))
        self.totali['abbinati con nome scritto in parte'] += len(self.log.get('abbinati con il nome scritto in parte (da verificare)', []))
        self.riepilogo()

    def registra(self, utente, corso, data, ore, aggiornamento, nome_file, note=''):
        _, creata = EHSFormazione.objects.get_or_create(
            utente=utente, corso=corso, data=data,
            defaults={'ore': ore, 'aggiornamento': aggiornamento, 'fonte': 'import',
                      'note': note or 'Import file formazione negozio'},
        )
        chiave = f'{corso.nome}{" (aggiornamento)" if aggiornamento and corso.rinnova_id is None else ""}'
        stato = 'importate' if creata else 'già presenti'
        self.conteggi[f'formazioni {stato}: {chiave}'] += 1
        self.totali[f'formazioni {stato}'] += 1
        if creata:
            self.log['formazioni importate'].append((nome_file, chiave, data, ore))

    def riepilogo(self):
        for chiave in sorted(self.log, key=lambda k: (not k.startswith('ATTENZIONE'), k)):
            voci = self.log[chiave]
            stile = self.style.WARNING if chiave.startswith('ATTENZIONE') else self.style.HTTP_INFO
            self.stdout.write(stile(f'  === {chiave}: {len(voci)}'))
            for v in voci:
                self.stdout.write('      ' + ' | '.join(str(x) for x in v))
        for k, v in sorted(self.conteggi.items()):
            self.stdout.write(f'    {k}: {v}')
