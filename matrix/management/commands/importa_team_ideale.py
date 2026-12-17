"""importa_team_ideale <file.xlsm> [--applica]

Legge il Team Ideal dal foglio RECAP del file "Mapping Manager" (righe SM, AM, DM, TeM, VM;
un negozio per colonna, riconosciuto dalle prime 3 cifre) e lo scrive nel cluster del negozio.
Senza --applica mostra solo le differenze."""
import re

import openpyxl
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from stores.models import Store, StoreCluster
from users.models import AuditLog

from matrix.services import CAMPI_IDEALE, ideale

RIGHE = {'SM': 'SM', 'AM': 'AM', 'DM': 'DM', 'TEM': 'TM', 'TM': 'TM', 'VM': 'VM'}


class Command(BaseCommand):
    help = 'Team Ideal dal foglio RECAP del file Mapping Manager'

    def add_arguments(self, parser):
        parser.add_argument('file')
        parser.add_argument('--applica', action='store_true')

    def handle(self, file, applica, **_):
        ws = openpyxl.load_workbook(file, data_only=True)['RECAP']
        # Blocco TEAM IDEALE: la riga "ruolo" con i negozi, poi le righe dei ruoli fino alla riga vuota.
        riga_testata = next((r for r in range(1, 15) if str(ws.cell(r, 2).value or '').strip().lower() == 'ruolo'), None)
        if not riga_testata:
            raise CommandError('Nel foglio RECAP non trovo la riga "ruolo" del Team Ideale.')
        colonne = {}
        for c in range(3, ws.max_column + 1):
            m = re.match(r'\s*(\d{3})', str(ws.cell(riga_testata, c).value or ''))
            if m:
                colonne[c] = m.group(1)
            elif str(ws.cell(riga_testata, c).value or '').strip().upper() == 'TOTAL':
                break
        valori = {}
        for r in range(riga_testata + 1, riga_testata + 10):
            k = RIGHE.get(str(ws.cell(r, 2).value or '').strip().upper())
            if not k:
                continue
            for c, codice in colonne.items():
                valori.setdefault(codice, {})[k] = int(ws.cell(r, c).value or 0)

        cambi = []
        for codice, nuovo in sorted(valori.items()):
            negozio = Store.objects.filter(codice_store=codice, is_active=True).first()
            if not negozio:
                self.stdout.write(f'  ? {codice}: negozio non trovato in Kollegas')
                continue
            vecchio = ideale(negozio)
            diff = {k: (vecchio[k], v) for k, v in nuovo.items() if vecchio[k] != v}
            if diff:
                cambi.append((negozio, nuovo, diff))
                self.stdout.write(f'  {negozio.nome}: ' + ', '.join(f'{k} {a}→{b}' for k, (a, b) in diff.items()))
        self.stdout.write(f'Negozi nel file: {len(valori)} · da aggiornare: {len(cambi)}')
        if not applica:
            self.stdout.write(self.style.WARNING('Anteprima: nulla salvato. Aggiungi --applica per salvare.'))
            return
        with transaction.atomic():
            for negozio, nuovo, diff in cambi:
                cluster, _ = StoreCluster.objects.get_or_create(store=negozio)
                for k, v in nuovo.items():
                    setattr(cluster, CAMPI_IDEALE[k], v)
                cluster.save()
                AuditLog.objects.create(actor=None, azione='modifica', target_tipo='Team Ideal', target_id=negozio.id,
                                        target_repr=negozio.nome, dettaglio='Dal file Mapping Manager: ' + ', '.join(
                                            f'{k} {a}→{b}' for k, (a, b) in diff.items()))
        self.stdout.write(self.style.SUCCESS(f'Aggiornati {len(cambi)} negozi.'))
