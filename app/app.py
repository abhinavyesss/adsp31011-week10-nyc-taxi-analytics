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
import re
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

from caveats import data_caveats
from pdf_report import build_pdf
from prompt import SCHEMA, SUMMARY_SCHEMA, SUMMARY_SYSTEM_PROMPT, build_repair_prompt, build_summary_prompt, build_system_prompt
from sql_guard import validate_sql

# ---------------------------------------------------------------------
# 1. Config (non-secret settings only, all overridable via env vars set in deploy.sh).
# ---------------------------------------------------------------------
_, _ADC_PROJECT = google.auth.default()
PROJECT_ID = os.environ.get('GOOGLE_CLOUD_PROJECT') or _ADC_PROJECT
VERTEX_LOCATION = os.environ.get('VERTEX_LOCATION', 'global')  # Gemini 3.x models are served from the global endpoint.
# Allowlist of models users can pick from (first = default). Users can only choose from this list, never type a model name.
GEMINI_MODELS = [m.strip() for m in os.environ.get('GEMINI_MODELS', 'gemini-3.8-flash,gemini-3.7-flash,gemini-3.5-flash-lite,gemini-3.1-pro-preview').split(',') if m.strip()]
BQ_DATASET = os.environ.get('BQ_DATASET', 'nyc_taxi')
BQ_TABLE = os.environ.get('BQ_TABLE', 'trips_analytical')
BQ_LOCATION = os.environ.get('BQ_LOCATION', 'US')
MAX_BYTES_BILLED = int(float(os.environ.get('MAX_GB_BILLED', '10')) * 1024**3)  # Hard cost cap per query.
MAX_RESULT_ROWS = 1000
SUMMARY_MAX_ROWS = 30  # Rows of the result sent to Gemini for the plain-English answer.
HISTORY_MAX = 10  # Questions kept in the sidebar history (per browser session).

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
# 3. Gemini: question -> SQL, and result -> plain-English answer.
# ---------------------------------------------------------------------
def model_label(model: str) -> str:

    '''Readable name for the model picker, e.g. gemini-3.8-flash -> Gemini 3.8 Flash (default).'''

    name = ' '.join(w.capitalize() if not w[0].isdigit() else w for w in model.split('-'))
    hints = []
    if model == GEMINI_MODELS[0]:
        hints.append('default')
    if 'lite' in model:
        hints.append('fastest')
    elif 'pro' in model:
        hints.append('strongest, slower')
    if 'preview' in model:
        hints.append('preview')

    return '{} ({})'.format(name, ', '.join(hints)) if hints else name

def call_gemini(contents, preferred_model: str, system_instruction: str | None = None, json_schema: dict | None = None) -> tuple[str, str]:

    '''Call the chosen model; fall back through the rest of the allowlist only if a model is not found (retired or not enabled).'''

    if preferred_model not in GEMINI_MODELS:  # Defence in depth: only allowlisted models are ever called.
        preferred_model = GEMINI_MODELS[0]
    client = get_genai_client()
    config = types.GenerateContentConfig(
        system_instruction=system_instruction or build_system_prompt(TABLE_FQN),
        temperature=0.0,  # Deterministic: same question -> same SQL, which matters for a demo and for evaluation.
        response_mime_type='application/json' if json_schema else None,
        response_schema=json_schema,
    )
    last_error = None
    for model in [preferred_model] + [m for m in GEMINI_MODELS if m != preferred_model]:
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
def generate_sql(question: str, model: str) -> tuple[str, str]:

    return call_gemini(question, model)

def repair_sql(question: str, bad_sql: str, error: str, model: str) -> tuple[str, str]:

    contents = [
        types.Content(role='user', parts=[types.Part(text=question)]),
        types.Content(role='model', parts=[types.Part(text=bad_sql)]),
        types.Content(role='user', parts=[types.Part(text=build_repair_prompt(question, bad_sql, error))]),
    ]

    return call_gemini(contents, model)

@st.cache_data(ttl=3600, show_spinner=False)
def summarise_result(question: str, sql: str, csv: str, n_shown: int, n_total: int, model: str) -> dict:

    '''Plain-English answer plus the assumptions behind the SQL, as {'answer': str, 'assumptions': [str]}.'''

    prompt = build_summary_prompt(question, sql, csv, n_shown, n_total)
    text, _ = call_gemini(prompt, model, system_instruction=SUMMARY_SYSTEM_PROMPT, json_schema=SUMMARY_SCHEMA)
    data = json.loads(text)

    return {'answer': str(data.get('answer', '')).strip(), 'assumptions': [str(a).strip() for a in data.get('assumptions', []) if str(a).strip()][:4]}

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
# 6. Answer pipeline: generate -> validate -> execute (one repair attempt), returning a result dict.
#    No UI here, so the same pipeline serves single and compare mode.
# ---------------------------------------------------------------------
def answer_question(question: str, model: str) -> dict:

    res = {
        'question': question, 'requested_model': model, 'model': model, 'raw_sql': '', 'sql': '',
        'ok': False, 'error': None, 'df': None, 'stats': {}, 'first_sql': None, 'first_error': None,
    }

    # Step 6a: generate.
    with st.spinner('{} is writing SQL...'.format(model_label(model))):
        try:
            res['raw_sql'], res['model'] = generate_sql(question, model)
        except Exception as e:
            log_event(event='gemini_error', question=question, model=model, error=str(e))
            res['error'] = 'Gemini call failed: {}'.format(e)

            return res

    # Step 6b: validate.
    guard = validate_sql(res['raw_sql'], TABLE_FQN)
    res['sql'] = guard.sql or res['raw_sql']
    if not guard.ok:
        log_event(event='rejected', question=question, model=res['model'], sql=res['raw_sql'], reason=guard.reason)
        res['error'] = 'Query rejected: {}'.format(guard.reason)

        return res

    # Step 6c: execute, with one automatic repair attempt if BigQuery rejects the SQL.
    with st.spinner('Running on BigQuery...'):
        df, stats, error = execute_with_guards(guard.sql)

    if error and 'safety cap' not in error:
        log_event(event='bq_error', question=question, model=res['model'], sql=guard.sql, error=error)
        res['first_sql'], res['first_error'] = guard.sql, error
        with st.spinner('Asking {} to fix the query...'.format(model_label(res['model']))):
            try:
                fixed_raw, res['model'] = repair_sql(question, guard.sql, error, res['model'])
            except Exception as e:
                res['error'] = 'Gemini repair call failed: {}'.format(e)

                return res
        guard = validate_sql(fixed_raw, TABLE_FQN)
        res['sql'] = guard.sql or fixed_raw
        if not guard.ok:
            log_event(event='rejected', question=question, model=res['model'], sql=fixed_raw, reason=guard.reason, stage='repair')
            res['error'] = 'Query rejected: {}'.format(guard.reason)

            return res
        with st.spinner('Running the repaired query...'):
            df, stats, error = execute_with_guards(guard.sql)

    if error:
        log_event(event='failed', question=question, model=res['model'], sql=res['sql'], error=error)
        res['error'] = error

        return res

    log_event(event='answered', question=question, model=res['model'], sql=res['sql'], rows=len(df), **stats)
    res.update(ok=True, df=df, stats=stats)

    return res

def _canonical_values(df: pd.DataFrame) -> list:

    '''Values only (column names ignored), numbers rounded, rows sorted: two results that say the same thing compare equal.'''

    d = df.copy()
    for col in d.columns:
        if pd.api.types.is_numeric_dtype(d[col]):
            d[col] = pd.to_numeric(d[col], errors='coerce').astype('float64').round(2)
    d = d.astype(str)

    return sorted(d.values.tolist())

def compare_results(a: dict, b: dict) -> tuple[str, str]:

    '''Return (level, message) describing whether the two models agree. Level is success, warning or error.'''

    name_a, name_b = model_label(a['model']), model_label(b['model'])
    if not a['ok'] and not b['ok']:
        return 'error', 'Neither model produced a result.'
    if a['ok'] != b['ok']:
        winner = name_a if a['ok'] else name_b

        return 'warning', 'Only {} produced a result; the other model failed (see its column).'.format(winner)

    same_sql = re.sub(r'\s+', ' ', a['sql'].lower()).strip() == re.sub(r'\s+', ' ', b['sql'].lower()).strip()
    if same_sql:
        return 'success', 'Both models wrote the same SQL, so the results are identical.'
    if _canonical_values(a['df']) == _canonical_values(b['df']):
        return 'success', 'The models wrote different SQL but got the same result.'
    if len(a['df']) != len(b['df']):
        detail = '{} returned {:,} rows, {} returned {:,}.'.format(name_a, len(a['df']), name_b, len(b['df']))
    else:
        detail = 'Same number of rows ({:,}), but the values differ.'.format(len(a['df']))

    return 'warning', 'The models disagree. {} Compare their SQL and assumptions below.'.format(detail)

def render_answer(res: dict, key: str):

    '''Render one answer: SQL, metrics, plain-English answer, assumptions, data notes, chart, table, PDF.'''

    if res['model'] != res['requested_model']:
        st.caption('{} was not available, so {} answered instead.'.format(res['requested_model'], res['model']))

    if res['first_sql']:
        st.warning('The first query failed in BigQuery, so Gemini repaired it once.')
        with st.expander('First (failed) attempt'):
            st.code(res['first_sql'], language='sql')
            st.caption(res['first_error'])

    st.subheader('Generated SQL')
    st.code(res['sql'], language='sql')
    if res['error']:
        st.error(res['error'])

        return

    df, stats = res['df'], res['stats']
    scanned = 'cached' if stats.get('cache_hit') else '{:.2f} GB'.format(stats.get('bytes_processed', 0) / 1024**3)
    c1, c2, c3 = st.columns(3)
    c1.metric('Rows', '{:,}'.format(len(df)))
    c2.metric('Data scanned', scanned)
    c3.metric('Model', res['model'])

    if df.empty:
        st.info('The query ran but returned no rows. The question may need a different filter or trip type.')

        return

    # Plain-English answer and the assumptions behind the SQL (a second, small Gemini call; never blocking the result).
    summary = {'answer': '', 'assumptions': []}
    try:
        csv = df.head(SUMMARY_MAX_ROWS).to_csv(index=False)
        summary = summarise_result(res['question'], res['sql'], csv, min(len(df), SUMMARY_MAX_ROWS), len(df), res['model'])
    except Exception as e:
        log_event(event='summary_error', question=res['question'], model=res['model'], error=str(e))
    if summary['answer']:
        st.success(summary['answer'], icon=':material/lightbulb:')
    if summary['assumptions']:
        st.markdown('**Assumptions the query made**\n' + '\n'.join('- {}'.format(a) for a in summary['assumptions']))

    # Rule-based data caveats (deterministic, from the data-quality profiling).
    notes = data_caveats(res['sql'], df)
    if notes:
        st.info('**Data notes**\n' + '\n'.join('- {}'.format(n) for n in notes), icon=':material/info:')

    chart, chart_title = make_chart(df)
    if chart is not None:
        st.subheader(chart_title)
        st.altair_chart(chart, width='stretch', key='chart_{}'.format(key))

    st.subheader('Result')
    st.dataframe(df, width='stretch', hide_index=True, key='table_{}'.format(key))
    if len(df) == MAX_RESULT_ROWS:
        st.caption('Showing the first {:,} rows.'.format(MAX_RESULT_ROWS))

    # PDF export, built now so the button is ready; on_click='ignore' keeps the answer on screen after the download.
    try:
        pdf_bytes = build_pdf(
            question=res['question'],
            sql=res['sql'],
            df=df,
            chart=chart,
            chart_title=chart_title,
            meta={'model': res['model'], 'scanned': scanned},
            summary=summary['answer'],
            assumptions=summary['assumptions'],
            caveats=notes,
        )
        st.download_button(
            'Download PDF',
            data=pdf_bytes,
            file_name='nyc-taxi-answer-{}-{}.pdf'.format(res['model'], time.strftime('%Y%m%d-%H%M%S')),
            mime='application/pdf',
            icon=':material/download:',
            on_click='ignore',
            key='pdf_{}'.format(key),
        )
    except Exception as e:  # A PDF failure is never breaking the answer itself.
        log_event(event='pdf_error', question=res['question'], error=str(e))
        st.caption('PDF export is unavailable for this result ({}).'.format(e))

def add_to_history(question: str, model_a: str, compare: bool, model_b: str | None, results: list):

    '''Put this question at the top of the session history (moving it up if it was asked before with the same models).'''

    item = {
        'question': question,
        'model_a': model_a,
        'compare': bool(compare and model_b),
        'model_b': model_b if compare else None,
        'ok': all(r['ok'] for r in results),
        'time': time.strftime('%H:%M'),
    }
    item_key = (item['question'], item['model_a'], item['compare'], item['model_b'])
    earlier = [h for h in st.session_state.get('history', []) if (h['question'], h['model_a'], h['compare'], h['model_b']) != item_key]
    st.session_state['history'] = [item] + earlier[:HISTORY_MAX - 1]

def rerun_from_history(item: dict):

    '''Button callback: restore the question and model choice, then run it. Callbacks run before the script,
    so setting widget values here is allowed.'''

    st.session_state['question'] = item['question']
    st.session_state['model_a'] = item['model_a']
    st.session_state['compare'] = item['compare']
    if item['model_b']:
        st.session_state['model_b'] = item['model_b']
    st.session_state['auto_ask'] = True

def clear_history():

    st.session_state['history'] = []

def render_history(container):

    '''Fill the sidebar history slot. Called at the end of the script, so the question just asked is included.'''

    with container:
        st.subheader('History')
        history = st.session_state.get('history', [])
        if not history:
            st.caption('Questions you ask in this session appear here. Click one to run it again.')

            return

        for i, h in enumerate(history):
            label = h['question'] if len(h['question']) <= 60 else h['question'][:57] + '...'
            models = '{} vs {}'.format(h['model_a'], h['model_b']) if h['compare'] else h['model_a']
            st.button(
                label,
                key='history_{}'.format(i),
                on_click=rerun_from_history,
                args=(h,),
                icon=None if h['ok'] else ':material/error:',  # Only failed questions get an icon, as a warning.
                help='{} | {} | {}'.format(h['time'], models, 'answered' if h['ok'] else 'failed'),
                width='stretch',
            )
        st.button('Clear history', key='history_clear', on_click=clear_history, type='tertiary', icon=':material/delete:')

# ---------------------------------------------------------------------
# 7. UI.
# ---------------------------------------------------------------------
st.set_page_config(page_title='NYC Mobility Q&A', page_icon='🚕', layout='wide')
st.title('NYC Urban Mobility Q&A')
st.caption('Ask about 2025 Yellow, Green and FHV trips. Answers are generated as SQL by Gemini and run on `{}`.'.format(TABLE_FQN))

with st.sidebar:

    st.subheader('Model')
    model_a = st.selectbox('Gemini model', GEMINI_MODELS, index=0, format_func=model_label, key='model_a')
    compare = st.toggle('Compare two models', key='compare', help='Send the same question to two models and see whether their SQL and results agree.')
    model_b = None
    if compare:
        others = [m for m in GEMINI_MODELS if m != model_a] or GEMINI_MODELS
        model_b = st.selectbox('Compare with', others, index=0, format_func=model_label, key='model_b')

    st.divider()

    st.subheader('Try these')

    for q in REQUIRED_QUESTIONS:
        if st.button(q, width='stretch'):
            st.session_state['question'] = q
            st.session_state['auto_ask'] = True  # Run immediately, no need to click Ask.

    st.divider()

    # Reserving the history slot here; it is filled at the end of the script, after the current question is recorded.
    history_box = st.container()

    st.divider()

    with st.expander('Table schema'):
        st.code(SCHEMA, language='text')

    with st.expander('Guardrails'):
        st.markdown(
            '- Only a single `SELECT`/`WITH` query is executed\n'
            '- DDL/DML keywords are rejected (INSERT, UPDATE, DELETE, DROP, CREATE, ALTER, MERGE, TRUNCATE, GRANT, REVOKE, ...)\n'
            '- Only `{}.{}` may be queried\n'
            '- Dry run first; queries over {:.0f} GB are refused\n'
            '- Models can only be chosen from a fixed allowlist\n'
            '- The service account is read-only on BigQuery'.format(BQ_DATASET, BQ_TABLE, MAX_BYTES_BILLED / 1024**3)
        )

with st.form('ask'):

    question = st.text_input('Your question', key='question', placeholder='e.g. What share of trips happen on weekends?')
    submitted = st.form_submit_button('Ask', type='primary')

submitted = submitted or st.session_state.pop('auto_ask', False)

if submitted and question.strip():

    question = question.strip()

    if compare and model_b:
        res_a = answer_question(question, model_a)
        res_b = answer_question(question, model_b)
        level, message = compare_results(res_a, res_b)
        log_event(event='compare', question=question, model_a=res_a['model'], model_b=res_b['model'], outcome=level, message=message)
        getattr(st, level)(message)
        col_a, col_b = st.columns(2, gap='large')
        with col_a:
            st.markdown('### {}'.format(model_label(res_a['model'])))
            render_answer(res_a, key='a')
        with col_b:
            st.markdown('### {}'.format(model_label(res_b['model'])))
            render_answer(res_b, key='b')
        add_to_history(question, model_a, True, model_b, [res_a, res_b])
    else:
        res_a = answer_question(question, model_a)
        render_answer(res_a, key='a')
        add_to_history(question, model_a, False, None, [res_a])

render_history(history_box)
