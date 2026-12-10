"""One-click GUI launcher for Linux (Wayland/X11) and macOS (Cocoa) via FreeRDP 3 / SPICE."""
import os
from pathlib import Path
import shutil
import subprocess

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


def load_rdp_password(lab_root):
    pw_file = rdp_password_file(lab_root)
    if pw_file.is_file():
        return pw_file.read_text(encoding='utf-8').strip()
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
        sound_arg,
        '-grab-keyboard',
        f'/drive:LabShare,{shared_dir}',
    ]
    if viewer_kind == 'sdl-freerdp':
        cmd.append('-sdl-connection-dialog')
    return cmd


def launch_gui_session(args, lab_root):
    if active_machines():
        msg = 'Another VM or emulator is currently running on this host. Stop it before launching Windows 11 Lab.'
        notify_desktop('Windows 11 Lab Busy', msg, timeout_ms=7000)
        show_error_dialog(msg)
        raise LabError(msg)

    manifest = load_baseline_manifest(lab_root)
    lab_priv, _ = ensure_lab_keypair(lab_root)
    viewer_kind, viewer_bin = resolve_viewer_binary(args.viewer)

    rdp_pw = None
    if viewer_kind != 'spice':
        rdp_pw = load_rdp_password(lab_root)
        if not rdp_pw:
            if args.viewer == 'auto' and shutil.which('remote-viewer'):
                viewer_kind, viewer_bin = 'spice', shutil.which('remote-viewer')
            else:
                raise LabError(f'Missing RDP password file {rdp_password_file(lab_root)} and password prompt cancelled')

    use_spice = viewer_kind == 'spice'
    display = 'spice' if use_spice else 'none'
    rdp_port_req = None if use_spice else (args.rdp_port or 13389)

    mode_label = 'Dev mode (persistent)' if args.mode == 'dev' else 'Clean snapshot (ephemeral)'
    nid = notify_desktop('Starting Windows 11 Lab', f'{mode_label} — booting (~35-55s)...', timeout_ms=60000)

    tag = run_id(f'gui-{args.mode}')
    cleanup_dir = None
    if args.mode == 'release':
        run_dir = lab_root / 'work/runs' / tag
        disk, vars_fd, tpm_dir = create_release_overlay(lab_root, run_dir)
        cleanup_dir = run_dir
    else:
        disk, vars_fd, tpm_dir = ensure_dev_overlay(lab_root)

    shared_dir = shared_dir_path(lab_root, explicit=getattr(args, 'shared_dir', None))
    try:
        with WinVMSession(
            lab_root=lab_root, run_tag=tag, disk_path=disk, vars_path=vars_fd, tpm_dir=tpm_dir,
            mode=args.mode, key_path=lab_priv, arch=manifest['arch'], guest_user=manifest['guest_user'],
            cpus=args.cpus, memory_mib=args.memory_mib,
            disk_bus=args.disk_bus_override or manifest['disk_bus'],
            nic_model=manifest['nic_model'], net_mode=args.net, display=display,
            rdp_port=rdp_port_req, usb_host=args.usb_host, boot_timeout=args.boot_timeout,
            host_lock=args.host_lock, cleanup_work_dir=cleanup_dir,
        ) as session:
            if use_spice:
                nid = notify_desktop('Windows 11 Lab Ready', 'Opening SPICE window (closing shuts down VM)', replace_id=nid, timeout_ms=4000)
                subprocess.run([viewer_bin, f'spice+unix://{session.spice_sock}'], check=False)
            else:
                session.powershell(
                    'if ((Get-Service TermService).Status -ne "Running") { Start-Service TermService }; '
                    '$dl = (Get-Date).AddSeconds(45); '
                    'while ((Get-Date) -lt $dl) { '
                    '  if (Get-NetTCPConnection -LocalPort 3389 -State Listen -ErrorAction SilentlyContinue) { break }; '
                    '  Start-Sleep -Milliseconds 500 '
                    '}',
                    timeout=60,
                )
                nid = notify_desktop('Windows 11 Lab Ready', 'LabShare mounted on Desktop (closing shuts down VM)', replace_id=nid, timeout_ms=4000)
                rdp_cmd = build_rdp_command(
                    viewer_kind, viewer_bin, rdp_port=session.rdp_port,
                    guest_user=session.guest_user, shared_dir=shared_dir,
                    mode=args.mode, arch=session.arch, width=args.width, height=args.height, scale=args.scale,
                )
                env = dict(os.environ)
                env['SDL_APP_ID'] = 'windows-vm-lab'
                if host_os() == 'linux' and env.get('WAYLAND_DISPLAY'):
                    env.setdefault('SDL_VIDEODRIVER', 'wayland')
                subprocess.run(rdp_cmd, input=rdp_pw + '\n', text=True, env=env, check=False)
            nid = notify_desktop('Shutting Down Windows 11 Lab', 'Gracefully stopping Windows and releasing RAM...', replace_id=nid, timeout_ms=20000)
        notify_desktop('Windows 11 Lab Stopped', 'VM shut down cleanly; RAM and host locks released.', replace_id=nid, timeout_ms=4000)
        return 0
    except Exception as exc:
        notify_desktop('Windows 11 Lab Error', str(exc), replace_id=nid, timeout_ms=8000)
        show_error_dialog(str(exc))
        raise
