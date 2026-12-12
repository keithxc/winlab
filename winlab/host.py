"""Cross-platform host guards, firmware discovery, QMP, and SSH/SCP for winlab."""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import time

GIB = 1024 ** 3
MIB = 1024 ** 2
SCHEMA_VERSION = 1
VM_PROCESS_PREFIXES = ('qemu-system-', 'qemu-kvm', 'emulator')
VM_PROCESS_EXACT = {'VirtualBoxVM', 'VBoxHeadless'}
STANDING_DAEMON_MARKERS = (
    'org.nixos.linux-builder',
    '/var/lib/linux-builder/',
)


def _is_ignored_daemon(cmdline_text):
    for marker in STANDING_DAEMON_MARKERS:
        if marker in cmdline_text:
            return True
    extra = os.environ.get('WINLAB_IGNORE_VM_SUBSTR', '').strip()
    if extra:
        for tok in (t.strip() for t in extra.split(',') if t.strip()):
            if tok in cmdline_text:
                return True
    return False


class LabError(RuntimeError):
    """Fail-closed error raised by winlab guards or runtime checks."""


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def run_id(prefix='run'):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')
    return f'{prefix}-{stamp}-{os.getpid()}'


def host_os():
    sys_name = platform.system().lower()
    if sys_name == 'darwin':
        return 'darwin'
    if sys_name == 'linux':
        return 'linux'
    return sys_name


def host_arch():
    m = platform.machine().lower()
    if m in ('arm64', 'aarch64'):
        return 'arm64'
    if m in ('x86_64', 'amd64'):
        return 'x86_64'
    return m


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.new')
    tmp.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
    tmp.replace(path)


def digest_file(path, algorithm='sha256'):
    h = hashlib.new(algorithm)
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(4 * MIB), b''):
            h.update(chunk)
    return h.hexdigest()


def default_root(arch=None):
    env_root = os.environ.get('WINLAB_ROOT', '').strip()
    if env_root:
        return Path(env_root).expanduser()
    target_arch = arch or host_arch()
    if host_os() == 'darwin':
        return Path.home() / 'Library/Application Support/winlab' / f'windows-{target_arch}'
    xdg = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share')).expanduser()
    return xdg / 'winlab' / f'windows-{target_arch}'


def validate_root(root, allowed_parent=None):
    root = Path(root).expanduser()
    if not root.is_absolute():
        raise LabError(f'Lab root must be absolute: {root}')
    if allowed_parent:
        parent = Path(allowed_parent).expanduser()
        if root == parent or not root.is_relative_to(parent):
            raise LabError(f'Lab root must be strictly below {parent}: {root}')
    for candidate in (root, *root.parents):
        if candidate.is_symlink():
            raise LabError(f'Symlink ancestor refused in lab root: {candidate}')
    return root


def socket_dir(run_tag, lab_root=None):
    env_base = os.environ.get('WINLAB_SOCKET_DIR', '').strip()
    if env_base:
        parent = Path(env_base).expanduser()
    elif lab_root and len(str(Path(lab_root) / 'sockets/12345678/spice.sock')) < 96:
        parent = Path(lab_root) / 'sockets'
    else:
        parent = Path(os.environ.get('TMPDIR', '/tmp')) / f'winlab-sock-{os.getuid()}'
    short = hashlib.sha256(run_tag.encode('utf-8')).hexdigest()[:8]
    path = parent / short
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _darwin_boot_time():
    out = subprocess.check_output(['sysctl', '-n', 'kern.boottime'], text=True).strip()
    match = re.search(r'sec\s*=\s*(\d+)', out)
    return match.group(1) if match else out


def proc_identity(pid, proc_root='/proc'):
    if host_os() == 'linux':
        root = Path(proc_root)
        try:
            text = (root / str(pid) / 'stat').read_text(encoding='utf-8')
            fields = text[text.rfind(')') + 2:].split()
            if fields[0] == 'Z':
                return None
            boot_id = (root / 'sys/kernel/random/boot_id').read_text(encoding='utf-8').strip()
            return {'pid': int(pid), 'start_ticks': fields[19], 'boot_id': boot_id}
        except (FileNotFoundError, ProcessLookupError, IndexError, ValueError):
            return None
    try:
        res = subprocess.run(
            ['ps', '-o', 'state=,lstart=', '-p', str(int(pid))],
            text=True, capture_output=True, check=False,
        )
        line = res.stdout.strip()
        if res.returncode != 0 or not line:
            return None
        parts = line.split(None, 1)
        if parts[0].startswith('Z'):
            return None
        return {
            'pid': int(pid),
            'start_ticks': parts[1].strip() if len(parts) > 1 else '',
            'boot_id': _darwin_boot_time(),
        }
    except OSError:
        return None


def proc_alive(record, proc_root='/proc'):
    if not record or 'pid' not in record:
        return False
    cur = proc_identity(record['pid'], proc_root=proc_root)
    return cur == {k: record.get(k) for k in ('pid', 'start_ticks', 'boot_id')}


def active_machines(proc_root='/proc'):
    found = []
    if host_os() == 'linux':
        root = Path(proc_root)
        if not root.is_dir():
            return found
        for entry in root.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                args = (entry / 'cmdline').read_bytes().split(b'\0')
                if not args or not args[0]:
                    continue
                exe = Path(os.fsdecode(args[0])).name
                bare = exe.lstrip('.')
                is_vm = (
                    bare.startswith(VM_PROCESS_PREFIXES)
                    or bare in VM_PROCESS_EXACT
                    or (bare == 'tart' and b'run' in args)
                )
                if is_vm and not _is_ignored_daemon(' '.join(os.fsdecode(a) for a in args)):
                    ident = proc_identity(int(entry.name), proc_root=proc_root)
                    if ident:
                        found.append({'pid': int(entry.name), 'executable': exe, 'identity': ident})
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
        return found

    res = subprocess.run(['ps', '-ww', '-axo', 'pid=,args='], text=True, capture_output=True, check=False)
    for line in res.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        tokens = parts[1].split()
        exe = Path(tokens[0]).name
        bare = exe.lstrip('.')
        is_vm = (
            bare.startswith(VM_PROCESS_PREFIXES)
            or bare in VM_PROCESS_EXACT
            or (bare == 'tart' and 'run' in tokens[1:])
        )
        if is_vm and not _is_ignored_daemon(parts[1]):
            ident = proc_identity(pid)
            if ident:
                found.append({'pid': pid, 'executable': exe, 'identity': ident})
    return found


def parse_vm_stat_available(vm_stat_output):
    page_size = 16384
    m = re.search(r'page size of (\d+) bytes', vm_stat_output)
    if m:
        page_size = int(m.group(1))
    counts = {}
    for line in vm_stat_output.splitlines():
        if ':' not in line:
            continue
        key, val = line.split(':', 1)
        digits = val.strip().rstrip('.').strip()
        if digits.isdigit():
            counts[key.strip()] = int(digits)
    avail_pages = (
        counts.get('Pages free', 0)
        + counts.get('Pages inactive', 0)
        + counts.get('Pages speculative', 0)
        + counts.get('Pages purgeable', 0)
    )
    return avail_pages * page_size


def mem_available_bytes(meminfo_path='/proc/meminfo'):
    if host_os() == 'linux' or Path(meminfo_path).is_file():
        text = Path(meminfo_path).read_text(encoding='utf-8')
        for line in text.splitlines():
            if line.startswith('MemAvailable:'):
                return int(line.split()[1]) * 1024
        raise LabError(f'MemAvailable not found in {meminfo_path}')
    out = subprocess.check_output(['vm_stat'], text=True)
    return parse_vm_stat_available(out)


def check_memory_budget(vm_memory_mib, meminfo_path='/proc/meminfo'):
    avail = mem_available_bytes(meminfo_path)
    required = max(12 * GIB, int(vm_memory_mib) * MIB + 6 * GIB)
    if avail < required:
        raise LabError(
            f'Insufficient host memory: available {avail / GIB:.2f} GiB < '
            f'required {required / GIB:.2f} GiB for {vm_memory_mib} MiB VM'
        )
    return avail


def pick_free_port(preferred=None, strict=True):
    candidates = [preferred] if preferred else []
    candidates.append(0)
    for port in candidates:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(('127.0.0.1', port))
                return s.getsockname()[1]
            except OSError:
                if strict and preferred and port == preferred:
                    raise LabError(f'Local TCP port 127.0.0.1:{preferred} is already in use')
    raise LabError('Unable to reserve a free localhost TCP port')


def port_is_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(('127.0.0.1', int(port)))
            return True
        except OSError:
            return False


@contextlib.contextmanager
def reserve_locks(paths):
    unique = []
    seen = set()
    for p in paths:
        if not p:
            continue
        rp = Path(p).expanduser()
        if str(rp) not in seen:
            seen.add(str(rp))
            unique.append(rp)
    wait_s = max(0, int(os.environ.get('WINLAB_LOCK_WAIT', '0') or '0'))
    deadline = time.monotonic() + wait_s
    with contextlib.ExitStack() as stack:
        for p in unique:
            p.parent.mkdir(parents=True, exist_ok=True)
            handle = stack.enter_context(p.open('a+'))
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise LabError(f'Another owner holds lock {p}') from exc
                    time.sleep(2)
        yield


def host_lock_path(explicit=None):
    if explicit:
        return Path(explicit).expanduser()
    env_lock = os.environ.get('WINLAB_HOST_LOCK', '').strip()
    if env_lock:
        return Path(env_lock).expanduser()
    return None


def find_qemu_binary(arch):
    exe = 'qemu-system-aarch64' if arch == 'arm64' else 'qemu-system-x86_64'
    found = shutil.which(exe)
    if found:
        return Path(found)
    raise LabError(f'Required QEMU binary not found in PATH: {exe}')


def _qemu_share_dirs(arch):
    dirs = []
    exe = 'qemu-system-aarch64' if arch == 'arm64' else 'qemu-system-x86_64'
    found = shutil.which(exe)
    if found:
        real = Path(found).resolve()
        dirs.append(real.parent.parent / 'share/qemu')
    dirs += [
        Path('/run/current-system/sw/share/qemu'),
        Path('/run/libvirt/nix-ovmf'),
        Path('/usr/share/OVMF'),
        Path('/usr/share/AAVMF'),
        Path('/usr/share/qemu'),
        Path('/opt/homebrew/share/qemu'),
    ]
    return dirs


def find_firmware(arch):
    if arch == 'arm64':
        code_env = os.environ.get('WINLAB_UEFI_CODE', '')
        vars_env = os.environ.get('WINLAB_UEFI_VARS', '')
        code_names = ('edk2-aarch64-code.fd', 'AAVMF_CODE.fd', 'QEMU_EFI.fd')
        vars_names = ('edk2-arm-vars.fd', 'AAVMF_VARS.fd')
    else:
        code_env = os.environ.get('WINLAB_UEFI_CODE') or os.environ.get('WINVM_OVMF_CODE', '')
        vars_env = os.environ.get('WINLAB_UEFI_VARS') or os.environ.get('WINVM_OVMF_VARS', '')
        code_names = ('edk2-x86_64-secure-code.fd', 'OVMF_CODE_4M.secboot.fd', 'OVMF_CODE.fd')
        vars_names = ('edk2-i386-vars.fd', 'OVMF_VARS_4M.ms.fd', 'OVMF_VARS.fd')

    code_path = Path(code_env) if code_env and Path(code_env).is_file() else None
    vars_path = Path(vars_env) if vars_env and Path(vars_env).is_file() else None
    for d in _qemu_share_dirs(arch):
        if not d.is_dir():
            continue
        if not code_path:
            for name in code_names:
                if (d / name).is_file():
                    code_path = d / name
                    break
        if not vars_path:
            for name in vars_names:
                if (d / name).is_file():
                    vars_path = d / name
                    break
    if not code_path:
        raise LabError(f'UEFI firmware code image not found for arch={arch}')
    if not vars_path:
        raise LabError(f'UEFI NVRAM vars template not found for arch={arch}')
    return code_path, vars_path


def find_swtpm(lab_root=None):
    from_path = shutil.which('swtpm')
    if from_path:
        return Path(from_path)
    if lab_root:
        cached = Path(lab_root) / 'cache/tools/swtpm/bin/swtpm'
        if cached.is_file() and os.access(cached, os.X_OK):
            return cached
    raise LabError('swtpm not found in PATH or lab cache')


class QMPClient:
    """Minimal synchronous QMP client for powerdown, key injection, and screendump."""

    def __init__(self, sock_path, timeout=8):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        try:
            self.sock.connect(str(sock_path))
            self.stream = self.sock.makefile('rwb', buffering=0)
            self._read_message()
            self.command('qmp_capabilities')
        except BaseException:
            self.close()
            raise

    def _read_message(self):
        line = self.stream.readline()
        if not line:
            raise LabError('QMP socket closed unexpectedly')
        return json.loads(line.decode('utf-8'))

    def command(self, name, arguments=None):
        payload = {'execute': name}
        if arguments:
            payload['arguments'] = arguments
        self.stream.write((json.dumps(payload) + '\n').encode('utf-8'))
        while True:
            msg = self._read_message()
            if 'event' in msg:
                continue
            if 'error' in msg:
                raise LabError(f"QMP {name} failed: {msg['error']}")
            return msg.get('return')

    def close(self):
        if hasattr(self, 'stream'):
            try:
                self.stream.close()
            except OSError:
                pass
        try:
            self.sock.close()
        except OSError:
            pass


def ensure_lab_keypair(lab_root):
    key_dir = Path(lab_root) / 'sources/keys'
    key_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(key_dir, 0o700)
    priv = key_dir / 'lab_ed25519'
    pub = key_dir / 'lab_ed25519.pub'
    if not priv.is_file() or not pub.is_file():
        subprocess.run(
            ['ssh-keygen', '-t', 'ed25519', '-N', '', '-C', 'winlab-guest-key', '-f', str(priv)],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        os.chmod(priv, 0o600)
        os.chmod(pub, 0o644)
    return priv, pub


def ssh_base_args(port, key_path, known_hosts_path, connect_timeout=8):
    args = [
        '-o', 'BatchMode=yes',
        '-o', f'ConnectTimeout={int(connect_timeout)}',
        '-o', 'StrictHostKeyChecking=accept-new',
        '-o', f'UserKnownHostsFile={known_hosts_path}',
        '-o', 'ServerAliveInterval=15',
        '-o', 'ServerAliveCountMax=4',
        '-p', str(int(port)),
    ]
    if key_path:
        args += ['-o', 'IdentitiesOnly=yes', '-i', str(key_path)]
    return args


def ssh_run(port, key_path, known_hosts_path, command, user='tmp', timeout=300, check=False):
    argv = ['ssh', *ssh_base_args(port, key_path, known_hosts_path), f'{user}@127.0.0.1', command]
    return subprocess.run(
        argv, text=True, encoding='utf-8', errors='replace',
        capture_output=True, timeout=timeout, check=check,
    )


def scp_to_guest(port, key_path, known_hosts_path, local_path, remote_path, user='tmp', timeout=300):
    base = [
        '-r',
        '-o', 'BatchMode=yes',
        '-o', 'ConnectTimeout=10',
        '-o', 'StrictHostKeyChecking=accept-new',
        '-o', f'UserKnownHostsFile={known_hosts_path}',
        '-P', str(int(port)),
    ]
    if key_path:
        base += ['-o', 'IdentitiesOnly=yes', '-i', str(key_path)]
    argv = ['scp', *base, str(local_path), f'{user}@127.0.0.1:{remote_path}']
    return subprocess.run(
        argv, text=True, encoding='utf-8', errors='replace',
        capture_output=True, timeout=timeout, check=True,
    )


def scp_from_guest(port, key_path, known_hosts_path, remote_path, local_path, user='tmp', timeout=300):
    base = [
        '-r',
        '-o', 'BatchMode=yes',
        '-o', 'ConnectTimeout=10',
        '-o', 'StrictHostKeyChecking=accept-new',
        '-o', f'UserKnownHostsFile={known_hosts_path}',
        '-P', str(int(port)),
    ]
    if key_path:
        base += ['-o', 'IdentitiesOnly=yes', '-i', str(key_path)]
    argv = ['scp', *base, f'{user}@127.0.0.1:{remote_path}', str(local_path)]
    return subprocess.run(
        argv, text=True, encoding='utf-8', errors='replace',
        capture_output=True, timeout=timeout, check=True,
    )


def wait_for_ssh(
    port,
    key_path,
    known_hosts_path,
    vm_proc,
    user='tmp',
    timeout=240,
    cancel_event=None,
    progress_cb=None,
):
    start = time.monotonic()
    deadline = start + timeout
    last_err = 'no response yet'
    next_log = start + 30
    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            raise LabError('Launch cancelled by user')
        if vm_proc.poll() is not None:
            raise LabError(f'QEMU exited before SSH became ready (rc={vm_proc.returncode})')
        try:
            res = ssh_run(port, key_path, known_hosts_path, 'echo WINLAB_READY', user=user, timeout=10)
            if res.returncode == 0 and 'WINLAB_READY' in res.stdout:
                return True
            last_err = f'rc={res.returncode} stderr={res.stderr.strip()!r} stdout={res.stdout.strip()!r}'
        except subprocess.TimeoutExpired:
            last_err = 'ssh probe timed out (10s)'
        now = time.monotonic()
        elapsed = int(now - start)
        if progress_cb is not None:
            progress_cb(elapsed, timeout, last_err)
        if now >= next_log:
            print(f'[winlab] waiting for SSH ({elapsed}s/{timeout}s): {last_err}', file=sys.stderr, flush=True)
            next_log = now + 30
        for _ in range(4):
            if cancel_event is not None and cancel_event.is_set():
                raise LabError('Launch cancelled by user')
            if vm_proc.poll() is not None:
                break
            time.sleep(0.5)
    raise LabError(f'Timed out after {timeout}s waiting for guest SSH on 127.0.0.1:{port} ({last_err})')
