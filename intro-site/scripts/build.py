"""Copy an explicit static input tree. No framework or network at build time."""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

SITE = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--out-dir', type=Path, default=SITE / 'dist-redesign')
DIST = parser.parse_args().out_dir.resolve()
DIST.mkdir(parents=True, exist_ok=True)
sources = ('index.html', 'styles.css', 'theme.js', 'app.js', 'motion.js', 'robots.txt')
assets = (
    'evidence-optics.webp', 'favicon.svg', 'favicon.ico', 'github.svg',
    'preview-venue.webp', 'refund.webp', 'preview-external.webp', 'preview-assistant.webp',
)
inputs = [(SITE/'src'/name, Path(name)) for name in sources]
inputs.extend((SITE/'assets'/name, Path('assets')/name) for name in assets)
inputs.append((SITE/'THIRD_PARTY_NOTICES.md', Path('THIRD_PARTY_NOTICES.md')))
expected = {str(relative).replace('\\', '/') for _, relative in inputs} | {'build-manifest.json'}
extras = [str(p.relative_to(DIST)) for p in DIST.rglob('*') if p.is_file() and p.relative_to(DIST).as_posix() not in expected]
if extras:
    raise SystemExit(f'Unexpected output files; inspect rather than delete: {extras}')
manifest = []
for source, relative in inputs:
    assert source.resolve().is_relative_to(SITE) and not source.is_symlink()
    target = DIST/relative
    assert target.resolve().is_relative_to(DIST.resolve())
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    data = target.read_bytes()
    manifest.append({'path': relative.as_posix(), 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
(DIST/'build-manifest.json').write_text(json.dumps({'files': manifest}, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
print(json.dumps({'files': len(manifest), 'total_bytes': sum(x['bytes'] for x in manifest), 'output': str(DIST)}, ensure_ascii=False))
