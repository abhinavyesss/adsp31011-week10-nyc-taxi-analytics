# Streamlit app for Cloud Run. 
FROM python:3.12-slim

# Initializing environment variables to prevent Python from writing .pyc files and to ensure stdout/stderr is unbuffered.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

# Setting the working directory inside the container to /app.
WORKDIR /app

# Installing a font, because vl-convert needs one to draw chart text into the PDF's PNG (the slim image ships none).
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*

# Installing dependencies from requirements.txt.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Copying the application files (app.py, caveats.py, pdf_report.py, prompt.py, sql_guard.py) into the working directory.
COPY app.py caveats.py pdf_report.py prompt.py sql_guard.py ./

# Copying the Streamlit theme (Lexend font settings) and the static folder holding the Lexend font files.
COPY .streamlit/ ./.streamlit/
COPY static/ ./static/

# Run as a non-root user.
RUN useradd --create-home appuser
USER appuser

# Cloud Run injects $PORT (default 8080). 
# JSON form with sh -c so $PORT is still expanded.
# `exec` so Streamlit replaces the shell as PID 1 and receives Cloud Run's shutdown signals directly.
EXPOSE 8080
CMD ["sh", "-c", "exec streamlit run app.py --server.port=${PORT:-8080} --server.address=0.0.0.0 --server.headless=true --browser.gatherUsageStats=false"]