import sys
from pathlib import Path

# Ajoute la racine du dépôt au path Python pour importer app.py
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import app
from workers import wsgi

Default = wsgi.entrypoint(app)
