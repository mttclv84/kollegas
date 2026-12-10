"""Importa i percorsi GWU RA-TM dal file di monitoring di P&C (foglio "GWU RA TM_MONITORING").

Regole decise con l'utente (09/12/2026):
- Chi è in Kollegas (attivo o disattivato) viene collegato al suo profilo.
- Chi è in un percorso aperto ha sempre l'account ATTIVO (creato se manca, riattivato se disattivato).
- Chi manca, ha il percorso chiuso e ha iniziato nel 2026 (o dopo) viene creato DISATTIVATO.
  Email <matricola>@kollegas.it.
- Chi manca ed è iniziato prima resta solo nello storico della sezione (senza profilo).
- Non si importano: email personali, motivi di uscita scritti a testo (stanno su SharePoint),
  seniority (la calcola Kollegas) e le colonne Z-AD.
- Le date di nomina dello storico restano quelle del file; per chi è ancora in percorso
  (nomina del file non ancora arrivata) valgono le regole (1° giorno del mese dopo il 3°/6° mese).
- Si può ripetere: la stessa persona con la stessa data di inizio viene aggiornata, non duplicata.
- Gli automatismi (ruolo, trasferimento) partono solo per i percorsi ancora in corso.

Uso: manage.py importa_percorsi_gwu "<file.xlsx>" [--applica]"""
import datetime
import re
from collections import Counter, defaultdict

import openpyxl
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from ehs.management.commands.importa_formazione_ehs import codice_negozio, nomi_compatibili, norm
from stores.models import Store
from users.models import Role, User

from gwu import regole
from gwu.models import PercorsoGWU
from gwu.services import RUOLO_NOMINA, RUOLO_PERCORSO, RUOLO_USCITA, applica_automatismi, attiva_se_in_percorso
from gwu.views import crea_profilo, prossima_matricola

FOGLIO = 'GWU RA TM_MONITORING'
ANNO_MINIMO_CREAZIONE = 2026

ESITI = {
    'positivo': 'positivo', 'negativo': 'negativo', 'dimesso': 'dimesso', 'na': 'na',
    'interruzione percorso': 'interruzione', 'mancato superamento pdp': 'pdp',
}
CONFERMA_TI = {'confermare': 'da_confermare', 'si': 'si', 'no': 'no', '-': 'na'}
CONFERMA_TRASFERIMENTO = {'si': 'si', 'no': 'no', 'alto': 'alto', 'medio': 'medio', 'basso': 'basso'}
SI_NO = {'si': True, 'no': False}


def testo(v):
    return ' '.join(str(v).split()) if v is not None else ''


def data(v):
    if isinstance(v, datetime.datetime):
        return v.date()
    if isinstance(v, datetime.date):
        return v
    m = re.fullmatch(r'\s*(\d{1,2})[./](\d{1,2})[./](\d{2,4})\s*', str(v or ''))
    if m:
        g, mm, a = (int(x) for x in m.groups())
        try:
            return datetime.date(a + 2000 if a < 100 else a, mm, g)
        except ValueError:
            return None
    return None


def preferenza(v):
    """'Area Centro - Sud (flessibile)' -> ('centro_sud', True, ''). Le indicazioni non standard
    (es. 'Piemonte, Veneto, Emilia') restano nella nota."""
    t = norm(v)
    if not t:
        return '', False, ''
    flessibile = 'flessibil' in t
    if 'nazionale' in t:
        area = 'nazionale'
    elif 'nord' in t:
        area = 'nord'
    elif 'centro' in t or 'sud' in t:
        area = 'centro_sud'
    else:
        area = ''
    pulito = re.sub(r'\(?\s*flessibile\s*\)?', '', t).strip()
    standard = re.fullmatch(r'(area\s+)?(nord|centro\s*-?\s*sud|nazionale)', pulito)
    nota = '' if standard else testo(v)
    return area, flessibile, nota


class Command(BaseCommand):
    help = 'Importa i percorsi GWU RA-TM dal file di monitoring. Senza --applica è solo una prova.'

    def add_arguments(self, parser):
        parser.add_argument('file')
        parser.add_argument('--applica', action='store_true', help='Salva davvero (senza: solo prova).')

    def handle(self, *args, **opt):
        try:
            wb = openpyxl.load_workbook(opt['file'], data_only=True, read_only=True)
        except Exception as e:
            raise CommandError(f'File non leggibile: {e}')
        if FOGLIO not in wb.sheetnames:
            raise CommandError(f'Manca il foglio "{FOGLIO}".')
        righe = list(wb[FOGLIO].iter_rows(values_only=True))
        intestazione = [norm(c) for c in righe[0]]

        def col(inizio):
            for i, h in enumerate(intestazione):
                if h.startswith(inizio):
                    return i
            raise CommandError(f'Colonna "{inizio}" non trovata.')

        c = {k: col(v) for k, v in {
            'fy': 'fy', 'edizione': 'edizione', 'nome': 'nome', 'cognome': 'cognome', 'ruolo': 'ruolo',
            'sesso': 'm/f', 'prov': 'int/est', 'origine': 'citta di origine', 'residenza': 'citta di residenza',
            'partenza': 'store di partenza', 'start': 'start', 'ra': 'ra', 'tmt': 'tmtraining',
            'preferenza': 'preferenza territoriale', 'destinazione': 'store di destinazione', 'nso': 'nso',
            'nomina': 'data nomina', 'conf_trasf': 'conferma trasferimento', 'conf_ti': 'conferma ti',
            'rinuncia': 'rinuncia conferma ti', 'attivo': 'attivo/ non attivo', 'leavers': 'data leavers',
            'note': 'comments'}.items()}

        self.oggi = timezone.localdate()
        self.negozi = {s.codice_store: s for s in Store.objects.all() if s.codice_store}
        self.per_nome, self.per_cognome = defaultdict(list), defaultdict(list)
        for u in User.objects.exclude(livello_accesso__in=('store', 'pc', 'fornitore')):
            self.per_nome[norm(f'{u.cognome} {u.nome}')].append(u)
            self.per_cognome[norm(u.cognome)].append(u)

        # Tutto letto una volta sola: sul database remoto ogni query costa.
        self.esistenti = defaultdict(list)
        for p in PercorsoGWU.objects.select_related('utente'):
            self.esistenti[(p.data_start, norm(p.cognome))].append(p)
        self.matricola = int(prossima_matricola())
        self.ruoli = {}
        self.conta = Counter()
        self.avvisi = []
        with transaction.atomic():
            for n, r in enumerate(righe[1:], start=2):
                self.importa(n, r, c)
            if not opt['applica']:
                transaction.set_rollback(True)
        self.riepilogo(opt['applica'])

    def negozio(self, v, n, campo):
        if not testo(v):
            return None
        codice = codice_negozio(v)
        s = self.negozi.get(codice)
        if not s:
            self.avvisi.append(f'riga {n}: {campo} "{testo(v)}" non trovato in Kollegas')
        return s

    def abbina(self, cognome, nome, negozio):
        candidati = {u.id: u for u in self.per_nome.get(norm(f'{cognome} {nome}'), [])}
        if not candidati:
            candidati = {u.id: u for u in self.per_cognome.get(norm(cognome), []) if nomi_compatibili(nome, u.nome)}
        if len(candidati) > 1 and negozio:
            stesso = {k: u for k, u in candidati.items() if u.store_id == negozio.id}
            candidati = stesso if len(stesso) == 1 else candidati
        if len(candidati) == 1:
            return next(iter(candidati.values())), 0
        return None, len(candidati)

    def importa(self, n, r, c):
        # Nel file alcuni nomi hanno un asterisco di nota ("Corinna*"): non fa parte del nome.
        cognome, nome = testo(str(r[c['cognome']] or '').replace('*', '')), testo(str(r[c['nome']] or '').replace('*', ''))
        start = data(r[c['start']])
        prov = testo(r[c['prov']]).upper()
        if not cognome or not start or prov not in ('INT', 'EST'):
            if cognome or (nome and nome != '-'):
                self.avvisi.append(f'riga {n}: {cognome} {nome} saltata (manca start o INT/EST)')
                self.conta['saltate'] += 1
            return
        partenza = self.negozio(r[c['partenza']], n, 'store di partenza')
        destinazione = self.negozio(r[c['destinazione']], n, 'store di destinazione')
        area, flessibile, nota_pref = preferenza(r[c['preferenza']])
        # Storico: la data del file. Chi è ancora in percorso (nomina non ancora arrivata): la regola.
        nomina_file = data(r[c['nomina']])
        nomina_regola = regole.fine_percorso(start, prov)
        nomina = nomina_file if nomina_file and nomina_file <= self.oggi else nomina_regola
        if nomina_file and nomina != nomina_file:
            self.conta['date di nomina ricalcolate con la regola'] += 1
        leavers = r[c['leavers']]
        data_uscita = data(leavers)
        if testo(leavers) and not data_uscita:
            self.conta['motivi uscita a testo (non importati: SharePoint)'] += 1
        note = r[c['note']]
        note = note.strftime('%d/%m/%Y') if isinstance(note, (datetime.date, datetime.datetime)) else testo(note)
        esito_ra = ESITI.get(norm(r[c['ra']]), '')
        if prov == 'INT':
            esito_ra = 'na'
        conf_ti = CONFERMA_TI.get(norm(r[c['conf_ti']]), '')
        valori = dict(
            fy=testo(r[c['fy']]), edizione=testo(r[c['edizione']]), ruolo_target='VM' if norm(r[c['ruolo']]) == 'vm' else 'TM',
            provenienza=prov, sesso=testo(r[c['sesso']]).upper()[:1] if testo(r[c['sesso']]).upper() in ('M', 'F') else '',
            citta_origine=testo(r[c['origine']])[:100], citta_residenza=testo(r[c['residenza']])[:100],
            store_partenza=partenza, data_start=start, esito_ra=esito_ra,
            esito_tm_training=ESITI.get(norm(r[c['tmt']]), ''), preferenza_territoriale=area,
            preferenza_flessibile=flessibile, preferenza_note=nota_pref[:200], store_destinazione=destinazione,
            nso=SI_NO.get(norm(r[c['nso']])), data_nomina=nomina,
            conferma_trasferimento=CONFERMA_TRASFERIMENTO.get(norm(r[c['conf_trasf']]), ''),
            conferma_ti='na' if prov == 'INT' else conf_ti, rinuncia_ti=SI_NO.get(norm(r[c['rinuncia']])),
            attivo_dopo_nomina=SI_NO.get(norm(r[c['attivo']])), data_uscita=data_uscita, note=note,
        )

        esistente = next((p for p in self.esistenti[(start, norm(cognome))] if norm(p.nome) == norm(nome)), None)
        utente = esistente.utente if esistente else None
        if utente is None:
            utente, candidati = self.abbina(cognome, nome, partenza)
            if utente is None and candidati > 1:
                self.avvisi.append(f'riga {n}: {cognome} {nome}: {candidati} profili possibili, non collegato')
                self.conta['omonimi da collegare a mano'] += 1
            else:
                # Chi è in un percorso aperto ha sempre l'account attivo; dei chiusi si crea
                # (disattivato) solo chi ha iniziato dal 2026, gli altri restano solo storico.
                prova = PercorsoGWU(**valori)
                prova.trasferimento_applicato = self.oggi > regole.scadenza_trasferimento(nomina)
                aperto = prova.aperto(self.oggi)
                if utente is None and (aperto or start.year >= ANNO_MINIMO_CREAZIONE):
                    negozio_attuale = destinazione if (destinazione and prova.trasferimento_applicato) else partenza
                    utente = crea_profilo(cognome, nome, valori['sesso'], negozio_attuale, attivo=aperto,
                                          codice=str(self.matricola).zfill(5), ruolo=self.ruolo(RUOLO_PERCORSO))
                    self.matricola += 1
                    self.ruolo_attuale(utente, prova)
                    self.conta['profili creati attivi (percorso aperto)' if aperto else 'profili creati disattivati (percorso chiuso)'] += 1
                elif utente is None:
                    self.conta['solo storico (senza profilo, prima del 2026)'] += 1
                else:
                    self.conta['collegati a profilo attivo' if utente.is_active else 'collegati a profilo disattivato'] += 1

        if esistente:
            for k, v in valori.items():
                setattr(esistente, k, v)
            esistente.utente = utente
            esistente.save()
            percorso = esistente
            self.conta['percorsi aggiornati'] += 1
        else:
            percorso = PercorsoGWU(utente=utente, cognome=cognome, nome=nome, **valori)
            # Storico: quello che è già successo non si rifà (ruoli e negozi restano come sono).
            # Chi è ancora in percorso (anche con esito negativo appena dato) segue gli automatismi.
            # Le scadenze di oggi non sono storico: l'automatismo parte oggi stesso.
            percorso.ruolo_inizio_applicato = self.oggi > nomina
            percorso.esito_applicato = self.oggi > nomina
            percorso.trasferimento_applicato = self.oggi > regole.scadenza_trasferimento(nomina)
            percorso.save()
            self.conta['percorsi nuovi'] += 1

        if utente is not None:
            if attiva_se_in_percorso(percorso, self.oggi):
                self.conta['profili riattivati (percorso aperto)'] += 1
            fatto = applica_automatismi(percorso, self.oggi)
            for azione in fatto:
                self.conta[f'automatismo: {azione.split(" ")[0]} -> {azione}'] += 1
            if fatto:
                self.avvisi.append(f'riga {n}: {cognome} {nome}: {", ".join(fatto)}')
            if (percorso.store_destinazione and not percorso.trasferimento_applicato
                    and percorso.esito_finale == 'positivo' and utente.store_id != percorso.store_destinazione_id):
                self.conta['trasferimenti automatici in arrivo'] += 1
                self.avvisi.append(f'riga {n}: {cognome} {nome}: passerà a {percorso.store_destinazione.nome} '
                                   f'il {percorso.scadenza_trasferimento:%d/%m/%Y}')

    def ruolo(self, nome):
        if nome not in self.ruoli:
            self.ruoli[nome] = Role.objects.get_or_create(nome=nome)[0]
        return self.ruoli[nome]

    def ruolo_attuale(self, utente, percorso):
        """Profilo appena creato: il ruolo che ha oggi secondo il suo percorso."""
        if percorso.esito_negativo:
            nome = RUOLO_USCITA
        elif percorso.esito_finale == 'positivo' and self.oggi >= percorso.data_nomina:
            nome = RUOLO_NOMINA.get(percorso.ruolo_target, RUOLO_NOMINA['TM'])
        else:
            return
        utente.ruolo = self.ruolo(nome)
        utente.save(update_fields=['ruolo'])

    def riepilogo(self, applica):
        self.stdout.write(self.style.SUCCESS('APPLICATO') if applica else self.style.WARNING('PROVA: nulla salvato'))
        for k, v in sorted(self.conta.items()):
            self.stdout.write(f'  {k}: {v}')
        if self.avvisi:
            self.stdout.write(f'\nDettagli ({len(self.avvisi)}):')
            for a in self.avvisi:
                self.stdout.write(f'  - {a}')
