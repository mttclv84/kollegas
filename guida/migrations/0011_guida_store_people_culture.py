"""Guida Store (la legge anche il People&Culture): argomento sul lavoro su più negozi
(03/12/2026), in coda. Se l'Admin ha già un argomento con lo stesso titolo non fa nulla."""
from django.db import migrations

TITOLO = 'People&Culture: lavorare su più negozi'
TESTO = """Se hai il profilo **People&Culture**, in Kollegas lavori come lo Store dei negozi che ti ha assegnato l'Admin: puoi fare tutto quello che fa lo Store, un negozio alla volta.

1. In alto a destra trovi il menu **Negozio**, con il negozio su cui stai lavorando.
2. Per passare a un altro negozio sceglilo dal menu: la pagina si ricarica con i dati del nuovo negozio.
3. Da quel momento iscrizioni, richieste, Gestione Account, Panel Formazione EHS e richieste di aula riguardano solo il negozio scelto.

Prima di iscrivere qualcuno o inviare una richiesta, controlla sempre il negozio nel menu in alto.

Le richieste che invii arrivano all'Admin e all'EHS Admin con la dicitura **People&Culture** e il tuo nome. Lo Store del negozio vede le stesse richieste, e tu vedi anche le sue.

Se nel menu manca un negozio che segui, oppure compare "nessun negozio assegnato", scrivi da **Assistenza**: i negozi li assegna l'Admin."""


def aggiungi(apps, schema_editor):
    Argomento = apps.get_model('guida', 'ArgomentoGuida')
    store = Argomento.objects.filter(profilo='store')
    if not store.exists() or store.filter(titolo=TITOLO).exists():
        return
    ordine = max(store.values_list('ordine', flat=True)) + 1
    Argomento.objects.create(profilo='store', titolo=TITOLO, contenuto=TESTO, ordine=ordine)


def togli(apps, schema_editor):
    apps.get_model('guida', 'ArgomentoGuida').objects.filter(profilo='store', titolo=TITOLO).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('guida', '0010_profilo_people_culture'),
    ]

    operations = [
        migrations.RunPython(aggiungi, togli),
    ]
