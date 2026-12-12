"""One-click GUI launcher for Linux (Wayland/X11) and macOS (Cocoa) via FreeRDP 3 / SPICE."""
import os
from pathlib import Path
import shutil
import subprocess
import time

from winlab.host import LabError, active_machines, ensure_lab_keypair, host_os, run_id
from winlab.session import (
    WinVMSession,
    create_release_overlay,
    ensure_dev_overlay,
    load_baseline_manifest,
)


def shared_dir_path(lab_root, explicit=None):
    env_dir = os.environ.get('WINLAB_SHARED_DIR', '').strip()
    path = Path(explicit).expanduser() if explicit else (
        Path(env_dir).expanduser() if env_dir else (Path(lab_root) / 'shared')
    )
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    readme = path / 'README.txt'
    if not readme.exists():
        readme.write_text(
            'Drop Windows installers or test files here.\n'
            'Inside Windows 11, open Desktop -> LabShare (\\\\tsclient\\LabShare).\n',
            encoding='utf-8',
        )
    return path


def open_folder(path):
    target = str(Path(path).expanduser())
    if host_os() == 'darwin':
        opener = shutil.which('open') or '/usr/bin/open'
        subprocess.Popen([opener, target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    for cand in ('dolphin', 'xdg-open'):
        found = shutil.which(cand)
        if found:
            subprocess.Popen([found, target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    raise LabError('No desktop file manager (dolphin/xdg-open) found in PATH')


def rdp_password_file(lab_root):
    return Path(lab_root) / 'sources/keys/rdp-password'


def notify_desktop(title, body, replace_id=0, timeout_ms=5000):
    if host_os() == 'darwin':
        osa = shutil.which('osascript')
        if osa:
            esc_t = title.replace('\\', '\\\\').replace('"', '\\"')
            esc_b = body.replace('\\', '\\\\').replace('"', '\\"')
            subprocess.run(
                [osa, '-e', f'display notification "{esc_b}" with title "{esc_t}"'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            )
        return replace_id
    gdbus = shutil.which('gdbus')
    if not gdbus or (not os.environ.get('DBUS_SESSION_BUS_ADDRESS') and not os.environ.get('WAYLAND_DISPLAY')):
        return replace_id
    try:
        res = subprocess.run(
            [
                gdbus, 'call', '--session',
                '--dest', 'org.freedesktop.Notifications',
                '--object-path', '/org/freedesktop/Notifications',
                '--method', 'org.freedesktop.Notifications.Notify',
                'Windows 11 Lab', str(int(replace_id)), 'windows-vm-lab',
                title, body, '[]', '{}', str(int(timeout_ms)),
            ],
            text=True, capture_output=True, timeout=5,
        )
        if res.returncode == 0 and 'uint32' in res.stdout:
            return int(res.stdout.split('uint32', 1)[1].split(',', 1)[0].strip(' )'))
    except Exception:
        pass
    return replace_id


def show_error_dialog(message):
    if host_os() == 'darwin':
        osa = shutil.which('osascript')
        if osa:
            esc = message.replace('\\', '\\\\').replace('"', '\\"')
            subprocess.run(
                [osa, '-e', f'display alert "Windows 11 Lab" message "{esc}" as warning'],
                check=False,
            )
        return
    kdialog = shutil.which('kdialog')
    if kdialog and (os.environ.get('WAYLAND_DISPLAY') or os.environ.get('DISPLAY')):
        subprocess.run([kdialog, '--title', 'Windows 11 Lab', '--sorry', message], check=False)


def save_rdp_password(lab_root, password):
    pw_file = rdp_password_file(lab_root)
    pw_file.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(pw_file.parent, 0o700)
    pw_file.write_text(password + '\n', encoding='utf-8')
    os.chmod(pw_file, 0o600)
    return pw_file


def load_rdp_password(lab_root, allow_prompt=True, password_cb=None):
    pw_file = rdp_password_file(lab_root)
    if pw_file.is_file():
        return pw_file.read_text(encoding='utf-8').strip()
    if password_cb is not None:
        entered = password_cb()
        if entered:
            save_rdp_password(lab_root, entered)
            return entered
        return None
    if not allow_prompt:
        return None
    if host_os() == 'darwin':
        osa = shutil.which('osascript')
        if osa:
            res = subprocess.run(
                [osa, '-e', 'text returned of (display dialog "Enter Windows VM password (local RDP):" default answer "" with hidden answer with title "Windows 11 Lab")'],
                text=True, capture_output=True,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        return None
    kdialog = shutil.which('kdialog')
    if kdialog and (os.environ.get('WAYLAND_DISPLAY') or os.environ.get('DISPLAY')):
        res = subprocess.run(
            [kdialog, '--title', 'Windows 11 Lab', '--password', 'Enter Windows VM password (local RDP):'],
            text=True, capture_output=True,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    return None


def resolve_viewer_binary(preference='auto'):
    if preference == 'spice':
        rv = shutil.which('remote-viewer')
        if not rv:
            raise LabError('remote-viewer not found in PATH')
        return 'spice', rv
    for cand in ('sdl-freerdp', 'xfreerdp'):
        found = shutil.which(cand)
        if found:
            return cand, found
    if preference == 'auto':
        rv = shutil.which('remote-viewer')
        if rv:
            return 'spice', rv
    raise LabError('No RDP (sdl-freerdp/xfreerdp) or SPICE (remote-viewer) viewer found in PATH')


def build_rdp_command(
    viewer_kind,
    viewer_bin,
    *,
    rdp_port,
    guest_user,
    shared_dir,
    mode='dev',
    arch=None,
    width=1440,
    height=900,
    scale=140,
    os_name=None,
    enable_sound=True,
):
    platform_os = os_name or host_os()
    arch_tag = 'ARM64' if arch == 'arm64' else ('x64' if arch == 'x86_64' else '')
    base_title = f'Windows 11 Lab ({arch_tag})' if arch_tag else 'Windows 11 Lab'
    title = base_title if mode == 'dev' else f'{base_title} - Clean Snapshot'
    sound_arg = '/sound' if platform_os == 'darwin' else '/sound:sys:pulse'
    cmd = [
        viewer_bin,
        f'/v:127.0.0.1:{int(rdp_port)}',
        f'/u:{guest_user}',
        '/from-stdin:force',
        '/cert:ignore',
        f'/t:{title}',
        '/wm-class:windows-vm-lab',
        f'/w:{int(width)}',
        f'/h:{int(height)}',
        f'/scale:{int(scale)}',
        '+dynamic-resolution',
        '+clipboard',
        '/gfx:progressive:on',
        '-grab-keyboard',
        f'/drive:LabShare,{shared_dir}',
    ]
    if enable_sound:
        cmd.append(sound_arg)
    if viewer_kind == 'sdl-freerdp':
        cmd.append('-sdl-connection-dialog')
    return cmd


def _tail_redacted(log_path, secret=None, max_lines=8):
    if not log_path or not Path(log_path).is_file():
        return ''
    text = Path(log_path).read_text(encoding='utf-8', errors='replace')
    if secret:
        text = text.replace(secret, '[redacted]')
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return '\n'.join(lines[-max_lines:])


def _run_viewer_attempt(
    cmd,
    env,
    *,
    rdp_pw,
    log_path,
    viewer_proc_cb=None,
    on_connected=None,
    cancel_event=None,
    stable_s=1.5,
):
    t0 = time.monotonic()
    with Path(log_path).open('ab') as log_f:
        log_f.write(f'\n=== viewer attempt: {" ".join(cmd)} ===\n'.encode('utf-8'))
        log_f.flush()
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if rdp_pw is not None else subprocess.DEVNULL,
            stdout=log_f,
            stderr=subprocess.STDOUT,
            env=env,
        )
        if viewer_proc_cb is not None:
            viewer_proc_cb(proc)
        try:
            if rdp_pw is not None and proc.stdin is not None:
                try:
                    proc.stdin.write((rdp_pw + '\n').encode('utf-8'))
                    proc.stdin.flush()
                except BrokenPipeError:
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
            connected_emitted = False
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    if proc.poll() is None:
                        try:
                            proc.terminate()
                        except OSError:
                            pass
                try:
                    rc = proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    if not connected_emitted and (time.monotonic() - t0) >= stable_s:
                        connected_emitted = True
                        if on_connected is not None:
                            on_connected()
        finally:
            if viewer_proc_cb is not None:
                viewer_proc_cb(None)
    return rc, time.monotonic() - t0


def _rdp_fallback_plan(viewer_kind, viewer_bin, *, base_env, os_name=None):
    """Build ordered (label, kind, bin, env, enable_sound) attempts for Linux/macOS reliability."""
    platform_os = os_name or host_os()
    attempts = []
    primary_env = dict(base_env)
    primary_env['SDL_APP_ID'] = 'windows-vm-lab'
    if platform_os == 'linux' and viewer_kind == 'sdl-freerdp' and primary_env.get('WAYLAND_DISPLAY'):
        primary_env.setdefault('SDL_VIDEODRIVER', 'wayland')
    attempts.append(('primary', viewer_kind, viewer_bin, primary_env, True))

    if platform_os == 'linux':
        if viewer_kind == 'sdl-freerdp' and primary_env.get('SDL_VIDEODRIVER') == 'wayland':
            x11_env = dict(primary_env)
            x11_env['SDL_VIDEODRIVER'] = 'x11'
            attempts.append(('sdl-x11', 'sdl-freerdp', viewer_bin, x11_env, True))
        xf = shutil.which('xfreerdp')
        if xf and viewer_kind != 'xfreerdp':
            xf_env = dict(base_env)
            attempts.append(('xfreerdp', 'xfreerdp', xf, xf_env, True))
        no_snd_env = dict(primary_env)
        if viewer_kind == 'sdl-freerdp' and platform_os == 'linux':
            no_snd_env['SDL_VIDEODRIVER'] = 'x11'
        attempts.append(('no-sound', viewer_kind, viewer_bin, no_snd_env, False))
    return attempts


def _launch_rdp_with_fallback(
    viewer_kind,
    viewer_bin,
    *,
    session,
    rdp_pw,
    shared_dir,
    args,
    emit,
    cancel_event=None,
    viewer_proc_cb=None,
):
    log_path = session.evidence_dir / 'viewer.log'
    plan = _rdp_fallback_plan(viewer_kind, viewer_bin, base_env=os.environ)
    last_rc = 0
    for idx, (label, kind, vbin, env, enable_sound) in enumerate(plan):
        if cancel_event is not None and cancel_event.is_set():
            return 0
        if idx > 0:
            emit('connect', f'Retrying desktop viewer ({label})...', _tail_redacted(log_path, rdp_pw, max_lines=3))
        else:
            emit('connect', 'Opening remote desktop window...', f'viewer={kind} ({label})')
        cmd = build_rdp_command(
            kind, vbin, rdp_port=session.rdp_port, guest_user=session.guest_user,
            shared_dir=shared_dir, mode=args.mode, arch=session.arch,
            width=args.width, height=args.height, scale=args.scale,
            enable_sound=enable_sound,
        )
        rc, elapsed = _run_viewer_attempt(
            cmd, env, rdp_pw=rdp_pw, log_path=log_path, viewer_proc_cb=viewer_proc_cb,
            on_connected=lambda k=kind, l=label: emit(
                'running', 'Windows 11 desktop connected', f'viewer={k} ({l}) | LabShare={shared_dir}'
            ),
            cancel_event=cancel_event,
        )
        last_rc = rc
        if rc == 0 or elapsed >= 8.0 or (cancel_event is not None and cancel_event.is_set()):
            return rc
    tail = _tail_redacted(log_path, rdp_pw, max_lines=8)
    raise LabError(
        f'FreeRDP desktop viewer failed immediately (rc={last_rc}). '
        f'See {log_path}\n{tail}'
    )


def launch_gui_session(
    args,
    lab_root,
    *,
    progress_cb=None,
    cancel_event=None,
    viewer_proc_cb=None,
    password_cb=None,
    use_dialogs=True,
):
    nid = 0
    rdp_pw = None

    def emit(stage, title, detail=''):
        if progress_cb is not None:
            progress_cb(stage, title, detail)

    try:
        emit('preflight', 'Checking host environment and sealed baseline...', str(lab_root))
        if active_machines():
            raise LabError(
                'Another VM or emulator is currently running on this host. '
                'Stop it before launching Windows 11 Lab.'
            )

        manifest = load_baseline_manifest(lab_root)
        lab_priv, _ = ensure_lab_keypair(lab_root)
        viewer_kind, viewer_bin = resolve_viewer_binary(args.viewer)

        if viewer_kind != 'spice':
            rdp_pw = load_rdp_password(lab_root, allow_prompt=use_dialogs, password_cb=password_cb)
            if not rdp_pw:
                if args.viewer == 'auto' and shutil.which('remote-viewer'):
                    viewer_kind, viewer_bin = 'spice', shutil.which('remote-viewer')
                else:
                    raise LabError(
                        f'Missing RDP password file {rdp_password_file(lab_root)} '
                        'and password prompt cancelled'
                    )

        use_spice = viewer_kind == 'spice'
        display = 'spice' if use_spice else 'none'
        rdp_port_req = None if use_spice else (args.rdp_port or 13389)

        mode_label = 'Dev mode (persistent)' if args.mode == 'dev' else 'Clean snapshot (ephemeral)'
        if use_dialogs:
            nid = notify_desktop('Starting Windows 11 Lab', f'{mode_label} — booting...', timeout_ms=60000)
        emit('prepare', 'Preparing virtual disk overlay and LabShare...', mode_label)

        tag = run_id(f'gui-{args.mode}')
        cleanup_dir = None
        if args.mode == 'release':
            run_dir = Path(lab_root) / 'work/runs' / tag
            disk, vars_fd, tpm_dir = create_release_overlay(lab_root, run_dir)
            cleanup_dir = run_dir
        else:
            disk, vars_fd, tpm_dir = ensure_dev_overlay(lab_root)

        shared_dir = shared_dir_path(lab_root, explicit=getattr(args, 'shared_dir', None))
        with WinVMSession(
            lab_root=lab_root, run_tag=tag, disk_path=disk, vars_path=vars_fd, tpm_dir=tpm_dir,
            mode=args.mode, key_path=lab_priv, arch=manifest['arch'], guest_user=manifest['guest_user'],
            cpus=args.cpus, memory_mib=args.memory_mib,
            disk_bus=args.disk_bus_override or manifest['disk_bus'],
            nic_model=manifest['nic_model'], net_mode=args.net, display=display,
            rdp_port=rdp_port_req, usb_host=args.usb_host, boot_timeout=args.boot_timeout,
            host_lock=args.host_lock, cleanup_work_dir=cleanup_dir,
            cancel_event=cancel_event, progress_cb=emit, strict_rdp_port=False,
        ) as session:
            if use_spice:
                if use_dialogs:
                    nid = notify_desktop('Windows 11 Lab Ready', 'Opening SPICE window (closing shuts down VM)', replace_id=nid, timeout_ms=4000)
                emit('connect', 'Opening SPICE desktop window...', str(session.spice_sock))
                _run_viewer_attempt(
                    [viewer_bin, f'spice+unix://{session.spice_sock}'],
                    dict(os.environ), rdp_pw=None, log_path=session.evidence_dir / 'viewer.log',
                    viewer_proc_cb=viewer_proc_cb,
                    on_connected=lambda: emit('running', 'Windows 11 desktop connected (SPICE)', str(session.spice_sock)),
                    cancel_event=cancel_event,
                )
            else:
                emit('connect', 'Waiting for Remote Desktop service (RDP 3389)...', f'127.0.0.1:{session.rdp_port}')
                session.powershell(
                    'if ((Get-Service TermService).Status -ne "Running") { Start-Service TermService }; '
                    '$dl = (Get-Date).AddSeconds(45); '
                    'while ((Get-Date) -lt $dl) { '
                    '  if (Get-NetTCPConnection -LocalPort 3389 -State Listen -ErrorAction SilentlyContinue) { break }; '
                    '  Start-Sleep -Milliseconds 500 '
                    '}',
                    timeout=60,
                )
                if use_dialogs:
                    nid = notify_desktop('Windows 11 Lab Ready', 'LabShare mounted on Desktop (closing shuts down VM)', replace_id=nid, timeout_ms=4000)
                _launch_rdp_with_fallback(
                    viewer_kind, viewer_bin, session=session, rdp_pw=rdp_pw,
                    shared_dir=shared_dir, args=args, emit=emit,
                    cancel_event=cancel_event, viewer_proc_cb=viewer_proc_cb,
                )
            emit('shutdown', 'Shutting down Windows 11 and releasing memory...', 'shutdown.exe /s /t 0 /f')
            if use_dialogs:
                nid = notify_desktop('Shutting Down Windows 11 Lab', 'Gracefully stopping Windows and releasing RAM...', replace_id=nid, timeout_ms=20000)
        emit('stopped', 'Stopped cleanly; RAM and host locks released.', '')
        if use_dialogs:
            notify_desktop('Windows 11 Lab Stopped', 'VM shut down cleanly; RAM and host locks released.', replace_id=nid, timeout_ms=4000)
        return 0
    except Exception as exc:
        msg = str(exc)
        if rdp_pw:
            msg = msg.replace(rdp_pw, '[redacted]')
        emit('error', 'Launch failed', msg)
        if use_dialogs:
            notify_desktop('Windows 11 Lab Error', msg, replace_id=nid, timeout_ms=8000)
            show_error_dialog(msg)
        raise LabError(msg) from None
