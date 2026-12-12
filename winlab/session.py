"""Supervised Windows 11 VM lifecycle, overlays, and Session-1 task runner."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from winlab.host import (
    LabError,
    QMPClient,
    active_machines,
    atomic_json,
    check_memory_budget,
    digest_file,
    find_firmware,
    find_qemu_binary,
    find_swtpm,
    host_arch,
    host_lock_path,
    pick_free_port,
    port_is_free,
    proc_alive,
    proc_identity,
    reserve_locks,
    scp_to_guest,
    socket_dir,
    ssh_run,
    utc_now,
    wait_for_ssh,
)
from winlab.qemu_builder import build_qemu_command, default_disk_bus, default_nic_model, default_use_tpm


def baseline_paths(lab_root):
    base = Path(lab_root) / 'sources/baseline'
    return {
        'dir': base,
        'disk': base / 'baseline.qcow2',
        'staged': base / 'staged.qcow2',
        'vars': base / 'vars.fd',
        'tpm': base / 'tpm',
        'manifest': base / 'manifest.json',
    }


def load_baseline_manifest(lab_root, verify_digests=True):
    bp = baseline_paths(lab_root)
    if not bp['manifest'].is_file():
        raise LabError(f"Sealed baseline manifest missing: {bp['manifest']} (run install-iso or import-base & seal)")
    manifest = json.loads(bp['manifest'].read_text(encoding='utf-8'))
    for key in ('disk', 'vars'):
        if not bp[key].is_file():
            raise LabError(f'Sealed baseline missing {key}: {bp[key]}')
    if not bp['tpm'].is_dir():
        raise LabError(f"Sealed baseline missing TPM state: {bp['tpm']}")
    if verify_digests:
        if (bp['disk'].stat().st_mode & 0o222) != 0:
            raise LabError(f"Baseline disk must be read-only (0444): {bp['disk']}")
        if digest_file(bp['vars']) != manifest.get('vars_sha256'):
            raise LabError('Baseline vars.fd SHA-256 mismatch against manifest')
        expected_size = manifest.get('baseline_size')
        if expected_size is not None and bp['disk'].stat().st_size != expected_size:
            raise LabError('Baseline disk size mismatch against manifest')
    manifest.setdefault('arch', host_arch())
    manifest.setdefault('disk_bus', default_disk_bus(manifest['arch']))
    manifest.setdefault('nic_model', default_nic_model(manifest['arch']))
    return manifest


def create_release_overlay(lab_root, run_dir):
    bp = baseline_paths(lab_root)
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    disk = run_dir / 'overlay.qcow2'
    subprocess.run(
        ['qemu-img', 'create', '-f', 'qcow2', '-F', 'qcow2', '-b', str(bp['disk']), str(disk)],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    vars_fd = run_dir / 'vars.fd'
    shutil.copy2(bp['vars'], vars_fd)
    os.chmod(vars_fd, 0o600)
    tpm_dir = run_dir / 'tpm'
    if tpm_dir.exists():
        shutil.rmtree(tpm_dir)
    shutil.copytree(bp['tpm'], tpm_dir)
    os.chmod(tpm_dir, 0o700)
    for item in tpm_dir.rglob('*'):
        if item.is_file():
            os.chmod(item, 0o600)
    return disk, vars_fd, tpm_dir


def ensure_dev_overlay(lab_root):
    bp = baseline_paths(lab_root)
    dev_dir = Path(lab_root) / 'work/dev'
    dev_dir.mkdir(parents=True, exist_ok=True)
    disk = dev_dir / 'dev.qcow2'
    vars_fd = dev_dir / 'vars.fd'
    tpm_dir = dev_dir / 'tpm'
    if not disk.is_file():
        subprocess.run(
            ['qemu-img', 'create', '-f', 'qcow2', '-F', 'qcow2', '-b', str(bp['disk']), str(disk)],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    if not vars_fd.is_file():
        shutil.copy2(bp['vars'], vars_fd)
        os.chmod(vars_fd, 0o600)
    if not tpm_dir.is_dir():
        shutil.copytree(bp['tpm'], tpm_dir)
        os.chmod(tpm_dir, 0o700)
        for item in tpm_dir.rglob('*'):
            if item.is_file():
                os.chmod(item, 0o600)
    return disk, vars_fd, tpm_dir


def ps_encode(script_text):
    return base64.b64encode(script_text.encode('utf-16le')).decode('ascii')


class WinVMSession:
    """Own one locked QEMU + swtpm Windows 11 guest with identity-verified teardown."""

    def __init__(
        self,
        *,
        lab_root,
        run_tag,
        disk_path,
        vars_path,
        tpm_dir,
        mode,
        key_path,
        arch=None,
        guest_user='tmp',
        cpus=6,
        memory_mib=8192,
        cpu_affinity='0-5',
        disk_bus=None,
        nic_model=None,
        use_tpm=None,
        net_mode='restricted',
        display='none',
        ssh_port=None,
        rdp_port=None,
        vnc_port=None,
        usb_host=None,
        cdroms=(),
        boot_timeout=240,
        shutdown_timeout=60,
        wait_ssh=True,
        boot_key_pulses=False,
        host_lock=None,
        cleanup_work_dir=None,
        cancel_event=None,
        progress_cb=None,
        strict_rdp_port=True,
    ):
        self.lab_root = Path(lab_root)
        self.run_tag = run_tag
        self.arch = arch or host_arch()
        self.disk_path = Path(disk_path)
        self.vars_path = Path(vars_path)
        self.tpm_dir = Path(tpm_dir)
        self.mode = mode
        self.key_path = Path(key_path) if key_path else None
        self.guest_user = guest_user
        self.cpus = cpus
        self.memory_mib = memory_mib
        self.cpu_affinity = cpu_affinity
        self.disk_bus = disk_bus or default_disk_bus(self.arch)
        self.nic_model = nic_model or default_nic_model(self.arch)
        self.use_tpm = default_use_tpm(self.arch) if use_tpm is None else bool(use_tpm)
        self.net_mode = net_mode
        self.display = display
        self.preferred_ssh_port = ssh_port
        self.preferred_rdp_port = rdp_port
        self.preferred_vnc_port = vnc_port
        self.usb_host = usb_host
        self.cdroms = tuple(Path(c) for c in cdroms)
        self.boot_timeout = boot_timeout
        self.shutdown_timeout = shutdown_timeout
        self.wait_ssh = wait_ssh
        self.boot_key_pulses = boot_key_pulses
        self.host_lock = host_lock_path(host_lock)
        self.cleanup_work_dir = Path(cleanup_work_dir) if cleanup_work_dir else None
        self.cancel_event = cancel_event
        self.progress_cb = progress_cb
        self.strict_rdp_port = bool(strict_rdp_port)

        self.evidence_dir = self.lab_root / 'evidence' / run_tag
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        (self.lab_root / 'evidence/.keep').touch()
        self.known_hosts = self.lab_root / 'sources/keys/known_hosts'
        self.known_hosts.parent.mkdir(parents=True, exist_ok=True)
        self.socks = socket_dir(run_tag, lab_root=self.lab_root)
        self.tpm_sock = (self.socks / 'tpm.sock') if self.use_tpm else None
        self.qmp_sock = self.socks / 'qmp.sock'
        self.spice_sock = (self.socks / 'spice.sock') if display == 'spice' else None
        self.ssh_port = None
        self.rdp_port = None
        self.vnc_port = None
        self._lock_cm = None
        self._swtpm_proc = None
        self._qemu_proc = None
        self._swtpm_log_f = None
        self._qemu_log_f = None
        self.state = {
            'run_id': run_tag,
            'arch': self.arch,
            'mode': mode,
            'disk_bus': self.disk_bus,
            'nic_model': self.nic_model,
            'net_mode': net_mode,
            'display': display,
            'cpus': cpus,
            'memory_mib': memory_mib,
            'started_utc': utc_now(),
        }

    def _save_state(self):
        atomic_json(self.evidence_dir / 'session.json', self.state)
        atomic_json(self.lab_root / 'evidence/latest.json', self.state)

    def _pulse_boot_keys(self):
        for _ in range(12):
            time.sleep(1)
            if self._qemu_proc.poll() is not None:
                return
            if not self.qmp_sock.exists():
                continue
            try:
                qmp = QMPClient(self.qmp_sock, timeout=4)
                try:
                    qmp.command('send-key', {'keys': [{'type': 'qcode', 'data': 'spc'}]})
                finally:
                    qmp.close()
            except Exception:
                pass

    def __enter__(self):
        locks = [self.lab_root / 'lab.lock']
        if self.host_lock:
            locks.insert(0, self.host_lock)
        self._lock_cm = reserve_locks(locks)
        self._lock_cm.__enter__()
        try:
            running = active_machines()
            if running:
                raise LabError(f'Refusing launch while another VM/emulator is active: {running}')
            avail = check_memory_budget(self.memory_mib)
            self.state['host_mem_available_bytes'] = avail
            self.state['use_tpm'] = self.use_tpm
            swtpm_bin = find_swtpm(self.lab_root) if self.use_tpm else None
            qemu_bin = find_qemu_binary(self.arch)
            uefi_code, _ = find_firmware(self.arch)

            self.ssh_port = pick_free_port(self.preferred_ssh_port)
            self.rdp_port = (
                pick_free_port(self.preferred_rdp_port, strict=self.strict_rdp_port)
                if self.preferred_rdp_port else None
            )
            self.vnc_port = pick_free_port(self.preferred_vnc_port) if self.display == 'vnc' else None
            self.state['ports'] = {
                'ssh': self.ssh_port,
                'rdp': self.rdp_port,
                'vnc': self.vnc_port,
                'spice_sock': str(self.spice_sock) if self.spice_sock else None,
            }

            for s in (self.tpm_sock, self.qmp_sock, self.spice_sock):
                if s and s.exists():
                    s.unlink()

            if self.use_tpm:
                self._swtpm_log_f = (self.evidence_dir / 'swtpm.log').open('ab')
                self._swtpm_proc = subprocess.Popen(
                    [str(swtpm_bin), 'socket', '--tpm2', '--tpmstate', f'dir={self.tpm_dir}',
                     '--ctrl', f'type=unixio,path={self.tpm_sock}'],
                    stdout=self._swtpm_log_f,
                    stderr=subprocess.STDOUT,
                )
                self.state['swtpm'] = proc_identity(self._swtpm_proc.pid)
                self._save_state()

                for _ in range(100):
                    if self.tpm_sock.exists():
                        break
                    if self._swtpm_proc.poll() is not None:
                        raise LabError(f'swtpm exited prematurely (rc={self._swtpm_proc.returncode})')
                    time.sleep(0.1)
                if not self.tpm_sock.exists():
                    raise LabError('Timed out waiting for swtpm control socket')
            else:
                self._save_state()

            qemu_cmd = build_qemu_command(
                name=f'winlab-{self.mode}-{self.run_tag[-8:]}',
                arch=self.arch,
                disk_path=self.disk_path,
                vars_path=self.vars_path,
                uefi_code=uefi_code,
                tpm_sock=self.tpm_sock,
                qmp_sock=self.qmp_sock,
                ssh_port=self.ssh_port,
                cpus=self.cpus,
                memory_mib=self.memory_mib,
                cpu_affinity=self.cpu_affinity,
                disk_bus=self.disk_bus,
                nic_model=self.nic_model,
                use_tpm=self.use_tpm,
                net_mode=self.net_mode,
                display=self.display,
                vnc_port=self.vnc_port,
                spice_sock=self.spice_sock,
                rdp_port=self.rdp_port,
                usb_host=self.usb_host,
                qemu_log=self.evidence_dir / 'qemu-debug.log',
                cdroms=self.cdroms,
                qemu_bin=qemu_bin,
            )
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise LabError('Launch cancelled by user')
            if self.progress_cb is not None:
                self.progress_cb('boot', 'Starting QEMU virtual machine and booting Windows 11...', f'arch={self.arch} cpus={self.cpus} ram={self.memory_mib}MiB')
            self._qemu_log_f = (self.evidence_dir / 'qemu.log').open('ab')
            self._qemu_proc = subprocess.Popen(
                qemu_cmd,
                stdout=self._qemu_log_f,
                stderr=subprocess.STDOUT,
            )
            self.state['qemu'] = proc_identity(self._qemu_proc.pid)
            self._save_state()

            if self.boot_key_pulses:
                self._pulse_boot_keys()

            if self.wait_ssh:
                def _on_ssh_wait(elapsed, total, last_err):
                    if self.progress_cb is not None:
                        self.progress_cb('boot_wait', f'Waiting for Windows 11 boot ({elapsed}s)', last_err)
                wait_for_ssh(
                    self.ssh_port, self.key_path, self.known_hosts, self._qemu_proc,
                    user=self.guest_user, timeout=self.boot_timeout,
                    cancel_event=self.cancel_event, progress_cb=_on_ssh_wait,
                )
                self.state['ssh_ready_utc'] = utc_now()
                self._save_state()
            return self
        except BaseException:
            self._teardown()
            raise

    def powershell(self, script_text, timeout=300, check=False):
        prelude = (
            '$ProgressPreference = "SilentlyContinue"\n'
            '[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n'
            '$OutputEncoding = [System.Text.Encoding]::UTF8\n'
        )
        full_script = prelude + script_text
        encoded = ps_encode(full_script)
        if len(encoded) <= 5000:
            cmd = f'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {encoded}'
            return ssh_run(
                self.ssh_port, self.key_path, self.known_hosts, cmd,
                user=self.guest_user, timeout=timeout, check=check,
            )
        remote_name = f'_winlab_{os.getpid()}_{int(time.time() * 1000)}.ps1'
        remote_ps = f'C:/Windows/Temp/{remote_name}'
        with tempfile.TemporaryDirectory(prefix='winlab-ps-') as td:
            local_ps = Path(td) / remote_name
            local_ps.write_text(full_script, encoding='utf-8-sig')
            scp_to_guest(
                self.ssh_port, self.key_path, self.known_hosts,
                local_ps, remote_ps, user=self.guest_user, timeout=60,
            )
        try:
            cmd = f'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{remote_ps}"'
            return ssh_run(
                self.ssh_port, self.key_path, self.known_hosts, cmd,
                user=self.guest_user, timeout=timeout, check=check,
            )
        finally:
            try:
                ssh_run(
                    self.ssh_port, self.key_path, self.known_hosts,
                    f'del /f /q "C:\\Windows\\Temp\\{remote_name}" 2>nul',
                    user=self.guest_user, timeout=20,
                )
            except Exception:
                pass

    def run_session1_script(self, local_script, remote_dir='C:/LabRun', extra_args='', timeout=300):
        local_script = Path(local_script)
        name = local_script.name
        self.powershell(f'New-Item -ItemType Directory -Force -Path "{remote_dir}" | Out-Null', check=True)
        scp_to_guest(
            self.ssh_port, self.key_path, self.known_hosts,
            local_script, f'{remote_dir}/{name}', user=self.guest_user,
        )
        win_dir = remote_dir.replace('/', '\\')
        wrapper = f'''
$ErrorActionPreference = "Stop"
$dir = "{win_dir}"
$taskName = "WinLabSession1"
$doneFile = Join-Path $dir "session1.done"
$outFile = Join-Path $dir "session1.log"
Remove-Item $doneFile, $outFile -ErrorAction SilentlyContinue
$inner = @"
`$ErrorActionPreference = 'Stop'
Start-Transcript -Path '$outFile' -Force | Out-Null
`$rc = 0
try {{
  & '$dir\\{name}' {extra_args}
  if (`$LASTEXITCODE) {{ `$rc = `$LASTEXITCODE }}
}} catch {{
  Write-Output ("EXCEPTION: " + `$_.Exception.ToString())
  `$rc = 1
}} finally {{
  Stop-Transcript | Out-Null
  Set-Content -Path '$doneFile' -Value ("rc=" + `$rc)
}}
"@
$runner = Join-Path $dir "_run_s1.ps1"
Set-Content -Path $runner -Value $inner -Encoding UTF8
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runner`""
$principal = New-ScheduledTaskPrincipal -UserId "{self.guest_user}" -LogonType Interactive -RunLevel Highest
try {{
  Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Force | Out-Null
  Start-ScheduledTask -TaskName $taskName
  $deadline = (Get-Date).AddSeconds({int(timeout)})
  while ((Get-Date) -lt $deadline) {{
    if (Test-Path $doneFile) {{ break }}
    Start-Sleep -Seconds 2
  }}
}} finally {{
  Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
}}
if (-not (Test-Path $doneFile)) {{ throw "Session-1 task timed out after {int(timeout)}s" }}
$status = (Get-Content $doneFile -Raw).Trim()
if (Test-Path $outFile) {{ Get-Content $outFile -Raw }}
Write-Output ("__WINLAB_S1_STATUS__=" + $status)
if ($status -ne "rc=0") {{ exit 1 }}
'''
        return self.powershell(wrapper, timeout=timeout + 45, check=False)

    def _teardown(self):
        shutdown_mode = 'not-started'
        if self._qemu_proc is not None:
            if self._qemu_proc.poll() is None:
                if 'ssh_ready_utc' not in self.state and self.qmp_sock.exists():
                    try:
                        qmp = QMPClient(self.qmp_sock, timeout=6)
                        try:
                            dump = self.evidence_dir / 'boot-timeout.ppm'
                            qmp.command('screendump', {'filename': str(dump)})
                            self.state['boot_timeout_screendump'] = str(dump)
                        finally:
                            qmp.close()
                    except Exception:
                        pass
                graceful_done = False
                if 'ssh_ready_utc' in self.state and self.ssh_port:
                    try:
                        ssh_run(
                            self.ssh_port, self.key_path, self.known_hosts,
                            'shutdown.exe /s /t 0 /f', user=self.guest_user, timeout=15,
                        )
                        self._qemu_proc.wait(timeout=self.shutdown_timeout)
                        shutdown_mode = 'graceful-ssh'
                        graceful_done = True
                    except Exception:
                        pass
                if not graceful_done and self._qemu_proc.poll() is None:
                    try:
                        qmp = QMPClient(self.qmp_sock, timeout=8)
                        try:
                            qmp.command('system_powerdown')
                        finally:
                            qmp.close()
                        self._qemu_proc.wait(timeout=self.shutdown_timeout)
                        shutdown_mode = 'graceful-qmp'
                        graceful_done = True
                    except Exception as exc:
                        self.state['shutdown_error'] = str(exc)
                if not graceful_done and self._qemu_proc.poll() is None:
                    self._qemu_proc.terminate()
                    try:
                        self._qemu_proc.wait(timeout=15)
                        shutdown_mode = 'terminated'
                    except subprocess.TimeoutExpired:
                        self._qemu_proc.kill()
                        self._qemu_proc.wait(timeout=10)
                        shutdown_mode = 'killed'
                    self.state['requires_filesystem_check'] = True
            else:
                shutdown_mode = f'exited({self._qemu_proc.returncode})'

        if self._swtpm_proc is not None and self._swtpm_proc.poll() is None:
            self._swtpm_proc.terminate()
            try:
                self._swtpm_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._swtpm_proc.kill()
                self._swtpm_proc.wait(timeout=5)

        for handle in (self._qemu_log_f, self._swtpm_log_f):
            if handle:
                try:
                    handle.close()
                except OSError:
                    pass

        for s in (self.qmp_sock, self.tpm_sock, self.spice_sock):
            if s and (s.exists() or s.is_socket()):
                try:
                    s.unlink()
                except OSError:
                    pass
        try:
            self.socks.rmdir()
        except OSError:
            pass

        if self.cleanup_work_dir and self.cleanup_work_dir.exists():
            shutil.rmtree(self.cleanup_work_dir, ignore_errors=True)

        self.state['shutdown'] = shutdown_mode
        self.state['verified_teardown'] = {
            'qemu_gone': not proc_alive(self.state.get('qemu')),
            'swtpm_gone': not proc_alive(self.state.get('swtpm')),
            'ports_free': all(port_is_free(p) for p in (self.ssh_port, self.rdp_port, self.vnc_port) if p),
            'finished_utc': utc_now(),
        }
        self._save_state()
        if self._lock_cm is not None:
            self._lock_cm.__exit__(None, None, None)
            self._lock_cm = None

    def __exit__(self, exc_type, exc, tb):
        self._teardown()
        return False
