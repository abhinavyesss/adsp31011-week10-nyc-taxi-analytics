'''
NYC Urban Mobility: Ask questions in plain English, get SQL-backed answers.

Flow: 
    question -> Gemini (Vertex AI / Gemini Enterprise Agent Platform) writes BigQuery SQL
    -> sql_guard validates it -> dry run (cost check) -> BigQuery executes -> SQL + table + chart.

Auth: 
    Application Default Credentials only. On Cloud Run that is the service account attached to the
    service; locally it is `gcloud auth application-default login`. No API keys anywhere.
'''

import json
import os
import time

import altair as alt
from google import genai
from google.api_core import exceptions as gexc
import google.auth
from google.cloud import bigquery
from google.genai import errors as genai_errors
from google.genai import types
import pandas as pd
import streamlit as st

from pdf_report import build_pdf
from prompt import SCHEMA, build_repair_prompt, build_system_prompt
from sql_guard import validate_sql

# ---------------------------------------------------------------------
# 1. Config (non-secret settings only, all overridable via env vars set in deploy.sh).
# ---------------------------------------------------------------------
_, _ADC_PROJECT = google.auth.default()
PROJECT_ID = os.environ.get('GOOGLE_CLOUD_PROJECT') or _ADC_PROJECT
VERTEX_LOCATION = os.environ.get('VERTEX_LOCATION', 'global')  # Gemini 3.x models are served from the global endpoint.
GEMINI_MODELS = [m.strip() for m in os.environ.get('GEMINI_MODELS', 'gemini-3.8-flash,gemini-3.7-flash').split(',') if m.strip()]
BQ_DATASET = os.environ.get('BQ_DATASET', 'nyc_taxi')
BQ_TABLE = os.environ.get('BQ_TABLE', 'trips_analytical')
BQ_LOCATION = os.environ.get('BQ_LOCATION', 'US')
MAX_BYTES_BILLED = int(float(os.environ.get('MAX_GB_BILLED', '10')) * 1024**3)  # Hard cost cap per query.
MAX_RESULT_ROWS = 1000

TABLE_FQN = '{}.{}.{}'.format(PROJECT_ID, BQ_DATASET, BQ_TABLE)

REQUIRED_QUESTIONS = [
    'Which borough has the highest number of trips?',
    'What are the top 10 busiest pickup zones?',
    'How does trip volume change by hour of day?',
    'What are the most common pickup-to-dropoff routes?',
]

TIME_COLUMN_HINTS = ('hour', 'month', 'date', 'week', 'dayofweek', 'day_of_week', 'time', 'year')

# Mapping common alias fragments to readable words for chart titles and axis labels.
LABEL_WORDS = {
    'n': 'number of',
    'num': 'number of',
    'cnt': 'count of',
    'avg': 'average',
    'pct': '%',
    'p50': 'median',
    'med': 'median',
    'mi': '(miles)',
    'min': '(min)',
    'mph': '(mph)',
    'usd': '($)',
    'dayofweek': 'day of week',
    'dayname': 'day',
    'pu': 'pickup',
    'do': 'dropoff',
    'id': 'ID',
    'fhv': 'FHV',
}

# Chart layout rules.
VERTICAL_MAX_BARS = 15 # Vertical bars with slanted labels up to this many bars...
VERTICAL_MAX_LABEL_CHARS = 32 # ...and only while labels stay short (zone names fit); long labels (e.g. routes) read better horizontally.
MAX_BARS = 50
SERIES_MAGNITUDE_RATIO = 20 # Extra numeric columns join a line chart only if within 20x the main metric's scale.
SEQUENTIAL_RANGE = ['#9ecae1', '#08306b'] # Light to dark blue; the lightest shade stays visible on white.
DIVERGING_SCHEME = 'redblue' # Red for negative, blue for positive, neutral at 0.

def log_event(**fields):

    '''Write one JSON line per event to Cloud Logging. Used later for the AI-agent evaluation.'''

    print(json.dumps({'app': 'taxi-gemini', **fields}, default=str), flush=True)

# ---------------------------------------------------------------------
# 2. Clients (created once per container).
# ---------------------------------------------------------------------
@st.cache_resource
def get_bq_client() -> bigquery.Client:

    return bigquery.Client(project=PROJECT_ID, location=BQ_LOCATION)

@st.cache_resource
def get_genai_client() -> genai.Client:

    # Setting enterprise=True selects the Gemini Enterprise Agent Platform (formerly Vertex AI) endpoint, authenticated with ADC.

    return genai.Client(enterprise=True, project=PROJECT_ID, location=VERTEX_LOCATION)

# ---------------------------------------------------------------------
# 3. Gemini: question -> SQL.
# ---------------------------------------------------------------------
def call_gemini(contents) -> tuple[str, str]:

    '''Try each configured model in order; fall through only if a model is not found (retired or not enabled).'''

    client = get_genai_client()
    config = types.GenerateContentConfig(
        system_instruction=build_system_prompt(TABLE_FQN),
        temperature=0.0,  # Deterministic: same question -> same SQL, which matters for a demo and for evaluation.
    )
    last_error = None
    for model in GEMINI_MODELS:
        try:
            response = client.models.generate_content(model=model, contents=contents, config=config)

            return (response.text or '').strip(), model
        except genai_errors.ClientError as e:
            if e.code == 404:
                last_error = e
                log_event(event='model_not_found', model=model)
                continue
            raise

    raise RuntimeError('None of the configured Gemini models are available: {}. Last error: {}'.format(GEMINI_MODELS, last_error))

@st.cache_data(ttl=3600, show_spinner=False)
def generate_sql(question: str) -> tuple[str, str]:

    return call_gemini(question)

def repair_sql(question: str, bad_sql: str, error: str) -> tuple[str, str]:

    contents = [
        types.Content(role='user', parts=[types.Part(text=question)]),
        types.Content(role='model', parts=[types.Part(text=bad_sql)]),
        types.Content(role='user', parts=[types.Part(text=build_repair_prompt(question, bad_sql, error))]),
    ]

    return call_gemini(contents)

# ---------------------------------------------------------------------
# 4. BigQuery: dry run (cost check) + execution.
# ---------------------------------------------------------------------
def dry_run_bytes(sql: str) -> int:

    job = get_bq_client().query(sql, job_config=bigquery.QueryJobConfig(dry_run=True, use_query_cache=False))

    return job.total_bytes_processed or 0

@st.cache_data(ttl=3600, show_spinner=False)
def run_query(sql: str) -> tuple[pd.DataFrame, int, bool]:

    job_config = bigquery.QueryJobConfig(maximum_bytes_billed=MAX_BYTES_BILLED, use_query_cache=True)
    job = get_bq_client().query(sql, job_config=job_config)
    df = job.result(timeout=120, max_results=MAX_RESULT_ROWS).to_dataframe()

    return df, job.total_bytes_processed or 0, bool(job.cache_hit)

def execute_with_guards(sql: str) -> tuple[pd.DataFrame | None, dict, str | None]:

    '''Dry run, enforce the cost cap, then run. Returns (df, stats, error_message).'''

    try:
        est = dry_run_bytes(sql)
    except gexc.GoogleAPICallError as e:
        return None, {}, getattr(e, 'message', str(e))
    if est > MAX_BYTES_BILLED:
        return None, {'estimated_bytes': est}, (
            'Query would scan {:.1f} GB, above the {:.0f} GB safety cap. '
            'Try a narrower question (e.g. one trip type or a date range).'.format(est / 1024**3, MAX_BYTES_BILLED / 1024**3)
        )
    start = time.time()
    try:
        df, billed, cache_hit = run_query(sql)
    except gexc.GoogleAPICallError as e:
        return None, {'estimated_bytes': est}, getattr(e, 'message', str(e))
    except Exception as e:  # For example, a result timeout.
        return None, {'estimated_bytes': est}, 'Query failed: {}'.format(e)
    stats = {'estimated_bytes': est, 'bytes_processed': billed, 'cache_hit': cache_hit, 'seconds': time.time() - start}

    return df, stats, None

# ---------------------------------------------------------------------
# 5. Chart: pick a sensible chart from the result shape, or none.
# ---------------------------------------------------------------------
def _normalise_types(df: pd.DataFrame) -> pd.DataFrame:

    df = df.copy()
    for col in df.columns:
        dtype = str(df[col].dtype)
        
        if dtype in ('dbdate', 'dbtime') or 'datetime' in dtype:
            df[col] = pd.to_datetime(df[col].astype(str), errors='coerce')
        
        elif dtype in ('Int64', 'Float64'):  # Nullable BigQuery ints/floats, because pd.NA does not serialise for Altair.
            df[col] = df[col].astype('float64')
        
        elif df[col].dtype == object:
            converted = pd.to_numeric(df[col], errors='coerce')  # BigQuery NUMERIC arrives as Decimal objects.
            if converted.notna().all():
                df[col] = converted

    return df

def _label(col: str) -> str:

    '''Turn a snake_case column alias into a readable label, e.g. n_trips -> Number of trips.'''

    words = [LABEL_WORDS.get(w, w) for w in col.lower().split('_') if w]
    if '%' in words:  # Moving the percent sign to the end, e.g. pct_share -> Share (%).
        words = [w for w in words if w != '%'] + ['(%)']
    text = ' '.join(words).strip()

    return text[:1].upper() + text[1:]

def _color_scale(values: pd.Series) -> alt.Scale:

    '''Diverging scale centred on 0 when the values cross zero, otherwise a light-to-dark sequential scale.'''

    if values.min() < 0 < values.max():
        return alt.Scale(scheme=DIVERGING_SCHEME, domainMid=0)

    return alt.Scale(range=SEQUENTIAL_RANGE)

def _bar_chart(df: pd.DataFrame, x: str, y: str, x_label: str, y_label: str):

    '''Vertical bars with slanted labels for few, short categories; horizontal bars otherwise. Colour follows the value.'''

    plot_df = df.head(MAX_BARS)
    max_label_chars = plot_df[x].astype(str).str.len().max()
    color = alt.Color('{}:Q'.format(y), scale=_color_scale(plot_df[y]), legend=None)
    tooltip = list(plot_df.columns)

    if len(plot_df) <= VERTICAL_MAX_BARS and max_label_chars <= VERTICAL_MAX_LABEL_CHARS:
        return alt.Chart(plot_df).mark_bar().encode(
            x=alt.X('{}:N'.format(x), sort=None, title=x_label, axis=alt.Axis(labelAngle=-45, labelLimit=220)),  # Keeping the query's ORDER BY.
            y=alt.Y('{}:Q'.format(y), title=y_label),
            color=color,
            tooltip=tooltip,
        ).properties(height=380)

    return alt.Chart(plot_df).mark_bar().encode(
        y=alt.Y('{}:N'.format(x), sort=None, title=None, axis=alt.Axis(labelLimit=400)),  # Keeping the query's ORDER BY.
        x=alt.X('{}:Q'.format(y), title=y_label),
        color=color,
        tooltip=tooltip,
    ).properties(height=max(200, 24 * len(plot_df)))

def _line_chart(df: pd.DataFrame, x: str, series: list, x_label: str):

    '''One line per metric when several comparable metrics are present; one line with value-coloured points otherwise.'''

    if pd.api.types.is_datetime64_any_dtype(df[x]):
        x_enc = alt.X('{}:T'.format(x), title=x_label)
    else:
        x_enc = alt.X('{}:O'.format(x), title=x_label, sort=None, axis=alt.Axis(labelAngle=0))  # Hours, months and weekdays are ordered categories.

    if len(series) > 1:
        long_df = df[[x] + series].melt(id_vars=[x], var_name='series', value_name='value')
        long_df['series'] = long_df['series'].map(_label)

        return alt.Chart(long_df).mark_line(point=True).encode(
            x=x_enc,
            y=alt.Y('value:Q', title=None),
            color=alt.Color('series:N', title=None, legend=alt.Legend(orient='top')),
            tooltip=[x, 'series', 'value'],
        ).properties(height=380)

    y = series[0]
    base = alt.Chart(df).encode(x=x_enc, y=alt.Y('{}:Q'.format(y), title=_label(y)))
    line = base.mark_line(color='#6baed6')
    points = base.mark_point(filled=True, size=70, opacity=1).encode(
        color=alt.Color('{}:Q'.format(y), scale=_color_scale(df[y]), legend=None),
        tooltip=list(df.columns),
    )

    return (line + points).properties(height=380)

def make_chart(df: pd.DataFrame) -> tuple:

    '''Return (chart, title) for the result shape, or (None, None) when no chart fits.'''

    if df is None or len(df) < 2 or df.shape[1] < 2:
        return None, None

    df = _normalise_types(df)
    numeric = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])]
    first = df.columns[0]
    is_time_first = any(h in first.lower() for h in TIME_COLUMN_HINTS) or pd.api.types.is_datetime64_any_dtype(df[first])

    # Picking the x column: a time-like first column, else the first non-numeric column.
    if is_time_first:
        x = first
    else:
        dims = [c for c in df.columns if c not in numeric]
        if not dims:
            return None, None
        x = dims[0]
        # Routes: two label columns (pickup -> dropoff) become one label.
        if len(dims) >= 2 and {'pickup', 'dropoff'} <= {w for d in dims[:2] for w in d.lower().split('_')}:
            df['route'] = df[dims[0]].astype(str) + ' → ' + df[dims[1]].astype(str)
            x = 'route'

    y_candidates = [c for c in numeric if c != x]
    if not y_candidates:
        return None, None
    y = y_candidates[0]
    x_label = 'Route (pickup → dropoff)' if x == 'route' else _label(x)

    if is_time_first:
        # Adding further metrics as extra lines only when they are on a comparable scale (e.g. yellow/green/fhv shares, not a raw total).
        y_max = max(abs(df[y].max()), 1e-9)
        series = [c for c in y_candidates if 1 / SERIES_MAGNITUDE_RATIO <= max(abs(df[c].max()), 1e-9) / y_max <= SERIES_MAGNITUDE_RATIO][:6]
        metric_label = ', '.join(_label(c) for c in series) if len(series) <= 3 else 'Values'
        chart = _line_chart(df, x, series, x_label)
    else:
        metric_label = _label(y)
        chart = _bar_chart(df, x, y, x_label, metric_label)

    # Building the title from the metric(s) and the dimension, e.g. 'Number of trips by pickup borough'.
    title = '{} by {}'.format(metric_label, x_label[:1].lower() + x_label[1:])

    # Using Lexend for all chart text (axes, labels, legends); falling back to sans-serif if it is not available.
    chart = chart.configure(font='Lexend, sans-serif')

    return chart, title

# ---------------------------------------------------------------------
# 6. UI.
# ---------------------------------------------------------------------
st.set_page_config(page_title='NYC Mobility Q&A', page_icon='🚕', layout='wide')
st.title('NYC Urban Mobility Q&A')
st.caption('Ask about 2025 Yellow, Green and FHV trips. Answers are generated as SQL by Gemini and run on `{}`.'.format(TABLE_FQN))


with st.sidebar:
    
    st.subheader('Try these')
    
    for q in REQUIRED_QUESTIONS:
        if st.button(q, width='stretch'):
            st.session_state['question'] = q
            st.session_state['auto_ask'] = True  # Run immediately, no need to click Ask.
    
    st.divider()
    
    with st.expander('Table schema'):
        st.code(SCHEMA, language='text')
    
    with st.expander('Guardrails'):
        st.markdown(
            '- Only a single `SELECT`/`WITH` query is executed\n'
            '- DDL/DML keywords are rejected (INSERT, UPDATE, DELETE, DROP, CREATE, ALTER, MERGE, TRUNCATE, GRANT, REVOKE, ...)\n'
            '- Only `{}.{}` may be queried\n'
            '- Dry run first; queries over {:.0f} GB are refused\n'
            '- The service account is read-only on BigQuery'.format(BQ_DATASET, BQ_TABLE, MAX_BYTES_BILLED / 1024**3)
        )
    
    st.caption('Model(s): {}'.format(', '.join(GEMINI_MODELS)))

with st.form('ask'):
    
    question = st.text_input('Your question', key='question', placeholder='e.g. What share of trips happen on weekends?')
    submitted = st.form_submit_button('Ask', type='primary')

submitted = submitted or st.session_state.pop('auto_ask', False)

if submitted and question.strip():
    
    question = question.strip()

    # Step 6a: Generate.
    with st.spinner('Gemini is writing SQL...'):
        try:
            raw_sql, model_used = generate_sql(question)
        except Exception as e:
            log_event(event='gemini_error', question=question, error=str(e))
            st.error('Gemini call failed: {}'.format(e))
            st.stop()

    # Step 6b: Validate.
    guard = validate_sql(raw_sql, TABLE_FQN)
    st.subheader('Generated SQL')
    st.code(guard.sql or raw_sql, language='sql')
    if not guard.ok:
        log_event(event='rejected', question=question, model=model_used, sql=raw_sql, reason=guard.reason)
        st.error('Query rejected: {}'.format(guard.reason))
        st.stop()

    # Step 6c: Execute, with one automatic repair attempt if BigQuery rejects the SQL.
    with st.spinner('Running on BigQuery...'):
        df, stats, error = execute_with_guards(guard.sql)

    if error and 'safety cap' not in error:
        st.warning('First attempt failed in BigQuery: {}\n\nAsking Gemini to fix it once...'.format(error))
        log_event(event='bq_error', question=question, model=model_used, sql=guard.sql, error=error)
        try:
            fixed_raw, model_used = repair_sql(question, guard.sql, error)
        except Exception as e:
            st.error('Gemini repair call failed: {}'.format(e))
            st.stop()
        guard = validate_sql(fixed_raw, TABLE_FQN)
        st.subheader('Repaired SQL')
        st.code(guard.sql or fixed_raw, language='sql')
        if not guard.ok:
            log_event(event='rejected', question=question, model=model_used, sql=fixed_raw, reason=guard.reason, stage='repair')
            st.error('Query rejected: {}'.format(guard.reason))
            st.stop()
        with st.spinner('Running repaired query...'):
            df, stats, error = execute_with_guards(guard.sql)

    if error:
        log_event(event='failed', question=question, model=model_used, sql=guard.sql, error=error)
        st.error(error)
        st.stop()

    log_event(event='answered', question=question, model=model_used, sql=guard.sql, rows=len(df), **stats)

    # Step 6d: Results.
    gb = stats.get('bytes_processed', 0) / 1024**3
    c1, c2, c3 = st.columns(3)
    c1.metric('Rows', '{:,}'.format(len(df)))
    c2.metric('Data scanned', 'cached' if stats.get('cache_hit') else '{:.2f} GB'.format(gb))
    c3.metric('Model', model_used)

    if df.empty:
        st.info('The query ran but returned no rows. The question may need a different filter or trip type.')
        st.stop()

    chart, chart_title = make_chart(df)
    if chart is not None:
        st.subheader(chart_title)
        st.altair_chart(chart, width='stretch')

    st.subheader('Result')
    st.dataframe(df, width='stretch', hide_index=True)
    if len(df) == MAX_RESULT_ROWS:
        st.caption('Showing the first {:,} rows.'.format(MAX_RESULT_ROWS))

    # Step 6e: PDF export. Building it now so the button is ready; on_click='ignore' is stopping the click
    # from rerunning the script, so the answer stays on screen after the download.
    try:
        pdf_bytes = build_pdf(
            question=question,
            sql=guard.sql,
            df=df,
            chart=chart,
            chart_title=chart_title,
            meta={'model': model_used, 'scanned': 'cached' if stats.get('cache_hit') else '{:.2f} GB'.format(gb)},
        )
        st.download_button(
            'Download PDF',
            data=pdf_bytes,
            file_name='nyc-taxi-answer-{}.pdf'.format(time.strftime('%Y%m%d-%H%M%S')),
            mime='application/pdf',
            icon=':material/download:',
            on_click='ignore',
        )
    except Exception as e:  # A PDF failure is never breaking the answer itself.
        log_event(event='pdf_error', question=question, error=str(e))
        st.caption('PDF export is unavailable for this result ({}).'.format(e))
