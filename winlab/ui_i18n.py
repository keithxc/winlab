"""Lightweight EN/ZH localization and friendly diagnostics for winlab desktop UI."""
import os

STRINGS = {
    'en': {
        'title': 'Windows 11 Lab',
        'loading_env': 'Reading local VM baseline...',
        'no_baseline': 'No sealed baseline found (run install-iso or check external disk)',
        'badge_ready': 'Ready',
        'badge_booting': 'Booting',
        'badge_running': 'Running',
        'badge_stopping': 'Stopping',
        'badge_stopped': 'Stopped',
        'badge_error': 'Failed',
        'mode_label': 'Mode',
        'mode_dev': 'Dev (Persistent)',
        'mode_release': 'Clean Snapshot',
        'idle_headline': 'Ready to launch Windows 11',
        'idle_detail': 'Closing the remote desktop window gracefully shuts down Windows and frees RAM.',
        'btn_start': 'Launch Now',
        'btn_cancel': 'Cancel Boot',
        'btn_shutdown': 'Shut Down',
        'btn_stopping': 'Stopping...',
        'btn_restart': 'Launch Again',
        'btn_share': 'Open LabShare',
        'btn_reset': 'Reset Dev',
        'btn_logs_show': 'Logs ▾',
        'btn_logs_hide': 'Logs ▴',
        'logs_header': 'Live Logs & Diagnostics',
        'btn_copy': 'Copy Diagnostics',
        'btn_copied': 'Copied ✓',
        'step_prepare': 'Verify host guards, lock state, and sealed baseline',
        'step_boot': 'Start QEMU VM and wait for Windows to boot',
        'step_connect': 'Connect remote desktop (FreeRDP) and mount LabShare',
        'step_shutdown': 'Gracefully shut down Windows and release memory',
        'boot_headline': 'Loading environment and booting Windows 11...',
        'boot_detail': 'Cold boot takes ~10-45s; the desktop window will open automatically.',
        'stop_headline': 'Cancelling and shutting down VM cleanly...',
        'stop_detail': 'Please wait while Windows shuts down and releases RAM and host locks.',
        'running_headline': 'Windows 11 desktop connected',
        'running_detail': 'Desktop is open. Close the desktop window to shut down cleanly and free RAM.',
        'shutdown_headline': 'Gracefully shutting down Windows 11...',
        'done_headline': 'Windows 11 shut down cleanly',
        'done_detail': 'VM memory and host locks have been released.',
        'error_headline': 'Launch failed',
        'reset_busy': 'Cannot reset dev overlay while a VM is running.',
        'reset_title': 'Reset Dev Overlay',
        'reset_confirm': (
            'Reset the persistent dev overlay (dev.qcow2) back to the clean baseline?\n'
            'Files inside the VM not moved to LabShare will be erased.'
        ),
        'reset_done_head': 'Dev overlay reset to clean baseline',
        'reset_done_detail': 'Click "Launch Now" to start a fresh dev session.',
        'pw_title': 'Windows 11 Lab Password',
        'pw_prompt': 'Enter local Windows VM password for RDP (saved locally with 0600 permissions):',
        'stage_preflight': 'Checking host environment and sealed baseline...',
        'stage_prepare': 'Preparing virtual disk overlay and LabShare...',
        'stage_boot': 'Starting QEMU virtual machine and booting Windows 11...',
        'stage_boot_wait': 'Waiting for Windows 11 to finish booting...',
        'stage_connect': 'Windows booted; connecting remote desktop (RDP)...',
        'stage_shutdown': 'Shutting down Windows 11 and releasing memory...',
        'stage_stopped': 'Stopped cleanly; RAM and locks released.',
        'hint_lock': 'Another VM or emulator is active on this host. Stop it first, then retry.',
        'hint_baseline': 'Sealed Windows 11 baseline not found. Run install-iso or check disk mount.',
        'hint_mem': 'Insufficient free host memory. Close heavy apps and try again.',
        'hint_cancel': 'Launch cancelled and background processes cleaned up safely.',
        'hint_rdp_pw': 'Missing local RDP password. Relaunch and enter the Windows VM password.',
        'hint_viewer': 'Remote desktop viewer failed to connect. Check diagnostic logs below.',
        'hint_timeout': 'Timed out waiting for Windows to boot. Inspect diagnostic logs below.',
    },
    'zh': {
        'title': 'Windows 11 Lab',
        'loading_env': '正在读取本地虚拟环境...',
        'no_baseline': '未检测到已封存基底（请先初始化或检查外接硬盘挂载）',
        'badge_ready': '就绪',
        'badge_booting': '启动中',
        'badge_running': '运行中',
        'badge_stopping': '停止中',
        'badge_stopped': '已关闭',
        'badge_error': '启动失败',
        'mode_label': '启动模式',
        'mode_dev': '调试模式（保留修改）',
        'mode_release': '纯净快照（关闭还原）',
        'idle_headline': '准备就绪，点击下方按钮启动 Windows 11',
        'idle_detail': '关闭远程桌面窗口后将自动优雅关机并释放主机内存。',
        'btn_start': '立即启动',
        'btn_cancel': '取消启动',
        'btn_shutdown': '优雅关机',
        'btn_stopping': '正在停止...',
        'btn_restart': '重新启动',
        'btn_share': '打开 LabShare',
        'btn_reset': '重置调试盘',
        'btn_logs_show': '查看日志 ▾',
        'btn_logs_hide': '收起日志 ▴',
        'logs_header': '运行日志与诊断输出',
        'btn_copy': '复制诊断信息',
        'btn_copied': '已复制 ✓',
        'step_prepare': '检查主机环境、锁状态与只读基底',
        'step_boot': '启动 QEMU 虚拟机并等待系统就绪',
        'step_connect': '连接远程桌面 (FreeRDP) 并挂载 LabShare',
        'step_shutdown': '关闭桌面后优雅关机并释放内存',
        'boot_headline': '正在加载环境并启动 Windows 11...',
        'boot_detail': '开机约需 10–45 秒，就绪后自动弹出 Windows 桌面窗口。',
        'stop_headline': '正在取消并安全关闭虚拟机...',
        'stop_detail': '请稍候，正在优雅关机并释放内存与主机锁。',
        'running_headline': 'Windows 11 桌面已连接',
        'running_detail': '桌面窗口已打开；关闭该窗口即自动优雅关机并释放内存。',
        'shutdown_headline': '正在优雅关机并释放主机内存...',
        'done_headline': 'Windows 11 已安全关闭',
        'done_detail': '虚拟机内存与主机锁已全部释放。',
        'error_headline': '启动遇到问题',
        'reset_busy': '当前有虚拟机正在运行，无法重置调试盘。',
        'reset_title': '重置调试镜像',
        'reset_confirm': (
            '确认重置调试虚拟机（dev.qcow2）为干净的精简初始镜像？\n'
            '未移出到 LabShare 的虚拟机内文件将被清除。'
        ),
        'reset_done_head': '调试盘已重置为干净精简基底',
        'reset_done_detail': '点击「立即启动」将创建全新调试会话。',
        'pw_title': '输入 Windows 虚拟机密码',
        'pw_prompt': '请输入本地 Windows 虚拟机登录密码（仅本机 RDP 使用，将以 0600 权限保存）：',
        'stage_preflight': '正在检查主机环境与只读基底...',
        'stage_prepare': '正在准备虚拟磁盘与共享目录...',
        'stage_boot': '正在启动 QEMU 虚拟机并引导 Windows 11...',
        'stage_boot_wait': '正在等待 Windows 11 启动就绪...',
        'stage_connect': '系统已启动，正在连接远程桌面 (RDP)...',
        'stage_shutdown': '正在优雅关机并释放主机内存...',
        'stage_stopped': '已安全关闭，内存与主机锁已释放。',
        'hint_lock': '主机上已有另一个虚拟机或模拟器正在运行，请先关闭后再重试。',
        'hint_baseline': '尚未找到已封存的 Windows 11 基底镜像，请先初始化或检查外接硬盘。',
        'hint_mem': '主机当前可用内存不足，请先关闭部分高内存应用后再启动。',
        'hint_cancel': '已取消启动并安全清理后台进程。',
        'hint_rdp_pw': '缺少本地 RDP 密码文件，请重新启动并在弹窗中输入虚拟机密码。',
        'hint_viewer': '远程桌面客户端连接失败，详情已记录在下方日志中。',
        'hint_timeout': '等待 Windows 系统引导超时，请查看下方日志后重试。',
    },
}


def detect_ui_lang(preferred='auto'):
    if preferred in ('en', 'zh'):
        return preferred
    env_override = os.environ.get('WINLAB_UI_LANG', '').strip().lower()
    if env_override in ('en', 'zh'):
        return env_override
    for key in ('LC_ALL', 'LC_MESSAGES', 'LANG'):
        val = os.environ.get(key, '').strip().lower()
        if val.startswith('zh'):
            return 'zh'
    return 'en'


def tr(lang, key):
    table = STRINGS.get(lang, STRINGS['en'])
    return table.get(key, STRINGS['en'].get(key, key))


def steps_for_lang(lang):
    return (
        ('prepare', tr(lang, 'step_prepare')),
        ('boot', tr(lang, 'step_boot')),
        ('connect', tr(lang, 'step_connect')),
        ('shutdown', tr(lang, 'step_shutdown')),
    )


def localize_stage(stage, raw_title, lang='en'):
    if stage == 'boot_wait' and '(' in (raw_title or '') and 's)' in (raw_title or ''):
        suffix = raw_title[raw_title.rfind('('):]
        return f'{tr(lang, "stage_boot_wait")} {suffix}'
    if lang == 'zh' and f'stage_{stage}' in STRINGS['zh']:
        return tr('zh', f'stage_{stage}')
    return raw_title or tr(lang, f'stage_{stage}')


def friendly_error_hint(raw_message, lang='en'):
    low = (raw_message or '').lower()
    if 'holds lock' in low or 'another vm or emulator' in low:
        return tr(lang, 'hint_lock')
    if 'sealed baseline manifest missing' in low or 'sealed baseline missing' in low:
        return tr(lang, 'hint_baseline')
    if 'insufficient host memory' in low:
        return tr(lang, 'hint_mem')
    if 'cancelled by user' in low:
        return tr(lang, 'hint_cancel')
    if 'missing rdp password' in low:
        return tr(lang, 'hint_rdp_pw')
    if 'freerdp' in low or 'viewer' in low:
        return tr(lang, 'hint_viewer')
    if 'timed out' in low and 'ssh' in low:
        return tr(lang, 'hint_timeout')
    return raw_message
