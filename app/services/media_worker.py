import asyncio
from collections import OrderedDict
import datetime
from difflib import SequenceMatcher
import hashlib
import json
import os
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as SessionManager,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
)
from winrt.windows.storage.streams import DataReader, Buffer, InputStreamOptions
from app.core.paths import get_app_data_dir
from app.services.repeat_modes import gsmtc_to_ui, ui_to_gsmtc
from app.services.session_selection import SessionCandidate, pick_session

# Limites dos caches em memória (LRU) e em disco (LRU + TTL)
_MEM_HD_ART_MAX = 64
_MEM_ALBUM_ART_MAX = 64
_MEM_ALBUM_LINKS_MAX = 512
_MEM_STACK_EXTRAS_MAX = 64
_MEM_ARTIST_COVERS_MAX = 64
_MEM_MISS_MAX = 256
_MISS_TTL_SECONDS = 30 * 60

_DISK_CACHE_MAX_BYTES = 32 * 1024 * 1024    # 32 MB (~500-800 capas 500x500)
_DISK_CACHE_MAX_AGE_SECONDS = 30 * 86400    # 30 dias sem tocar
_DISK_PRUNE_INTERVAL_SECONDS = 300.0        # no máximo uma poda automática a cada 5 min
_LAST_DISK_PRUNE_AT = 0.0

_CACHE_LOCK = threading.RLock()

# Cache LRU em memória para capas otimizadas (500x500 / 600x600)
_HD_ART_CACHE: OrderedDict[str, bytes] = OrderedDict()
# Cache LRU de extras para a skin Capa Empilhada: track_key -> (album_title, [cover2_bytes, cover3_bytes])
_STACK_EXTRAS_CACHE: OrderedDict[str, tuple[str, list[bytes]]] = OrderedDict()
# Cache LRU por artista para evitar re-downloads na troca de músicas do mesmo artista
_ARTIST_COVERS_CACHE: OrderedDict[str, list[bytes]] = OrderedDict()
# Cache negativo em memória (nunca gravado em disco): (escopo, título_norm, artista_norm) -> monotonic ts
_NEGATIVE_LOOKUP_CACHE: OrderedDict[tuple[str, str, str], float] = OrderedDict()

# Identificadores de players de música nativos, locais e dedicados
KNOWN_MUSIC_PLAYERS = (
    # Streaming apps
    "spotify", "applemusic", "apple.music", "itunes", "deezer", "tidal", "amazonmusic", "amazon music", "qobuz",
    # Players locais do Windows (Groove, novo Windows Media Player, clássico wmplayer)
    "microsoft.zunemusic", "microsoft.media.player", "windows.media.player", "wmplayer",
    # Players locais de alta fidelidade e clássicos
    "foobar2000", "aimp", "musicbee", "winamp", "dopamine", "clementine", "strawberry",
    "audacious", "mediamonkey", "resonic", "vlc", "potplayer", "mpc-hc", "mpc-be"
)

# Extensões de arquivos de áudio locais
AUDIO_EXTENSIONS = (
    ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma",
    ".alac", ".aiff", ".dsd", ".ape", ".wv", ".mid", ".midi"
)

# Extensão de áudio como extensão de verdade (ponto + nome inteiro): ".apex" e ".middle" não contam como ".ape"/".mid"
_AUDIO_EXT_RE = re.compile(
    r"\.(?:" + "|".join(re.escape(e[1:]) for e in AUDIO_EXTENSIONS) + r")(?![a-z0-9])", re.IGNORECASE
)
# Título no formato "Artista - Título" (travessão com espaços dos dois lados)
_ARTIST_TITLE_RE = re.compile(r"\S\s[-–—]\s\S")

# Navegadores web
BROWSER_APP_IDS = (
    "chrome", "msedge", "firefox", "brave", "opera", "operagx", "vivaldi", "zen", "arc", "waterfox", "tor"
)

# PWAs e wrappers dedicados a streaming de música
MUSIC_PWA_IDS = (
    "cinhimbnkkghhklpknlkffjgod",  # YouTube Music PWA (Chrome)
    "music.youtube",
    "youtube-music",
    "youtubemusic",
    "soundcloud",
    "tidal.desktop",
    "deezer.desktop",
)

# O Firefox se registra no GSMTC com um AUMID em hash (16 hex), sem o nome do navegador
_FIREFOX_HASH_AUMID = re.compile(r"[0-9a-f]{16}")

def timeline_signature(tl) -> tuple:
    """Identidade de um dado de posição do GSMTC: muda sempre que o player manda uma posição nova."""
    upd = getattr(tl, "last_updated_time", None)
    return (
        round(tl.position.total_seconds(), 3),
        round((tl.end_time - tl.start_time).total_seconds(), 3),
        upd.timestamp() if upd is not None and getattr(upd, "year", 0) >= 2000 else None,
    )


def resolve_track_timeline(sig: tuple, stale_sig: tuple | None, pos: float, dur: float):
    """
    O Firefox troca o título antes da posição: por até ~10 s a faixa nova chega com a posição e a duração da
    ANTERIOR (e com um carimbo de tempo velho, que faria a barra nascer adiantada). `stale_sig` é o último dado
    de posição visto antes da troca de faixa; enquanto o player repetir esse mesmo dado, ele é tratado como
    "ainda não chegou": posição 0 e duração 0 (desconhecida). Devolve (pos, dur, stale_sig a manter).
    """
    if stale_sig is not None and sig == stale_sig:
        return 0.0, 0.0, stale_sig
    return pos, dur, None


def is_browser_app_id(app_id: str) -> bool:
    """AUMID pertence a um navegador? Inclui o Firefox, cujo AUMID é só um hash."""
    a = (app_id or "").strip().lower()
    return bool(_FIREFOX_HASH_AUMID.fullmatch(a)) or any(b in a for b in BROWSER_APP_IDS)


def is_web_source(app_id: str) -> bool:
    """Navegador ou app web de música (PWA): a capa que mandam pode ser um quadro do clipe, não a do álbum."""
    a = (app_id or "").strip().lower()
    return is_browser_app_id(a) or any(p in a for p in MUSIC_PWA_IDS)


# Termos que denunciam imediatamente vídeos comuns (gameplay, vlogs, notícias, etc.)
NON_MUSIC_PATTERNS = re.compile(
    r"\b(gameplay|walkthrough|playthrough|tutorial|review|unboxing|podcast|"
    r"episódio|episodio|notícia|noticia|react|vídeo novo|video novo|"
    r"ao vivo -|aula \d|curso \d|cortes do|highlights|vlog|vlogs)\b|"
    r"k{4,}|h{4,}|kkk\b",
    re.IGNORECASE,
)


def _lru_get(cache, key, default=None):
    """Lê de um cache LRU (OrderedDict ou dict comum em testes) e move o item para o mais recente."""
    with _CACHE_LOCK:
        if key not in cache:
            return default
        if isinstance(cache, OrderedDict):
            cache.move_to_end(key)
            return cache[key]
        val = cache.pop(key)
        cache[key] = val
        return val


def _lru_set(cache, key, value, max_entries: int):
    """Grava num cache LRU (OrderedDict ou dict comum) e remove os menos recentes acima do limite."""
    with _CACHE_LOCK:
        if key in cache:
            if isinstance(cache, OrderedDict):
                cache[key] = value
                cache.move_to_end(key)
            else:
                cache.pop(key)
                cache[key] = value
        else:
            cache[key] = value
        limit = max(1, int(max_entries))
        while len(cache) > limit:
            if isinstance(cache, OrderedDict):
                cache.popitem(last=False)
            else:
                cache.pop(next(iter(cache)))


def _touch_file(path: str):
    """Atualiza mtime/atime no hit para que capas tocadas com frequência permaneçam quentes no LRU em disco."""
    try:
        os.utime(path, None)
    except OSError:
        pass


def _atomic_write_bytes(path: str, data: bytes):
    """Escreve via arquivo temporário no mesmo diretório e troca atomicamente, evitando arquivos truncados."""
    tmp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp_path, "wb") as f:
            f.write(data)
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def _get_disk_cache_dir() -> str:
    """Retorna o diretório de cache persistente em disco (%LOCALAPPDATA%/Aimedget/cover_cache)."""
    cache_dir = os.path.join(get_app_data_dir(), "cover_cache")
    os.makedirs(cache_dir, exist_ok=True)
    return cache_dir


def _track_hash(key: str) -> str:
    return hashlib.sha1(key.lower().strip().encode("utf-8", errors="ignore")).hexdigest()[:20]


def _load_cover_from_disk(track_key: str) -> bytes:
    """Carrega a capa principal do cache em disco em < 1ms se já tiver sido baixada antes."""
    try:
        path = os.path.join(_get_disk_cache_dir(), f"cov_{_track_hash(track_key)}.img")
        if os.path.exists(path):
            with open(path, "rb") as f:
                data = f.read()
            if len(data) > 1024:
                _touch_file(path)
                return data
    except Exception:
        pass
    return b""


def _save_cover_to_disk(track_key: str, data: bytes):
    """Salva a capa principal no disco para carregamento instantâneo em sessões futuras."""
    if not data or len(data) <= 1024:
        return
    try:
        path = os.path.join(_get_disk_cache_dir(), f"cov_{_track_hash(track_key)}.img")
        _atomic_write_bytes(path, data)
        _maybe_prune_disk_cache()
    except Exception:
        pass


# ── Capas por álbum ──────────────────────────────────────────────────────────────────────────────────────────────
# As faixas de um mesmo álbum dividem a capa: a imagem fica guardada UMA vez, sob a chave do álbum, e cada faixa
# (ou etiqueta de álbum do player) só guarda um apontamento para ela. Chaves de álbum, da mais certeira à menos:
#   "deezer:<id>" / "itunes:<id>"  → identidade vinda da busca online
#   "tag:<álbum>|<artista>"        → etiquetas que o próprio player informa (dá para consultar antes de ir à rede)
_ALBUM_ART_CACHE: OrderedDict[str, bytes] = OrderedDict()   # chave do álbum -> bytes da capa
_ALBUM_LINKS: OrderedDict[str, str] = OrderedDict()         # faixa ("título|artista") ou etiqueta -> chave do álbum

_UNKNOWN_ARTISTS = frozenset({
    "",
    "artista desconhecido",
    "unknown artist",
    "unknown",
    "o que vamos ouvir hoje?",
    "md studio",
    "youtube",
    "google chrome",
    "chrome",
    "microsoft edge",
    "edge",
    "firefox",
    "brave",
    "opera",
    "vivaldi",
    "navegador",
    "browser",
})

_NON_SEARCHABLE_TITLES = frozenset({
    "",
    "sem titulo",
    "untitled",
    "nenhuma midia ativa",
    "main theme",
})

_EXT_GROUP_RE = re.compile(r"^ext_([0-9a-f]{20})(?:\.json|_\d+\.img)$")


def album_tag_key(album: str, album_artist: str, artist: str = "") -> str:
    """Chave do álbum a partir das etiquetas do player; vazia quando não há álbum ou artista confiável."""
    alb = " ".join((album or "").split()).lower()
    who = " ".join((album_artist or artist or "").split()).lower()
    if not alb or who in _UNKNOWN_ARTISTS:
        return ""
    return f"tag:{alb}|{who}"


def _link_path(alias: str) -> str:
    return os.path.join(_get_disk_cache_dir(), f"lnk_{_track_hash(alias)}.txt")


def _album_path(album_key: str) -> str:
    return os.path.join(_get_disk_cache_dir(), f"alb_{_track_hash(album_key)}.img")


def _album_cover(album_key: str) -> bytes:
    """Capa do álbum em memória ou disco (vazio se nunca foi guardada); atualiza recência no hit."""
    if not album_key:
        return b""
    data = _lru_get(_ALBUM_ART_CACHE, album_key)
    if data:
        try:
            path = _album_path(album_key)
            if os.path.exists(path):
                _touch_file(path)
        except Exception:
            pass
        return data
    try:
        path = _album_path(album_key)
        if os.path.exists(path):
            with open(path, "rb") as f:
                data = f.read()
            if len(data) > 1024:
                _touch_file(path)
                _lru_set(_ALBUM_ART_CACHE, album_key, data, _MEM_ALBUM_ART_MAX)
                return data
    except Exception:
        pass
    return b""


def _album_for(alias: str) -> str:
    """Chave do álbum para a qual uma faixa/etiqueta aponta (memória ou disco)."""
    if not alias:
        return ""
    key = _lru_get(_ALBUM_LINKS, alias)
    if key:
        return key
    try:
        path = _link_path(alias)
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                key = f.read().strip()
            if key:
                _touch_file(path)
                _lru_set(_ALBUM_LINKS, alias, key, _MEM_ALBUM_LINKS_MAX)
                return key
    except Exception:
        pass
    return ""


def _link(alias: str, album_key: str):
    if not alias or not album_key or alias == album_key:
        return
    if _lru_get(_ALBUM_LINKS, alias) == album_key:
        return
    _lru_set(_ALBUM_LINKS, alias, album_key, _MEM_ALBUM_LINKS_MAX)
    try:
        _atomic_write_bytes(_link_path(alias), album_key.encode("utf-8"))
    except Exception:
        pass


def store_album_cover(album_key: str, data: bytes, aliases=()):
    """Guarda a capa uma vez sob `album_key` e aponta cada alias (faixa, etiqueta) para ela."""
    if not album_key or not data or len(data) <= 1024:
        return
    existing = _lru_get(_ALBUM_ART_CACHE, album_key)
    path = _album_path(album_key)
    if existing != data or not os.path.exists(path):
        _lru_set(_ALBUM_ART_CACHE, album_key, data, _MEM_ALBUM_ART_MAX)
        try:
            _atomic_write_bytes(path, data)
        except Exception:
            pass
    else:
        _touch_file(path)
    for alias in aliases:
        _link(alias, album_key)
    _maybe_prune_disk_cache()


def _is_track_key_eligible(track_key: str) -> bool:
    """Chave de faixa sem artista confiável (ex.: aba do X sem artista) não deve ler nem ressuscitar capa do cache."""
    if "|" not in (track_key or ""):
        return True
    title, _, artist = track_key.partition("|")
    clean_t, clean_a = _prepare_search_metadata(title, artist)
    return bool(clean_t and clean_a)


def cached_cover(track_key: str, tag_key: str = "") -> bytes:
    """
    Capa já conhecida para a faixa, sem rede: faixa em memória → álbum pelas etiquetas do player → álbum para o
    qual a faixa aponta → capa antiga por faixa (cache de versões anteriores).
    Ignora entradas antigas em disco/memória quando não há etiqueta de álbum nem artista confiável.
    """
    if not tag_key and not _is_track_key_eligible(track_key):
        return b""
    data = _lru_get(_HD_ART_CACHE, track_key)
    if data:
        linked = _lru_get(_ALBUM_LINKS, tag_key) if tag_key else None
        if not linked:
            linked = _lru_get(_ALBUM_LINKS, track_key)
        if linked:
            _lru_get(_ALBUM_ART_CACHE, linked)
            try:
                p = _album_path(linked)
                if os.path.exists(p):
                    _touch_file(p)
            except Exception:
                pass
        return data
    # 1º a capa da busca online (para a qual a etiqueta ou a faixa apontam); só depois a capa nativa guardada
    # direto sob a etiqueta: a do player pode ser um quadro de vídeo espremido, a da busca é a capa oficial
    candidates = [(alias, _album_for(alias)) for alias in (tag_key, track_key)]
    if tag_key:
        candidates.append((tag_key, tag_key))
    for alias, album_key in candidates:
        data = _album_cover(album_key)
        if data:
            _lru_set(_HD_ART_CACHE, track_key, data, _MEM_HD_ART_MAX)
            if tag_key and alias != tag_key:
                _link(tag_key, album_key)
            return data
    data = _load_cover_from_disk(track_key)
    if data:
        _lru_set(_HD_ART_CACHE, track_key, data, _MEM_HD_ART_MAX)
    return data


def _remove_file_quietly(path: str) -> bool:
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def _drop_memory_links_for_album_filenames(evicted_alb_filenames: set[str]):
    if not evicted_alb_filenames:
        return
    with _CACHE_LOCK:
        dead_album_keys = [
            k for k in list(_ALBUM_ART_CACHE.keys())
            if f"alb_{_track_hash(k)}.img" in evicted_alb_filenames
        ]
        for k in dead_album_keys:
            _ALBUM_ART_CACHE.pop(k, None)
        dead_aliases = [
            alias for alias, target in list(_ALBUM_LINKS.items())
            if f"alb_{_track_hash(target)}.img" in evicted_alb_filenames
        ]
        for alias in dead_aliases:
            _ALBUM_LINKS.pop(alias, None)


def prune_disk_cache(force: bool = False, now: float | None = None) -> dict[str, int]:
    """
    Aplica TTL (idade sem uso) e limite de tamanho em bytes (LRU) ao `cover_cache` em disco
    (alb_*.img, cov_*.img, ext_*.json/ext_*_*.img) e varre ponteiros `lnk_*.txt` órfãos.
    """
    global _LAST_DISK_PRUNE_AT
    stats = {"expired": 0, "evicted": 0, "orphans": 0}
    mono_now = time.monotonic()
    with _CACHE_LOCK:
        if (
            not force
            and now is None
            and _LAST_DISK_PRUNE_AT > 0.0
            and (mono_now - _LAST_DISK_PRUNE_AT) < _DISK_PRUNE_INTERVAL_SECONDS
        ):
            return stats
        _LAST_DISK_PRUNE_AT = mono_now

    try:
        cache_dir = _get_disk_cache_dir()
    except Exception:
        return stats

    wall_now = time.time() if now is None else float(now)
    alb_files: dict[str, tuple[str, int, float]] = {}
    cov_files: list[tuple[str, str, int, float]] = []
    ext_groups: dict[str, list[tuple[str, int, float]]] = {}
    lnk_files: list[tuple[str, str, int, float]] = []

    try:
        with os.scandir(cache_dir) as it:
            for entry in it:
                if not entry.is_file():
                    continue
                name = entry.name
                try:
                    st = entry.stat()
                except OSError:
                    continue
                size = int(st.st_size)
                mtime = float(st.st_mtime)
                if name.endswith(".tmp"):
                    if (wall_now - mtime) > 60.0:
                        _remove_file_quietly(entry.path)
                    continue
                if name.startswith("alb_") and name.endswith(".img"):
                    alb_files[name] = (entry.path, size, mtime)
                elif name.startswith("cov_") and name.endswith(".img"):
                    cov_files.append((name, entry.path, size, mtime))
                elif name.startswith("lnk_") and name.endswith(".txt"):
                    lnk_files.append((name, entry.path, size, mtime))
                else:
                    m = _EXT_GROUP_RE.match(name)
                    if m:
                        ext_groups.setdefault(m.group(1), []).append((entry.path, size, mtime))
    except OSError:
        return stats

    # Unidades removíveis: cada álbum, cada cov_ legado e cada grupo ext_<hash> (json + imagens extras)
    # Tupla: [kind, key, paths, total_size, last_used]
    units: list[tuple[str, str, list[str], int, float]] = []
    for name, (path, size, mtime) in alb_files.items():
        units.append(("alb", name, [path], size, mtime))
    for name, path, size, mtime in cov_files:
        units.append(("cov", name, [path], size, mtime))
    for h, members in ext_groups.items():
        paths = [p for p, _, _ in members]
        total_sz = sum(s for _, s, _ in members)
        last_used = max(mt for _, _, mt in members)
        units.append(("ext", f"ext_{h}", paths, total_sz, last_used))

    surviving_albs: set[str] = set(alb_files.keys())
    evicted_albs: set[str] = set()
    kept_units: list[tuple[str, str, list[str], int, float]] = []

    # Fase 1: expira unidades sem uso além do TTL
    max_age = float(_DISK_CACHE_MAX_AGE_SECONDS)
    for u in units:
        kind, key, paths, total_sz, last_used = u
        if max_age > 0 and (wall_now - last_used) > max_age:
            for p in paths:
                _remove_file_quietly(p)
            stats["expired"] += 1
            if kind == "alb":
                surviving_albs.discard(key)
                evicted_albs.add(key)
        else:
            kept_units.append(u)

    # Lê alvos de cada lnk_*.txt para contabilizar o tamanho vivo e limpar órfãos
    # target_file -> list[(lnk_path, lnk_size)]
    live_links_by_target: dict[str, list[tuple[str, int]]] = {}
    for _, lpath, lsize, _ in lnk_files:
        target_key = ""
        try:
            with open(lpath, "r", encoding="utf-8") as f:
                target_key = f.read().strip()
        except OSError:
            pass
        target_alb = f"alb_{_track_hash(target_key)}.img" if target_key else ""
        if not target_alb or target_alb not in surviving_albs:
            if _remove_file_quietly(lpath):
                stats["orphans"] += 1
        else:
            live_links_by_target.setdefault(target_alb, []).append((lpath, lsize))

    # Fase 2: poda LRU por limite de bytes (mais antigo primeiro)
    max_bytes = int(_DISK_CACHE_MAX_BYTES)
    total_bytes = (
        sum(u[3] for u in kept_units)
        + sum(sz for items in live_links_by_target.values() for _, sz in items)
    )
    if max_bytes >= 0 and total_bytes > max_bytes:
        kept_units.sort(key=lambda u: (u[4], u[1]))
        for kind, key, paths, total_sz, _ in kept_units:
            if total_bytes <= max_bytes:
                break
            for p in paths:
                _remove_file_quietly(p)
            total_bytes -= total_sz
            stats["evicted"] += 1
            if kind == "alb":
                surviving_albs.discard(key)
                evicted_albs.add(key)
                for lpath, lsize in live_links_by_target.pop(key, ()):
                    if _remove_file_quietly(lpath):
                        stats["orphans"] += 1
                    total_bytes -= lsize

    _drop_memory_links_for_album_filenames(evicted_albs)
    return stats


def _maybe_prune_disk_cache():
    try:
        prune_disk_cache(force=False)
    except Exception:
        pass


# Capa que o worker já confirmou como sendo da faixa atual (cache, capa nativa travada ou busca online).
# Duas faixas do mesmo álbum mandam bytes idênticos; sem isso a UI confunde a capa certa com a "capa velha" da
# faixa anterior que o navegador às vezes repete logo após a troca.
_CONFIRMED_COVER: tuple[str, bytes] = ("", b"")


def confirm_cover(track_key: str, data: bytes):
    global _CONFIRMED_COVER
    if track_key and data:
        _CONFIRMED_COVER = (track_key, data)


def cover_confirmed_for(title: str, artist: str, data: bytes) -> bool:
    """A capa `data` foi confirmada pelo worker para esta faixa (e não é sobra da anterior)?"""
    key, confirmed = _CONFIRMED_COVER
    return bool(data) and key == f"{title}|{artist}" and confirmed == data


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=2.5) as resp:
        data = resp.read()
    return data if len(data) > 1024 else b""


def _load_extras_from_disk(track_key: str) -> tuple[str, list[bytes]] | None:
    """Carrega metadados de álbum e capas secundárias da pilha diretamente do disco, atualizando recência."""
    try:
        cache_dir = _get_disk_cache_dir()
        h = _track_hash(track_key)
        meta_path = os.path.join(cache_dir, f"ext_{h}.json")
        if not os.path.exists(meta_path):
            return None
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        album_name = meta.get("album", "")
        count = int(meta.get("count", 0))
        extras: list[bytes] = []
        img_paths: list[str] = []
        for i in range(count):
            img_path = os.path.join(cache_dir, f"ext_{h}_{i}.img")
            if os.path.exists(img_path):
                with open(img_path, "rb") as img_f:
                    b = img_f.read()
                    if len(b) > 512:
                        extras.append(b)
                        img_paths.append(img_path)
        if album_name or extras:
            _touch_file(meta_path)
            for p in img_paths:
                _touch_file(p)
            return (album_name, extras)
    except Exception:
        pass
    return None


def _save_extras_to_disk(track_key: str, album_name: str, extras: list[bytes]):
    """Salva o nome do álbum e as capas secundárias da pilha em disco de forma atômica."""
    try:
        cache_dir = _get_disk_cache_dir()
        h = _track_hash(track_key)
        saved_count = 0
        for i, b in enumerate(extras[:2]):
            if b and len(b) > 512:
                img_path = os.path.join(cache_dir, f"ext_{h}_{i}.img")
                _atomic_write_bytes(img_path, b)
                saved_count += 1
        meta_path = os.path.join(cache_dir, f"ext_{h}.json")
        meta_bytes = json.dumps({"album": album_name, "count": saved_count}, ensure_ascii=False).encode("utf-8")
        _atomic_write_bytes(meta_path, meta_bytes)
        _maybe_prune_disk_cache()
    except Exception:
        pass


def is_browser_logo_thumbnail(thumb_bytes: bytes) -> bool:
    """Detecta se o thumbnail enviado pelo Windows é o logotipo do navegador."""
    if not thumb_bytes:
        return False
    img = QImage.fromData(thumb_bytes)
    if img.isNull() or img.width() < 24 or img.height() < 24:
        return False

    b_cnt, r_cnt, g_cnt, y_cnt = 0, 0, 0, 0
    step = max(1, img.width() // 40)
    samples = 0
    for y in range(0, img.height(), step):
        for x in range(0, img.width(), step):
            samples += 1
            c = img.pixelColor(x, y)
            r, g, b = c.red(), c.green(), c.blue()
            if b > 160 and r < 100 and g < 170:
                b_cnt += 1
            elif r > 170 and g < 90 and b < 90:
                r_cnt += 1
            elif g > 130 and r < 80 and b < 110:
                g_cnt += 1
            elif r > 200 and g > 170 and b < 90:
                y_cnt += 1

    if samples == 0:
        return False
    return (
        (b_cnt / samples > 0.03)
        and (r_cnt / samples > 0.04)
        and (g_cnt / samples > 0.04)
        and (y_cnt / samples > 0.04)
    )


_ARTIST_MATCH_THRESHOLD = 0.72
_TITLE_MATCH_THRESHOLD = 0.70

_VIDEO_BRACKET_RE = re.compile(
    r"[\(\[][^)\]]*(?:official|oficial|video|v[ií]deo|audio|[áa]udio|lyric|lyrics|visualizer|"
    r"clipe|ao vivo|live|hd|4k|hq|remaster(?:ed)?|explicit|mv|m/v|music video|color coded|"
    r"legendado|tradu[çc][ãa]o)[^)\]]*[\)\]]",
    re.IGNORECASE,
)
_FEAT_BRACKET_RE = re.compile(
    r"[\(\[]\s*(?:ft\.?|feat\.?|featuring|with|com|con)\b[^)\]]*[\)\]]",
    re.IGNORECASE,
)
_FEAT_TRAILING_RE = re.compile(r"\b(?:ft\.?|feat\.?|featuring)\b.*$", re.IGNORECASE)
_EDITION_BRACKET_RE = re.compile(
    r"[\(\[]\s*(?:remaster(?:ed)?|official|oficial|video|v[ií]deo|audio|[áa]udio|lyric|lyrics|"
    r"visualizer|explicit|clean|single version|album version|radio edit|deluxe|bonus track|"
    r"live|ao vivo|acoustic|ac[úu]stico|mono|stereo|hd|4k|hq)[^)\]]*[\)\]]",
    re.IGNORECASE,
)
_EDITION_DASH_RE = re.compile(
    r"\s[-–—]\s*(?:remaster(?:ed)?|live|ao vivo|single version|album version|radio edit|"
    r"acoustic|ac[úu]stico|bonus track|from\s+[\"']|\d{4}\s+remaster).*$",
    re.IGNORECASE,
)
_TRAILING_AUDIO_EXT_RE = re.compile(
    r"\.(?:" + "|".join(re.escape(e[1:]) for e in AUDIO_EXTENSIONS) + r")$",
    re.IGNORECASE,
)
# Separa colaborações em nomes de artista, inclusive as localizadas pelo player ("Chris Brown e Young Thug",
# "A y B", "A & B", "A x B", "A feat. B"). Uma só regra para a consulta e para os candidatos.
_ARTIST_SPLIT_RE = re.compile(
    r"\s*(?:[;,/&]|\s[x×]\s|\b(?:e|y|and|et|feat\.?|ft\.?|featuring)\b)\s*",
    re.IGNORECASE,
)
# Versões que ninguém pediu: candidato com um destes (e a faixa pedida sem) é descartado
_COVER_SPAM_MARKERS = ("karaoke", "instrumental", "in the style", "tribute", "lullaby", "8 bit", "ringtone")
# Variações legítimas mas não pedidas: perdem para a versão original, sem ser descartadas
_COVER_VARIANT_MARKERS = ("remix", "sped up", "slowed", "acoustic", "live")
_VARIANT_PENALTY = 0.08


def _split_artists(artist: str) -> list[str]:
    """Artistas de uma colaboração, na ordem ('Chris Brown e Young Thug' -> ['Chris Brown', 'Young Thug'])."""
    parts = [p.strip() for p in _ARTIST_SPLIT_RE.split(artist or "") if p.strip()]
    return parts or ([artist.strip()] if (artist or "").strip() else [])


def _normalize_match_text(text: str) -> str:
    """Normaliza texto para comparação determinística: NFKD sem acentos, minúsculas e pontuação solta."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    no_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    lowered = no_marks.lower()
    lowered = re.sub(r"['’`]", "", lowered)
    lowered = re.sub(r"[^\w]+", " ", lowered, flags=re.UNICODE).replace("_", " ")
    return " ".join(lowered.split())


def _strip_edition_noise(title: str) -> str:
    """Remove sufixos de edição/participação (remaster, feat., with, radio edit...) para comparar o núcleo do título."""
    s = title or ""
    s = _FEAT_BRACKET_RE.sub("", s)
    s = _EDITION_BRACKET_RE.sub("", s)
    s = _EDITION_DASH_RE.sub("", s)
    s = _FEAT_TRAILING_RE.sub("", s)
    return s.strip(" -–—|·•")


def _clean_artist_raw(artist: str) -> str:
    clean_a = (artist or "").strip()
    clean_a = re.sub(r"\s*[-–—]\s*Topic$", "", clean_a, flags=re.IGNORECASE)
    clean_a = re.sub(r"\s*VEVO$", "", clean_a, flags=re.IGNORECASE)
    clean_a = re.split(r"[;,/]", clean_a)[0].strip()
    clean_a = _FEAT_TRAILING_RE.sub("", clean_a).strip(" -–—|·•")
    if clean_a.lower() in _UNKNOWN_ARTISTS or _normalize_match_text(clean_a) in _UNKNOWN_ARTISTS:
        return ""
    return clean_a


def _clean_title_raw(title: str) -> str:
    clean_t = (title or "").strip()
    clean_t = _TRAILING_AUDIO_EXT_RE.sub("", clean_t).strip()
    clean_t = _VIDEO_BRACKET_RE.sub("", clean_t)
    clean_t = _FEAT_BRACKET_RE.sub("", clean_t)
    clean_t = _FEAT_TRAILING_RE.sub("", clean_t).strip()
    return clean_t.strip(" -–—|·•")


def _clean_metadata_for_search(title: str, artist: str) -> tuple[str, str]:
    """Limpa metadados de vídeo/YouTube para busca exata de capa oficial em HD."""
    clean_t = _clean_title_raw(title)
    clean_a = _clean_artist_raw(artist)

    if _ARTIST_TITLE_RE.search(clean_t):
        parts = re.split(r"\s[-–—]\s", clean_t, maxsplit=1)
        if len(parts) == 2:
            left = _clean_artist_raw(parts[0])
            right = _clean_title_raw(parts[1])
            if not clean_a:
                if left and right and _normalize_match_text(right) not in _NON_SEARCHABLE_TITLES:
                    clean_a = left
                    clean_t = right
            elif left and right and _artist_similarity(clean_a, [left]) >= _ARTIST_MATCH_THRESHOLD:
                # Upload oficial no formato "Artista - Faixa" onde o canal já é o próprio artista
                if _normalize_match_text(right) not in _NON_SEARCHABLE_TITLES:
                    clean_t = right

    return clean_t, clean_a


def _prepare_search_metadata(title: str, artist: str) -> tuple[str, str]:
    """
    Portão de elegibilidade antes da rede: só libera busca se houver título E artista confiáveis
    (incluindo após divisão de 'Artista - Título'). Caso contrário devolve ('', '').
    """
    clean_t, clean_a = _clean_metadata_for_search(title, artist)
    if not clean_t or _normalize_match_text(clean_t) in _NON_SEARCHABLE_TITLES:
        return "", ""
    if not clean_a or clean_a.lower() in _UNKNOWN_ARTISTS or _normalize_match_text(clean_a) in _UNKNOWN_ARTISTS:
        return "", ""
    return clean_t, clean_a


def _miss_key(scope: str, clean_title: str, clean_artist: str) -> tuple[str, str, str]:
    return (scope, _normalize_match_text(clean_title), _normalize_match_text(clean_artist))


def _is_recent_miss(scope: str, clean_title: str, clean_artist: str) -> bool:
    key = _miss_key(scope, clean_title, clean_artist)
    now = time.monotonic()
    with _CACHE_LOCK:
        ts = _NEGATIVE_LOOKUP_CACHE.get(key)
        if ts is None:
            return False
        if (now - ts) > _MISS_TTL_SECONDS:
            _NEGATIVE_LOOKUP_CACHE.pop(key, None)
            return False
        if isinstance(_NEGATIVE_LOOKUP_CACHE, OrderedDict):
            _NEGATIVE_LOOKUP_CACHE.move_to_end(key)
        return True


def _record_miss(scope: str, clean_title: str, clean_artist: str):
    key = _miss_key(scope, clean_title, clean_artist)
    _lru_set(_NEGATIVE_LOOKUP_CACHE, key, time.monotonic(), _MEM_MISS_MAX)


def _strip_leading_the(norm: str) -> str:
    parts = norm.split()
    if len(parts) >= 2 and parts[0] == "the":
        return " ".join(parts[1:])
    return norm


def _artist_pair_similarity(qa: str, ca: str) -> float:
    if not qa or not ca:
        return 0.0
    if qa == ca:
        return 1.0
    # Nomes muito curtos (<= 3 chars, ex.: "Haz", "Sia", "BTS") exigem igualdade exata
    if min(len(qa), len(ca)) <= 3:
        return 0.0
    seq = SequenceMatcher(None, qa, ca).ratio()
    qt, ct = set(qa.split()), set(ca.split())
    jaccard = len(qt & ct) / len(qt | ct) if (qt and ct) else 0.0
    return max(seq, jaccard)


def _artist_similarity(query_artist: str, candidate_artists: list[str]) -> float:
    """Melhor semelhança entre o artista pedido e os do candidato. Colaborações valem por qualquer participante,
    dos dois lados: 'Chris Brown e Young Thug' casa com um resultado creditado só a 'Chris Brown'."""
    qa = _normalize_match_text(query_artist)
    if not qa:
        return 0.0
    qa_variants = {qa, _strip_leading_the(qa)}
    for piece in _split_artists(query_artist):
        qp = _normalize_match_text(piece)
        if qp:
            qa_variants.update((qp, _strip_leading_the(qp)))
    best = 0.0
    for raw_ca in candidate_artists:
        if not raw_ca:
            continue
        pieces = [raw_ca]
        split_pieces = [p.strip() for p in _ARTIST_SPLIT_RE.split(raw_ca) if p.strip()]
        if len(split_pieces) > 1:
            pieces.extend(split_pieces)
        for piece in pieces:
            ca = _normalize_match_text(piece)
            if not ca:
                continue
            for qv in qa_variants:
                for cv in (ca, _strip_leading_the(ca)):
                    score = _artist_pair_similarity(qv, cv)
                    if score > best:
                        best = score
                        if best >= 1.0:
                            return 1.0
    return best


def _title_pair_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if min(len(a), len(b)) <= 3:
        return 0.0
    seq = SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    inter = len(ta & tb)
    f1 = (2.0 * inter) / (len(ta) + len(tb)) if (inter > 0 and ta and tb) else 0.0
    return max(seq, f1)


def _title_similarity(query_title: str, candidate_title: str) -> float:
    qt_full = _normalize_match_text(query_title)
    qt_core = _normalize_match_text(_strip_edition_noise(query_title))
    ct_full = _normalize_match_text(candidate_title)
    ct_core = _normalize_match_text(_strip_edition_noise(candidate_title))
    if not qt_full or not ct_full:
        return 0.0
    best = 0.0
    for q in {qt_full, qt_core}:
        if not q:
            continue
        for c in {ct_full, ct_core}:
            if not c:
                continue
            score = _title_pair_similarity(q, c)
            if score > best:
                best = score
                if best >= 1.0:
                    return 1.0
    return best


def _match_candidate(query_title: str, query_artist: str, cand_title: str, cand_artists: list[str]) -> float:
    """Pontua um resultado da busca (Deezer / iTunes) contra a faixa pedida; 0.0 = rejeitado.

    O único juiz de capa online. Exige correspondência independente em título E artista (um título de aba
    qualquer não ganha a capa de uma música parecida), descarta versões não pedidas (karaoke, tributo,
    "in the style of") e faz variações não pedidas (remix, ao vivo) perderem para a original."""
    if not cand_title or not cand_artists:
        return 0.0
    wanted = f" {_normalize_match_text(query_title)} {_normalize_match_text(query_artist)} "
    offered = f" {_normalize_match_text(cand_title)} {' '.join(_normalize_match_text(a) for a in cand_artists)} "
    if any(f" {m} " in offered and f" {m} " not in wanted for m in _COVER_SPAM_MARKERS):
        return 0.0
    a_score = _artist_similarity(query_artist, cand_artists)
    if a_score < _ARTIST_MATCH_THRESHOLD:
        return 0.0
    t_score = _title_similarity(query_title, cand_title)
    if t_score < _TITLE_MATCH_THRESHOLD:
        return 0.0
    penalty = sum(_VARIANT_PENALTY for m in _COVER_VARIANT_MARKERS if f" {m} " in offered and f" {m} " not in wanted)
    return max(0.0, 0.55 * t_score + 0.45 * a_score - penalty)


def _extract_deezer_artists(item: dict) -> list[str]:
    names: list[str] = []
    art = item.get("artist")
    if isinstance(art, dict):
        name = (art.get("name") or "").strip()
        if name:
            names.append(name)
    elif isinstance(art, str) and art.strip():
        names.append(art.strip())
    for contrib in item.get("contributors") or ():
        if isinstance(contrib, dict):
            cname = (contrib.get("name") or "").strip()
            if cname and cname not in names:
                names.append(cname)
    return names


def _extract_deezer_cover_url(item: dict, prefer_medium: bool = False) -> str:
    album_obj = item.get("album") or {}
    if prefer_medium:
        return (album_obj.get("cover_medium") or album_obj.get("cover_big") or "").strip()
    return (
        album_obj.get("cover_big")
        or album_obj.get("cover_medium")
        or album_obj.get("cover_xl")
        or ""
    ).strip()


def _select_best_deezer_item(items: list[dict], clean_title: str, clean_artist: str) -> dict | None:
    best_item = None
    best_score = 0.0
    for item in items or ():
        if not isinstance(item, dict):
            continue
        if not _extract_deezer_cover_url(item):
            continue
        cand_title = (item.get("title") or item.get("title_short") or "").strip()
        cand_artists = _extract_deezer_artists(item)
        score = _match_candidate(clean_title, clean_artist, cand_title, cand_artists)
        if score > best_score:
            best_score = score
            best_item = item
    return best_item


def _select_best_itunes_item(results: list[dict], clean_title: str, clean_artist: str) -> dict | None:
    best_item = None
    best_score = 0.0
    for item in results or ():
        if not isinstance(item, dict):
            continue
        if not (item.get("artworkUrl100") or "").strip():
            continue
        cand_title = (item.get("trackName") or item.get("collectionName") or "").strip()
        artist_name = (item.get("artistName") or "").strip()
        cand_artists = [artist_name] if artist_name else []
        score = _match_candidate(clean_title, clean_artist, cand_title, cand_artists)
        if score > best_score:
            best_score = score
            best_item = item
    return best_item


def _resolve_album(album_key: str, cover_url: str, track_key: str, tag_key: str) -> bytes:
    """Capa do álbum achado na busca: reaproveita a já guardada (sem baixar) ou baixa uma vez e guarda."""
    data = _album_cover(album_key)
    if not data:
        data = _download(cover_url)
    if data:
        store_album_cover(album_key, data, aliases=(track_key, tag_key))
        _lru_set(_HD_ART_CACHE, track_key, data, _MEM_HD_ART_MAX)
    return data


def fetch_online_album_art(title: str, artist: str, tag_key: str = "") -> bytes:
    """
    Busca automaticamente a capa oficial otimizada para o tamanho do widget (500x500 / 600x600)
    via Deezer API (cover_big) e iTunes Search API (600x600bb), validando título e artista antes
    de aceitar/gravar em cache. A capa é guardada por álbum: as outras faixas do mesmo álbum só
    fazem a busca de texto e reaproveitam a imagem já baixada.
    """
    clean_title, clean_artist = _prepare_search_metadata(title, artist)
    if not clean_title or not clean_artist:
        return b""

    track_key = f"{title}|{artist}"
    known = cached_cover(track_key, tag_key)
    if known:
        return known

    if _is_recent_miss("cover", clean_title, clean_artist):
        return b""

    if clean_artist.lower() in ("artista desconhecido", "o que vamos ouvir hoje?", "md studio"):
        clean_artist = ""

    primary_artist = _split_artists(clean_artist)[0] if clean_artist else ""
    query = f"{clean_title} {primary_artist}".strip()
    if not query:
        return b""
    had_response = False

    # 1. Deezer API (cover_big = 500x500px -> ~12x mais leve e nitidez 100% idêntica no widget)
    try:
        url = f"https://api.deezer.com/search?q={urllib.parse.quote(query)}&limit=5"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode())
            had_response = True
            best = _select_best_deezer_item(data.get("data", []), clean_title, clean_artist)
            if best:
                album_obj = best.get("album", {})
                cover_url = _extract_deezer_cover_url(best)
                if cover_url:
                    # Sem id do álbum, a própria URL da capa identifica a imagem
                    album_key = f"deezer:{album_obj.get('id') or cover_url}"
                    img_bytes = _resolve_album(album_key, cover_url, track_key, tag_key)
                    if img_bytes:
                        return img_bytes
    except Exception:
        pass

    # 2. iTunes Search API (600x600bb)
    try:
        url = f"https://itunes.apple.com/search?term={urllib.parse.quote(query)}&entity=song&limit=5"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode())
            had_response = True
            best = _select_best_itunes_item(data.get("results", []), clean_title, clean_artist)
            if best:
                art_100 = best.get("artworkUrl100", "")
                if art_100:
                    cover_url = art_100.replace("100x100bb", "600x600bb")
                    album_key = f"itunes:{best.get('collectionId') or cover_url}"
                    img_bytes = _resolve_album(album_key, cover_url, track_key, tag_key)
                    if img_bytes:
                        return img_bytes
    except Exception:
        pass

    if had_response:
        _record_miss("cover", clean_title, clean_artist)
    return b""


def _download_extra_cover(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=2.0) as c_resp:
        b_data = c_resp.read()
    return b_data if len(b_data) > 512 else b""


def fetch_stack_extras(title: str, artist: str) -> tuple[str, list[bytes]]:
    """
    Obtém o nome do álbum e até 2 capas adicionais distintas do mesmo artista/busca
    para compor a pilha visual da skin Capa Empilhada (com validação de candidato e cache LRU/disco).
    """
    clean_title, clean_artist = _prepare_search_metadata(title, artist)
    if not clean_title or not clean_artist:
        return "", []

    track_key = f"{title}|{artist}"
    cached = _lru_get(_STACK_EXTRAS_CACHE, track_key)
    if cached is not None:
        return cached

    disk_extras = _load_extras_from_disk(track_key)
    if disk_extras is not None:
        _lru_set(_STACK_EXTRAS_CACHE, track_key, disk_extras, _MEM_STACK_EXTRAS_MAX)
        return disk_extras

    if _is_recent_miss("extras", clean_title, clean_artist):
        return "", []

    query = f"{clean_title} {clean_artist}".strip()
    album_name = ""
    extra_covers: list[bytes] = []
    seen_urls: set[str] = set()
    primary_matched = False
    had_response = False

    # Se já temos capas extras cacheadas para este mesmo artista, reaproveita imediatamente
    artist_key = _normalize_match_text(clean_artist)
    cached_artist_covers = _lru_get(_ARTIST_COVERS_CACHE, artist_key) or []

    try:
        url = f"https://api.deezer.com/search?q={urllib.parse.quote(query)}&limit=8"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode())
            had_response = True
            items = data.get("data", [])
            primary = _select_best_deezer_item(items, clean_title, clean_artist)
            if primary is not None:
                primary_matched = True
                alb = primary.get("album", {})
                album_name = (alb.get("title") or "").strip()
                first_url = _extract_deezer_cover_url(primary, prefer_medium=True)
                if first_url:
                    seen_urls.add(first_url)
                if len(cached_artist_covers) >= 2:
                    extra_covers = list(cached_artist_covers[:2])
                else:
                    for item in items:
                        if item is primary or not isinstance(item, dict):
                            continue
                        if _artist_similarity(clean_artist, _extract_deezer_artists(item)) < _ARTIST_MATCH_THRESHOLD:
                            continue
                        c_url = _extract_deezer_cover_url(item, prefer_medium=True)
                        if c_url and c_url not in seen_urls:
                            seen_urls.add(c_url)
                            b_data = _download_extra_cover(c_url)
                            if b_data:
                                extra_covers.append(b_data)
                                if len(extra_covers) >= 2:
                                    break
    except Exception:
        pass

    if not primary_matched:
        if had_response:
            _record_miss("extras", clean_title, clean_artist)
        return "", []

    # Se ainda faltam capas secundárias do artista, busca pelo nome do artista (validando cada item)
    if len(extra_covers) < 2 and clean_artist:
        try:
            url = f"https://api.deezer.com/search?q={urllib.parse.quote(clean_artist)}&limit=10"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read().decode())
                for item in data.get("data", []):
                    if not isinstance(item, dict):
                        continue
                    if _artist_similarity(clean_artist, _extract_deezer_artists(item)) < _ARTIST_MATCH_THRESHOLD:
                        continue
                    c_url = _extract_deezer_cover_url(item, prefer_medium=True)
                    if c_url and c_url not in seen_urls:
                        seen_urls.add(c_url)
                        b_data = _download_extra_cover(c_url)
                        if b_data:
                            extra_covers.append(b_data)
                            if len(extra_covers) >= 2:
                                break
        except Exception:
            pass

    if artist_key and len(extra_covers) >= 2:
        _lru_set(_ARTIST_COVERS_CACHE, artist_key, list(extra_covers[:2]), _MEM_ARTIST_COVERS_MAX)

    result = (album_name, extra_covers)
    if album_name or extra_covers:
        _lru_set(_STACK_EXTRAS_CACHE, track_key, result, _MEM_STACK_EXTRAS_MAX)
        _save_extras_to_disk(track_key, album_name, extra_covers)
    return result


def detect_provider(app_id: str, title: str, artist: str, album: str = "") -> str:
    """Identifica o provedor de streaming ativo."""
    app_lower = (app_id or "").lower()
    title_lower = (title or "").lower()

    if (
        "cinhimbnkkghhklpknlkffjgod" in app_lower
        or "youtubemusic" in app_lower
        or "youtube-music" in app_lower
        or "youtube music" in app_lower
        or "youtube music" in title_lower
        or "music.youtube" in app_lower
    ):
        return "youtube_music"

    if "spotify" in app_lower or "spotify" in title_lower:
        return "spotify"

    if "applemusic" in app_lower or "apple.music" in app_lower or "itunes" in app_lower:
        return "apple_music"

    if "deezer" in app_lower:
        return "deezer"

    if "tidal" in app_lower:
        return "tidal"

    if "amazonmusic" in app_lower or "amazon music" in app_lower:
        return "amazon_music"

    if "soundcloud" in app_lower or "soundcloud" in title_lower:
        return "soundcloud"

    return "generic"


# --- Diagnóstico da detecção (só com AIMEDGET_MEDIA_DIAG=1) ------------------------------------------------------
# Registra o que cada sessão de mídia do Windows manda (app id, título, artista, álbum, tipo, capa) e como o
# classificador a tratou, para decidir as regras do filtro com dados reais. Desligado por padrão: não custa nada.
_DIAG_ENABLED = os.environ.get("AIMEDGET_MEDIA_DIAG", "").strip() in ("1", "true", "yes")
_DIAG_MAX_BYTES = 2_000_000
_diag_last: dict[str, tuple] = {}


def _diag_path() -> str:
    return os.path.join(get_app_data_dir(), "media_diagnostic.jsonl")


def _diag_record(session, props, info, thumb_bytes: bytes, result: tuple):
    """Acrescenta uma linha JSON por MUDANÇA de estado de cada sessão (sem repetir a cada ciclo)."""
    if not _DIAG_ENABLED or not session:
        return
    try:
        def safe(getter, default=None):
            try:
                value = getter()
                return default if value is None else value
            except Exception:
                return default

        ptype = safe(lambda: info.playback_type)
        ptype = getattr(ptype, "name", ptype)
        aspect = None
        if thumb_bytes:
            img = QImage.fromData(thumb_bytes)
            if not img.isNull() and img.height() > 0:
                aspect = round(img.width() / img.height(), 3)
        app_id = (safe(lambda: session.source_app_user_model_id, "") or "")
        record = {
            "app_id": app_id,
            "is_browser": is_browser_app_id(app_id.lower()),
            "title": safe(lambda: props.title, ""),
            "artist": safe(lambda: props.artist, ""),
            "album": safe(lambda: props.album_title, ""),
            "album_artist": safe(lambda: props.album_artist, ""),
            "subtitle": safe(lambda: props.subtitle, ""),
            "track_number": safe(lambda: props.track_number, 0),
            "album_track_count": safe(lambda: props.album_track_count, 0),
            "playback_type": str(ptype) if ptype is not None else None,
            "status": _status_name(info) if info else "",
            "thumb_bytes": len(thumb_bytes or b""),
            "thumb_aspect": aspect,
            "is_music": result[0],
            "provider": result[1],
            "score": result[2],
            "auto_open": result[3] if len(result) > 3 else None,
        }
        sig = tuple(record[k] for k in ("title", "artist", "album", "playback_type", "status", "is_music", "provider", "score"))
        if _diag_last.get(app_id) == sig:
            return
        _diag_last[app_id] = sig
        record["time"] = datetime.datetime.now().isoformat(timespec="seconds")
        path = _diag_path()
        if os.path.exists(path) and os.path.getsize(path) > _DIAG_MAX_BYTES:
            os.remove(path)   # arquivo de diagnóstico: recomeça em vez de crescer sem limite
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass   # diagnóstico nunca pode derrubar a detecção


def _status_name(info) -> str:
    """Status de reprodução da sessão como texto estável para a lógica de seleção."""
    st = getattr(info, "playback_status", None)
    if st is None:
        return "other"
    if st == PlaybackStatus.PLAYING:
        return "playing"
    if st == getattr(PlaybackStatus, "CHANGING", object()):
        return "changing"
    if st == getattr(PlaybackStatus, "PAUSED", object()):
        return "paused"
    return "other"


def transport_caps_of(info) -> tuple[bool, bool]:
    """(aleatório, repetir) que o player aceita mudar; (True, True) quando o Windows não informa."""
    controls = getattr(info, "controls", None)
    if controls is None:
        return True, True
    try:
        shuffle = getattr(controls, "is_shuffle_enabled", None)
        repeat = getattr(controls, "is_repeat_enabled", None)
    except Exception:
        return True, True
    return (True if shuffle is None else bool(shuffle)), (True if repeat is None else bool(repeat))


class WindowsMediaWorker(QObject):
    """
    Worker em background que conversa com a API nativa do Windows (GSMTC):
    - Detecta Spotify, Chrome, Edge, YouTube Music, Apple Music, etc.
    - Sincroniza títulos, artistas, timeline e status de reprodução.
    - Atualiza instantaneamente a capa em Ultra-HD (1000x1000) com cache em memória.
    """
    media_updated = Signal(str, str, bool, float, float, bytes, str)
    # Modo de repetição real do player, na semântica da interface (0/1/2); -1 = não informado
    repeat_state_changed = Signal(int)
    # O player aceita mudar aleatório / repetir? (navegadores costumam não aceitar: o botão sumiria sem efeito)
    transport_caps_changed = Signal(bool, bool)

    def __init__(self):
        super().__init__()
        self._running = True
        self._cmd_queue = []
        self._last_track_key = ""
        self._cached_thumb = b""
        self._last_gsmtc_raw = b""
        self._cand_thumb_cache: dict[str, tuple[tuple[str, str], bytes]] = {}
        self._prev_track_gsmtc_raw = b""
        self._track_changed_at = 0.0
        self._last_tl_sig: tuple | None = None    # último dado de posição recebido (ver resolve_track_timeline)
        self._stale_tl_sig: tuple | None = None   # dado da faixa anterior que ainda não foi substituído
        self._hd_cover_locked = False
        self._fetching_hd_for_key = ""
        self._no_session_since = 0.0
        # AUMID (minúsculo) do app que originou a mídia atual; usado para o volume por aplicativo
        self.current_source_app_id = ""
        # A sessão exibida pode abrir o widget sozinha? (False = nível C: aparece, mas só se o usuário abrir.)
        self.current_auto_open_ok = True
        # Estabilidade da escolha de sessão (ver session_selection.py)
        self._sticky_key: str | None = None
        self._sticky_ok_at = 0.0
        self._last_repeat_ui = -2
        self.last_transport_caps = (True, True)   # (aleatório, repetir) que o player atual aceita

        # Último estado emitido para repasse imediato quando a capa HD chegar
        self._last_title = ""
        self._last_artist = ""
        self._last_is_playing = False
        self._last_pos = 0.0
        self._last_dur = 0.0
        self._last_provider = "generic"

        self._thread = threading.Thread(target=self._thread_main, daemon=True)
        self._thread.start()

    def send_command(self, action: str, value=None):
        self._cmd_queue.append((action, value))

    def stop(self, timeout: float = 3.0):
        """Sinaliza o fim e aguarda a thread (com limite) para não destruir WinRT/Qt em uso."""
        self._running = False
        t = getattr(self, "_thread", None)
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout)

    def _thread_main(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._async_loop())
        finally:
            try:
                loop.close()
            except Exception:
                pass

    @staticmethod
    def _compute_real_position(tl, is_playing: bool) -> tuple[float, float]:
        start_sec = tl.start_time.total_seconds()
        end_sec = tl.end_time.total_seconds()
        dur = max(0.0, end_sec - start_sec)
        raw_pos = max(0.0, tl.position.total_seconds() - start_sec)

        pos = raw_pos
        last_upd = getattr(tl, "last_updated_time", None)
        if is_playing and last_upd is not None and getattr(last_upd, "year", 0) >= 2020:
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            elapsed = (now_utc - last_upd).total_seconds()
            if 0.0 <= elapsed <= max(dur + 10.0, 7200.0):
                pos = raw_pos + elapsed

        if dur > 0.0:
            pos = max(0.0, min(dur, pos))
        return pos, dur

    @staticmethod
    async def _read_gsmtc_thumbnail(props) -> bytes:
        if not props or not props.thumbnail:
            return b""
        try:
            stream = await props.thumbnail.open_read_async()
            size = stream.size
            if size > 0:
                buf = Buffer(size)
                await stream.read_async(buf, size, InputStreamOptions.NONE)
                reader = DataReader.from_buffer(buf)
                raw = bytearray(size)
                reader.read_bytes(raw)
                return bytes(raw)
        except Exception:
            pass
        return b""

    async def _candidate_thumbnail(self, key: str, props) -> bytes:
        """
        Thumbnail de uma sessão candidata de navegador (a classificação não usa a capa: serve ao diagnóstico e a
        pré-carrega para a sessão escolhida). Nos demais players devolve b"" (a capa da sessão escolhida é lida mais
        adiante, e só se ainda não estiver travada em cache).
        Em navegadores, a leitura (cara) é reaproveitada enquanto a faixa não muda.
        """
        if not is_browser_app_id(key):
            return b""
        track = (
            (getattr(props, "title", "") or "").strip(),
            (getattr(props, "artist", "") or "").strip(),
        )
        cached = self._cand_thumb_cache.get(key)
        if cached and cached[0] == track:
            return cached[1]
        raw = await self._read_gsmtc_thumbnail(props)
        if raw:  # vazio = a capa pode ainda não ter chegado; tenta de novo no próximo ciclo
            self._cand_thumb_cache[key] = (track, raw)
        else:
            self._cand_thumb_cache.pop(key, None)
        return raw

    @staticmethod
    def _is_low_res_or_cropped(thumb_bytes: bytes) -> bool:
        """
        Verifica se a imagem é menor que 280px (ex: ícone pequeno) ou se possui formato 16:9 de vídeo.
        Capas quadradas nativas do Spotify/Apple Music/Deezer (>= 300x300) já são aceitas sem busca extra!
        """
        if not thumb_bytes:
            return True
        img = QImage.fromData(thumb_bytes)
        if img.isNull():
            return True
        w, h = img.width(), img.height()
        if w < 280 or h < 280:
            return True
        aspect = w / max(1, h)
        if aspect > 1.15 or aspect < 0.85:
            return True
        return False

    @staticmethod
    def _is_video_frame(thumb_bytes: bytes) -> bool:
        """Imagem retangular (ex.: miniatura 16:9 de vídeo do YouTube), em vez de capa quadrada de álbum."""
        img = QImage.fromData(thumb_bytes) if thumb_bytes else QImage()
        if img.isNull() or img.height() <= 0:
            return False
        aspect = img.width() / img.height()
        return aspect > 1.25 or aspect < 0.8

    def _classify_session(
        self,
        session,
        props,
        info,
    ) -> tuple[bool, str, int, bool]:
        """
        Classifica a sessão em: (é_música, provedor, pontuação_de_prioridade, abre_sozinho).

        `é_música` False = rejeitada (nunca aparece). `abre_sozinho` decide só a ABERTURA AUTOMÁTICA do widget:
        sessões ambíguas (True, ..., False) ainda aparecem se o usuário abrir o widget, mas não o abrem sozinhas.

        Níveis:
        - A (abre sozinho): players de streaming e locais conhecidos, PWAs de música conhecidos, arquivos de áudio.
        - B (abre sozinho): navegador com sinal forte de música (álbum preenchido ou canal "- Topic") e arquivo
          local sem tags mas com título "Artista - Título".
        - C (não abre sozinho): o resto que vem de navegador/app instalado desconhecido (Work Adventure, Kick, Twitch,
          vídeos, SoundCloud na aba) e arquivo local sem nenhuma pista de música.

        A capa quadrada NÃO é sinal: Kick, Twitch, Spotify Web e YouTube Music mandam todos capa 1:1 (medido).
        """
        if not session or not props:
            return False, "generic", -1, False

        app_id = (session.source_app_user_model_id or "").lower()
        title = (getattr(props, "title", "") or "").strip()
        artist = (getattr(props, "artist", "") or "").strip()
        album = (getattr(props, "album_title", "") or "").strip()
        track_no = getattr(props, "track_number", 0) or 0
        is_playing = (info.playback_status == PlaybackStatus.PLAYING) if info else False
        play_bonus = 20 if is_playing else 0

        if not title or title.lower() in ("sem título", "nenhuma mídia ativa"):
            return False, "generic", -1, False

        has_tags = bool(artist or album or track_no > 0)
        looks_like_song = bool(_ARTIST_TITLE_RE.search(title))   # "Artista - Título"

        # 1. PWA dedicado de música conhecido (YouTube Music, ...). Um app instalado DESCONHECIDO (outro
        #    `Chrome._crx_<id>`, como o Work Adventure) não entra aqui: cai no nível C mais abaixo.
        if any(p in app_id for p in MUSIC_PWA_IDS) or "youtube music" in title.lower():
            return True, detect_provider(app_id, title, artist, album), 80 + play_bonus, True

        # 2. Players de streaming conhecidos (Spotify, Apple Music, Deezer, Tidal, etc.)
        streaming_players = (
            "spotify", "applemusic", "apple.music", "itunes", "deezer",
            "tidal", "amazonmusic", "amazon music", "qobuz"
        )
        if any(p in app_id for p in streaming_players):
            return True, detect_provider(app_id, title, artist, album), 90 + play_bonus, True

        # 3. Players locais de áudio do Windows (Groove, Media Player, Foobar, AIMP, MusicBee, Winamp...)
        #    O Media Player também toca VÍDEO e manda o mesmo tipo de dado (só título): sem tags e sem cara de
        #    "Artista - Título", não dá para saber se é música, então não abre sozinho.
        local_music_apps = (
            "microsoft.zunemusic", "microsoft.media.player", "windows.media.player", "wmplayer",
            "foobar2000", "aimp", "musicbee", "winamp", "dopamine", "clementine", "strawberry",
            "audacious", "mediamonkey", "resonic"
        )
        if any(p in app_id for p in local_music_apps):
            if has_tags or _AUDIO_EXT_RE.search(title):
                return True, "local", 85 + play_bonus, True
            if looks_like_song:
                return True, "local", 75 + play_bonus, True
            return True, "local", 45 + play_bonus, False

        # 4. Players multimídia mistos (VLC, PotPlayer, MPC)
        video_audio_players = ("vlc", "potplayer", "mpc-hc", "mpc-be")
        if any(p in app_id for p in video_audio_players):
            if _AUDIO_EXT_RE.search(title) or has_tags:
                return True, "local", 85 + play_bonus, True
            if title.lower().endswith((".mp4", ".mkv", ".avi", ".mov", ".wmv")):
                return False, "video_file", -1, False
            if looks_like_song:
                return True, "local", 70 + play_bonus, True
            return True, "local", 45 + play_bonus, False

        # 5. Arquivo com extensão de áudio explícita no título, em qualquer outro app
        if _AUDIO_EXT_RE.search(title):
            return True, "local", 85 + play_bonus, True

        # 6. Navegadores Web (Chrome, Edge, Firefox, Brave, Opera, etc.)
        if is_browser_app_id(app_id):
            # 6a. Descarte imediato: gameplay, react, vlog, podcast...
            if NON_MUSIC_PATTERNS.search(title):
                return False, "browser_video_rejected", -1, False

            # 6b. Artista é o próprio navegador e o título não tem o formato "Artista - Título"
            if artist.lower() in ("youtube", "google chrome", "chrome", "microsoft edge", "firefox", "navegador") and not looks_like_song:
                return False, "browser_video_rejected", -1, False

            # 6c. Canal oficial de música do YouTube (termina com "- Topic")
            if artist.endswith("- Topic"):
                return True, "youtube_music", 65 + play_bonus, True

            # 6d. Álbum preenchido: só players de música mandam isso (Spotify Web). Vídeo, live e rede social não.
            if album:
                return True, detect_provider(app_id, title, artist, album), 75 + play_bonus, True

            # 6e. Nível C: o navegador só informa título e canal, e nada separa de forma confiável um vídeo de
            #     música de Work Adventure, Kick, Twitch ou X. Aparece se o usuário abrir o widget, mas não abre
            #     sozinho. A capa é resolvida à parte (busca online; sem achar, a capa padrão, nunca o quadro).
            return True, "generic", 40 + play_bonus, False

        # Não é navegador nem player conhecido: só com tags completas de álbum e artista, e sem abrir sozinho.
        if album and artist and artist.lower() not in ("artista desconhecido", "youtube"):
            return True, "generic", 40 + play_bonus, False

        return False, "unknown", -1, False

    def _publish_repeat_state(self, info):
        """Informa a UI do modo de repetição REAL do player (ela não adivinha mais por contagem)."""
        try:
            ui_mode = gsmtc_to_ui(getattr(info, "auto_repeat_mode", None))
        except Exception:
            ui_mode = -1
        if ui_mode != self._last_repeat_ui:
            self._last_repeat_ui = ui_mode
            self.repeat_state_changed.emit(ui_mode)
        self._publish_transport_caps(info)

    def _publish_transport_caps(self, info):
        """
        Diz à UI se o player aceita aleatório e repetir (GSMTC `controls.is_shuffle_enabled/is_repeat_enabled`). O
        YouTube Music no navegador, por exemplo, não aceita: os botões somem em vez de ficarem lá sem fazer nada. Sem
        a informação (API sem `controls`), mantém os botões.
        """
        caps = transport_caps_of(info)
        if caps != self.last_transport_caps:
            self.last_transport_caps = caps
            self.transport_caps_changed.emit(*caps)

    def _trigger_hd_fetch_async(self, track_key: str, title: str, artist: str, tag_key: str = ""):
        """Busca a capa oficial otimizada (500x500 / 600x600) em background e emite o sinal no instante em que chega."""
        if self._fetching_hd_for_key == track_key:
            return
        clean_t, clean_a = _prepare_search_metadata(title, artist)
        if not clean_t or not clean_a:
            return
        self._fetching_hd_for_key = track_key

        def _worker():
            hd_bytes = fetch_online_album_art(title, artist, tag_key)
            if not hd_bytes and _ARTIST_TITLE_RE.search(title):
                # Vídeo de terceiros: o "artista" é o canal e o título vem como "Obra - Faixa"; tenta pelas partes
                parts = re.split(r"\s[-–—]\s", title, maxsplit=1)
                if len(parts) == 2 and parts[0].strip() and parts[1].strip():
                    hd_bytes = fetch_online_album_art(parts[1].strip(), parts[0].strip())
            if hd_bytes and self._last_track_key == track_key and not self._hd_cover_locked:
                _lru_set(_HD_ART_CACHE, track_key, hd_bytes, _MEM_HD_ART_MAX)
                self._cached_thumb = hd_bytes
                self._hd_cover_locked = True
                confirm_cover(track_key, hd_bytes)
                print(f"[MediaWorker] Capa otimizada aplicada para: '{title}' ({len(hd_bytes)} bytes)")
                # Emite imediatamente para a UI atualizar sem esperar o próximo ciclo de loop
                self.media_updated.emit(
                    self._last_title or title,
                    self._last_artist or artist,
                    self._last_is_playing,
                    self._last_pos,
                    self._last_dur,
                    hd_bytes,
                    self._last_provider,
                )

        threading.Thread(target=_worker, daemon=True).start()

    async def _async_loop(self):
        mgr = None
        try:
            mgr = await SessionManager.request_async()
        except Exception:
            pass

        while self._running:
            try:
                if mgr is None:
                    mgr = await SessionManager.request_async()

                # Seleção Inteligente da melhor sessão de música ativa
                best_session = None
                best_props = None
                best_info = None
                best_provider = "generic"
                best_score = -1
                best_raw_thumb = b""

                sessions = []
                if mgr:
                    try:
                        sessions = list(mgr.get_sessions())
                    except Exception:
                        sessions = []

                now_sel = time.monotonic()
                candidates: list[SessionCandidate] = []
                for s in sessions:
                    key = ""
                    try:
                        key = (s.source_app_user_model_id or "").lower()
                        s_props = await s.try_get_media_properties_async()
                        s_info = s.get_playback_info()
                        s_thumb = await self._candidate_thumbnail(key, s_props)
                        is_m, p_name, score, auto_ok = self._classify_session(s, s_props, s_info)
                        _diag_record(s, s_props, s_info, s_thumb, (is_m, p_name, score, auto_ok))
                        candidates.append(
                            SessionCandidate(
                                key=key,
                                is_music=is_m,
                                score=score,
                                status=_status_name(s_info),
                                payload=(s, s_props, s_info, p_name, s_thumb, auto_ok),
                            )
                        )
                    except Exception:
                        if key:  # falha momentânea: a sessão continua existindo para a lógica de estabilidade
                            candidates.append(SessionCandidate(key=key, is_music=False, score=-1, status="other"))
                        continue

                if self._sticky_key and any(c.key == self._sticky_key and c.is_music for c in candidates):
                    self._sticky_ok_at = now_sel
                chosen, hold = pick_session(candidates, self._sticky_key, self._sticky_ok_at, now_sel)
                if chosen is not None and chosen.payload is not None:
                    best_session, best_props, best_info, best_provider, best_raw_thumb, best_auto_ok = chosen.payload
                    best_score = chosen.score
                    self.current_auto_open_ok = best_auto_ok
                    self._sticky_key = chosen.key
                    self._sticky_ok_at = now_sel
                elif not hold:
                    self._sticky_key = None

                session = best_session
                if session is not None:
                    try:
                        self.current_source_app_id = (session.source_app_user_model_id or "").lower()
                    except Exception:
                        pass
                had_command = False
                while self._cmd_queue:
                    action, val = self._cmd_queue.pop(0)
                    cmd_target = session or (mgr.get_current_session() if mgr else None)
                    if cmd_target:
                        try:
                            if action == "play":
                                await cmd_target.try_play_async()
                            elif action == "pause":
                                await cmd_target.try_pause_async()
                            elif action == "toggle":
                                await cmd_target.try_toggle_play_pause_async()
                            elif action == "next":
                                await cmd_target.try_skip_next_async()
                            elif action == "prev":
                                await cmd_target.try_skip_previous_async()
                                if val == "force_double":
                                    await asyncio.sleep(0.09)
                                    await cmd_target.try_skip_previous_async()
                            elif action == "seek" and val is not None:
                                ticks = int(float(val) * 10_000_000)
                                await cmd_target.try_change_playback_position_async(ticks)
                            elif action == "shuffle" and val is not None:
                                await cmd_target.try_change_shuffle_active_async(bool(val))
                            elif action == "repeat" and val is not None:
                                await cmd_target.try_change_auto_repeat_mode_async(ui_to_gsmtc(int(val)))
                            had_command = True
                        except Exception:
                            pass

                if had_command:
                    await asyncio.sleep(0.10)

                if session and best_props and best_info:
                    self._no_session_since = 0.0
                    props = best_props
                    info = best_info
                    is_playing = (info.playback_status == PlaybackStatus.PLAYING)
                    self._publish_repeat_state(info)

                    title = (props.title or "Sem Título").strip()
                    artist = (props.artist or "Artista Desconhecido").strip()

                    tl = session.get_timeline_properties()
                    pos, dur = self._compute_real_position(tl, is_playing)

                    now_mono = time.monotonic()
                    track_key = f"{title}|{artist}"
                    tag_key = album_tag_key(
                        getattr(props, "album_title", "") or "", getattr(props, "album_artist", "") or "", artist
                    )

                    # 1. Mudança de faixa detectada na playlist
                    if track_key != self._last_track_key:
                        self._prev_track_gsmtc_raw = self._last_gsmtc_raw
                        self._last_track_key = track_key
                        self._last_gsmtc_raw = b""
                        self._track_changed_at = now_mono
                        # O dado de posição que vinha antes da troca: se ele continuar chegando, é da faixa anterior
                        self._stale_tl_sig = self._last_tl_sig

                        # 1a. Capa já conhecida da faixa ou do álbum dela (memória/disco, 0ms, zero piscadas!)
                        known = cached_cover(track_key, tag_key)
                        if known:
                            self._cached_thumb = known
                            self._hd_cover_locked = True
                            confirm_cover(track_key, known)
                        else:
                            # Sessões sem artista confiável (ex.: aba do X sem artista) não herdam a capa anterior
                            if not tag_key and not _is_track_key_eligible(track_key):
                                self._cached_thumb = b""
                            # Retém suavemente a capa atual na tela até que a nova (GSMTC ou online) esteja pronta
                            self._hd_cover_locked = False

                    # 2. Monitora o GSMTC para usar a capa nativa do player imediatamente se for quadrada/nítida
                    if not self._hd_cover_locked:
                        raw_gsmtc = best_raw_thumb or await self._read_gsmtc_thumbnail(props)
                        if raw_gsmtc and raw_gsmtc != self._last_gsmtc_raw:
                            is_stale_from_prev = (
                                bool(self._prev_track_gsmtc_raw)
                                and raw_gsmtc == self._prev_track_gsmtc_raw
                                and (now_mono - self._track_changed_at) < 3.5
                            )
                            if not is_stale_from_prev and not is_browser_logo_thumbnail(raw_gsmtc):
                                self._last_gsmtc_raw = raw_gsmtc
                                # Quadro de vídeo (widescreen) não serve de capa: fica a capa padrão até a busca online
                                # achar a oficial. Ícones pequenos e quadrados continuam valendo como capa provisória.
                                self._cached_thumb = b"" if self._is_video_frame(raw_gsmtc) else raw_gsmtc
                                if self._is_low_res_or_cropped(raw_gsmtc):
                                    self._trigger_hd_fetch_async(track_key, title, artist, tag_key)
                                else:
                                    # Capa nativa já é quadrada e de boa resolução: trava e salva no cache para evitar 2ª atualização!
                                    self._hd_cover_locked = True
                                    confirm_cover(track_key, raw_gsmtc)
                                    if tag_key and not is_web_source(self.current_source_app_id):
                                        # Com álbum informado, guarda uma vez para todas as faixas dele. Navegador
                                        # fica de fora: a "capa" dele pode ser um quadro do clipe espremido no quadrado
                                        _lru_set(_HD_ART_CACHE, track_key, raw_gsmtc, _MEM_HD_ART_MAX)
                                        store_album_cover(tag_key, raw_gsmtc, aliases=(track_key,))
                                    elif _is_track_key_eligible(track_key):
                                        _lru_set(_HD_ART_CACHE, track_key, raw_gsmtc, _MEM_HD_ART_MAX)
                                        _save_cover_to_disk(track_key, raw_gsmtc)
                        if not self._hd_cover_locked:
                            self._trigger_hd_fetch_async(track_key, title, artist, tag_key)

                    # Posição/duração ainda da faixa anterior (Firefox): segura em "desconhecida" até chegar a nova
                    tl_sig = timeline_signature(tl)
                    pos, dur, self._stale_tl_sig = resolve_track_timeline(tl_sig, self._stale_tl_sig, pos, dur)
                    self._last_tl_sig = tl_sig

                    provider = best_provider

                    self._last_title = title
                    self._last_artist = artist
                    self._last_is_playing = is_playing
                    self._last_pos = pos
                    self._last_dur = dur
                    self._last_provider = provider

                    self.media_updated.emit(title, artist, is_playing, pos, dur, self._cached_thumb, provider)
                elif hold:
                    # Troca de faixa em curso na sessão atual: mantém o estado exibido, sem contar como ausência
                    self._no_session_since = 0.0
                else:
                    # Debounce / Histerese: ao pular de faixa ou quando um vídeo não-musical estiver tocando no navegador,
                    # mantém o estado anterior e só emite 'Nenhuma mídia ativa' se a ausência de música durar mais de 2.0 segundos!
                    now_mono = time.monotonic()
                    if self._no_session_since == 0.0:
                        self._no_session_since = now_mono

                    if (now_mono - self._no_session_since) > 2.0:
                        self.media_updated.emit("Nenhuma mídia ativa", "O que vamos ouvir hoje?", False, 0.0, 0.0, b"", "generic")

            except Exception:
                pass

            await asyncio.sleep(0.35)
