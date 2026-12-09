# Fonts served with the app

Put these two files from the Lexend font (Google Fonts, SIL Open Font License) in this folder:

- `Lexend-Regular.ttf`
- `Lexend-Bold.ttf`
- `OFL.txt` (the licence file from the same download, which the licence asks to keep with the font)

How to get them: open https://fonts.google.com/specimen/Lexend, click "Get font", then "Download all".
In the downloaded zip, the two `.ttf` files are inside the `static/` folder.

They are used by:

- The Streamlit UI (`.streamlit/config.toml`, served from `app/static/`).
- The chart text and PDF export (`pdf_report.py`).

If the files are missing, the app still works and falls back to the default sans-serif and Helvetica fonts.
