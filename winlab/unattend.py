"""Unattended Windows 11 x64 / ARM64 ISO seed generator (Autounattend.xml + provision.ps1)."""
from pathlib import Path
import shutil
import subprocess
import tempfile
from xml.sax.saxutils import escape as xml_escape

from winlab.host import LabError

VIRTIO_WIN_STABLE_URL = (
    'https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/stable-virtio/virtio-win.iso'
)


def win_arch_name(arch):
    if arch == 'arm64':
        return 'arm64'
    if arch == 'x86_64':
        return 'amd64'
    raise LabError(f'Unsupported Windows architecture: {arch}')


def virtio_subdir(arch):
    return 'ARM64' if arch == 'arm64' else 'amd64'


def default_hostname(arch):
    return 'WIN11-ARM64' if arch == 'arm64' else 'WIN11-X64'


GENERIC_INSTALL_KEYS = {
    'windows 11 pro': 'VK7JG-NPHTM-C97JM-9MPGT-3V66T',
    'windows 11 home': 'YTMG3-N6DKC-DKB77-7M9GH-8HVX7',
    'windows 11 enterprise': 'NPPR9-FWDCX-D2C8J-H872K-2YT43',
    'windows 11 education': 'YNMGQ-8RYV3-4PGQ3-C8XTP-7CFBY',
}


def default_install_key(edition):
    return GENERIC_INSTALL_KEYS.get((edition or '').strip().lower(), GENERIC_INSTALL_KEYS['windows 11 pro'])


def build_autounattend_xml(
    *,
    arch,
    username='tmp',
    password='labpassword',
    hostname=None,
    edition='Windows 11 Pro',
    image_index=None,
    ui_lang='en-US',
    product_key=None,
    virtio_drives=('D', 'E', 'F'),
):
    """Generate a clean UEFI GPT Autounattend.xml for Windows 11 x64 or ARM64."""
    warch = win_arch_name(arch)
    varch = virtio_subdir(arch)
    u = xml_escape(username)
    p = xml_escape(password)
    h = xml_escape(hostname or default_hostname(arch))
    lang = xml_escape(ui_lang)
    key_val = xml_escape(product_key if product_key is not None else default_install_key(edition))
    if image_index is not None:
        img_key, img_val = '/IMAGE/INDEX', str(int(image_index))
    else:
        img_key, img_val = '/IMAGE/NAME', xml_escape(edition)
    driver_entries = []
    key_idx = 1
    for drv in virtio_drives:
        for sub in ('NetKVM', 'viostor', 'vioscsi', 'viogpudo', 'viorng'):
            driver_entries.append(
                f'        <PathAndCredentials wcm:action="add" wcm:keyValue="{key_idx}" '
                f'xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">\n'
                f'          <Path>{drv}:\\{sub}\\w11\\{varch}</Path>\n'
                f'        </PathAndCredentials>'
            )
            key_idx += 1
    driver_paths_xml = '\n'.join(driver_entries)

    return f'''<?xml version="1.0" encoding="utf-8"?>
<unattend xmlns="urn:schemas-microsoft-com:unattend" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <settings pass="windowsPE">
    <component name="Microsoft-Windows-International-Core-WinPE" processorArchitecture="{warch}" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <SetupUILanguage><UILanguage>{lang}</UILanguage></SetupUILanguage>
      <InputLocale>{lang}</InputLocale>
      <SystemLocale>{lang}</SystemLocale>
      <UILanguage>{lang}</UILanguage>
      <UserLocale>{lang}</UserLocale>
    </component>
    <component name="Microsoft-Windows-PnpCustomizationsWinPE" processorArchitecture="{warch}" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <DriverPaths>
{driver_paths_xml}
      </DriverPaths>
    </component>
    <component name="Microsoft-Windows-Setup" processorArchitecture="{warch}" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <RunSynchronous>
        <RunSynchronousCommand wcm:action="add" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
          <Order>1</Order>
          <Path>reg add HKLM\\SYSTEM\\Setup\\LabConfig /v BypassTPMCheck /t REG_DWORD /d 1 /f</Path>
        </RunSynchronousCommand>
        <RunSynchronousCommand wcm:action="add" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
          <Order>2</Order>
          <Path>reg add HKLM\\SYSTEM\\Setup\\LabConfig /v BypassSecureBootCheck /t REG_DWORD /d 1 /f</Path>
        </RunSynchronousCommand>
        <RunSynchronousCommand wcm:action="add" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
          <Order>3</Order>
          <Path>reg add HKLM\\SYSTEM\\Setup\\LabConfig /v BypassRAMCheck /t REG_DWORD /d 1 /f</Path>
        </RunSynchronousCommand>
      </RunSynchronous>
      <DiskConfiguration>
        <Disk wcm:action="add" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
          <DiskID>0</DiskID>
          <WillWipeDisk>true</WillWipeDisk>
          <CreatePartitions>
            <CreatePartition wcm:action="add"><Order>1</Order><Type>EFI</Type><Size>260</Size></CreatePartition>
            <CreatePartition wcm:action="add"><Order>2</Order><Type>MSR</Type><Size>16</Size></CreatePartition>
            <CreatePartition wcm:action="add"><Order>3</Order><Type>Primary</Type><Extend>true</Extend></CreatePartition>
          </CreatePartitions>
          <ModifyPartitions>
            <ModifyPartition wcm:action="add"><Order>1</Order><PartitionID>1</PartitionID><Format>FAT32</Format><Label>System</Label></ModifyPartition>
            <ModifyPartition wcm:action="add"><Order>2</Order><PartitionID>3</PartitionID><Format>NTFS</Format><Label>Windows</Label><Letter>C</Letter></ModifyPartition>
          </ModifyPartitions>
        </Disk>
      </DiskConfiguration>
      <ImageInstall>
        <OSImage>
          <InstallFrom>
            <MetaData wcm:action="add" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
              <Key>{img_key}</Key>
              <Value>{img_val}</Value>
            </MetaData>
          </InstallFrom>
          <InstallTo><DiskID>0</DiskID><PartitionID>3</PartitionID></InstallTo>
        </OSImage>
      </ImageInstall>
      <UserData>
        <AcceptEula>true</AcceptEula>
        <FullName>{u}</FullName>
        <Organization>winlab</Organization>
        <ProductKey>
          <Key>{key_val}</Key>
          <WillShowUI>Never</WillShowUI>
        </ProductKey>
      </UserData>
    </component>
  </settings>
  <settings pass="specialize">
    <component name="Microsoft-Windows-Shell-Setup" processorArchitecture="{warch}" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <ComputerName>{h}</ComputerName>
    </component>
    <component name="Microsoft-Windows-Deployment" processorArchitecture="{warch}" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <RunSynchronous>
        <RunSynchronousCommand wcm:action="add" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
          <Order>1</Order>
          <Path>reg add HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\OOBE /v BypassNRO /t REG_DWORD /d 1 /f</Path>
        </RunSynchronousCommand>
      </RunSynchronous>
    </component>
  </settings>
  <settings pass="oobeSystem">
    <component name="Microsoft-Windows-International-Core" processorArchitecture="{warch}" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <InputLocale>{lang}</InputLocale>
      <SystemLocale>{lang}</SystemLocale>
      <UILanguage>{lang}</UILanguage>
      <UserLocale>{lang}</UserLocale>
    </component>
    <component name="Microsoft-Windows-Shell-Setup" processorArchitecture="{warch}" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <OOBE>
        <HideEULAPage>true</HideEULAPage>
        <HideLocalAccountScreen>true</HideLocalAccountScreen>
        <HideOEMRegistrationScreen>true</HideOEMRegistrationScreen>
        <HideOnlineAccountScreens>true</HideOnlineAccountScreens>
        <HideWirelessSetupInOOBE>true</HideWirelessSetupInOOBE>
        <ProtectYourPC>3</ProtectYourPC>
      </OOBE>
      <UserAccounts>
        <LocalAccounts>
          <LocalAccount wcm:action="add" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
            <Name>{u}</Name>
            <Group>Administrators</Group>
            <Password><Value>{p}</Value><PlainText>true</PlainText></Password>
          </LocalAccount>
        </LocalAccounts>
      </UserAccounts>
      <AutoLogon>
        <Enabled>true</Enabled>
        <Username>{u}</Username>
        <Password><Value>{p}</Value><PlainText>true</PlainText></Password>
      </AutoLogon>
      <FirstLogonCommands>
        <SynchronousCommand wcm:action="add" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
          <Order>1</Order>
          <CommandLine>powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Get-Volume | Where-Object FileSystemLabel -eq 'WINLAB_SEED' | ForEach-Object {{ &amp; ($_.DriveLetter + ':\\provision.ps1') }}"</CommandLine>
          <Description>Run winlab first-boot provisioning</Description>
        </SynchronousCommand>
      </FirstLogonCommands>
    </component>
  </settings>
</unattend>
'''


def build_provision_ps1(pubkeys, *, arch='x86_64', username='tmp', enable_xiaohe=False):
    """Build first-boot PowerShell script placed on WINLAB_SEED ISO."""
    varch = virtio_subdir(arch)
    quoted = ', '.join("'" + k.strip().replace("'", "''") + "'" for k in pubkeys if k.strip())
    ime_block = ''
    if enable_xiaohe:
        ime_block = '''
# Configure US English + Microsoft Pinyin (Xiaohe double pinyin)
$langs = New-WinUserLanguageList en-US
$langs.Add("zh-Hans-CN")
Set-WinUserLanguageList $langs -Force
$chs = "HKCU:\\Software\\Microsoft\\InputMethod\\Settings\\CHS"
New-Item -Path $chs -Force | Out-Null
Set-ItemProperty -Path $chs -Name "Enable Double Pinyin" -Value 1 -Type DWord
Set-ItemProperty -Path $chs -Name "DoublePinyinScheme" -Value 10 -Type DWord
Set-ItemProperty -Path $chs -Name "UserDefinedDoublePinyinScheme0" -Value "Xiaohe*2*^*iuvdjhcwfg xmlnpbksqszxkrltvyovt"
'''
    return f'''$ErrorActionPreference = "Continue"
Start-Transcript -Path "C:\\winlab-provision.log" -Force | Out-Null
try {{
    # 1. Install VirtIO drivers from mounted virtio-win CD-ROM if present
    foreach ($vol in @(Get-Volume | Where-Object {{ $_.DriveType -eq 'CD-ROM' }})) {{
        $root = "$($vol.DriveLetter):\\"
        if (Test-Path (Join-Path $root "NetKVM")) {{
            Get-ChildItem -Path $root -Include *.inf -Recurse -ErrorAction SilentlyContinue |
                Where-Object {{ $_.FullName -match 'w11\\\\{varch}' }} |
                ForEach-Object {{ pnputil.exe /add-driver $_.FullName /install | Out-Null }}
        }}
    }}

    # 2. Power/sleep tuning (keep wuauserv running until OpenSSH.Server capability finishes installing)
    powercfg /hibernate off
    powercfg /change monitor-timeout-ac 0
    powercfg /change standby-timeout-ac 0
    powercfg /change disk-timeout-ac 0

    # 3. Enable Remote Desktop (language-independent firewall rule, Profile Any)
    Set-ItemProperty -Path "HKLM:\\System\\CurrentControlSet\\Control\\Terminal Server" -Name "fDenyTSConnections" -Value 0
    Get-NetFirewallRule -Group "@FirewallAPI.dll,-28752" -ErrorAction SilentlyContinue |
        Set-NetFirewallRule -Enabled True -Profile Any -RemoteAddress Any -ErrorAction SilentlyContinue
    Get-NetFirewallRule -Name "WinLab-RDP-In" -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
    New-NetFirewallRule -Name "WinLab-RDP-In" -DisplayName "WinLab Remote Desktop (TCP-In)" `
        -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 3389 -Profile Any -RemoteAddress Any | Out-Null

    # 4. Wait for DHCP/default route, then install & harden OpenSSH Server (key-only)
    $netDeadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $netDeadline) {{
        if (Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue) {{ break }}
        Start-Sleep -Seconds 2
    }}
    Set-Service wuauserv -StartupType Manual -ErrorAction SilentlyContinue
    Start-Service wuauserv -ErrorAction SilentlyContinue
    for ($attempt = 1; $attempt -le 5; $attempt++) {{
        $cap = Get-WindowsCapability -Online | Where-Object Name -like 'OpenSSH.Server*' | Select-Object -First 1
        if ($cap -and $cap.State -eq 'Installed') {{ break }}
        if ($cap) {{
            try {{ Add-WindowsCapability -Online -Name $cap.Name | Out-Null }} catch {{ Start-Sleep -Seconds 15 }}
        }} else {{
            Start-Sleep -Seconds 10
        }}
    }}
    Set-Service -Name sshd -StartupType Automatic
    Start-Service sshd
    $cfg = "C:\\ProgramData\\ssh\\sshd_config"
    if (Test-Path $cfg) {{
        $text = Get-Content $cfg -Raw
        $text = $text -replace '(?m)^#?PasswordAuthentication\\s+.*$', 'PasswordAuthentication no'
        $text = $text -replace '(?m)^#?PubkeyAuthentication\\s+.*$', 'PubkeyAuthentication yes'
        Set-Content -Path $cfg -Value $text -Encoding ASCII
    }}
    $akPath = "C:\\ProgramData\\ssh\\administrators_authorized_keys"
    $keys = @({quoted})
    if (Test-Path $akPath) {{ icacls $akPath /grant "*S-1-5-32-544:F" | Out-Null; attrib -R $akPath }}
    Set-Content -Path $akPath -Value $keys -Encoding ASCII
    icacls $akPath /inheritance:r /grant "*S-1-5-32-544:F" /grant "*S-1-5-18:F" | Out-Null
    Get-NetFirewallRule -ErrorAction SilentlyContinue |
        Where-Object {{ $_.DisplayName -like "*OpenSSH*" -or $_.Name -like "*WinLab-SSH*" }} |
        Remove-NetFirewallRule -ErrorAction SilentlyContinue
    New-NetFirewallRule -Name "WinLab-SSH-In" -DisplayName "WinLab OpenSSH Server (TCP-In)" `
        -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 -Profile Any -RemoteAddress Any | Out-Null
    Restart-Service sshd

    # 5. Disable Windows Update automatic background churn after OpenSSH is installed
    $wu = "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\WindowsUpdate\\AU"
    New-Item -Path $wu -Force | Out-Null
    Set-ItemProperty -Path $wu -Name "NoAutoUpdate" -Value 1 -Type DWord
    Stop-Service wuauserv -Force -ErrorAction SilentlyContinue
    Set-Service wuauserv -StartupType Disabled -ErrorAction SilentlyContinue
    {ime_block}
    Set-Content -Path "C:\\winlab-provisioned.txt" -Value (Get-Date -Format o)
}} finally {{
    Stop-Transcript | Out-Null
}}
'''


def build_seed_iso(
    out_iso, *, arch, username='tmp', password='', pubkeys=(),
    hostname=None, edition='Windows 11 Pro', image_index=None, ui_lang='en-US', enable_xiaohe=False,
):
    xorriso = shutil.which('xorriso') or shutil.which('mkisofs')
    if not xorriso:
        raise LabError('Neither xorriso nor mkisofs found in PATH (needed to create unattended seed ISO)')
    out_iso = Path(out_iso)
    out_iso.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='winlab-seed-') as td:
        stage = Path(td)
        (stage / 'Autounattend.xml').write_text(
            build_autounattend_xml(
                arch=arch, username=username, password=password, hostname=hostname,
                edition=edition, image_index=image_index, ui_lang=ui_lang,
            ),
            encoding='utf-8',
        )
        (stage / 'provision.ps1').write_text(
            build_provision_ps1(pubkeys, arch=arch, username=username, enable_xiaohe=enable_xiaohe),
            encoding='utf-8',
        )
        if Path(xorriso).name == 'xorriso':
            cmd = [xorriso, '-as', 'mkisofs', '-quiet', '-J', '-r', '-V', 'WINLAB_SEED', '-o', str(out_iso), str(stage)]
        else:
            cmd = [xorriso, '-quiet', '-J', '-r', '-V', 'WINLAB_SEED', '-o', str(out_iso), str(stage)]
        subprocess.run(cmd, check=True)
    return out_iso
