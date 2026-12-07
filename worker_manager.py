"""
Per-bot Python runtime manager.

Each hosted project gets its own virtual environment so dependency versions do not
overwrite the platform's packages or another customer's packages. This is dependency
isolation, NOT a security sandbox: run untrusted customer code only in a container/VM
with OS-level resource and network restrictions.
"""
from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
import time
import zipfile
from pathlib import Path, PurePosixPath

import config
from database import get_bot, update_bot_status, get_all_bots, get_user_bots

logger = logging.getLogger(__name__)
_running: dict[int, subprocess.Popen] = {}
_log_handles: dict[int, object] = {}


def running_count() -> int:
    dead = []
    for bid, proc in list(_running.items()):
        if proc.poll() is not None:
            dead.append(bid)
    for bid in dead:
        _running.pop(bid, None)
        handle = _log_handles.pop(bid, None)
        if handle:
            try:
                handle.close()
            except Exception:
                pass
    return len(_running)


def ensure_dirs():
    for d in (config.HOSTING_DIR, config.PENDING_DIR, config.LOGS_DIR):
        Path(d).mkdir(parents=True, exist_ok=True)
    (Path(config.HOSTING_DIR) / ".runtimes").mkdir(parents=True, exist_ok=True)


def _safe_extract_zip(zip_path: Path, destination: Path) -> None:
    """Extract without zip-slip, symlink entries, or unbounded archive expansion."""
    max_files = int(getattr(config, "MAX_ARCHIVE_FILES", 5000))
    max_unpacked = int(getattr(config, "MAX_UNPACKED_SIZE_MB", 250)) * 1024 * 1024
    root = destination.resolve()
    total = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > max_files:
            raise ValueError(f"ZIP contains too many files (limit {max_files})")
        for info in infos:
            raw = info.filename.replace("\\", "/")
            rel = PurePosixPath(raw)
            if rel.is_absolute() or any(part in ("..", "") for part in rel.parts):
                raise ValueError(f"Unsafe ZIP path: {info.filename[:120]}")
            # Unix symlink file type in external attributes.
            mode = (info.external_attr >> 16) & 0xFFFF
            if mode and (mode & 0o170000) == 0o120000:
                raise ValueError(f"ZIP symlink is not allowed: {info.filename[:120]}")
            total += int(info.file_size or 0)
            if total > max_unpacked:
                raise ValueError(f"ZIP expands beyond {max_unpacked // (1024*1024)} MB")
            target = (destination / Path(*rel.parts)).resolve()
            if target != root and root not in target.parents:
                raise ValueError(f"Unsafe ZIP path: {info.filename[:120]}")
        zf.extractall(destination)


def find_main_py(folder_path: str) -> str | None:
    folder = Path(folder_path)
    preferred = (
        "main.py", "bot.py", "app.py", "__main__.py",
        "run.py", "start.py", "server.py", "index.py",
    )
    skip_dirs = {".git", ".venv", "venv", "__pycache__", "site-packages", ".runtimes"}
    skip_files = {"config.py", "database.py", "worker_manager.py", "setup.py", "conftest.py"}

    for name in preferred:
        p = folder / name
        if p.is_file():
            return str(p)

    candidates = []
    for p in folder.rglob("*.py"):
        try:
            rel = p.relative_to(folder)
        except ValueError:
            continue
        if any(part in skip_dirs or part.startswith(".") for part in rel.parts[:-1]):
            continue
        if p.name in skip_files:
            continue
        candidates.append(p)

    if not candidates:
        return None
    if len(candidates) == 1:
        return str(candidates[0])

    def score(p: Path) -> tuple[int, int, int]:
        name = p.name.lower()
        points = 100 if name in preferred else 0
        try:
            content = p.read_text(encoding="utf-8", errors="ignore")[:20000]
        except OSError:
            content = ""
        for marker in (
            'if __name__ == "__main__"', "run_polling(", "infinity_polling(",
            "Application.builder(", "bot.polling(", "uvicorn.run(", "app.run(",
            "asyncio.run(", "Client(",
        ):
            if marker in content:
                points += 15
        return points, min(p.stat().st_size, 2_000_000), -len(p.parts)
    candidates.sort(key=score, reverse=True)
    return str(candidates[0])


def extract_if_zip(folder_path: str, original_filename: str) -> bool:
    folder = Path(folder_path)
    if not original_filename.lower().endswith(".zip"):
        return True
    zip_path = folder / original_filename
    if not zip_path.exists():
        return True  # already extracted by the upload/approval flow
    try:
        _safe_extract_zip(zip_path, folder)
        zip_path.unlink(missing_ok=True)
        logger.info("Extracted project ZIP into %s", folder)
        return True
    except Exception:
        logger.exception("ZIP extraction failed")
        return False


def _runtime_paths(bot_id: int) -> tuple[Path, Path]:
    runtime = Path(config.HOSTING_DIR) / ".runtimes" / f"bot_{int(bot_id)}"
    if os.name == "nt":
        python = runtime / "Scripts" / "python.exe"
    else:
        python = runtime / "bin" / "python"
    return runtime, python


def _run_logged(cmd: list[str], cwd: str, log_handle, timeout: int) -> tuple[int, str]:
    log_handle.write("\n$ " + subprocess.list2cmdline(cmd) + "\n")
    log_handle.flush()
    try:
        result = subprocess.run(
            cmd, cwd=cwd, stdout=log_handle, stderr=subprocess.STDOUT,
            timeout=timeout, check=False,
        )
        return result.returncode, ""
    except subprocess.TimeoutExpired:
        return -1, f"Command timed out after {timeout} seconds"
    except Exception as exc:
        return -1, str(exc)


def _prepare_runtime(bot_id: int, project: Path, entrypoint: Path, log_handle) -> tuple[Path | None, str]:
    """Create an isolated venv and install the project's declared dependencies first."""
    runtime, python = _runtime_paths(bot_id)
    if not python.exists():
        log_handle.write("\\n🐍 Creating isolated Python environment...\\n")
        log_handle.flush()
        rc, err = _run_logged([sys.executable, "-m", "venv", str(runtime)], str(project), log_handle, 180)
        if rc != 0 or not python.exists():
            return None, f"Could not create virtual environment: {err or 'venv creation failed'}"

    timeout = int(getattr(config, "PIP_INSTALL_TIMEOUT", 900))
    req_candidates = [
        project / "requirements.txt",
        entrypoint.parent / "requirements.txt",
    ]
    req_file = next((p for p in req_candidates if p.is_file()), None)

    # Installing a large global default set AFTER requirements.txt can silently
    # upgrade/downgrade packages and break otherwise compatible hosted projects.
    # Respect the project's pinned requirements whenever they are supplied.
    if req_file:
        log_handle.write(f"\\n📦 Installing project dependencies from {req_file}...\\n")
        log_handle.flush()
        rc, err = _run_logged(
            [str(python), "-m", "pip", "install", "--disable-pip-version-check",
             "-r", str(req_file)],
            str(req_file.parent), log_handle, timeout,
        )
        if rc != 0:
            return None, f"Project dependency installation failed (exit {rc}): {err or 'see bot log'}"
        log_handle.write("✅ Project dependencies installed\\n")
        log_handle.flush()
    else:
        default_packages = list(getattr(config, "BOT_DEFAULT_PACKAGES", [
            "aiohttp", "requests", "httpx", "python-telegram-bot", "pyrogram",
            "telethon", "tgcrypto", "python-dotenv", "Pillow", "firebase-admin",
            "motor", "pymongo", "apscheduler", "pytz", "aiofiles", "cryptography",
            "pyTelegramBotAPI", "rich", "colorama", "psutil", "pyjwt", "cfonts",
        ]))
        if default_packages:
            log_handle.write("\\n📦 No requirements.txt found; installing common compatibility packages...\\n")
            log_handle.flush()
            rc, err = _run_logged(
                [str(python), "-m", "pip", "install", "--disable-pip-version-check"] + default_packages,
                str(project), log_handle, timeout,
            )
            if rc != 0:
                return None, f"Common dependency installation failed (exit {rc}): {err or 'see bot log'}"
        else:
            log_handle.write("\\nℹ️ No requirements.txt or default packages configured.\\n")
            log_handle.flush()
    return python, ""


def _tenant_environment(project: Path, entrypoint: Path) -> dict[str, str]:
    """Build a child environment without leaking the platform bot's credentials.

    Tenant .env files are loaded explicitly. This prevents a platform-level BOT_TOKEN
    from accidentally overriding the token belonging to the uploaded bot.
    """
    env = os.environ.copy()
    secret_names = {
        "BOT_TOKEN", "TOKEN", "TELEGRAM_BOT_TOKEN", "TG_BOT_TOKEN",
        "API_KEY", "FIREBASE_API_KEY", "FIREBASE_DB_SECRET",
        "FIREBASE_CREDENTIALS", "FIREBASE_CREDENTIALS_JSON",
        "GOOGLE_APPLICATION_CREDENTIALS",
    }
    for name in list(env):
        upper = name.upper()
        if upper in secret_names or upper.startswith("FIREBASE_") or upper.startswith("TELEGRAM_"):
            env.pop(name, None)

    # Root .env is loaded first; a more specific .env beside the entrypoint wins.
    env_files = []
    for candidate in (project / ".env", entrypoint.parent / ".env"):
        if candidate.is_file() and candidate not in env_files:
            env_files.append(candidate)
    if env_files:
        try:
            from dotenv import dotenv_values
            for env_file in env_files:
                values = dotenv_values(str(env_file))
                for key, value in values.items():
                    if key and value is not None:
                        env[str(key)] = str(value)
        except Exception:
            # Minimal fallback parser for deployments where python-dotenv is not installed.
            for env_file in env_files:
                for raw in env_file.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    key, value = key.strip(), value.strip()
                    if value and value[0:1] in ("\\\"", "'") and value[-1:] == value[0:1]:
                        value = value[1:-1]
                    if key:
                        env[key] = value

    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(project), str(entrypoint.parent), env.get("PYTHONPATH", "")]
    ).rstrip(os.pathsep)
    return env


def start_bot_process(bot_id: int, folder_path: str, original_filename: str) -> tuple[bool, str]:
    """Start hosted bot. Returns (success, PID/error)."""
    ensure_dirs()
    bot_id = int(bot_id)
    existing = _running.get(bot_id)
    if existing is not None and existing.poll() is None:
        return True, f"PID {existing.pid} (already running)"

    if config.MAX_RUNNING_BOTS and running_count() >= config.MAX_RUNNING_BOTS:
        return False, f"Max running bots limit ({config.MAX_RUNNING_BOTS})"

    folder = Path(folder_path).resolve()
    if not folder.is_dir():
        return False, f"Project folder missing: {folder}"

    if not extract_if_zip(str(folder), original_filename):
        return False, "ZIP extraction failed; check ZIP contents and bot log"

    main_py = find_main_py(str(folder))
    if not main_py:
        return False, "No Python entrypoint found. Include main.py, bot.py, app.py, run.py, or another .py file."

    entrypoint = Path(main_py).resolve()
    log_path = Path(config.LOGS_DIR) / f"bot_{bot_id}.log"
    try:
        log_handle = open(log_path, "a", encoding="utf-8", buffering=1)
        log_handle.write(f"\n===== START {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
        log_handle.write(f"Entrypoint: {entrypoint}\nProject: {folder}\n")
        log_handle.flush()

        python, err = _prepare_runtime(bot_id, folder, entrypoint, log_handle)
        if python is None:
            log_handle.write(f"\n❌ {err}\n")
            log_handle.flush()
            log_handle.close()
            return False, err[:300]

        # Isolate tenant secrets from platform credentials and load the tenant's own .env.
        env = _tenant_environment(folder, entrypoint)

        cmd = [str(python), "-u", str(entrypoint)]
        kwargs = {
            "cwd": str(entrypoint.parent),
            "stdout": log_handle,
            "stderr": subprocess.STDOUT,
            "env": env,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **kwargs)
        _running[bot_id] = proc
        _log_handles[bot_id] = log_handle

        # A short startup check catches syntax/import/config crashes without requiring
        # a bot to finish connecting to its remote API.
        time.sleep(float(getattr(config, "BOT_STARTUP_CHECK_SECONDS", 8)))
        if proc.poll() is not None:
            code = proc.returncode
            log_handle.write(f"\n❌ Process exited during startup (code={code})\n")
            log_handle.flush()
            _running.pop(bot_id, None)
            _log_handles.pop(bot_id, None)
            log_handle.close()
            tail = get_bot_log(bot_id, 18).replace("\n", " | ")[:700]
            if "401" in tail or "unauthorized" in tail.lower():
                return False, "Bot token rejected (401 Unauthorized). Check the hosted bot's own token."
            return False, f"Process exited with code {code}. {tail}"
        log_handle.write(f"\n✅ Process started (PID {proc.pid})\n")
        log_handle.flush()
        return True, f"PID {proc.pid}"
    except Exception as exc:
        logger.exception("start_bot_process #%s failed", bot_id)
        try:
            log_handle.close()
        except Exception:
            pass
        return False, str(exc)[:300]


def stop_bot_process(bot_id: int) -> bool:
    bot_id = int(bot_id)
    proc = _running.get(bot_id)
    if proc is None:
        return False
    stopped = False
    try:
        if proc.poll() is None:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True, timeout=15, check=False,
                )
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:
                    proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        stopped = True
    except Exception:
        logger.exception("stop_bot_process #%s failed", bot_id)
    finally:
        _running.pop(bot_id, None)
        handle = _log_handles.pop(bot_id, None)
        if handle:
            try:
                handle.close()
            except Exception:
                pass
    return stopped


def is_process_running(pid: int) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def get_bot_log(bot_id: int, lines: int = 40) -> str:
    log_path = Path(config.LOGS_DIR) / f"bot_{int(bot_id)}.log"
    if not log_path.exists():
        return "(no log yet)"
    try:
        return "\n".join(log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except Exception as exc:
        return f"(log read error: {exc})"


async def start_bot_worker(bot_id: int) -> bool:
    b = await get_bot(bot_id)
    if not b:
        return False
    folder = b.get("file_path") or ""
    ok, msg = start_bot_process(bot_id, folder, b.get("original_filename") or "")
    if ok:
        proc = _running.get(int(bot_id))
        await update_bot_status(bot_id, "running", pid=proc.pid if proc else None, last_error="")
        return True
    await update_bot_status(bot_id, "error", last_error=msg, pid=None)
    return False


async def stop_bot_worker(bot_id: int) -> bool:
    stop_bot_process(bot_id)
    await update_bot_status(bot_id, "stopped", pid=None)
    return True


async def stop_user_bots(user_id: int) -> int:
    bots = await get_user_bots(user_id)
    count = 0
    for bot in bots:
        if (bot.get("status") or "") == "running":
            await stop_bot_worker(int(bot["id"]))
            count += 1
    return count


async def start_user_bots(user_id: int) -> int:
    bots = await get_user_bots(user_id)
    count = 0
    for bot in bots:
        if (bot.get("status") or "") in ("approved", "stopped", "error"):
            if await start_bot_worker(int(bot["id"])):
                count += 1
    return count


async def start_all_workers() -> int:
    """Restart previously running/approved bots only while their owner's plan is active."""
    from database import user_has_active_plan
    bots = await get_all_bots()
    count = 0
    for bot in bots:
        status = bot.get("status") or ""
        if status not in ("running", "approved"):
            continue
        uid = int(bot.get("user_id") or 0)
        try:
            if not await user_has_active_plan(uid):
                if status == "running":
                    await stop_bot_worker(int(bot["id"]))
                continue
            if await start_bot_worker(int(bot["id"])):
                count += 1
        except Exception:
            logger.exception("Auto-start failed for bot #%s", bot.get("id"))
    return count


async def stop_all_workers():
    for bid in list(_running):
        stop_bot_process(bid)


def delete_bot_files(bot_id: int, file_path: str = None):
    stop_bot_process(bot_id)
    if file_path:
        path = Path(file_path)
        try:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.is_file():
                path.unlink(missing_ok=True)
        except Exception:
            logger.exception("Could not delete hosted files for bot #%s", bot_id)
    log_path = Path(config.LOGS_DIR) / f"bot_{int(bot_id)}.log"
    log_path.unlink(missing_ok=True)
    runtime, _ = _runtime_paths(bot_id)
    shutil.rmtree(runtime, ignore_errors=True)
