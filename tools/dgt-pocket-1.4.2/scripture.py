"""Resolve references against the pinned reviewed DGT NT."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import re

BOOKS = (
    ('matthew','Matt'), ('mark','Mark'), ('luke','Luke'), ('john','John'),
    ('acts','Acts'), ('romans','Rom'), ('1corinthians','1Cor'), ('2corinthians','2Cor'),
    ('galatians','Gal'), ('ephesians','Eph'), ('philippians','Phil'), ('colossians','Col'),
    ('1thessalonians','1Thess'), ('2thessalonians','2Thess'), ('1timothy','1Tim'),
    ('2timothy','2Tim'), ('titus','Titus'), ('philemon','Phlm'), ('hebrews','Heb'),
    ('james','Jas'), ('1peter','1Pet'), ('2peter','2Pet'), ('1john','1John'),
    ('2john','2John'), ('3john','3John'), ('jude','Jude'), ('revelation','Rev'),
)
TEXT_LAYERS = ('dgt','transliteration','greek','literal')
BASELINE = 'v0.93-reviewed-nt'
MANIFEST_SHA256 = 'f087c5a45b2eec882450b0ac6fd92a7c08d20775cdab0060d41368b7166ec6ad'


def digest(data):
    return sha256(data).hexdigest()


def text_hash(text):
    return digest(text.encode('utf-8'))


@dataclass(frozen=True)
class Verse:
    book: str
    chapter: int
    number: int
    text: str
    chapter_hash: str
    greek: str
    literal: str
    transliteration: str
    text_layer: str = 'dgt'

    def for_layer(self, layer):
        if layer == 'dgt':
            return self
        return replace(self,text=getattr(self,layer),text_layer=layer)

    @property
    def ref(self):
        return f'{self.book} {self.chapter}:{self.number}'

    @property
    def path(self):
        return Path(self.book, f'{self.chapter:03}', f'{self.number:03}.opus')


def normalize(name):
    return ''.join(name.casefold().split())


class Scripture:
    def __init__(self, root):
        self.root = root.resolve(strict=True)
        raw = Path(__file__).with_name('reviewed-nt.sha256').read_bytes()
        if digest(raw) != MANIFEST_SHA256:
            raise ValueError('The bundled reviewed NT manifest failed its checksum')
        self.entries = dict(line.split()[::-1] for line in raw.decode().splitlines())
        routing_bytes = (self.root / 'data/books.json').read_bytes()
        if digest(routing_bytes) != '1fcf6f99ab9f680941f91be74b1c05a9efbdfaf501a009a117e6fd7f767aebd5':
            raise ValueError(f'Book routing metadata differs from {BASELINE}')
        routing = json.loads(routing_bytes)['books']
        by_slug = {item['slug']:item for item in routing}
        self.aliases = {}
        for slug, osis in BOOKS:
            item = by_slug[slug]
            for alias in [slug,osis,item['name'],*item['aliases']]:
                self.aliases[normalize(alias)] = (slug,osis)
        self.loaded = {}

    def chapter(self, slug, osis, chapter):
        key = (slug,chapter)
        if key in self.loaded:
            return self.loaded[key]
        path = f'data/{slug}/{chapter:02}.json'
        expected = self.entries.get(path)
        if expected is None:
            raise ValueError(f'No reviewed chapter {osis} {chapter}')
        data = (self.root / path).read_bytes()
        if digest(data) != expected:
            raise ValueError(f'{path} differs from {BASELINE}; use an extracted copy of the reviewed tag')
        chapter_data = json.loads(data)
        verses = []
        for verse in chapter_data['verses']:
            tokens = verse['alignment']['translit']
            transliteration = ''.join(token['text'] + token['after'] for token in tokens)
            if not transliteration.strip():
                raise ValueError(f'Missing stored transliteration for {osis} {chapter}:{verse["v"]}')
            verses.append(Verse(osis,chapter,verse['v'],verse['dgt'],expected,
                                verse['greek'],verse['literal'],transliteration))
        self.loaded[key] = verses
        return self.loaded[key]

    def select(self, expression):
        results = {}
        for term in expression.split(','):
            term = term.strip().replace('–','-')
            if term.casefold() == 'nt':
                groups = [(slug,osis,None) for slug,osis in BOOKS]
            else:
                match = re.fullmatch(r'(.+?)(?:\s+(\d+(?::\d+)?(?:\s*-\s*\d+)?))?',term)
                if not match or normalize(match[1]) not in self.aliases:
                    raise ValueError(f'Unknown Scripture selection: {term!r}')
                groups = [(*self.aliases[normalize(match[1])],match[2])]
            for slug,osis,spec in groups:
                if spec is None:
                    chapters = sorted(int(Path(path).stem) for path in self.entries
                                      if path.startswith(f'data/{slug}/'))
                    verses = [v for ch in chapters for v in self.chapter(slug,osis,ch)]
                elif ':' in spec:
                    ch, nums = spec.split(':',1)
                    first, _, last = nums.partition('-')
                    lo, hi = int(first), int(last or first)
                    chapter = self.chapter(slug,osis,int(ch))
                    numbers = {v.number for v in chapter}
                    if lo > hi or lo not in numbers or hi not in numbers:
                        raise ValueError(f'Invalid verse range: {term}')
                    verses = [v for v in chapter if lo <= v.number <= hi]
                else:
                    first, _, last = spec.partition('-')
                    lo, hi = int(first), int(last or first)
                    if not 1 <= lo <= hi <= 150:
                        raise ValueError(f'Invalid chapter range: {term}')
                    verses = [v for ch in range(lo,hi+1) for v in self.chapter(slug,osis,ch)]
                for verse in verses:
                    results.setdefault(verse.ref,verse)
        if not results:
            raise ValueError('Selection contains no verses')
        return list(results.values())


class Corrections:
    def __init__(self, filename):
        raw = Path(filename).read_bytes() if filename else b'{"version":"none","replacements":{}}'
        data = json.loads(raw)
        self.version = data['version']
        if not isinstance(self.version,str) or not self.version:
            raise ValueError('Correction dictionary needs a nonempty version string')
        self.hash = digest(raw)
        self.replacements = data['replacements']
        if not isinstance(self.replacements,dict) or any(
            not key.strip() or not isinstance(value,str) or not value.strip()
            for key,value in self.replacements.items()
        ):
            raise ValueError('Correction entries must map nonempty strings to nonempty strings')
        keys = sorted(self.replacements,key=len,reverse=True)
        self.pattern = re.compile(r'(?<!\w)(?:'+'|'.join(map(re.escape,keys))+r')(?!\w)') if keys else None

    def spoken(self, text):
        return self.pattern.sub(lambda match:self.replacements[match[0]],text) if self.pattern else text
