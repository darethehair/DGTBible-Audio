#!/usr/bin/env python3
"""Generate DGT NT Opus recordings outside the protected checkout."""
import argparse
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import asdict
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from zipfile import ZIP_STORED, ZipFile
from threading import Event, Thread

from library import SLOTS, child, file_hash, locked_slot, outside
from native import BITRATES, MODEL, MODELS, Encoding, Engine, InitializationError, Profile, VOICES, Voice, audio_info, encode, initialize, record, run
from scripture import TEXT_LAYERS, Corrections, Scripture, text_hash


def require_ffmpeg(needs_opus=True):
    if not all(shutil.which(program) for program in ('ffmpeg','ffprobe')):
        raise ValueError('Install ffmpeg (including ffprobe and libopus)')
    if needs_opus and b'libopus' not in run(['ffmpeg','-hide_banner','-encoders'],stdout=subprocess.PIPE):
        raise ValueError('This FFmpeg build lacks the libopus encoder')


def tasks(items, voice, profile, temp, encoding=Encoding(), pinned_weights=None):
    """Bound queued work so interruption waits for at most one verse per worker."""
    with ProcessPoolExecutor(max_workers=profile.workers,
                             mp_context=multiprocessing.get_context('spawn'),
                             initializer=initialize,initargs=(voice,profile,pinned_weights)) as pool:
        queue = enumerate(items)
        pending = {}

        def submit():
            entry = next(queue,None)
            if entry is None:
                return
            number,(verse,spoken) = entry
            path = temp / f'{number}.{encoding.format}'
            seed = int(text_hash(verse.ref+'\n'+spoken)[:16],16) & ((1 << 63)-1)
            pending[pool.submit(record,spoken,seed,path,encoding)] = (verse,spoken,path)

        for _ in range(profile.workers):
            submit()
        while pending:
            ready,_ = wait(pending,return_when=FIRST_COMPLETED)
            for future in ready:
                verse,spoken,path = pending.pop(future)
                try:
                    result,error = future.result(),None
                except InitializationError:
                    raise
                except Exception as exc:
                    result,error = None,str(exc)
                yield verse,spoken,path,result,error
                submit()


class Progress:
    def __init__(self, total):
        self.total = total
        self.started = time.monotonic()
        self.finished = self.skipped = self.failed = 0
        self.duration = self.new_duration = 0.
        self.bytes = 0
        self.failures = []

    def report(self, verse, row=None, error=None, skipped=False):
        if error:
            self.failed += 1
            self.failures.append((verse.ref,error))
        elif skipped:
            self.skipped += 1
        else:
            self.finished += 1
            self.new_duration += row['duration']
        if row:
            self.duration += row['duration']
            self.bytes += row['bytes']
        elapsed = time.monotonic()-self.started
        done = self.finished + self.skipped + self.failed
        remaining = self.total-done
        active = self.finished+self.failed
        eta = f'{elapsed*remaining/active:.1f}s' if active else 'pending'
        runtime = row['runtime'] if row else None
        backend = '—'
        if runtime:
            backend = runtime['actual_device']
            if runtime['gpu']:
                backend += f' {runtime["gpu"]}'
            else:
                backend += f' {runtime["threads"]}t' + (' INT8' if runtime['quantize'] else '')
        label = 'SKIP' if skipped else 'FAILED' if error else 'OK'
        print(f'{label} {verse.ref} [{backend}] | {done}/{self.total} ({done/self.total:.1%}) '
              f'| remaining {remaining} | elapsed {elapsed:.1f}s | ETA {eta} '
              f'| generated {self.new_duration/max(elapsed,0.001):.2f}× '
              f'| audio {self.duration:.1f}s | {self.bytes:,} bytes',flush=True)
        if error:
            print(f'  {error}',file=sys.stderr,flush=True)


def choose_profile(args):
    if getattr(args,'benchmark_report',None):
        report = json.loads(args.benchmark_report.read_text())
        report_voice = {key: report[key] for key in ('voice', 'voice_sha256') if key in report}
        if (report['host'] != host_signature() or report_voice != args.voice.identity
                or report.get('model', MODEL) != args.voice.model):
            raise ValueError('Benchmark report must match this host and requested voice and model')
        if not report['recommended_profile']:
            raise ValueError('Benchmark report contains no successful profile')
        if args.device != 'cpu' or args.quantize or args.workers != 1 or args.threads is not None:
            raise ValueError('Use either --benchmark-report or explicit profile options')
        return Profile(**report['recommended_profile']).validate()
    threads = args.threads
    if threads is None:
        cpus_per_worker = len(os.sched_getaffinity(0))//max(1,args.workers)
        threads = min(1 if args.device == 'cuda' else 2,max(1,cpus_per_worker))
    return Profile(args.device,threads,args.workers,args.quantize).validate()


def generate(args, source, selected, corrections):
    if args.format == 'wav' and args.bitrate is not None:
        raise ValueError('--bitrate applies to Opus; omit it for WAV')
    encoding = Encoding(args.format,args.bitrate or 32)
    force_refs = {v.ref for v in source.select(args.regenerate)} if args.regenerate else set()
    outside_selection = force_refs - {v.ref for v in selected}
    if outside_selection:
        raise ValueError('--regenerate must be within the generation selection')
    items = [(v,corrections.spoken(v.text)) for v in selected]
    if args.dry_run:
        for verse,spoken in items:
            relative = verse.path.with_suffix('.'+encoding.format)
            print(f'{verse.ref} → slot-{args.slot}/{relative.as_posix()} | {spoken}')
        print(f'{len(items):,} verified verses. Voice {args.voice}. Model {args.voice.model}. Text layer {args.text_layer}. No audio or manifest written.')
        return 0
    profile = choose_profile(args)
    require_ffmpeg(encoding.format == 'opus')
    output = outside(args.output,source.root)
    with locked_slot(output,args.slot,source.root) as manifest:
        manifest.check_voice(args.voice)
        manifest.check_text_layer(args.text_layer)
        manifest.check_encoding(encoding)
        progress = Progress(len(items))
        pending = []
        for verse,spoken in items:
            cached = manifest.valid(verse,spoken,encoding) if not args.force and verse.ref not in force_refs else None
            if cached:
                progress.report(verse,cached,skipped=True)
            else:
                pending.append((verse,spoken))
        if pending:
            identity = manifest.identity()
            pinned_weights = identity['weights'] if identity else None
            if pinned_weights:
                print(f'Using slot {args.slot} weights: {pinned_weights}',flush=True)
            with TemporaryDirectory(prefix='.staging-',dir=manifest.root) as scratch:
                def announce():
                    for verse,spoken in pending:
                        child(manifest.root,verse.path.parent).mkdir(parents=True,exist_ok=True)
                        print(f'GENERATING {verse.ref} | {verse.text}',flush=True)
                        if spoken != verse.text:
                            print(f'  Spoken with corrections: {spoken}',flush=True)
                        yield verse,spoken
                for verse,spoken,path,result,error in tasks(announce(),args.voice,profile,Path(scratch),encoding,pinned_weights):
                    if result:
                        try:
                            result = manifest.publish(verse,spoken,corrections,path,result,encoding)
                        except ValueError as exc:
                            error,result = str(exc),None
                    progress.report(verse,result,error)
        print(f'Generated {progress.finished}, skipped {progress.skipped}, failed {progress.failed}.')
        for ref,reason in progress.failures:
            print(f'{ref}: {reason}',file=sys.stderr)
        return int(bool(progress.failed))


def host_signature():
    return {'hostname':os.uname().nodename,'machine':os.uname().machine,
            'logical_cpus':len(os.sched_getaffinity(0))}


class VramSampler:
    """Poll NVIDIA compute-process memory, retaining concurrent samples by PID."""

    def __init__(self, enabled):
        self.executable = shutil.which('nvidia-smi') if enabled else None
        self.stop = Event()
        self.thread = None
        self.samples = []

    def sample(self):
        while not self.stop.is_set():
            try:
                result = subprocess.run(
                    [self.executable, '--query-compute-apps=pid,used_gpu_memory',
                     '--format=csv,noheader,nounits'],
                    capture_output=True, text=True, timeout=2, check=True,
                )
                sample = {}
                for line in result.stdout.splitlines():
                    pid, _, memory = line.partition(',')
                    if pid.strip().isdecimal() and memory.strip().isdecimal():
                        number = int(pid)
                        sample[number] = sample.get(number,0) + int(memory)
                self.samples.append(sample)
            except (OSError, subprocess.SubprocessError):
                break
            self.stop.wait(.2)

    def __enter__(self):
        if self.executable:
            self.thread = Thread(target=self.sample, daemon=True)
            self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        if self.thread:
            self.thread.join()

    def peak(self, workers):
        if not workers or not workers.issubset({pid for sample in self.samples for pid in sample}):
            return None
        return max(sum(sample.get(pid,0) for pid in workers) for sample in self.samples)


def benchmark(args, source, selected, corrections):
    if args.minimum_verses < 1:
        raise ValueError('--minimum-verses must be positive')
    require_ffmpeg()
    report_path = outside(args.report,source.root)
    if report_path.exists():
        raise ValueError(f'Report already exists: {report_path}')
    cores = len(os.sched_getaffinity(0))
    if args.cuda_workers:
        profiles = [Profile('cuda',args.cuda_threads,n) for n in args.cuda_workers]
    else:
        profiles = [Profile(threads=n,quantize=q) for q in (False,True)
                    for n in (1,2,4,8) if n <= cores]
        profiles += [Profile(threads=2,workers=n,quantize=q) for q in (False,True)
                     for n in (2,4) if n*2 <= cores]
        if not args.cpu_only:
            profiles.append(Profile('cuda',min(2,cores)))
    encoding = Encoding('opus',args.bitrate)
    # Repeat short selections to give the parallel pool multiple verses per worker.
    items = [(v,corrections.spoken(v.text)) for v in selected]
    items *= max(1,(args.minimum_verses+len(items)-1)//len(items))
    results = []
    with TemporaryDirectory(prefix='dgt-pocket-benchmark-') as scratch:
        for i,profile in enumerate(profiles):
            folder = Path(scratch) / str(i)
            folder.mkdir()
            row = {'profile':asdict(profile),'clips':len(items)}
            print(f'Benchmark {row["profile"]}',flush=True)
            started = time.monotonic()
            rows = []
            sampler = VramSampler(profile.device == 'cuda')
            try:
                profile.validate()
                with sampler:
                    stream = tasks(items,args.voice,profile,folder,encoding)
                    try:
                        for verse,_,_,result,error in stream:
                            if error:
                                raise RuntimeError(f'{verse.ref}: {error}')
                            rows.append(result)
                    finally:
                        stream.close()
                    seconds = time.monotonic()-started
                duration = sum(result['duration'] for result in rows)
                if any(result['identity'] != rows[0]['identity'] for result in rows):
                    raise RuntimeError('Workers loaded different model or voice assets')
                workers = {result['worker_pid'] for result in rows}
                peak = sampler.peak(workers)
                row.update(identity=rows[0]['identity'],elapsed_seconds=seconds,audio_seconds=duration,rtfx=duration/seconds,
                           verses_per_second=len(rows)/seconds,verses_per_minute=60*len(rows)/seconds,actual=rows[0]['runtime'],
                           model_load_seconds=max(result['model_load_seconds'] for result in rows),
                           summed_synthesis_seconds=sum(result['synthesis_seconds'] for result in rows),
                           worker_processes=len(workers),peak_worker_vram_mib=peak)
                memory = f'{peak:,} MiB' if peak is not None else 'unavailable'
                print(f'  {seconds:.2f}s | {row["verses_per_second"]:.2f} verses/s | {row["rtfx"]:.2f}× real time | peak worker VRAM {memory}',flush=True)
            except (RuntimeError, ValueError) as error:
                row['error'] = str(error)
                print(f'  Unavailable: {error}',flush=True)
            results.append(row)
    valid = [row for row in results if 'rtfx' in row]
    best = max(valid,key=lambda row:row['verses_per_minute']) if valid else None
    report = {'host':host_signature(),**args.voice.identity,'model':args.voice.model,'selection':args.selection,
              'source_baseline':'v0.93-reviewed-nt','text_layer':args.text_layer,'dictionary_sha256':corrections.hash,
              'encoding':encoding.settings,'results':results,'recommended_profile':best['profile'] if best else None}
    with report_path.open('x',encoding='utf-8') as handle:
        json.dump(report,handle,ensure_ascii=False,indent=2)
        handle.write('\n')
    print(f'Report: {report_path}')
    if best:
        print(f'Fastest successful profile: {best["profile"]}')
    return int(not best)


def combine(args, source, selected, corrections):
    require_ffmpeg()
    out = outside(args.file,source.root)
    if out.suffix.lower() != '.opus' or out.exists():
        raise ValueError('Choose a new .opus output file for the listening copy')
    root = outside(args.output,source.root)
    if not (root / f'slot-{args.slot}' / 'manifest.sqlite3').is_file():
        raise ValueError('Generate the selected recordings before combining them')
    with locked_slot(root,args.slot,source.root) as manifest:
        if out.is_relative_to(manifest.root):
            raise ValueError('Keep combined listening files outside the verse slot')
        manifest.check_text_layer(args.text_layer)
        identity = manifest.identity()
        if not identity:
            raise ValueError('Generate the selected recordings before combining them')
        encoding = Encoding.from_identity(identity)
        paths = []
        for verse in selected:
            row = manifest.valid(verse,corrections.spoken(verse.text),encoding)
            if not row:
                raise ValueError(f'Missing, stale or corrupt recording: {verse.ref}')
            paths.append(child(manifest.root,Path(row['path'])))
        out.parent.mkdir(parents=True,exist_ok=True)
        with TemporaryDirectory(prefix='.combine-',dir=out.parent) as scratch:
            staged = Path(scratch)/'combined.opus'
            raw = Path(scratch)/'combined.f32'
            with raw.open('wb') as handle:
                for path in paths:
                    # Decode separately so every packet's encoder pre-skip is honored.
                    run(['ffmpeg','-nostdin','-v','error','-xerror','-i',str(path),'-ar','48000',
                         '-ac','1','-f','f32le','pipe:1'],stdout=handle)
            run(['ffmpeg','-nostdin','-v','error','-f','f32le','-ar','48000','-ac','1','-i',str(raw),
                 '-c:a','libopus','-b:a','32k','-vbr','constrained',str(staged)],stdout=subprocess.DEVNULL)
            duration = audio_info(staged)
            os.link(staged,out)
            print(f'{out}: {len(paths)} verses, {duration:.2f}s, {out.stat().st_size:,} bytes')
    return 0


def compare(args, source, selected, corrections):
    require_ffmpeg()
    profile = choose_profile(args)
    if profile.workers != 1:
        raise ValueError('compare uses one synthesis worker')
    destination = outside(args.directory,source.root)
    permanent = outside(args.output,source.root)
    if (destination.is_relative_to(permanent) or permanent.is_relative_to(destination)
            or any(part in {f'slot-{slot}' for slot in SLOTS} for part in destination.parts)):
        raise ValueError('Comparison files must be separate from the narrator output root and slots')
    if destination.exists():
        raise ValueError(f'Choose a new comparison directory: {destination}')
    engine = Engine(args.voice,profile)
    destination.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='.comparison-',dir=destination.parent) as scratch:
        stage = Path(scratch)
        records = []
        for verse in selected:
            spoken = corrections.spoken(verse.text)
            seed = int(text_hash(verse.ref+'\n'+spoken)[:16],16) & ((1 << 63)-1)
            print(f'COMPARING {verse.ref} [{engine.runtime["actual_device"]}] | {verse.text}',flush=True)
            pcm, rate, seconds = engine.synthesize(spoken,seed)
            stem = verse.path.with_suffix('')
            (stage / stem.parent).mkdir(parents=True,exist_ok=True)
            outputs = []
            for encoding in [Encoding('wav'), *(Encoding('opus',n) for n in (16,24,32))]:
                suffix = '.wav' if encoding.format == 'wav' else f'-{encoding.bitrate}k.opus'
                relative = stem.parent / (stem.name+suffix)
                path = stage / relative
                encode(pcm,rate,path,encoding)
                outputs.append({'path':relative.as_posix(),'encoding':encoding.settings,
                                'duration':audio_info(path,encoding),'bytes':path.stat().st_size,
                                'audio_sha256':file_hash(path)})
            records.append({'reference':verse.ref,'text_layer':args.text_layer,'source_sha256':text_hash(verse.text),
                            'chapter_sha256':verse.chapter_hash,'spoken_sha256':text_hash(spoken),
                            'source_sample_rate_hz':rate,'synthesis_seconds':seconds,
                            'files':outputs})
        report = {'identity':engine.identity,'text_layer':args.text_layer,'runtime':engine.runtime,'baseline':'v0.93-reviewed-nt',
                  'dictionary_version':corrections.version,'dictionary_sha256':corrections.hash,
                  'recordings':records}
        (stage/'comparison-manifest.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
        destination.mkdir()
        os.replace(stage,destination)
    print(f'Comparison: {destination} | {len(records)} verse(s), four files per verse')
    return 0


def package(args, source, selected, _corrections):
    if not re.fullmatch(r'personal-[a-z0-9][a-z0-9-]{0,62}',args.narrator_id):
        raise ValueError('Narrator ID must start with personal- and use lowercase letters, digits or hyphens')
    name = args.name.strip()
    if not 1 <= len(name) <= 80:
        raise ValueError('Narrator name must contain 1 to 80 characters')
    output = outside(args.output,source.root)
    dest = outside(args.file,source.root)
    if dest.suffix.lower() != '.zip' or dest.exists():
        raise ValueError('Choose a new .zip path')
    root = output / f'slot-{args.slot}'
    if not (root/'manifest.sqlite3').is_file():
        raise ValueError('Generate recordings in this slot before exporting')
    with locked_slot(output,args.slot,source.root) as manifest:
        identity = manifest.identity()
        if not identity or identity.get('text_layer','dgt') != args.text_layer:
            raise ValueError('Select the text layer recorded by this slot')
        if Encoding.from_identity(identity).format != 'opus':
            raise ValueError('Version 1 packages require Opus recordings')
        narrator = {'id':args.narrator_id,'name':name,'corpus':'DGT-NT',
                    'corpusVersion':'v0.93-reviewed-nt','layer':args.text_layer,'format':'opus'}
        entries = []
        with TemporaryDirectory(prefix='.narrator-',dir=dest.parent) as scratch:
            staged = Path(scratch)/'package.zip'
            with ZipFile(staged,'w',compression=ZIP_STORED) as archive:
                for verse in selected:
                    row = manifest.data(verse.ref)
                    if not row:
                        continue
                    path = child(manifest.root,verse.path)
                    if (row['path'] != verse.path.as_posix() or row['source_sha256'] != text_hash(verse.text)
                            or row.get('text_layer','dgt') != args.text_layer
                            or row['chapter_sha256'] != verse.chapter_hash or not path.is_file()
                            or path.stat().st_size != row['bytes'] or file_hash(path) != row['audio_sha256']):
                        raise ValueError(f'Recording failed verification: {verse.ref}')
                    archive.write(path,row['path'])
                    entries.append({'path':row['path'],'bytes':row['bytes'],'textSha256':row['source_sha256'],
                                    'audioSha256':row['audio_sha256']})
                if not entries:
                    raise ValueError('No recordings found for this selection')
                archive.writestr('manifest.json',json.dumps({
                    'type':'dgtbible-narrator','version':1,'narrator':narrator,'recordings':entries
                },ensure_ascii=False)+'\n')
            os.link(staged,dest)
    print(f'{dest}: packaged {len(entries)} recordings; {len(selected)-len(entries)} not recorded')
    return 0


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--source',type=Path,help='DGTBible checkout or extracted reviewed baseline')
    cli.add_argument('--output',type=Path,default=Path('audio'))
    cli.add_argument('--corrections',type=Path)
    commands = cli.add_subparsers(dest='command',required=True)
    commands.add_parser('voices',help='List named PocketTTS voices')
    gen = commands.add_parser('generate')
    bench = commands.add_parser('benchmark')
    join = commands.add_parser('combine')
    export = commands.add_parser('package',help='Export verified recordings as a personal narrator ZIP')
    quality = commands.add_parser('compare',help='Encode one take per verse as WAV and three Opus bitrates')
    for cmd in (gen,bench,join,quality,export):
        cmd.add_argument('--text-layer',choices=TEXT_LAYERS,
                         help='Text sent to PocketTTS (default: dgt; slot 04: transliteration)')
        cmd.add_argument('selection',help='For example: John 1:1-10, Romans 1:5')
    for cmd in (gen,bench,quality):
        cmd.add_argument('--model', choices=MODELS, default=MODEL,
                         help='PocketTTS model. Match a custom voice to the model used to export it.')
        cmd.add_argument('--voice',default='anna',metavar='NAME_OR_FILE',
                         help='Canned name (see voices), local .wav, or PocketTTS .safetensors state (default: anna)')
    for cmd in (gen,join,export):
        cmd.add_argument('--slot',choices=SLOTS,default='02')
    gen.add_argument('--device',choices=('cpu','cuda'),default='cpu')
    gen.add_argument('--threads',type=int,help='Intra-op threads per worker (default: 1 CUDA, up to 2 CPU)')
    gen.add_argument('--workers',type=int,default=1)
    gen.add_argument('--quantize',action='store_true')
    gen.add_argument('--benchmark-report',type=Path,help='Use the fastest successful profile in this report')
    gen.add_argument('--dry-run',action='store_true')
    gen.add_argument('--format',choices=('opus','wav'),default='opus')
    gen.add_argument('--bitrate',type=int,choices=BITRATES,help='Opus target in kbps (default: 32)')
    quality.add_argument('--directory',type=Path,default=Path('audio-comparison'))
    quality.add_argument('--device',choices=('cpu','cuda'),default='cpu')
    quality.add_argument('--threads',type=int,default=min(2,len(os.sched_getaffinity(0))))
    quality.add_argument('--quantize',action='store_true')
    quality.set_defaults(workers=1)
    regen = gen.add_mutually_exclusive_group()
    regen.add_argument('--force',action='store_true',help='Regenerate the entire selected passage')
    regen.add_argument('--regenerate',metavar='SUBSELECTION',help='Force regeneration of a selected subset')
    bench.add_argument('--report',type=Path,default=Path('pocket-benchmark.json'))
    bench.add_argument('--minimum-verses',type=int,default=12)
    devices = bench.add_mutually_exclusive_group()
    devices.add_argument('--cpu-only',action='store_true')
    devices.add_argument('--cuda-workers',type=int,nargs='+',choices=(1,2,4,8),
                         help='Run only these CUDA worker counts')
    bench.add_argument('--cuda-threads',type=int,default=1,help='CPU threads per worker for --cuda-workers')
    bench.add_argument('--bitrate',type=int,choices=BITRATES,default=24,help='Opus benchmark bitrate (default: 24)')

    join.add_argument('--file',type=Path,required=True)
    export.add_argument('--file',type=Path,required=True)
    export.add_argument('--narrator-id',required=True)
    export.add_argument('--name',required=True)
    return cli


def main():
    cli = parser()
    args = cli.parse_args()
    if args.command == 'voices':
        print('\n'.join(VOICES))
        return 0
    if not args.source:
        cli.error('--source is required for this command')
    try:
        if hasattr(args, 'voice'):
            args.voice = Voice.parse(args.voice, args.model)
        source = Scripture(args.source)
        corrections = Corrections(args.corrections)
        args.text_layer = args.text_layer or ('transliteration' if getattr(args,'slot',None) == '04' else 'dgt')
        selected = [verse.for_layer(args.text_layer) for verse in source.select(args.selection)]
        if args.text_layer == 'greek' and args.command not in ('combine','package') and not getattr(args,'dry_run',False):
            print('The pinned PocketTTS model is English. Greek script is passed through, but pronunciation is unverified.',
                  file=sys.stderr)
        return {'generate':generate,'benchmark':benchmark,'combine':combine,'compare':compare,'package':package}[args.command](
            args,source,selected,corrections)
    except KeyboardInterrupt:
        print('Interrupted. Rerun the same command to resume verified recordings.',file=sys.stderr)
        return 130
    except (OSError,ValueError,RuntimeError,KeyError,TypeError) as error:
        print(f'Error: {error}',file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
