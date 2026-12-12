"""Unit tests for winlab cross-platform guards, QEMU builders, unattend XML, debloat, and GUI."""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

from winlab import __version__
from winlab.cli import build_parser
from winlab.debloat import BLOAT_APPX_PATTERNS, DISABLE_SERVICES, build_debloat_script, parse_debloat_report
from winlab.gui import (
    _rdp_fallback_plan,
    _run_viewer_attempt,
    build_rdp_command,
    launch_gui_session,
    resolve_viewer_binary,
    shared_dir_path,
)
from winlab.host import (
    LabError,
    _is_ignored_daemon,
    check_memory_budget,
    digest_file,
    parse_vm_stat_available,
    pick_free_port,
    reserve_locks,
    validate_root,
    wait_for_ssh,
)
from winlab.qemu_builder import build_qemu_command, default_disk_bus, default_nic_model, default_use_tpm
from winlab.session import WinVMSession, baseline_paths, load_baseline_manifest
from winlab.ui import read_baseline_summary
from winlab.ui_i18n import detect_ui_lang, friendly_error_hint, localize_stage
from winlab.unattend import build_autounattend_xml, build_provision_ps1, default_hostname


class TestVersionAndCli(unittest.TestCase):
    def test_three_part_version(self):
        parts = __version__.split('.')
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(p.isdigit() for p in parts))

    def test_parser_subcommands(self):
        parser = build_parser()
        args = parser.parse_args(['--root', '/tmp/winlab-test', '--arch', 'arm64', 'doctor'])
        self.assertEqual(args.cmd, 'doctor')
        self.assertEqual(args.arch, 'arm64')

        iso_args = parser.parse_args([
            'install-iso', '--win-iso', '/tmp/win11.iso',
            '--edition', 'Windows 11 Pro', '--enable-xiaohe', '--debloat',
        ])
        self.assertEqual(iso_args.cmd, 'install-iso')
        self.assertEqual(iso_args.user, 'tmp')
        self.assertIsNone(iso_args.hostname)
        self.assertTrue(iso_args.enable_xiaohe)
        self.assertTrue(iso_args.debloat)

        gui_args = parser.parse_args(['gui', '--mode', 'release', '--viewer', 'rdp', '--scale', '150'])
        self.assertEqual(gui_args.mode, 'release')
        self.assertEqual(gui_args.viewer, 'rdp')
        self.assertEqual(gui_args.scale, 150)

        ui_args = parser.parse_args(['ui', '--auto-start', '--lang', 'zh', '--mode', 'dev'])
        self.assertEqual(ui_args.cmd, 'ui')
        self.assertTrue(ui_args.auto_start)
        self.assertEqual(ui_args.lang, 'zh')

        ui_override = parser.parse_args(['ui', '--auto-start', '--no-auto-start'])
        self.assertFalse(ui_override.auto_start)


class TestHostGuards(unittest.TestCase):
    def test_validate_root_rejects_relative_and_symlinks(self):
        with self.assertRaises(LabError):
            validate_root('relative/path')
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            target = base / 'real'
            target.mkdir()
            link = base / 'link'
            link.symlink_to(target)
            with self.assertRaises(LabError):
                validate_root(link / 'child')
            self.assertEqual(validate_root(target / 'sub', allowed_parent=base), target / 'sub')
            with self.assertRaises(LabError):
                validate_root(base, allowed_parent=base)

    def test_parse_vm_stat_available(self):
        sample = (
            'Mach Virtual Memory Statistics: (page size of 16384 bytes)\n'
            'Pages free:                               100000.\n'
            'Pages active:                             500000.\n'
            'Pages inactive:                           200000.\n'
            'Pages speculative:                         50000.\n'
            'Pages purgeable:                           25000.\n'
        )
        avail = parse_vm_stat_available(sample)
        self.assertEqual(avail, (100000 + 200000 + 50000 + 25000) * 16384)

    def test_memory_budget_check_meminfo(self):
        with tempfile.TemporaryDirectory() as td:
            mi = Path(td) / 'meminfo'
            mi.write_text('MemTotal: 65536000 kB\nMemAvailable: 20971520 kB\n', encoding='utf-8')
            self.assertGreater(check_memory_budget(8192, meminfo_path=str(mi)), 14 * (1024 ** 3))
            mi.write_text('MemTotal: 65536000 kB\nMemAvailable: 8388608 kB\n', encoding='utf-8')
            with self.assertRaises(LabError):
                check_memory_budget(8192, meminfo_path=str(mi))

    def test_reserve_locks_exclusive(self):
        with tempfile.TemporaryDirectory() as td:
            lock_a = Path(td) / 'a.lock'
            lock_b = Path(td) / 'b.lock'
            with reserve_locks([lock_a, lock_b]):
                with self.assertRaises(LabError):
                    with reserve_locks([lock_a]):
                        pass

    def test_ignored_standing_daemons(self):
        self.assertTrue(_is_ignored_daemon('qemu-system-aarch64 -drive file=/private/var/lib/linux-builder/nixos.qcow2'))
        self.assertTrue(_is_ignored_daemon('qemu-system-aarch64 -drive file=/run/org.nixos.linux-builder/store.img'))
        self.assertFalse(_is_ignored_daemon('qemu-system-aarch64 -name winlab-dev -m 8192'))
        with mock.patch.dict(os.environ, {'WINLAB_IGNORE_VM_SUBSTR': 'orbstack,colima'}):
            self.assertTrue(_is_ignored_daemon('qemu-system-aarch64 -name colima-vm'))
            self.assertFalse(_is_ignored_daemon('qemu-system-aarch64 -name winlab-dev'))

    def test_pick_free_port_non_strict_fallback(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
            holder.bind(('127.0.0.1', 0))
            holder.listen(1)
            busy = holder.getsockname()[1]
            with self.assertRaises(LabError):
                pick_free_port(busy, strict=True)
            alt = pick_free_port(busy, strict=False)
            self.assertNotEqual(alt, busy)
            self.assertGreater(alt, 0)

    def test_wait_for_ssh_honors_cancel_event(self):
        cancel = threading.Event()
        cancel.set()
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None
        with self.assertRaises(LabError) as ctx:
            wait_for_ssh(22222, '/k', '/kh', fake_proc, cancel_event=cancel)
        self.assertIn('cancelled', str(ctx.exception).lower())


class TestQemuBuilder(unittest.TestCase):
    def test_x86_64_linux_kvm_command(self):
        self.assertEqual(default_disk_bus('x86_64'), 'sata')
        self.assertEqual(default_nic_model('x86_64'), 'e1000e')
        cmd = build_qemu_command(
            name='winlab-test', arch='x86_64', disk_path='/d/disk.qcow2', vars_path='/d/vars.fd',
            uefi_code='/ovmf/code.fd', tpm_sock='/s/tpm.sock', qmp_sock='/s/qmp.sock',
            ssh_port=22222, rdp_port=13389, cpus=6, memory_mib=8192,
            net_mode='restricted', display='none', os_name='linux',
        )
        self.assertIn('-enable-kvm', cmd)
        self.assertIn('q35,smm=on', cmd)
        self.assertIn('6,sockets=1,cores=6,threads=1', cmd)
        self.assertEqual(cmd[cmd.index('-cpu') + 1], 'host')
        self.assertIn('tpm-tis,tpmdev=tpm0', cmd)
        self.assertTrue(any('ide-hd,drive=sysdisk,bus=ide.0,bootindex=1' in x for x in cmd))
        netdev = cmd[cmd.index('-netdev') + 1]
        self.assertIn('hostfwd=tcp:127.0.0.1:22222-:22', netdev)
        self.assertIn('hostfwd=tcp:127.0.0.1:13389-:3389', netdev)
        self.assertIn('restrict=on', netdev)
        self.assertIn('e1000e,netdev=net0', cmd)

    def test_arm64_darwin_hvf_iso_install_command(self):
        self.assertEqual(default_disk_bus('arm64'), 'nvme')
        self.assertEqual(default_nic_model('arm64'), 'virtio-net-pci')
        self.assertFalse(default_use_tpm('arm64', 'darwin'))
        self.assertTrue(default_use_tpm('x86_64', 'linux'))
        self.assertTrue(default_use_tpm('arm64', 'linux'))
        cmd = build_qemu_command(
            name='winlab-arm', arch='arm64', disk_path='/d/staged.qcow2', vars_path='/d/vars.fd',
            uefi_code='/edk2/edk2-aarch64-code.fd', tpm_sock=None, qmp_sock='/s/qmp.sock',
            ssh_port=22222, cpus=6, memory_mib=8192, net_mode='nat', display='cocoa',
            cdroms=('/iso/win11-arm64.iso', '/iso/virtio-win.iso', '/iso/seed.iso'),
            os_name='darwin',
        )
        self.assertIn('qemu-system-aarch64', cmd)
        self.assertIn('hvf', cmd)
        self.assertIn('virt,highmem=on', cmd)
        self.assertNotIn('tpm-tis-device,tpmdev=tpm0', cmd)
        self.assertIn('ramfb', cmd)
        self.assertIn('cocoa', cmd)
        self.assertIn('usb-kbd', cmd)
        self.assertIn('usb-tablet', cmd)
        self.assertIn('nvme,drive=sysdisk,serial=winlab01,bootindex=2', cmd)
        self.assertIn('usb-storage,drive=cd0,removable=on,bootindex=1', cmd)
        self.assertIn('usb-storage,drive=cd1,removable=on', cmd)
        self.assertIn('usb-storage,drive=cd2,removable=on', cmd)
        self.assertIn('virtio-net-pci,netdev=net0', cmd)
        netdev = cmd[cmd.index('-netdev') + 1]
        self.assertNotIn('restrict=on', netdev)

        cmd_linux_arm = build_qemu_command(
            name='winlab-arm-kvm', arch='arm64', disk_path='/d/staged.qcow2', vars_path='/d/vars.fd',
            uefi_code='/edk2/edk2-aarch64-code.fd', tpm_sock='/s/tpm.sock', qmp_sock='/s/qmp.sock',
            ssh_port=22222, os_name='linux',
        )
        self.assertIn('tpm-tis-device,tpmdev=tpm0', cmd_linux_arm)

    def test_bounds_validation(self):
        base_kw = dict(
            name='t', arch='arm64', disk_path='/d/a', vars_path='/d/v', uefi_code='/d/c',
            tpm_sock='/s/t', qmp_sock='/s/q', ssh_port=22222, os_name='darwin',
        )
        with self.assertRaises(LabError):
            build_qemu_command(**base_kw, cpus=16)
        with self.assertRaises(LabError):
            build_qemu_command(**base_kw, memory_mib=2048)
        with self.assertRaises(LabError):
            build_qemu_command(**base_kw, usb_host='invalid')


class TestUnattendAndDebloat(unittest.TestCase):
    def test_autounattend_xml_valid_both_arches(self):
        self.assertEqual(default_hostname('arm64'), 'WIN11-ARM64')
        self.assertEqual(default_hostname('x86_64'), 'WIN11-X64')
        for arch, expected_warch, expected_varch, expected_host in (
            ('arm64', 'arm64', 'ARM64', 'WIN11-ARM64'),
            ('x86_64', 'amd64', 'amd64', 'WIN11-X64'),
        ):
            xml_text = build_autounattend_xml(
                arch=arch, username='tmp', password='P@ss<&>1',
                edition='Windows 11 Pro', ui_lang='zh-TW', image_index=6 if arch == 'arm64' else None,
            )
            root = ET.fromstring(xml_text)
            self.assertTrue(root.tag.endswith('unattend'))
            self.assertIn(f'<ComputerName>{expected_host}</ComputerName>', xml_text)
            self.assertIn('<Name>tmp</Name>', xml_text)
            self.assertIn('<UILanguage>zh-TW</UILanguage>', xml_text)
            self.assertIn('<WillShowUI>Never</WillShowUI>', xml_text)
            self.assertIn('VK7JG-NPHTM-C97JM-9MPGT-3V66T', xml_text)
            if arch == 'arm64':
                self.assertIn('<Key>/IMAGE/INDEX</Key>', xml_text)
                self.assertIn('<Value>6</Value>', xml_text)
            else:
                self.assertIn('<Key>/IMAGE/NAME</Key>', xml_text)
            self.assertIn(f'processorArchitecture="{expected_warch}"', xml_text)
            self.assertIn(f'D:\\NetKVM\\w11\\{expected_varch}', xml_text)
            self.assertIn(f'E:\\NetKVM\\w11\\{expected_varch}', xml_text)
            self.assertIn(f'F:\\NetKVM\\w11\\{expected_varch}', xml_text)
            self.assertIn('BypassTPMCheck', xml_text)
            self.assertIn('BypassNRO', xml_text)
            self.assertIn('WINLAB_SEED', xml_text)

    def test_provision_ps1_content(self):
        ps = build_provision_ps1(['ssh-ed25519 AAAA test@host'], arch='arm64', enable_xiaohe=True)
        self.assertIn('w11\\\\ARM64', ps)
        self.assertIn('PasswordAuthentication no', ps)
        self.assertIn('WinLab-SSH-In', ps)
        self.assertIn('WinLab-RDP-In', ps)
        self.assertIn('*S-1-5-32-544:F', ps)
        self.assertIn('fDenyTSConnections', ps)
        self.assertIn('Xiaohe*2*', ps)

    def test_debloat_preserves_essential_components(self):
        joined_apps = ' '.join(BLOAT_APPX_PATTERNS).lower()
        for keep in ('terminal', 'vclibs', 'notepad', 'sechealth', 'languageexperiencepack', 'inputapp'):
            self.assertNotIn(keep, joined_apps)
        lower_svcs = {s.lower() for s in DISABLE_SERVICES}
        for keep_svc in ('windefend', 'sense', 'mpssvc', 'sshd', 'termservice', 'dhcp', 'dnscache'):
            self.assertNotIn(keep_svc, lower_svcs)
        script = build_debloat_script(guest_user='tmp')
        self.assertIn('LabShare.lnk', script)
        self.assertIn('__DEBLOAT_JSON__=', script)
        parsed = parse_debloat_report('log line\n__DEBLOAT_JSON__={"removed_apps": 29, "defender_rt": true}\n')
        self.assertEqual(parsed['removed_apps'], 29)
        self.assertTrue(parsed['defender_rt'])


class TestGuiAndBaseline(unittest.TestCase):
    def test_rdp_command_never_leaks_password_in_argv(self):
        cmd_mac = build_rdp_command(
            'sdl-freerdp', '/nix/store/x/bin/sdl-freerdp',
            rdp_port=13389, guest_user='tmp', shared_dir='/tmp/share',
            mode='dev', arch='arm64', os_name='darwin',
        )
        self.assertIn('/from-stdin:force', cmd_mac)
        self.assertIn('/t:Windows 11 Lab (ARM64)', cmd_mac)
        self.assertIn('/sound', cmd_mac)
        self.assertNotIn('/sound:sys:pulse', cmd_mac)
        self.assertIn('+dynamic-resolution', cmd_mac)
        self.assertIn('/drive:LabShare,/tmp/share', cmd_mac)
        self.assertIn('-sdl-connection-dialog', cmd_mac)
        self.assertFalse(any(a.startswith('/p:') for a in cmd_mac))

        cmd_linux = build_rdp_command(
            'xfreerdp', '/usr/bin/xfreerdp',
            rdp_port=13389, guest_user='tmp', shared_dir='/tmp/share',
            mode='release', arch='x86_64', os_name='linux',
        )
        self.assertIn('/sound:sys:pulse', cmd_linux)
        self.assertIn('/t:Windows 11 Lab (x64) - Clean Snapshot', cmd_linux)
        self.assertNotIn('-sdl-connection-dialog', cmd_linux)

        cmd_nosnd = build_rdp_command(
            'sdl-freerdp', '/usr/bin/sdl-freerdp',
            rdp_port=13389, guest_user='tmp', shared_dir='/tmp/share',
            mode='dev', arch='x86_64', os_name='linux', enable_sound=False,
        )
        self.assertFalse(any(a.startswith('/sound') for a in cmd_nosnd))

    def test_rdp_fallback_plan_linux_vs_darwin(self):
        with mock.patch('shutil.which', side_effect=lambda x: '/usr/bin/xfreerdp' if x == 'xfreerdp' else None):
            linux_plan = _rdp_fallback_plan(
                'sdl-freerdp', '/usr/bin/sdl-freerdp',
                base_env={'WAYLAND_DISPLAY': 'wayland-0'}, os_name='linux',
            )
            labels = [item[0] for item in linux_plan]
            self.assertEqual(labels, ['primary', 'sdl-x11', 'xfreerdp', 'no-sound'])
            self.assertEqual(linux_plan[0][3]['SDL_VIDEODRIVER'], 'wayland')
            self.assertEqual(linux_plan[1][3]['SDL_VIDEODRIVER'], 'x11')
            self.assertFalse(linux_plan[-1][4])

            mac_plan = _rdp_fallback_plan(
                'sdl-freerdp', '/opt/bin/sdl-freerdp',
                base_env={}, os_name='darwin',
            )
            self.assertEqual([item[0] for item in mac_plan], ['primary'])

    def test_run_viewer_attempt_only_emits_connected_when_stable(self):
        with tempfile.TemporaryDirectory() as td:
            log_p = Path(td) / 'viewer.log'
            connected = []
            rc, _ = _run_viewer_attempt(
                [sys.executable, '-c', 'import sys; print("boom"); sys.exit(2)'],
                dict(os.environ), rdp_pw=None, log_path=log_p,
                on_connected=lambda: connected.append(True), stable_s=0.4,
            )
            self.assertEqual(rc, 2)
            self.assertEqual(connected, [])
            self.assertIn('boom', log_p.read_text(encoding='utf-8'))

    def test_launch_gui_session_emits_error_on_preflight_failure(self):
        with tempfile.TemporaryDirectory() as td:
            args = build_parser().parse_args(['gui', '--mode', 'dev'])
            events = []
            with mock.patch('winlab.gui.active_machines', return_value=[{'pid': 123, 'executable': 'qemu'}]):
                with self.assertRaises(LabError):
                    launch_gui_session(
                        args, Path(td),
                        progress_cb=lambda s, t, d='': events.append((s, t, d)),
                        use_dialogs=False,
                    )
            self.assertEqual(events[0][0], 'preflight')
            self.assertEqual(events[-1][0], 'error')
            self.assertIn('Another VM or emulator', events[-1][2])

    def test_ui_helpers_and_i18n(self):
        with mock.patch.dict(os.environ, {'WINLAB_UI_LANG': '', 'LC_ALL': '', 'LC_MESSAGES': '', 'LANG': 'zh_CN.UTF-8'}):
            self.assertEqual(detect_ui_lang('auto'), 'zh')
            self.assertEqual(detect_ui_lang('en'), 'en')
        with mock.patch.dict(os.environ, {'WINLAB_UI_LANG': '', 'LC_ALL': '', 'LC_MESSAGES': '', 'LANG': 'en_US.UTF-8'}):
            self.assertEqual(detect_ui_lang('auto'), 'en')
        self.assertIn('另一个虚拟机', friendly_error_hint('Another owner holds lock /tmp/host.lock', 'zh'))
        self.assertIn('Another VM', friendly_error_hint('Another owner holds lock /tmp/host.lock', 'en'))
        self.assertIn('(12s)', localize_stage('boot_wait', 'Waiting for Windows 11 boot (12s)', 'zh'))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertIsNone(read_baseline_summary(root))
            bp = baseline_paths(root)
            bp['dir'].mkdir(parents=True)
            bp['manifest'].write_text(json.dumps({
                'arch': 'arm64',
                'guest_hostname': 'WIN11-ARM64',
                'guest_user': 'tmp',
                'windows_build': '26300.9457',
                'baseline_size': int(13.5 * (1024 ** 3)),
            }), encoding='utf-8')
            summary = read_baseline_summary(root)
            self.assertIn('WIN11-ARM64', summary)
            self.assertIn('13.5 GiB', summary)

    def test_shared_dir_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            p = shared_dir_path(Path(td))
            self.assertEqual(p.stat().st_mode & 0o777, 0o700)
            self.assertTrue((p / 'README.txt').is_file())

    def test_resolve_viewer_preference(self):
        with mock.patch('shutil.which', side_effect=lambda x: f'/bin/{x}' if x == 'sdl-freerdp' else None):
            self.assertEqual(resolve_viewer_binary('auto'), ('sdl-freerdp', '/bin/sdl-freerdp'))
            with self.assertRaises(LabError):
                resolve_viewer_binary('spice')

    def test_load_baseline_manifest_integrity_and_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bp = baseline_paths(root)
            bp['dir'].mkdir(parents=True)
            bp['disk'].write_bytes(b'qcow2-stub')
            bp['vars'].write_bytes(b'vars-stub')
            bp['tpm'].mkdir()
            os.chmod(bp['disk'], 0o444)
            manifest = {
                'schema_version': 1,
                'guest_user': 'tmp',
                'baseline_size': bp['disk'].stat().st_size,
                'vars_sha256': digest_file(bp['vars']),
            }
            bp['manifest'].write_text(json.dumps(manifest), encoding='utf-8')
            loaded = load_baseline_manifest(root)
            self.assertIn(loaded['arch'], ('arm64', 'x86_64'))
            self.assertIn(loaded['disk_bus'], ('nvme', 'sata'))
            self.assertIn(loaded['nic_model'], ('virtio-net-pci', 'e1000e'))

            os.chmod(bp['disk'], 0o600)
            with self.assertRaises(LabError):
                load_baseline_manifest(root)

    def test_large_powershell_uses_scp_file_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            s = WinVMSession(
                lab_root=root, run_tag='ps-test', disk_path=root / 'd.qcow2',
                vars_path=root / 'v.fd', tpm_dir=root / 'tpm', mode='dev',
                key_path=root / 'k', arch='arm64', guest_user='tmp',
            )
            s.ssh_port = 22222
            long_script = 'Write-Output "ok"\n' * 300
            with mock.patch('winlab.session.scp_to_guest') as m_scp, \
                 mock.patch('winlab.session.ssh_run') as m_ssh:
                m_ssh.return_value = mock.Mock(returncode=0, stdout='ok', stderr='')
                res = s.powershell(long_script)
                self.assertEqual(res.returncode, 0)
                m_scp.assert_called_once()
                self.assertIn('-File "C:/Windows/Temp/_winlab_', m_ssh.call_args_list[0].args[3])


if __name__ == '__main__':
    unittest.main()
