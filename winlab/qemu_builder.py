"""Dual-architecture QEMU command builder (Linux x86_64 KVM & macOS/Linux arm64 HVF/KVM)."""
import shutil
from winlab.host import LabError, host_os


def default_disk_bus(arch):
    return 'nvme' if arch == 'arm64' else 'sata'


def default_nic_model(arch):
    return 'virtio-net-pci' if arch == 'arm64' else 'e1000e'


def default_use_tpm(arch, os_name=None):
    """Enable swtpm where QEMU accelerator supports it.

    Upstream QEMU on macOS Apple Silicon (HVF) rejects tpm-tis-device with
    HV_BAD_ARGUMENT due to 16 KiB host page-size MMIO mapping constraints.
    """
    platform_os = os_name or host_os()
    return not (platform_os == 'darwin' and arch == 'arm64')


def build_qemu_command(
    *,
    name,
    arch,
    disk_path,
    vars_path,
    uefi_code,
    tpm_sock=None,
    qmp_sock,
    ssh_port,
    cpus=6,
    memory_mib=8192,
    cpu_affinity='0-5',
    disk_bus=None,
    nic_model=None,
    use_tpm=None,
    net_mode='restricted',
    display='none',
    vnc_port=None,
    spice_sock=None,
    rdp_port=None,
    usb_host=None,
    qemu_log=None,
    cdroms=(),
    os_name=None,
    qemu_bin=None,
):
    if arch not in ('x86_64', 'arm64'):
        raise LabError(f'Unsupported guest architecture: {arch}')
    if cpus < 1 or cpus > 12:
        raise LabError(f'vCPU count out of safe bounds (1..12): {cpus}')
    if memory_mib < 4096 or memory_mib > 32768:
        raise LabError(f'VM memory out of safe bounds (4096..32768 MiB): {memory_mib}')
    if net_mode not in ('restricted', 'nat'):
        raise LabError(f'Unsupported net mode: {net_mode}')
    if display not in ('none', 'vnc', 'spice', 'cocoa'):
        raise LabError(f'Unsupported display mode: {display}')

    platform_os = os_name or host_os()
    bus = disk_bus or default_disk_bus(arch)
    nic = nic_model or default_nic_model(arch)
    tpm_enabled = default_use_tpm(arch, platform_os) if use_tpm is None else bool(use_tpm)
    if tpm_enabled and not tpm_sock:
        raise LabError('TPM enabled but tpm_sock was not provided')

    cmd = []
    if platform_os == 'linux':
        cmd += ['nice', '-n', '15']
        if cpu_affinity and shutil.which('taskset'):
            cmd += ['taskset', '-c', str(cpu_affinity)]
    else:
        cmd += ['nice', '-n', '10']

    exe = str(qemu_bin) if qemu_bin else ('qemu-system-aarch64' if arch == 'arm64' else 'qemu-system-x86_64')
    cmd += [exe, '-name', name]

    if arch == 'x86_64':
        if platform_os == 'linux':
            cmd += ['-enable-kvm']
        else:
            cmd += ['-accel', 'tcg']
        cmd += [
            '-machine', 'q35,smm=on',
            '-global', 'driver=cfi.pflash01,property=secure,value=on',
            # Plain -cpu host avoids Windows 11 25H2 boot spin hangs seen with hv_* on AMD Zen 5 AVIC.
            '-cpu', 'host' if platform_os == 'linux' else 'max',
            '-smp', f'{cpus},sockets=1,cores={cpus},threads=1',
            '-m', str(memory_mib),
            '-drive', f'if=pflash,format=raw,unit=0,readonly=on,file={uefi_code}',
            '-drive', f'if=pflash,format=raw,unit=1,file={vars_path}',
            '-device', 'qemu-xhci,id=xhci',
            '-device', 'usb-tablet',
        ]
        if tpm_enabled:
            cmd += [
                '-chardev', f'socket,id=chrtpm,path={tpm_sock}',
                '-tpmdev', 'emulator,id=tpm0,chardev=chrtpm',
                '-device', 'tpm-tis,tpmdev=tpm0',
            ]
        _attach_x86_storage(cmd, disk_path, bus, cdroms)
    else:
        accel = 'hvf' if platform_os == 'darwin' else 'kvm'
        cmd += [
            '-accel', accel,
            '-machine', 'virt,highmem=on',
            '-cpu', 'host',
            '-smp', f'{cpus},sockets=1,cores={cpus},threads=1',
            '-m', str(memory_mib),
            '-drive', f'if=pflash,format=raw,unit=0,readonly=on,file={uefi_code}',
            '-drive', f'if=pflash,format=raw,unit=1,file={vars_path}',
            '-device', 'qemu-xhci,id=xhci',
            '-device', 'usb-kbd',
            '-device', 'usb-tablet',
        ]
        if tpm_enabled:
            cmd += [
                '-chardev', f'socket,id=chrtpm,path={tpm_sock}',
                '-tpmdev', 'emulator,id=tpm0,chardev=chrtpm',
                '-device', 'tpm-tis-device,tpmdev=tpm0',
            ]
        _attach_arm64_storage(cmd, disk_path, bus, cdroms)

    if usb_host:
        parts = usb_host.split(':')
        if len(parts) != 2:
            raise LabError(f'Invalid --usb-host format (expected vid:pid): {usb_host}')
        cmd += ['-device', f'usb-host,vendorid=0x{parts[0]},productid=0x{parts[1]}']

    netdev = f'user,id=net0,hostfwd=tcp:127.0.0.1:{int(ssh_port)}-:22'
    if rdp_port:
        netdev += f',hostfwd=tcp:127.0.0.1:{int(rdp_port)}-:3389'
    if net_mode == 'restricted':
        netdev += ',restrict=on'
    cmd += ['-netdev', netdev, '-device', f'{nic},netdev=net0']

    _attach_display(cmd, arch, display, vnc_port, spice_sock)

    cmd += ['-qmp', f'unix:{qmp_sock},server=on,wait=off']
    if qemu_log:
        cmd += ['-D', str(qemu_log)]
    return cmd


def _attach_x86_storage(cmd, disk_path, bus, cdroms):
    if bus not in ('sata', 'usb', 'nvme'):
        raise LabError(f'Unsupported x86_64 disk bus: {bus}')
    boot_sys = '' if cdroms else ',bootindex=1'
    cmd += ['-drive', f'file={disk_path},format=qcow2,if=none,id=sysdisk,cache=writeback,discard=unmap']
    if bus == 'usb':
        cmd += ['-device', f'usb-storage,drive=sysdisk{boot_sys}']
    elif bus == 'nvme':
        cmd += ['-device', f'nvme,drive=sysdisk,serial=winlab01{boot_sys}']
    else:
        cmd += ['-device', f'ide-hd,drive=sysdisk,bus=ide.0{boot_sys}']
    for idx, iso in enumerate(cdroms):
        bidx = ',bootindex=1' if idx == 0 else ''
        cmd += [
            '-drive', f'file={iso},media=cdrom,readonly=on,if=none,id=cd{idx}',
            '-device', f'ide-cd,drive=cd{idx},bus=ide.{idx + 1}{bidx}',
        ]


def _attach_arm64_storage(cmd, disk_path, bus, cdroms):
    if bus not in ('nvme', 'virtio', 'usb'):
        raise LabError(f'Unsupported arm64 disk bus: {bus}')
    boot_sys = ',bootindex=2' if cdroms else ',bootindex=1'
    cmd += ['-drive', f'file={disk_path},format=qcow2,if=none,id=sysdisk,cache=writeback,discard=unmap']
    if bus == 'nvme':
        cmd += ['-device', f'nvme,drive=sysdisk,serial=winlab01{boot_sys}']
    elif bus == 'virtio':
        cmd += ['-device', f'virtio-blk-pci,drive=sysdisk{boot_sys}']
    else:
        cmd += ['-device', f'usb-storage,drive=sysdisk{boot_sys}']
    for idx, iso in enumerate(cdroms):
        bidx = ',bootindex=1' if idx == 0 else ''
        cmd += [
            '-drive', f'file={iso},media=cdrom,readonly=on,if=none,id=cd{idx}',
            '-device', f'usb-storage,drive=cd{idx},removable=on{bidx}',
        ]


def _attach_display(cmd, arch, display, vnc_port, spice_sock):
    if arch == 'arm64':
        cmd += ['-device', 'ramfb']
        if display == 'none':
            cmd += ['-display', 'none']
        elif display == 'cocoa':
            cmd += ['-display', 'cocoa']
        elif display == 'vnc':
            if vnc_port is None or int(vnc_port) < 5900:
                raise LabError('VNC display requires vnc_port >= 5900')
            cmd += ['-vnc', f'127.0.0.1:{int(vnc_port) - 5900}', '-display', 'none']
        elif display == 'spice':
            if not spice_sock:
                raise LabError('SPICE display requires spice_sock path')
            cmd += ['-spice', f'unix=on,addr={spice_sock},disable-ticketing=on', '-display', 'none']
        return

    if display == 'none':
        cmd += ['-vga', 'std', '-display', 'none']
    elif display == 'cocoa':
        cmd += ['-vga', 'std', '-display', 'cocoa']
    elif display == 'vnc':
        if vnc_port is None or int(vnc_port) < 5900:
            raise LabError('VNC display requires vnc_port >= 5900')
        cmd += ['-vga', 'std', '-vnc', f'127.0.0.1:{int(vnc_port) - 5900}', '-display', 'none']
    elif display == 'spice':
        if not spice_sock:
            raise LabError('SPICE display requires spice_sock path')
        cmd += [
            '-vga', 'qxl',
            '-spice', f'unix=on,addr={spice_sock},disable-ticketing=on',
            '-display', 'none',
        ]
