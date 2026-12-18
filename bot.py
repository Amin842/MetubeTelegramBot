"""Telegram bot that queues authorized video URLs in an existing MeTube."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote, urlsplit

import aiohttp
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


AUTHORIZED_CHAT_IDS: set[int] = set()
ADMIN_CHAT_ID: int | None = None
AUTHORIZED_CHATS_FILE = Path(os.getenv("AUTHORIZED_CHATS_FILE", "/app/data/authorized_chats.json"))
AUTHORIZATION_LOCK = asyncio.Lock()

POLL_INTERVAL_SECONDS = 2
PROGRESS_UPDATE_INTERVAL_SECONDS = 20
API_REQUEST_TIMEOUT_SECONDS = 30
MATCH_DISCOVERY_TIMEOUT_SECONDS = 90
DOWNLOAD_LINK_TTL_SECONDS = 24 * 60 * 60
URL_RE = re.compile(r"^https?://", re.IGNORECASE)
FORMAT_TEMP_RE = re.compile(r"\.f\d+\.[^.]+$", re.IGNORECASE)
DOWNLOAD_ROOT = Path(os.getenv("DOWNLOAD_DIR", "/downloads")).resolve()
CONVERSION_LOCK = asyncio.Lock()
CLEANUP_AFTER_DAYS = int(os.getenv("CLEANUP_AFTER_DAYS", "30"))
CLEANUP_VIDEO_EXTENSIONS = {
    ".3gp", ".avi", ".flv", ".m2ts", ".m4v", ".mkv", ".mov", ".mp4",
    ".mpeg", ".mpg", ".mts", ".ogv", ".ts", ".webm", ".wmv",
}

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
LOGGER = logging.getLogger("metube_telegram_bot")


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"A variável obrigatória {name} não foi configurada.")
    return value


def _chat_id(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value == 0:
        raise RuntimeError(f"{field_name} deve ser um ID inteiro diferente de zero.")
    return value


def _chat_id_set(value: Any, field_name: str) -> set[int]:
    if not isinstance(value, list) or not value:
        raise RuntimeError(f"{field_name} deve ser uma lista JSON não vazia de IDs numéricos.")
    return {_chat_id(chat_id, field_name) for chat_id in value}


def load_chat_authorizations() -> None:
    global ADMIN_CHAT_ID
    try:
        data = json.loads(AUTHORIZED_CHATS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError(f"Arquivo de autorização não encontrado: {AUTHORIZED_CHATS_FILE}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Não foi possível ler {AUTHORIZED_CHATS_FILE}: {exc}") from exc

    if not isinstance(data, dict):
        raise RuntimeError("O arquivo authorized_chats.json deve conter um objeto JSON.")
    authorized = _chat_id_set(data.get("authorized_chat_ids"), "authorized_chat_ids")
    admin = _chat_id(data.get("admin_chat_id"), "admin_chat_id")
    if admin not in authorized:
        raise RuntimeError("O ID do administrador deve estar em authorized_chat_ids.")

    ADMIN_CHAT_ID = admin
    AUTHORIZED_CHAT_IDS.clear()
    AUTHORIZED_CHAT_IDS.update(authorized)


def save_chat_authorizations(authorized: set[int]) -> None:
    if ADMIN_CHAT_ID is None or ADMIN_CHAT_ID not in authorized:
        raise RuntimeError("O ID do administrador deve permanecer na lista de chats autorizados.")
    AUTHORIZED_CHATS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_file = AUTHORIZED_CHATS_FILE.with_name(
        f".{AUTHORIZED_CHATS_FILE.name}.{uuid.uuid4().hex}.tmp"
    )
    contents = {
        "admin_chat_id": ADMIN_CHAT_ID,
        "authorized_chat_ids": sorted(authorized),
    }
    try:
        temp_file.write_text(json.dumps(contents, indent=2) + "\n", encoding="utf-8")
        os.replace(temp_file, AUTHORIZED_CHATS_FILE)
    finally:
        try:
            temp_file.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning("Não consegui remover o arquivo temporário de autorizações %s", temp_file)


def download_base_url() -> str:
    raw_url = required_env("PUBLIC_DOWNLOAD_BASE_URL").rstrip("/")
    try:
        parsed = urlsplit(raw_url)
    except ValueError as exc:
        raise RuntimeError("PUBLIC_DOWNLOAD_BASE_URL não é uma URL válida.") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise RuntimeError(
            "PUBLIC_DOWNLOAD_BASE_URL deve ser a URL HTTPS base do Tailscale Funnel, sem caminho ou parâmetros."
        )
    return raw_url


def download_link_secret() -> bytes:
    secret = required_env("DOWNLOAD_LINK_SECRET").encode("utf-8")
    if len(secret) < 32:
        raise RuntimeError("DOWNLOAD_LINK_SECRET deve ter pelo menos 32 bytes aleatórios.")
    return secret


def extract_video_request(text: str) -> tuple[str, str] | None:
    """Return the URL and output mode, accepting an optional trailing mp4/mp3 token."""
    raw = text.strip()
    pieces = raw.rsplit(maxsplit=1)
    suffix = pieces[1].casefold() if len(pieces) == 2 else ""
    output_mode = suffix if suffix in {"mp4", "mp3"} else "default"
    candidate = pieces[0] if output_mode != "default" else raw
    if not URL_RE.match(candidate):
        return None
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    return candidate, output_mode


def matching_downloads(history: dict[str, Any], prefix: str) -> list[tuple[str, dict[str, Any]]]:
    matches: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for bucket in ("queue", "pending", "done"):
        items = history.get(bucket, [])
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            item_prefix = item.get("custom_name_prefix")
            item_id = str(item.get("id", ""))
            if item_prefix == prefix or item_id.startswith(prefix + "."):
                if item_id and item_id not in seen:
                    matches.append((bucket, item))
                    seen.add(item_id)
    return matches


def safe_relative_filename(filename: Any) -> str | None:
    if not isinstance(filename, str) or not filename:
        return None
    path = PurePosixPath(filename)
    if path.is_absolute() or ".." in path.parts or "\\" in filename:
        return None
    return path.as_posix()


def file_download_url(base_url: str, filename: str) -> str:
    relative = safe_relative_filename(filename)
    if relative is None:
        raise RuntimeError("Não posso criar um link para um caminho de arquivo inválido.")
    expires = int(time.time()) + DOWNLOAD_LINK_TTL_SECONDS
    payload = f"download-v1\n{expires}\n{relative}".encode("utf-8")
    token = hmac.new(download_link_secret(), payload, hashlib.sha256).hexdigest()
    return f"{base_url}/files/{quote(relative, safe='/')}?expires={expires}&token={token}"


def readable_download_path(filename: str) -> bool:
    relative = safe_relative_filename(filename)
    if relative is None:
        return False
    if FORMAT_TEMP_RE.search(PurePosixPath(relative).name):
        return False
    candidate = (DOWNLOAD_ROOT / Path(*PurePosixPath(relative).parts)).resolve()
    try:
        candidate.relative_to(DOWNLOAD_ROOT)
    except ValueError:
        return False
    return candidate.is_file() and os.access(candidate, os.R_OK)


def find_media_files(prefix: str) -> list[str]:
    """Find final video or audio files when MeTube reports a stale path."""
    if not DOWNLOAD_ROOT.is_dir():
        return []

    matches: list[str] = []
    for candidate in DOWNLOAD_ROOT.rglob(f"{prefix}*"):
        if not candidate.is_file() or not os.access(candidate, os.R_OK):
            continue
        if FORMAT_TEMP_RE.search(candidate.name):
            continue
        media_type, _ = mimetypes.guess_type(candidate.name)
        if not media_type or not media_type.startswith(("video/", "audio/")):
            continue
        resolved = candidate.resolve()
        try:
            resolved.relative_to(DOWNLOAD_ROOT)
        except ValueError:
            continue
        matches.append(resolved.relative_to(DOWNLOAD_ROOT).as_posix())
    return sorted(set(matches))


def is_mp4_container(path: Path) -> bool:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=format_name",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0 and "mp4" in result.stdout.strip().split(",")


def convert_video_to_mp4(relative_filename: str) -> str:
    """Transcode a completed video to broadly playable MP4 without resizing it."""
    relative = safe_relative_filename(relative_filename)
    if relative is None:
        raise RuntimeError("O caminho do vídeo não é válido.")
    source = (DOWNLOAD_ROOT / Path(*PurePosixPath(relative).parts)).resolve()
    try:
        source.relative_to(DOWNLOAD_ROOT)
    except ValueError:
        raise RuntimeError("O vídeo está fora da pasta compartilhada.") from None
    if not source.is_file() or not os.access(source, os.R_OK):
        raise RuntimeError("O arquivo original não está acessível para conversão.")
    if is_mp4_container(source):
        return relative

    target = source.with_suffix(".mp4")
    replace_invalid_mp4 = target == source
    if replace_invalid_mp4:
        target = source.with_name(f"{source.stem}.converted.mp4")
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-i", str(source),
        "-map", "0:v:0", "-map", "0:a?", "-map_metadata", "0",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        str(target),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if (
        result.returncode != 0
        or not target.is_file()
        or target.stat().st_size == 0
        or not is_mp4_container(target)
    ):
        try:
            target.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning("Não consegui remover o MP4 incompleto %s", target)
        details = (result.stderr or "ffmpeg não gerou um arquivo MP4 válido.").strip()
        raise RuntimeError(details[-1200:])
    if replace_invalid_mp4:
        target.replace(source)
        target = source
    return target.relative_to(DOWNLOAD_ROOT).as_posix()


def list_video_files() -> list[str]:
    """List video files while excluding hidden MeTube state and symlinks."""
    if not DOWNLOAD_ROOT.is_dir():
        LOGGER.warning("Pasta de downloads indisponível: %s", DOWNLOAD_ROOT)
        return []

    files: list[str] = []
    for candidate in DOWNLOAD_ROOT.rglob("*"):
        if not candidate.is_file() or candidate.is_symlink():
            continue
        try:
            relative = candidate.relative_to(DOWNLOAD_ROOT)
            if any(part.startswith(".") for part in relative.parts):
                continue
            if candidate.suffix.lower() not in CLEANUP_VIDEO_EXTENSIONS:
                continue
            resolved = candidate.resolve()
            resolved.relative_to(DOWNLOAD_ROOT)
            files.append(relative.as_posix())
        except (OSError, ValueError):
            continue
    return sorted(files)


def delete_video_files(
    older_than_days: int | None,
    only_files: list[str] | None = None,
) -> tuple[int, int]:
    """Delete video files, optionally retaining files newer than the given age."""
    if not DOWNLOAD_ROOT.is_dir():
        LOGGER.warning("Limpeza ignorada: pasta de downloads indisponível: %s", DOWNLOAD_ROOT)
        return 0, 0

    cutoff = None
    if older_than_days is not None:
        cutoff = datetime.now(timezone.utc).timestamp() - older_than_days * 86400
    deleted = 0
    errors = 0
    file_names = only_files if only_files is not None else list_video_files()
    for relative_name in file_names:
        candidate = DOWNLOAD_ROOT / Path(relative_name)
        try:
            if candidate.is_symlink() or not candidate.is_file():
                continue
            resolved = candidate.resolve()
            resolved.relative_to(DOWNLOAD_ROOT)
            if cutoff is not None and candidate.stat().st_mtime >= cutoff:
                continue
            candidate.unlink()
            deleted += 1
            LOGGER.info("Vídeo removido da pasta de downloads: %s", relative_name)
        except (OSError, ValueError):
            errors += 1
            LOGGER.exception("Não consegui remover o arquivo antigo %s", candidate)

    if older_than_days is None:
        LOGGER.info("Limpeza manual concluída: %d vídeo(s) removido(s), %d erro(s).", deleted, errors)
    else:
        LOGGER.info("Limpeza mensal concluída: %d vídeo(s) removido(s), %d erro(s); retenção de %d dias.",
                    deleted, errors, older_than_days)
    return deleted, errors


def cleanup_old_videos() -> tuple[int, int]:
    """Delete only video files older than the monthly retention window."""
    return delete_video_files(CLEANUP_AFTER_DAYS)


def delete_all_video_files(file_names: list[str]) -> tuple[int, int]:
    """Delete all visible video files from the shared download folder."""
    return delete_video_files(None, only_files=file_names)


def next_monthly_cleanup(now: datetime) -> datetime:
    """Return the next first-of-month cleanup time at 03:00 UTC."""
    this_month = datetime(now.year, now.month, 1, 3, tzinfo=timezone.utc)
    if now < this_month:
        return this_month
    if now.month == 12:
        return datetime(now.year + 1, 1, 1, 3, tzinfo=timezone.utc)
    return datetime(now.year, now.month + 1, 1, 3, tzinfo=timezone.utc)


async def monthly_cleanup_loop(application: Application) -> None:
    while True:
        now = datetime.now(timezone.utc)
        run_at = next_monthly_cleanup(now)
        delay = max(0.0, (run_at - now).total_seconds())
        LOGGER.info("Próxima limpeza de vídeos antigos: %s", run_at.isoformat())
        await asyncio.sleep(delay)
        async with CONVERSION_LOCK:
            await asyncio.to_thread(cleanup_old_videos)


async def start_monthly_cleanup(application: Application) -> None:
    if CLEANUP_AFTER_DAYS < 1:
        raise RuntimeError("CLEANUP_AFTER_DAYS deve ser pelo menos 1.")
    application.bot_data["monthly_cleanup_task"] = asyncio.create_task(
        monthly_cleanup_loop(application),
        name="monthly-download-cleanup",
    )


async def stop_monthly_cleanup(application: Application) -> None:
    task = application.bot_data.get("monthly_cleanup_task")
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def api_json(
    session: aiohttp.ClientSession,
    method: str,
    url: str,
    **kwargs: Any,
) -> dict[str, Any]:
    async with session.request(method, url, **kwargs) as response:
        response.raise_for_status()
        data = await response.json(content_type=None)
    if not isinstance(data, dict):
        raise RuntimeError("O MeTube retornou uma resposta inesperada.")
    return data


def progress_summary(downloads: list[tuple[str, dict[str, Any]]]) -> str:
    running = [item for bucket, item in downloads if bucket != "done"]
    if not running:
        return "Aguardando o MeTube concluir..."
    first = running[0]
    title = str(first.get("title") or "vídeo")
    status = str(first.get("status") or "na fila")
    percent = first.get("percent")
    if percent:
        status = f"{status} ({percent})"
    if len(running) > 1:
        return f"{len(running)} itens em andamento; exemplo: {title} — {status}"
    return f"Processando: {title} — {status}"


async def queue_and_wait(
    url: str,
    output_mode: str,
    context: ContextTypes.DEFAULT_TYPE,
    update: Update,
) -> None:
    message = update.effective_message
    chat = update.effective_chat
    if message is None or chat is None or chat.id not in AUTHORIZED_CHAT_IDS:
        return
    chat_id = chat.id
    base_url = required_env("METUBE_URL").rstrip("/")
    server_url = download_base_url()
    prefix = f"tg-{uuid.uuid4().hex[:12]}"

    timeout = aiohttp.ClientTimeout(total=API_REQUEST_TIMEOUT_SECONDS)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            add_payload: dict[str, str] = {
                "url": url,
                "custom_name_prefix": prefix,
            }
            if output_mode == "mp3":
                add_payload.update({
                    "download_type": "audio",
                    "format": "mp3",
                    "quality": "320",
                })
            else:
                add_payload.update({
                    "format": "mp4",
                    "quality": "best",
                    "video_codec": "auto",
                })

            result = await api_json(
                session,
                "POST",
                f"{base_url}/add",
                json=add_payload,
            )
            if chat_id not in AUTHORIZED_CHAT_IDS:
                return
            if result.get("status") != "ok":
                details = str(result.get("msg") or "O MeTube não aceitou o link.")
                await message.reply_text(f"Não foi possível iniciar o download: {details[:1000]}")
                return
            if result.get("msg"):
                await message.reply_text(f"O MeTube informou: {str(result['msg'])[:1000]}")
                return

            if output_mode == "mp3":
                status_text = "Link enviado ao MeTube com pedido de áudio MP3."
            else:
                status_text = "Link enviado ao MeTube com pedido de MP4."
            if output_mode == "mp4":
                status_text += " Vou converter com FFmpeg se o MeTube entregar outro formato."
            elif output_mode == "default":
                status_text += " Se ele entregar outro formato, enviarei esse formato sem converter."
            status_message = await message.reply_text(status_text)
            tracked_ids: set[str] = set()
            completed: dict[str, dict[str, Any]] = {}
            last_progress_update = 0.0
            last_progress_text = ""
            discovery_deadline = asyncio.get_running_loop().time() + MATCH_DISCOVERY_TIMEOUT_SECONDS

            while True:
                if chat_id not in AUTHORIZED_CHAT_IDS:
                    return
                try:
                    history = await api_json(session, "GET", f"{base_url}/history")
                except aiohttp.ClientResponseError as exc:
                    if exc.status < 500:
                        raise
                    LOGGER.warning("MeTube retornou HTTP %s ao consultar o histórico", exc.status)
                    await asyncio.sleep(POLL_INTERVAL_SECONDS)
                    continue
                except (aiohttp.ClientConnectionError, asyncio.TimeoutError) as exc:
                    LOGGER.warning("Não foi possível consultar o histórico do MeTube: %s", exc)
                    await asyncio.sleep(POLL_INTERVAL_SECONDS)
                    continue
                if chat_id not in AUTHORIZED_CHAT_IDS:
                    return
                current = matching_downloads(history, prefix)

                # MeTube expands playlists before /add returns. The unique filename
                # prefix lets this bot distinguish its entries from all other jobs.
                for bucket, item in current:
                    item_id = str(item.get("id", ""))
                    if item_id:
                        tracked_ids.add(item_id)
                    if bucket == "done" or item.get("status") in {"finished", "error"}:
                        if item_id:
                            completed[item_id] = item

                if tracked_ids and tracked_ids.issubset(completed):
                    break

                if not tracked_ids and asyncio.get_running_loop().time() >= discovery_deadline:
                    break

                now = asyncio.get_running_loop().time()
                if now - last_progress_update >= PROGRESS_UPDATE_INTERVAL_SECONDS:
                    summary = progress_summary(current)
                    if summary != last_progress_text:
                        try:
                            await status_message.edit_text(summary)
                            last_progress_text = summary
                        except Exception:
                            LOGGER.debug("Não foi possível atualizar a mensagem de progresso", exc_info=True)
                    last_progress_update = now

                # A successful /add can return before a newly queued item appears in
                # a history read, so keep checking until the matching entry is visible.
                await asyncio.sleep(POLL_INTERVAL_SECONDS)

    except aiohttp.ClientResponseError as exc:
        LOGGER.warning("MeTube respondeu HTTP %s em %s", exc.status, exc.request_info.real_url)
        if chat_id not in AUTHORIZED_CHAT_IDS:
            return
        await message.reply_text(
            f"Não consegui falar com a API do MeTube (HTTP {exc.status}). Confira METUBE_URL e os logs."
        )
        return
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        LOGGER.exception("Falha de comunicação com o MeTube")
        if chat_id not in AUTHORIZED_CHAT_IDS:
            return
        await message.reply_text(
            f"Não consegui acessar o MeTube: {type(exc).__name__}. Confira METUBE_URL e a rede Docker."
        )
        return
    except Exception as exc:
        LOGGER.exception("Erro ao acompanhar solicitação de download")
        if chat_id not in AUTHORIZED_CHAT_IDS:
            return
        await message.reply_text(f"Ocorreu um erro ao acompanhar o download: {str(exc)[:800]}")
        return

    if chat_id not in AUTHORIZED_CHAT_IDS:
        return
    if not tracked_ids:
        await message.reply_text(
            "O MeTube aceitou a solicitação, mas não encontrei uma tarefa correspondente no histórico. "
            "Verifique se a URL já estava na fila ou consulte os logs do MeTube."
        )
        return

    failures = [item for item in completed.values() if item.get("status") == "error"]
    finished = [
        item for item in completed.values()
        if item.get("status") == "finished"
    ]
    api_filenames = [
        safe_relative_filename(item.get("filename"))
        for item in finished
        if safe_relative_filename(item.get("filename"))
    ]
    if api_filenames and all(readable_download_path(name) for name in api_filenames) and len(api_filenames) == len(finished):
        result_filenames = sorted(set(api_filenames))
    else:
        # Some MeTube/yt-dlp versions can retain a format-specific temporary
        # filename (for example .f401.mp4) in /history after the final file has
        # been renamed. The unique prefix safely identifies the real output.
        result_filenames = await asyncio.to_thread(find_media_files, prefix)

    successes = result_filenames
    output_files: list[str] = []
    conversion_errors: list[str] = []
    if successes:
        for filename in successes:
            try:
                if output_mode == "mp4":
                    async with CONVERSION_LOCK:
                        source_path = DOWNLOAD_ROOT / Path(*PurePosixPath(filename).parts)
                        if not await asyncio.to_thread(is_mp4_container, source_path):
                            await status_message.edit_text(
                                "O MeTube entregou outro formato. Convertendo para MP4 sem reduzir a resolução..."
                            )
                        filename = await asyncio.to_thread(convert_video_to_mp4, filename)
                output_files.append(filename)
            except Exception as exc:
                LOGGER.exception("Falha ao preparar o arquivo %s", filename)
                conversion_errors.append(f"{PurePosixPath(filename).name}: {str(exc)[:800]}")

    if chat_id not in AUTHORIZED_CHAT_IDS:
        return
    if output_files:
        if output_mode == "mp4":
            await status_message.edit_text("MP4 pronto. Link(s) para baixar:")
        elif output_mode == "mp3":
            await status_message.edit_text("MP3 pronto. Link(s) para baixar:")
        else:
            await status_message.edit_text("Download concluído. Link(s) para baixar:")
        for filename in output_files:
            if chat_id not in AUTHORIZED_CHAT_IDS:
                return
            name = PurePosixPath(filename).name
            link = file_download_url(server_url, filename)
            await message.reply_text(f"Arquivo pronto: {name}\n{link}", disable_web_page_preview=True)

    if chat_id not in AUTHORIZED_CHAT_IDS:
        return
    if failures:
        for item in failures:
            title = str(item.get("title") or "Download")
            details = str(item.get("msg") or item.get("error") or "O MeTube não forneceu detalhes.")
            await message.reply_text(f"Falha no download de {title}:\n{details[:2000]}")
    for details in conversion_errors:
        await message.reply_text(
            f"O download terminou, mas não consegui preparar o arquivo.\n{details}"
        )
    if not output_files and not failures and not conversion_errors:
        await status_message.edit_text(
            "O MeTube encerrou a tarefa, mas não informou o arquivo final. Consulte os logs do MeTube."
        )


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Check access before inspecting or parsing the message body.
    chat = update.effective_chat
    if chat is None or chat.id not in AUTHORIZED_CHAT_IDS:
        return

    message = update.effective_message
    if message is None or not message.text:
        return
    if message.text.startswith("/"):
        return
    request = extract_video_request(message.text)
    if request is None:
        await message.reply_text(
            'Envie um link HTTP ou HTTPS. Acrescente espaço e "mp4" para exigir MP4, ou "mp3" para baixar somente o áudio.'
        )
        return
    url, output_mode = request
    await queue_and_wait(url, output_mode, context, update)


async def handle_clear_videos(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    message = update.effective_message
    if chat is None or chat.id not in AUTHORIZED_CHAT_IDS or message is None:
        return

    async with CONVERSION_LOCK:
        files = await asyncio.to_thread(list_video_files)
    if not files:
        await message.reply_text("Não encontrei vídeos para apagar na pasta compartilhada do MeTube.")
        return

    token = uuid.uuid4().hex[:12]
    context.chat_data["pending_video_cleanup"] = {
        "token": token,
        "expires_at": time.time() + 600,
        "files": files,
    }
    keyboard = InlineKeyboardMarkup(
        [[
            InlineKeyboardButton(
                f"Apagar {len(files)} vídeo(s)",
                callback_data=f"limpar_videos:confirm:{token}",
            ),
            InlineKeyboardButton("Cancelar", callback_data=f"limpar_videos:cancel:{token}"),
        ]]
    )
    await message.reply_text(
        f"Encontrei {len(files)} arquivo(s) de vídeo na pasta do MeTube, incluindo os recentes. "
        "Quer apagar esses arquivos? Os dados internos do MeTube serão preservados.",
        reply_markup=keyboard,
    )


async def handle_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    message = update.effective_message
    if chat is None or chat.id not in AUTHORIZED_CHAT_IDS or message is None:
        return
    if chat.id != ADMIN_CHAT_ID:
        await message.reply_text("Somente o administrador pode enviar avisos para os chats autorizados.")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.reply_text("Uso: /avisar <mensagem>")
        return

    announcement = parts[1].strip()
    sent = 0
    failed = 0
    for chat_id in tuple(AUTHORIZED_CHAT_IDS):
        if chat_id not in AUTHORIZED_CHAT_IDS:
            continue
        try:
            await context.bot.send_message(chat_id=chat_id, text=announcement)
            sent += 1
        except TelegramError as exc:
            failed += 1
            LOGGER.warning("Falha ao enviar aviso para chat autorizado %s: %s", chat_id, exc)

    result = f"Aviso enviado para {sent} chat(s)."
    if failed:
        result += f" Não consegui enviar para {failed} chat(s)."
    await message.reply_text(result)


async def handle_authorize_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    message = update.effective_message
    if chat is None or chat.id not in AUTHORIZED_CHAT_IDS or message is None:
        return
    if chat.id != ADMIN_CHAT_ID:
        await message.reply_text("Somente o administrador pode autorizar novos chats.")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not re.fullmatch(r"-?\d+", parts[1].strip()):
        await message.reply_text("Uso: /autorizar <ID numérico do chat>")
        return
    new_chat_id = int(parts[1].strip())
    if new_chat_id == 0:
        await message.reply_text("O ID do chat não pode ser zero.")
        return

    async with AUTHORIZATION_LOCK:
        if new_chat_id in AUTHORIZED_CHAT_IDS:
            await message.reply_text(f"O chat {new_chat_id} já está autorizado.")
            return
        updated_ids = AUTHORIZED_CHAT_IDS | {new_chat_id}
        try:
            save_chat_authorizations(updated_ids)
        except OSError as exc:
            LOGGER.exception("Não consegui salvar o novo chat autorizado %s", new_chat_id)
            await message.reply_text(f"Não consegui salvar a autorização: {exc}")
            return
        AUTHORIZED_CHAT_IDS.add(new_chat_id)

    await message.reply_text(
        f"Chat {new_chat_id} autorizado. A permissão já está ativa e continuará após reiniciar o bot."
    )


async def handle_admin_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    message = update.effective_message
    if chat is None or chat.id not in AUTHORIZED_CHAT_IDS or message is None:
        return
    if chat.id == ADMIN_CHAT_ID:
        await message.reply_text("Este chat é o administrador do bot.")
    else:
        await message.reply_text("Este chat não é o administrador do bot.")


async def handle_revoke_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    message = update.effective_message
    if chat is None or chat.id not in AUTHORIZED_CHAT_IDS or message is None:
        return
    if chat.id != ADMIN_CHAT_ID:
        await message.reply_text("Somente o administrador pode revogar autorizações.")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not re.fullmatch(r"-?[0-9]+", parts[1].strip()):
        await message.reply_text("Uso: /revogar <ID numérico do chat>")
        return
    try:
        revoked_id = int(parts[1].strip())
    except ValueError:
        await message.reply_text("Informe um ID numérico válido.")
        return
    if revoked_id == 0:
        await message.reply_text("O ID do chat não pode ser zero.")
        return
    if revoked_id == ADMIN_CHAT_ID:
        await message.reply_text("A autorização do administrador não pode ser revogada.")
        return

    async with AUTHORIZATION_LOCK:
        if revoked_id not in AUTHORIZED_CHAT_IDS:
            await message.reply_text(f"O chat {revoked_id} não está autorizado.")
            return
        updated_ids = AUTHORIZED_CHAT_IDS - {revoked_id}
        try:
            save_chat_authorizations(updated_ids)
        except OSError as exc:
            LOGGER.exception("Não consegui revogar o chat %s", revoked_id)
            await message.reply_text(f"Não consegui salvar a revogação: {exc}")
            return
        AUTHORIZED_CHAT_IDS.remove(revoked_id)

    await message.reply_text(f"A autorização do chat {revoked_id} foi revogada.")


async def handle_clear_videos_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chat = update.effective_chat
    if query is None:
        return
    if chat is None or chat.id not in AUTHORIZED_CHAT_IDS:
        await query.answer()
        return

    await query.answer()
    _, action, token = str(query.data or "").split(":", maxsplit=2)
    pending = context.chat_data.get("pending_video_cleanup")
    if (
        not isinstance(pending, dict)
        or pending.get("token") != token
        or pending.get("expires_at", 0) < time.time()
    ):
        context.chat_data.pop("pending_video_cleanup", None)
        await query.edit_message_text("Essa confirmação expirou. Envie /limpar novamente.")
        return

    context.chat_data.pop("pending_video_cleanup", None)
    if action == "cancel":
        await query.edit_message_text("Limpeza cancelada. Nenhum vídeo foi apagado.")
        return

    file_names = pending.get("files")
    if not isinstance(file_names, list) or not all(isinstance(name, str) for name in file_names):
        await query.edit_message_text("Não consegui validar a lista. Envie /limpar novamente.")
        return

    async with CONVERSION_LOCK:
        deleted, errors = await asyncio.to_thread(delete_all_video_files, file_names)
    result = f"Limpeza concluída: {deleted} vídeo(s) apagado(s)."
    if errors:
        result += f" Não consegui apagar {errors} arquivo(s); confira as permissões da pasta."
    await query.edit_message_text(result)


async def handle_commands(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    message = update.effective_message
    if chat is None or chat.id not in AUTHORIZED_CHAT_IDS or message is None:
        return

    lines = [
        f"/{name}{arguments} — {description}"
        for name, arguments, description, _ in BOT_COMMANDS
    ]
    await message.reply_text(
        "Comandos disponíveis\n\n"
        + "\n".join(lines)
        + "\n\nPara downloads, envie o link sozinho ou acrescente mp3 ou mp4 ao final."
    )


# Cadastre novos comandos aqui para registrá-los e incluí-los em /comandos.
BOT_COMMANDS = (
    ("comandos", "", "Lista os comandos disponíveis.", handle_commands),
    ("autorizar", " <ID>", "Autoriza um chat pelo ID (somente administrador).", handle_authorize_chat),
    ("revogar", " <ID>", "Remove a autorização de um chat (somente administrador).", handle_revoke_chat),
    ("sou_admin", "", "Informa se este chat é o administrador.", handle_admin_status),
    ("avisar", " <mensagem>", "Envia um aviso aos chats autorizados (somente administrador).", handle_broadcast),
    ("limpar", "", "Solicita a exclusão dos vídeos salvos após confirmação.", handle_clear_videos),
)


def main() -> None:
    token = required_env("BOT_TOKEN")
    # Fail quickly on a malformed URL/IP configuration rather than accepting a
    # Telegram request that can never receive a usable download link.
    required_env("METUBE_URL")
    download_base_url()
    download_link_secret()
    load_chat_authorizations()
    if not AUTHORIZED_CHAT_IDS:
        LOGGER.warning("AUTHORIZED_CHAT_IDS está vazio; o bot ignorará todas as mensagens.")
    else:
        LOGGER.info("Bot iniciado; %d chat(s) autorizado(s).", len(AUTHORIZED_CHAT_IDS))

    application: Application = (
        ApplicationBuilder()
        .token(token)
        .concurrent_updates(16)
        .post_init(start_monthly_cleanup)
        .post_shutdown(stop_monthly_cleanup)
        .build()
    )
    # Run the authorization check before any message-content filter inspects text.
    for name, _, _, handler in BOT_COMMANDS:
        application.add_handler(CommandHandler(name, handler))
    application.add_handler(
        CallbackQueryHandler(
            handle_clear_videos_callback,
            pattern=r"^limpar_videos:(confirm|cancel):[0-9a-f]{12}$",
        )
    )
    application.add_handler(MessageHandler(filters.ALL, handle_text))
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
