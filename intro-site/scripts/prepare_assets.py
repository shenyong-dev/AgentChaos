"""Prepare unchanged project media and verified, self-hosted browser dependencies."""
import base64
import hashlib
import io
import json
import shutil
import tarfile
import urllib.request
from pathlib import Path

from PIL import Image

SITE = Path(__file__).resolve().parents[1]
ROOT = SITE.parent
WORK = ROOT / '.local/intro-site-20261114'
ASSETS = SITE / 'assets'
VENDOR = ASSETS / 'vendor'
VENDOR.mkdir(exist_ok=True)
meta = json.loads((WORK / 'gsap-metadata.json').read_text(encoding='utf-8'))
assert meta['name'] == 'gsap' and meta['version'] == '3.15.1'
assert meta['dist']['tarball'] == 'https://registry.npmjs.org/gsap/-/gsap-3.15.1.tgz'
archive = WORK / 'gsap-3.15.1.tgz'
if not archive.exists():
    with urllib.request.urlopen(meta['dist']['tarball'], timeout=45) as response:
        data = response.read(10_000_001)
    assert len(data) < 10_000_000
    with archive.open('xb') as output:
        output.write(data)
data = archive.read_bytes()
assert 'sha512-' + base64.b64encode(hashlib.sha512(data).digest()).decode() == meta['dist']['integrity']
with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as package:
    for source, target in [('package/dist/gsap.min.js', 'gsap.min.js'),
                           ('package/dist/ScrollTrigger.min.js', 'ScrollTrigger.min.js'),
                           ('package/README.md', 'GSAP-README.md')]:
        member = package.getmember(source)
        assert member.isfile()
        (VENDOR / target).write_bytes(package.extractfile(member).read())

records = []
def picture(source, target, crop=None, width=None, purpose='Existing real interface snapshot; crop/format conversion only'):
    original = ROOT / source
    with Image.open(original) as image:
        image = image.convert('RGB')
        if crop:
            image = image.crop(crop)
        if width and image.width > width:
            image = image.resize((width, round(image.height * width / image.width)), Image.Resampling.LANCZOS)
        image.save(ASSETS / target, 'WEBP', quality=88, method=6)
        records.append({'asset': target, 'source': source, 'source_sha256': hashlib.sha256(original.read_bytes()).hexdigest(),
                        'crop': crop, 'dimensions': [image.width,image.height], 'bytes': (ASSETS/target).stat().st_size,
                        'purpose': purpose})

picture('docs/competition/images/01-overview.png', 'overview.webp', (262,82,1420,944), 1158)
picture('docs/competition/images/06-booking.png', 'booking.webp', (270,92,1420,990), 1150)
picture('docs/competition/images/12-refund-result.png', 'refund.webp', (270,92,1420,886), 1150)
picture('docs/competition/images/15-assistant.png', 'assistant.webp', (24,24,1416,976), 1150)
video_folder = ROOT/'docs/competition/T21/评审操作版-v8'
picture('docs/competition/T21/评审操作版-v8/封面.png', 'video-poster.webp', width=1280,
        purpose='v8 review video cover; resize and format conversion only')
for name in ('favicon.svg', 'favicon.ico'):
    shutil.copyfile(ROOT/'frontend/public'/name, ASSETS/name)
video = video_folder/'AgentChaos评审操作演示-v8.mp4'
assert hashlib.sha256(video.read_bytes()).hexdigest() == '45154517bbce84b406badd8d339d0401d33826e0c5e83bbba2e47c3bfe6e7403'
shutil.copyfile(video, ASSETS/'agentchaos-demo.mp4')
shutil.copyfile(video_folder/'中文字幕.vtt', ASSETS/'demo-captions.vtt')
manifest = {'gsap_version': meta['version'], 'npm_tarball_integrity': meta['dist']['integrity'],
            'vendor_files': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in VENDOR.iterdir()},
            'images': records, 'video_sha256': hashlib.sha256(video.read_bytes()).hexdigest(), 'video_seconds': 393.12,
            'video_revision': 'v8', 'caption_count': 96}
(SITE/'asset-provenance.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
print(json.dumps({'vendor':meta['version'],'images':[{x['asset']:x['bytes']} for x in records], 'video_bytes':video.stat().st_size},ensure_ascii=False))
