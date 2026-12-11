"""Baseline import, unattended ISO install, hardening, sealing, and maintenance."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import urllib.request

from winlab import __version__
from winlab.debloat import build_debloat_script, parse_debloat_report
from winlab.host import (
    LabError,
    SCHEMA_VERSION,
    atomic_json,
    digest_file,
    ensure_lab_keypair,
    find_firmware,
    host_arch,
    run_id,
    utc_now,
)
from winlab.qemu_builder import default_disk_bus, default_nic_model
from winlab.session import WinVMSession, baseline_paths, load_baseline_manifest
from winlab.unattend import VIRTIO_WIN_STABLE_URL, build_seed_iso, default_hostname


def cmd_fetch_virtio(args, lab_root):
    iso_dir = Path(lab_root) / 'sources/iso'
    iso_dir.mkdir(parents=True, exist_ok=True)
    (Path(lab_root) / 'sources/.keep').touch()
    target = iso_dir / 'virtio-win.iso'
    if target.is_file() and not args.force:
        info = {'virtio_iso': str(target), 'size_bytes': target.stat().st_size, 'sha256': digest_file(target), 'cached': True}
        print(json.dumps(info, indent=2))
        return 0
    tmp = target.with_name('virtio-win.iso.part')
    url = args.url or VIRTIO_WIN_STABLE_URL
    curl = shutil.which('curl')
    try:
        if curl:
            subprocess.run(
                [curl, '-fL', '--retry', '3', '--retry-delay', '2', '-C', '-',
                 '-A', f'winlab/{__version__}', '-o', str(tmp), url],
                check=True,
            )
        else:
            req = urllib.request.Request(url, headers={'User-Agent': f'winlab/{__version__}'})
            with urllib.request.urlopen(req, timeout=120) as resp, tmp.open('wb') as out:
                shutil.copyfileobj(resp, out, length=4 * 1024 * 1024)
        tmp.replace(target)
    finally:
        if tmp.exists():
            tmp.unlink()
    info = {'virtio_iso': str(target), 'size_bytes': target.stat().st_size, 'sha256': digest_file(target), 'url': url}
    atomic_json(iso_dir / 'virtio-win.json', info)
    print(json.dumps(info, indent=2))
    return 0


def cmd_import_base(args, lab_root):
    src = Path(args.from_image).expanduser().resolve()
    if not src.is_file():
        raise LabError(f'Source archive not found: {src}')
    arch = args.arch or host_arch()
    bp = baseline_paths(lab_root)
    bp['dir'].mkdir(parents=True, exist_ok=True)
    (lab_root / 'sources/.keep').touch()
    raw_tmp = lab_root / 'work/import-raw.img'
    raw_tmp.parent.mkdir(parents=True, exist_ok=True)
    try:
        if src.suffix == '.zst':
            subprocess.run(['zstd', '-dc', str(src), '-o', str(raw_tmp)], check=True)
            if args.expected_raw_sha256:
                actual = digest_file(raw_tmp)
                if actual.lower() != args.expected_raw_sha256.lower():
                    raise LabError(f'Raw SHA-256 mismatch: {actual} != {args.expected_raw_sha256}')
            in_fmt, in_path = 'raw', raw_tmp
        elif src.suffix == '.qcow2':
            in_fmt, in_path = 'qcow2', src
        else:
            in_fmt, in_path = 'raw', src

        staged = bp['staged']
        if staged.exists():
            os.chmod(staged, 0o600)
            staged.unlink()
        subprocess.run(
            ['qemu-img', 'convert', '-f', in_fmt, '-O', 'qcow2', str(in_path), str(staged)],
            check=True,
        )
        os.chmod(staged, 0o600)
    finally:
        if raw_tmp.exists():
            raw_tmp.unlink()

    if args.vars_src:
        shutil.copy2(Path(args.vars_src).expanduser(), bp['vars'])
    elif not bp['vars'].is_file():
        _, vars_tpl = find_firmware(arch)
        shutil.copy2(vars_tpl, bp['vars'])
    os.chmod(bp['vars'], 0o600)

    if args.tpm_src:
        if bp['tpm'].exists():
            shutil.rmtree(bp['tpm'])
        shutil.copytree(Path(args.tpm_src).expanduser(), bp['tpm'])
    else:
        bp['tpm'].mkdir(parents=True, exist_ok=True)
    os.chmod(bp['tpm'], 0o700)

    print(json.dumps({
        'arch': arch,
        'staged_disk': str(bp['staged']),
        'staged_size_bytes': bp['staged'].stat().st_size,
        'vars_fd': str(bp['vars']),
        'tpm_dir': str(bp['tpm']),
    }, indent=2))
    return 0


def authorize_and_harden_guest(session, pubkeys, update_defender, enable_rdp, autologon_pw):
    quoted_keys = ', '.join("'" + k.strip().replace("'", "''") + "'" for k in pubkeys if k.strip())
    lines = [
        '$ErrorActionPreference = "Stop"',
        '$akPath = "C:\\ProgramData\\ssh\\administrators_authorized_keys"',
        '$existing = @()',
        'if (Test-Path $akPath) { $existing = @(Get-Content $akPath | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" }) }',
        f'$toAdd = @({quoted_keys})',
        '$merged = @(@($existing) + @($toAdd) | Where-Object { $_ -ne "" } | Select-Object -Unique)',
        'if (Test-Path $akPath) { icacls $akPath /grant "*S-1-5-32-544:F" | Out-Null; attrib -R $akPath }',
        'Set-Content -Path $akPath -Value $merged -Encoding ASCII',
        'icacls $akPath /inheritance:r /grant "*S-1-5-32-544:F" /grant "*S-1-5-18:F" | Out-Null',
        'Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -like "*OpenSSH*" -or $_.Name -like "*WinLab-SSH*" -or $_.Name -like "*WinVmLab-SSH*" } | Remove-NetFirewallRule -ErrorAction SilentlyContinue',
        'New-NetFirewallRule -Name "WinLab-SSH-In" -DisplayName "WinLab OpenSSH Server (TCP-In)" -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 -Profile Any -RemoteAddress Any | Out-Null',
        'Set-ItemProperty -Path "HKLM:\\SYSTEM\\CurrentControlSet\\Control" -Name "PortableOperatingSystem" -Value 0 -Type DWord -ErrorAction SilentlyContinue',
        'Set-ItemProperty -Path "HKLM:\\SYSTEM\\CurrentControlSet\\Services\\storahci" -Name "Start" -Value 0 -Type DWord -ErrorAction SilentlyContinue',
        'Set-ItemProperty -Path "HKLM:\\SYSTEM\\CurrentControlSet\\Services\\storahci\\StartOverride" -Name "0" -Value 0 -Type DWord -ErrorAction SilentlyContinue',
        '"san policy=onlineall" | diskpart | Out-Null',
        'powercfg /change monitor-timeout-ac 0',
        'powercfg /change standby-timeout-ac 0',
        'powercfg /change disk-timeout-ac 0',
    ]
    if enable_rdp:
        lines += [
            'Set-ItemProperty -Path "HKLM:\\System\\CurrentControlSet\\Control\\Terminal Server" -Name "fDenyTSConnections" -Value 0',
            'Get-NetFirewallRule -Group "@FirewallAPI.dll,-28752" -ErrorAction SilentlyContinue | Set-NetFirewallRule -Enabled True -Profile Any -RemoteAddress Any -ErrorAction SilentlyContinue',
            'Get-NetFirewallRule -Name "WinLab-RDP-In" -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue',
            'New-NetFirewallRule -Name "WinLab-RDP-In" -DisplayName "WinLab Remote Desktop (TCP-In)" -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 3389 -Profile Any -RemoteAddress Any | Out-Null',
        ]
    if autologon_pw:
        pw_esc = autologon_pw.replace("'", "''")
        lines += [
            '$wl = "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon"',
            'Set-ItemProperty -Path $wl -Name "AutoAdminLogon" -Value "1"',
            f'Set-ItemProperty -Path $wl -Name "DefaultUserName" -Value "{session.guest_user}"',
            f"Set-ItemProperty -Path $wl -Name 'DefaultPassword' -Value '{pw_esc}'",
            'Set-ItemProperty -Path $wl -Name "DefaultDomainName" -Value "."',
        ]
    if update_defender:
        lines += ['Update-MpSignature -ErrorAction Continue']
    lines += [
        '$os = Get-ItemProperty "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion"',
        '$mp = Get-MpComputerStatus',
        '@{ build = "$($os.DisplayVersion) ($($os.CurrentBuild).$($os.UBR))"; '
        'hostname = $env:COMPUTERNAME; '
        'defender_rt = $mp.RealTimeProtectionEnabled; '
        'defender_sig = $mp.AntivirusSignatureVersion; '
        'ssh_keys = $merged.Count } | ConvertTo-Json -Compress',
    ]
    res = session.powershell('\n'.join(lines), timeout=300)
    if res.returncode != 0:
        raise LabError(f'Guest seal script failed (rc={res.returncode}):\n{res.stdout}\n{res.stderr}')
    for line in reversed(res.stdout.splitlines()):
        if line.strip().startswith('{'):
            return json.loads(line.strip())
    raise LabError(f'Unexpected seal output:\n{res.stdout}')


def finalize_baseline(lab_root, staged_disk, vars_fd, arch, disk_bus, nic_model, guest_info, guest_user):
    bp = baseline_paths(lab_root)
    final_tmp = bp['dir'] / 'baseline.qcow2.new'
    if final_tmp.exists():
        final_tmp.unlink()
    subprocess.run(
        ['qemu-img', 'convert', '-f', 'qcow2', '-O', 'qcow2', str(staged_disk), str(final_tmp)],
        check=True,
    )
    if bp['disk'].exists():
        os.chmod(bp['disk'], 0o600)
        bp['disk'].unlink()
    final_tmp.replace(bp['disk'])
    os.chmod(bp['disk'], 0o444)
    os.chmod(vars_fd, 0o444)
    if staged_disk != bp['disk'] and staged_disk.exists():
        staged_disk.unlink()

    manifest = {
        'schema_version': SCHEMA_VERSION,
        'arch': arch,
        'sealed_utc': utc_now(),
        'disk_bus': disk_bus,
        'nic_model': nic_model,
        'guest_user': guest_user,
        'guest_hostname': guest_info.get('hostname') or default_hostname(arch),
        'baseline_size': bp['disk'].stat().st_size,
        'vars_sha256': digest_file(vars_fd),
        'windows_build': guest_info.get('build'),
        'defender_realtime': guest_info.get('defender_rt'),
        'defender_signature': guest_info.get('defender_sig'),
        'authorized_keys_count': guest_info.get('ssh_keys'),
    }
    atomic_json(bp['manifest'], manifest)
    return manifest


def cmd_install_iso(args, lab_root):
    win_iso = Path(args.win_iso).expanduser().resolve()
    if not win_iso.is_file():
        raise LabError(f'Windows 11 ISO not found: {win_iso}')
    virtio_iso = Path(args.virtio_iso).expanduser().resolve() if args.virtio_iso else (Path(lab_root) / 'sources/iso/virtio-win.iso')
    if not virtio_iso.is_file():
        raise LabError(f'virtio-win ISO not found: {virtio_iso} (run `winlab fetch-virtio` first)')

    pw = os.environ.get(args.password_env, '').strip() if args.password_env else ''
    if not pw:
        raise LabError(f'Set local VM password in env var {args.password_env} before running install-iso')

    arch = args.arch or host_arch()
    bp = baseline_paths(lab_root)
    bp['dir'].mkdir(parents=True, exist_ok=True)
    (Path(lab_root) / 'sources/.keep').touch()
    lab_priv, lab_pub = ensure_lab_keypair(lab_root)
    pubkeys = [lab_pub.read_text(encoding='utf-8').strip()]
    for extra in args.extra_pubkey:
        pubkeys.append(Path(extra).expanduser().read_text(encoding='utf-8').strip())

    # Save host-local 0600 RDP password file for one-click GUI attach
    rdp_pw_file = Path(lab_root) / 'sources/keys/rdp-password'
    rdp_pw_file.write_text(pw + '\n', encoding='utf-8')
    os.chmod(rdp_pw_file, 0o600)

    staged = bp['staged']
    if staged.exists():
        os.chmod(staged, 0o600)
        staged.unlink()
    subprocess.run(['qemu-img', 'create', '-f', 'qcow2', str(staged), f'{int(args.disk_gib)}G'], check=True)
    os.chmod(staged, 0o600)

    _, vars_tpl = find_firmware(arch)
    shutil.copy2(vars_tpl, bp['vars'])
    os.chmod(bp['vars'], 0o600)
    if bp['tpm'].exists():
        shutil.rmtree(bp['tpm'])
    bp['tpm'].mkdir(parents=True, exist_ok=True)
    os.chmod(bp['tpm'], 0o700)

    seed_iso = Path(lab_root) / 'work' / f'seed-{run_id("iso")}.iso'
    guest_hostname = args.hostname or default_hostname(arch)
    build_seed_iso(
        seed_iso, arch=arch, username=args.user, password=pw, pubkeys=pubkeys,
        hostname=guest_hostname, edition=args.edition, image_index=args.image_index,
        ui_lang=args.ui_lang, enable_xiaohe=args.enable_xiaohe,
    )
    disk_bus = args.disk_bus or default_disk_bus(arch)
    nic_model = args.nic_model or default_nic_model(arch)
    debloat_report = None
    try:
        with WinVMSession(
            lab_root=lab_root, run_tag=run_id('install-iso'), disk_path=staged,
            vars_path=bp['vars'], tpm_dir=bp['tpm'], mode='install-iso', key_path=lab_priv,
            arch=arch, guest_user=args.user, cpus=args.cpus, memory_mib=args.memory_mib,
            disk_bus=disk_bus, nic_model=nic_model, net_mode='nat', display=args.display,
            cdroms=(win_iso, virtio_iso, seed_iso), boot_timeout=args.install_timeout,
            boot_key_pulses=True, host_lock=args.host_lock,
        ) as session:
            if args.debloat:
                res = session.powershell(build_debloat_script(guest_user=args.user), timeout=600)
                (session.evidence_dir / 'debloat.log').write_text(res.stdout + '\n' + res.stderr, encoding='utf-8')
                debloat_report = parse_debloat_report(res.stdout)
            guest_info = authorize_and_harden_guest(session, pubkeys, True, True, pw)
    finally:
        if seed_iso.exists():
            seed_iso.unlink()

    manifest = finalize_baseline(
        lab_root, staged, bp['vars'], arch, disk_bus, nic_model, guest_info, args.user,
    )
    if debloat_report:
        manifest['debloated'] = True
        manifest['debloat_report'] = debloat_report
        atomic_json(bp['manifest'], manifest)
    print(json.dumps(manifest, indent=2))
    return 0


def cmd_seal(args, lab_root):
    bp = baseline_paths(lab_root)
    if not bp['staged'].is_file():
        raise LabError(f"Staged baseline not found: {bp['staged']} (run import-base first)")
    arch = args.arch or host_arch()
    _, lab_pub = ensure_lab_keypair(lab_root)
    pubkeys = [lab_pub.read_text(encoding='utf-8').strip()]
    for extra in args.extra_pubkey:
        pubkeys.append(Path(extra).expanduser().read_text(encoding='utf-8').strip())
    autologon_pw = os.environ.get(args.autologon_password_env, '') if args.autologon_password_env else ''

    key_path = None if args.bootstrap_agent else Path(args.bootstrap_key).expanduser()
    if not args.bootstrap_agent and not args.bootstrap_key:
        raise LabError('seal requires either --bootstrap-key <path> or --bootstrap-agent')
    net_mode = 'nat' if args.update_defender else 'restricted'
    boot_bus = args.disk_bus or default_disk_bus(arch)
    nic = default_nic_model(arch)
    with WinVMSession(
        lab_root=lab_root, run_tag=run_id('seal'), disk_path=bp['staged'], vars_path=bp['vars'],
        tpm_dir=bp['tpm'], mode='seal', key_path=key_path, arch=arch,
        guest_user=args.user, cpus=args.cpus, memory_mib=args.memory_mib,
        disk_bus=boot_bus, nic_model=nic, net_mode=net_mode, boot_timeout=args.boot_timeout,
        host_lock=args.host_lock,
    ) as session:
        guest_info = authorize_and_harden_guest(
            session, pubkeys, args.update_defender, args.enable_rdp, autologon_pw,
        )

    final_bus = default_disk_bus(arch)
    manifest = finalize_baseline(
        lab_root, bp['staged'], bp['vars'], arch, final_bus, nic, guest_info, args.user,
    )
    print(json.dumps(manifest, indent=2))
    return 0


def cmd_maintain(args, lab_root):
    manifest = load_baseline_manifest(lab_root)
    bp = baseline_paths(lab_root)
    lab_priv, _ = ensure_lab_keypair(lab_root)
    work_dir = lab_root / 'work' / run_id('maintain')
    work_dir.mkdir(parents=True, exist_ok=True)
    work_disk = work_dir / 'maint.qcow2'
    work_vars = work_dir / 'vars.fd'
    work_tpm = work_dir / 'tpm'
    debloat_report = None
    try:
        shutil.copy2(bp['disk'], work_disk)
        os.chmod(work_disk, 0o600)
        shutil.copy2(bp['vars'], work_vars)
        os.chmod(work_vars, 0o600)
        shutil.copytree(bp['tpm'], work_tpm)
        os.chmod(work_tpm, 0o700)
        for f in work_tpm.rglob('*'):
            if f.is_file():
                os.chmod(f, 0o600)

        net_mode = 'restricted' if args.skip_defender else 'nat'
        with WinVMSession(
            lab_root=lab_root, run_tag=work_dir.name, disk_path=work_disk, vars_path=work_vars,
            tpm_dir=work_tpm, mode='maintain', key_path=lab_priv, arch=manifest['arch'],
            guest_user=manifest['guest_user'], cpus=args.cpus, memory_mib=args.memory_mib,
            disk_bus=manifest['disk_bus'], nic_model=manifest['nic_model'],
            net_mode=net_mode, boot_timeout=args.boot_timeout, host_lock=args.host_lock,
        ) as session:
            if args.debloat:
                res = session.powershell(build_debloat_script(guest_user=manifest['guest_user']), timeout=600)
                (session.evidence_dir / 'debloat.log').write_text(res.stdout + '\n' + res.stderr, encoding='utf-8')
                debloat_report = parse_debloat_report(res.stdout)
                if not debloat_report:
                    raise LabError(f'Debloat script did not emit summary JSON:\n{res.stdout}\n{res.stderr}')
            if getattr(args, 'enable_xiaohe', False):
                ime_ps = (
                    '$langs = New-WinUserLanguageList en-US\n'
                    '$langs.Add("zh-Hans-CN")\n'
                    'Set-WinUserLanguageList $langs -Force\n'
                    '$hives = @("HKCU:")\n'
                    'try {\n'
                    f'  $sid = (New-Object System.Security.Principal.NTAccount("{manifest["guest_user"]}")).Translate([System.Security.Principal.SecurityIdentifier]).Value\n'
                    '  if (Test-Path "Registry::HKEY_USERS\\$sid") { $hives += "Registry::HKEY_USERS\\$sid" }\n'
                    '} catch {}\n'
                    'foreach ($h in ($hives | Select-Object -Unique)) {\n'
                    '  $chs = "$h\\Software\\Microsoft\\InputMethod\\Settings\\CHS"\n'
                    '  New-Item -Path $chs -Force | Out-Null\n'
                    '  Set-ItemProperty -Path $chs -Name "Enable Double Pinyin" -Value 1 -Type DWord\n'
                    '  Set-ItemProperty -Path $chs -Name "DoublePinyinScheme" -Value 10 -Type DWord\n'
                    '  Set-ItemProperty -Path $chs -Name "UserDefinedDoublePinyinScheme0" -Value "Xiaohe*2*^*iuvdjhcwfg xmlnpbksqszxkrltvyovt"\n'
                    '}\n'
                )
                res_ime = session.powershell(ime_ps, timeout=120)
                if res_ime.returncode != 0:
                    raise LabError(f'Xiaohe IME setup failed (rc={res_ime.returncode}):\n{res_ime.stdout}\n{res_ime.stderr}')
            guest_info = authorize_and_harden_guest(
                session, [], not args.skip_defender, True, '',
            )

        os.chmod(bp['vars'], 0o600)
        shutil.copy2(work_vars, bp['vars'])
        shutil.rmtree(bp['tpm'])
        shutil.copytree(work_tpm, bp['tpm'])
        new_manifest = finalize_baseline(
            lab_root, work_disk, bp['vars'], manifest['arch'],
            manifest['disk_bus'], manifest['nic_model'], guest_info, manifest['guest_user'],
        )
        if debloat_report:
            new_manifest['debloated'] = True
            new_manifest['debloat_report'] = debloat_report
            atomic_json(bp['manifest'], new_manifest)
        elif manifest.get('debloated'):
            new_manifest['debloated'] = True
            if manifest.get('debloat_report'):
                new_manifest['debloat_report'] = manifest['debloat_report']
            atomic_json(bp['manifest'], new_manifest)
        if args.reset_dev:
            dev_dir = lab_root / 'work/dev'
            if dev_dir.exists():
                shutil.rmtree(dev_dir)
        print(json.dumps(new_manifest, indent=2))
        return 0
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
