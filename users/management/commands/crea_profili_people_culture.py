"""Crea un profilo People&Culture per ogni negozio attivo: sm<codice>@primark.it, che
lavora sul proprio negozio (altri negozi si aggiungono da Gestione Account).

Senza --applica esegue solo una prova. La password: se è impostata KOLLEGAS_PASSWORD_COMUNE
riceve la password comune temporanea (da cambiare al primo accesso, con scadenza);
altrimenti resta senza password e l'Admin la genera con "Reset password".
I profili già esistenti con la stessa email non vengono toccati."""
from datetime import date, datetime, time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from stores.models import Store
from users.models import User


class Command(BaseCommand):
    help = 'Crea i profili People&Culture sm<codice>@primark.it, uno per negozio attivo.'

    def add_arguments(self, parser):
        parser.add_argument('--applica', action='store_true')
        parser.add_argument('--scadenza', help='Ultimo giorno valido della password comune (AAAA-MM-GG).')
        parser.add_argument('--escludi', nargs='*', default=[], help='Codici negozio da saltare (es. 979).')

    def handle(self, *args, **options):
        comune = settings.KOLLEGAS_PASSWORD_COMUNE
        scadenza = None
        if options.get('scadenza'):
            try:
                scadenza = timezone.make_aware(datetime.combine(date.fromisoformat(options['scadenza']), time(23, 59)))
            except ValueError:
                raise CommandError('Scadenza non valida: usa il formato AAAA-MM-GG.')

        escludi = set(options['escludi'])
        negozi = [s for s in Store.objects.filter(is_active=True).order_by('codice_store')
                  if s.codice_store.strip().isdigit() and s.codice_store.strip() not in escludi]
        senza_codice = [s for s in Store.objects.filter(is_active=True).exclude(pk__in=[s.pk for s in negozi])
                        if s.codice_store.strip() not in escludi]
        creati, esistenti = [], []
        with transaction.atomic():
            for negozio in negozi:
                codice = negozio.codice_store.strip()
                email = f'sm{codice}@primark.it'
                if User.objects.filter(email__iexact=email).exists():
                    esistenti.append(email)
                    continue
                u = User(email=email, cognome=f'SM{codice}', nome=negozio.nome, livello_accesso='pc',
                         store=negozio, sesso='NS')
                if comune:
                    u.imposta_password_temporanea(comune)
                    if scadenza:
                        u.password_scadenza = scadenza
                else:
                    u.set_unusable_password()
                u.save()
                u.negozi_gestiti.set([negozio])
                creati.append(f'{email}  ->  {negozio.nome}')
            if not options['applica']:
                transaction.set_rollback(True)

        for riga in creati:
            self.stdout.write(f'  + {riga}')
        for email in esistenti:
            self.stdout.write(f'  = già presente: {email}')
        for s in senza_codice:
            self.stdout.write(self.style.WARNING(f'  ! negozio senza codice numerico, saltato: {s.nome}'))
        self.stdout.write('Password: ' + ('comune temporanea, da cambiare al primo accesso' if comune
                                          else 'nessuna, da generare con Reset password'))
        esito = 'CREATI' if options['applica'] else 'PROVA, nessuna modifica salvata'
        self.stdout.write(self.style.SUCCESS(f'{len(creati)} profili — {esito}.'))
