"""Il People&Culture (sm<codice>) è legato a un solo negozio; più negozi li gestisce solo
il P&C BP (04/12/2026). Si cambia l'argomento solo se l'Admin non l'ha già modificato dall'app."""
from django.db import migrations

VECCHIO_TITOLO = 'People&Culture e P&C BP: lavorare su più negozi'
NUOVO_TITOLO = 'P&C BP: lavorare su più negozi'
VECCHIO_INIZIO = ("Se hai il profilo **People&Culture** o **P&C BP**, in Kollegas lavori come lo Store dei negozi "
                  "che ti ha assegnato l'Admin: puoi fare tutto quello che fa lo Store, un negozio alla volta.")
NUOVO_INIZIO = ("Se hai il profilo **P&C BP**, in Kollegas lavori come lo Store dei negozi che ti ha assegnato "
                "l'Admin: puoi fare tutto quello che fa lo Store, un negozio alla volta.\n\n"
                "Il profilo **People&Culture** del negozio (sm seguito dal codice del negozio) lavora invece "
                "solo sul proprio negozio, esattamente come lo Store.")


def aggiorna(apps, schema_editor):
    a = apps.get_model('guida', 'ArgomentoGuida').objects.filter(profilo='store', titolo=VECCHIO_TITOLO).first()
    if a and VECCHIO_INIZIO in a.contenuto:
        a.titolo = NUOVO_TITOLO
        a.contenuto = a.contenuto.replace(VECCHIO_INIZIO, NUOVO_INIZIO)
        a.save()


def ripristina(apps, schema_editor):
    a = apps.get_model('guida', 'ArgomentoGuida').objects.filter(profilo='store', titolo=NUOVO_TITOLO).first()
    if a:
        a.titolo = VECCHIO_TITOLO
        a.contenuto = a.contenuto.replace(NUOVO_INIZIO, VECCHIO_INIZIO)
        a.save()


class Migration(migrations.Migration):

    dependencies = [
        ('guida', '0012_pc_bp'),
    ]

    operations = [
        migrations.RunPython(aggiorna, ripristina),
    ]
