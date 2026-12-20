"""
Backend isolado de compressão da Bandeja de Arquivos (File Tray Widget).

- 100% biblioteca padrão do Python (`zipfile`, `tarfile`), zero dependências extras no build.
- Execução assíncrona em `QThread` com progresso contínuo por blocos e cancelamento imediato.
- Salva sempre em pasta gerenciada (`%LOCALAPPDATA%/Aimedget/tray_archives/`), nunca tocando nos
  arquivos originais do usuário.
- Desambigua nomes duplicados vindos de diretórios diferentes, preserva estrutura de subpastas,
  sanitiza nomes inválidos no Windows e faz limpeza segura tolerante a arquivos em uso.
"""

from __future__ import annotations

import datetime
import io
import os
import re
import tarfile
import threading
import zipfile
from typing import Callable, Iterable, Optional

from PySide6.QtCore import QThread, Signal

from app.core.paths import get_app_data_dir

ARCHIVE_FORMAT_ZIP = "zip"
ARCHIVE_FORMAT_TAR_GZ = "tar.gz"
SUPPORTED_ARCHIVE_FORMATS: tuple[str, ...] = (ARCHIVE_FORMAT_ZIP, ARCHIVE_FORMAT_TAR_GZ)

ARCHIVE_EXTENSIONS: dict[str, str] = {
    ARCHIVE_FORMAT_ZIP: ".zip",
    ARCHIVE_FORMAT_TAR_GZ: ".tar.gz",
}

ARCHIVE_LABELS: dict[str, str] = {
    ARCHIVE_FORMAT_ZIP: "ZIP",
    ARCHIVE_FORMAT_TAR_GZ: "TAR.GZ",
}

# Formatos já comprimidos: entram em ZIP com ZIP_STORED (5x-10x mais rápido, mesmo tamanho final)
_ALREADY_COMPRESSED_EXTS: frozenset[str] = frozenset({
    ".zip", ".7z", ".rar", ".gz", ".tgz", ".xz", ".bz2", ".zst",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".avif",
    ".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v",
    ".mp3", ".aac", ".ogg", ".opus", ".flac", ".m4a",
    ".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp",
    ".epub", ".apk", ".jar", ".whl",
})

_INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_MULTI_SPACE_RE = re.compile(r"\s+")
_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})

_CHUNK_BYTES = 256 * 1024


class ArchiveCancelledError(Exception):
    """Cancelamento solicitado pelo usuário durante a compressão."""


def get_archive_dir() -> str:
    """Diretório gerenciado pelo Aimedget para arquivos compactados pela bandeja."""
    return os.path.join(get_app_data_dir(), "tray_archives")


def is_managed_archive_path(path: str, archive_dir: Optional[str] = None) -> bool:
    """Confere estritamente se `path` é um arquivo dentro da pasta gerenciada `tray_archives`."""
    if not path:
        return False
    base = os.path.abspath(archive_dir or get_archive_dir())
    target = os.path.abspath(str(path))
    try:
        common = os.path.commonpath([os.path.normcase(base), os.path.normcase(target)])
    except ValueError:
        return False
    return common == os.path.normcase(base) and os.path.normcase(target) != os.path.normcase(base)


def safe_delete_managed_archive(path: str, archive_dir: Optional[str] = None) -> bool:
    """
    Exclui `path` SOMENTE se estiver dentro da pasta gerenciada `tray_archives`.
    Tolerante a `PermissionError`/`OSError` (ex.: navegador ainda fazendo upload após arraste).
    Retorna True se foi removido ou não existia; False se fora da pasta gerenciada ou bloqueado.
    """
    if not is_managed_archive_path(path, archive_dir=archive_dir):
        return False
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def cleanup_orphan_archives(keep_paths: Iterable[str], archive_dir: Optional[str] = None) -> int:
    """
    Remove arquivos órfãos da pasta `tray_archives` que não fazem mais parte dos itens mantidos
    na bandeja (chamado na inicialização). Ignora arquivos bloqueados sem falhar.
    """
    base = os.path.abspath(archive_dir or get_archive_dir())
    if not os.path.isdir(base):
        return 0
    keep_norm = {os.path.normcase(os.path.abspath(str(p))) for p in keep_paths if p}
    removed = 0
    try:
        entries = list(os.scandir(base))
    except OSError:
        return 0
    for entry in entries:
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
        except OSError:
            continue
        full = os.path.abspath(entry.path)
        if os.path.normcase(full) in keep_norm:
            continue
        if safe_delete_managed_archive(full, archive_dir=base):
            removed += 1
    return removed


def archive_ext_for(fmt: str) -> str:
    return ARCHIVE_EXTENSIONS.get(fmt, ".zip")


def sanitize_archive_name(raw: str, fallback: str = "Arquivos") -> str:
    """Sanitiza o nome base do arquivo compactado para ser 100% válido no Windows."""
    text = str(raw or "").strip()
    # Remove sufixos redundantes caso o usuário digite ".zip" ou ".tar.gz" manualmente
    lower = text.lower()
    for suffix in (".tar.gz", ".tgz", ".zip"):
        if lower.endswith(suffix):
            text = text[: -len(suffix)].strip()
            break

    text = _INVALID_WIN_CHARS_RE.sub("_", text)
    text = _MULTI_SPACE_RE.sub(" ", text).strip(" .")
    if not text:
        text = fallback

    # Nomes reservados do Windows (CON, PRN, AUX, NUL, COM1..9, LPT1..9)
    stem_upper = text.split(".", 1)[0].upper()
    if stem_upper in _WINDOWS_RESERVED_NAMES:
        text = f"{text}_arquivo"

    if len(text) > 120:
        text = text[:120].rstrip(" .") or fallback
    return text


def suggest_archive_name(
    paths: Iterable[str],
    default_prefix: str = "Arquivos",
    now: Optional[datetime.datetime] = None,
) -> str:
    """Sugere um nome curto e intuitivo pré-selecionado para o input de nome."""
    cleaned = [os.path.normpath(str(p)).rstrip("\\/") for p in paths if str(p).strip()]
    if len(cleaned) == 1:
        base = os.path.basename(cleaned[0])
        if os.path.isdir(cleaned[0]):
            stem = base
        else:
            stem, _ext = os.path.splitext(base)
            # Para .tar.gz evita deixar ".tar" solto
            if stem.lower().endswith(".tar"):
                stem = stem[:-4]
        return sanitize_archive_name(stem or base, fallback=default_prefix)

    dt = now or datetime.datetime.now()
    return sanitize_archive_name(f"{default_prefix}_{dt.strftime('%Y-%m-%d')}", fallback=default_prefix)


def unique_output_path(dest_dir: str, base_name: str, fmt: str) -> str:
    """Retorna um caminho único em `dest_dir`, adicionando ` (2)`, ` (3)` se já existir."""
    ext = archive_ext_for(fmt)
    clean_base = sanitize_archive_name(base_name)
    candidate = os.path.join(dest_dir, f"{clean_base}{ext}")
    if not os.path.exists(candidate):
        return candidate
    idx = 2
    while True:
        candidate = os.path.join(dest_dir, f"{clean_base} ({idx}){ext}")
        if not os.path.exists(candidate):
            return candidate
        idx += 1


def _disambiguate_name(name: str, used_lower: set[str], is_dir: bool) -> str:
    """Desambigua nomes duplicados vindos de diretórios diferentes (`relatorio (2).pdf`)."""
    low = name.lower()
    if low not in used_lower:
        used_lower.add(low)
        return name
    if is_dir:
        stem, ext = name, ""
    else:
        stem, ext = os.path.splitext(name)
        if stem.lower().endswith(".tar") and ext.lower() in (".gz", ".xz", ".bz2"):
            ext = stem[-4:] + ext
            stem = stem[:-4]
    idx = 2
    while True:
        cand = f"{stem} ({idx}){ext}"
        if cand.lower() not in used_lower:
            used_lower.add(cand.lower())
            return cand
        idx += 1


def plan_archive_entries(paths: Iterable[str]) -> tuple[list[tuple[str, str, int, bool]], int]:
    """
    Monta o plano de entradas para compactação:
    Retorna `(entries, total_bytes)`, onde cada entrada é `(src_path, arcname, size_bytes, is_dir)`.
    - Preserva estrutura recursiva de pastas (sem seguir symlinks cíclicos).
    - Desambigua arquivos/pastas com mesmo nome vindos de diretórios diferentes.
    """
    entries: list[tuple[str, str, int, bool]] = []
    used_top: set[str] = set()
    total_bytes = 0

    for raw in paths:
        if not raw:
            continue
        src = os.path.normpath(str(raw))
        if not os.path.exists(src):
            continue
        base_name = os.path.basename(src.rstrip("\\/")) or "item"
        if os.path.isdir(src):
            top_dir = _disambiguate_name(base_name, used_top, is_dir=True)
            has_child = False
            for root, dirs, files in os.walk(src, followlinks=False):
                # Evita descer em symlinks de diretório
                dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
                rel_root = os.path.relpath(root, src)
                arc_root = top_dir if rel_root == "." else f"{top_dir}/{rel_root.replace(os.sep, '/')}"
                if not files and not dirs:
                    entries.append((root, arc_root, 0, True))
                    has_child = True
                for fname in files:
                    fpath = os.path.join(root, fname)
                    if os.path.islink(fpath):
                        continue
                    try:
                        sz = int(os.path.getsize(fpath))
                    except OSError:
                        continue
                    entries.append((fpath, f"{arc_root}/{fname}", max(0, sz), False))
                    total_bytes += max(0, sz)
                    has_child = True
            if not has_child:
                entries.append((src, top_dir, 0, True))
        else:
            arcname = _disambiguate_name(base_name, used_top, is_dir=False)
            try:
                sz = int(os.path.getsize(src))
            except OSError:
                sz = 0
            entries.append((src, arcname, max(0, sz), False))
            total_bytes += max(0, sz)

    return entries, total_bytes


class _CancelableProgressReader(io.RawIOBase):
    """Stream de leitura com verificação de cancelamento e callback de progresso para `tarfile`."""

    def __init__(
        self,
        raw_fp,
        cancel_event: threading.Event,
        on_bytes: Callable[[int], None],
    ):
        self._fp = raw_fp
        self._cancel = cancel_event
        self._on_bytes = on_bytes

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        if self._cancel.is_set():
            raise ArchiveCancelledError()
        chunk_size = _CHUNK_BYTES if size is None or size < 0 else min(size, _CHUNK_BYTES)
        data = self._fp.read(chunk_size)
        if data:
            self._on_bytes(len(data))
        return data


def create_archive(
    paths: Iterable[str],
    archive_name: str,
    fmt: str = ARCHIVE_FORMAT_ZIP,
    dest_dir: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[float], None]] = None,
) -> str:
    """
    Cria o arquivo compactado (`zip` ou `tar.gz`) de forma síncrona (chamar fora da UI thread).
    - Em caso de cancelamento ou erro, remove o arquivo parcial antes de propagar.
    """
    if fmt not in SUPPORTED_ARCHIVE_FORMATS:
        raise ValueError(f"Unsupported archive format: {fmt}")

    cancel = cancel_event or threading.Event()
    if cancel.is_set():
        raise ArchiveCancelledError()

    entries, total_bytes = plan_archive_entries(paths)
    if not entries:
        raise FileNotFoundError("No valid files to compress.")

    out_dir = os.path.abspath(dest_dir or get_archive_dir())
    os.makedirs(out_dir, exist_ok=True)
    out_path = unique_output_path(out_dir, archive_name, fmt)

    done_bytes = 0
    total_units = max(1, total_bytes if total_bytes > 0 else len(entries))
    last_reported = -1.0

    def report_progress(force: bool = False):
        nonlocal last_reported
        if on_progress is None:
            return
        frac = min(1.0, max(0.0, done_bytes / float(total_units)))
        if force or frac - last_reported >= 0.01 or frac >= 1.0:
            last_reported = frac
            on_progress(frac)

    def add_bytes(n: int):
        nonlocal done_bytes
        done_bytes += n
        report_progress()

    report_progress(force=True)

    try:
        if fmt == ARCHIVE_FORMAT_ZIP:
            _write_zip(out_path, entries, cancel, add_bytes, count_by_entry=(total_bytes == 0))
        else:
            _write_tar_gz(out_path, entries, cancel, add_bytes, count_by_entry=(total_bytes == 0))

        if cancel.is_set():
            raise ArchiveCancelledError()

        if on_progress is not None:
            on_progress(1.0)
        return out_path
    except BaseException:
        try:
            if os.path.exists(out_path):
                os.remove(out_path)
        except OSError:
            pass
        raise


def _write_zip(
    out_path: str,
    entries: list[tuple[str, str, int, bool]],
    cancel: threading.Event,
    add_bytes: Callable[[int], None],
    count_by_entry: bool,
):
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
        for src, arcname, _size, is_dir in entries:
            if cancel.is_set():
                raise ArchiveCancelledError()
            if is_dir:
                zinfo = zipfile.ZipInfo(arcname.rstrip("/") + "/")
                zinfo.compress_type = zipfile.ZIP_STORED
                zf.writestr(zinfo, b"")
                if count_by_entry:
                    add_bytes(1)
                continue

            _, ext = os.path.splitext(src)
            method = zipfile.ZIP_STORED if ext.lower() in _ALREADY_COMPRESSED_EXTS else zipfile.ZIP_DEFLATED
            zinfo = zipfile.ZipInfo.from_file(src, arcname=arcname)
            zinfo.compress_type = method
            with open(src, "rb") as rf, zf.open(zinfo, "w") as wf:
                while True:
                    if cancel.is_set():
                        raise ArchiveCancelledError()
                    chunk = rf.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    wf.write(chunk)
                    if not count_by_entry:
                        add_bytes(len(chunk))
            if count_by_entry:
                add_bytes(1)


def _write_tar_gz(
    out_path: str,
    entries: list[tuple[str, str, int, bool]],
    cancel: threading.Event,
    add_bytes: Callable[[int], None],
    count_by_entry: bool,
):
    with tarfile.open(out_path, "w:gz", compresslevel=6) as tf:
        for src, arcname, _size, is_dir in entries:
            if cancel.is_set():
                raise ArchiveCancelledError()
            if is_dir:
                tinfo = tf.gettarinfo(src, arcname=arcname)
                tf.addfile(tinfo)
                if count_by_entry:
                    add_bytes(1)
                continue

            tinfo = tf.gettarinfo(src, arcname=arcname)
            with open(src, "rb") as rf:
                reader = _CancelableProgressReader(
                    rf,
                    cancel,
                    on_bytes=(lambda _n: None) if count_by_entry else add_bytes,
                )
                tf.addfile(tinfo, fileobj=reader)
            if count_by_entry:
                add_bytes(1)


class ArchiveWorker(QThread):
    """Worker assíncrono que executa `create_archive` fora da UI thread."""

    progress_changed = Signal(float)
    succeeded = Signal(str, list)   # (output_path, source_keys)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        paths: list[str],
        source_keys: list[str],
        archive_name: str,
        fmt: str = ARCHIVE_FORMAT_ZIP,
        dest_dir: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._paths = list(paths)
        self._source_keys = list(source_keys)
        self._archive_name = archive_name
        self._fmt = fmt
        self._dest_dir = dest_dir
        self._cancel_event = threading.Event()

    def request_cancel(self):
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run(self):
        try:
            out_path = create_archive(
                paths=self._paths,
                archive_name=self._archive_name,
                fmt=self._fmt,
                dest_dir=self._dest_dir,
                cancel_event=self._cancel_event,
                on_progress=self.progress_changed.emit,
            )
        except ArchiveCancelledError:
            self.cancelled.emit()
            return
        except Exception as exc:
            self.failed.emit(str(exc) or exc.__class__.__name__)
            return

        if self._cancel_event.is_set():
            safe_delete_managed_archive(out_path, archive_dir=self._dest_dir)
            self.cancelled.emit()
            return

        self.succeeded.emit(out_path, list(self._source_keys))
