"""PocketTTS and verified Opus encoding, isolated per worker process."""
from dataclasses import asdict, dataclass
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
import json
import os
from shutil import copyfile
import subprocess
from tempfile import TemporaryDirectory
import time

PACKAGE = '4.0.1'
MODEL = 'english_2026-01'
MODELS = (MODEL, 'english_2026-10')
WEIGHTS = {
    True:'kyutai/pocket-tts@39592ff23c9ef80098bb74895d104c26275fe2c9',
    False:'kyutai/pocket-tts-without-voice-cloning@d29db7978e464fb90cb3359ee0c69a273b9142cc',
}
VOICES = ('alba','anna','azelma','bill_boerst','caro_davy','charles','cosette','daan',
          'eponine','estelle','eve','fantine','george','giovanni','jane','javert','jean',
          'juergen','lola','marius','mary','michael','paul','peter_yearsley','rafael',
          'stuart_bell','vera')


def file_hash(path):
    checksum = sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            checksum.update(block)
    return checksum.hexdigest()


@dataclass(frozen=True)
class Voice:
    name: str
    path: Path = None
    checksum: str = None
    model: str = MODEL

    @classmethod
    def parse(cls, value, model=MODEL):
        if value in VOICES:
            if model != MODEL:
                raise ValueError(f'Canned voices use {MODEL}. Select a custom voice file to use {model}.')
            return cls(value)
        path = Path(value).expanduser()
        if path.suffix.lower() not in ('.wav', '.safetensors'):
            raise ValueError(f'Unknown canned voice {value!r}. Use voices to list names, or pass a local .wav or .safetensors file.')
        if not path.is_file():
            raise ValueError(f'Custom voice is not a regular file: {path}')
        checksum = file_hash(path)
        if path.stat().st_size == 0:
            raise ValueError(f'Custom voice file is empty: {path}')
        return cls('custom', path.absolute(), checksum, model)

    @property
    def identity(self):
        if self.path is None:
            return {'voice': self.name}
        return {'voice': self.name, 'voice_sha256': self.checksum}

    def __str__(self):
        return self.name if self.path is None else f'{self.path} (SHA-256 {self.checksum})'

    def condition(self, model):
        if self.path is None:
            return model.get_state_for_audio_prompt(self.name)
        if self.path.suffix.lower() == '.wav' and not model.has_voice_cloning:
            raise ValueError('WAV conditioning requires access to the cloning-enabled Kyutai weights. '
                             'Accept the model terms and authenticate to Hugging Face, or supply a compatible .safetensors voice state.')
        # Condition on a private copy whose bytes match the session fingerprint.
        with TemporaryDirectory(prefix='dgt-pocket-voice-') as temp:
            snapshot = Path(temp) / ('voice' + self.path.suffix.lower())
            copyfile(self.path, snapshot)
            if file_hash(snapshot) != self.checksum:
                raise ValueError(f'Custom voice changed during generation: {self.path}')
            return model.get_state_for_audio_prompt(snapshot)


@dataclass(frozen=True)
class Profile:
    device: str = 'cpu'
    threads: int = 2
    workers: int = 1
    quantize: bool = False

    def validate(self):
        if self.device not in ('cpu','cuda') or self.threads < 1 or self.workers < 1:
            raise ValueError('Invalid device, thread count or worker count')
        if self.device == 'cuda' and self.quantize:
            raise ValueError('CUDA requires nonquantized inference')
        cores = len(os.sched_getaffinity(0))
        if self.workers > cores or self.threads*self.workers > cores:
            raise ValueError(f'Profile exceeds the {cores} logical CPUs available to this process')
        return self


def run(command, **kwargs):
    job = subprocess.run(command, stderr=subprocess.PIPE, check=False, **kwargs)
    if job.returncode:
        raise RuntimeError(f'{command[0]}: {job.stderr.decode(errors="replace").strip()}')
    return job.stdout


BITRATES = (16,24,32,48,64)


@dataclass(frozen=True)
class Encoding:
    format: str = 'opus'
    bitrate: int = 32

    @property
    def description(self):
        return (f'mono opus constrained VBR {self.bitrate} kbps' if self.format == 'opus'
                else 'mono wav pcm_f32le')

    @property
    def codec(self):
        return 'opus' if self.format == 'opus' else 'pcm_f32le'

    @property
    def settings(self):
        info = {'container':'ogg' if self.format == 'opus' else 'wav',
                'codec':self.codec,'channels':1}
        if self.format == 'opus':
            info.update(encoder='libopus',target_bitrate_kbps=self.bitrate,
                        bitrate_mode='constrained VBR',application='audio')
        else:
            info.update(encoder='pcm_f32le',sample_format='float32 little-endian')
        return info

    @classmethod
    def from_identity(cls,identity):
        description = identity['format']
        for candidate in [cls(),cls('wav'),*(cls('opus',rate) for rate in BITRATES)]:
            if candidate.description == description:
                return candidate
        raise ValueError(f'Unknown slot encoding: {description}')


def audio_info(path, encoding=Encoding()):
    raw = run(['ffprobe','-v','error','-show_entries','stream=codec_name,channels:format=duration',
               '-of','json',str(path)], stdout=subprocess.PIPE)
    info = json.loads(raw)
    if len(info['streams']) != 1 or info['streams'][0] != {'codec_name':encoding.codec,'channels':1}:
        raise ValueError(f'{path} is not a mono {encoding.codec} stream')
    duration = float(info['format']['duration'])
    if not 0 < duration < float('inf'):
        raise ValueError(f'{path} has an invalid audio duration')
    run(['ffmpeg','-nostdin','-v','error','-threads','1','-xerror','-i',str(path),'-f','null','-'],
        stdout=subprocess.DEVNULL)
    return duration


def encode(pcm, rate, path, encoding=Encoding()):
    options = (['-c:a','libopus','-b:a',f'{encoding.bitrate}k','-vbr','constrained',
                '-application','audio'] if encoding.format == 'opus' else ['-c:a','pcm_f32le'])
    run(['ffmpeg','-nostdin','-v','error','-f','f32le','-ar',str(rate),'-ac','1','-i','pipe:0',
         *options,'-threads','1','-map_metadata','-1','-f',encoding.format,'-y',str(path)],input=pcm)


def load_pinned_model(model_class, name, weights, quantize):
    from pocket_tts.default_parameters import DEFAULT_NOISE_CLAMP, DEFAULT_SAMPLER_DECODE_STEPS
    from pocket_tts.quantization import RECOMMENDED_CONFIG, apply_dynamic_int8
    from pocket_tts.utils.config import CONFIGS_DIR, load_config

    origin = CONFIGS_DIR / f'{name}.yaml'
    config = load_config(origin)
    variants = {
        True: config.weights_path,
        False: config.weights_path_without_voice_cloning,
    }
    matches = [cloning for cloning, uri in variants.items()
               if uri and (WEIGHTS[cloning] if name == MODEL else uri) == weights]
    if len(matches) != 1:
        raise ValueError(f'Unrecognized pinned weights for {name}: {weights!r}')
    cloning = matches[0]
    # Use the same builder and defaults as PocketTTS 4.0.1 load_model.
    # Disable its automatic fallback, and preserve the bundled origin for preset voices.
    config = config.model_copy(update={
        'weights_path': variants[cloning], 'weights_path_without_voice_cloning': None,
    })
    model = model_class._from_pydantic_config_with_weights(
        config, config.default_temperature, DEFAULT_SAMPLER_DECODE_STEPS,
        DEFAULT_NOISE_CLAMP, config.default_eos_threshold, origin=origin,
    )
    model.has_voice_cloning = cloning
    if quantize:
        apply_dynamic_int8(model.flow_lm, RECOMMENDED_CONFIG)
    return model


class Engine:
    def __init__(self, voice, profile, pinned_weights=None):
        os.environ['OMP_NUM_THREADS'] = str(profile.threads)
        os.environ['MKL_NUM_THREADS'] = str(profile.threads)
        import torch
        from pocket_tts import TTSModel
        from pocket_tts.utils.utils import get_predefined_voice

        if version('pocket-tts') != PACKAGE:
            raise ValueError(f'Install pocket-tts=={PACKAGE} for the pinned model and voice references')
        torch.set_num_threads(profile.threads)
        torch.set_num_interop_threads(1)
        if profile.device == 'cuda' and not torch.cuda.is_available():
            raise RuntimeError('CUDA requested but PyTorch cannot access a CUDA device')
        started = time.monotonic()
        self.torch = torch
        if pinned_weights is None:
            self.model = TTSModel.load_model(language=voice.model,quantize=profile.quantize)
        else:
            self.model = load_pinned_model(TTSModel, voice.model, pinned_weights, profile.quantize)
        self.model.to(profile.device).eval()
        self.conditioning = voice.condition(self.model)
        if self.model.device.type != profile.device:
            raise RuntimeError(f'Requested {profile.device}, model is on {self.model.device}')
        weights = pinned_weights or (WEIGHTS[self.model.has_voice_cloning] if voice.model == MODEL
                   else self.model.config.weights_path if self.model.has_voice_cloning
                   else self.model.config.weights_path_without_voice_cloning)
        self.identity = {
            'package':PACKAGE,'config':voice.model,'weights':weights,
            **voice.identity,
            'voice_asset':('local ' + voice.path.suffix.lower() if voice.path is not None
                           else get_predefined_voice(MODEL,voice.name)),
            'seed_scheme':'sha256-verse-and-spoken-v1',
        }
        self.runtime = {
            **asdict(profile),'actual_device':str(self.model.device),'torch':torch.__version__,
            'cuda_version':torch.version.cuda,
            'gpu':torch.cuda.get_device_name(self.model.device) if profile.device == 'cuda' else None,
        }
        self.load_seconds = time.monotonic()-started

    def synthesize(self, text, seed):
        import numpy as np

        self.torch.manual_seed(seed)
        started = time.monotonic()
        # PocketTTS starts its own decoder thread; no thread-local inference_mode
        # is imposed here. Its public API preserves the reusable voice state.
        result = self.model.generate_audio(self.conditioning,text,copy_state=True)
        if result.device.type != self.model.device.type:
            raise RuntimeError(f'Output device {result.device} differs from model {self.model.device}')
        pcm = result.detach().float().cpu().numpy().squeeze()
        seconds = time.monotonic()-started
        if pcm.ndim != 1 or not pcm.size or not np.isfinite(pcm).all() or not np.any(np.abs(pcm)>1e-5):
            raise RuntimeError('Model returned silent or invalid mono PCM')
        return pcm.astype('<f4',copy=False).tobytes(), self.model.sample_rate, seconds

    def record(self, text, seed, path, encoding):
        pcm, rate, seconds = self.synthesize(text,seed)
        encode(pcm,rate,path,encoding)
        return {
            'duration':audio_info(path,encoding),'synthesis_seconds':seconds,'bytes':Path(path).stat().st_size,
            'identity':{**self.identity,'format':encoding.description},'runtime':self.runtime,
            'encoding':encoding.settings,'source_sample_rate_hz':rate,'worker_pid':os.getpid(),
            'model_load_seconds':self.load_seconds,
        }



class InitializationError(RuntimeError):
    pass


engine = None
engine_error = None


def initialize(voice, profile, pinned_weights=None):
    global engine, engine_error
    try:
        engine = Engine(voice,profile,pinned_weights)
    except Exception as error:
        engine_error = f'{type(error).__name__}: {error}'


def record(text, seed, path, encoding):
    if engine_error:
        raise InitializationError(engine_error)
    return engine.record(text,seed,path,encoding)
