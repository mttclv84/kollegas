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

User = get_user_model()

# I file formazione dei negozi nascono dallo stesso modello, ma ogni negozio lo ha un po'
# modificato: nome del foglio, riga di intestazione e posizione delle colonne cambiano.
# Le colonne si riconoscono quindi dall'intestazione, non dalla lettera.
COLONNE = {  # chiave -> espressione sull'intestazione (minuscolo, spazi normalizzati)
    'cognome': r'^cognome$',
    'nome': r'^nome$',
    'job_title': r'^job title',
    'compattatore_transpallet': r'^data compattatore transpallet',  # corso combinato
    'compattatore_bramidan': r'^data compattatore bramidan',
    'transpallet': r'^data (mmc )?transpallet manuale',
    'preposti': r'^data particolare e aggiuntiva',
    'preposti_agg': r'^data aggiornamento preposti',
    'scale': r'^data formazione scale',
    'dirigenti_12': r'^data dirigenti moduli 1-2',
    'dirigenti_34': r'^data dirigenti moduli 3-4',
    'dirigenti_agg': r'^data aggiornamento dirigenti',
}
OBBLIGATORIE = ('cognome', 'nome')

# (colonna, codice corso, aggiornamento)
CORSI_DA_COLONNA = [
    ('preposti', 'PREPOSTI', False),
    ('preposti_agg', 'PREPOSTI', True),
    ('dirigenti_agg', 'DIRIGENTI', True),
    ('transpallet', 'TRANSPALLET', False),
    ('compattatore_transpallet', 'TRANSPALLET', False),
    ('compattatore_transpallet', 'COMPATTATORE', False),
    ('compattatore_bramidan', 'COMPATTATORE', False),
    ('scale', 'SCALE', False),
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


def trova_colonne(intestazione):
    """{chiave: indice} delle colonne riconosciute; per le date anche 'chiave_ore' se la
    colonna dopo è quella delle ore."""
    colonne = {}
    for i, cella in enumerate(intestazione):
        testo = norm(cella)
        for chiave, regola in COLONNE.items():
            if chiave not in colonne and re.search(regola, testo):
                colonne[chiave] = i
                if i + 1 < len(intestazione) and norm(intestazione[i + 1]).startswith('ore'):
                    colonne[f'{chiave}_ore'] = i + 1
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
                    colonne = trova_colonne(riga)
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


def codice_negozio(percorso):
    """Il codice negozio (es. 280) nel nome del file."""
    codici = re.findall(r'(?<!\d)(2\d\d)(?!\d)', Path(percorso).stem)
    return codici[0] if len(set(codici)) == 1 else None


class Command(BaseCommand):
    help = ('Importa nel registro EHS lo storico formazioni dai file Excel dei negozi. Accetta un file '
            '(con --negozio, oppure il codice nel nome del file) o una cartella di file. '
            'Senza --applica esegue solo una prova e non salva nulla.')

    def add_arguments(self, parser):
        parser.add_argument('percorso', help='File .xlsx o cartella di file .xlsx')
        parser.add_argument('--negozio', help='Codice negozio (es. 280); di default dal nome del file')
        parser.add_argument('--applica', action='store_true')

    def handle(self, *args, **options):
        percorso = Path(options['percorso'])
        if percorso.is_dir():
            if options['negozio']:
                raise CommandError('--negozio vale solo con un singolo file')
            files = sorted(p for p in percorso.glob('*.xlsx') if not p.name.startswith('~$'))
        elif percorso.is_file():
            files = [percorso]
        else:
            raise CommandError(f'{percorso} non trovato')

        lavori = []
        for f in files:
            codice = options['negozio'] or codice_negozio(f)
            negozio = Store.objects.filter(codice_store=codice).first() if codice else None
            if negozio is None:
                raise CommandError(f'{f.name}: negozio {codice or "?"} non trovato (usa --negozio)')
            lavori.append((f, negozio))

        corsi = {c.codice: c for c in EHSCorso.objects.filter(codice__in={c[1] for c in CORSI_DA_COLONNA} | {'DIRIGENTI'})}
        # Se esiste un corso di aggiornamento separato (es. "Aggiornamento Preposti"), è lì che va
        # l'aggiornamento: rinnova il corso base con la sua scadenza.
        self.corsi_agg = {
            base.codice: EHSCorso.objects.filter(rinnova=base, attivo=True).order_by('id').first() or base
            for base in corsi.values()
        }
        self.mansioni = {m.nome: m for m in EHSMansione.objects.all()}
        self.utenti = list(User.objects.filter(is_active=True).exclude(livello_accesso__in=('store', 'fornitore'))
                           .exclude(ruolo__nome__in=RUOLI_ESCLUSI_OBBLIGHI).select_related('store', 'ruolo'))
        self.per_nome = collections.defaultdict(list)
        self.per_cognome = collections.defaultdict(list)
        for u in self.utenti:
            self.per_nome[norm(f'{u.cognome} {u.nome}')].append(u)
            self.per_nome[norm(f'{u.nome} {u.cognome}')].append(u)
            self.per_cognome[norm(u.cognome)].append(u)

        self.totali = collections.Counter()
        with transaction.atomic():
            for f, negozio in lavori:
                self.importa_file(f, negozio, corsi)
            self.stdout.write(self.style.SUCCESS('\n##### TOTALE #####'))
            for k, v in sorted(self.totali.items()):
                self.stdout.write(f'    {k}: {v}')
            titolo = 'MODIFICHE APPLICATE' if options['applica'] else 'PROVA - nessuna modifica salvata (usa --applica)'
            self.stdout.write(self.style.SUCCESS(f'\n##### {titolo} #####'))
            if not options['applica']:
                transaction.set_rollback(True)

    def importa_file(self, percorso, negozio, corsi):
        self.log = collections.defaultdict(list)
        self.conteggi = collections.Counter()
        letto = leggi_foglio(percorso)
        self.stdout.write(self.style.SUCCESS(f'\n##### {negozio.codice_store} {negozio.nome} - {percorso.name}'))
        if letto is None:
            self.stdout.write(self.style.WARNING('    ATTENZIONE: nessun foglio con colonne Cognome e Nome, file saltato'))
            self.totali['file saltati'] += 1
            return
        foglio, col, righe = letto
        mancanti = [k for k in COLONNE if k not in col]
        self.stdout.write(f'    foglio "{foglio}"' + (f'; colonne non trovate: {", ".join(mancanti)}' if mancanti else ''))
        cella = lambda riga, chiave: riga[col[chiave]] if chiave in col and col[chiave] < len(riga) else None

        abbinati = set()
        for riga in righe:
            cognome, nome = cella(riga, 'cognome'), cella(riga, 'nome')
            if not cognome or not str(cognome).strip():
                continue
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
                if len(candidati) > 1:
                    self.log['ATTENZIONE omonimi (riga saltata)'].append((nome_file, len(candidati)))
                else:
                    self.conteggi['righe senza persona monitorata in Kollegas (RA, usciti, ...)'] += 1
                continue
            u = next(iter(candidati.values()))
            if u.id in abbinati:
                continue
            abbinati.add(u.id)
            if parziale:
                self.log['abbinati con il nome scritto in parte (da verificare)'].append(
                    (nome_file, f'{u.cognome} {u.nome}', u.ruolo.nome if u.ruolo else None))
            if u.store_id != negozio.id:
                self.log['abbinati in altro negozio (trasferiti?)'].append(
                    (nome_file, u.store.nome if u.store else None))

            for chiave, codice, aggiornamento in CORSI_DA_COLONNA:
                data = data_valida(cella(riga, chiave))
                if data and codice in corsi:
                    corso = self.corsi_agg[codice] if aggiornamento else corsi[codice]
                    self.registra(u, corso, data, ore_valide(cella(riga, f'{chiave}_ore')), aggiornamento, nome_file)

            # Anche un solo modulo vale come formazione Dirigenti svolta (deciso con EHS).
            fatti = [(data_valida(cella(riga, k)), ore_valide(cella(riga, f'{k}_ore'))) for k in DIRIGENTI_MODULI]
            fatti = [(d, o) for d, o in fatti if d]
            if fatti and 'DIRIGENTI' in corsi:
                note = 'Moduli 1-2 e 3-4' if len(fatti) == 2 else 'Un solo modulo nel file storico'
                self.registra(u, corsi['DIRIGENTI'], max(d for d, _ in fatti),
                              sum(o or 8 for _, o in fatti), False, nome_file, note=note)

            # La mansione del file vale solo per chi lavora ancora in questo negozio.
            mansione = self.mansioni.get(MANSIONE_DA_JOB_TITLE.get(str(cella(riga, 'job_title') or '').strip()))
            if mansione and u.store_id == negozio.id and not u.ehs_mansioni.filter(pk=mansione.pk).exists():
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
