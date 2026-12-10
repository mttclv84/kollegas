"""Riporta alla regola la data di nomina dei percorsi non ancora nominati.

Regola (10/12/2026): la nomina è il 1° giorno del mese dopo la fine del percorso.
Tocca solo i percorsi con la nomina ancora futura; lo storico resta com'è.
Sposta anche i "Salva e blocca" e le comunicazioni delle destinazioni sulla nuova data.

    python manage.py ricalcola_nomine_gwu            # prova, non salva nulla
    python manage.py ricalcola_nomine_gwu --applica
"""
from collections import Counter

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from gwu import regole
from gwu.models import BloccoDestinazioni, ComunicazioneDestinazioni, PercorsoGWU


class Command(BaseCommand):
    help = 'Ricalcola con la regola la data di nomina dei percorsi GWU non ancora nominati.'

    def add_arguments(self, parser):
        parser.add_argument('--applica', action='store_true')

    def handle(self, *args, applica=False, **kwargs):
        oggi = timezone.localdate()
        cambi = []
        for p in PercorsoGWU.objects.filter(data_nomina__gt=oggi).order_by('data_nomina', 'cognome'):
            nuova = regole.fine_percorso(p.data_start, p.provenienza)
            if nuova != p.data_nomina:
                cambi.append((p, p.data_nomina, nuova))
        per_data = Counter((vecchia, nuova) for _, vecchia, nuova in cambi)
        self.stdout.write(f'Percorsi da ricalcolare: {len(cambi)}')
        for (vecchia, nuova), n in sorted(per_data.items()):
            self.stdout.write(f'  {vecchia:%d/%m/%Y} -> {nuova:%d/%m/%Y}: {n}')
        if not applica:
            self.stdout.write('Prova: nessuna modifica salvata. Rilancia con --applica.')
            return
        with transaction.atomic():
            gruppi = set()
            for p, vecchia, nuova in cambi:
                PercorsoGWU.objects.filter(pk=p.pk).update(data_nomina=nuova)
                gruppi.add((p.edizione, p.provenienza, vecchia, nuova))
            spostati = 0
            for edizione, provenienza, vecchia, nuova in gruppi:
                for modello in (BloccoDestinazioni, ComunicazioneDestinazioni):
                    if not modello.objects.filter(edizione=edizione, provenienza=provenienza, data_nomina=nuova).exists():
                        spostati += modello.objects.filter(edizione=edizione, provenienza=provenienza,
                                                           data_nomina=vecchia).update(data_nomina=nuova)
        self.stdout.write(self.style.SUCCESS(f'Fatto: {len(cambi)} nomine ricalcolate, {spostati} blocchi/comunicazioni spostati.'))
