"""RECAP (22/12/2026): la tabella "Vacancies" del file Mapping Manager, negozio per negozio.

- Team ideale (no Plume): somma del Team Ideal del negozio (SM+AM+DM+TM+VM).
- Actual OPERATIVO TM-VM-DM-AM-SM (no long abs): manager di oggi senza le lunghe assenze.
- Vacancies = operativo − ideale; % vacancies = vacancies ÷ ideale.
- TM in Training: i GWU RA-TM del negozio (riga "GWU RA-TM in training" del Grand Total).
Stessi conteggi del Grand Total (utils/matrix.js, conta)."""
import io

from .services import RUOLI_MATRIX, ideale, negozi_matrix, persone_matrix, riga_persona

RUOLI = [k for k, _ in RUOLI_MATRIX]
SOGLIA_EVIDENZA = -0.15  # da -15% in giù la cella della % si colora di giallo, come nel file

INTESTAZIONI = ['STORES', 'Team ideale\n(no Plume)', 'Actual OPERATIVO\nTM-VM-DM-AM-SM\n(no long abs)',
                'Vacancies', '%\nvacancies', 'TM\nin\nTraining']


def nome_breve(store):
    nome = (store.nome or '').strip()
    if nome.lower().startswith('primark '):
        nome = nome[8:]
    # In Kollegas il nome finisce con il codice ("Arese 270"): qui il codice va davanti, una volta sola.
    if store.codice_store and nome.endswith(f' {store.codice_store}'):
        nome = nome[:-len(store.codice_store) - 1]
    return f'{store.codice_store} {nome}'.strip() if store.codice_store else nome


def righe_recap():
    negozi = list(negozi_matrix())
    per = {n.id: {'operativo': 0, 'gwu': 0} for n in negozi}
    for u in persone_matrix([n.id for n in negozi]):
        p = riga_persona(u)
        c = per.get(p['negozio'])
        if c is None:
            continue
        if p['ruolo'] == 'GWU':
            c['gwu'] += 1
        elif p['ruolo'] in RUOLI and not p['long_absence']:
            c['operativo'] += 1
    righe = []
    for n in negozi:
        team = sum(ideale(n).values())
        operativo, gwu = per[n.id]['operativo'], per[n.id]['gwu']
        vac = operativo - team
        righe.append({'negozio': nome_breve(n), 'codice': n.codice_store or '', 'ideale': team, 'operativo': operativo,
                      'vacancies': vac, 'percentuale': (vac / team) if team else None, 'tm_training': gwu})
    righe.sort(key=lambda r: (_numero(r['codice']), r['negozio']))
    t_ideale, t_oper = sum(r['ideale'] for r in righe), sum(r['operativo'] for r in righe)
    totale = {'negozio': 'TOTALE', 'ideale': t_ideale, 'operativo': t_oper, 'vacancies': t_oper - t_ideale,
              'percentuale': ((t_oper - t_ideale) / t_ideale) if t_ideale else None,
              'tm_training': sum(r['tm_training'] for r in righe)}
    return righe, totale


def _numero(codice):
    try:
        return int(codice)
    except (TypeError, ValueError):
        return 10 ** 6


def excel_recap(oggi):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    righe, totale = righe_recap()
    wb = Workbook()
    ws = wb.active
    ws.title = 'RECAP'
    sottile = Side(style='thin', color='7F7F7F')
    bordo = Border(left=sottile, right=sottile, top=sottile, bottom=sottile)
    testata = PatternFill('solid', fgColor='BFE3EE')
    giallo = PatternFill('solid', fgColor='FCE9A6')
    grigio = PatternFill('solid', fgColor='D9D9D9')

    ws.append(INTESTAZIONI)
    for cella in ws[1]:
        cella.font = Font(bold=True, size=10)
        cella.fill = testata
        cella.border = bordo
        cella.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    ws.row_dimensions[1].height = 48

    def scrivi(r, finale=False):
        ws.append([r['negozio'], r['ideale'], r['operativo'], r['vacancies'], r['percentuale'], r['tm_training']])
        riga = ws[ws.max_row]
        for i, cella in enumerate(riga):
            cella.border = bordo
            cella.alignment = Alignment(horizontal='left' if i == 0 else 'center', vertical='center')
            if finale:
                cella.font = Font(bold=True)
                cella.fill = grigio
        riga[4].number_format = '0%'
        if not finale and r['percentuale'] is not None and round(r['percentuale'], 2) <= SOGLIA_EVIDENZA:
            riga[4].fill = giallo
            riga[4].font = Font(color='B45309')

    for r in righe:
        scrivi(r)
    scrivi(totale, finale=True)
    for colonna, larghezza in zip('ABCDEF', (26, 13, 18, 12, 12, 10)):
        ws.column_dimensions[colonna].width = larghezza
    ws.freeze_panes = 'A2'
    ws.append([])
    ws.append([f'Kollegas · Matrix · dati al {oggi:%d/%m/%Y}'])
    ws.cell(row=ws.max_row, column=1).font = Font(italic=True, color='7F7F7F', size=9)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
