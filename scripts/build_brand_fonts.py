"""Rebuild the self-hosted upright brand fonts from the four pinned google/fonts blobs.

Supply a source directory containing each original named by its Git blob ID. For
example, Git can write each with 'git cat-file blob <id>'. The web files retain
the upstream variants. The Graphics TTFs use their native tabular digits even
when Pillow's BASIC layout engine has no OpenType shaping. No runtime dependency.
"""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import subprocess
from unittest.mock import patch

from fontTools.ttLib import TTFont, woff2


# Each entry comes from the independently recorded FONT-RENDER-PREFLIGHT.
SOURCES = {
    'Bricolage Grotesque': (
        ('9a4ca271ff84357bb8f8830ce71b85ea3571f731', '413e7357809ddd12fd80a96a8a396de0e401638d4acd3cb3e37532f0472ac682'),
        ('a397658a5c4ab27c349964553b7caca61a4346f6', '4b5a7d8f37f5602621c8a8d7358a6a2e71317e6c231c661e15aef0275d3e07ba')),
    'Public Sans': (
        ('c747e1de8c8deadb6ba852eb9a0a7d893b8bd36f', 'd75a7dc1a27eb9e336d5b33f55489d2ecb5621bf694d5c43b2415bce2ca830a8'),
        ('9eef1e9900892e8e971c1e731546f7987241641b', '157a9e77f7580246e97c769490e2e977ae94399f9d30f4556015c41fe8c28bac')),
}


def read_pinned(source, blob_id, expected):
    raw = (source / blob_id).read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f'Wrong SHA-256 for source {blob_id}')
    return raw


def graphics_font(raw, family):
    font = TTFont(BytesIO(raw), recalcTimestamp=False)
    gsub = font['GSUB'].table
    tnum = next(f.Feature for f in gsub.FeatureList.FeatureRecord if f.FeatureTag == 'tnum')
    mapping = gsub.LookupList.Lookup[tnum.LookupListIndex[0]].SubTable[0].mapping
    tabular = {code: mapping[font.getBestCmap()[code]] for code in range(ord('0'), ord('9') + 1)}
    for table in font['cmap'].tables:
        if table.isUnicode():
            table.cmap.update(tabular)
    # Distinguish this derivative even in software that ignores the filename.
    compact = family.replace(' ', '')
    instance_ids = {i.postscriptNameID for i in font['fvar'].instances if hasattr(i, 'postscriptNameID')}
    for name in font['name'].names:
        if name.nameID in ({1, 3, 4, 6, 16, 25} | instance_ids):
            original = name.toUnicode()
            revised = original.replace(family, family+' Graphics').replace(compact, compact+'Graphics')
            name.string = revised.encode(name.getEncoding())
    return font


def compress_web_font(raw, path):
    # A build machine can use either fontTools' optional Python Brotli module
    # or Node's built-in encoder. Neither is imported by the ValuCast application.
    if woff2.haveBrotli:
        woff2.compress(BytesIO(raw), path)
        return

    class NodeBrotli:
        MODE_FONT = 2

        @staticmethod
        def compress(data, mode):
            code = ("const z=require('node:zlib');const data=require('node:fs').readFileSync(0);"
                    "process.stdout.write(z.brotliCompressSync(data,{params:{"
                    "[z.constants.BROTLI_PARAM_MODE]:Number(process.argv[1]),"
                    "[z.constants.BROTLI_PARAM_QUALITY]:11}}));")
            return subprocess.run(['node', '-e', code, str(mode)], input=data, stdout=subprocess.PIPE,
                                  check=True).stdout

    with patch.object(woff2, 'haveBrotli', True), patch.object(woff2, 'brotli', NodeBrotli, create=True):
        woff2.compress(BytesIO(raw), path)


def build(source, dest):
    inputs = {family: [read_pinned(source, *item) for item in pins] for family, pins in SOURCES.items()}
    dest.mkdir(exist_ok=True, parents=True)
    for family, (font, license_bytes) in inputs.items():
        stem = family.replace(' ', '')
        graphics_font(font, family).save(dest / f'{stem}-Graphics.ttf')
        compress_web_font(font, dest / f'{stem}.woff2')
        (dest / f'OFL-{stem}.txt').write_bytes(license_bytes)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1]/'static/fonts')
    args = parser.parse_args()
    build(args.source, args.output)
