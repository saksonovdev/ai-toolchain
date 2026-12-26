"""Локальные манифесты рабочей копии. Схему проверяет вызывающая команда."""

import contextlib
import ctypes
from decimal import Decimal, InvalidOperation
import errno
import fcntl
import json
import os
import re
import secrets
import signal
import stat
import subprocess
import sys


MANIFEST = "manifest.json"
LOCK = "manifest.json.lock"
FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK
SERVICE = re.compile(r"[a-z][a-z0-9_-]{0,62}")
INSTRUCTION = re.compile(r"(?:[a-zA-Z0-9_-]+/)+instructions\.md")


class Failure(Exception):
    pass


class VersionChanged(Failure):
    """Версия файла по имени отличается от проверенной."""


@contextlib.contextmanager
def storage_errors():
    try:
        yield
    except (OSError, subprocess.SubprocessError):
        raise Failure(
            "Не удалось проверить или сохранить локальные данные. "
            "Проверьте права доступа и отсутствие символических ссылок."
        ) from None


def git(*args):
    return subprocess.run(
        ["/usr/bin/git", "-c", "core.fsmonitor=false", *args],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={
            "PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        },
        timeout=15, check=False,
    )


def require_checkout():
    root = git("rev-parse", "--show-prefix")
    if root.returncode or root.stdout != b"\n":
        raise Failure("Запустите команду из корня рабочей копии Git.")
    entries = git("ls-files", "-z", "--cached")
    if entries.returncode:
        raise Failure("Не удалось проверить индекс Git.")
    if any(path.split(b"/", 1)[0].lower() == b".local" for path in entries.stdout.split(b"\0")):
        raise Failure("Git уже отслеживает данные в .local/. Проверьте индекс.")
    # Для существующего каталога завершающий слеш даёт ложный успех
    # при правиле /.local/* с исключениями для отдельных файлов.
    paths = (".local",) if at(None, ".local") else (".local/", ".local/config/")
    for path in paths:
        if git("check-ignore", "-q", "--", path).returncode:
            raise Failure("Добавьте /.local/ в .gitignore.")


def extended_acl(fd):
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    ptr = ctypes.c_void_p
    lib.acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.acl_get_fd_np.restype = ptr
    lib.acl_get_entry.argtypes = [ptr, ctypes.c_int, ctypes.POINTER(ptr)]
    lib.acl_free.argtypes = [ptr]
    ctypes.set_errno(0)
    acl = lib.acl_get_fd_np(fd, 0x100)  # ACL_TYPE_EXTENDED
    if not acl:
        if ctypes.get_errno() == errno.ENOENT:
            return False
        raise Failure("Не удалось проверить ACL локальных данных.")
    try:
        ctypes.set_errno(0)
        result = lib.acl_get_entry(acl, 0, ctypes.byref(ptr()))  # ACL_FIRST_ENTRY
        if result == 0:
            return True
        if result == -1 and ctypes.get_errno() == errno.EINVAL:
            return False
        raise Failure("Не удалось проверить ACL локальных данных.")
    finally:
        lib.acl_free(acl)


def checked(fd, *, directory=False, private=True, manifest_parent=None):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o7022:
        raise Failure("Проверьте владельца и запретите постороннюю запись в локальные данные.")
    if not directory:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise Failure("Нужен обычный файл без дополнительных ссылок.")
        if private and stat.S_IMODE(info.st_mode) != 0o600:
            raise Failure("Установите режим 0600 для локального файла.")
    if sys.platform == "darwin" and extended_acl(fd):
        raise Failure("Обнаружен расширенный ACL. Проверьте права и наследование ACL.")
    if not directory and info.st_nlink == 0:
        # При атомарной замене между open и fstat дескриптор ещё указывает на старый файл.
        if manifest_parent is not None:
            current = at(manifest_parent, MANIFEST)
            if current and stat.S_ISREG(current.st_mode) and not os.path.samestat(info, current):
                raise VersionChanged("Манифест заменён. Повторите чтение.")
        raise Failure("Открытый файл удалён. Проверьте локальные данные.")
    return info


@contextlib.contextmanager
def directory(parts, *, create=False):
    """Не разрешаем ссылки даже в промежуточных компонентах пути."""
    with contextlib.ExitStack() as stack:
        parent = None
        for name in (".", *parts):
            if create and parent is not None:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, 0o700, dir_fd=parent)
            try:
                parent = os.open(name, os.O_RDONLY | os.O_DIRECTORY | FLAGS, dir_fd=parent)
            except FileNotFoundError:
                if create:
                    raise
                yield None
                return
            stack.callback(os.close, parent)
            checked(parent, directory=True)
        yield parent


def at(parent, name):
    try:
        return os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None


def identity(info):
    return (info.st_dev, info.st_ino) if info else None


def version(info):
    if info:
        return identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns
    return None


def unchanged(parent, name, expected):
    if version(at(parent, name)) != version(expected):
        raise VersionChanged("Локальные данные изменились. Повторите настройку.")


def remove_own(parent, name, original):
    if identity(at(parent, name)) == identity(original):
        os.unlink(name, dir_fd=parent)


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def encode(cfg):
    try:
        if not isinstance(cfg, dict):
            raise ValueError
        return (json.dumps(cfg, indent=2, allow_nan=False) + "\n").encode()
    except (ValueError, TypeError, RecursionError):
        raise Failure("Проверьте формат JSON локального манифеста.") from None


def checked_float(text):
    # Не перезаписывать свободные поля, если JSON изменит значение числа.
    value = float(text)
    if Decimal(str(value)) != Decimal(text):
        raise ValueError
    return value


def decode(data):
    try:
        cfg = json.loads(data.decode("utf-8"), object_pairs_hook=unique_fields,
                         parse_float=checked_float)
    except (ValueError, InvalidOperation, RecursionError):
        raise Failure("Проверьте формат JSON, точность чисел и уникальность полей манифеста.") from None
    encode(cfg)  # Отклоняем также NaN, Infinity и переполнение при чтении числа.
    return cfg


@contextlib.contextmanager
def temporary(parent, data):
    name = ".tmp." + secrets.token_hex(16)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | FLAGS, 0o600, dir_fd=parent)
    with os.fdopen(fd, "wb") as stream:
        original = os.fstat(fd)
        try:
            os.fchmod(fd, 0o600)
            checked(fd)
            stream.write(data)
            stream.flush()
            os.fsync(fd)
            yield name, checked(fd)
        finally:
            remove_own(parent, name, original)


def publish_new(parent, source, target):
    # linkat не заменит файл, появившийся после проверки.
    os.link(source, target, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)


class Pending:
    def __init__(self, store, previous, lock, temp):
        self.store = store
        self.previous = previous
        self.lock = lock
        self.temp = temp
        self.installed = False

    def install(self):
        with storage_errors():
            parent = self.store.check_write(self.previous, self.lock)
            name, info = self.temp
            unchanged(parent, name, info)
            # Обработчик отмены должен знать, нужно ли удалять новую запись Keychain.
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
            try:
                if self.previous is None:
                    publish_new(parent, name, MANIFEST)
                else:
                    os.replace(name, MANIFEST, src_dir_fd=parent, dst_dir_fd=parent)
                self.installed = True
                if self.previous is None:
                    remove_own(parent, name, info)
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)


class Store:
    def __init__(self, service):
        if not isinstance(service, str) or not SERVICE.fullmatch(service):
            raise Failure("Недопустимое имя интеграции.")
        self.parts = (".local", "config", service)

    def snapshot(self):
        with storage_errors():
            require_checkout()
        with storage_errors(), directory(self.parts) as parent:
            if parent is None or at(parent, MANIFEST) is None:
                return None, None
            fd = os.open(MANIFEST, os.O_RDONLY | FLAGS, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                info = checked(fd, manifest_parent=parent)
                data = stream.read()
                unchanged(parent, MANIFEST, info)
                return decode(data), info

    @contextlib.contextmanager
    def locked(self):
        with contextlib.ExitStack() as stack:
            with storage_errors():
                with directory(self.parts) as current:
                    require_checkout()
                parent = stack.enter_context(directory(self.parts, create=True))
                if current is None:
                    require_checkout()
                try:
                    fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | FLAGS, 0o600, dir_fd=parent)
                except FileExistsError:
                    fd = os.open(LOCK, os.O_RDONLY | FLAGS, dir_fd=parent)
                stack.callback(os.close, fd)
                info = checked(fd)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise Failure(f"Хранилище {self.parts[-1]} занято в другом процессе. "
                                  "Дождитесь завершения записи.") from None
                unchanged(parent, LOCK, info)
            yield parent, fd, info

    def check_write(self, previous, lock):
        parent, fd, info = lock
        require_checkout()
        with directory(self.parts) as current:
            if current is None or not os.path.samestat(os.fstat(parent), os.fstat(current)):
                raise Failure("Каталог настроек изменился. Повторите настройку.")
        checked(fd)
        unchanged(parent, LOCK, info)
        unchanged(parent, MANIFEST, previous)
        return parent

    @contextlib.contextmanager
    def stage(self, cfg, previous, lock):
        with storage_errors():
            parent = self.check_write(previous, lock)
            with temporary(parent, encode(cfg)) as temp:
                yield Pending(self, previous, lock, temp)

    def instruction_parts(self, relative):
        if not isinstance(relative, str) or not INSTRUCTION.fullmatch(relative):
            raise Failure("Проверьте путь к инструкции.")
        return (*self.parts, "instructions", *relative.split("/")[:-1])

    def check_instruction(self, relative):
        parts = self.instruction_parts(relative)
        with storage_errors(), directory(parts) as parent:
            require_checkout()
            return parent is not None and check_existing(parent)

    def create_instruction(self, relative, data_bytes):
        parts = self.instruction_parts(relative)
        with storage_errors():
            fresh = at(None, ".local") is None
            require_checkout()
            with directory(parts, create=True) as parent:
                if fresh:
                    require_checkout()
                if check_existing(parent):
                    return
                with temporary(parent, data_bytes) as (name, info):
                    unchanged(parent, name, info)
                    try:
                        publish_new(parent, name, "instructions.md")
                    except FileExistsError:
                        if not check_existing(parent):
                            raise


def check_existing(parent):
    name = "instructions.md"
    if at(parent, name) is None:
        return False
    fd = os.open(name, os.O_RDONLY | FLAGS, dir_fd=parent)
    try:
        unchanged(parent, name, checked(fd, private=False))
        return True
    finally:
        os.close(fd)
