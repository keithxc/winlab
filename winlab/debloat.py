"""Surgical Windows 11 debloat recipe preserving Defender, SSH, RDP, and IME."""
import json

BLOAT_APPX_PATTERNS = (
    'Microsoft.BingFinance',
    'Microsoft.BingNews',
    'Microsoft.BingSearch',
    'Microsoft.BingSports',
    'Microsoft.BingWeather',
    'Microsoft.Clipchamp',
    'Clipchamp.Clipchamp',
    'Microsoft.Copilot',
    'Microsoft.549981C3F5F10',
    'Microsoft.DevHome',
    'Microsoft.GamingApp',
    'Microsoft.GetHelp',
    'Microsoft.Getstarted',
    'Microsoft.MicrosoftOfficeHub',
    'Microsoft.MicrosoftSolitaireCollection',
    'Microsoft.MicrosoftStickyNotes',
    'Microsoft.OneDriveSync',
    'Microsoft.OutlookForWindows',
    'Microsoft.People',
    'Microsoft.PowerAutomateDesktop',
    'Microsoft.StartExperiencesApp',
    'Microsoft.Todos',
    'Microsoft.WidgetsPlatformRuntime',
    'Microsoft.WindowsAlarms',
    'Microsoft.WindowsCamera',
    'Microsoft.WindowsCommunicationsApps',
    'Microsoft.WindowsFeedbackHub',
    'Microsoft.WindowsMaps',
    'Microsoft.WindowsSoundRecorder',
    'Microsoft.WindowsStore',
    'Microsoft.StorePurchaseApp',
    'Microsoft.XboxApp',
    'Microsoft.XboxGameOverlay',
    'Microsoft.XboxGamingOverlay',
    'Microsoft.XboxIdentityProvider',
    'Microsoft.XboxSpeechToTextOverlay',
    'Microsoft.Xbox.TCUI',
    'Microsoft.YourPhone',
    'Microsoft.ZuneMusic',
    'Microsoft.ZuneVideo',
    'MicrosoftCorporationII.MicrosoftFamily',
    'MicrosoftCorporationII.QuickAssist',
    'MicrosoftTeams',
    'MSTeams',
    'MicrosoftWindows.Client.WebExperience',
    'MicrosoftWindows.CrossDevice',
)

DISABLE_SERVICES = (
    'DiagTrack',
    'dmwappushservice',
    'WerSvc',
    'WSearch',
    'SysMain',
    'bthserv',
    'BTAGService',
    'Spooler',
    'Fax',
    'lfsvc',
    'MapsBroker',
    'PhoneSvc',
    'RetailDemo',
    'SensorService',
    'SensrSvc',
    'SensorDataService',
    'WbioSrvc',
    'WlanSvc',
    'WwanSvc',
    'XblAuthManager',
    'XblGameSave',
    'XboxGipSvc',
    'XboxNetApiSvc',
    'wisvc',
    'WMPNetworkSvc',
    'RemoteRegistry',
    'edgeupdate',
    'edgeupdatem',
    'MicrosoftEdgeElevationService',
)

DISABLE_TASKS = (
    r'\Microsoft\Windows\Application Experience\Microsoft Compatibility Appraiser',
    r'\Microsoft\Windows\Application Experience\ProgramDataUpdater',
    r'\Microsoft\Windows\Application Experience\MareBackup',
    r'\Microsoft\Windows\Application Experience\StartupAppTask',
    r'\Microsoft\Windows\Autochk\Proxy',
    r'\Microsoft\Windows\Customer Experience Improvement Program\Consolidator',
    r'\Microsoft\Windows\Customer Experience Improvement Program\UsbCeip',
    r'\Microsoft\Windows\Defrag\ScheduledDefrag',
    r'\Microsoft\Windows\DiskDiagnostic\Microsoft-Windows-DiskDiagnosticDataCollector',
    r'\Microsoft\Windows\Feedback\Siuf\DmClient',
    r'\Microsoft\Windows\Feedback\Siuf\DmClientOnScenarioDownload',
    r'\Microsoft\Windows\Maps\MapsToastTask',
    r'\Microsoft\Windows\Maps\MapsUpdateTask',
    r'\Microsoft\Windows\PI\Sqm-Tasks',
    r'\Microsoft\Windows\Windows Error Reporting\QueueReporting',
)


def _ps_array(items):
    return '@(' + ', '.join("'" + s.replace("'", "''") + "'" for s in items) + ')'


def build_debloat_script(guest_user='tmp', create_labshare_shortcut=True):
    """Build an idempotent PowerShell debloat script emitting a single JSON summary line."""
    apps_ps = _ps_array(BLOAT_APPX_PATTERNS)
    svcs_ps = _ps_array(DISABLE_SERVICES)
    tasks_ps = _ps_array(DISABLE_TASKS)

    shortcut_block = ''
    if create_labshare_shortcut:
        shortcut_block = f'''
$desk = "C:\\Users\\{guest_user}\\Desktop"
if (Test-Path $desk) {{
    Remove-Item (Join-Path $desk "Microsoft Edge.lnk") -Force -ErrorAction SilentlyContinue
    Remove-Item "C:\\Users\\Public\\Desktop\\Microsoft Edge.lnk" -Force -ErrorAction SilentlyContinue
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut((Join-Path $desk "LabShare.lnk"))
    $lnk.TargetPath = "\\\\tsclient\\LabShare"
    $lnk.Description = "Host Shared Folder (LabShare)"
    $lnk.Save()
}}
'''

    return f'''
$ErrorActionPreference = "Continue"
$beforeApps = @(Get-AppxPackage -AllUsers -ErrorAction SilentlyContinue).Count
$beforeProv = @(Get-AppxProvisionedPackage -Online -ErrorAction SilentlyContinue).Count
$beforeRunning = @(Get-Service | Where-Object {{ $_.Status -eq 'Running' }}).Count

$removedApps = 0
foreach ($pat in {apps_ps}) {{
    foreach ($p in @(Get-AppxPackage -AllUsers -Name $pat -ErrorAction SilentlyContinue)) {{
        try {{
            Remove-AppxPackage -Package $p.PackageFullName -AllUsers -ErrorAction SilentlyContinue
            $removedApps++
        }} catch {{}}
    }}
    foreach ($pr in @(Get-AppxProvisionedPackage -Online -ErrorAction SilentlyContinue | Where-Object {{ $_.DisplayName -eq $pat }})) {{
        try {{
            Remove-AppxProvisionedPackage -Online -PackageName $pr.PackageName -ErrorAction SilentlyContinue | Out-Null
        }} catch {{}}
    }}
}}

Stop-Process -Name OneDrive -Force -ErrorAction SilentlyContinue
foreach ($od in @("$env:SystemRoot\\System32\\OneDriveSetup.exe", "$env:SystemRoot\\SysWOW64\\OneDriveSetup.exe")) {{
    if (Test-Path $od) {{
        Start-Process -FilePath $od -ArgumentList "/uninstall" -Wait -WindowStyle Hidden -ErrorAction SilentlyContinue
    }}
}}
New-Item -Path "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\OneDrive" -Force | Out-Null
Set-ItemProperty -Path "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\OneDrive" -Name "DisableFileSyncNGSC" -Value 1 -Type DWord

$disabledSvcs = 0
foreach ($svc in {svcs_ps}) {{
    if (Get-Service -Name $svc -ErrorAction SilentlyContinue) {{
        Stop-Service -Name $svc -Force -ErrorAction SilentlyContinue
        Set-Service -Name $svc -StartupType Disabled -ErrorAction SilentlyContinue
        $disabledSvcs++
    }}
}}
New-Item -Path "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\DeliveryOptimization" -Force | Out-Null
Set-ItemProperty -Path "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\DeliveryOptimization" -Name "DODownloadMode" -Value 0 -Type DWord

$disabledTasks = 0
foreach ($t in {tasks_ps}) {{
    $idx = $t.LastIndexOf('\\')
    $tPath = $t.Substring(0, $idx + 1)
    $tName = $t.Substring($idx + 1)
    if (Get-ScheduledTask -TaskPath $tPath -TaskName $tName -ErrorAction SilentlyContinue) {{
        Disable-ScheduledTask -TaskPath $tPath -TaskName $tName -ErrorAction SilentlyContinue | Out-Null
        $disabledTasks++
    }}
}}

$regPolicies = @(
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\DataCollection", "AllowTelemetry", 0),
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\SQMClient\\Windows", "CEIPEnable", 0),
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\CloudContent", "DisableWindowsConsumerFeatures", 1),
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\CloudContent", "DisableSoftLanding", 1),
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\CloudContent", "DisableTailoredExperiencesWithDiagnosticData", 1),
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\Dsh", "AllowNewsAndInterests", 0),
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\WindowsCopilot", "TurnOffWindowsCopilot", 1),
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\Explorer", "DisableSearchBoxSuggestions", 1),
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\GameDVR", "AllowGameDVR", 0),
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\Edge", "StartupBoostEnabled", 0),
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\Edge", "BackgroundModeEnabled", 0),
    @("HKLM:\\SOFTWARE\\Policies\\Microsoft\\Edge", "HubsSidebarEnabled", 0)
)
foreach ($rp in $regPolicies) {{
    New-Item -Path $rp[0] -Force | Out-Null
    Set-ItemProperty -Path $rp[0] -Name $rp[1] -Value $rp[2] -Type DWord
}}

$userHives = @("HKCU:")
try {{
    $sid = (New-Object System.Security.Principal.NTAccount("{guest_user}")).Translate([System.Security.Principal.SecurityIdentifier]).Value
    if (Test-Path "Registry::HKEY_USERS\\$sid") {{ $userHives += "Registry::HKEY_USERS\\$sid" }}
}} catch {{}}
foreach ($h in ($userHives | Select-Object -Unique)) {{
    $cdm = "$h\\Software\\Microsoft\\Windows\\CurrentVersion\\ContentDeliveryManager"
    New-Item -Path $cdm -Force | Out-Null
    foreach ($k in @("ContentDeliveryAllowed","OemPreInstalledAppsEnabled","PreInstalledAppsEnabled","SilentInstalledAppsEnabled","SoftLandingEnabled","SubscribedContent-338388Enabled","SubscribedContent-338389Enabled","SubscribedContent-353694Enabled","SubscribedContent-353696Enabled","SystemPaneSuggestionsEnabled")) {{
        Set-ItemProperty -Path $cdm -Name $k -Value 0 -Type DWord -ErrorAction SilentlyContinue
    }}
    $adv = "$h\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Advanced"
    New-Item -Path $adv -Force | Out-Null
    Set-ItemProperty -Path $adv -Name "TaskbarDa" -Value 0 -Type DWord -ErrorAction SilentlyContinue
    Set-ItemProperty -Path $adv -Name "TaskbarMn" -Value 0 -Type DWord -ErrorAction SilentlyContinue
    Set-ItemProperty -Path $adv -Name "ShowCopilotButton" -Value 0 -Type DWord -ErrorAction SilentlyContinue
    Set-ItemProperty -Path $adv -Name "HideFileExt" -Value 0 -Type DWord -ErrorAction SilentlyContinue
    Set-ItemProperty -Path $adv -Name "LaunchTo" -Value 1 -Type DWord -ErrorAction SilentlyContinue
    $search = "$h\\Software\\Microsoft\\Windows\\CurrentVersion\\Search"
    New-Item -Path $search -Force | Out-Null
    Set-ItemProperty -Path $search -Name "BingSearchEnabled" -Value 0 -Type DWord -ErrorAction SilentlyContinue
    Set-ItemProperty -Path $search -Name "SearchboxTaskbarMode" -Value 1 -Type DWord -ErrorAction SilentlyContinue
    $pers = "$h\\Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize"
    New-Item -Path $pers -Force | Out-Null
    Set-ItemProperty -Path $pers -Name "EnableTransparency" -Value 0 -Type DWord -ErrorAction SilentlyContinue
    $run = "$h\\Software\\Microsoft\\Windows\\CurrentVersion\\Run"
    Remove-ItemProperty -Path $run -Name "OneDrive" -ErrorAction SilentlyContinue
    Remove-ItemProperty -Path $run -Name "MicrosoftEdgeAutoLaunch_*" -ErrorAction SilentlyContinue
}}
{shortcut_block}
Remove-Item "C:\\Windows\\Temp\\*" -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item "C:\\Users\\{guest_user}\\AppData\\Local\\Temp\\*" -Recurse -Force -ErrorAction SilentlyContinue
Optimize-Volume -DriveLetter C -ReTrim -ErrorAction SilentlyContinue | Out-Null

$afterApps = @(Get-AppxPackage -AllUsers -ErrorAction SilentlyContinue).Count
$afterProv = @(Get-AppxProvisionedPackage -Online -ErrorAction SilentlyContinue).Count
$afterRunning = @(Get-Service | Where-Object {{ $_.Status -eq 'Running' }}).Count
$vol = Get-Volume -DriveLetter C
$mp = Get-MpComputerStatus
$report = @{{
    before_apps = $beforeApps
    after_apps = $afterApps
    removed_apps = $removedApps
    before_provisioned = $beforeProv
    after_provisioned = $afterProv
    before_running_services = $beforeRunning
    after_running_services = $afterRunning
    disabled_services = $disabledSvcs
    disabled_tasks = $disabledTasks
    c_free_gib = [math]::Round($vol.SizeRemaining / 1GB, 2)
    defender_rt = $mp.RealTimeProtectionEnabled
    defender_sig = $mp.AntivirusSignatureVersion
    sshd_status = (Get-Service sshd -ErrorAction SilentlyContinue).Status.ToString()
    rdp_status = (Get-Service TermService -ErrorAction SilentlyContinue).Status.ToString()
}}
Write-Output ("__DEBLOAT_JSON__=" + ($report | ConvertTo-Json -Compress))
'''


def parse_debloat_report(stdout):
    for line in reversed(stdout.splitlines()):
        if line.startswith('__DEBLOAT_JSON__='):
            return json.loads(line.split('=', 1)[1])
    return None
