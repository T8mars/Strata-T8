"""The T8 chat page and safe links to the launcher."""
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from serve.webfiles import subtree_file

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT/'serve'/'web'
TYPES = {'.css':'text/css; charset=utf-8', '.js':'text/javascript; charset=utf-8', '.svg':'image/svg+xml'}


def asset(path):
    if path == '':
        return WEB/'index.html', 'text/html; charset=utf-8'
    if re.fullmatch(r'/fonts/[a-zA-Z0-9_.-]+\.woff2', path):
        return WEB/path.lstrip('/'), 'font/woff2'
    if re.fullmatch(r'/web/[a-zA-Z0-9_-]+\.(?:js|css|svg)', path):
        return WEB/path[5:], TYPES[Path(path).suffix]
    return subtree_file(path, WEB)


def launcher_fields():
    fields = {'portable_launcher_instance':os.environ.get('STRATA_PORTABLE_UI_ID','')}
    url = os.environ.get('STRATA_PORTABLE_UI_URL', '')
    if re.fullmatch(r'http://127\.0\.0\.1:[0-9]{1,5}/', url):
        try:
            if urlsplit(url).port:
                fields['portable_model_settings'] = url
        except ValueError:
            pass
    label = os.environ.get('STRATA_PORTABLE_MODEL_LABEL','')
    if label and len(label) <= 200 and label.isprintable():
        fields['portable_model_label'] = label
    return fields
