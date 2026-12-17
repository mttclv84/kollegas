"""importa_foto_mapping <file.xlsm> [--applica] [--sovrascrivi]

Prende le foto dai fogli dei negozi del file "Mapping Manager" e le mette sul profilo della persona
(campo foto, usato dal Mapping). Abbina per nome e cognome (senza accenti, in qualunque ordine);
a parità di nome preferisce la persona del negozio del foglio. Senza --applica non salva nulla.
Chi ha già una foto la tiene, salvo --sovrascrivi."""
import re
from collections import defaultdict

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction

from users.models import AuditLog, User

from matrix.foto_excel import leggi_foto, normalizza


def riduci(dati, lato=400):
    """JPEG di al massimo `lato` pixel: le foto del file pesano ~300 KB, nel database ne bastano ~30."""
    from io import BytesIO
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(BytesIO(dati)))
    if im.mode in ('RGBA', 'LA', 'P'):
        im = im.convert('RGBA')
        fondo = Image.new('RGB', im.size, 'white')
        fondo.paste(im, mask=im.split()[-1])
        im = fondo
    im = im.convert('RGB')
    im.thumbnail((lato, lato))
    out = BytesIO()
    im.save(out, 'JPEG', quality=85, optimize=True)
    return out.getvalue()


def chiave(testo):
    return tuple(sorted(normalizza(testo).split()))


def parole(testo):
    """Parole del nome senza iniziali (es. "Corina M. Trandafir" → corina, trandafir)."""
    return {p for p in normalizza(testo).replace("'", '').split() if len(p) > 1}


def compatti(testo):
    return normalizza(testo).replace(' ', '')


def tollerante(nome, tutti, codice):
    """Secondo passaggio: una parola in più o in meno (secondo nome), iniziali, apostrofi.
    Vale solo se resta UNA persona (prima tra quelle del negozio del foglio)."""
    pf = parole(nome)
    if len(pf) < 2:
        return None
    trovati = [u for u in tutti
               if (lambda pu: len(pu & pf) >= 2 and (pu <= pf or pf <= pu))(parole(f'{u.nome} {u.cognome}'))
               or compatti(f'{u.nome} {u.cognome}') == compatti(nome) or compatti(f'{u.cognome} {u.nome}') == compatti(nome)]
    del_negozio = [u for u in trovati if u.store_id and u.store.codice_store == codice]
    for gruppo in (del_negozio, [u for u in trovati if u.is_active], trovati):
        if len(gruppo) == 1:
            return gruppo[0]
    return None


class Command(BaseCommand):
    help = 'Foto del mapping dal file Mapping Manager (.xlsm)'

    def add_arguments(self, parser):
        parser.add_argument('file')
        parser.add_argument('--applica', action='store_true')
        parser.add_argument('--sovrascrivi', action='store_true')

    def handle(self, file, applica, sovrascrivi, **_):
        foto = leggi_foto(file, lambda n: bool(re.match(r'^\d{3}', n)))
        per_nome = defaultdict(list)
        tutti = list(User.objects.filter(profilo_ra=False).exclude(livello_accesso__in=('store', 'fornitore', 'pc')).select_related('store'))
        for u in User.objects.filter(profilo_ra=False).exclude(livello_accesso__in=('store', 'fornitore', 'pc')).select_related('store'):
            per_nome[chiave(f'{u.nome} {u.cognome}')].append(u)

        fatte, gia, non_trovati, omonimi, visti = [], [], [], [], set()
        for f in foto:
            candidati = per_nome.get(chiave(f['nome']), [])
            codice = f['foglio'][:3]
            if len(candidati) > 1:
                del_negozio = [u for u in candidati if u.store_id and u.store.codice_store == codice]
                attivi = [u for u in candidati if u.is_active]
                candidati = del_negozio if len(del_negozio) == 1 else attivi if len(attivi) == 1 else candidati
            if not candidati:
                u = tollerante(f['nome'], tutti, codice)
                if not u:
                    non_trovati.append(f)
                    continue
                candidati = [u]
                f['tollerante'] = f'{u.nome} {u.cognome}'

            if len(candidati) > 1:
                omonimi.append(f)
                continue
            u = candidati[0]
            if u.id in visti:
                continue  # stessa persona in due punti del foglio (es. lunghe assenze)
            visti.add(u.id)
            if u.foto and not sovrascrivi:
                gia.append((f, u))
                continue
            fatte.append((f, u))

        self.stdout.write(f'Foto lette dal file: {len(foto)}')
        self.stdout.write(f'Da mettere sul profilo: {len(fatte)}')
        for f, u in fatte:
            if f.get('tollerante'):
                self.stdout.write(f'   ~ {f["foglio"]} {f["cella"]}: "{f["nome"]}" → {f["tollerante"]} (nome simile)')
        self.stdout.write(f'Già con una foto (restano com\'è): {len(gia)}')
        self.stdout.write(f'Nome non trovato in Kollegas: {len(non_trovati)}')
        for f in non_trovati:
            self.stdout.write(f'   - {f["foglio"]} {f["cella"]}: {f["nome"]}')
        self.stdout.write(f'Omonimi non risolti: {len(omonimi)}')
        for f in omonimi:
            self.stdout.write(f'   - {f["foglio"]} {f["cella"]}: {f["nome"]}')
        if not applica:
            self.stdout.write(self.style.WARNING('Anteprima: nulla salvato. Aggiungi --applica per salvare.'))
            return
        with transaction.atomic():
            for f, u in fatte:
                u.foto.save(f'mapping_{u.id}.jpg', ContentFile(riduci(f['immagine'])), save=False)
                u.save(update_fields=['foto'])
                AuditLog.objects.create(actor=None, azione='modifica', target_tipo='utente', target_id=u.id,
                                        target_repr=str(u), dettaglio=f'Foto dal file Mapping Manager ({f["foglio"]} {f["cella"]})')
        self.stdout.write(self.style.SUCCESS(f'Salvate {len(fatte)} foto.'))
