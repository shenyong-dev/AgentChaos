"""Package and verify exactly the built files, without source/private material."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

SITE = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--from-dir', type=Path, default=SITE/'dist-redesign')
parser.add_argument('--archive', type=Path, default=SITE/'release'/'AgentChaos-intro-redesign.zip')
args = parser.parse_args()
DIST = args.from_dir.resolve()
target = args.archive.resolve()
target.parent.mkdir(parents=True, exist_ok=True)
manifest = json.loads((DIST/'build-manifest.json').read_text(encoding='utf-8'))['files']
names = {row['path'] for row in manifest} | {'build-manifest.json'}
assert {p.relative_to(DIST).as_posix() for p in DIST.rglob('*') if p.is_file()} == names
for row in manifest:
    path = (DIST/row['path']).resolve()
    assert path.is_relative_to(DIST.resolve())
    data = path.read_bytes()
    assert len(data) == row['bytes'] and hashlib.sha256(data).hexdigest() == row['sha256']
if target.exists():
    raise SystemExit('Release exists. Inspect it before choosing a new release name.')
with ZipFile(target, 'x', compression=ZIP_DEFLATED, compresslevel=6) as archive:
    for name in sorted(names):
        archive.write(DIST/name, name)
with ZipFile(target) as archive:
    assert archive.testzip() is None
    assert set(archive.namelist()) == names
    for row in manifest:
        data = archive.read(row['path'])
        assert len(data) == row['bytes'] and hashlib.sha256(data).hexdigest() == row['sha256']
digest = hashlib.sha256(target.read_bytes()).hexdigest()
target.with_suffix(target.suffix + '.sha256').write_text(f'{digest}  {target.name}\n', encoding='utf-8')
print(json.dumps({'archive': str(target), 'files': len(names), 'bytes': target.stat().st_size, 'sha256': digest}, ensure_ascii=False))
