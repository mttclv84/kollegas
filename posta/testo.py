"""Dal testo scritto nel pannello all'email HTML.

Sintassi semplice, con i pulsanti della barra:
  **grassetto**   [testo del link](https://...)   righe che iniziano con "- " = elenco puntato
  {nome} e {cognome} vengono sostituiti con quelli del destinatario.
Tutto il resto è testo: l'HTML scritto a mano viene mostrato così com'è (escape), mai eseguito."""
import html
import re

from django.conf import settings

GRASSETTO = re.compile(r'\*\*(.+?)\*\*')
LINK = re.compile(r'\[([^\]]+)\]\((https?://[^\s)]+)\)')
URL_NUDO = re.compile(r'(?<!["\'>=])(https?://[^\s<]+)')

COLORE = '#1F3864'


def personalizza(testo, nome='', cognome=''):
    return testo.replace('{nome}', nome or '').replace('{cognome}', cognome or '')


def _riga(t):
    t = html.escape(t, quote=True)
    t = GRASSETTO.sub(r'<strong>\1</strong>', t)
    segnaposti = []

    def _link(m):
        segnaposti.append(f'<a href="{m.group(2)}" style="color:{COLORE}">{m.group(1)}</a>')
        return f'\x00{len(segnaposti) - 1}\x00'
    t = LINK.sub(_link, t)
    t = URL_NUDO.sub(lambda m: f'<a href="{m.group(1)}" style="color:{COLORE}">{m.group(1)}</a>', t)
    return re.sub(r'\x00(\d+)\x00', lambda m: segnaposti[int(m.group(1))], t)


def corpo_html(testo):
    """Paragrafi (righe vuote), a capo, elenchi puntati, grassetto e link."""
    blocchi, elenco, paragrafo = [], [], []

    def chiudi_paragrafo():
        if paragrafo:
            blocchi.append('<p style="margin:0 0 14px">' + '<br>'.join(paragrafo) + '</p>')
            paragrafo.clear()

    def chiudi_elenco():
        if elenco:
            blocchi.append('<ul style="margin:0 0 14px;padding-left:22px">' + ''.join(f'<li>{v}</li>' for v in elenco) + '</ul>')
            elenco.clear()

    for riga in testo.replace('\r\n', '\n').split('\n'):
        s = riga.strip()
        if s.startswith(('- ', '• ')):
            chiudi_paragrafo()
            elenco.append(_riga(s[2:]))
        elif not s:
            chiudi_paragrafo()
            chiudi_elenco()
        else:
            chiudi_elenco()
            paragrafo.append(_riga(s))
    chiudi_paragrafo()
    chiudi_elenco()
    return ''.join(blocchi)


def corpo_testo(testo):
    """Versione solo testo (per i programmi di posta che non mostrano l'HTML)."""
    t = LINK.sub(r'\1 (\2)', testo)
    return GRASSETTO.sub(r'\1', t)


def pagina_html(oggetto, testo):
    """L'email completa, con l'intestazione Kollegas e il piede."""
    url = getattr(settings, 'FRONTEND_URL', '').rstrip('/')
    accedi = (f'<p style="margin:18px 0 0"><a href="{url}" style="display:inline-block;background:{COLORE};color:#fff;'
              f'text-decoration:none;padding:9px 18px;border-radius:6px;font-weight:600">Apri Kollegas</a></p>') if url else ''
    return f"""<!DOCTYPE html><html lang="it"><head><meta charset="utf-8"><title>{html.escape(oggetto)}</title></head>
<body style="margin:0;padding:0;background:#F3F4F6;font-family:Segoe UI,Arial,sans-serif;color:#1F2937">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F3F4F6;padding:24px 0"><tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#fff;border-radius:10px;overflow:hidden">
<tr><td style="background:{COLORE};color:#fff;padding:16px 24px;font-size:20px;font-weight:700;letter-spacing:.02em">Kollegas</td></tr>
<tr><td style="padding:24px;font-size:15px;line-height:1.55">{corpo_html(testo)}{accedi}</td></tr>
<tr><td style="padding:14px 24px;background:#F9FAFB;color:#6B7280;font-size:12px">Comunicazione inviata da Kollegas. Questo indirizzo non riceve risposte.</td></tr>
</table></td></tr></table></body></html>"""
