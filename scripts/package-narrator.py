#!/usr/bin/env python3
"""Package checked-in hosted recordings without rewriting the library."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

BASELINE = 'v0.93-reviewed-nt'
MANIFEST_HASH = 'f087c5a45b2eec882450b0ac6fd92a7c08d20775cdab0060d41368b7166ec6ad'
BOOKS = dict(zip(
    'matthew mark luke john acts romans 1corinthians 2corinthians galatians ephesians philippians colossians 1thessalonians 2thessalonians 1timothy 2timothy titus philemon hebrews james 1peter 2peter 1john 2john 3john jude revelation'.split(),
    'Matt Mark Luke John Acts Rom 1Cor 2Cor Gal Eph Phil Col 1Thess 2Thess 1Tim 2Tim Titus Phlm Heb Jas 1Pet 2Pet 1John 2John 3John Jude Rev'.split(),
))
NARRATORS = {
    '01': ('paul', 'Paul', 'dgt'),
    '02': ('anna', 'Anna', 'dgt'),
    '03': ('darren', 'Darren', 'dgt'),
    '04': ('greek-transliteration', 'Experimental Greek transliteration', 'transliteration'),
}


def digest(data):
    return sha256(data).hexdigest()


def corpus(source, layer):
    index = (source / 'baseline' / f'{BASELINE}.sha256').read_bytes()
    if digest(index) != MANIFEST_HASH:
        raise ValueError('Unexpected reviewed NT manifest')
    references = {}
    for line in index.decode().splitlines():
        expected, path = line.split()
        raw = (source / path).read_bytes()
        if digest(raw) != expected:
            raise ValueError(f'Unreviewed source chapter: {path}')
        book = BOOKS[Path(path).parent.name]
        chapter = int(Path(path).stem)
        for verse in json.loads(raw)['verses']:
            if layer == 'transliteration':
                text = ''.join(token['text'] + token['after'] for token in verse['alignment']['translit'])
            else:
                text = verse[layer]
            references[f'{book}/{chapter:03}/{verse["v"]:03}.opus'] = digest(text.encode('utf-8'))
    return references


def package(source, audio, slot, output):
    slug, name, layer = NARRATORS[slot]
    references = corpus(source, layer)
    root = audio / f'slot-{slot}'
    paths = {path.relative_to(root).as_posix() for path in root.rglob('*.opus')}
    if paths != references.keys():
        absent, extra = references.keys() - paths, paths - references.keys()
        raise ValueError(f'Slot {slot} does not match the reviewed NT: {len(absent)} missing, {len(extra)} extra')
    output.mkdir(parents=True, exist_ok=True)
    destination = output / f'{slug}-nt.zip'
    records = []
    with ZipFile(destination, 'x', compression=ZIP_STORED, allowZip64=False) as archive:
        for path, text_hash in references.items():
            clip = (root / path).read_bytes()
            if not clip.startswith(b'OggS') or b'OpusHead' not in clip[:128]:
                raise ValueError(f'Invalid Opus recording: {path}')
            archive.writestr(path, clip)
            records.append({'path': path, 'bytes': len(clip), 'textSha256': text_hash,
                            'audioSha256': digest(clip)})
        archive.writestr('manifest.json', json.dumps({
            'type': 'dgtbible-narrator', 'version': 1,
            'narrator': {'id': f'personal-dgt-{slug}', 'name': name, 'corpus': 'DGT-NT',
                         'corpusVersion': BASELINE, 'layer': layer, 'format': 'opus'},
            'recordings': records,
        }, ensure_ascii=False) + '\n')
    with ZipFile(destination) as archive:
        if archive.testzip() is not None:
            raise ValueError('ZIP CRC verification failed')
    with destination.open('rb') as file:
        checksum = sha256()
        for block in iter(lambda: file.read(1024 * 1024), b''):
            checksum.update(block)
    destination.with_suffix('.zip.sha256').write_text(f'{checksum.hexdigest()}  {destination.name}\n')
    print(f'{destination}: {len(records):,} recordings, {destination.stat().st_size:,} bytes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--audio', type=Path, default=Path('dgt-audio-24k'))
    parser.add_argument('--slot', choices=NARRATORS, default='03')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    package(args.source, args.audio, args.slot, args.output)
