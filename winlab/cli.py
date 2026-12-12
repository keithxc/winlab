"""CLI entrypoint for winlab (Linux x86_64 KVM & macOS Apple Silicon HVF)."""
import argparse
import json
from pathlib import Path
import shutil
import signal
import sys
import time

from winlab import __version__
from winlab.baseline import cmd_fetch_virtio, cmd_import_base, cmd_install_iso, cmd_maintain, cmd_seal
from winlab.gui import launch_gui_session
from winlab.ui import launch_ui_shell
from winlab.host import (
    LabError,
    active_machines,
    default_root,
    ensure_lab_keypair,
    find_firmware,
    find_qemu_binary,
    find_swtpm,
    host_arch,
    host_os,
    mem_available_bytes,
    run_id,
    scp_from_guest,
    scp_to_guest,
    validate_root,
)
from winlab.qemu_builder import default_use_tpm
from winlab.session import (
    WinVMSession,
    baseline_paths,
    create_release_overlay,
    ensure_dev_overlay,
    load_baseline_manifest,
)


def cmd_doctor(args, lab_root):
    arch = args.arch or host_arch()
    checks = {'host_os': host_os(), 'host_arch': host_arch(), 'target_arch': arch, 'lab_root': str(lab_root)}
    for label, fn in (
        ('qemu', lambda: str(find_qemu_binary(arch))),
        ('swtpm', lambda: str(find_swtpm(lab_root))),
        ('firmware', lambda: [str(p) for p in find_firmware(arch)]),
        ('xorriso', lambda: shutil.which('xorriso') or shutil.which('mkisofs') or 'MISSING'),
        ('viewer', lambda: shutil.which('sdl-freerdp') or shutil.which('xfreerdp') or shutil.which('remote-viewer') or 'MISSING'),
    ):
        try:
            checks[label] = fn()
        except LabError as exc:
            checks[label] = f'MISSING: {exc}'
    checks['host_mem_available_gib'] = round(mem_available_bytes() / (1024 ** 3), 2)
    checks['virtio_iso_ready'] = (Path(lab_root) / 'sources/iso/virtio-win.iso').is_file()
    bp = baseline_paths(lab_root)
    checks['baseline_ready'] = bp['manifest'].is_file() and bp['disk'].is_file()
    checks['use_tpm'] = default_use_tpm(arch)
    print(json.dumps(checks, indent=2))
    req = ['qemu', 'firmware'] + (['swtpm'] if checks['use_tpm'] else [])
    missing = [k for k in req if str(checks.get(k, '')).startswith('MISSING')]
    return 1 if missing else 0


def cmd_inventory(args, lab_root):
    running = active_machines()
    bp = baseline_paths(lab_root)
    payload = {
        'host_os': host_os(),
        'host_arch': host_arch(),
        'lab_root': str(lab_root),
        'host_mem_available_gib': round(mem_available_bytes() / (1024 ** 3), 2),
        'active_vms': running,
        'baseline_ready': bp['manifest'].is_file() and bp['disk'].is_file(),
        'dev_overlay_exists': (Path(lab_root) / 'work/dev/dev.qcow2').is_file(),
    }
    print(json.dumps(payload, indent=2))
    return 1 if running else 0


def cmd_status(args, lab_root):
    bp = baseline_paths(lab_root)
    latest = Path(lab_root) / 'evidence/latest.json'
    payload = {
        'lab_root': str(lab_root),
        'baseline_manifest': json.loads(bp['manifest'].read_text()) if bp['manifest'].is_file() else None,
        'latest_session': json.loads(latest.read_text()) if latest.is_file() else None,
        'active_vms': active_machines(),
    }
    print(json.dumps(payload, indent=2))
    return 0


def _open_session(args, lab_root, prefix, mode, net_mode, display='none', rdp_port=None):
    manifest = load_baseline_manifest(lab_root)
    lab_priv, _ = ensure_lab_keypair(lab_root)
    tag = run_id(prefix)
    cleanup_dir = None
    if mode == 'release':
        run_dir = Path(lab_root) / 'work/runs' / tag
        disk, vars_fd, tpm_dir = create_release_overlay(lab_root, run_dir)
        if not getattr(args, 'keep_overlay', False):
            cleanup_dir = run_dir
    else:
        disk, vars_fd, tpm_dir = ensure_dev_overlay(lab_root)
    disk_bus = getattr(args, 'disk_bus_override', None) or manifest['disk_bus']
    return WinVMSession(
        lab_root=lab_root, run_tag=tag, disk_path=disk, vars_path=vars_fd, tpm_dir=tpm_dir,
        mode=mode, key_path=lab_priv, arch=manifest['arch'], guest_user=manifest['guest_user'],
        cpus=args.cpus, memory_mib=args.memory_mib, disk_bus=disk_bus,
        nic_model=manifest['nic_model'], net_mode=net_mode, display=display, rdp_port=rdp_port,
        vnc_port=getattr(args, 'vnc_port', None), usb_host=getattr(args, 'usb_host', None),
        boot_timeout=args.boot_timeout, host_lock=args.host_lock, cleanup_work_dir=cleanup_dir,
    )


def _transfer_uploads(session, uploads):
    for spec in uploads:
        local_s, remote_s = spec.split(':', 1)
        parent = remote_s.rsplit('/', 1)[0] if '/' in remote_s else ''
        if parent and ':' in parent:
            session.powershell(f'New-Item -ItemType Directory -Force -Path "{parent}" | Out-Null', check=True)
        scp_to_guest(
            session.ssh_port, session.key_path, session.known_hosts,
            Path(local_s).expanduser(), remote_s, user=session.guest_user,
        )


def _transfer_downloads(session, downloads):
    for spec in downloads:
        remote_s, local_s = spec.rsplit(':', 1)
        dst = Path(local_s).expanduser()
        dst.parent.mkdir(parents=True, exist_ok=True)
        scp_from_guest(
            session.ssh_port, session.key_path, session.known_hosts,
            remote_s, dst, user=session.guest_user,
        )


def cmd_run(args, lab_root):
    if not args.command:
        raise LabError('Provide a PowerShell command after --')
    ps_cmd = ' '.join(args.command)
    with _open_session(args, lab_root, f'run-{args.mode}', args.mode, args.net) as session:
        _transfer_uploads(session, args.upload)
        res = session.powershell(ps_cmd, timeout=args.timeout)
        (session.evidence_dir / 'stdout.log').write_text(res.stdout, encoding='utf-8')
        (session.evidence_dir / 'stderr.log').write_text(res.stderr, encoding='utf-8')
        _transfer_downloads(session, args.download)
        if res.stdout:
            sys.stdout.write(res.stdout)
        if res.stderr:
            sys.stderr.write(res.stderr)
        return res.returncode


def cmd_exec_session1(args, lab_root):
    with _open_session(args, lab_root, f's1-{args.mode}', args.mode, args.net) as session:
        _transfer_uploads(session, args.upload)
        res = session.run_session1_script(
            args.script, remote_dir=args.remote_dir,
            extra_args=args.script_args, timeout=args.timeout,
        )
        (session.evidence_dir / 'session1-stdout.log').write_text(res.stdout, encoding='utf-8')
        (session.evidence_dir / 'session1-stderr.log').write_text(res.stderr, encoding='utf-8')
        _transfer_downloads(session, args.download)
        if res.stdout:
            sys.stdout.write(res.stdout)
        if res.stderr:
            sys.stderr.write(res.stderr)
        return res.returncode


def cmd_dev(args, lab_root):
    stop = {'flag': False}

    def _on_signal(signum, frame):
        stop['flag'] = True

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    with _open_session(
        args, lab_root, 'dev', 'dev', args.net, display=args.display, rdp_port=args.rdp_port,
    ) as session:
        info = {
            'status': 'running',
            'run_id': session.run_tag,
            'arch': session.arch,
            'ssh': f'ssh -i {session.key_path} -p {session.ssh_port} {session.guest_user}@127.0.0.1',
            'rdp': (f'sdl-freerdp /v:127.0.0.1:{session.rdp_port} /u:{session.guest_user} +dynamic-resolution'
                    if session.rdp_port else None),
            'spice': (f'remote-viewer spice+unix://{session.spice_sock}' if session.spice_sock else None),
            'vnc': (f'127.0.0.1:{session.vnc_port}' if session.vnc_port else None),
            'hint': 'Press Ctrl+C to shut down Windows cleanly and release locks.',
        }
        print(json.dumps(info, indent=2), flush=True)
        while not stop['flag']:
            if session._qemu_proc.poll() is not None:
                break
            time.sleep(1)
    return 0


def cmd_reset_dev(args, lab_root):
    if active_machines():
        raise LabError('Stop active VMs before resetting the dev overlay')
    dev_dir = Path(lab_root) / 'work/dev'
    if dev_dir.exists():
        shutil.rmtree(dev_dir)
    print(json.dumps({'reset_dev': str(dev_dir), 'status': 'cleared'}, indent=2))
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog='winlab', description='Reproducible, debloated Windows 11 VM lab (Linux KVM & macOS HVF)')
    p.add_argument('--version', action='version', version=f'winlab {__version__}')
    p.add_argument('--root', help='Lab data root (default: $WINLAB_ROOT or platform user data dir)')
    p.add_argument('--arch', choices=('x86_64', 'arm64'), help='Guest architecture (default: host arch)')
    p.add_argument('--host-lock', help='Optional shared host lock path (or $WINLAB_HOST_LOCK)')
    p.add_argument('--cpus', type=int, default=6)
    p.add_argument('--memory-mib', type=int, default=8192)
    p.add_argument('--boot-timeout', type=int, default=240)
    p.add_argument('--disk-bus-override', choices=('sata', 'usb', 'nvme', 'virtio'))
    sub = p.add_subparsers(dest='cmd', required=True)

    sub.add_parser('doctor', help='Check host QEMU, swtpm, UEFI firmware, and viewer prerequisites')
    sub.add_parser('inventory', help='Report active VMs, free memory, and baseline readiness')
    sub.add_parser('status', help='Show sealed baseline manifest and latest session')
    sub.add_parser('reset-dev', help='Remove persistent dev overlay so next launch starts clean')

    fv = sub.add_parser('fetch-virtio', help='Download official Fedora virtio-win.iso (x64 & ARM64 drivers)')
    fv.add_argument('--url', help='Override virtio-win ISO download URL')
    fv.add_argument('--force', action='store_true')

    iso = sub.add_parser('install-iso', help='Unattended Windows 11 install from official ISO -> sealed baseline')
    iso.add_argument('--win-iso', required=True, help='Path to official Windows 11 x64 or ARM64 ISO')
    iso.add_argument('--virtio-iso', help='Path to virtio-win.iso (default: <root>/sources/iso/virtio-win.iso)')
    iso.add_argument('--user', default='tmp', help='Local Windows administrator username (default: tmp)')
    iso.add_argument('--hostname', help='Guest computer name (default: WIN11-ARM64 on arm64, WIN11-X64 on x86_64)')
    iso.add_argument('--edition', default='Windows 11 Pro', help='Windows image name inside the ISO (default: Windows 11 Pro)')
    iso.add_argument('--image-index', type=int, help='Override /IMAGE/INDEX instead of matching --edition by name')
    iso.add_argument('--ui-lang', default='en-US', help='ISO Setup & UI language tag (e.g. en-US, zh-TW, zh-CN)')
    iso.add_argument('--password-env', default='WINLAB_PASSWORD', help='Env var holding local VM password')
    iso.add_argument('--disk-gib', type=int, default=96)
    iso.add_argument('--disk-bus', choices=('sata', 'usb', 'nvme', 'virtio'))
    iso.add_argument('--nic-model', choices=('e1000e', 'virtio-net-pci'))
    iso.add_argument('--display', choices=('none', 'vnc', 'cocoa'), default='none')
    iso.add_argument('--extra-pubkey', action='append', default=[])
    iso.add_argument('--enable-xiaohe', action='store_true', help='Configure US English + Xiaohe double pinyin IME')
    iso.add_argument('--debloat', action='store_true', help='Run surgical Windows 11 debloat before sealing')
    iso.add_argument('--install-timeout', type=int, default=2400)

    imp = sub.add_parser('import-base', help='Import existing Win11 .raw.zst/.raw/.qcow2 into staged baseline')
    imp.add_argument('--from-image', required=True)
    imp.add_argument('--expected-raw-sha256')
    imp.add_argument('--vars-src')
    imp.add_argument('--tpm-src')

    seal = sub.add_parser('seal', help='Authorize lab SSH key, harden firewall, and seal read-only baseline')
    seal.add_argument('--bootstrap-key')
    seal.add_argument('--bootstrap-agent', action='store_true')
    seal.add_argument('--extra-pubkey', action='append', default=[])
    seal.add_argument('--user', default='tmp')
    seal.add_argument('--disk-bus', choices=('sata', 'usb', 'nvme', 'virtio'))
    seal.add_argument('--update-defender', action='store_true')
    seal.add_argument('--enable-rdp', action='store_true')
    seal.add_argument('--autologon-password-env')

    maint = sub.add_parser('maintain', help='Refresh Defender definitions and/or debloat the sealed baseline')
    maint.add_argument('--debloat', action='store_true')
    maint.add_argument('--enable-xiaohe', action='store_true', help='Configure US English + Xiaohe double pinyin IME')
    maint.add_argument('--skip-defender', action='store_true')
    maint.add_argument('--reset-dev', action='store_true')

    gui_p = sub.add_parser('gui', help='One-click desktop GUI launcher (auto-boots VM, opens FreeRDP, shuts down on close)')
    gui_p.add_argument('--mode', choices=('dev', 'release'), default='dev')
    gui_p.add_argument('--net', choices=('restricted', 'nat'), default='nat')
    gui_p.add_argument('--viewer', choices=('auto', 'rdp', 'spice'), default='auto')
    gui_p.add_argument('--rdp-port', type=int, default=13389)
    gui_p.add_argument('--shared-dir', help='Host folder exposed inside Windows as \\\\tsclient\\LabShare')
    gui_p.add_argument('--width', type=int, default=1440)
    gui_p.add_argument('--height', type=int, default=900)
    gui_p.add_argument('--scale', type=int, default=140)
    gui_p.add_argument('--usb-host')

    ui_p = sub.add_parser('ui', help='Instant native launcher UI shell with boot progress, logs, and controls')
    ui_p.add_argument('--mode', choices=('dev', 'release'), default='dev')
    ui_p.add_argument('--net', choices=('restricted', 'nat'), default='nat')
    ui_p.add_argument('--viewer', choices=('auto', 'rdp', 'spice'), default='auto')
    ui_p.add_argument('--rdp-port', type=int, default=13389)
    ui_p.add_argument('--shared-dir', help='Host folder exposed inside Windows as \\\\tsclient\\LabShare')
    ui_p.add_argument('--width', type=int, default=1440)
    ui_p.add_argument('--height', type=int, default=900)
    ui_p.add_argument('--scale', type=int, default=140)
    ui_p.add_argument('--usb-host')
    ui_p.add_argument('--auto-start', action=argparse.BooleanOptionalAction, default=False,
                      help='Immediately start booting Windows 11 when the UI opens')
    ui_p.add_argument('--lang', choices=('auto', 'en', 'zh'), default='auto',
                      help='UI language (default: auto-detect from locale or WINLAB_UI_LANG)')

    run_p = sub.add_parser('run', help='Run PowerShell command in ephemeral release or persistent dev VM')
    run_p.add_argument('--mode', choices=('release', 'dev'), default='release')
    run_p.add_argument('--net', choices=('restricted', 'nat'), default='restricted')
    run_p.add_argument('--upload', action='append', default=[])
    run_p.add_argument('--download', action='append', default=[])
    run_p.add_argument('--timeout', type=int, default=600)
    run_p.add_argument('--keep-overlay', action='store_true')
    run_p.add_argument('command', nargs=argparse.REMAINDER)

    s1 = sub.add_parser('exec-session1', help='Run a PowerShell script elevated in interactive Session 1')
    s1.add_argument('--mode', choices=('release', 'dev'), default='release')
    s1.add_argument('--net', choices=('restricted', 'nat'), default='restricted')
    s1.add_argument('--script', required=True)
    s1.add_argument('--script-args', default='')
    s1.add_argument('--remote-dir', default='C:/LabRun')
    s1.add_argument('--upload', action='append', default=[])
    s1.add_argument('--download', action='append', default=[])
    s1.add_argument('--timeout', type=int, default=300)
    s1.add_argument('--keep-overlay', action='store_true')

    dev_p = sub.add_parser('dev', help='Start persistent dev VM until Ctrl+C (headless SSH/RDP/SPICE)')
    dev_p.add_argument('--net', choices=('restricted', 'nat'), default='nat')
    dev_p.add_argument('--display', choices=('none', 'vnc', 'spice', 'cocoa'), default='none')
    dev_p.add_argument('--rdp-port', type=int, default=13389)
    dev_p.add_argument('--vnc-port', type=int, default=5910)
    dev_p.add_argument('--usb-host')
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.cmd == 'run' and args.command and args.command[0] == '--':
        args.command = args.command[1:]
    lab_root = validate_root(args.root) if args.root else validate_root(default_root(args.arch))
    handlers = {
        'doctor': cmd_doctor,
        'inventory': cmd_inventory,
        'status': cmd_status,
        'fetch-virtio': cmd_fetch_virtio,
        'install-iso': cmd_install_iso,
        'import-base': cmd_import_base,
        'seal': cmd_seal,
        'maintain': cmd_maintain,
        'gui': launch_gui_session,
        'ui': launch_ui_shell,
        'run': cmd_run,
        'exec-session1': cmd_exec_session1,
        'dev': cmd_dev,
        'reset-dev': cmd_reset_dev,
    }
    return handlers[args.cmd](args, lab_root)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except LabError as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        sys.exit(2)
