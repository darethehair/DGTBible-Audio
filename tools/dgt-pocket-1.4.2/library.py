"""Exclusive slot access, resumable manifest, and verified file publication."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import fcntl

from scripture import BASELINE, text_hash
from native import Encoding, MODEL, file_hash

SLOTS = {'01':'English male','02':'English female','03':'Custom voice','04':'Greek narration'}


def json_string(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True)


def outside(path, source):
    resolved = path.resolve()
    if resolved.is_relative_to(source) or source.is_relative_to(resolved):
        raise ValueError(f'Keep output separate from the DGTBible checkout: {path}')
    return resolved


@contextmanager
def locked_slot(output, slot, source):
    root = outside(output / f'slot-{slot}',source)
    root.mkdir(parents=True,exist_ok=True)
    lock_path = child(root,'.generation.lock')
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f'Slot {slot} is already in use') from None
        with Manifest(root) as manifest:
            yield manifest


def child(root, rel):
    path = root / rel
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError(f'Unsafe path in output slot: {path}')
    return path


class Manifest:
    def __init__(self, root):
        self.root = root
        self.db = sqlite3.connect(child(root,'manifest.sqlite3'))
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS slot_identity (id INTEGER PRIMARY KEY CHECK (id=1), data TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS recordings (ref TEXT PRIMARY KEY, data TEXT NOT NULL);
        """)

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.db.close()

    def data(self, ref):
        row = self.db.execute('SELECT data FROM recordings WHERE ref=?',(ref,)).fetchone()
        return json.loads(row[0]) if row else None

    def identity(self):
        row = self.db.execute('SELECT data FROM slot_identity WHERE id=1').fetchone()
        return json.loads(row[0]) if row else None

    def check_voice(self, voice):
        identity = self.identity()
        if identity:
            model = identity.get('config', MODEL)
            if model != voice.model:
                raise ValueError(f'Slot uses PocketTTS model {model!r}; requested {voice.model!r}. '
                                 'Use a different slot or output root.')
            recorded = {'voice': identity['voice']}
            if 'voice_sha256' in identity:
                recorded['voice_sha256'] = identity['voice_sha256']
            if recorded != voice.identity:
                raise ValueError(f'Slot voice identity {recorded} differs from requested {voice.identity}. '
                                 'Use a different slot or output root.')
        if not identity and any(next(self.root.glob(f'*/*/*.{suffix}'),None) for suffix in ('opus','wav')):
            raise ValueError('Slot contains audio without an identity manifest; use a new output folder')

    def check_text_layer(self, layer):
        identity = self.identity()
        if not identity:
            return
        existing_layer = identity.get('text_layer','dgt')
        if existing_layer != layer:
            raise ValueError(f'Slot uses text layer {existing_layer!r}; requested {layer!r}. Use a separate output root.')
        if 'text_layer' not in identity:
            identity['text_layer'] = 'dgt'
            with self.db:
                self.db.execute('UPDATE slot_identity SET data=? WHERE id=1',(json_string(identity),))

    def check_encoding(self, encoding):
        identity = self.identity()
        if identity and Encoding.from_identity(identity) != encoding:
            raise ValueError(f'Slot uses {identity["format"]}; use a separate output root to change encoding')

    def valid(self, verse, spoken, encoding=Encoding()):
        row = self.data(verse.ref)
        relative = verse.path.with_suffix('.'+encoding.format)
        path = child(self.root,relative)
        if not row or row['path'] != relative.as_posix() or row['source_sha256'] != text_hash(verse.text):
            return None
        if row.get('text_layer','dgt') != verse.text_layer:
            return None
        if row['spoken_sha256'] != text_hash(spoken) or row['chapter_sha256'] != verse.chapter_hash:
            return None
        if not path.is_file() or row['bytes'] != path.stat().st_size or row['audio_sha256'] != file_hash(path):
            return None
        if 'encoding' not in row or 'text_layer' not in row:
            row.setdefault('encoding',encoding.settings)
            row.setdefault('text_layer','dgt')
            with self.db:
                self.db.execute('UPDATE recordings SET data=? WHERE ref=?',(json_string(row),verse.ref))
        return row

    def publish(self, verse, spoken, corrections, staged, result, encoding=Encoding()):
        relative = verse.path.with_suffix('.'+encoding.format)
        path = child(self.root,relative)
        identity = {**result['identity'],'text_layer':verse.text_layer}
        row = {**result,'identity':identity,'text_layer':verse.text_layer,'reference':verse.ref,'path':relative.as_posix(),'baseline':BASELINE,
               'source_sha256':text_hash(verse.text),'chapter_sha256':verse.chapter_hash,
               'spoken_sha256':text_hash(spoken),'audio_sha256':file_hash(staged),
               'dictionary_version':corrections.version,'dictionary_sha256':corrections.hash}
        with self.db:
            existing = self.identity()
            if existing and {**existing,'text_layer':existing.get('text_layer','dgt')} != identity:
                expected = {**existing,'text_layer':existing.get('text_layer','dgt')}
                changes = ', '.join(f'{key}: expected {expected.get(key)!r}, got {identity.get(key)!r}'
                                    for key in sorted(expected.keys() | identity.keys())
                                    if expected.get(key) != identity.get(key))
                raise ValueError(f'Slot provenance mismatch ({changes}); use a new output folder for different settings')
            self.db.execute('INSERT OR IGNORE INTO slot_identity VALUES (1,?)',(json_string(identity),))
        with staged.open('rb') as handle:
            os.fsync(handle.fileno())
        os.replace(staged,path)
        fd = os.open(path.parent,os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO recordings VALUES (?,?)',(verse.ref,json_string(row)))
        return row
