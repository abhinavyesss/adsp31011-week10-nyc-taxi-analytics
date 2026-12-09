'''
PDF export of one answer: the question, the SQL, the chart and the result table.

The chart is rendered server-side to PNG with vl-convert (no browser needed); the PDF is built with fpdf2.
Text uses Lexend from app/static/ when the font files are present. Otherwise it falls back to fpdf2's
built-in Helvetica, which is Latin-1 only, so text is then made Latin-1 safe (e.g. '→' becomes '->').
'''

from datetime import datetime, timezone
import io
import os

from fpdf import FPDF
import pandas as pd
import vl_convert as vlc

MAX_PDF_ROWS = 50
CHART_EXPORT_WIDTH = 700  # Pixels; scaled to the page width in the PDF.

FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
FONT_REGULAR = os.path.join(FONT_DIR, 'Lexend-Regular.ttf')
FONT_BOLD = os.path.join(FONT_DIR, 'Lexend-Bold.ttf')
HAS_LEXEND = os.path.isfile(FONT_REGULAR) and os.path.isfile(FONT_BOLD)
FONT = 'Lexend' if HAS_LEXEND else 'Helvetica'

# Letting vl-convert find Lexend too, so the chart image in the PDF matches the app.
if HAS_LEXEND:
    vlc.register_font_directory(FONT_DIR)

def _safe(text) -> str:

    '''Make any value printable: Lexend is covering Unicode; Helvetica needs Latin-1.'''

    # Lexend has no arrow glyph (U+2192), so the route arrow is always written as '->'.
    text = str(text).replace('→', '->')
    if HAS_LEXEND:
        return text
    text = text.replace('—', '-').replace('–', '-')

    return text.encode('latin-1', 'replace').decode('latin-1')

def _format_cell(value) -> str:

    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ''
    if isinstance(value, float):
        return '{:,.0f}'.format(value) if value.is_integer() else '{:,.2f}'.format(value)
    if isinstance(value, int):
        return '{:,}'.format(value)

    return _safe(value)

def chart_to_png(chart) -> bytes:

    '''Render an Altair chart to PNG at a fixed width (container-width charts cannot be rendered off-screen).'''

    sized = chart.properties(width=CHART_EXPORT_WIDTH)

    return vlc.vegalite_to_png(sized.to_json(), scale=2)

def build_pdf(question: str, sql: str, df: pd.DataFrame, chart, chart_title: str | None, meta: dict,
              summary: str = '', assumptions: list | None = None, caveats: list | None = None) -> bytes:

    '''Return the PDF as bytes. Wide results (more than 6 columns) use landscape pages.'''

    pdf = FPDF(orientation='L' if df.shape[1] > 6 else 'P', unit='mm', format='A4')
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_title('NYC Urban Mobility Q&A - answer report')
    if HAS_LEXEND:
        pdf.add_font('Lexend', '', FONT_REGULAR)
        pdf.add_font('Lexend', 'B', FONT_BOLD)
    pdf.add_page()
    page_w = pdf.w - pdf.l_margin - pdf.r_margin

    # Header.
    pdf.set_font(FONT, 'B', 16)
    pdf.cell(0, 10, 'NYC Urban Mobility Q&A', new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(FONT, '', 8)
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    pdf.multi_cell(0, 4, _safe('Generated {} | Model: {} | Rows: {:,} | Data scanned: {}'.format(
        stamp, meta.get('model', '-'), len(df), meta.get('scanned', '-'))), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(3)

    # Question.
    pdf.set_font(FONT, 'B', 11)
    pdf.cell(0, 7, 'Question', new_x='LMARGIN', new_y='NEXT')
    pdf.set_font(FONT, '', 10)
    pdf.multi_cell(0, 5, _safe(question), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(2)

    # Answer, assumptions and data notes (each section only when present).
    if summary:
        pdf.set_font(FONT, 'B', 11)
        pdf.cell(0, 7, 'Answer', new_x='LMARGIN', new_y='NEXT')
        pdf.set_font(FONT, '', 10)
        pdf.multi_cell(0, 5, _safe(summary), new_x='LMARGIN', new_y='NEXT')
        pdf.ln(2)
    for heading, items in (('Assumptions the query made', assumptions), ('Data notes', caveats)):
        if items:
            pdf.set_font(FONT, 'B', 11)
            pdf.cell(0, 7, heading, new_x='LMARGIN', new_y='NEXT')
            pdf.set_font(FONT, '', 9)
            for item in items:
                pdf.multi_cell(0, 4.5, _safe('- {}'.format(item)), new_x='LMARGIN', new_y='NEXT')
            pdf.ln(2)

    # SQL.
    pdf.set_font(FONT, 'B', 11)
    pdf.cell(0, 7, 'Generated SQL', new_x='LMARGIN', new_y='NEXT')
    pdf.set_font('Courier', '', 8)
    pdf.set_fill_color(245, 245, 245)
    pdf.multi_cell(0, 4, _safe(sql), fill=True, new_x='LMARGIN', new_y='NEXT')
    pdf.ln(3)

    # Chart.
    if chart is not None:
        pdf.set_font(FONT, 'B', 11)
        pdf.cell(0, 7, _safe(chart_title or 'Chart'), new_x='LMARGIN', new_y='NEXT')
        png = chart_to_png(chart)
        pdf.image(io.BytesIO(png), w=page_w)
        pdf.ln(3)

    # Result table (first MAX_PDF_ROWS rows).
    pdf.set_font(FONT, 'B', 11)
    pdf.cell(0, 7, 'Result', new_x='LMARGIN', new_y='NEXT')
    shown = df.head(MAX_PDF_ROWS)
    pdf.set_font(FONT, '', 7)
    
    with pdf.table(first_row_as_headings=True, line_height=4, text_align='LEFT') as table:
        header = table.row()
        for col in shown.columns:
            header.cell(_safe(col))
        for record in shown.astype(object).itertuples(index=False):
            row = table.row()
            for value in record:
                row.cell(_format_cell(value))
    
    if len(df) > MAX_PDF_ROWS:
        pdf.set_font(FONT, '', 8)
        pdf.cell(0, 6, _safe('Showing the first {} of {:,} rows.'.format(MAX_PDF_ROWS, len(df))), new_x='LMARGIN', new_y='NEXT')

    return bytes(pdf.output())
