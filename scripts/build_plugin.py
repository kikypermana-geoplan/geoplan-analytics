"""Build the QGIS distribution from the exact repository plugin tree."""
from pathlib import Path
import ast
import configparser
import hashlib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "geoplan_analytics"
config = configparser.ConfigParser(interpolation=None)
config.read(PLUGIN / "metadata.txt", encoding="utf-8")
metadata = config["general"]
for key in ("name", "version", "author", "email", "homepage", "repository", "tracker", "description", "about"):
    if not metadata.get(key, "").strip():
        raise ValueError(f"Missing metadata: {key}")
for required in ("__init__.py", "metadata.txt", "LICENSE", "README.md", "provider.py", "plugin.py"):
    if not (PLUGIN / required).is_file():
        raise ValueError(f"Missing required file: {required}")
files = []
for p in sorted(PLUGIN.rglob("*")):
    if not p.is_file():
        continue
    rel = p.relative_to(ROOT)
    if any(part in {"__pycache__", ".git", ".pytest_cache"} for part in rel.parts):
        continue
    if p.suffix.lower() in {".pyc", ".pyo", ".dll", ".exe", ".so", ".zip", ".pem", ".key"}:
        raise ValueError(f"Disallowed package file: {rel}")
    if p.suffix == ".py":
        ast.parse(p.read_text(encoding="utf-8-sig"), filename=str(rel))
    files.append(p)
out = ROOT / "dist" / f"GeoPlan_Analytics_v{metadata['version']}_QGIS.zip"
out.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for p in files:
        z.write(p, p.relative_to(ROOT).as_posix())
with zipfile.ZipFile(out) as z:
    assert z.testzip() is None
    assert all(n.startswith("geoplan_analytics/") for n in z.namelist())
    assert all(z.read(p.relative_to(ROOT).as_posix()) == p.read_bytes() for p in files)
if out.stat().st_size > 25_000_000:
    raise ValueError("Package exceeds conservative 25 MB limit")
print(f"Built {out.name}: {len(files)} files")
print("SHA-256:", hashlib.sha256(out.read_bytes()).hexdigest())
print("Static checks only; native QGIS and Earth Engine tests remain required.")
